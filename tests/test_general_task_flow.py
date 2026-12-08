"""通用任务沿用真实工具、任务账本和验收状态，不借用代码测试完成。"""

import json
import time

import pytest

from genesisai.agent.loop import Runner
from genesisai.core.memory import TaskService
from genesisai.core.persistence.session import Session
from genesisai.core.tools.tool_runtime import ToolRuntime
from genesisai.shared.messages import Response, ToolCall, UserInput
from genesisai.shared.run_control import RunControl
from genesisai.shared.security import Access
from test_acceptance import FakeModel


@pytest.fixture
def task_env(tmp_path):
    workspace = tmp_path / 'workspace'
    workspace.mkdir()
    store = Session(tmp_path / 'app', workspace=workspace)
    store.record.run_runtime.update(profile='local_files', protocols=[])
    store.record.apply(grants=[str(workspace)], output=str(workspace), deadline=time.time() + 300)
    store.commit()
    runtime = ToolRuntime(store, Access([workspace], workspace, store.root, workspace_root=workspace),
                          permission_mode='auto', providers=[])
    yield workspace, store, runtime
    runtime.close()


def tool_response(name, arguments, call_id):
    return Response(tool_calls=[ToolCall(call_id, name, json.dumps(arguments, ensure_ascii=False))],
                    finish_reason='tool_calls')


def complete_document_plan(runtime):
    """仅引用本任务已实际执行的创建和回读结果。"""
    def response(messages):
        task = runtime.tasks.active_task()
        return tool_response('plan', {'operation': 'update', 'expected_revision': task['plan_revision'],
            'upsert': [
                {'id': 'produce', 'status': 'completed', 'evidence_calls': ['create_document']},
                {'id': 'accept', 'status': 'completed', 'evidence_calls': ['read_document']},
            ]}, 'accept_document')
    return response


@pytest.mark.parametrize('timeout', [False, True])
def test_document_continuation_finishes_from_artifact_evidence_without_code_tests(task_env, timeout):
    workspace, store, runtime = task_env
    manager = TaskService(store)
    task = manager.begin_task('制作一份报告，保留统计口径和单位')
    manager.update_plan(expected_revision=0, upsert=[
        {'id': 'produce', 'kind': 'step', 'text': '生成报告文件'},
        {'id': 'accept', 'kind': 'acceptance', 'text': '回读核对统计口径和单位'},
    ])
    report = '口径：本月已支付订单；金额单位：元。\n合计：1200 元。\n'
    model = FakeModel(
        tool_response('editor', {'operation': 'create', 'path': 'report.md', 'content': report}, 'create_document'),
        tool_response('read_files', {'path': 'report.md'}, 'read_document'),
        complete_document_plan(runtime),
        TimeoutError('最终说明超时') if timeout else Response(content='报告已生成并核对统计口径和单位。'),
    )

    result = Runner(model, runtime).start('继续')

    assert result['status'] == 'completed', result
    state = store.record.run_runtime
    assert state['project_task_id'] == task['id']
    assert state['pending_intent']['kind'] == 'continue_task'
    assert state['pending_intent']['next_action'] == 'execute_next_step'
    assert state['profile'] == 'local_files' and 'coding' not in state['protocols']
    assert state['execution_requested'] and not state['verification_required']
    assert not state['verification_succeeded']
    assert (workspace / 'report.md').read_text(encoding='utf-8') == report
    assert manager.active_task()['status'] == 'completed'
    assert all(item['tool'] != 'run_commands' for item in state['tool_activity'])
    if timeout:
        assert '最终说明请求超时' in result['answer'] and 'report.md' in result['answer']
        assert '代码修改' not in result['answer'] and '验证命令' not in result['answer']


def test_document_timeout_cannot_finish_before_planned_readback(task_env):
    _, store, runtime = task_env
    runtime.tasks.begin_task('制作一份报告并回读核对')
    runtime.tasks.update_plan(expected_revision=0, upsert=[
        {'id': 'produce', 'kind': 'step', 'text': '生成报告'},
        {'id': 'accept', 'kind': 'acceptance', 'text': '回读核对报告'},
    ])
    model = FakeModel(
        tool_response('editor', {'operation': 'create', 'path': 'report.md', 'content': '尚待核对'}, 'create_document'),
        TimeoutError('验收前超时'),
    )

    result = Runner(model, runtime).start('继续')

    assert result['status'] == 'failed'
    assert runtime.tasks.active_task()['status'] != 'completed'
    assert not store.record.run_runtime['verification_required']


def test_read_only_analysis_keeps_execution_intent_and_unfinished_acceptance(task_env):
    workspace, store, runtime = task_env
    (workspace / 'data.csv').write_text('amount\n12\n18\n', encoding='utf-8')
    runtime.tasks.begin_task('只读分析 data.csv，并按计划核对结果')
    runtime.tasks.update_plan(expected_revision=0, upsert=[
        {'id': 'read', 'kind': 'step', 'text': '读取数据'},
        {'id': 'accept', 'kind': 'acceptance', 'text': '核对数据口径和金额合计'},
    ])
    model = FakeModel(tool_response('read_files', {'path': 'data.csv'}, 'read_data'),
                      *[Response(content='合计为 30。') for _ in range(4)])

    result = Runner(model, runtime).start('只读分析 data.csv，不要修改文件')

    assert result['status'] == 'partial'
    state = store.record.run_runtime
    assert state['constraints']['read_only'] and state['execution_requested']
    assert state['recovery_counts']['acceptance'] == 4
    assert runtime.tasks.active_task()['status'] != 'completed'
    assert (workspace / 'data.csv').read_text(encoding='utf-8') == 'amount\n12\n18\n'


def test_summary_preserves_general_task_contract_and_authoritative_history(task_env):
    _, store, runtime = task_env
    history = [{'role': 'user', 'content': '汇总订单金额，单位为元；排除退款，输出报告。'}]
    store.record.messages = history.copy()
    model = FakeModel(Response(content='待汇总未退款订单金额，单位元，交付报告。'))
    runner = Runner(model, runtime)

    assert runner._summarize_context(history, 512) == '待汇总未退款订单金额，单位元，交付报告。'

    instruction = model.contexts[0][0].content
    assert all(word in instruction for word in ('交付物', '数据口径与单位', '来源及原文定位', '验收证据', '未决条件'))
    assert '摘要不能代替原文' in instruction and '不得根据文件名或引用猜测视觉事实' in instruction
    assert store.record.messages == history


@pytest.mark.parametrize('instruction,execution', [
    ('补充：只读分析 data.csv，不要修改文件', True),
    ('补充：先讨论分析口径，不要执行', False),
])
def test_steering_distinguishes_read_only_work_from_discussion(task_env, monkeypatch, instruction, execution):
    workspace, store, runtime = task_env
    (workspace / 'data.csv').write_text('amount\n12\n18\n', encoding='utf-8')
    control = RunControl(lambda *_: None)
    execute = runtime.execute
    before = {}

    def capture(call, approved=None):
        result = execute(call, approved=approved)
        if call['id'] == 'read_data':
            before.update(run_id=store.record.run_id, tools=store.record.tool_count)
            control.request_steering(UserInput(instruction))
        return result

    monkeypatch.setattr(runtime, 'execute', capture)

    def answer(messages):
        state = store.record.run_runtime
        assert state['constraints']['read_only']
        assert state['execution_requested'] is execution
        return Response(content='已按补充要求核对当前资料。')

    model = FakeModel(tool_response('read_files', {'path': 'data.csv'}, 'read_data'), answer)
    runner = Runner(model, runtime, max_rounds=6, max_tools=4, on_event=control.emit)
    result = control.execute(lambda: runner.start('读取并分析 data.csv'))

    assert result['status'] == 'completed', result
    assert store.record.run_id == before['run_id']
    assert store.record.tool_count == before['tools']
    assert store.record.limits['rounds'] == 6 and store.record.limits['tools'] == 4
    assert (workspace / 'data.csv').read_text(encoding='utf-8') == 'amount\n12\n18\n'

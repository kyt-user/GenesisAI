"""历史回读的跨模块边界：压缩、旧会话、后续改口与中断恢复。"""

import copy
import json

import pytest

from genesisai.agent.loop import Runner
from genesisai.core.persistence.session import Session
from genesisai.core.prompt.composer import PromptComposer
from genesisai.core.prompt.context_budgeter import ContextBudgeter
from genesisai.core.tools.tool_runtime import ToolRuntime
from genesisai.shared.messages import Response, UserInput
from genesisai.shared.run_control import RunControl
from genesisai.shared.security import Access
from test_acceptance import FakeModel, call, response


@pytest.fixture
def history_env(tmp_path):
    """每个用例使用自己的数据库和工作区，所有模型均为离线脚本。"""
    workspace = tmp_path / 'workspace'
    workspace.mkdir()
    runtimes = []

    def open_runtime(store=None):
        store = store or Session(tmp_path / 'state', workspace=workspace)
        store.record.apply(grants=[str(workspace)], output=str(workspace))
        store.commit()
        runtime = ToolRuntime(store, Access([workspace], workspace, store.root,
                              workspace_root=workspace), providers=[])
        runtimes.append(runtime)
        return store, runtime

    yield open_runtime
    for runtime in reversed(runtimes):
        runtime.close()


def append_message(store, text, *, role='user'):
    store.record.messages.append({'role': role, 'content': text})
    store.commit()
    return store.history_projection()[-1]['metadata']['history_ref']


def tool_data(messages, identity):
    result = json.loads(next(message.content for message in messages
                             if message.role == 'tool' and message.tool_call_id == identity))
    assert result['ok'], result
    return result['data']


def test_compacted_middle_requirement_is_retrieved_from_exact_original(history_env):
    """摘要中消失的长消息中段，仍能由真实检索与字符分页重新交给模型。"""
    store, runtime = history_env()
    marker = '验证码最多重试九次，超出后锁定二十分钟。'
    original = '登录模块需求。' + '背景说明。' * 2500 + marker + '附录说明。' * 2500
    reference = append_message(store, original)
    append_message(store, '收到登录模块要求。', role='assistant')
    append_message(store, '接下来只讨论部署。')
    append_message(store, '部署文档材料。' * 4000, role='assistant')
    config = {'max_input_tokens': 30000, 'strategy': 'basic', 'preserve_recent_tokens': 1000}
    budgeter = ContextBudgeter(store, PromptComposer(), config=config)
    assert budgeter.compact(force=True)['folded']
    assert marker not in json.dumps(budgeter.working_messages(), ensure_ascii=False)
    assert store.record.messages[0]['content'] == original
    start = original.index(marker)

    def search(messages):
        assert marker not in '\n'.join(message.content or '' for message in messages)
        return response(call('memory_search', {'query': '验证码', 'corpus': 'history'}, 'locate'))

    def read(messages):
        matches = tool_data(messages, 'locate')['matches']
        assert reference in {item['ref'] for item in matches}
        return response(call('memory_read', {'ref': reference, 'view': 'content',
                                             'offset': start, 'limit': len(marker)}, 'original'))

    def answer(messages):
        data = tool_data(messages, 'original')
        assert data['text'] == marker
        assert data['history_evidence'][0]['offset'] == start
        return Response(content=f'原要求最多重试九次，超出后锁定二十分钟。[{reference}]')

    model = FakeModel(search, read, answer)
    model.context_config = config
    result = Runner(model, runtime, max_rounds=6).start('之前登录模块的验证码具体重试限制是多少？')
    assert result['status'] == 'completed', result
    assert '九次' in result['answer'] and reference in result['answer']
    assert store.record.messages[0]['content'] == original
    assert store.record.tool_count == 2


def test_other_session_revision_is_read_with_its_neighboring_original(history_env):
    """新会话通过真实搜索定位旧会话，并回读后续修改而非只取首次要求。"""
    old, _ = history_env()
    first = append_message(old, '登录验证码有效期设为五分钟。')
    append_message(old, '已记录五分钟。', role='assistant')
    correction = append_message(old, '修改刚才登录验证码的要求：最终有效期改为十分钟。')
    current, runtime = history_env()
    assert current.id != old.id
    assert current.record.workspace_id == old.record.workspace_id

    def locate(messages):
        assert '最终有效期改为十分钟' not in '\n'.join(m.content or '' for m in messages)
        return response(call('memory_search', {'query': '登录验证码', 'corpus': 'history'}, 'find_old'))

    def read(messages):
        hits = tool_data(messages, 'find_old')['matches']
        assert any(item['session_id'] == old.id and item['ref'] == first for item in hits)
        return response(call('memory_read', {'ref': first, 'view': 'conversation',
                                             'before': 0, 'after': 3}, 'with_revision'))

    def answer(messages):
        data = tool_data(messages, 'with_revision')
        records = data['records']
        assert [row['ref'] for row in records] == [first, old.history_projection()[1]['metadata']['history_ref'], correction]
        assert all(row['content_complete'] and row['batch_complete'] for row in records)
        assert json.loads(records[-1]['text'])['content'].endswith('最终有效期改为十分钟。')
        assert correction in {item['ref'] for item in data['history_evidence']}
        return Response(content=f'最终要求是十分钟，后来修改了最初的五分钟。[{correction}]')

    result = Runner(FakeModel(locate, read, answer), runtime, max_rounds=6).start('上次登录验证码最终要求几分钟有效？')
    assert result['status'] == 'completed', result
    assert correction in result['answer']
    assert len(old.record.messages) == 3


def test_read_evidence_survives_process_interruption_without_replaying_tool(history_env):
    """读取落盘后模拟进程退出，重开继续使用原运行与已读证据。"""
    old, _ = history_env()
    reference = append_message(old, '登录验证码最多重试七次。')
    store, runtime = history_env()

    def interrupted(messages):
        assert tool_data(messages, 'read_once')['history_evidence']
        raise SystemExit('模拟读取完成后的进程退出')

    model = FakeModel(response(call('memory_read', {'ref': reference, 'view': 'content'}, 'read_once')), interrupted)
    runner = Runner(model, runtime, max_rounds=8)
    with pytest.raises(SystemExit, match='模拟'):
        runner.start('之前登录验证码的重试次数是多少？')
    run_id = store.record.run_id
    spent_rounds = store.record.rounds
    proof = copy.deepcopy(store.record.run_runtime['history_recall']['read_evidence'])
    assert proof
    reopened = Session(store.root, store.id)
    assert reopened.record.status == 'interrupted'
    _, restored = history_env(reopened)
    result = Runner(FakeModel(Response(content=f'原要求最多重试七次。[{reference}]')),
                    restored, max_rounds=8).resume()
    assert result['status'] == 'completed', result
    assert reopened.record.run_id == run_id
    assert reopened.record.rounds == spent_rounds + 1
    assert reopened.record.tool_count == 1
    assert set(reopened.record.calls) == {'read_once'}
    assert reopened.record.run_runtime['history_recall']['read_evidence'] == proof


def test_steering_changes_recall_subject_without_resetting_run_budget(history_env, monkeypatch):
    """补充改问另一项任务后读取新依据，保留先前消耗和完整工具配对。"""
    old, _ = history_env()
    login = append_message(old, '登录验证码最多重试三次。')
    export = append_message(old, '报表导出最多重试六次。')
    store, runtime = history_env()
    control = RunControl(lambda *_: None)
    execute = runtime.execute
    before = {}

    def capture(tool_call, approved=None):
        result = execute(tool_call, approved=approved)
        if tool_call['id'] == 'old_subject':
            before.update(run_id=store.record.run_id, rounds=store.record.rounds,
                          tools=store.record.tool_count,
                          generation=store.record.run_runtime['history_recall']['generation'])
            control.request_steering(UserInput('补充：改为核对之前报表导出任务的重试次数。'))
        return result

    monkeypatch.setattr(runtime, 'execute', capture)

    def switched(messages):
        state = store.record.run_runtime['history_recall']
        assert '报表导出' in state['query']
        assert state['generation'] > before['generation']
        return response(call('memory_read', {'ref': export, 'view': 'content'}, 'new_subject'))

    def answer(messages):
        assert tool_data(messages, 'new_subject')['text'] == '报表导出最多重试六次。'
        return Response(content=f'报表导出原要求最多重试六次。[{export}]')

    model = FakeModel(response(call('memory_read', {'ref': login, 'view': 'content'}, 'old_subject')),
                      switched, answer)
    runner = Runner(model, runtime, max_rounds=8, max_tools=6, on_event=control.emit)
    result = control.execute(lambda: runner.start('之前登录验证码重试次数是多少？'))
    assert result['status'] == 'completed', result
    assert store.record.run_id == before['run_id']
    assert store.record.rounds > before['rounds'] and store.record.tool_count == before['tools'] + 1
    assert store.record.limits['rounds'] == 8 and store.record.limits['tools'] == 6
    assert store.record.calls['old_subject']['result']['ok']
    assert store.record.calls['new_subject']['result']['ok']
    assert export in result['answer'] and login not in result['answer']


def test_cancelled_lookup_keeps_original_and_does_not_contaminate_new_run(history_env):
    """搜索后取消保留原文，新任务不继承旧问题的核实要求或停止计数。"""
    old, _ = history_env()
    original = '登录验证码最多重试七次。'
    reference = append_message(old, original)
    store, runtime = history_env()
    events = []
    control = RunControl(lambda kind, value: events.append((kind, value)))

    def cancelled(messages):
        assert reference in {item['ref'] for item in tool_data(messages, 'search_before_cancel')['matches']}
        control.cancel()
        return Response(content='未经原文核实的错误答案：九次。')

    model = FakeModel(response(call('memory_search', {'query': '登录验证码', 'corpus': 'history'},
                                    'search_before_cancel')), cancelled)
    runner = Runner(model, runtime, max_rounds=6, on_event=control.emit)
    result = control.execute(lambda: runner.start('之前登录验证码允许重试多少次？'))
    assert result['status'] == 'cancelled'
    assert '错误答案' not in result['answer']
    assert not [value for kind, value in events if kind == 'stream_token']
    assert store.record.run_runtime['history_recall']['search_attempts'] == 1
    assert not store.record.run_runtime['history_recall']['read_evidence']
    assert runtime.memory.read(reference, view='content')['text'] == original
    run_id = store.record.run_id
    next_result = Runner(FakeModel(Response(content='你好。')), runtime).start('新任务：打个招呼')
    assert next_result['status'] == 'completed', next_result
    assert store.record.run_id != run_id
    recall = store.record.run_runtime['history_recall']
    assert not recall['required'] and not recall['search_attempts'] and not recall['exhausted']


def test_all_search_keeps_first_snapshot_even_without_history_matches(history_env):
    """首次只搜项目且未命中历史，也应冻结水位避免下次命中自己的查询。"""
    store, runtime = history_env()
    definitions = runtime.definitions
    runtime.definitions = lambda *, names=None: definitions(names=['memory_search', 'memory_read'])
    observed = {}

    def again(messages):
        data = tool_data(messages, 'initial_all')
        assert data['matches'] == []
        observed['snapshot'] = data['snapshot']
        return response(call('memory_search', {'query': 'absentneedlefixture', 'corpus': 'all'}, 'second_all'))

    def answer(messages):
        data = tool_data(messages, 'second_all')
        observed['second_snapshot'] = data['snapshot']
        observed['second_matches'] = data['matches']
        return Response(content='未找到这项项目资料。')

    result = Runner(FakeModel(response(call('memory_search', {'query': 'absentneedlefixture', 'corpus': 'all'},
                                              'initial_all')), again, answer), runtime).start('查找项目资料。')
    assert observed['second_snapshot'] == observed['snapshot'], observed
    assert observed['second_matches'] == []
    assert result['status'] == 'completed', result
    assert not store.record.run_runtime['history_recall']['required']


def test_overflow_retry_drops_original_from_visible_evidence(history_env):
    """供应商拒绝后再次压缩移走原文，重试回答不能沿用首次请求的可见依据。"""
    store, runtime = history_env()
    reference = append_message(store, '昨天验证码有效期为五分钟。' + '历史背景。' * 3000)
    append_message(store, '已记录。' + '补充资料。' * 3000, role='assistant')
    append_message(store, '接下来讨论部署。')
    append_message(store, '部署资料。' * 3000, role='assistant')
    question = '昨天验证码有效期是多少？'
    append_message(store, question)
    candidate = f'昨天验证码有效期为五分钟。[{reference}]'
    model = FakeModel(RuntimeError('context_length_exceeded'), Response(content=candidate))
    model.context_config = {'max_input_tokens': 100000, 'context_window': 140000,
                            'preserve_recent_tokens': 1000, 'strategy': 'basic'}
    runner = Runner(model, runtime)
    runner._start_history_recall(question)
    reply = runner._call_model(runner.context(), runtime.definitions())
    assert len(model.contexts) == 2
    assert any((message.metadata or {}).get('history_ref') == reference for message in model.contexts[0])
    assert not any((message.metadata or {}).get('history_ref') == reference for message in model.contexts[1])
    assert reference not in runner._history_refs()
    restored = Session(store.root, store.id, workspace=store.workspace)
    assert reference not in {item['ref'] for item in restored.record.run_runtime['history_recall']['visible_evidence']}
    outcome = runner._finish_answer(reply.content, terminal=True)
    assert outcome['status'] == 'partial' and '五分钟' not in outcome['answer']
    assert store.record.run_runtime['stop_reason'] == 'history_evidence_gap'


def test_terminal_trimming_cannot_deliver_history_claim_without_its_reference(history_env):
    """预算耗尽时裁剪掉句号后引用，剩下的事实句不得绕过历史证据门。"""
    store, runtime = history_env()
    reference = append_message(store, '昨天验证码有效期是5分钟。')
    question = '昨天验证码有效期是多少？'
    append_message(store, question)
    runner = Runner(FakeModel(), runtime)
    runner._start_history_recall(question)
    runner.context()
    candidate = f'昨天验证码有效期是5分钟。[{reference}]'
    assert runner._history_answer_issue(candidate) is None
    store.record.run_runtime['partial_response'] = candidate
    result = runner._finish_answer(candidate, terminal=True)
    assert result['status'] == 'partial'
    assert '5分钟' not in result['answer']
    assert store.record.run_runtime['stop_reason'] == 'history_evidence_gap'
    assert not runner.model.contexts


@pytest.mark.parametrize('previous_read', [False, True])
def test_verified_work_timeout_does_not_complete_unanswered_history_question(history_env, previous_read):
    """验证通过只能证明代码工作；即便读过其他原文，超时也不能算已答复历史追问。"""
    old, _ = history_env()
    reference = append_message(old, '其他任务导出格式为 CSV。')
    store, runtime = history_env()
    runner = Runner(FakeModel(), runtime)
    state = store.record.run_runtime
    state.update(project_changed=True, verification_succeeded=True, verification_required=False)
    runner._start_history_recall('补充：上次验证码最终有效期是多少？', steering=True)
    assert runner._recall_state()['required']
    if previous_read:
        result = runtime.execute(call('memory_read', {'ref': reference, 'view': 'content'}, 'unrelated_read'))
        assert result['ok']
        runner._observe_history_result(call('memory_read', {'ref': reference, 'view': 'content'}, 'unrelated_read'),
                                       json.dumps(result, ensure_ascii=False))
        assert runner._recall_state()['read_evidence']
    result = runner.finish_timeout(task_expired=False)
    assert result['status'] == 'partial'
    assert state['stop_reason'] == 'history_evidence_gap'
    assert '已有验证通过记录' in result['answer']
    assert '尚未取得足以核实' in result['answer']
    assert not runner.model.contexts

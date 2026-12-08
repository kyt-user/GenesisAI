"""通用任务用真实工具和产物验收，不依赖付费模型或预设项目测试。"""

import csv
from decimal import Decimal
import hashlib
import json
from pathlib import Path
import sys
import textwrap

import pytest

from genesisai.agent.loop import Runner
from genesisai.core.persistence.session import Session
from genesisai.core.tools.tool_runtime import ToolRuntime
from genesisai.shared.messages import Response
from genesisai.shared.security import Access
from test_acceptance import FakeModel, call, response


@pytest.fixture
def runtime(tmp_path):
    """每项用例只有自己的工作区、数据库和本地生成资料。"""
    workspace = tmp_path / 'workspace'
    workspace.mkdir()
    store = Session(tmp_path / 'state', workspace=workspace)
    store.record.apply(grants=[str(workspace)], output=str(workspace))
    store.commit()
    value = ToolRuntime(store, Access([workspace], workspace, store.root, workspace_root=workspace),
                        permission_mode='auto', providers=[])
    yield value
    value.close()


def complete(runtime, identities):
    """用本次运行的真实工具结果结束账本，不把文字宣告当成证据。"""
    def answer(messages):
        task = runtime.tasks.active_task()
        return response(call('plan', {'operation': 'update', 'expected_revision': task['plan_revision'],
            'upsert': [{'id': item['id'], 'status': 'completed', 'evidence_calls': identities}
                       for item in task['nodes'] if item['kind'] != 'phase']}, 'plan_done'))
    return answer


def test_python_csv_cleaning_runs_and_checks_real_outputs_without_project_test(runtime):
    """实际编写并运行统计脚本，去重和坏值过滤后核对金额及原文件完整性。"""
    workspace = runtime.store.workspace
    source = workspace / 'orders.csv'
    source.write_text('order_id,region,amount\n001,华东,10.50\n002,华北,20\n'
                      '001,华东,10.50\n003,华东,4.50\n004,华南,invalid\n', encoding='utf-8')
    original = source.read_bytes()
    original_sha = hashlib.sha256(original).hexdigest()
    script = textwrap.dedent('''\
        import csv
        from decimal import Decimal, InvalidOperation
        import hashlib
        import json
        from pathlib import Path

        source = Path('orders.csv')
        before = hashlib.sha256(source.read_bytes()).hexdigest()
        seen, totals, accepted, rejected = set(), {}, 0, 0
        with source.open(encoding='utf-8', newline='') as stream:
            for row in csv.DictReader(stream):
                identity = row['order_id'].strip()
                try:
                    amount = Decimal(row['amount'])
                except InvalidOperation:
                    rejected += 1
                    continue
                if identity in seen:
                    rejected += 1
                    continue
                seen.add(identity)
                region = row['region'].strip()
                totals[region] = totals.get(region, Decimal('0')) + amount
                accepted += 1
        assert accepted == 3 and rejected == 2
        assert sorted(totals.values()) == [Decimal('15.00'), Decimal('20.00')]
        assert sum(totals.values()) == Decimal('35.00')
        with Path('summary.csv').open('w', encoding='utf-8', newline='') as stream:
            writer = csv.writer(stream)
            writer.writerow(['region', 'total'])
            writer.writerows((region, format(total, '.2f')) for region, total in sorted(totals.items()))
        report = {'accepted': accepted, 'rejected': rejected, 'total': format(sum(totals.values()), '.2f')}
        Path('report.json').write_text(json.dumps(report), encoding='utf-8')
        assert hashlib.sha256(source.read_bytes()).hexdigest() == before
        print(json.dumps(report))
    ''')
    model = FakeModel(
        response(call('discover_tools', {'query': 'plan'}, 'load_plan')),
        response(call('plan', {'operation': 'update', 'expected_revision': 0, 'upsert': [
            {'id': 'calculate', 'kind': 'step', 'text': '编写并运行统计脚本'},
            {'id': 'accept', 'kind': 'acceptance', 'text': '核对汇总和原文件完整性'},
        ]}, 'plan_start')),
        response(call('read_files', {'path': 'orders.csv'}, 'read_source')),
        response(call('editor', {'operation': 'create', 'path': 'summarize.py', 'content': script}, 'write_script')),
        response(call('run_commands', {'command': [sys.executable, 'summarize.py'],
                                       'write_paths': ['summary.csv', 'report.json']}, 'run_stats')),
        response(call('read_files', {'paths': ['summary.csv', 'report.json']}, 'read_output')),
        complete(runtime, ['run_stats', 'read_output']),
        Response(content='已完成清洗汇总，生成 summary.csv 和 report.json，原文件保持不变。'),
    )
    outcome = Runner(model, runtime, max_rounds=12).start(
        '清洗 orders.csv，按地区汇总金额并生成 summary.csv；可编写并运行 Python 脚本完成，保留原文件。')
    state = runtime.store.record.run_runtime
    assert state['execution_requested'] and 'coding' not in state['protocols']
    assert (workspace / 'summarize.py').read_text(encoding='utf-8') == script
    assert source.read_bytes() == original
    assert hashlib.sha256(source.read_bytes()).hexdigest() == original_sha
    with (workspace / 'summary.csv').open(encoding='utf-8', newline='') as stream:
        totals = {row['region']: Decimal(row['total']) for row in csv.DictReader(stream)}
    assert totals == {'华东': Decimal('15.00'), '华北': Decimal('20.00')}
    assert json.loads((workspace / 'report.json').read_text(encoding='utf-8')) == {
        'accepted': 3, 'rejected': 2, 'total': '35.00'}
    actual = runtime.store.record.calls['run_stats']['result']
    assert actual['ok'] and actual['data']['exit_code'] == 0
    assert actual['data'].get('verification') is None
    assert not any(item['kind'] == 'verification' for item in actual['observations'])
    readback = runtime.store.record.calls['read_output']['result']
    assert readback['ok']
    texts = {Path(item['path']).name: item['text'] for item in readback['data']['files']}
    assert texts['summary.csv'] == (workspace / 'summary.csv').read_bytes().decode('utf-8')
    assert json.loads(texts['report.json']) == {'accepted': 3, 'rejected': 2, 'total': '35.00'}
    assert outcome['status'] == 'completed', outcome
    assert not state['verification_required']
    assert [item['call_id'] for item in state['tool_activity'] if item['tool'] == 'run_commands'] == ['run_stats']
    assert runtime.tasks.active_task()['status'] == 'completed'


def test_read_only_research_cannot_finish_with_pending_plan(runtime):
    """只读任务先读真实资料，未完成账本时仍纠正，完成后不要求写入或项目测试。"""
    source = runtime.store.workspace / 'research.txt'
    source.write_text('样本数为三十，成功数为二十四。', encoding='utf-8')
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    def premature_answer(messages):
        state = runtime.store.record.run_runtime
        assert state['constraints']['read_only'] and state['execution_requested']
        return Response(content='样本三十，成功二十四。')
    model = FakeModel(
        response(call('discover_tools', {'query': 'plan'}, 'load_plan')),
        response(call('plan', {'operation': 'update', 'expected_revision': 0, 'upsert': [
            {'id': 'read', 'kind': 'step', 'text': '读取研究资料'},
            {'id': 'accept', 'kind': 'acceptance', 'text': '依据原文说明统计结果'},
        ]}, 'plan_start')),
        response(call('read_files', {'path': 'research.txt'}, 'read_research')),
        premature_answer,
        complete(runtime, ['read_research']),
        Response(content='资料记录样本三十，成功二十四，成功比例为百分之八十。'),
    )
    outcome = Runner(model, runtime, max_rounds=9).start('只读分析 research.txt 并给出统计结论，不要修改文件。')
    assert outcome['status'] == 'completed', outcome
    state = runtime.store.record.run_runtime
    assert state['execution_requested']
    assert state['recovery_counts']['acceptance'] == 1
    assert runtime.tasks.active_task()['status'] == 'completed'
    assert hashlib.sha256(source.read_bytes()).hexdigest() == digest
    assert {path.name for path in runtime.store.workspace.iterdir() if path.name != '.genesis'} == {'research.txt'}
    assert not runtime.store.record.changes and not state['verification_required']
    assert not any(item['tool'] in {'editor', 'run_commands'} for item in state['tool_activity'])


def test_generic_document_artifact_needs_no_project_test(runtime):
    """已实际生成并回读的普通文档可以完成，不因 local_files 追加项目测试。"""
    text = '# 会议纪要\n\n决定：下周复核库存清单。\n'
    model = FakeModel(
        response(call('editor', {'operation': 'create', 'path': 'minutes.md', 'content': text}, 'write_minutes')),
        response(call('read_files', {'path': 'minutes.md'}, 'read_minutes')),
        Response(content='会议纪要已保存到 minutes.md 并核对。'),
    )
    result = Runner(model, runtime).start('将会议决定“下周复核库存清单”整理成会议纪要，保存到 minutes.md。')
    assert result['status'] == 'completed', result
    state = runtime.store.record.run_runtime
    assert state['profile'] == 'local_files' and state['execution_requested']
    assert 'coding' not in state['protocols'] and not state['verification_required']
    assert (runtime.store.workspace / 'minutes.md').read_text(encoding='utf-8') == text
    assert {item['tool'] for item in state['tool_activity']} == {'editor', 'read_files'}


def test_plain_chat_does_not_require_tool_execution(runtime):
    """纯聊天没有验收账本时直接回答，不为了完成状态伪造工具任务。"""
    result = Runner(FakeModel(Response(content='你好。')), runtime).start('你好')
    assert result['status'] == 'completed', result
    state = runtime.store.record.run_runtime
    assert not state['execution_requested'] and not state['tool_activity']


def test_artifact_claim_without_tool_facts_cannot_complete(runtime):
    """要求实际保存产物时，只有完成宣告不会被当成真实执行结果。"""
    model = FakeModel(*(Response(content='summary.csv 已保存。') for _ in range(4)))
    result = Runner(model, runtime).start('创建 summary.csv 并保存统计结果。')
    assert result['status'] == 'partial', result
    assert not (runtime.store.workspace / 'summary.csv').exists()
    state = runtime.store.record.run_runtime
    assert state['execution_requested'] and 'coding' not in state['protocols']
    assert state['recovery_counts']['acceptance'] == 3
    assert not state['tool_activity']

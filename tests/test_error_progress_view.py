"""验证纠错提示和异步作业结果不会误报成功或泄漏调用参数。"""

from io import StringIO
import json

import pytest
from rich.console import Console

from genesisai.app.run_queue import RunQueue
from genesisai.app.terminal_view import CliView
from genesisai.core.persistence.session import Session


def recording_view():
    output = StringIO()
    return CliView(Console(file=output, width=180, force_terminal=False)), output


@pytest.mark.parametrize('action, expected', [
    ('retry', '正在纠正'),
    ('tools_loaded', '已加载所需工具'),
    ('stop', '已停止自动纠正'),
])
def test_recovery_events_survive_queue_and_only_show_safe_fields(action, expected):
    view, output = recording_view()
    queue = RunQueue()
    try:
        queue.emit('recovery', {
            'kind': 'tool_protocol', 'attempt': 2, 'action': action,
            'message': '[red]调用格式需要纠正[/red]\x1b[2J',
            'tools': ['run_commands'],
            'arguments': {'command': 'PRIVATE_ARGUMENT'},
            'reasoning': 'PRIVATE_REASONING',
        })
        queue.drain(view.render_progress)
    finally:
        queue.close()
    shown = output.getvalue()
    assert expected in shown and '第 2 次' in shown and 'run_commands' in shown
    assert '[red]调用格式需要纠正[/red]' in shown
    assert '\x1b' not in shown
    assert 'PRIVATE_ARGUMENT' not in shown and 'PRIVATE_REASONING' not in shown


@pytest.mark.parametrize('code, reason', [
    ('RateLimitError', '模型服务限流'),
    ('APIConnectionError', '模型服务连接失败'),
    ('APITimeoutError', '模型服务响应超时'),
    ('RequestTimeout', '模型服务响应超时'),
    ('InternalServerError', '模型服务暂时出错'),
])
def test_provider_retry_reports_reason_and_wait_without_raw_error(code, reason):
    view, output = recording_view()
    view.render_progress('provider_retry', {
        'code': code, 'attempt': 3, 'delay_seconds': 1.5,
        'message': 'PRIVATE_HTTP_BODY', 'arguments': {'api_key': 'PRIVATE_KEY'},
    })
    shown = output.getvalue()
    assert reason in shown and '1.5 秒后第 3 次重试' in shown
    assert 'PRIVATE_HTTP_BODY' not in shown and 'PRIVATE_KEY' not in shown


@pytest.mark.parametrize('status, expected', [
    ('queued', '已提交'), ('running', '运行中'), ('stopping', '正在停止'),
])
def test_async_tool_acceptance_is_not_completion(status, expected):
    view, output = recording_view()
    view.render_progress('tool_start', {'name': 'run_commands'})
    view.render_progress('tool_result', {
        'ok': True, 'data': {
            'status': status, 'exit_code': None, 'command': ['PRIVATE_COMMAND'],
            'stdout': 'PRIVATE_OUTPUT',
        },
    })
    shown = output.getvalue()
    assert expected in shown and '完成' not in shown and '✓' not in shown
    assert '退出码 None' not in shown
    assert 'PRIVATE_COMMAND' not in shown and 'PRIVATE_OUTPUT' not in shown


@pytest.mark.parametrize('name, data, expected', [
    ('read_job', {'status': 'failed', 'exit_code': 1}, '作业失败'),
    ('read_job', {'status': 'timed_out'}, '作业超时'),
    ('run_commands', {'status': 'resource_exhausted'}, '作业资源不足'),
    ('run_commands', {'exit_code': 2}, '执行失败'),
    ('read_job', {'status': 'succeeded', 'exit_code': 0, 'passed': False}, '验证未通过'),
])
def test_successful_result_retrieval_can_report_failed_work(name, data, expected):
    view, output = recording_view()
    view.render_progress('tool_start', {'name': name})
    view.render_progress('tool_result', {'ok': True, 'data': data})
    shown = output.getvalue()
    assert expected in shown and '×' in shown and '/logs' in shown
    assert '完成' not in shown and '✓' not in shown
    if 'exit_code' in data:
        assert f"退出码 {data['exit_code']}" in shown


@pytest.mark.parametrize('status, expected', [
    ('unknown', '结果未知'), ('unknown_execution', '结果未知'),
    ('stopped', '已停止'), ('cancelled', '已停止'),
])
def test_uncertain_and_stopped_jobs_are_not_reported_as_completed(status, expected):
    view, output = recording_view()
    view.render_progress('tool_start', {'name': 'read_job'})
    view.render_progress('tool_result', {'ok': True, 'data': {'status': status, 'exit_code': 1}})
    shown = output.getvalue()
    assert expected in shown and '完成' not in shown and '✓' not in shown
    if status in {'unknown', 'unknown_execution'}:
        assert '勿重复执行' in shown


@pytest.mark.parametrize('data, observations, expected', [
    ({'report': {'passed': False, 'details': 'PRIVATE_REPORT'}}, [], '验证未通过'),
    ({'operation_error': {'code': 'tool_failed', 'message': 'PRIVATE_OPERATION_ERROR'}}, [], '执行失败'),
    ({}, [{'kind': 'verification', 'passed': False, 'detail': 'PRIVATE_OBSERVATION'}], '验证未通过'),
    ({'status': 'succeeded', 'exit_code': 0, 'passed': True},
     [{'kind': 'verification', 'passed': False, 'detail': 'PRIVATE_OBSERVATION'}], '验证未通过'),
])
def test_report_operation_and_observation_failures_are_not_green(data, observations, expected):
    view, output = recording_view()
    view.render_progress('tool_start', {'name': 'test_capability'})
    view.render_progress('tool_result', {'ok': True, 'data': data, 'observations': observations})
    shown = output.getvalue()
    assert expected in shown and '×' in shown and '/logs' in shown
    assert '完成' not in shown and '✓' not in shown
    assert 'PRIVATE_REPORT' not in shown and 'PRIVATE_OPERATION_ERROR' not in shown
    assert 'PRIVATE_OBSERVATION' not in shown


def test_successful_report_and_observation_still_report_completion():
    view, output = recording_view()
    view.render_progress('tool_start', {'name': 'test_capability'})
    view.render_progress('tool_result', {
        'ok': True, 'data': {'report': {'passed': True}, 'operation_error': None},
        'observations': [{'kind': 'verification', 'passed': True}],
    })
    assert '✓' in output.getvalue() and '完成' in output.getvalue()


def test_successful_terminal_job_still_reports_completion():
    view, output = recording_view()
    view.render_progress('tool_start', {'name': 'run_commands'})
    view.render_progress('tool_result', {
        'ok': True, 'data': {'status': 'succeeded', 'exit_code': 0, 'passed': True},
    })
    assert '执行命令完成' in output.getvalue() and '退出码 0' in output.getvalue()


def test_trace_shows_recovery_metadata_without_call_body(tmp_path):
    workspace = tmp_path / 'work'
    workspace.mkdir()
    session = Session(tmp_path / 'state', workspace=workspace)
    entry = {
        'kind_name': 'tool_protocol', 'attempt': 2,
        'attempts': 2, 'action': 'tools_loaded', 'tools': ['run_commands'],
        'retry_count': 1, 'delay_seconds': 0.5, 'code': 'RateLimitError',
        'arguments': {'command': 'PRIVATE_COMMAND'},
        'message': 'PRIVATE_ERROR_BODY', 'reasoning': 'PRIVATE_REASONING',
    }
    session.event('recovery', **entry)
    trace = session.root / 'traces' / f'{session.id}.jsonl'
    saved = json.loads(trace.read_text(encoding='utf-8').splitlines()[-1])
    assert saved['action'] == 'tools_loaded' and saved['delay_seconds'] == 0.5
    assert not {'arguments', 'message', 'reasoning'} & saved.keys()
    view, output = recording_view()
    view.render_trace(session)
    shown = output.getvalue()
    for expected in ('tool_protocol', 'tools_loaded', 'run_commands', 'RateLimitError',
                     'attempt', 'attempts', 'retry_count', 'delay_seconds'):
        assert expected in shown
    assert 'PRIVATE_COMMAND' not in shown
    assert 'PRIVATE_ERROR_BODY' not in shown and 'PRIVATE_REASONING' not in shown

"""验证按需思考、明确过程说明和工具事实摘要的终端行为。"""

from io import StringIO
from types import SimpleNamespace

import pytest
from rich.console import Console

from genesisai.app.terminal_view import CliView


def view_and_output(*, terminal=False):
    output = StringIO()
    view = CliView(Console(file=output, width=180, force_terminal=terminal, color_system=None))
    return view, output


def request(name='request-1', attempt=1):
    return {'model_call_id': name, 'attempt': attempt, 'round': 1}


def test_thinking_is_hidden_until_expanded_and_final_response_does_not_duplicate_it():
    view, output = view_and_output()
    view.render_progress('model', request())
    view.render_progress('reasoning_token', {**request(), 'text': '先查看输入。'})
    view.render_progress('reasoning_token', {**request(), 'text': '再检查结果。'})
    view.render_progress('model_response', {**request(), 'reasoning': '先查看输入。再检查结果。'})
    assert '先查看输入' not in output.getvalue()
    view.toggle_thinking()
    shown = output.getvalue()
    assert shown.count('先查看输入。再检查结果。') == 1
    assert '最近一轮' in shown and '非最终结果' in shown
    assert not view.show_details


def test_expanded_thinking_stream_is_plain_safe_text_and_appends_missing_final_suffix():
    view, output = view_and_output()
    view.render_progress('model', request())
    view.toggle_thinking()
    view.render_progress('reasoning_token', {**request(), 'text': '[red]步骤甲[/red]\x1b[2J'})
    view.render_progress('model_response', {
        **request(), 'reasoning': '[red]步骤甲[/red]\x1b[2J，步骤乙。',
    })
    shown = output.getvalue()
    assert shown.count('[red]步骤甲[/red]') == 1
    assert shown.count('步骤乙') == 1
    assert '\x1b' not in shown
    view.toggle_thinking()
    view.render_progress('model', request('request-2'))
    view.render_progress('reasoning_token', {**request('request-2'), 'text': '收起后的正文'})
    assert '收起后的正文' not in output.getvalue()


def test_response_only_thinking_can_be_expanded_and_empty_latest_round_has_no_old_content():
    view, output = view_and_output()
    view.render_progress('model', request())
    view.render_progress('model_response', {**request(), 'reasoning': '完整响应提供的思考'})
    view.toggle_thinking()
    assert '完整响应提供的思考' in output.getvalue()
    view.toggle_thinking()
    view.render_progress('model', request('request-2'))
    view.render_progress('model_response', {**request('request-2'), 'reasoning': ''})
    output.seek(0)
    output.truncate()
    view.toggle_thinking()
    assert '本轮模型未提供思考内容' in output.getvalue()
    assert '完整响应提供的思考' not in output.getvalue()


def test_retry_and_late_old_chunks_do_not_mix_thinking_rounds():
    view, output = view_and_output()
    view.render_progress('model', request())
    view.render_progress('reasoning_token', {**request(), 'text': '旧请求正文'})
    view.render_progress('model', {**request(attempt=2), 'retry': True})
    view.render_progress('reasoning_token', {**request(), 'text': '迟到的旧请求'})
    view.render_progress('model_response', {**request(), 'reasoning': '旧请求完整正文'})
    view.render_progress('reasoning_token', {**request(attempt=2), 'text': '新请求正文'})
    view.toggle_thinking()
    assert '新请求正文' in output.getvalue()
    assert '旧请求' not in output.getvalue()


def test_session_snapshot_restores_only_latest_assistant_and_new_run_clears_it():
    view, output = view_and_output()
    data = {'messages': [
        {'role': 'assistant', 'reasoning': '较早轮次'},
        {'role': 'assistant', 'reasoning': '恢复的最近轮次'},
    ]}
    snapshot = SimpleNamespace(session_id='session-1')
    view.bind_session(snapshot, data)
    view.toggle_thinking()
    assert '恢复的最近轮次' in output.getvalue() and '较早轮次' not in output.getvalue()
    view._get_input = lambda: None
    view.prepare_run(snapshot, data)
    view.toggle_thinking()
    output.seek(0)
    output.truncate()
    view.toggle_thinking()
    assert '恢复的最近轮次' not in output.getvalue()
    view.bind_session(SimpleNamespace(session_id='session-2'), {'messages': [
        {'role': 'assistant', 'reasoning': '不应回捞'}, {'role': 'assistant', 'content': '最新答复'},
    ]})
    view.toggle_thinking()
    assert '不应回捞' not in output.getvalue()
    assert '本轮模型未提供思考内容' in output.getvalue()


@pytest.mark.parametrize('terminal', [False, True])
def test_tool_batch_progress_is_distinct_and_printed_once_after_optional_stream(terminal):
    view, output = view_and_output(terminal=terminal)
    view.render_progress('stream_token', {'text': '我将读取文件并检查入口。'})
    view.render_progress('assistant_progress', {**request(), 'text': '我将读取文件并检查入口。', 'tools': ['read_files']})
    view.render_progress('tool_start', {'name': 'read_files'})
    before_final = output.getvalue()
    assert before_final.count('我将读取文件并检查入口。') == 1
    assert '过程说明' in before_final and '进行' in before_final
    assert '任务完成' not in before_final
    view.render_result({'status': 'completed', 'answer': '最终已核对结果。'}, {})
    assert output.getvalue().count('最终已核对结果。') == 1


@pytest.mark.parametrize('kind,value', [
    ('model', request('request-2')),
    ('provider_retry', {'code': 'RateLimitError', 'attempt': 2, 'delay_seconds': 1}),
    ('recovery', {'action': 'retry', 'message': '需要继续核对'}),
    ('answer_validation', {'status': 'started'}),
    ('tool_start', {'name': 'read_files'}),
])
def test_status_changes_do_not_publish_unvalidated_terminal_drafts(kind, value):
    view, output = view_and_output(terminal=True)
    view.render_progress('stream_token', {'text': '未核实的完成结论'})
    view.render_progress(kind, value)
    assert '未核实的完成结论' not in output.getvalue()
    view.render_result({'status': 'partial', 'answer': '需要补充验证。'}, {})
    assert output.getvalue().count('需要补充验证。') == 1


@pytest.mark.parametrize('name,data,expected', [
    ('read_files', {'files': [{'path': 'a.py', 'text': 'PRIVATE_BODY'}, {'path': 'b.py'}]}, '读取 2 个文件'),
    ('list_files', {'files': []}, '列出 0 个文件'),
    ('search_codebase', {'matches': [{}, {}], 'files': [{}]}, '返回 2 条匹配'),
    ('search_codebase', {'summary': {'files_indexed': 4}, 'files': [{}]}, '索引 4 个文件'),
    ('read_job', {'status': 'succeeded', 'result': {'matches': [{}]}}, '返回 1 条匹配'),
    ('run_commands', {'status': 'succeeded', 'exit_code': 0, 'passed': True}, '验证通过'),
    ('read_files', {'files': [{}], 'truncated': True}, '结果有省略或分页'),
])
def test_default_tool_summary_reports_structured_facts_without_body(name, data, expected):
    view, output = view_and_output()
    view.render_progress('tool_start', {'name': name})
    view.render_progress('tool_result', {'ok': True, 'data': {**data, 'stdout': 'PRIVATE_STDOUT', 'summary_text': 'PRIVATE_SUMMARY'}})
    shown = output.getvalue()
    assert expected in shown
    assert not any(value in shown for value in ('PRIVATE_STDOUT', 'PRIVATE_BODY', 'PRIVATE_SUMMARY'))
    assert '任务完成' not in shown


@pytest.mark.parametrize('status', ['awaiting_input', 'awaiting_confirmation', 'cancelled'])
def test_waiting_or_cancelled_outcome_does_not_leave_an_old_running_tool(status):
    view, output = view_and_output()
    view.render_progress('tool_start', {'name': 'editor'})
    view.render_result({'status': status, 'answer': '请确认后继续。'}, {})
    output.seek(0)
    output.truncate()
    view.render_progress('tool_start', {'name': 'read_files'})
    view.render_progress('tool_result', {'ok': True, 'data': {'files': []}})
    assert '读取文件完成' in output.getvalue()
    assert '修改文件完成' not in output.getvalue()


def test_summary_and_validation_states_do_not_announce_task_completion():
    view, output = view_and_output()
    for status in ('started', 'failed', 'completed'):
        view.render_progress('context_summary', {'status': status})
    view.render_progress('answer_validation', {'status': 'started'})
    shown = output.getvalue()
    assert '正在整理上下文' in shown and '模型摘要未采用' in shown
    assert '继续任务' in shown and '正在核对结果' in shown
    assert '任务完成' not in shown


def test_validation_notice_preserves_nonterminal_answer_deduplication():
    view, output = view_and_output()
    view.render_progress('stream_token', {'text': '已显示的普通回答。'})
    view.render_progress('answer_validation', {'status': 'started'})
    view.render_result({'status': 'completed', 'answer': '已显示的普通回答。'}, {})
    assert output.getvalue().count('已显示的普通回答。') == 1


def test_nested_job_report_failure_is_not_a_successful_tool_summary():
    view, output = view_and_output()
    view.render_progress('tool_start', {'name': 'read_job'})
    view.render_progress('tool_result', {'ok': True, 'data': {
        'status': 'succeeded', 'result': {'report': {'passed': False}, 'files': [{}]},
    }})
    shown = output.getvalue()
    assert '验证未通过' in shown
    assert '✓' not in shown and '完成' not in shown and '验证通过' not in shown


def test_noninteractive_prepare_resets_thinking_without_creating_input(monkeypatch):
    view, output = view_and_output()
    snapshot = SimpleNamespace(session_id='session-1')
    view.bind_session(snapshot, {'messages': []})
    view.render_progress('reasoning_token', {'text': '上一次未持久化的思考'})
    def unexpected_input():
        raise AssertionError('非交互运行不应创建终端输入器')
    monkeypatch.setattr(view, '_get_input', unexpected_input)
    view.prepare_run(snapshot, {'messages': []})
    view.toggle_thinking()
    assert '上一次未持久化的思考' not in output.getvalue()

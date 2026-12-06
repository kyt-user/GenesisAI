"""用真实 CLI 调度验证运行中的展示开关，不调用外部模型。"""

from io import StringIO
import json
from threading import Event
from types import SimpleNamespace

import pytest
from rich.console import Console

from genesisai.app.terminal_view import CliView
from genesisai.shared.messages import Response
from genesisai.shared.paths import application_home
from session_helpers import persisted_sessions


@pytest.mark.parametrize('expand_thinking', [False, True])
def test_running_display_commands_do_not_queue_tasks_or_call_model(tmp_path, monkeypatch, expand_thinking):
    import genesisai.app.cli as cli
    # 本用例只验证运行时展示，凭据和环境文件不依赖宿主或其他测试。
    monkeypatch.setenv('DEEPSEEK_API_KEY', 'offline-progress-fixture')
    monkeypatch.setattr(cli, 'load_environment', lambda *args: None)

    sink = StringIO()
    console = Console(file=sink, width=110, force_terminal=False)
    view = CliView(console)
    ready, release = Event(), Event()

    class Model:
        calls = 0

        def stream_chat(self, messages, tools=None, **options):
            self.calls += 1
            yield ('reasoning', '先检查输入。')
            ready.set()
            assert release.wait(5)
            yield ('reasoning', '再给出答复。')
            yield Response(content='你好，本次已收到。', reasoning='先检查输入。再给出答复。', finish_reason='stop')

    model = Model()
    monkeypatch.setattr(cli, 'Console', lambda **_: console)
    monkeypatch.setattr(cli, 'CliView', lambda _: view)
    monkeypatch.setattr(cli, 'is_interactive', lambda _: True)
    monkeypatch.setattr(cli.sys.stdin, 'isatty', lambda: True)
    monkeypatch.setattr(cli, 'build_model', lambda *args, **kwargs: (model, False))
    monkeypatch.setattr(cli, 'DesktopPet', lambda: SimpleNamespace(
        update=lambda *_: None, say=lambda *_: None, close=lambda: None, toggle=lambda: None))
    monkeypatch.setattr(view, '_get_input', lambda: None)
    commands = iter(['请说一句你好', *(['/thinking'] if expand_thinking else []), '/exit'])
    monkeypatch.setattr(view, 'prompt', lambda: next(commands))
    running_commands = iter([*(['/thinking'] if expand_thinking else []), '/details'])

    def prompt_running(runs, render):
        assert ready.wait(5)
        runs.drain(render)
        command = next(running_commands, None)
        if command is None:
            assert view.show_thinking is expand_thinking and view.show_details
            assert not runs.pending
            release.set()
            runs.future.result(timeout=5)
            runs.drain(render)
        return command

    monkeypatch.setattr(view, 'prompt_running', prompt_running)
    try:
        assert cli.main(['--workspace', str(tmp_path / 'work')]) == 0
    finally:
        release.set()
    output = sink.getvalue()
    assert model.calls == 1
    assert output.count('先检查输入。') == int(expand_thinking)
    assert output.count('再给出答复。') == int(expand_thinking)
    assert output.count('你好，本次已收到。') == 1
    assert '未知命令' not in output and '运行中可使用' not in output
    sessions = persisted_sessions()
    assert len(sessions) == 1
    assert [m['content'] for m in sessions[0]['messages'] if m['role'] == 'user'] == ['请说一句你好']
    assert not view.show_thinking
    log = application_home() / 'logs' / (sessions[0]['id'] + '.jsonl')
    rows = [json.loads(line) for line in log.read_text(encoding='utf-8').splitlines()]
    displayed = ''.join(row['payload']['text'] for row in rows if row['event'] == 'cli_output')
    assert displayed.count('先检查输入。') == int(expand_thinking)
    assert displayed.count('再给出答复。') == int(expand_thinking)
    assert displayed.count('你好，本次已收到。') == 1
    assert any(row['event'] == 'model_stream_chunk' and row['payload'].get('kind') == 'reasoning' for row in rows)

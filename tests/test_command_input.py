import asyncio
import socket
from io import StringIO

import pytest
from prompt_toolkit.document import Document
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput
from rich.console import Console

from genesisai.app.command_input import CommandCompleter, TaskInput
from genesisai.app.terminal_view import CliView
from test_cli_ui import snapshot

_SOCKET_CONNECT = socket.socket.connect


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    # Windows 的 asyncio 使用本机回环连接创建唤醒用的套接字对。
    def local_only(sock, address):
        if not isinstance(address, tuple) or address[0] not in ('127.0.0.1', '::1'):
            raise AssertionError('Input tests may only connect to local event-loop sockets')
        return _SOCKET_CONNECT(sock, address)
    monkeypatch.setattr(socket.socket, 'connect', local_only)


def test_command_completion_handles_names_and_chinese_without_completing_tasks():
    completer = CommandCompleter()
    def matches(text):
        return [c.text for c in completer.get_completions(Document(text), None)]
    assert '/sessions' in matches('/se')
    assert '/sessions' in matches('/历史')
    assert not matches('please inspect /src')
    assert not matches('/se\nsecond line')
    assert not any(c in matches('/') for c in ('/undo', '/clean', '/doctor'))


def run_input(keys, *, palette=False, recent=False, paste=None, attachments=None,
              remove_attachment=None, on_render=None):
    async def run():
        with create_pipe_input() as pipe:
            task_input = TaskInput(input=pipe, output=DummyOutput(), paste=paste, attachments=attachments,
                                   remove_attachment=remove_attachment)
            if on_render:
                task_input.session.app.after_render += lambda _: on_render(task_input)
            prompt_task = asyncio.create_task(task_input.session.prompt_async(
                task_input._input_prompt, default='/' if palette else '',
                key_bindings=task_input._bindings(palette=palette, recent=recent)))
            async def feed():
                for text in keys:
                    await asyncio.sleep(0.05)
                    assert not prompt_task.done(), 'Input submitted before the final key'
                    pipe.send_text(text)
            feeder = asyncio.create_task(feed())
            try:
                return await asyncio.wait_for(prompt_task, timeout=3)
            finally:
                await feeder
    return asyncio.run(run())


def test_enter_runs_selected_command():
    assert run_input(['/se', '\r']) == '/sessions'


def test_home_up_opens_recent_picker():
    assert run_input(['\x1b[A'], recent=True) == '/recent'


def test_tab_completes_without_submitting():
    assert run_input(['/se', '\t', '\r']) == '/sessions'


def test_alt_enter_inserts_newline():
    assert run_input(['first', '\x1b\r', 'second', '\r']) == 'first\nsecond'


def test_bracketed_multiline_paste_waits_for_submit():
    assert run_input(['\x1b[200~first\nsecond\x1b[201~', '\r']) == 'first\nsecond'


def clipboard_image():
    import io
    from PIL import Image
    from genesisai.core.media.images import prepare_image
    from genesisai.shared.context_config import ContextConfig
    image = io.BytesIO()
    Image.new('RGB', (4, 3), 'red').save(image, 'PNG')
    return prepare_image(image.getvalue(), 'clipboard.png', ContextConfig())


@pytest.mark.parametrize('shortcut', ['\x16', '\x1bv'], ids=['ctrl-v', 'alt-v'])
@pytest.mark.parametrize('text', ['', 'describe this'])
def test_image_paste_keeps_text_and_waits_for_enter(shortcut, text):
    part = clipboard_image()
    pending = []

    def paste():
        pending.append({'name': part.name, 'width': part.width, 'height': part.height})
        return part

    result = run_input([text, shortcut, '\r'], paste=paste, attachments=lambda: pending)
    assert result == (text or '/send')
    assert len(pending) == 1


def test_clipboard_text_paste_is_plain_multiline_input():
    assert run_input(['before ', '\x16', ' after', '\r'],
                     paste=lambda: '/exit\r\nsecond line') == 'before /exit\nsecond line after'


def test_failed_paste_preserves_draft_and_attachments():
    def fail():
        raise ValueError('图片超过大小限制')

    pending = [{'name': 'earlier.png', 'width': 4, 'height': 3}]
    assert run_input(['draft', '\x1bv', ' kept', '\r'], paste=fail,
                     attachments=lambda: pending) == 'draft kept'
    assert len(pending) == 1


def test_image_markers_are_in_input_line_not_toolbar():
    with create_pipe_input() as pipe:
        pending = [{'name': 'clipboard.png', 'width': 4, 'height': 3}]
        editor = TaskInput(input=pipe, output=DummyOutput(), paste=lambda: None,
                           attachments=lambda: pending)
        assert ''.join(text for _, text in editor._input_prompt()) == '› [Image #1] '
        assert editor._toolbar('Ready', 'Enter 发送') == 'Ready\nEnter 发送 · Alt+V 粘贴图片'
        pending.append({'name': 'second.png', 'width': 8, 'height': 6})
        assert ''.join(text for _, text in editor._input_prompt()) == '› [Image #1] [Image #2] '
        pending.clear()
        assert ''.join(text for _, text in editor._input_prompt()) == '› '


def test_backspace_at_start_removes_image_without_changing_text():
    pending = [{'name': 'first.png'}, {'name': 'second.png'}]
    result = run_input(['draft', '\x01', '\x7f', '\r'], attachments=lambda: pending,
                       remove_attachment=lambda: pending.pop())
    assert result == 'draft'
    assert pending == [{'name': 'first.png'}]


def test_control_c_clears_image_and_text_without_exiting():
    pending = [{'name': 'clipboard.png'}]
    result = run_input(['draft', '\x03', 'new words', '\r'], attachments=lambda: pending,
                       remove_attachment=lambda: pending.pop())
    assert result == 'new words'
    assert pending == []


def test_submitted_image_marker_refreshes_without_keyboard_input():
    from threading import Event, Thread
    pending = [{'name': 'clipboard.png'}]
    observed = []
    first_render, removed_render = Event(), Event()
    def rendered(editor):
        markers = ''.join(text for _, text in editor._input_prompt())
        observed.append(markers)
        if '[Image #1]' in markers:
            first_render.set()
        elif first_render.is_set():
            removed_render.set()

    def registered():
        try:
            if first_render.wait(3):
                pending.clear()
                # 不发送按键，也不主动调用 app.invalidate()，验证定时重绘能发现附件已提交。
                removed_render.wait(3)
        finally:
            pipe.send_text('next draft\r')

    with create_pipe_input() as pipe:
        editor = TaskInput(input=pipe, output=DummyOutput(), attachments=lambda: pending)
        editor.session.app.after_render += lambda _: rendered(editor)
        worker = Thread(target=registered, daemon=True)
        worker.start()
        try:
            assert editor.read() == 'next draft'
        finally:
            worker.join(timeout=4)
    assert observed[0] == '› [Image #1] '
    assert removed_render.is_set()
    assert '› ' in observed


def test_running_prompt_preserves_pasted_image_when_run_finishes():
    from threading import Event
    from genesisai.app.run_queue import RunQueue

    pasted = Event()
    pending = []
    part = clipboard_image()
    runs = RunQueue()
    def paste():
        pending.append({'name': part.name, 'width': part.width, 'height': part.height})
        pasted.set()
        return part

    with create_pipe_input() as pipe:
        editor = TaskInput(input=pipe, output=DummyOutput(), paste=paste, attachments=lambda: pending)
        try:
            runs.emit('tool_start', {'name': 'read_files'})
            runs.start(lambda: {'status': 'completed' if pasted.wait(5) else 'failed'})
            result = editor.read_running(runs, lambda *_: pipe.send_text('\x1bv'), 'draft text')
            assert result == (None, 'draft text')
            assert runs.finish()['status'] == 'completed'
            assert len(pending) == 1
        finally:
            pasted.set()
            runs.close()


def test_escape_closes_command_palette():
    assert run_input(['\x1b'], palette=True) == ''


@pytest.mark.parametrize('width', [48, 80, 120])
def test_compact_header_and_confirmation_render_at_terminal_width(width):
    stream = StringIO()
    view = CliView(Console(file=stream, width=width, force_terminal=False))
    view.render_home(snapshot().workspace, [])
    view.render_confirmation('run_commands', {'target': 'D:/project/workspace', 'command': ['python', '-m', 'unittest']})
    text = stream.getvalue()
    assert 'GenesisAI' in text and 'unittest' in text
    assert text.count('D:/project/workspace') == 2


def test_confirmation_menu_returns_one_frozen_action(monkeypatch):
    import genesisai.app.terminal_view as terminal
    view = CliView(Console(file=StringIO()))
    view.bind_session(snapshot(), {'status': 'awaiting_confirmation', 'pending': [{'id': 'c1'}]})
    monkeypatch.setattr(terminal, 'is_interactive', lambda _: True)
    monkeypatch.setattr(terminal, 'select', lambda *a, **k: 0)
    assert view.prompt() == '/approve'


def test_running_prompt_keeps_editable_draft_across_progress_and_completion():
    from threading import Event
    from genesisai.app.run_queue import RunQueue

    typed = Event()
    observed = []
    runs = RunQueue()
    with create_pipe_input() as pipe:
        editor = TaskInput(input=pipe, output=DummyOutput())
        def action():
            runs.emit('tool_start', {'name': 'run_commands'})
            assert typed.wait(5)
            return {'status': 'completed'}

        def render(kind, payload):
            observed.append(kind)
            pipe.send_text('more')

        def edited(buffer):
            if buffer.text == 'draft more':
                typed.set()

        editor.session.default_buffer.on_text_changed += edited
        try:
            runs.start(action)
            assert editor.read_running(runs, render, 'draft ') == (None, 'draft more')
            assert runs.finish()['status'] == 'completed'
            assert observed == ['tool_start']
        finally:
            typed.set()
            runs.close()


def test_streaming_queue_keeps_preview_and_delivers_explicit_progress_once():
    from genesisai.app.run_queue import RunQueue

    runs = RunQueue()
    output = []
    def render(kind, payload):
        output.append((kind, payload))

    try:
        runs.emit('stream_token', {'text': 'a\nb\nc\nfirst'})
        runs.emit('stream_token', {'text': ' line\nsecond '})
        runs.emit('stream_token', {'text': 'line'})
        runs.drain(render)
        assert not output and runs.preview == 'b\nc\nfirst line\nsecond line'
        runs.emit('assistant_progress', {'text': 'a\nb\nc\nfirst line\nsecond line'})
        runs.emit('tool_start', {'name': 'read_files'})
        runs.drain(render)
        assert output == [
            ('assistant_progress', {'text': 'a\nb\nc\nfirst line\nsecond line'}),
            ('tool_start', {'name': 'read_files'}),
        ]
        assert not runs.preview
    finally:
        runs.close()


def test_stream_updates_preview_without_erasing_editor(monkeypatch):
    from threading import Event
    from genesisai.app import command_input
    from genesisai.app.run_queue import RunQueue

    handoffs = []
    original = command_input.run_in_terminal
    def handoff(render):
        handoffs.append(True)
        return original(render)
    monkeypatch.setattr(command_input, 'run_in_terminal', handoff)

    runs = RunQueue()
    finished = Event()
    frames = []
    with create_pipe_input() as pipe:
        editor = TaskInput(input=pipe, output=DummyOutput())
        def after_render(app):
            if runs.preview and (not frames or frames[-1] != runs.preview):
                frames.append(runs.preview)
                if len(frames) == 3:
                    finished.set()
                else:
                    runs.emit('stream_token', {'text': '文'})

        editor.session.app.after_render += after_render
        try:
            runs.emit('stream_token', {'text': '中'})
            runs.start(lambda: {'status': 'completed' if finished.wait(4) else 'failed'})
            assert editor.read_running(runs, lambda *_: None, 'draft') == (None, 'draft')
            assert runs.finish()['status'] == 'completed'
            assert frames == ['中', '中文', '中文文']
            assert handoffs == []
        finally:
            finished.set()
            runs.close()

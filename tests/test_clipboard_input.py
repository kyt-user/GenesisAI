"""剪贴板草稿沿用现有 CLI 图片与队列的生命周期。"""

import base64
import io
from concurrent.futures import wait
from threading import Event
from types import SimpleNamespace

from PIL import Image
import pytest
from rich.console import Console

from genesisai.app import cli, terminal_view
from genesisai.core.media.images import prepare_image
from genesisai.shared.context_config import ContextConfig
from genesisai.shared.messages import Response, content_text, image_parts
from genesisai.shared.paths import application_home
from context_helpers import latest_user_input
from session_helpers import persisted_sessions
from test_multimodal_runtime import visual_model


def picture(color='red'):
    raw = io.BytesIO()
    Image.new('RGBA', (4, 3), color).save(raw, format='PNG')
    return prepare_image(raw.getvalue(), 'clipboard.png', ContextConfig())


@pytest.fixture(autouse=True)
def synchronous_cli(monkeypatch):
    monkeypatch.setattr(cli.sys.stdin, 'isatty', lambda: False)
    monkeypatch.setattr(cli, 'load_settings', lambda _: None)


@pytest.mark.parametrize('text', ['', 'describe the screenshot'])
def test_pasted_image_reaches_model_and_is_consumed_after_registration(tmp_path, monkeypatch, text):
    image = picture()
    model = visual_model(Response(content='seen'))
    monkeypatch.setattr(cli, 'read_clipboard', lambda config: image)
    monkeypatch.setattr(cli, 'build_model', lambda _: (model, False))
    entered = []

    def prompt(view):
        if not entered:
            entered.append(True)
            assert not persisted_sessions()
            assert view.paste_clipboard() is image
            assert not persisted_sessions()
            assert len(view.attachment_summary()) == 1
            return text or '/send'
        assert view.attachment_summary() == []
        return '/exit'

    monkeypatch.setattr(cli.CliView, 'prompt', prompt)
    assert cli.main(['--workspace', str(tmp_path)]) == 0
    assert len(model.contexts) == 1
    message = latest_user_input(model.contexts[0])
    part, = image_parts(message.content)
    assert model.image_resolver(part) == 'data:image/png;base64,' + base64.b64encode(image.data).decode()
    if text:
        assert text in content_text(message.content)
    data, = persisted_sessions()
    assert data['status'] == 'completed'


def test_pasting_then_exiting_does_not_activate_model_or_persist_image(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, 'read_clipboard', lambda config: picture())
    monkeypatch.setattr(cli, 'build_model', lambda *_: pytest.fail('Pasting must not activate a model'))

    def prompt(view):
        view.paste_clipboard()
        assert len(view.attachment_summary()) == 1
        return '/exit'

    monkeypatch.setattr(cli.CliView, 'prompt', prompt)
    assert cli.main(['--workspace', str(tmp_path)]) == 0
    assert not persisted_sessions()
    assert not (application_home() / 'assets' / 'images').exists()


def test_model_activation_failure_retains_pasted_image_and_text_for_retry(tmp_path, monkeypatch):
    image = picture()
    model = visual_model(Response(content='retried'))
    attempts = []
    monkeypatch.setattr(cli, 'read_clipboard', lambda config: image)

    def build(_):
        attempts.append(True)
        if len(attempts) == 1:
            raise ValueError('model setup fixture')
        return model, False

    monkeypatch.setattr(cli, 'build_model', build)
    prompts = []

    def prompt(view):
        prompts.append(True)
        if len(prompts) == 1:
            view.paste_clipboard()
            return 'inspect screenshot'
        if len(prompts) == 2:
            assert view.draft == 'inspect screenshot'
            assert len(view.attachment_summary()) == 1
            return view.draft
        assert view.attachment_summary() == []
        return '/exit'

    monkeypatch.setattr(cli.CliView, 'prompt', prompt)
    assert cli.main(['--workspace', str(tmp_path)]) == 0
    assert len(attempts) == 2
    assert len(model.contexts) == 1
    message = latest_user_input(model.contexts[0])
    assert content_text(message.content) == 'inspect screenshot'
    part, = image_parts(message.content)
    assert model.image_resolver(part) == 'data:image/png;base64,' + base64.b64encode(image.data).decode()


def test_new_session_clears_unsent_clipboard_draft(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, 'read_clipboard', lambda config: picture())
    monkeypatch.setattr(cli, 'build_model', lambda *_: pytest.fail('No message was submitted'))
    entered = []

    def prompt(view):
        if not entered:
            entered.append(True)
            view.paste_clipboard()
            return '/new'
        assert view.attachment_summary() == []
        return '/exit'

    monkeypatch.setattr(cli.CliView, 'prompt', prompt)
    assert cli.main(['--workspace', str(tmp_path)]) == 0
    assert not persisted_sessions()


def test_clipboard_draft_obeys_active_model_attachment_budget(tmp_path, monkeypatch):
    image = picture()
    model = visual_model(Response(content='ready'))
    model.context_config = {'max_pending_image_bytes': image.storage_bytes - 1}
    monkeypatch.setattr(cli, 'build_model', lambda _: (model, False))
    received = []

    def read(config):
        received.append(config)
        return image

    monkeypatch.setattr(cli, 'read_clipboard', read)
    entered = []

    def prompt(view):
        if not entered:
            entered.append(True)
            return 'hello'
        with pytest.raises(ValueError, match='配额'):
            view.paste_clipboard()
        assert view.attachment_summary() == []
        return '/exit'

    monkeypatch.setattr(cli.CliView, 'prompt', prompt)
    assert cli.main(['--workspace', str(tmp_path)]) == 0
    assert received[0].max_pending_image_bytes == image.storage_bytes - 1


def test_running_clipboard_image_is_frozen_in_queue_while_new_draft_remains(tmp_path, monkeypatch):
    entered, release = Event(), Event()
    first_image, draft_image = picture('red'), picture('blue')
    clipboard = iter([first_image, draft_image])
    monkeypatch.setattr(cli, 'read_clipboard', lambda config: next(clipboard))

    def first(messages):
        entered.set()
        assert release.wait(15)
        return Response(content='first complete')

    model = visual_model(first, Response(content='image complete'))
    monkeypatch.setattr(cli, 'build_model', lambda _: (model, False))
    monkeypatch.setattr(cli.sys.stdin, 'isatty', lambda: True)
    monkeypatch.setattr(cli, 'is_interactive', lambda _: True)
    monkeypatch.setattr(cli.onboarding, 'env_key', lambda _: 'fixture')
    prompts, queueing, receipts = [], [], []

    def receipt(view, count, *, queued=False):
        receipts.append((count, queued))

    def prompt(view):
        prompts.append(True)
        if len(prompts) == 1:
            return 'start work'
        assert len(view.attachment_summary()) == 1
        return '/exit'

    def running(view, runs, render, draft):
        assert entered.wait(15)
        if not queueing:
            queueing.append(True)
            assert view.paste_clipboard() is first_image
            return 'describe queued screenshot', ''
        if not release.is_set():
            assert runs.pending[0].images == (first_image,)
            assert view.attachment_summary() == []
            assert view.paste_clipboard() is draft_image
            release.set()
        assert wait([runs.future], timeout=15).done
        return None, draft

    monkeypatch.setattr(cli.CliView, 'prompt', prompt)
    monkeypatch.setattr(cli.CliView, 'render_image_receipt', receipt)
    monkeypatch.setattr(cli.CliView, '_get_input', lambda view: SimpleNamespace(
        read_running=running.__get__(view)))
    try:
        assert cli.main(['--workspace', str(tmp_path)]) == 0
    finally:
        release.set()
    assert len(model.contexts) == 2
    assert receipts == [(1, True), (1, False)]
    message = latest_user_input(model.contexts[-1])
    assert content_text(message.content) == 'describe queued screenshot'
    part, = image_parts(message.content)
    assert model.image_resolver(part) == 'data:image/png;base64,' + base64.b64encode(first_image.data).decode()


def test_view_input_uses_current_clipboard_and_attachment_callbacks(monkeypatch):
    options = {}

    def make_input(history, **kwargs):
        options.update(kwargs)
        return object()

    monkeypatch.setattr(terminal_view, 'TaskInput', make_input)
    view = terminal_view.CliView(Console(file=io.StringIO()))
    view._get_input()
    assert options['paste']() is None
    assert options['attachments']() == []
    assert options['remove_attachment']() is None
    view.paste_clipboard = lambda: 'new clipboard text'
    view.attachment_summary = lambda: [{'name': 'clipboard.png'}]
    view.remove_attachment = lambda: 'removed image'
    assert options['paste']() == 'new clipboard text'
    assert options['attachments']() == [{'name': 'clipboard.png'}]
    assert options['remove_attachment']() == 'removed image'

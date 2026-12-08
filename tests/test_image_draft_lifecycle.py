"""图片草稿在登记前移出输入区，仅在登记失败时恢复。"""

import base64
import io
from concurrent.futures import wait
from threading import Event, current_thread, main_thread
from types import SimpleNamespace

import pytest
from rich.console import Console

from genesisai.app import cli
from genesisai.app.attachments import Attachments
from genesisai.app.terminal_view import CliView
from genesisai.shared.context_config import ContextConfig
from genesisai.shared.messages import Response, content_text, image_parts
from context_helpers import latest_user_input
from test_clipboard_input import picture
from test_multimodal_runtime import visual_model


@pytest.fixture
def interactive_cli(monkeypatch):
    monkeypatch.setattr(cli.sys.stdin, 'isatty', lambda: True)
    monkeypatch.setattr(cli, 'is_interactive', lambda _: True)
    monkeypatch.setattr(cli, 'load_settings', lambda _: None)
    monkeypatch.setattr(cli.onboarding, 'env_key', lambda _: 'fixture')


@pytest.mark.parametrize('outcome', ['registered', 'before_registration', 'after_registration'])
def test_async_submission_preserves_new_draft_and_restores_only_unregistered_images(
    tmp_path, monkeypatch, interactive_cli, outcome,
):
    entered, release = Event(), Event()
    sent, newer = picture('red'), picture('blue')
    clipboard = iter([sent, newer])
    model = visual_model(Response(content='seen'))
    monkeypatch.setattr(cli, 'read_clipboard', lambda _: next(clipboard))
    monkeypatch.setattr(cli, 'build_model', lambda _: (model, False))
    original_start = cli.Runner.start
    starts, prompts, receipts = [], [], []

    def start(runner, request, *, on_registered=None):
        starts.append(request)
        if len(starts) == 1:
            entered.set()
            assert release.wait(15)
            if outcome == 'before_registration':
                raise OSError('registration fixture')
        result = original_start(runner, request, on_registered=on_registered)
        if len(starts) == 1 and outcome == 'after_registration':
            raise OSError('post-registration fixture')
        return result

    def receipt(view, count, *, queued=False):
        assert current_thread() is main_thread()
        receipts.append((count, queued))

    def prompt(view):
        prompts.append(True)
        if len(prompts) == 1:
            view.paste_clipboard()
            return '/send'
        if len(prompts) == 2:
            expected = 2 if outcome == 'before_registration' else 1
            assert len(view.attachment_summary()) == expected
            assert view.draft == 'new text in progress'
            assert view.remove_attachment() is newer
            if outcome == 'before_registration':
                assert receipts == []
                return '/send'
        assert view.attachment_summary() == []
        return '/exit'

    def running(view, runs, render, draft):
        assert entered.wait(15)
        if not release.is_set():
            assert view.attachment_summary() == []
            assert view.paste_clipboard() is newer
            release.set()
        assert wait([runs.future], timeout=15).done
        return None, 'new text in progress'

    monkeypatch.setattr(cli.Runner, 'start', start)
    monkeypatch.setattr(CliView, 'prompt', prompt)
    monkeypatch.setattr(CliView, 'render_image_receipt', receipt)
    monkeypatch.setattr(CliView, '_get_input', lambda view: SimpleNamespace(
        read_running=running.__get__(view)))
    try:
        assert cli.main(['--workspace', str(tmp_path)]) == 0
    finally:
        release.set()
    assert receipts == [(1, False)]
    assert len(model.contexts) == 1
    message = latest_user_input(model.contexts[0])
    part, = image_parts(message.content)
    assert base64.b64decode(model.image_resolver(part).split(',', 1)[1]) == sent.data
    assert '[Image #' not in content_text(message.content)


def test_pending_registration_does_not_attach_same_image_to_next_queue_item(
    tmp_path, monkeypatch, interactive_cli,
):
    entered, release = Event(), Event()
    image = picture()
    model = visual_model(Response(content='seen'), Response(content='followup'))
    monkeypatch.setattr(cli, 'read_clipboard', lambda _: image)
    monkeypatch.setattr(cli, 'build_model', lambda _: (model, False))
    original_start = cli.Runner.start
    starts, prompts, running_prompts = [], [], []

    def start(runner, request, *, on_registered=None):
        starts.append(request)
        if len(starts) == 1:
            entered.set()
            assert release.wait(15)
        return original_start(runner, request, on_registered=on_registered)

    def prompt(view):
        prompts.append(True)
        if len(prompts) == 1:
            view.paste_clipboard()
            return 'describe this image'
        assert view.attachment_summary() == []
        return '/exit'

    def running(view, runs, render, draft):
        assert entered.wait(15)
        running_prompts.append(True)
        if len(running_prompts) == 1:
            assert view.attachment_summary() == []
            return 'followup text only', ''
        if not release.is_set():
            assert runs.pending[0].images == ()
            release.set()
        assert wait([runs.future], timeout=15).done
        return None, draft

    monkeypatch.setattr(cli.Runner, 'start', start)
    monkeypatch.setattr(CliView, 'prompt', prompt)
    monkeypatch.setattr(CliView, '_get_input', lambda view: SimpleNamespace(
        read_running=running.__get__(view)))
    try:
        assert cli.main(['--workspace', str(tmp_path)]) == 0
    finally:
        release.set()
    assert len(starts) == 2
    assert starts[0].images == (image,)
    assert starts[1] == 'followup text only'
    message = latest_user_input(model.contexts[-1])
    assert content_text(message.content) == 'followup text only'
    assert not image_parts(message.content)


def test_preparing_worker_failure_returns_image_to_input(tmp_path, monkeypatch, interactive_cli):
    image = picture()
    monkeypatch.setattr(cli, 'read_clipboard', lambda _: image)
    monkeypatch.setattr(cli, 'build_model', lambda _: (visual_model(), False))
    prompts = []

    def prompt(view):
        prompts.append(True)
        if len(prompts) == 1:
            view.paste_clipboard()
            return '/send'
        assert len(view.attachment_summary()) == 1
        assert view.remove_attachment() is image
        return '/exit'

    def prepare(view, snapshot, data):
        assert view.attachment_summary() == []
        raise OSError('prepare worker fixture')

    monkeypatch.setattr(CliView, 'prompt', prompt)
    monkeypatch.setattr(CliView, 'prepare_run', prepare)
    assert cli.main(['--workspace', str(tmp_path)]) == 0


@pytest.mark.parametrize('restore', [True, False])
def test_unregistered_images_reserve_budget_and_settle_without_losing_new_draft(restore):
    first, second = picture('red'), picture('blue')
    config = SimpleNamespace(max_pending_image_bytes=first.storage_bytes + second.storage_bytes)
    draft = Attachments()
    draft.add_image(first, config)
    submitted = draft.request('submitted')
    draft.consume(submitted.images, reserve=True)
    assert draft.summary() == []
    draft.add_image(second, config)
    with pytest.raises(ValueError, match='配额'):
        draft.add_image(first, config)
    draft.finish_submission(submitted.images, restore=restore)
    assert draft.request('').images == ((first, second) if restore else (second,))
    assert draft.remove_last() is second
    draft.add_image(second, config)


def test_restoration_keeps_deliberate_repeat_pastes():
    image = picture()
    draft = Attachments()
    draft.add_image(image, ContextConfig())
    submitted = draft.request('submitted')
    draft.consume(submitted.images, reserve=True)
    draft.add_image(image, ContextConfig())
    draft.finish_submission(submitted.images, restore=True)
    assert draft.request('').images == (image, image)


def test_image_receipts_are_single_plain_lines():
    output = io.StringIO()
    view = CliView(Console(file=output, width=120))
    view.render_progress('image_submitted', {'count': 2})
    view.render_image_receipt(1, queued=True)
    assert output.getvalue().splitlines() == [
        '已提交 [Image #1] [Image #2]',
        '已排队 [Image #1]',
    ]

"""真实 CLI 调度下的队列转插入与投递失败保护，不访问模型服务。"""

from io import StringIO
import json
from threading import Event
from types import SimpleNamespace

import pytest
from rich.console import Console

from genesisai.app.terminal_view import CliView
from genesisai.shared.messages import Response, UserInput
from genesisai.shared.paths import application_home
from genesisai.shared.run_control import SteeringInbox
from session_helpers import persisted_sessions
from test_acceptance import FakeModel, call, response


def configure_cli(monkeypatch, model):
    import genesisai.app.cli as cli
    # 模拟模型也会经过交互凭据检查，显式提供测试值，避免依赖其他用例留下的环境。
    monkeypatch.setenv('DEEPSEEK_API_KEY', 'offline-steering-fixture')
    monkeypatch.setattr(cli, 'load_environment', lambda *args: None)
    sink = StringIO()
    console = Console(file=sink, width=160, force_terminal=False)
    view = CliView(console)
    monkeypatch.setattr(cli, 'Console', lambda **_: console)
    monkeypatch.setattr(cli, 'CliView', lambda _: view)
    monkeypatch.setattr(cli, 'is_interactive', lambda _: True)
    monkeypatch.setattr(cli.sys.stdin, 'isatty', lambda: True)
    monkeypatch.setattr(cli, 'build_model', lambda *args, **kwargs: (model, False))
    monkeypatch.setattr(cli, 'DesktopPet', lambda: SimpleNamespace(
        update=lambda *_: None, say=lambda *_: None, close=lambda: None, toggle=lambda: None))
    monkeypatch.setattr(view, '_get_input', lambda: None)
    return cli, view, sink


def test_latest_queue_item_moves_into_same_run_and_is_not_started_twice(tmp_path, monkeypatch):
    entered, release = Event(), Event()
    def first(_):
        entered.set()
        assert release.wait(5)
        return Response(content='原来的问候。')
    model = FakeModel(first, Response(content='Hello.'), Response(content='独立任务已答复。'))
    cli, view, sink = configure_cli(monkeypatch, model)
    idle = iter(['请写一句问候', '/exit'])
    monkeypatch.setattr(view, 'prompt', lambda: next(idle))
    commands = iter(['独立新任务', '改用英文问候', '/steer'])
    moved_ids = []

    def running(runs, render):
        assert entered.wait(3)
        command = next(commands, None)
        if command == '/steer':
            assert [item.text for item in runs.pending] == ['独立新任务', '改用英文问候']
            moved_ids.append(runs.pending[-1].id)
        if command is None:
            if not release.is_set():
                assert [item.text for item in runs.pending] == ['独立新任务']
                assert runs.inbox.peek()[0]['request'].text == '改用英文问候'
                release.set()
            runs.future.result(timeout=5)
            runs.drain(render)
        return command

    monkeypatch.setattr(view, 'prompt_running', running)
    try:
        assert cli.main(['--workspace', str(tmp_path / 'work')]) == 0
    finally:
        release.set()
    data, = persisted_sessions()
    assert [item['content'] for item in data['messages'] if item['role'] == 'user'] == [
        '请写一句问候', '改用英文问候', '独立新任务',
    ], sink.getvalue()
    assert len(data['history']) == 1
    assert data['history'][0]['answer'] == 'Hello.'
    assert data['answer'] == '独立任务已答复。'
    journal = application_home() / 'logs' / f"{data['id']}.jsonl"
    records = [json.loads(line) for line in journal.read_text(encoding='utf-8').splitlines()]
    started_ids = [row['payload']['queue_id'] for row in records if row['event'] == 'queue_start']
    assert len(started_ids) == 1 and moved_ids[0] not in started_ids
    assert '补充已收到' in sink.getvalue()


@pytest.mark.parametrize('queued', [False, True])
@pytest.mark.parametrize('failure', ['closed', 'persistence'])
def test_rejected_delivery_keeps_original_draft_or_queue(tmp_path, monkeypatch, queued, failure):
    entered, release = Event(), Event()
    def first(_):
        entered.set()
        assert release.wait(5)
        return Response(content='本次结束。')
    model = FakeModel(first, Response(content='排队任务仍可正常执行。'))
    cli, view, sink = configure_cli(monkeypatch, model)
    idle = iter(['请写一句问候', '/exit'])
    def idle_prompt():
        command = next(idle)
        if command == '/exit' and not queued:
            assert view.draft == '保留这条补充'
        return command
    monkeypatch.setattr(view, 'prompt', idle_prompt)
    commands = iter(['保留这条补充', '/steer'] if queued else ['/steer 保留这条补充'])
    submit = SteeringInbox.submit
    if failure == 'persistence':
        def reject(self, request, message_id=None, **options):
            if request.text == '保留这条补充':
                raise OSError('模拟持久化失败')
            return submit(self, request, message_id, **options)
        monkeypatch.setattr(SteeringInbox, 'submit', reject)

    def running(runs, render):
        assert entered.wait(3)
        command = next(commands, None)
        if command and command.startswith('/steer') and failure == 'closed':
            assert runs.inbox.seal_if_empty()
        if command is None:
            if not release.is_set():
                assert [item.text for item in runs.pending] == (['保留这条补充'] if queued else [])
                assert not runs.inbox.peek()
                if not queued:
                    assert view.draft == '保留这条补充'
                release.set()
            runs.future.result(timeout=5)
            runs.drain(render)
        return command

    monkeypatch.setattr(view, 'prompt_running', running)
    try:
        assert cli.main(['--workspace', str(tmp_path / 'work')]) == 0
    finally:
        release.set()
    shown = sink.getvalue()
    assert '未插入' in shown
    assert ('原消息仍在队列中' if queued else '文字草稿和附件已保留') in shown
    data, = persisted_sessions()
    users = [item['content'] for item in data['messages'] if item['role'] == 'user']
    assert users == ['请写一句问候', *(['保留这条补充'] if queued else [])]


@pytest.mark.parametrize('waiting', ['question', 'approval', 'finish_race'])
def test_steering_replaces_waiting_task_without_answering_or_approving_old_action(tmp_path, monkeypatch, waiting):
    entered, release = Event(), Event()
    def first(_):
        entered.set()
        if waiting == 'finish_race':
            assert release.wait(5)
        if waiting == 'approval':
            return response(call('editor', {'operation': 'create', 'path': 'must_not_exist.txt',
                                            'content': 'old plan', 'source_refs': []}))
        return response(call('ask_user', {'question': '旧问题：请选择要写入的文件'}))
    model = FakeModel(first, Response(content='已改为只做说明。'))
    cli, view, sink = configure_cli(monkeypatch, model)
    idle = iter(['请处理这项任务', *([] if waiting == 'finish_race' else ['/steer 改为只做说明，不写入']), '/exit'])
    monkeypatch.setattr(view, 'prompt', lambda: next(idle))
    injected = []
    def running(runs, render):
        assert entered.wait(3)
        if waiting == 'finish_race' and not injected:
            injected.append(True)
            release.set()
            assert runs.future.result(timeout=5)['status'] == 'awaiting_input'
            return '/steer 改为只做说明，不写入'
        runs.future.result(timeout=5)
        runs.drain(render)
        return None
    monkeypatch.setattr(view, 'prompt_running', running)
    try:
        assert cli.main(['--workspace', str(tmp_path / 'work')]) == 0
    finally:
        release.set()
    data, = persisted_sessions()
    assert data['status'] == 'completed' and not data['pending'], sink.getvalue()
    assert data['answer'] == '已改为只做说明。'
    assert [item['content'] for item in data['messages'] if item['role'] == 'user'] == [
        '请处理这项任务', '改为只做说明，不写入',
    ]
    assert not data['history']
    assert not (tmp_path / 'work' / 'must_not_exist.txt').exists()
    assert len(model.contexts) == 2
    if waiting == 'finish_race':
        assert '旧问题：请选择要写入的文件' not in sink.getvalue()


def test_interrupted_steering_with_pending_inbox_does_not_auto_restart(tmp_path, monkeypatch):
    model = FakeModel(response(call('ask_user', {'question': '请选择目标'})))
    cli, view, sink = configure_cli(monkeypatch, model)
    commands = iter(['请处理这项任务', '/steer 先核对实际结果', '/exit'])
    monkeypatch.setattr(view, 'prompt', lambda: next(commands))
    def running(runs, render):
        runs.future.result(timeout=5)
        runs.drain(render)
        return None
    monkeypatch.setattr(view, 'prompt_running', running)
    calls = []
    def interrupted(runner):
        calls.append(True)
        assert len(calls) == 1, '执行结果未知时不应自动循环唤醒'
        return runner.status('interrupted', '存在结果不确定的调用，补充已保存。')
    monkeypatch.setattr(cli.Runner, 'steer', interrupted)
    assert cli.main(['--workspace', str(tmp_path / 'work')]) == 0
    assert calls == [True]
    data, = persisted_sessions()
    assert data['status'] == 'interrupted'
    assert len(model.contexts) == 1
    assert '补充已保存' in sink.getvalue()


@pytest.mark.parametrize('waiting', ['question', 'approval'])
@pytest.mark.parametrize('cancel_path', ['finish_race', 'exit_race', 'idle'])
def test_terminal_cancel_seals_inbox_and_reports_unapplied_message(tmp_path, monkeypatch, waiting, cancel_path):
    entered, release = Event(), Event()
    def first(_):
        entered.set()
        assert release.wait(5)
        if waiting == 'approval':
            return response(call('editor', {'operation': 'create', 'path': 'must_not_exist.txt',
                                            'content': 'old plan', 'source_refs': []}))
        return response(call('ask_user', {'question': '旧问题'}))
    cli, view, sink = configure_cli(monkeypatch, FakeModel(first))
    commands = iter(['请处理任务', *(['/cancel'] if cancel_path == 'idle' else []), '/exit'])
    queues = []
    def idle_prompt():
        command = next(commands)
        if command == '/cancel':
            queues[0].inbox.submit(UserInput('已接收但未应用的补充'))
        return command
    monkeypatch.setattr(view, 'prompt', idle_prompt)
    def running(runs, render):
        queues.append(runs)
        assert entered.wait(3)
        release.set()
        assert runs.future.result(timeout=5)['status'] == (
            'awaiting_confirmation' if waiting == 'approval' else 'awaiting_input')
        if cancel_path != 'idle':
            runs.request_steering(UserInput('已接收但未应用的补充'))
            if cancel_path == 'exit_race':
                return '/exit'
            runs.control.cancel()
        return None
    monkeypatch.setattr(view, 'prompt_running', running)
    try:
        assert cli.main(['--workspace', str(tmp_path / 'work')]) == 0
    finally:
        release.set()
    data, = persisted_sessions()
    inbox_path = application_home() / 'steering' / data['id'] / (data['run_id'] + '.json')
    inbox = json.loads(inbox_path.read_text(encoding='utf-8'))
    assert data['status'] == 'cancelled'
    assert inbox['closed'] and [item['state'] for item in inbox['entries']] == ['pending']
    assert '1 条补充已保存但未应用' in data['answer']
    assert '1 条补充已保存但未应用' in sink.getvalue()
    assert not (tmp_path / 'work' / 'must_not_exist.txt').exists()


def test_cancel_restored_session_closes_pending_inbox_without_model_credentials(tmp_path, monkeypatch):
    from genesisai.core.persistence.session import Session
    from genesisai.core.persistence.steering import load_steering_inbox
    model = FakeModel(response(call('ask_user', {'question': '旧问题'})))
    cli, view, sink = configure_cli(monkeypatch, model)
    commands = iter(['请处理任务', '/exit'])
    monkeypatch.setattr(view, 'prompt', lambda: next(commands))
    def running(runs, render):
        runs.future.result(timeout=5)
        runs.drain(render)
        return None
    monkeypatch.setattr(view, 'prompt_running', running)
    workspace = tmp_path / 'work'
    assert cli.main(['--workspace', str(workspace)]) == 0
    data, = persisted_sessions()
    store = Session(application_home(), data['id'])
    inbox = load_steering_inbox(store, store.record.run_id)
    inbox.submit(UserInput('上次已收到的补充'))
    def forbidden_credentials(*args, **kwargs):
        pytest.fail('本地取消不能依赖模型或凭据')
    monkeypatch.setattr(cli, 'build_model', forbidden_credentials)
    monkeypatch.delenv('DEEPSEEK_API_KEY')
    assert not cli.onboarding.env_key('deepseek')
    commands = iter(['/cancel', '/exit'])
    assert cli.main(['--workspace', str(workspace), '--session', data['id']]) == 0
    final, = persisted_sessions()
    saved = load_steering_inbox(store, store.record.run_id)
    assert final['status'] == 'cancelled' and saved.closed and len(saved.peek()) == 1
    assert '1 条补充已保存但未应用' in final['answer']

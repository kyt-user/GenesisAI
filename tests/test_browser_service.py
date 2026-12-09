"""浏览器由单一宿主持有，任务登记、结束撤权与预算快照经过真实服务验证。"""

import json
import threading
import time
import uuid

import pytest

from genesisai.app import browser_runtime
from genesisai.app.service import ApplicationService
from genesisai.app.scheduler import Scheduler
from genesisai.core.browser.broker import BrowserBroker
from genesisai.core.persistence.locking import HostLock
from genesisai.core.persistence.session import Session
from genesisai.shared.messages import Response
from genesisai.shared.request_budget import SharedBudget
from genesisai.shared.security import ToolError
from test_acceptance import FakeModel
from test_application_service import EchoModel, GateModel, tool
from test_browser_bridge import BROWSER, EXTENSION, ExtensionPeer


pytestmark = pytest.mark.local_service


@pytest.fixture
def host(tmp_path):
    hosts = []
    def create(factory=EchoModel, *, root=None):
        service = ApplicationService(root or tmp_path / ('root-' + str(len(hosts))), workspace=tmp_path / 'workspace',
                                     model_factory=factory, runtime_options={'providers': [], 'seconds': 30}, start_scheduler=False)
        service.browser_broker.extension_ids = frozenset({EXTENSION})
        hosts.append(service)
        return service
    yield create
    for service in reversed(hosts):
        service.close()


def send(service, operation, payload, session_id=None):
    command = {'request_id': uuid.uuid4().hex, 'operation': operation, 'payload': payload}
    if session_id:
        command['session_id'] = session_id
    return service.submit(command)


def create_session(service):
    return send(service, 'create_session', {'permission_mode': 'user'})['result']['session_id']


def finished(service, receipt):
    deadline = time.monotonic() + 12
    while time.monotonic() < deadline:
        latest = service.receipt(receipt['request_id'])
        actor = service._actors.get(latest['session_id'])
        if latest['status'] not in {'accepted', 'queued', 'running'} and not (actor and actor.busy):
            return latest
        time.sleep(.02)
    pytest.fail('服务指令未结束：' + json.dumps(service.receipt(receipt['request_id']), ensure_ascii=False))


def test_broker_lifetime_and_repeated_close_do_not_touch_new_host(host):
    first = host()
    path = first.root / 'browser' / 'endpoint.json'
    assert path.is_file()
    with pytest.raises(RuntimeError):
        with HostLock(first.root):
            pass
    first.close()
    assert not path.exists()
    second = host(root=first.root)
    current = path.read_bytes()
    first.close()
    assert path.read_bytes() == current
    assert second.browser_broker is not None


@pytest.mark.parametrize('failure_stage', ['broker', 'scheduler'])
def test_partial_initialization_cleans_broker_and_releases_host(tmp_path, monkeypatch, failure_stage):
    created = []
    class FailingBroker(BrowserBroker):
        def start(self, **kwargs):
            created.append(self)
            super().start(**kwargs)
            if failure_stage == 'broker':
                raise RuntimeError('fixture startup failure')
            return self
    monkeypatch.setattr(browser_runtime, 'BrowserBroker', FailingBroker)
    if failure_stage == 'scheduler':
        def failed_scheduler_start(self):
            raise RuntimeError('fixture scheduler startup failure')
        monkeypatch.setattr(Scheduler, 'start', failed_scheduler_start)
    root = tmp_path / 'partial'
    with pytest.raises(RuntimeError, match='startup failure'):
        ApplicationService(root, workspace=tmp_path / 'work')
    assert created and created[0]._server is None
    assert not (root / 'browser' / 'endpoint.json').exists()
    with HostLock(root):
        pass


def test_close_failure_releases_host_and_does_not_repeat_cleanup(host, monkeypatch):
    service = host()
    broker = service.browser_broker
    original, calls = broker.close, []
    def failing_close():
        calls.append(True)
        original()
        raise RuntimeError('fixture shutdown failure')
    monkeypatch.setattr(broker, 'close', failing_close)
    with pytest.raises(RuntimeError, match='部分组件关闭异常'):
        service.close()
    assert service.browser_broker is None
    service.close()
    assert len(calls) == 1
    with HostLock(service.root):
        pass


def test_run_is_registered_with_actual_goal_before_first_model_and_tool(host):
    holder, observed = {}, []
    class InspectModel:
        model = 'registration-fixture'
        def stream_chat(self, messages, **kwargs):
            service = holder['service']
            listing = service.browser_broker._session_list()
            assert len(listing) == 1
            observed.append(listing[0])
            actor = service._actors[listing[0]['session_id']]
            assert actor.binding.runtime.browser.broker is service.browser_broker
            assert actor.binding.runtime.browser.tabs(listing[0]['session_id'], listing[0]['run_id'])['authorization_required']
            yield Response(content='你好。')
    service = holder['service'] = host(InspectModel)
    session = create_session(service)
    result = finished(service, send(service, 'submit', {'text': '你好，请使用当前项目名称问候。'}, session))
    assert result['result']['status'] == 'completed'
    assert observed[0]['goal'] == '你好，请使用当前项目名称问候。'
    assert not service.browser_broker._session_list()


def test_completed_run_revokes_actual_extension_grant(host):
    gate, entered = threading.Event(), threading.Event()
    service = host(lambda: GateModel(gate, entered))
    session = create_session(service)
    receipt = send(service, 'submit', {'text': '你好'}, session)
    assert entered.wait(5)
    run = service.snapshot(session)['session']['run_id']
    peer = ExtensionPeer(service.browser_broker)
    try:
        assert peer.grant(session, run)['ok']
        assert service.browser_broker.target(session, run, BROWSER, 7)
        gate.set()
        assert finished(service, receipt)['result']['status'] == 'completed'
        with pytest.raises(ToolError) as revoked:
            service.browser_broker.target(session, run, BROWSER, 7)
        assert revoked.value.error_type == 'browser_not_authorized'
        assert not service.browser_broker._session_list()
        with pytest.raises(ToolError):
            service._actors[session].binding.runtime.browser.tabs(session, run)
    finally:
        peer.close()


@pytest.mark.parametrize('kind', ['approval', 'question'])
def test_waiting_user_preserves_grant_until_explicit_cancellation(host, kind):
    step = tool('editor', {'operation': 'create', 'path': 'pending.py', 'content': 'value = 1\n'}, 'wait-editor') if kind == 'approval' else tool('ask_user', {'question': '选择哪一种？'}, 'wait-question')
    service = host(lambda: FakeModel(step, Response(content='完成')))
    session = create_session(service)
    finished(service, send(service, 'submit', {'text': '你好'}, session))
    state = service.snapshot(session)['session']
    assert state['status'] == ('awaiting_confirmation' if kind == 'approval' else 'awaiting_input')
    peer = ExtensionPeer(service.browser_broker)
    try:
        assert peer.grant(session, state['run_id'])['ok']
        assert service.browser_broker.target(session, state['run_id'], BROWSER, 7)
        cancelled = finished(service, send(service, 'cancel', {'run_id': state['run_id']}, session))
        assert cancelled['result']['status'] == 'cancelled'
        with pytest.raises(ToolError):
            service.browser_broker.target(session, state['run_id'], BROWSER, 7)
    finally:
        peer.close()


def test_interrupted_run_registration_is_restored_without_recovery_write(host, tmp_path):
    root = tmp_path / 'saved-root'
    store = Session(root, workspace=tmp_path / 'saved-work')
    store.record.apply(run_id='run_saved_fixture', status='running')
    store.record.run_runtime['objective'] = '核对昨天的页面操作，不重放未知动作'
    store.commit()
    revision = store.revision
    service = host(root=root)
    assert Session.inspect(root, store.id)[1] == revision
    listing = service.browser_broker._session_list()
    assert listing[0]['goal'] == '核对昨天的页面操作，不重放未知动作'
    browser_runtime.finished(service, store.id, 'run_saved_fixture', 'interrupted')
    assert service.browser_broker._session_list() == listing
    assert service.snapshot(store.id)['session']['recovery_required']


def test_unhandled_runner_exception_revokes_grant_but_preserves_unknown_state(host, monkeypatch):
    service = host(lambda: FakeModel(tool('ask_user', {'question': '继续吗？'}, 'pending-question'), Response(content='已按回答完成。')))
    session = create_session(service)
    finished(service, send(service, 'submit', {'text': '你好'}, session))
    state = service.snapshot(session)['session']
    peer = ExtensionPeer(service.browser_broker)
    try:
        assert peer.grant(session, state['run_id'])['ok']
        original_answer = service._actors[session].binding.runner.answer
        def crashed_answer(text):
            raise RuntimeError('fixture unexpected action failure')
        monkeypatch.setattr(service._actors[session].binding.runner, 'answer', crashed_answer)
        result = finished(service, send(service, 'answer', {'run_id': state['run_id'], 'call_id': state['pending_question']['call_id'], 'text': '继续'}, session))
        assert result['status'] == 'failed'
        assert service.snapshot(session)['session']['status'] == 'awaiting_input'
        with pytest.raises(ToolError):
            service.browser_broker.target(session, state['run_id'], BROWSER, 7)
        observed = []
        def explicit_answer(text):
            # 显式回答重新登记原运行，但旧标签页授权已经失效，需用户再次选择。
            assert service.browser_broker.tabs(session, state['run_id'])['authorization_required']
            assert peer.grant(session, state['run_id'])['ok']
            observed.append(True)
            return original_answer(text)
        monkeypatch.setattr(service._actors[session].binding.runner, 'answer', explicit_answer)
        resumed = finished(service, send(service, 'answer', {'run_id': state['run_id'], 'call_id': state['pending_question']['call_id'], 'text': '继续'}, session))
        assert resumed['result']['status'] == 'completed' and observed == [True]
    finally:
        peer.close()


def test_failed_model_run_releases_registration(host):
    service = host(lambda: FakeModel(RuntimeError('fixture model failure')))
    session = create_session(service)
    result = finished(service, send(service, 'submit', {'text': '你好'}, session))
    assert result['result']['status'] == 'failed'
    assert not service.browser_broker._session_list()


def test_request_budget_snapshot_separates_known_retained_and_baseline_without_writing(host):
    service = host()
    session = create_session(service)
    assert service.snapshot(session)['session']['request_budget'] == {}
    ledger = SharedBudget(service.root / 'request_budgets.sqlite3')
    ledger.create_scope('fixture-budget', tokens=1000, initial={'charged_tokens': 90})
    ledger.reserve('fixture-budget', 'known', 100)
    ledger.settle('fixture-budget', 'known', 25)
    ledger.reserve('fixture-budget', 'unknown', 60)
    meter = ledger.settle('fixture-budget', 'unknown', None)
    store = Session(service.root, session)
    store.record.run_runtime['request_budget'] = meter
    store.commit()
    revision = store.revision
    value = service.snapshot(session)['session']['request_budget']
    assert value['known_usage_tokens'] == 25
    assert value['retained_tokens'] == 60
    assert value['baseline_tokens'] == 90
    assert value['charged_tokens'] == 175 and value['unknown_usage_calls'] == 1
    assert 'pending' not in value and 'path' not in value
    assert Session.inspect(service.root, session)[1] == revision


def test_service_recovers_preserved_crash_endpoint_under_host_lock(host, tmp_path):
    root = tmp_path / 'crash-endpoint'
    old = BrowserBroker(root).start()
    path = root / 'browser' / 'endpoint.json'
    prior = path.read_bytes()
    old._server.shutdown()
    old._server.server_close()
    old._server = None
    service = host(root=root)
    current = path.read_bytes()
    assert current != prior
    preserved = list(path.parent.glob('endpoint.stale.*.json'))
    assert len(preserved) == 1 and preserved[0].read_bytes() == prior
    old.close()
    assert path.read_bytes() == current
    assert service.browser_broker is not None


def test_delayed_old_broker_event_cannot_write_after_host_close(host):
    service = host()
    broker = service.browser_broker
    attempting, delivered = threading.Event(), threading.Event()
    def late_event():
        attempting.set()
        broker.emit('browser_granted', None, {'fixture': 'late'})
        delivered.set()
    with service._condition:
        thread = threading.Thread(target=late_event)
        thread.start()
        assert attempting.wait(2)
        # 卸载时清掉对象身份；已进入回调但仍等锁的旧事件必须被丢弃。
        browser_runtime.close(service)
    assert delivered.wait(3)
    thread.join(3)
    version = service.journal.version()
    service.close()
    broker.emit('browser_granted', None, {'fixture': 'after-close'})
    assert service.journal.version() == version

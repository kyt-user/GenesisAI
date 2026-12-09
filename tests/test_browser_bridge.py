"""真实本机 TCP/stdio 与受管工具链路；浏览器端是明确标记的离线协议替身。"""
import io
import json
import os
from pathlib import Path
import socket
import struct
import threading
import time

import pytest

from genesisai.core.browser.broker import BrowserBroker, Peer
from genesisai.core.browser.installation import activate, diagnose, prepare
from genesisai.core.browser.native_host import bridge
from genesisai.core.browser.protocol import MAX_FRAME, PROTOCOL, encode, origin, read_frame
from genesisai.core.browser.tool_service import BrowserToolService
from genesisai.shared.security import ToolError

CONNECT = socket.socket.connect
EXTENSION = 'a' * 32
BROWSER = 'browser_' + 'a' * 32


def observation(tab=7):
    return {'browser_id': BROWSER, 'tab_id': tab, 'page_version': 'document:1',
            'url': 'https://example.com/app', 'title': '离线页面协议替身',
            'observed_at': '2026-12-09T00:00:00.000Z',
            'viewport': {'width': 800, 'height': 600, 'device_pixel_ratio': 1},
            'scroll': {'x': 0, 'y': 0}, 'elements': [], 'text': '离线测试正文', 'elements_truncated': False}


class ExtensionPeer:
    """只模拟扩展协议回执，不声称附加了真实 Chrome 或 Edge。"""
    def __init__(self, broker, handler=None, *, token=None, extension=EXTENSION):
        endpoint = json.loads((broker.root / 'endpoint.json').read_text(encoding='utf-8'))
        self.socket = socket.create_connection(('127.0.0.1', endpoint['port']))
        self.stream = self.socket.makefile('rb')
        self.write_lock = threading.Lock()
        self.pending, self.commands = {}, []
        self.handler = handler or self.default_result
        self.send({'type': 'hello', 'protocol': PROTOCOL, 'browser_id': BROWSER, 'extension_id': extension,
                   'browser_version': 'offline-protocol-test', 'token': endpoint['token'] if token is None else token})
        self.hello = read_frame(self.stream)
        self.thread = None
        if self.hello.get('type') == 'hello_ack':
            self.thread = threading.Thread(target=self.read, daemon=True)
            self.thread.start()

    def send(self, value):
        with self.write_lock:
            self.socket.sendall(encode(value))

    @staticmethod
    def default_result(message):
        data = ({'released': True, 'browser_id': BROWSER, 'tab_id': message['arguments']['tab_id']}
                if message['operation'] == 'release' else observation(message['arguments']['tab_id']))
        return {'type': 'result', 'id': message['id'], 'ok': True, 'data': data}

    def read(self):
        try:
            while message := read_frame(self.stream):
                if message.get('type') == 'ui_result':
                    event, result = self.pending[message['id']]
                    result.update(message); event.set()
                elif message.get('type') == 'command':
                    self.commands.append(message)
                    result = self.handler(message)
                    if result is not None:
                        self.send(result)
        except (OSError, EOFError):
            pass

    def ui(self, operation, **values):
        identity = str(len(self.pending))
        event, result = threading.Event(), {}
        self.pending[identity] = (event, result)
        self.send({'type': 'ui_request', 'id': identity, 'operation': operation, **values})
        assert event.wait(3), '离线扩展未收到 UI 回执'
        return result

    def grant(self, session='session_test', run='run_test', tab=7):
        return self.ui('grant', session_id=session, run_id=run, tab_id=tab,
                       grant_id='grant_' + str(tab) + '_' + 'b' * 20,
                       url='https://example.com/app', title='离线页面协议替身')

    def close(self):
        try:
            self.socket.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        if self.thread:
            self.thread.join(2)
        self.stream.close(); self.socket.close()


@pytest.fixture
def broker(tmp_path, monkeypatch):
    broker = BrowserBroker(tmp_path / 'application', extension_ids=(EXTENSION,)).start()
    allowed = broker._server.server_address
    def connect_local_only(connection, address):
        assert address == allowed, '测试不允许任何外部网络连接'
        return CONNECT(connection, address)
    monkeypatch.setattr(socket.socket, 'connect', connect_local_only)
    broker.register_session('session_test', 'run_test', '离线协议验收任务')
    try:
        yield broker
    finally:
        broker.close()


@pytest.fixture
def peer(broker):
    peer = ExtensionPeer(broker)
    assert peer.grant()['ok']
    try:
        yield peer
    finally:
        peer.close()


def test_bounded_frames_short_reads_and_invalid_json():
    class ShortReads(io.BytesIO):
        def read(self, size=-1):
            return super().read(min(size, 2))
    assert read_frame(ShortReads(encode({'text': '中文'}))) == {'text': '中文'}
    for raw in (b'{"a":1,"a":2}', b'{"a":NaN}', b'[]', b'\xff'):
        with pytest.raises(ToolError):
            read_frame(io.BytesIO(struct.pack('=I', len(raw)) + raw))
    with pytest.raises(ToolError, match='长度超限'):
        read_frame(io.BytesIO(struct.pack('=I', MAX_FRAME + 1)))
    with pytest.raises(EOFError):
        read_frame(io.BytesIO(struct.pack('=I', 20) + b'{}'))


def test_origins_reject_internal_pages_and_embedded_credentials():
    assert origin('https://Example.com:443/path?q=1') == 'https://example.com'
    for url in ('chrome://settings', 'file:///private', 'https://user:password@example.com', 'https://example.com:bad'):
        with pytest.raises(ToolError):
            origin(url)


def test_materials_do_not_activate_or_register_host(tmp_path):
    root, directory = tmp_path / 'application', tmp_path / 'installation'
    launcher = tmp_path / 'host.exe'; launcher.write_bytes(b'offline-test-only')
    result = prepare(directory, root, EXTENSION, executable=launcher)
    assert not result['installed'] and result['activation_required']
    assert not (root / 'browser' / 'allowed_extensions.json').exists()
    assert 'Policies' not in (directory / 'chrome-native-host.reg').read_text(encoding='utf-16')
    assert 'HKEY_CURRENT_USER' in (directory / 'chrome-native-host.reg').read_text(encoding='utf-16')
    assert prepare(directory, root, EXTENSION, executable=launcher) == result
    activated = activate(directory)
    assert activated['registry_modified'] is False and activated['tab_access_granted'] is False
    assert json.loads((root / 'browser' / 'allowed_extensions.json').read_text()) == [EXTENSION]
    assert 'token' not in json.dumps(diagnose(root))
    with pytest.raises(ToolError, match='未覆盖'):
        prepare(directory, root, 'b' * 32, executable=launcher)


def test_endpoint_never_overwrites_existing_file(tmp_path):
    root = tmp_path / 'application'; (root / 'browser').mkdir(parents=True)
    endpoint = root / 'browser' / 'endpoint.json'; endpoint.write_text('已有内容', encoding='utf-8')
    broker = BrowserBroker(root)
    with pytest.raises(FileExistsError):
        broker.start()
    broker.close()
    assert endpoint.read_text(encoding='utf-8') == '已有内容'
    assert broker._server is None


def test_stale_endpoint_recovery_preserves_original_and_rejects_active(tmp_path):
    root = tmp_path / 'application'
    first = BrowserBroker(root).start()
    path = first.root / 'endpoint.json'
    original = path.read_bytes()
    second = BrowserBroker(root)
    try:
        with pytest.raises(ToolError) as active:
            second.start(recover_stale=True)
        assert active.value.error_type == 'browser_endpoint_active'
        assert path.read_bytes() == original
    finally:
        first.close()
    path.write_bytes(original)
    try:
        second.start(recover_stale=True)
        assert path.read_bytes() != original
        preserved = list(path.parent.glob('endpoint.stale.*.json'))
        assert len(preserved) == 1 and preserved[0].read_bytes() == original
    finally:
        second.close()
    assert preserved[0].exists()


def test_stale_endpoint_recovery_refuses_unknown_content(tmp_path):
    root = tmp_path / 'application'; (root / 'browser').mkdir(parents=True)
    path = root / 'browser' / 'endpoint.json'; path.write_text('用户原始内容', encoding='utf-8')
    with pytest.raises(ToolError, match='原文件已保留'):
        BrowserBroker(root).start(recover_stale=True)
    assert path.read_text(encoding='utf-8') == '用户原始内容'


def test_stopped_reader_has_bounded_send_and_releases_write_lock(monkeypatch):
    monkeypatch.setattr('genesisai.core.browser.broker.SEND_TIMEOUT', .15)
    listener = socket.socket(); listener.bind(('127.0.0.1', 0)); listener.listen(1)
    address = listener.getsockname()
    def connect_local_only(connection, target):
        assert target == address, '测试不允许任何外部网络连接'
        return CONNECT(connection, target)
    monkeypatch.setattr(socket.socket, 'connect', connect_local_only)
    sender = socket.create_connection(address)
    receiver, _ = listener.accept(); listener.close()
    sender.setblocking(False)
    sender.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 4096)
    receiver.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
    peer = Peer(BROWSER, EXTENSION, 'offline-stopped-reader', sender)
    started = time.monotonic()
    try:
        with pytest.raises(OSError):
            for _ in range(10):
                peer.send({'body': 'x' * 900000})
        assert time.monotonic() - started < 3
        assert peer.write_lock.acquire(timeout=.1)
        peer.write_lock.release()
    finally:
        sender.close(); receiver.close()


def test_broker_close_unblocks_native_peer_waiting_for_partial_frame(broker):
    connection = socket.create_connection(broker._server.server_address)
    connection.sendall(b'\x01')
    started = time.monotonic()
    broker.close()
    assert time.monotonic() - started < 2
    connection.close()


@pytest.mark.parametrize('alteration', [{'token': 'incorrect'}, {'extension': 'b' * 32}])
def test_handshake_requires_token_and_explicit_extension(broker, alteration):
    peer = ExtensionPeer(broker, **alteration)
    try:
        assert peer.hello['type'] == 'connection_error'
        assert not broker.tabs('session_test', 'run_test')['tabs']
    finally:
        peer.close()


def test_grant_is_bound_to_exact_session_and_run(broker, peer):
    assert len(broker.tabs('session_test', 'run_test')['tabs']) == 1
    assert broker.tabs('other', 'run_test')['authorization_required']
    assert not peer.grant('missing_session')['ok']
    with pytest.raises(ToolError, match='明确授权'):
        broker.request('session_test', 'other_run', 'a', 'observe', {'browser_id': BROWSER, 'tab_id': 7})
    assert not peer.commands
    assert 'grant_id' not in broker.tabs('session_test', 'run_test')['tabs'][0]


def test_request_receipt_deduplicates_and_rejects_different_payload(broker, peer):
    args = {'browser_id': BROWSER, 'tab_id': 7}
    first = broker.request('session_test', 'run_test', 'read', 'observe', args)
    assert broker.request('session_test', 'run_test', 'read', 'observe', args) == first
    assert len(peer.commands) == 1
    with pytest.raises(ToolError) as error:
        broker.request('session_test', 'run_test', 'read', 'click', {**args, 'page_version': 'document:1', 'element_id': 'element_0'})
    assert error.value.error_type == 'duplicate_call_id'


def test_cross_origin_and_stale_target_do_not_look_successful(broker, peer):
    args = {'browser_id': BROWSER, 'tab_id': 7, 'page_version': 'document:1'}
    with pytest.raises(ToolError) as error:
        broker.request('session_test', 'run_test', 'navigate', 'navigate', {**args, 'url': 'https://other.example/'})
    assert error.value.error_type == 'browser_origin_grant' and not peer.commands
    peer.handler = lambda message: {'type': 'result', 'id': message['id'], 'ok': False,
                                   'error': {'code': 'browser_stale_observation', 'message': '页面版本变化', 'executed': False}}
    with pytest.raises(ToolError) as stale:
        broker.request('session_test', 'run_test', 'click', 'click', {**args, 'element_id': 'element_0'})
    assert stale.value.error_type == 'browser_stale_observation' and stale.value.executed is False


def test_unknown_action_timeout_is_never_resent(broker, peer):
    peer.handler = lambda _: None
    args = {'browser_id': BROWSER, 'tab_id': 7, 'page_version': 'document:1', 'element_id': 'element_0'}
    for _ in range(2):
        with pytest.raises(ToolError) as error:
            broker.request('session_test', 'run_test', 'uncertain', 'click', args, timeout=.05)
        assert error.value.error_type == 'unknown_execution'
    assert len(peer.commands) == 1


def test_revoke_and_task_end_remove_grants(broker, peer):
    assert peer.ui('revoke', tab_id=7)['ok']
    assert broker.tabs('session_test', 'run_test')['authorization_required']
    assert peer.grant()['ok']
    broker.release_session('session_test', 'run_test')
    assert broker.tabs('session_test', 'run_test')['authorization_required']
    assert not peer.grant()['ok']


def test_tool_service_cannot_register_or_revive_finished_run(broker):
    service = BrowserToolService(broker)
    assert service.tabs('session_test', 'run_test')['authorization_required']
    broker.release_session('session_test', 'run_test')
    for session, run in [('session_test', 'run_test'), ('new', 'new')]:
        with pytest.raises(ToolError) as absent:
            service.tabs(session, run)
        assert absent.value.error_type == 'browser_session'
    assert not broker._session_list()


def test_default_catalog_browser_routes_honor_read_only_and_no_network():
    from genesisai.core.tools.registry import ToolRegistry
    from genesisai.core.tools.selection import select_tools
    registry = ToolRegistry()
    state = {'capability_routes': ['browser'], 'constraints': {}}
    names = lambda value: {item.name for item in select_tools(registry.values(), value, token_budget=100000)}
    assert {'browser_tabs', 'browser_observe', 'browser_action'} <= names(state)
    for constraints in ({'read_only': True}, {'network_forbidden': True}):
        offered = names({**state, 'constraints': constraints})
        assert 'browser_action' not in offered
        assert {'browser_tabs', 'browser_observe'} <= offered


def test_closed_broker_cannot_accept_late_grants_or_session_registration(broker, peer):
    connection = broker._peers[BROWSER]
    broker.close()
    assert not broker._session_list()
    with pytest.raises(ToolError):
        broker.register_session('session_test', 'run_test', '不允许复活')
    with pytest.raises(ToolError):
        broker._grant(connection, {'tab_id': 7, 'session_id': 'session_test', 'run_id': 'run_test',
                                  'grant_id': 'a' * 20, 'url': 'https://example.com/app'})
    assert not connection.grants


def test_native_stdio_bridge_authenticates_without_sending_token_to_extension(broker):
    read_in, write_in = os.pipe(); read_out, write_out = os.pipe()
    incoming = os.fdopen(read_in, 'rb', buffering=0); sender = os.fdopen(write_in, 'wb', buffering=0)
    receiver = os.fdopen(read_out, 'rb', buffering=0); outgoing = os.fdopen(write_out, 'wb', buffering=0)
    errors = []
    def run():
        try:
            bridge(incoming, outgoing, broker.root.parent, EXTENSION)
        except Exception as exc:
            errors.append(type(exc).__name__)
        finally:
            outgoing.close()
    thread = threading.Thread(target=run, daemon=True); thread.start()
    try:
        sender.write(encode({'type': 'hello', 'protocol': 1, 'browser_id': BROWSER, 'browser_version': 'stdio-test'}))
        hello = read_frame(receiver)
        assert hello['type'] == 'hello_ack' and 'token' not in json.dumps(hello)
        sender.write(encode({'type': 'ui_request', 'id': 'sessions', 'operation': 'sessions'}))
        response = read_frame(receiver)
        assert response['ok'] and response['data']['sessions'][0]['session_id'] == 'session_test'
    finally:
        sender.close(); thread.join(3)
        incoming.close(); receiver.close(); outgoing.close()
    assert not thread.is_alive() and not errors


def test_tools_use_host_owned_broker_and_preserve_real_sources(broker, peer, tmp_path):
    from genesisai.core.persistence.session import Session
    from genesisai.core.tools.registry import ToolRegistry
    from genesisai.core.tools.tool_runtime import ToolRuntime
    from genesisai.shared.security import Access
    from test_upgrade_p2_p6 import execute
    workspace = tmp_path / 'workspace'; workspace.mkdir()
    store = Session(tmp_path / 'state', workspace=workspace)
    output = tmp_path / 'output'
    store.record.apply(grants=[str(workspace)], output=str(output), run_id='run_test'); store.commit()
    runtime = ToolRuntime(store, Access([workspace], output, store.root, workspace_root=workspace),
                          providers=[], permission_mode='auto', registry=ToolRegistry())
    runtime.browser = BrowserToolService(broker)
    broker.register_session(store.id, 'run_test', '真实工具工作进程的离线协议验收')
    try:
        discovered = execute(runtime, 'discover_tools', {'query': 'browser', 'limit': 10}, 'discover_browser')
        assert discovered['ok'], discovered
        assert all(name in json.dumps(discovered) for name in ('browser_tabs', 'browser_observe', 'browser_action'))
        tabs = execute(runtime, 'browser_tabs', {})
        assert tabs['ok'] and tabs['data']['authorization_required'], tabs
        assert peer.ui('revoke', tab_id=7)['ok']
        assert peer.grant(store.id, 'run_test')['ok']
        observed = execute(runtime, 'browser_observe', {'browser_id': BROWSER, 'tab_id': 7})
        assert observed['ok'], observed
        assert observed['data']['untrusted_content'] and observed['data']['source_refs'][0] in store.record.sources
        action = execute(runtime, 'browser_action', {'browser_id': BROWSER, 'tab_id': 7, 'page_version': 'document:1',
            'request': {'operation': 'click', 'element_id': 'element_0'}})
        assert action['ok'], action
        assert len(peer.commands) == 2
        invalid = execute(runtime, 'browser_action', {'browser_id': BROWSER, 'tab_id': 7, 'page_version': 'document:1',
            'request': {'operation': 'evaluate', 'script': 'unexpected'}}, 'unknown_action')
        assert not invalid['ok'] and invalid['error']['execution_state'] == 'not_started'
        assert len(peer.commands) == 2
    finally:
        runtime.close()

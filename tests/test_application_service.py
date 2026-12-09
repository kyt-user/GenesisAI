"""真实 Runner 与多客户端 HTTP 验收，不让状态读取触发恢复或重复执行。"""

from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import threading
import time
from urllib.request import Request
import uuid

import pytest

from genesisai.app.client import ServiceClient, ServiceClientError
from genesisai.app.server import ServiceHandler, ServiceHTTPServer, service_token
from genesisai.app.service import ApplicationService
from genesisai.app.service_journal import ServiceError
from genesisai.core.persistence.locking import HostLock
from genesisai.core.persistence.session import Session
from genesisai.shared.messages import Response, ToolCall
from genesisai.shared.run_control import current_run
from test_acceptance import FakeModel


pytestmark = pytest.mark.local_service
TOKEN = 'test-service-token-' + 'x' * 32


class EchoModel:
    model = 'fixture-echo'

    def stream_chat(self, messages, **kwargs):
        text = next((item.content for item in reversed(messages) if item.role == 'user'), '')
        yield Response(content='已收到：' + str(text))


class GateModel:
    model = 'fixture-gate'

    def __init__(self, gate, entered):
        self.gate, self.entered = gate, entered
        self.calls = 0

    def stream_chat(self, messages, **kwargs):
        self.calls += 1
        if self.calls == 1:
            self.entered.set()
            while not self.gate.wait(.02):
                current_run.get().raise_if_interrupted()
        yield Response(content='已完成这轮问答。')


@pytest.fixture
def host(tmp_path):
    values = []

    def start(factory=EchoModel):
        root = tmp_path / ('app-' + str(len(values)))
        service = ApplicationService(root, workspace=tmp_path / ('work-' + str(len(values))),
                                     model_factory=factory, runtime_options={'providers': [], 'max_rounds': 8, 'seconds': 30})
        server = ServiceHTTPServer(service, port=0, token=TOKEN)
        thread = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': .02}, daemon=True)
        thread.start()
        client = ServiceClient('http://127.0.0.1:' + str(server.server_address[1]), TOKEN)
        values.append((service, server, thread))
        return service, client

    yield start
    for service, server, thread in reversed(values):
        server.shutdown()
        server.server_close()
        thread.join(5)
        service.close()


def create(client, mode='auto'):
    return client.command('create_session', {'permission_mode': mode})['result']['session_id']


def wait_receipt(client, receipt, timeout=15):
    deadline = time.monotonic() + timeout
    while receipt['status'] in {'accepted', 'queued', 'running'} and time.monotonic() < deadline:
        time.sleep(.03)
        receipt = client.request('/requests/' + receipt['request_id'])
    assert receipt['status'] == 'succeeded', receipt
    return receipt


def tool(name, arguments, identity):
    return Response(tool_calls=[ToolCall(identity, name, json.dumps(arguments))], finish_reason='tool_calls')


def test_two_clients_share_session_and_idempotent_submit(host):
    service, first = host()
    second = ServiceClient(first.endpoint, TOKEN)
    sid = create(first)
    identity = uuid.uuid4().hex
    with ThreadPoolExecutor(max_workers=2) as pool:
        receipts = list(pool.map(lambda client: client.command('submit', {'text': '你好'}, session_id=sid, request_id=identity), [first, second]))
    wait_receipt(first, receipts[0])
    snapshots = [client.request('/sessions/' + sid)['session'] for client in (first, second)]
    assert snapshots[0] == snapshots[1]
    assert snapshots[0]['status'] == 'completed', snapshots[0]
    assert len([item for item in snapshots[0]['messages'] if item['role'] == 'user']) == 1
    with pytest.raises(ServiceClientError) as conflict:
        second.command('submit', {'text': '不同内容'}, session_id=sid, request_id=identity)
    assert conflict.value.status == 409
    assert len(service._actors) == 1


def test_reads_and_disconnect_do_not_recover_or_cancel_running_session(host):
    gate, entered = threading.Event(), threading.Event()
    service, client = host(lambda: GateModel(gate, entered))
    sid = create(client)
    receipt = client.command('submit', {'text': '你好'}, session_id=sid)
    assert entered.wait(5)
    before, revision = Session.inspect(service.root, sid)
    first_version = client.request('/state')['version']
    for _ in range(3):
        assert client.request('/sessions/' + sid)['session']['status'] == 'running'
    assert Session.inspect(service.root, sid)[1] == revision
    endpoint = client.endpoint
    del client
    second = ServiceClient(endpoint, TOKEN)
    gate.set()
    # 重建客户端模拟界面关闭后重新连接，不共享任何运行对象。
    wait_receipt(second, receipt)
    events = second.events(first_version, wait=0)
    assert any(item['type'] == 'session_changed' for item in events['events'])
    assert second.request('/sessions/' + sid)['session']['status'] == 'completed'


def test_queue_is_shared_and_remove_is_durable(host):
    gate, entered = threading.Event(), threading.Event()
    service, first = host(lambda: GateModel(gate, entered))
    second = ServiceClient(first.endpoint, TOKEN)
    sid = create(first)
    running = first.command('submit', {'text': '你好'}, session_id=sid)
    assert entered.wait(5)
    queued = second.command('submit', {'text': '第二条消息'}, session_id=sid)
    queue = first.request('/sessions/' + sid)['session']['queue']
    assert queue[0]['request_id'] == queued['request_id']
    second.command('queue_remove', {'request_id': queued['request_id']}, session_id=sid)
    assert first.request('/requests/' + queued['request_id'])['status'] == 'cancelled'
    gate.set()
    wait_receipt(first, running)


def test_competing_approvals_execute_exact_pending_call_once(host):
    factory = lambda: FakeModel(tool('editor', {'operation': 'create', 'path': 'approved.py', 'content': 'print(1)'}, 'write_once'), Response(content='已创建。'))
    service, first = host(factory)
    sid = create(first, 'user')
    started = wait_receipt(first, first.command('submit', {'text': '你好'}, session_id=sid))
    view = first.request('/sessions/' + sid)['session']
    assert view['status'] == 'awaiting_confirmation', (started, view)
    pending = view['pending_confirmation']
    payload = {'run_id': view['run_id'], 'call_id': pending['call_id'], 'digest': pending['digest'], 'approve': True}
    clients = [first, ServiceClient(first.endpoint, TOKEN)]
    def approve(client):
        try:
            return client.command('approve', payload, session_id=sid)
        except ServiceClientError as exc:
            return exc
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(approve, clients))
    accepted = [item for item in results if isinstance(item, dict)]
    assert len(accepted) == 1, results
    assert [item.status for item in results if isinstance(item, ServiceClientError)] == [409]
    wait_receipt(first, accepted[0])
    state, _ = Session.inspect(service.root, sid)
    assert (Path(state['workspace']) / 'approved.py').read_text(encoding='utf-8') == 'print(1)'
    assert len([item for item in state['changes'] if item['operation'] == 'create']) == 1
    with pytest.raises(ServiceClientError):
        first.command('approve', payload, session_id=sid)


def test_question_binding_and_answer_sync(host):
    service, first = host(lambda: FakeModel(tool('ask_user', {'question': '选哪个？', 'options': ['甲', '乙']}, 'question_one'), Response(content='已收到选择。')))
    sid = create(first)
    wait_receipt(first, first.command('submit', {'text': '你好'}, session_id=sid))
    view = first.request('/sessions/' + sid)['session']
    assert view['pending_question'] == {'call_id': 'question_one', 'prompt': '选哪个？', 'choices': ['甲', '乙']}
    second = ServiceClient(first.endpoint, TOKEN)
    with pytest.raises(ServiceClientError):
        second.command('answer', {'run_id': view['run_id'], 'call_id': 'wrong', 'text': '甲'}, session_id=sid)
    wait_receipt(second, second.command('answer', {'run_id': view['run_id'], 'call_id': 'question_one', 'text': '甲'}, session_id=sid))
    assert first.request('/sessions/' + sid)['session']['status'] == 'completed'


def test_steering_and_cancellation_use_same_run_control(host):
    gate, entered = threading.Event(), threading.Event()
    service, first = host(lambda: GateModel(gate, entered))
    sid = create(first)
    receipt = first.command('submit', {'text': '你好'}, session_id=sid)
    assert entered.wait(5)
    run = first.request('/sessions/' + sid)['session']['run_id']
    first.command('steer', {'run_id': run, 'text': '请简短回答'}, session_id=sid)
    wait_receipt(first, receipt)
    state, _ = Session.inspect(service.root, sid)
    assert state['run_id'] == run
    assert any('请简短回答' in str(item.get('content')) for item in state['messages'])
    # 第二个会话验证取消，避免改变已完成任务的状态。
    entered.clear()
    other = create(first)
    receipt = first.command('submit', {'text': '你好'}, session_id=other)
    assert entered.wait(5)
    run = first.request('/sessions/' + other)['session']['run_id']
    first.command('cancel', {'run_id': run}, session_id=other)
    wait_receipt(first, receipt)
    assert first.request('/sessions/' + other)['session']['status'] == 'cancelled'


def test_auth_origin_host_tls_and_static_boundaries(host):
    service, client = host()
    bad = ServiceClient(client.endpoint, 'wrong-token')
    with pytest.raises(ServiceClientError) as unauthorized:
        bad.request('/state')
    assert unauthorized.value.status == 401
    for header in ({'Origin': 'https://attacker.invalid'}, {'Host': 'attacker.invalid'}):
        request = Request(client.endpoint + '/api/v1/state', headers={'Authorization': 'Bearer ' + TOKEN, **header})
        from urllib.error import HTTPError
        with pytest.raises(HTTPError) as forbidden:
            client.opener.open(request)
        assert forbidden.value.code == 403
    with client.opener.open(client.endpoint + '/') as response:
        assert b'Genesis' in response.read()
        assert "frame-ancestors 'none'" in response.headers['Content-Security-Policy']
    with pytest.raises(ValueError, match='TLS'):
        ServiceHTTPServer(service, host='0.0.0.0', port=0, token=TOKEN)
    with pytest.raises(ValueError, match='HTTPS'):
        ServiceClient('http://192.0.2.1', TOKEN)
    with pytest.raises(RuntimeError):
        with HostLock(service.root):
            pass


def test_event_reconnect_snapshot_and_no_session_crosstalk(host):
    service, first = host()
    one, two = create(first), create(first)
    baseline = first.request('/state')
    wait_receipt(first, first.command('submit', {'text': '会话甲'}, session_id=one))
    wait_receipt(first, first.command('submit', {'text': '会话乙'}, session_id=two))
    events = first.events(baseline['version'], wait=0, server_id=baseline['server_id'])
    assert not events['reset'] and {one, two} <= {item['session_id'] for item in events['events']}
    reset = first.events(events['version'], wait=0, server_id='old-host')
    assert reset['reset'] and len(reset['snapshot']['sessions']) == 2
    assert '会话乙' not in str(first.request('/sessions/' + one)['session']['messages'])


def test_restart_preserves_receipts_and_only_explicit_resume_recovers(tmp_path):
    root, workspace = tmp_path / 'root', tmp_path / 'workspace'
    service = ApplicationService(root, workspace=workspace, model_factory=EchoModel, runtime_options={'providers': []})
    command = {'request_id': 'create-before-restart', 'operation': 'create_session', 'payload': {}}
    sid = service.submit(command)['result']['session_id']
    store = Session(root, sid)
    store.record.status = 'running'
    store.commit()
    assert service.snapshot(sid)['session']['status'] == 'running'
    assert Session.inspect(root, sid)[0]['status'] == 'running'
    service.close()
    recovered = ApplicationService(root, workspace=workspace, model_factory=EchoModel, runtime_options={'providers': []})
    try:
        assert recovered.submit(command)['result']['session_id'] == sid
        assert len(recovered.state()['sessions']) == 1
        assert recovered.snapshot(sid)['session']['recovery_required']
        assert Session.inspect(root, sid)[0]['status'] == 'running'
        assert not recovered._actors
    finally:
        recovered.close()


def test_model_keys_never_reach_snapshots_events_or_errors(host, monkeypatch):
    secret = 'fixture-secret-must-not-leak'
    monkeypatch.setenv('DEEPSEEK_API_KEY', secret)
    service, client = host()
    sid = create(client)
    wait_receipt(client, client.command('submit', {'text': secret}, session_id=sid))
    output = json.dumps([client.request('/state'), client.request('/sessions/' + sid), client.events(0, wait=0)])
    assert secret not in output
    assert service.configuration()['credential_available']


def test_cli_connect_uses_existing_host_for_one_shot(host, monkeypatch, capsys):
    from genesisai.app.cli import main
    service, client = host()
    sid = create(client)
    monkeypatch.setenv('GENESISAI_SERVICE_TOKEN', TOKEN)
    assert main(['--connect', client.endpoint, '--session', sid, '--prompt', '你好']) == 0
    output = capsys.readouterr().out
    assert '已连接' in output and '请求编号' in output and '已收到' in output
    assert len(service.state()['sessions']) == 1
    assert service.snapshot(sid)['session']['status'] == 'completed'


@pytest.mark.parametrize('model,expected', [
    (lambda: FakeModel(RuntimeError('fixture failure')), 2),
    (lambda: FakeModel(tool('ask_user', {'question': '确认需求？'}, 'question_exit')), 3),
])
def test_cli_exit_code_tracks_business_result(host, monkeypatch, capsys, model, expected):
    from genesisai.app.cli import main
    service, client = host(model)
    sid = create(client)
    monkeypatch.setenv('GENESISAI_SERVICE_TOKEN', TOKEN)
    assert main(['--connect', client.endpoint, '--session', sid, '--prompt', '你好']) == expected
    output = capsys.readouterr().out
    if expected == 2:
        assert '[failed]' in output
    else:
        assert service.snapshot(sid)['session']['status'] == 'awaiting_input'
        assert '任务等待用户操作' in output


def test_actual_serve_entry_creates_default_workspace_and_releases_host(tmp_path, monkeypatch, capsys):
    from genesisai.app import cli
    root = tmp_path / 'entry-root'
    monkeypatch.setenv('GENESISAI_HOME', str(root))
    monkeypatch.setattr(cli, 'load_environment', lambda *args, **kwargs: None)
    def stop_after_real_bind(server, **kwargs):
        assert server.server_address[1] > 0
        raise KeyboardInterrupt
    monkeypatch.setattr(ServiceHTTPServer, 'serve_forever', stop_after_real_bind)
    assert cli.main(['--serve', '--port', '0']) == 0
    assert (root / 'workspace').is_dir()
    assert (root / 'service' / 'token').is_file()
    assert '运行服务' in capsys.readouterr().out
    with HostLock(root):
        pass


def test_permission_change_reassembles_runtime_with_current_scope(host):
    service, client = host()
    sid = create(client)
    wait_receipt(client, client.command('submit', {'text': '你好'}, session_id=sid))
    wait_receipt(client, client.command('permissions', {'mode': 'user'}, session_id=sid))
    assert client.request('/sessions/' + sid)['session']['permission_mode'] == 'user'
    wait_receipt(client, client.command('submit', {'text': '再问候一次'}, session_id=sid))
    assert service.snapshot(sid)['session']['status'] == 'completed'
    assert not service._actors[sid].binding.runtime.access.host_access


def test_multiple_queued_messages_have_one_writer(host):
    gate, entered = threading.Event(), threading.Event()
    service, client = host(lambda: GateModel(gate, entered))
    sid = create(client)
    first = client.command('submit', {'text': '第一条问候'}, session_id=sid)
    assert entered.wait(5)
    second = client.command('submit', {'text': '第二条问候'}, session_id=sid)
    assert service._actors[sid].active_request == first['request_id']
    gate.set()
    wait_receipt(client, first)
    wait_receipt(client, second)
    state, _ = Session.inspect(service.root, sid)
    assert state['status'] == 'completed'
    assert [item['content'] for item in state['messages'] if item['role'] == 'user'] == ['第一条问候', '第二条问候']


def test_configuration_is_shared_validated_and_keeps_saved_key(host):
    from genesisai.model.settings import ProviderSettings, load_settings, save_settings
    save_settings(ProviderSettings('deepseek', 'old-model', api_key='saved-private-key'))
    service, first = host()
    second = ServiceClient(first.endpoint, TOKEN)
    first.command('configure', {'provider': 'deepseek', 'model': 'new-model'})
    configuration = second.request('/state')['config']
    assert configuration['model'] == 'new-model' and configuration['credential_available']
    assert 'saved-private-key' not in json.dumps(configuration)
    assert load_settings().api_key == 'saved-private-key'
    with pytest.raises(ServiceClientError) as invalid:
        first.command('configure', {'provider': 'not-a-provider', 'model': 'bad'})
    assert invalid.value.status == 400
    assert load_settings().model == 'new-model'


def test_invalid_approval_digest_never_enters_queue(host):
    service, client = host()
    sid = create(client)
    with pytest.raises(ServiceClientError) as invalid:
        client.command('approve', {'run_id': 'old-run', 'call_id': 'old-call', 'digest': None, 'approve': True}, session_id=sid)
    assert invalid.value.status == 400
    assert not service.snapshot(sid)['session']['queue']


def test_explicit_resume_does_not_replay_unknown_write(tmp_path):
    from genesisai.core.tools.ledger import CallLedger
    from genesisai.shared.ids import uid
    root, workspace = tmp_path / 'root', tmp_path / 'workspace'
    service = ApplicationService(root, workspace=workspace, model_factory=lambda: FakeModel(), runtime_options={'providers': []})
    sid = service.submit({'request_id': 'create', 'operation': 'create_session', 'payload': {}})['result']['session_id']
    store = Session(root, sid)
    store.record.apply(status='running', run_id=uid('run'))
    CallLedger(store).start({'id': 'unknown-write', 'name': 'editor', 'arguments': json.dumps({
        'operation': 'create', 'path': 'must-not-replay.py', 'content': 'bad'})})
    service.close()
    restored = ApplicationService(root, workspace=workspace, model_factory=lambda: FakeModel(), runtime_options={'providers': []})
    try:
        receipt = restored.submit({'request_id': 'resume-once', 'operation': 'resume', 'session_id': sid, 'payload': {}})
        deadline = time.monotonic() + 10
        while receipt['status'] in {'queued', 'running'} and time.monotonic() < deadline:
            time.sleep(.03)
            receipt = restored.receipt(receipt['request_id'])
        assert receipt['status'] == 'succeeded', receipt
        assert receipt['result']['status'] == 'interrupted'
        assert not (workspace / 'must-not-replay.py').exists()
        assert Session.inspect(root, sid)[0]['calls']['unknown-write']['state'] == 'unknown'
    finally:
        restored.close()


def test_interrupted_receipt_is_not_reenqueued_after_restart(tmp_path):
    root = tmp_path / 'root'
    service = ApplicationService(root, model_factory=EchoModel, runtime_options={'providers': []})
    sid = service.submit({'request_id': 'create', 'operation': 'create_session', 'payload': {}})['result']['session_id']
    command = {'request_id': 'uncertain-command', 'operation': 'submit', 'session_id': sid, 'payload': {'text': '你好'}}
    service.journal.claim(command)
    service.journal.update(command['request_id'], 'running')
    service.close()
    restored = ApplicationService(root, model_factory=EchoModel, runtime_options={'providers': []})
    try:
        receipt = restored.submit(command)
        assert receipt['status'] == 'interrupted'
        assert not restored._actors
        assert not restored.snapshot(sid)['session']['messages']
    finally:
        restored.close()


def test_token_creation_preserves_existing_file(tmp_path):
    token, path = service_token(tmp_path)
    assert len(token) >= 32
    assert service_token(tmp_path) == (token, path)
    original = path.read_bytes()
    assert token.encode() in original
    assert path.read_bytes() == original


def test_invalid_command_and_private_static_path_are_bounded(host):
    service, client = host()
    for command in ({'request_id': 'bad', 'operation': [], 'payload': {}},
                    {'request_id': 'bad', 'operation': 'configure', 'payload': {'provider': 'deepseek'}},
                    {'request_id': 'bad', 'operation': 'create_session', 'payload': {'api_key': 'must-not-be-accepted'}}):
        with pytest.raises(ServiceClientError) as invalid:
            client.request('/commands', method='POST', payload=command)
        assert invalid.value.status == 400
    from urllib.error import HTTPError
    with pytest.raises(HTTPError) as missing:
        client.opener.open(Request(client.endpoint + '/../../.env', headers={'Authorization': 'Bearer ' + TOKEN}))
    assert missing.value.code == 404


@pytest.mark.parametrize('during_error_response', [False, True])
def test_browser_aborted_connection_does_not_trigger_second_write(during_error_response):
    handler = object.__new__(ServiceHandler)
    writes = []
    def aborted_response(*args):
        writes.append(args)
        raise ConnectionAbortedError('fixture disconnected')
    def dispatch():
        if during_error_response:
            raise ServiceError('invalid_request', '请求无效。')
        raise ConnectionAbortedError('fixture disconnected')
    handler._dispatch, handler._response = dispatch, aborted_response
    handler._handle()
    assert handler.close_connection
    assert len(writes) == int(during_error_response)


def test_cli_existing_session_permissions_and_new_workspace_are_explicit(host, monkeypatch, tmp_path):
    from genesisai.app.cli import main
    service, client = host()
    sid = create(client)
    monkeypatch.setenv('GENESISAI_SERVICE_TOKEN', TOKEN)
    assert main(['--connect', client.endpoint, '--session', sid, '--permissions', 'user', '--prompt', '你好']) == 0
    assert service.snapshot(sid)['session']['permission_mode'] == 'user'
    monkeypatch.setattr('builtins.input', lambda *args: '/quit')
    workspace = tmp_path / 'new-client-workspace'
    assert main(['--connect', client.endpoint, '--workspace', str(workspace)]) == 0
    assert len(service.state()['sessions']) == 2
    assert any(row['workspace'] == str(workspace.resolve()) for row in service.state()['sessions'])
    assert main(['--connect', client.endpoint, '--session', sid, '--workspace', str(workspace)]) == 2
    assert len(service.state()['sessions']) == 2


def test_idle_permissions_do_not_require_model_credentials(host):
    def unexpected_model():
        raise AssertionError('权限调整不能创建模型客户端')
    service, client = host(unexpected_model)
    sid = create(client)
    wait_receipt(client, client.command('permissions', {'mode': 'user'}, session_id=sid))
    assert service.snapshot(sid)['session']['permission_mode'] == 'user'
    assert service._actors[sid].binding is None


def test_explicit_shutdown_waits_for_writer_and_releases_lock(host):
    gate, entered = threading.Event(), threading.Event()
    service, client = host(lambda: GateModel(gate, entered))
    sid = create(client)
    client.command('submit', {'text': '你好'}, session_id=sid)
    assert entered.wait(5)
    service.close()
    assert not service._actors[sid].thread.is_alive()
    assert Session.inspect(service.root, sid)[0]['status'] == 'cancelled'
    with HostLock(service.root):
        pass


def test_component_close_failure_does_not_retain_host_lock(host, monkeypatch):
    service, client = host()
    sid = create(client)
    wait_receipt(client, client.command('submit', {'text': '你好'}, session_id=sid))
    runtime = service._actors[sid].binding.runtime
    original = runtime.close
    def failed_close():
        original()
        raise RuntimeError('fixture close failure')
    monkeypatch.setattr(runtime, 'close', failed_close)
    with pytest.raises(RuntimeError, match='部分组件关闭异常'):
        service.close()
    with HostLock(service.root):
        pass


def test_client_retries_server_failure_with_identical_request_id(monkeypatch):
    client = ServiceClient('http://127.0.0.1:8765', TOKEN)
    requests = []
    def uncertain_response(path, **kwargs):
        requests.append(kwargs['payload'])
        if len(requests) == 1:
            raise ServiceClientError('internal_error', '未知提交结果', 500)
        return {'status': 'succeeded'}
    monkeypatch.setattr(client, 'request', uncertain_response)
    assert client.command('submit', {'text': '你好'}, session_id='fixture')['status'] == 'succeeded'
    assert requests[0] == requests[1]


def test_interactive_cli_preserves_unknown_server_failure_and_blocks_duplicate(host, monkeypatch, capsys):
    from genesisai.app.cli import main
    service, client = host()
    sid = create(client)
    monkeypatch.setenv('GENESISAI_SERVICE_TOKEN', TOKEN)
    original, accepted = ServiceClient.request, []
    def interrupted_after_accept(self, path, **kwargs):
        response = original(self, path, **kwargs)
        if path == '/commands' and kwargs.get('payload', {}).get('operation') == 'submit' and not accepted:
            accepted.append(response)
            raise ServiceClientError('internal_error', '未知提交结果', 500)
        return response
    monkeypatch.setattr(ServiceClient, 'request', interrupted_after_accept)
    commands = iter(['你好', '这条不得再次提交', '/retry', '/quit'])
    monkeypatch.setattr('builtins.input', lambda *args: next(commands))
    assert main(['--connect', client.endpoint, '--session', sid]) == 0
    assert '上一条提交尚未确认' in capsys.readouterr().out
    wait_receipt(client, accepted[0])
    messages = service.snapshot(sid)['session']['messages']
    assert [item['content'] for item in messages if item['role'] == 'user'] == ['你好']

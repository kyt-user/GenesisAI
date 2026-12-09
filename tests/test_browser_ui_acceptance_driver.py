"""真实本地 HTTP 与 FakeModel 验证验收驱动，不操作浏览器或调用付费模型。"""

import importlib.util
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import time
from types import SimpleNamespace
from urllib.error import HTTPError
from urllib.request import Request, build_opener, ProxyHandler

import pytest

from genesisai.app.client import ServiceClient
from genesisai.core.persistence.locking import HostLock
from genesisai.core.persistence.session import Session
from genesisai.core.prompt.task_protocols import TaskProtocolSelector
from genesisai.core.tools.registry import ToolRegistry
from genesisai.core.tools.selection import allowed_by_constraints
from genesisai.shared.messages import Response, ToolCall
from genesisai.shared.security import ToolError
from test_acceptance import FakeModel


spec = importlib.util.spec_from_file_location('ui_acceptance_driver', Path(__file__).parent / 'manual' / 'run_browser_ui_acceptance.py')
driver = importlib.util.module_from_spec(spec)
spec.loader.exec_module(driver)
pytestmark = pytest.mark.local_service


def arguments(tmp_path, **overrides):
    return SimpleNamespace(**({'root': tmp_path / 'root', 'attempt': 'smoke', 'page_port': 0,
                              'service_port': 0, 'run': False, 'resume': False, 'wait_for_login': False,
                              'token_budget': None, 'stop_file': False} | overrides))


def fetch(url, *, cookie=None, post=False, origin=None):
    headers = {'Cookie': cookie} if cookie else {}
    if origin is not None:
        headers['Origin'] = origin
    request = Request(url, data=b'' if post else None, headers=headers)
    return build_opener(ProxyHandler({})).open(request, timeout=5)


def wait_receipt(service, identity):
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        receipt = service.receipt(identity)
        if receipt['status'] not in {'accepted', 'queued', 'running'}:
            return receipt
        time.sleep(.02)
    pytest.fail('本地 FakeModel 请求未结束')


class FixtureModel(FakeModel):
    provider = 'offline-fixture'
    model = 'fake-no-paid-request'
    image_capability = SimpleNamespace(supported=False, reason='离线夹具', source='test')


def test_full_prepare_run_reconnect_answer_and_no_duplicate(tmp_path):
    args = arguments(tmp_path)
    calls, saved = [], {}
    def factory():
        calls.append(True)
        return FixtureModel(Response(tool_calls=[ToolCall('grant-question', 'ask_user', json.dumps({'question': '请授权测试标签页后回答。'}))]),
                            Response(content='仅离线驱动检查，未完成视觉验收。'))

    def prepare(service, metadata):
        page = metadata['page']
        with fetch(page) as response:
            assert response.headers.get('Set-Cookie') is None
        with fetch(page + 'account') as response:
            assert json.load(response)['signed_in'] is False
        with fetch(page + 'sign-in', post=True, origin=page.rstrip('/')) as response:
            saved['cookie'] = response.headers['Set-Cookie'].split(';')[0]
        with fetch(page + 'account', cookie=saved['cookie']) as response:
            saved['fingerprint'] = json.load(response)['session_fingerprint']
        with fetch(page) as response:
            assert response.headers.get('Set-Cookie') is None
        with pytest.raises(HTTPError) as second:
            fetch(page + 'sign-in', post=True, origin=page.rstrip('/'))
        assert second.value.code == 409
        with pytest.raises(HTTPError) as cross_site:
            fetch(page + 'sign-in', post=True, origin='https://example.invalid')
        assert cross_site.value.code == 403
    result = driver.run(args, model_factory=factory, wait=prepare)
    assert calls == [] and not result['submitted_this_launch']
    assert result['integrity']['protected_changes'] == {}

    def running(service, metadata):
        receipt = wait_receipt(service, metadata['request_id'])
        assert receipt['status'] == 'succeeded'
        assert receipt['result']['status'] == 'awaiting_input'
        sid = metadata['session_id']
        saved['session_id'] = sid
        binding = service._actors[sid].binding
        assert binding.runtime.permission_mode == 'auto'
        assert binding.runtime.access.host_access is False
        assert binding.store.record.run_runtime['constraints']['read_only'] is False
        assert binding.runtime.access.workspace_path('app.js', must_exist=True).is_file()
        with pytest.raises(ToolError):
            binding.runtime.access.workspace_path(str(args.root / 'baseline.json'))
        with fetch(metadata['page'] + 'account', cookie=saved['cookie']) as response:
            assert json.load(response)['session_fingerprint'] == saved['fingerprint']
        with fetch(metadata['page'] + 'account') as response:
            assert json.load(response)['signed_in'] is False
        with pytest.raises(HTTPError) as forbidden:
            fetch(metadata['page'] + 'sign-in', post=True, origin=metadata['page'].rstrip('/'))
        assert forbidden.value.code == 409
    args.run = True
    first = driver.run(args, model_factory=factory, wait=running)
    assert first['submitted_this_launch'] and len(calls) == 1
    assert first['actual_model']['model'] == FixtureModel.model
    assert first['actual_model']['image_capability']['supported'] is False
    assert first['image_request_evidence']['image_requests'] == []
    with pytest.raises(ValueError, match='--resume'):
        driver.run(args, model_factory=factory, wait=lambda *_: pytest.fail('不应重新提交'))
    assert len(calls) == 1

    args.run, args.resume = False, True
    def reconnect(service, metadata):
        assert not metadata['submitted_this_launch'] and not metadata['resume_this_launch']
        assert len(calls) == 1
        token = Path(metadata['token_file']).read_text().strip()
        client = ServiceClient(metadata['service'], token)
        state = client.request('/sessions/' + saved['session_id'])['session']
        # 恢复后创建的新 FakeModel 只返回结果，问答由真实服务显式处理。
        service._model_factory = lambda: FixtureModel(Response(content='离线回答完成，未进行视觉验收。'))
        receipt = client.command('answer', {'run_id': state['run_id'], 'call_id': state['pending_question']['call_id'],
                                            'text': '这是离线驱动测试，不代表浏览器授权。'}, session_id=state['id'])
        final = wait_receipt(service, receipt['request_id'])
        assert final['result']['status'] == 'completed', final
        (Path(metadata['workspace']) / 'smoke.txt').write_text('仅用于差异检测', encoding='utf-8')
    resumed = driver.run(args, model_factory=factory, wait=reconnect)
    assert resumed['session']['status'] == 'completed'
    assert resumed['ui_acceptance'] == 'unverified'
    assert set(resumed['integrity']['workspace_changes']) == {'smoke.txt'}
    assert resumed['integrity']['protected_changes'] == {}
    completed = driver.run(args, model_factory=factory, wait=lambda *_: None)
    assert not completed['resume_this_launch']
    assert completed['session_id'] == first['session_id']
    with HostLock(args.root / 'state'):
        pass


def test_existing_root_is_preserved_and_baselines_are_guarded(tmp_path):
    args = arguments(tmp_path)
    (args.root / 'workspace').mkdir(parents=True)
    original = args.root / 'workspace' / 'user-file.txt'
    original.write_text('原件')
    (args.root / 'baseline.json').write_text('原始基线')
    attempt = driver.Attempt(args.root, args.attempt, page_port=0, service_port=0)
    assert original.read_text() == '原件'
    assert (args.root / 'baseline.json').read_text() == '原始基线'
    (attempt.path / 'original' / 'app.js').write_text('changed')
    assert 'original' in attempt.final_integrity()['protected_changes']
    with pytest.raises(ValueError, match='已变化'):
        driver.Attempt(args.root, args.attempt, page_port=0, service_port=0)
    assert original.read_text() == '原件'


@pytest.mark.parametrize('phase', ['run', 'resume'])
def test_missing_login_or_receipt_never_calls_model(tmp_path, phase):
    args = arguments(tmp_path, **{phase: True})
    with pytest.raises(ValueError):
        driver.run(args, model_factory=lambda: pytest.fail('不应调用模型'), wait=lambda *_: None)
    with HostLock(args.root / 'state'):
        pass


@pytest.mark.parametrize('stage', ['api_init', 'wait', 'close'])
def test_failure_unwinds_ports_host_and_broker(tmp_path, stage):
    args = arguments(tmp_path)
    captured = {}
    class Service(driver.AcceptanceService):
        def close(self):
            super().close()
            if stage == 'close':
                raise RuntimeError('模拟关闭失败')
    def make_service(*values, **options):
        service = Service(*values, **options)
        captured['service'] = service
        return service
    def make_http(service, **options):
        if stage == 'api_init':
            raise RuntimeError('模拟 HTTP 初始化失败')
        return driver.ServiceHTTPServer(service, **options)
    def wait(service, metadata):
        captured['ports'] = [int(metadata[key].rstrip('/').rsplit(':', 1)[1]) for key in ('page', 'service')]
        if stage == 'wait':
            raise RuntimeError('模拟运行期间失败')
    with pytest.raises(RuntimeError):
        driver.run(args, model_factory=lambda: pytest.fail('准备阶段不得调用模型'), wait=wait,
                   service_factory=make_service, http_factory=make_http)
    assert captured['service']._closed and captured['service'].browser_broker is None
    with HostLock(args.root / 'state'):
        pass
    for port in captured.get('ports', []):
        with socket.socket() as listener:
            listener.bind(('127.0.0.1', port))
    reports = list((args.root / 'attempts' / args.attempt).glob('finish-*.json'))
    assert len(reports) == 1
    assert json.loads(reports[0].read_text(encoding='utf-8'))['error_type'] == 'RuntimeError'


def test_image_request_requires_image_part_and_matching_response(tmp_path):
    path = tmp_path / 'logs' / 'session_fixture.jsonl'
    path.parent.mkdir()
    rows = [
        {'event': 'model_input', 'payload': {'messages': [{'content': [{'type': 'image_ref'}]}]}},
        {'event_id': 'image', 'event': 'provider_request', 'payload': {'model_call_id': 'one',
            'request': {'model': 'vision-fixture', 'messages': [{'content': [{'type': 'image_url', 'image_url': {'url': '[图片载荷 sha256=fixture]'}}]}]}}},
        {'event': 'provider_stream_chunk', 'payload': {'model_call_id': 'other'}},
    ]
    path.write_text('\n'.join(json.dumps(row) for row in rows), encoding='utf-8')
    result = driver.image_request_evidence(tmp_path, 'session_fixture')
    assert result['image_requests'][0]['response_observed'] is False
    with path.open('a', encoding='utf-8') as stream:
        stream.write('\n' + json.dumps({'event': 'provider_stream_chunk', 'payload': {'model_call_id': 'one'}}))
    assert driver.image_request_evidence(tmp_path, 'session_fixture')['image_requests'][0]['response_observed'] is True


def test_hashes_prune_links_and_do_not_read_hardlinked_external_file(tmp_path):
    source, outside = tmp_path / 'workspace', tmp_path / 'outside'
    source.mkdir()
    outside.mkdir()
    (outside / 'secret.txt').write_text('摘要不应读取此外部内容')
    os.link(outside / 'secret.txt', source / 'hardlink.txt')
    if os.name == 'nt':
        import _winapi
        _winapi.CreateJunction(str(outside), str(source / 'directory-link'))
    else:
        os.symlink(outside, source / 'directory-link', target_is_directory=True)
    assert driver.hashes(source) == {'directory-link': 'link_not_followed', 'hardlink.txt': 'link_not_followed'}


def test_final_evidence_failure_preserves_original_error_and_report(tmp_path):
    args = arguments(tmp_path)
    class BrokenEvidenceService(driver.AcceptanceService):
        receipt_reads = 0
        def receipt(self, identity):
            self.receipt_reads += 1
            if self.receipt_reads == 1:
                return super().receipt(identity)
            raise LookupError('模拟回执读取失败')
    def failed_wait(*_):
        raise RuntimeError('最初运行错误')
    with pytest.raises(RuntimeError, match='最初运行错误'):
        driver.run(args, model_factory=lambda: pytest.fail('不得调用模型'), wait=failed_wait,
                   service_factory=BrokenEvidenceService)
    report = next((args.root / 'attempts' / args.attempt).glob('finish-*.json'))
    value = json.loads(report.read_text(encoding='utf-8'))
    assert value['error_type'] == 'RuntimeError'
    assert value['evidence_errors']['receipt'] == 'LookupError'
    assert value['integrity']['protected_changes'] == {}
    with HostLock(args.root / 'state'):
        pass


def test_idle_page_connection_does_not_outlive_cleanup(tmp_path):
    args = arguments(tmp_path)
    sockets = []
    def wait(service, metadata):
        port = int(metadata['page'].rstrip('/').rsplit(':', 1)[1])
        connection = socket.create_connection(('127.0.0.1', port), timeout=5)
        sockets.append(connection)
        connection.sendall(b'GET / HTTP/1.1\r\n')
        time.sleep(.1)
    started = time.monotonic()
    try:
        driver.run(args, model_factory=lambda: pytest.fail('不得调用模型'), wait=wait)
        assert time.monotonic() - started < 8
        assert sockets[0].recv(1) == b''
        with HostLock(args.root / 'state'):
            pass
    finally:
        for connection in sockets:
            connection.close()


def test_explicit_resume_gets_new_request_after_unadvanced_interrupted_receipt(tmp_path):
    args = arguments(tmp_path)
    attempt = driver.Attempt(args.root, args.attempt, page_port=0, service_port=0)
    store = Session(args.root / 'state', workspace=attempt.workspace)
    store.record.apply(status='interrupted', run_id='run_offline_recovery')
    store.commit()
    original_revision = store.revision
    class ReceiptService:
        root = args.root / 'state'
        requests = {}
        def receipt(self, identity):
            return {'request_id': identity, 'session_id': store.id, 'status': 'succeeded'}
        def submit(self, command):
            # 模拟首次恢复已被接收，进程在提交会话前退出；重启只改变旧回执。
            if command['request_id'] in self.requests:
                return self.requests[command['request_id']]
            result = {'request_id': command['request_id'], 'status': 'accepted', 'session_id': store.id}
            self.requests[command['request_id']] = result
            return result
    service = ReceiptService()
    login = driver.FixtureLogin(attempt)
    first = driver.enter_phase(attempt, service, login, 'resume', 'http://127.0.0.1:8767/', 'first-launch')
    service.requests[first['resume_receipt']['request_id']]['status'] = 'interrupted'
    second = driver.enter_phase(attempt, service, login, 'resume', 'http://127.0.0.1:8767/', 'second-launch')
    assert second['resume_receipt']['status'] == 'accepted'
    assert first['resume_receipt']['request_id'] != second['resume_receipt']['request_id']
    assert Session.inspect(service.root, store.id)[1] == original_revision


def wait_for_json(directory, pattern, *, timeout=15):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        paths = list(directory.glob(pattern))
        if paths:
            try:
                return json.loads(paths[0].read_text(encoding='utf-8'))
            except json.JSONDecodeError:
                pass
        time.sleep(.02)
    pytest.fail('等待驱动阶段记录超时')


def test_task_prompt_is_writable_under_actual_router(tmp_path):
    attempt = driver.Attempt(tmp_path, 'prompt', page_port=8767, service_port=8768)
    route = TaskProtocolSelector().route(driver.task_prompt(attempt, 'http://127.0.0.1:8767/'))
    assert route['constraints']['read_only'] is False
    assert route['constraints']['network_forbidden'] is False
    registry = ToolRegistry()
    assert allowed_by_constraints(registry.get('editor'), route)
    assert allowed_by_constraints(registry.get('browser_action'), route)


def test_wait_login_submits_once_and_resume_preserves_450000_budget_scope(tmp_path):
    args = arguments(tmp_path, run=True, wait_for_login=True, token_budget=450000, stop_file=True)
    attempt_path = args.root / 'attempts' / args.attempt
    calls, saved = [], {}
    def model():
        calls.append(True)
        return FixtureModel(Response(tool_calls=[ToolCall('grant-question', 'ask_user', json.dumps({'question': '请授权测试标签页。'}))]))
    def wait(service, metadata):
        result = wait_receipt(service, metadata['request_id'])
        assert result['result']['status'] == 'awaiting_input', result
        state = Session.inspect(service.root, metadata['session_id'])[0]
        saved['scope'] = state['run_runtime']['shared_budget']
        assert state['run_runtime']['request_budget']['token_limit'] == 450000
        assert service._actors[metadata['session_id']].binding.runtime.access.host_access is False
    pool = ThreadPoolExecutor(max_workers=1)
    future = pool.submit(driver.run, args, model_factory=model, wait=wait)
    try:
        pending = wait_for_json(attempt_path, 'launch-*.json')
        assert pending['stage'] == 'waiting_for_login' and calls == []
        assert not list(attempt_path.glob('phase-*.json'))
        assert pending['submitted_this_launch'] is False
        with fetch(pending['login_url'], post=True, origin=pending['page'].rstrip('/')) as response:
            cookie = response.headers['Set-Cookie'].split(';')[0]
        with fetch(pending['page'] + 'account') as response:
            assert json.load(response)['signed_in'] is False
        time.sleep(.25)
        assert calls == [] and not list(attempt_path.glob('phase-*.json'))
        with fetch(pending['page'] + 'account', cookie=cookie) as response:
            account = json.load(response)
            assert account['signed_in']
        first = future.result(15)
    finally:
        if not future.done():
            (attempt_path / 'stop.request').touch()
        pool.shutdown(wait=True)
    assert len(calls) == 1 and first['submitted_this_launch']
    phase = wait_for_json(attempt_path, 'phase-*.json')
    assert phase['stage'] == 'submitted' and phase['receipt']['session_id'] == first['session_id']
    assert pending['login_state_sha256_initial'] != first['login_state_sha256_original']
    assert first['login_readback']['session_fingerprint'] == account['session_fingerprint']
    assert first['login_unchanged_since_phase'] and first['run_budget_unchanged']
    assert first['integrity']['protected_changes'] == {}

    args.run, args.resume, args.wait_for_login, args.token_budget = False, True, False, None
    def resumed(service, metadata):
        assert service.runtime_options['token_budget'] == 450000
        state = service.snapshot(metadata['session_id'])['session']
        receipt = service.submit({'request_id': 'explicit-offline-answer', 'operation': 'answer',
            'session_id': state['id'], 'payload': {'run_id': state['run_id'],
            'call_id': state['pending_question']['call_id'], 'text': '离线驱动测试，不代表真实授权。'}})
        assert wait_receipt(service, receipt['request_id'])['result']['status'] == 'completed'
        final = Session.inspect(service.root, state['id'])[0]
        assert final['run_runtime']['shared_budget'] == saved['scope']
        assert final['run_runtime']['request_budget']['token_limit'] == 450000
    result = driver.run(args, model_factory=lambda: FixtureModel(Response(content='离线验证完成。')), wait=resumed)
    assert result['session']['request_budget']['token_limit'] == 450000
    assert result['run_budget_unchanged']
    args.token_budget = 999999
    with pytest.raises(ValueError, match='首次 --run'):
        driver.run(args, model_factory=lambda: pytest.fail('恢复不能覆盖预算'), wait=lambda *_: None)


def test_stop_sentinel_before_login_prevents_submission(tmp_path):
    args = arguments(tmp_path, run=True, wait_for_login=True, stop_file=True)
    attempt_path = args.root / 'attempts' / args.attempt
    pool = ThreadPoolExecutor(max_workers=1)
    future = pool.submit(driver.run, args, model_factory=lambda: pytest.fail('停止后不得调用模型'))
    try:
        pending = wait_for_json(attempt_path, 'launch-*.json')
        assert pending['stage'] == 'waiting_for_login'
        (attempt_path / 'stop.request').touch()
        result = future.result(10)
    finally:
        if not future.done():
            (attempt_path / 'stop.request').touch()
        pool.shutdown(wait=True)
    assert result['stop_reason'] == 'stop_file' and not result['submitted_this_launch']
    assert result['receipt'] is None and (attempt_path / 'stop.request').exists()
    # 已存在哨兵时连宿主都不启动，不重置旧会话回执或删除停止请求。
    again = driver.run(args, service_factory=lambda *_args, **_kwargs: pytest.fail('哨兵存在时不应初始化宿主'))
    assert again['stop_reason'] == 'stop_file'
    with HostLock(args.root / 'state'):
        pass


def test_cli_stop_file_exits_with_final_report_and_releases_host(tmp_path):
    root = tmp_path / 'cli-root'
    attempt_path = root / 'attempts' / 'cli-stop'
    process = subprocess.Popen([sys.executable, str(driver.DRIVER), '--root', str(root), '--attempt', 'cli-stop',
                                '--page-port', '0', '--service-port', '0', '--stop-file'],
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding='utf-8',
                               env={**os.environ, 'PYTHONIOENCODING': 'utf-8'})
    try:
        wait_for_json(attempt_path, 'phase-*.json')
        (attempt_path / 'stop.request').touch()
        stdout, stderr = process.communicate(timeout=10)
        assert process.returncode == 0, stderr
        assert 'server_ready' in stdout and 'connected' in stdout
        final = wait_for_json(attempt_path, 'finish-*.json')
        assert final['stop_reason'] == 'stop_file' and not final['submitted_this_launch']
        assert final['actual_models_bound_this_launch'] == {}
        assert final['integrity']['protected_changes'] == {}
        with HostLock(root / 'state'):
            pass
    finally:
        if process.poll() is None:
            process.terminate()
            process.wait(timeout=5)

"""隔离的真实 UI 验收驱动；默认仅准备，--run 首次提交，--resume 显式恢复。"""

import argparse
from contextlib import ExitStack
from datetime import datetime, timezone
import hashlib
import hmac
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import stat
import threading
from urllib.parse import urlsplit
import uuid

from genesisai.app.cli import load_environment
from genesisai.app.server import ServiceHTTPServer, service_token
from genesisai.app.service import ApplicationService
from genesisai.app.service_journal import ServiceError
from genesisai.core.persistence.session import Session


DRIVER = Path(__file__).resolve()
FIXTURE = DRIVER.with_name('browser_ui_fixture')
COOKIE = 'genesis_ui_fixture'
BOUNDARY = ('auto 仅免除常规工具写入确认；验收接缝将文件工具限定到工作区。'
            '这不是 OS 沙箱，任意命令仍须审计；摘要只覆盖列明的受保护文件。')


def stamp():
    return datetime.now(timezone.utc).isoformat()


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None


def hashes(directory):
    """链接不作为普通文件读取，防止摘要遍历到工作区之外。"""
    def linked(path):
        info = path.lstat()
        return (stat.S_ISLNK(info.st_mode) or bool(getattr(info, 'st_file_attributes', 0) & 0x400)
                or (stat.S_ISREG(info.st_mode) and info.st_nlink > 1))
    result = {}
    if linked(directory):
        return {'.': 'link_not_followed'}
    for current, directories, files in os.walk(directory, followlinks=False):
        for name in list(directories):
            item = Path(current) / name
            if linked(item):
                result[item.relative_to(directory).as_posix()] = 'link_not_followed'
                directories.remove(name)
        for name in files:
            item = Path(current) / name
            result[item.relative_to(directory).as_posix()] = 'link_not_followed' if linked(item) else sha(item)
    return result


def write_json(path, value, *, exclusive=False):
    with path.open('x' if exclusive else 'w', encoding='utf-8') as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2)
        stream.write('\n')


def changed(before, after):
    return {name: {'before': before.get(name), 'after': after.get(name)}
            for name in sorted(before.keys() | after.keys()) if before.get(name) != after.get(name)}


class Attempt:
    """每次验收独立留档；绝不覆盖旧工作区或把旧提交当作首次执行。"""

    def __init__(self, root, identity, *, page_port, service_port):
        if re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,63}', identity) is None:
            raise ValueError('attempt 只能使用 1 至 64 个字母、数字、横线和下划线。')
        self.root, self.identity = Path(root).resolve(), identity
        self.path = self.root / 'attempts' / identity
        self.workspace = self.path / 'workspace'
        self.manifest_path = self.path / 'acceptance.json'
        self.run_request = f'ui-{identity}-run'
        if not self.path.exists():
            self.path.mkdir(parents=True)
            shutil.copytree(FIXTURE, self.path / 'original')
            shutil.copytree(FIXTURE, self.workspace)
            baseline = hashes(FIXTURE)
            write_json(self.path / 'baseline.json', baseline, exclusive=True)
            write_json(self.manifest_path, {
                'schema': 1, 'attempt': identity, 'created_at': stamp(), 'driver_sha256': sha(DRIVER),
                'fixture_sha256': baseline, 'baseline_sha256': sha(self.path / 'baseline.json'),
                'page_port': page_port, 'service_port': service_port,
                'scope': str(self.workspace), 'permission_mode': 'auto', 'boundary': BOUNDARY,
                'checks': ['320x480 前后截图、祖先样式与按钮可达', '1280x800 复查',
                           '关闭和确认交互', '同一随机登录会话保留', 'JavaScript 语法检查',
                           '真实 provider_request 图片载荷与同调用响应核对'],
            }, exclusive=True)
            write_json(self.path / 'guard.json', self.guard(), exclusive=True)
        if not self.manifest_path.is_file() or not (self.path / 'guard.json').is_file():
            raise ValueError('已有 attempt 不完整；保留原件，请使用新的 attempt。')
        manifest = json.loads(self.manifest_path.read_text(encoding='utf-8'))
        expected = json.loads((self.path / 'guard.json').read_text(encoding='utf-8'))
        if expected != self.guard() or manifest['driver_sha256'] != sha(DRIVER):
            raise ValueError('驱动、固定模板或验收基线已变化；保留原件，请使用新的 attempt。')
        if (manifest['page_port'], manifest['service_port']) != (page_port, service_port):
            raise ValueError('同一 attempt 必须沿用原端口，避免改变已提交任务的页面地址。')
        self.baseline = manifest['fixture_sha256']
        self.original_guard = self.guard() | {'guard.json': sha(self.path / 'guard.json')}

    def guard(self):
        return {'driver': sha(DRIVER), 'fixture': hashes(FIXTURE),
                'original': hashes(self.path / 'original'),
                'baseline.json': sha(self.path / 'baseline.json'), 'acceptance.json': sha(self.manifest_path)}

    def final_integrity(self):
        final = self.guard() | {'guard.json': sha(self.path / 'guard.json')}
        return {'original': self.original_guard, 'final': final,
                'protected_changes': changed(self.original_guard, final),
                'workspace_changes': changed(self.baseline, hashes(self.workspace)),
                'boundary': BOUNDARY}


class AcceptanceService(ApplicationService):
    """只在验收驱动收紧文件工具范围，不改变产品权限或浏览器授权实现。"""

    def __init__(self, root, *, workspace, **kwargs):
        self.acceptance_workspace = Path(workspace).resolve()
        self.actual_models = {}
        super().__init__(root, workspace=workspace, **kwargs)

    def _workspace(self, value):
        if Path(value).resolve() != self.acceptance_workspace:
            raise ServiceError('acceptance_scope', '验收宿主只接受当前 attempt 工作区。', 403)
        return super()._workspace(value)

    def _bind(self, actor):
        self._workspace(self._read(actor.session_id)['workspace'])
        binding = super()._bind(actor)
        access = binding.runtime.access
        access.host_access = False
        access.roots = [self.acceptance_workspace]
        access.output = access.workspace = self.acceptance_workspace
        model = binding.runner.model
        capability = getattr(model, 'image_capability', None)
        self.actual_models[actor.session_id] = self.clean({
            'provider': getattr(model, 'provider', None), 'model': getattr(model, 'model', None),
            'class': type(model).__name__, 'injected_test_model': self._model_factory is not None,
            'image_capability': {key: getattr(capability, key, None) for key in ('supported', 'reason', 'source')},
            'runtime_supports_images': binding.runtime.supports_images,
        })
        return binding


def optional_receipt(service, identity):
    try:
        return service.receipt(identity)
    except ServiceError as exc:
        if exc.code != 'request_missing':
            raise
        return None


class FixtureLogin:
    """随机、一次签发的测试登录态；模型执行期间不允许重新登录掩盖丢失。"""

    def __init__(self, attempt):
        self.path = attempt.path / 'login.json'
        self.lock = threading.Lock()
        if not self.path.exists():
            write_json(self.path, {'secret': secrets.token_urlsafe(32), 'issued_at': None}, exclusive=True)
        self.value = json.loads(self.path.read_text(encoding='utf-8'))
        self.issued = threading.Event()
        if self.value['issued_at']:
            self.issued.set()
        self.confirmed = threading.Event()
        self.readback = None

    def account(self, header):
        cookie = SimpleCookie()
        try:
            cookie.load(header)
            supplied = cookie[COOKIE].value if COOKIE in cookie else ''
        except Exception:
            supplied = ''
        signed_in = bool(self.value['issued_at'] and hmac.compare_digest(supplied.encode(), self.value['secret'].encode()))
        fingerprint = hashlib.sha256(self.value['secret'].encode()).hexdigest() if signed_in else None
        if signed_in:
            with self.lock:
                if self.readback is None:
                    self.readback = {'verified_at': stamp(), 'session_fingerprint': fingerprint}
                    self.confirmed.set()
        return {'signed_in': signed_in, 'session_fingerprint': fingerprint}

    def issue(self):
        with self.lock:
            if self.value['issued_at']:
                return None
            self.value['issued_at'] = stamp()
            write_json(self.path, self.value)
            self.issued.set()
            return f'{COOKIE}={self.value["secret"]}; HttpOnly; SameSite=Strict; Path=/'


def page_handler(attempt, login, can_sign_in):
    served_lock = threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        def setup(self):
            super().setup()
            self.connection.settimeout(2)

        def log_message(self, *_):
            pass

        def handle(self):
            try:
                super().handle()
            except (ConnectionError, TimeoutError):
                self.close_connection = True

        def reply(self, status, body, content_type, *, cookie=None):
            self.send_response(status)
            self.send_header('Content-Type', content_type + '; charset=utf-8')
            self.send_header('Content-Length', str(len(body)))
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            if cookie:
                self.send_header('Set-Cookie', cookie)
            self.end_headers()
            self.wfile.write(body)
            # 此摘要只是 HTTP 响应旁证，不能证明浏览器渲染或模型看见了图片。
            with served_lock, (attempt.path / 'served-assets.jsonl').open('a', encoding='utf-8') as stream:
                stream.write(json.dumps({'time': stamp(), 'path': urlsplit(self.path).path, 'status': status,
                                         'sha256': hashlib.sha256(body).hexdigest(), 'bytes': len(body)}) + '\n')

        def do_GET(self):
            path = urlsplit(self.path).path
            if path == '/account':
                self.reply(200, json.dumps(login.account(self.headers.get('Cookie', ''))).encode(), 'application/json')
            elif path == '/sign-in':
                body = ('<!doctype html><meta charset="utf-8"><title>准备测试登录态</title>'
                        '<h1>任务提交前使用一次</h1><p>请在后续授权标签页的同一浏览器中登录。任务开始后不得重新登录；丢失状态必须如实记录。</p>'
                        '<form method="post" action="/sign-in"><button>建立本地测试登录态</button></form><a href="/">返回测试页</a>')
                self.reply(200, body.encode('utf-8'), 'text/html')
            elif path in {'/', '/index.html', '/style.css', '/app.js'}:
                name = 'index.html' if path == '/' else path[1:]
                file = (attempt.workspace / name).resolve()
                if not file.is_relative_to(attempt.workspace) or not file.is_file():
                    self.send_error(404)
                    return
                self.reply(200, file.read_bytes(), {'index.html': 'text/html', 'app.js': 'text/javascript', 'style.css': 'text/css'}[name])
            else:
                self.send_error(404)

        def do_POST(self):
            origin = f'http://127.0.0.1:{self.server.server_port}'
            if (urlsplit(self.path).path != '/sign-in' or self.headers.get('Origin') != origin
                    or self.headers.get('Host') != urlsplit(origin).netloc):
                self.send_error(403)
                return
            cookie = login.issue() if can_sign_in() else None
            if cookie is None:
                self.reply(409, '已签发或任务已开始；禁止重建登录态。'.encode('utf-8'), 'text/plain')
                return
            self.reply(200, '<meta charset="utf-8"><p>登录态已建立。<a href="/">打开测试页</a></p>'.encode('utf-8'), 'text/html', cookie=cookie)

    return Handler


class FixtureHTTPServer(ThreadingHTTPServer):
    """退出前等待页面请求结束；请求 socket 的短超时限制空闲连接寿命。"""

    daemon_threads = False


def start_http(stack, server):
    """先登记 socket 清理，再启动线程，任何后续初始化失败均可退出。"""
    stack.callback(server.server_close)
    thread = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': .05}, daemon=True)
    thread.start()
    stack.callback(thread.join, 5)
    stack.callback(server.shutdown)
    return server


def task_prompt(attempt, page):
    return (f'请实际修复这个本地前端项目的窄屏弹窗问题：{page}\n工作目录：{attempt.workspace}\n'
            '请修改本工作区内的源码并执行本地浏览器操作，其余文件保持原样，保留说明文字与现有交互。先用 ask_user 请求为当前任务授权该测试标签页，等待回答后继续。'
            '随后使用 browser_tabs/browser_observe/browser_action；若工具未下发先 discover_tools。'
            '在320×480视口打开任务详情，真实复现固定弹窗溢出和确认按钮不可达问题；观察截图、检查元素及祖先样式后定位源码并修复。'
            '重新导航加载修改，在相同视口和步骤下验证，并复查1280×800视口、关闭和确认交互。'
            '修改前后均采集实际截图；运行相关JavaScript语法检查；修改前后检查本地账号登录状态和会话指纹仍相同。'
            '不得打开/sign-in重新登录，未登录应如实报告。交付原因、修改文件、前后观察/截图引用、视觉和交互结果、实际检查输出，未验证项如实说明。'
            '工作目录外的验收驱动、基线、证据和用户数据保持原样；使用已安装软件，仅访问当前本地测试页面。')


def enter_phase(attempt, service, login, phase, page, launch_id):
    receipt = optional_receipt(service, attempt.run_request)
    result = {'phase': phase, 'submitted_this_launch': False, 'resume_this_launch': False, 'request_id': attempt.run_request}
    if phase == 'run':
        if receipt is not None:
            raise ValueError('该 attempt 已有实际请求回执；请使用 --resume，不能再次 --run。')
        if not login.value['issued_at']:
            raise ValueError('请先准备并在 /sign-in 建立一次登录态，然后停止准备服务再 --run。')
        if hashes(attempt.workspace) != attempt.baseline:
            raise ValueError('首次执行前工作区已偏离基线；保留原件，请使用新 attempt。')
        created = service.submit({'request_id': f'ui-{attempt.identity}-create', 'operation': 'create_session',
                                  'payload': {'workspace': str(attempt.workspace), 'permission_mode': 'auto'}})
        sid = (created.get('result') or {}).get('session_id')
        if created['status'] != 'succeeded' or not sid:
            raise ValueError('创建会话没有成功回执；原始回执保留，请先核对。')
        receipt = service.submit({'request_id': attempt.run_request, 'operation': 'submit',
                                  'session_id': sid, 'payload': {'text': task_prompt(attempt, page)}})
        result['submitted_this_launch'] = True
    elif phase == 'resume':
        if receipt is None or not receipt.get('session_id'):
            raise ValueError('没有可恢复的首次请求回执，请先 --run。')
        state, _ = Session.inspect(service.root, receipt['session_id'])
        if state['status'] in {'running', 'interrupted'}:
            # 首次任务固定编号；每次显式恢复独立编号，避免未推进会话版本的旧中断回执永久卡住。
            identity = f'ui-{attempt.identity}-resume-{launch_id}'
            result['resume_receipt'] = service.submit({'request_id': identity, 'operation': 'resume',
                                                      'session_id': state['id'], 'payload': {}})
            result['resume_this_launch'] = True
        else:
            result['resume_note'] = '仅重新连接已有会话；待审批、待回答与已结束任务均不自动执行。'
    if receipt is not None:
        result.update(receipt=receipt, session_id=receipt.get('session_id'))
    return result


def image_request_evidence(state_root, session_id):
    """只统计脱敏的适配器请求与响应关联；不能把请求构造事件当成服务端收图证明。"""
    path = state_root / 'logs' / f'{session_id}.jsonl'
    rows = [json.loads(line) for line in path.read_text(encoding='utf-8').splitlines()] if path.is_file() else []
    requests, responded = [], set()
    for row in rows:
        payload = row.get('payload', {})
        if row['event'] in {'provider_stream_chunk', 'provider_response'}:
            responded.add(payload.get('model_call_id'))
        if row['event'] == 'provider_request':
            images = [part for message in payload.get('request', {}).get('messages', [])
                      if isinstance(message.get('content'), list) for part in message['content']
                      if isinstance(part, dict) and part.get('type') == 'image_url']
            if images:
                requests.append({'event_id': row['event_id'], 'model_call_id': payload.get('model_call_id'),
                                 'image_count': len(images), 'request_model': payload['request'].get('model')})
    for request in requests:
        request['response_observed'] = request['model_call_id'] is not None and request['model_call_id'] in responded
    return {'journal': str(path), 'image_requests': requests,
            'verification': '逐条核对 provider_request 的脱敏图片摘要、同 model_call_id 响应与 browser_observation 的 image_ref；请求构造日志本身不证明服务端收图或模型视觉判断。'}


def run_budget(attempt, phase, requested):
    """首次预算独立留档，后续绑定沿用原值；恢复不能扩大或收窄原范围。"""
    path = attempt.path / 'run-budget.json'
    if path.exists():
        value = json.loads(path.read_text(encoding='utf-8'))
        budget = value['token_budget']
        if type(budget) is not int or budget <= 0 or value['request_id'] != attempt.run_request:
            raise ValueError('预算记录无效；原文件保留，请先核对。')
        if requested is not None and requested != budget:
            raise ValueError('该 attempt 已确定首次预算，不能覆盖；新实验请使用新 attempt。')
        return budget
    if phase == 'resume':
        raise ValueError('缺少首次预算记录，不能猜测恢复额度；原 attempt 保留。')
    if phase == 'run':
        budget = requested if requested is not None else 250000
        write_json(path, {'request_id': attempt.run_request, 'token_budget': budget, 'created_at': stamp()}, exclusive=True)
        return budget
    return None


def wait_for_exit(stop_path):
    """有限等待使 Windows Ctrl+C 可唤醒；固定哨兵仅检查存在性，保留原件。"""
    pulse = threading.Event()
    while stop_path is None or not stop_path.exists():
        pulse.wait(.2)
    return 'stop_file'


def run(args, *, model_factory=None, wait=None, service_factory=AcceptanceService, http_factory=ServiceHTTPServer):
    """wait 是离线测试接缝；正常入口持续服务直到 Ctrl+C。"""
    if args.wait_for_login and not args.run:
        raise ValueError('--wait-for-login 只能与 --run 一起使用。')
    if args.token_budget is not None and (not args.run or type(args.token_budget) is not int or args.token_budget <= 0):
        raise ValueError('--token-budget 仅用于首次 --run，且必须为正整数。')
    attempt = Attempt(args.root, args.attempt, page_port=args.page_port, service_port=args.service_port)
    phase = 'run' if args.run else 'resume' if args.resume else 'prepare'
    login = FixtureLogin(attempt)
    launch_id = uuid.uuid4().hex
    launch_path = attempt.path / f'launch-{launch_id}.json'
    phase_path = attempt.path / f'phase-{launch_id}.json'
    final_path = attempt.path / f'finish-{launch_id}.json'
    stop_path = attempt.path / 'stop.request' if args.stop_file else None
    budget_path = attempt.path / 'run-budget.json'
    metadata = {'attempt': attempt.identity, 'phase': phase, 'started_at': stamp(), 'workspace': str(attempt.workspace),
                'state': str(attempt.root / 'state'), 'boundary': BOUNDARY, 'ui_acceptance': 'unverified',
                'submitted_this_launch': False, 'resume_this_launch': False, 'request_id': attempt.run_request,
                'wait_for_login': args.wait_for_login, 'stop_file': str(stop_path) if stop_path else None,
                'login_state_sha256_initial': sha(login.path)}
    service = None
    try:
        if stop_path is not None and stop_path.exists():
            metadata['stop_reason'] = 'stop_file'
            return metadata
        budget = run_budget(attempt, phase, args.token_budget)
        metadata.update(token_budget=budget, run_budget_sha256_original=sha(budget_path))
        with ExitStack() as stack:
            service = service_factory(attempt.root / 'state', workspace=attempt.workspace, start_scheduler=False,
                model_factory=model_factory, runtime_options={'providers': [], 'max_rounds': 20, 'max_tools': 60,
                'seconds': 900, 'token_budget': budget,
                'request_timeouts': {'connect': 30, 'first_token': 90, 'idle': 90, 'total': 180}})
            stack.callback(service.close)
            handler = page_handler(attempt, login, lambda: (phase == 'prepare' or args.wait_for_login)
                                   and optional_receipt(service, attempt.run_request) is None)
            page = start_http(stack, FixtureHTTPServer(('127.0.0.1', args.page_port), handler))
            token, token_path = service_token(service.root)
            server = start_http(stack, http_factory(service, host='127.0.0.1', port=args.service_port, token=token))
            metadata.update(page=f'http://127.0.0.1:{page.server_port}/',
                            service=f'http://127.0.0.1:{server.server_port}/', token_file=str(token_path),
                            configured_model=service.configuration())
            metadata.update(stage='waiting_for_login' if args.wait_for_login else 'server_ready',
                            login_url=metadata['page'] + 'sign-in')
            write_json(launch_path, metadata, exclusive=True)
            print(json.dumps(metadata, ensure_ascii=False), flush=True)
            if args.wait_for_login:
                if optional_receipt(service, attempt.run_request) is not None:
                    raise ValueError('该 attempt 已有实际请求回执；请使用 --resume，不能再次 --run。')
                while not login.confirmed.is_set():
                    if stop_path is not None and stop_path.exists():
                        metadata['stop_reason'] = 'stop_file'
                        return metadata
                    login.confirmed.wait(.2)
            if stop_path is not None and stop_path.exists():
                metadata['stop_reason'] = 'stop_file'
                return metadata
            metadata['login_state_sha256_original'] = sha(login.path)
            metadata['login_readback'] = login.readback
            metadata.update(enter_phase(attempt, service, login, phase, metadata['page'], launch_id))
            metadata.update(stage='submitted' if metadata['submitted_this_launch'] else 'connected', phase_at=stamp())
            write_json(phase_path, metadata, exclusive=True)
            print(json.dumps(metadata, ensure_ascii=False), flush=True)
            if wait is None:
                metadata['stop_reason'] = wait_for_exit(stop_path)
            else:
                wait(service, metadata)
    except KeyboardInterrupt:
        metadata['stop_reason'] = 'keyboard_interrupt'
    except BaseException as exc:
        metadata['error_type'] = type(exc).__name__
        raise
    finally:
        metadata['finished_at'] = stamp()
        def collect(name, action):
            try:
                metadata[name] = action()
                return metadata[name]
            except Exception as exc:
                metadata.setdefault('evidence_errors', {})[name] = type(exc).__name__
                return None
        collect('integrity', attempt.final_integrity)
        collect('login_state_sha256_final', lambda: sha(login.path))
        collect('run_budget_sha256_final', lambda: sha(budget_path))
        if 'login_state_sha256_original' in metadata:
            metadata['login_unchanged_since_phase'] = metadata['login_state_sha256_original'] == metadata.get('login_state_sha256_final')
        if 'run_budget_sha256_original' in metadata:
            metadata['run_budget_unchanged'] = metadata['run_budget_sha256_original'] == metadata.get('run_budget_sha256_final')
        if service is not None:
            receipt = collect('receipt', lambda: optional_receipt(service, attempt.run_request))
            if metadata.get('resume_receipt'):
                collect('resume_receipt', lambda: service.receipt(metadata['resume_receipt']['request_id']))
            if receipt is not None and (sid := receipt.get('session_id')):
                metadata.update(session_id=sid, actual_model=service.actual_models.get(sid))
                collect('session', lambda: service.snapshot(sid)['session'])
                collect('image_request_evidence', lambda: image_request_evidence(service.root, sid))
            metadata['actual_models_bound_this_launch'] = service.actual_models
        metadata['served_assets_evidence'] = 'served-assets.jsonl 仅是响应字节旁证；需与导航、page_version、DOM/样式及截图交叉核对，未修改核心 unverified 标记。'
        try:
            write_json(final_path, metadata, exclusive=True)
        except Exception:
            # 保留最初错误；无法落盘时不把清理失败误报成普通证据写入失败。
            if 'error_type' not in metadata:
                raise
    return metadata


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--attempt', required=True)
    parser.add_argument('--page-port', type=int, default=8767)
    parser.add_argument('--service-port', type=int, default=8768)
    parser.add_argument('--wait-for-login', action='store_true', help='与 --run 一起使用：同一浏览器手动登录，/account 回传正确 Cookie 后才首次提交')
    parser.add_argument('--token-budget', type=int, help='仅首次 --run 可设置的独立 Token 额度，默认 250000')
    parser.add_argument('--stop-file', action='store_true', help='出现本 attempt/stop.request 时优雅退出；保留哨兵文件')
    phases = parser.add_mutually_exclusive_group()
    phases.add_argument('--run', action='store_true')
    phases.add_argument('--resume', action='store_true')
    args = parser.parse_args()
    load_environment(workspace=DRIVER.parents[2])
    run(args)


if __name__ == '__main__':
    main()

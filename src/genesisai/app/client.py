"""CLI 仅发送应用指令并读取广播，不在客户端实例化业务 Runner。"""

import getpass
import json
import os
from pathlib import Path
import ssl
import sys
import threading
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, HTTPSHandler, ProxyHandler, Request, build_opener
import uuid

from genesisai.app.server import local_address
from genesisai.shared.paths import application_home
from genesisai.app.schedule_cli import schedule_command


class ServiceClientError(RuntimeError):
    def __init__(self, code, message, status=None):
        super().__init__(message)
        self.code, self.status = code, status


class NoRedirect(HTTPRedirectHandler):
    """服务 API 不需要重定向，避免认证头被转发到其他地址。"""

    def redirect_request(self, request, fp, code, message, headers, new_url):
        return None


class ServiceClient:
    def __init__(self, endpoint, token, *, ca_file=None):
        parsed = urlsplit(endpoint)
        if parsed.scheme not in {'http', 'https'} or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment or parsed.path not in {'', '/'}:
            raise ValueError('服务地址需要不含路径、凭证或查询参数的 HTTP(S) 地址。')
        if parsed.scheme == 'http' and not local_address(parsed.hostname):
            raise ValueError('远程服务必须使用 HTTPS。')
        if not token:
            raise ValueError('需要服务访问令牌。')
        self.endpoint, self.token = endpoint.rstrip('/'), token
        self.context = ssl.create_default_context(cafile=str(ca_file) if ca_file else None)
        self.opener = build_opener(ProxyHandler({}), HTTPSHandler(context=self.context), NoRedirect())

    def request(self, path, *, method='GET', payload=None):
        data = json.dumps(payload, ensure_ascii=False).encode('utf-8') if payload is not None else None
        request = Request(self.endpoint + '/api/v1' + path, data=data, method=method,
                          headers={'Authorization': 'Bearer ' + self.token, 'Content-Type': 'application/json'})
        try:
            with self.opener.open(request, timeout=35) as response:
                return json.load(response)
        except HTTPError as exc:
            try:
                error = json.load(exc)['error']
                raise ServiceClientError(error['code'], error['message'], exc.code) from exc
            except (ValueError, KeyError, TypeError):
                raise ServiceClientError('http_error', f'服务返回 HTTP {exc.code}。', exc.code) from exc
        except (URLError, OSError) as exc:
            raise ServiceClientError('connection_error', '连接中断；任务不会因此取消。请用相同请求编号查询或重试。') from exc
        except (ValueError, UnicodeError) as exc:
            raise ServiceClientError('invalid_response', '未取得完整服务回执；请保留请求编号并核对后重试。') from exc

    def command(self, operation, payload, *, session_id=None, request_id=None):
        request = {'request_id': request_id or uuid.uuid4().hex, 'operation': operation, 'payload': payload}
        if session_id is not None:
            request['session_id'] = session_id
        try:
            return self.request('/commands', method='POST', payload=request)
        except ServiceClientError as exc:
            if exc.status is not None and exc.status < 500:
                raise
            # 连接中断可能发生在服务已接受之后，只能重试完全相同的请求编号。
            try:
                return self.request('/commands', method='POST', payload=request)
            except ServiceClientError as retry:
                raise ServiceClientError(retry.code, f'{retry} 请求编号：{request["request_id"]}', retry.status) from retry

    def events(self, after, *, wait=20, server_id=None):
        query = {'after': after, 'wait': wait}
        if server_id:
            query['server_id'] = server_id
        return self.request('/events?' + urlencode(query))


def connect_from_args(args):
    if args.image:
        raise ValueError('服务客户端首版仅接受文字；图片任务请先停止服务，再使用宿主独立终端。')
    if args.session and args.workspace:
        raise ValueError('已有会话使用其保存的工作区；请移除 --session 后用 --workspace 创建新会话。')
    parsed = urlsplit(args.connect)
    token = os.environ.get('GENESISAI_SERVICE_TOKEN', '').strip()
    token_path = args.service_token_file
    if token_path is None and local_address(parsed.hostname or ''):
        token_path = application_home() / 'service' / 'token'
    if not token and token_path and Path(token_path).is_file():
        token = Path(token_path).read_text(encoding='utf-8').strip()
    if not token and sys.stdin.isatty():
        token = getpass.getpass('服务访问令牌：').strip()
    client = ServiceClient(args.connect, token, ca_file=args.ca_cert)
    state = client.request('/state')
    selected = args.session
    if selected:
        client.request('/sessions/' + selected)
    elif not state['sessions'] or args.prompt is not None or args.workspace:
        payload = {'permission_mode': args.permissions or 'user'}
        if args.workspace:
            payload['workspace'] = args.workspace.as_posix()
        selected = client.command('create_session', payload)['result']['session_id']
    else:
        selected = state['sessions'][0]['id']
    if args.permissions and (args.session or (state['sessions'] and args.prompt is None and not args.workspace)):
        permission = client.command('permissions', {'mode': args.permissions}, session_id=selected)
        while permission['status'] in {'accepted', 'queued', 'running'}:
            time.sleep(.05)
            permission = client.request('/requests/' + permission['request_id'])
        if permission['status'] != 'succeeded':
            raise ServiceClientError('permissions_failed', (permission['error'] or {}).get('message', '权限调整未完成。'))
    print(f'已连接 {args.connect} · 会话 {selected}', flush=True)
    pet = None

    def display(snapshot):
        value = snapshot['session']
        if pet is not None:
            pet.update(value['status'])
            pet.say(value['answer'])
        print(f"\n[{value['status']}] {value['id']}", flush=True)
        if value['answer']:
            print(value['answer'], flush=True)
        if value['pending_confirmation']:
            pending = value['pending_confirmation']
            print('待审批：' + pending['name'] + '\n' + json.dumps(pending['preview'], ensure_ascii=False, indent=2), flush=True)
            print('输入 /approve 或 /reject 处理当前显示的请求。', flush=True)
        if value['pending_question']:
            question = value['pending_question']
            print(question['prompt'], flush=True)
            for number, option in enumerate(question['choices'], 1):
                print(f'{number}. {option}', flush=True)
            print('输入 /answer 回答内容。', flush=True)
        return value

    if args.prompt is not None:
        identity = uuid.uuid4().hex
        print('请求编号：' + identity, flush=True)
        receipt = client.command('submit', {'text': args.prompt}, session_id=selected, request_id=identity)
        try:
            while receipt['status'] in {'accepted', 'queued', 'running'}:
                event = client.events(state['version'], server_id=state['server_id'])
                state.update(version=event['version'], server_id=event['server_id'])
                receipt = client.request('/requests/' + identity)
        except KeyboardInterrupt:
            print('\n客户端已断开；任务继续，重新连接后可按请求编号核对。', flush=True)
            return 130
        display(client.request('/sessions/' + selected))
        if receipt['error']:
            print(receipt['error']['message'], file=sys.stderr)
            return 2
        status = (receipt.get('result') or {}).get('status')
        if status in {'awaiting_confirmation', 'awaiting_input'}:
            print('任务等待用户操作；重新连接此会话可继续。', flush=True)
            return 3
        return 0 if status == 'completed' else 130 if status == 'cancelled' else 2

    stopped = threading.Event()
    ui_lock = threading.RLock()
    from genesisai.app.desktop_pet import DesktopPet
    pet = DesktopPet()
    shown = {'session': display(client.request('/sessions/' + selected))}

    def monitor():
        nonlocal state
        while not stopped.is_set():
            try:
                event = client.events(state['version'], wait=2, server_id=state['server_id'])
                state.update(version=event['version'], server_id=event['server_id'])
                with ui_lock:
                    watched = selected
                changed = event['reset'] or any(item['session_id'] == watched and item['type'] in {'session_changed', 'command_changed'} for item in event['events'])
                if changed:
                    snapshot = client.request('/sessions/' + watched)
                    with ui_lock:
                        if selected == watched and snapshot['session'] != shown['session']:
                            shown['session'] = display(snapshot)
                if any(item['type'] == 'config_changed' for item in event['events']):
                    print('服务模型已更新：' + json.dumps(client.request('/state')['config'], ensure_ascii=False), flush=True)
                if any(item['type'] in {'schedule_changed', 'schedule_error'} for item in event['events']):
                    print('定时任务状态已更新；/schedules 查看规则，/schedule ID 查看执行记录。', flush=True)
            except ServiceClientError as exc:
                print(str(exc), file=sys.stderr, flush=True)
                stopped.wait(2)

    watcher = threading.Thread(target=monitor, daemon=True)
    watcher.start()
    pending_request = None
    try:
        print('输入消息排队；/sessions /use ID /new 路径 /steer 内容 /approve /reject /answer 内容 /cancel /resume /queue /schedules /quit', flush=True)
        while True:
            try:
                text = input('genesis> ').strip()
            except EOFError:
                break
            if not text:
                continue
            if text in {'/quit', '/exit'}:
                break
            try:
                if text == '/retry':
                    if pending_request is None:
                        print('没有未确认的提交。')
                        continue
                    receipt = client.request('/commands', method='POST', payload=pending_request)
                    print(json.dumps(receipt, ensure_ascii=False), flush=True)
                    pending_request = None
                    continue
                if pending_request is not None:
                    print('上一条提交尚未确认；输入 /retry 使用同一请求编号重试，或 /quit 后按该编号查询。')
                    continue
                if text == '/sessions':
                    for session in client.request('/state')['sessions']:
                        print(session['id'], session['status'], session['workspace'])
                    continue
                if text == '/schedules':
                    print(json.dumps(client.request('/schedules')['schedules'], ensure_ascii=False, indent=2), flush=True)
                    continue
                if text.startswith('/schedule '):
                    print(json.dumps(client.request('/schedules/' + text[10:].strip()), ensure_ascii=False, indent=2), flush=True)
                    continue
                if text == '/pet':
                    with ui_lock:
                        pet.toggle()
                        pet.update(shown['session']['status'])
                    continue
                if text.startswith('/use '):
                    snapshot = client.request('/sessions/' + text[5:].strip())
                    with ui_lock:
                        selected = snapshot['session']['id']
                        shown['session'] = display(snapshot)
                    continue
                if text == '/new' or text.startswith('/new '):
                    payload = {'workspace': text[4:].strip()} if text[4:].strip() else {}
                    created = client.command('create_session', payload)['result']['session_id']
                    snapshot = client.request('/sessions/' + created)
                    with ui_lock:
                        selected = created
                        shown['session'] = display(snapshot)
                    continue
                with ui_lock:
                    current = dict(shown['session'])
                operation, payload = 'submit', {'text': text}
                scheduled = schedule_command(text)
                if text == '/queue':
                    print(json.dumps(client.request('/sessions/' + selected)['session']['queue'], ensure_ascii=False, indent=2))
                    continue
                if text == '/status':
                    shown['session'] = display(client.request('/sessions/' + selected))
                    continue
                if text == '/model':
                    print(json.dumps(client.request('/state')['config'], ensure_ascii=False))
                    continue
                if scheduled is not None:
                    operation, payload = scheduled
                elif text in {'/approve', '/reject'}:
                    pending = current['pending_confirmation']
                    if not pending:
                        raise ValueError('当前没有显示中的待审批请求。')
                    operation, payload = 'approve', {'run_id': current['run_id'], 'call_id': pending['call_id'], 'digest': pending['digest'], 'approve': text == '/approve'}
                elif text.startswith('/answer '):
                    pending = current['pending_question']
                    if not pending:
                        raise ValueError('当前没有显示中的待回答问题。')
                    operation, payload = 'answer', {'run_id': current['run_id'], 'call_id': pending['call_id'], 'text': text[8:]}
                elif text.startswith('/steer '):
                    operation, payload = 'steer', {'run_id': current['run_id'], 'text': text[7:]}
                elif text == '/cancel':
                    operation, payload = 'cancel', {'run_id': current['run_id']}
                elif text == '/resume':
                    operation, payload = 'resume', {}
                elif text.startswith('/remove '):
                    operation, payload = 'queue_remove', {'request_id': text[8:].strip()}
                elif text.startswith('/permissions '):
                    operation, payload = 'permissions', {'mode': text[13:].strip()}
                elif text.startswith('/model '):
                    values = text.split(maxsplit=2)
                    if len(values) != 3:
                        raise ValueError('使用 /model 提供商 模型名称。')
                    operation, payload = 'configure', {'provider': values[1], 'model': values[2]}
                elif text.startswith('/'):
                    raise ValueError('未知服务客户端命令。')
                pending_request = {'request_id': uuid.uuid4().hex, 'operation': operation, 'session_id': selected, 'payload': payload}
                if operation == 'configure' or operation.startswith('schedule_'):
                    pending_request.pop('session_id')
                print('请求编号：' + pending_request['request_id'], flush=True)
                receipt = client.request('/commands', method='POST', payload=pending_request)
                pending_request = None
                print('已受理：' + receipt['status'], flush=True)
            except ServiceClientError as exc:
                if exc.status is not None and exc.status < 500:
                    pending_request = None
                print(str(exc), file=sys.stderr, flush=True)
            except ValueError as exc:
                print(str(exc), file=sys.stderr, flush=True)
    except KeyboardInterrupt:
        print('\n已断开客户端；服务中的任务继续运行。', flush=True)
    finally:
        stopped.set()
        watcher.join(3)
        pet.close()
    return 0

"""带单用户认证的标准库 HTTP 服务；非回环监听必须显式配置 TLS。"""

from contextlib import suppress
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import ipaddress
import json
import os
from pathlib import Path
import secrets
import ssl
from urllib.parse import parse_qs, urlsplit

from genesisai.app.service import ApplicationService
from genesisai.app.service_journal import ServiceError
from genesisai.shared.paths import application_home, default_workspace


WEB_ROOT = Path(__file__).parent / 'assets' / 'web'


def local_address(host):
    if host.casefold() == 'localhost':
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def service_token(root, filename=None):
    """服务认证令牌单独保存；不复用或输出模型密钥。"""
    path = Path(filename).expanduser().resolve() if filename else Path(root) / 'service' / 'token'
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        try:
            descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            pass
        else:
            with os.fdopen(descriptor, 'w', encoding='utf-8') as stream:
                stream.write(secrets.token_urlsafe(32) + '\n')
                stream.flush()
                os.fsync(stream.fileno())
    token = path.read_text(encoding='utf-8').strip()
    if not 32 <= len(token) <= 512 or any(char.isspace() for char in token):
        raise ValueError('服务令牌文件需要 32 至 512 个无空白字符；原文件保留。')
    return token, path


class ServiceHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, service, *, host='127.0.0.1', port=8765, token, certificate=None, private_key=None, allowed_hosts=()):
        if not local_address(host) and not (certificate and private_key):
            raise ValueError('非回环监听必须明确配置 TLS 证书及私钥。')
        if bool(certificate) != bool(private_key):
            raise ValueError('TLS 证书与私钥必须同时配置。')
        if not isinstance(token, str) or not 32 <= len(token) <= 512 or any(char.isspace() for char in token):
            raise ValueError('需要至少 32 个字符的单用户服务令牌。')
        self.service, self.token = service, token
        self.secure = bool(certificate)
        self.allowed_hosts = {host.casefold(), *(str(value).casefold() for value in allowed_hosts)}
        if local_address(host):
            self.allowed_hosts.update({'localhost', '127.0.0.1', '::1'})
        if ':' in host:
            import socket
            self.address_family = socket.AF_INET6
        super().__init__((host, port), ServiceHandler)
        try:
            if certificate:
                context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
                context.minimum_version = ssl.TLSVersion.TLSv1_2
                context.load_cert_chain(str(certificate), str(private_key))
                self.socket = context.wrap_socket(self.socket, server_side=True)
        except BaseException:
            self.server_close()
            raise


class ServiceHandler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'
    server_version = 'GenesisAI'

    def setup(self):
        super().setup()
        self.connection.settimeout(35)

    def log_message(self, *args):
        """默认不记录请求正文、令牌及 URL 参数。"""

    def handle(self):
        try:
            super().handle()
        except (ConnectionError, TimeoutError, ssl.SSLError):
            self.close_connection = True

    def _response(self, status, body, content_type='application/json; charset=utf-8'):
        payload = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode('utf-8')
        self.send_response(status)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(payload)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Referrer-Policy', 'no-referrer')
        self.send_header('Content-Security-Policy', "default-src 'self'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self' data:; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
        if self.server.secure:
            self.send_header('Strict-Transport-Security', 'max-age=31536000')
        self.end_headers()
        self.wfile.write(payload)

    def _boundary(self, authenticated=True):
        authority = self.headers.get('Host', '')
        try:
            host = urlsplit('//' + authority).hostname or ''
        except ValueError as exc:
            raise ServiceError('invalid_host', '请求主机无效。', 403) from exc
        if host.casefold() not in self.server.allowed_hosts:
            raise ServiceError('invalid_host', '此主机名未在服务配置中授权。', 403)
        origin = self.headers.get('Origin')
        expected = ('https' if self.server.secure else 'http') + '://' + authority
        if origin and origin != expected:
            raise ServiceError('cross_origin', '服务不接受跨站请求。', 403)
        if authenticated:
            authorization = self.headers.get('Authorization', '')
            if not hmac.compare_digest(authorization.encode('utf-8'), ('Bearer ' + self.server.token).encode('utf-8')):
                raise ServiceError('unauthorized', '需要有效的服务访问令牌。', 401)

    def _dispatch(self):
        parsed = urlsplit(self.path)
        static = {'/': ('index.html', 'text/html; charset=utf-8'), '/app.js': ('app.js', 'text/javascript; charset=utf-8'),
                  '/scheduler.js': ('scheduler.js', 'text/javascript; charset=utf-8'),
                  '/style.css': ('style.css', 'text/css; charset=utf-8')}
        if self.command == 'GET' and parsed.path in static:
            self._boundary(authenticated=False)
            name, kind = static[parsed.path]
            self._response(200, (WEB_ROOT / name).read_bytes(), kind)
            return
        self._boundary()
        service = self.server.service
        prefix = '/api/v1'
        path = parsed.path
        if self.command == 'GET' and path == prefix + '/state':
            result = service.state()
        elif self.command == 'GET' and path == prefix + '/schedules':
            result = service.schedules()
        elif self.command == 'GET' and path.startswith(prefix + '/schedules/'):
            result = service.schedules(path[len(prefix + '/schedules/'):])
        elif self.command == 'GET' and path.startswith(prefix + '/sessions/'):
            result = service.snapshot(path[len(prefix + '/sessions/'):])
        elif self.command == 'GET' and path.startswith(prefix + '/requests/'):
            result = service.receipt(path[len(prefix + '/requests/'):])
        elif self.command == 'GET' and path == prefix + '/events':
            query = parse_qs(parsed.query)
            try:
                after = int(query.get('after', ['0'])[0])
                wait = float(query.get('wait', ['0'])[0])
            except ValueError as exc:
                raise ServiceError('invalid_cursor', '事件游标或等待时间无效。') from exc
            result = service.events(after, wait=wait, session_id=query.get('session_id', [None])[0],
                                    server_id=query.get('server_id', [None])[0])
        elif self.command == 'POST' and path == prefix + '/commands':
            if self.headers.get_content_type() != 'application/json' or self.headers.get('Transfer-Encoding'):
                raise ServiceError('invalid_content_type', '指令需要带 Content-Length 的 application/json。', 415)
            try:
                length = int(self.headers.get('Content-Length', '0'))
            except ValueError as exc:
                raise ServiceError('invalid_length', '请求长度无效。') from exc
            if not 0 < length <= 1024 * 1024:
                raise ServiceError('request_too_large', '请求体须为 1 字节至 1 MiB。', 413)
            try:
                command = json.loads(self.rfile.read(length).decode('utf-8'))
            except (ValueError, UnicodeError) as exc:
                raise ServiceError('invalid_json', '请求体不是有效 UTF-8 JSON。') from exc
            self._response(202, service.submit(command))
            return
        else:
            raise ServiceError('not_found', '接口不存在。', 404)
        self._response(200, result)

    def _handle(self):
        try:
            self._dispatch()
        except (ConnectionError, TimeoutError, ssl.SSLError):
            self.close_connection = True
        except ServiceError as exc:
            self.close_connection = True
            with suppress(ConnectionError, TimeoutError, ssl.SSLError):
                self._response(exc.status, {'error': {'code': exc.code, 'message': exc.message}})
        except Exception:
            self.close_connection = True
            with suppress(ConnectionError, TimeoutError, ssl.SSLError):
                self._response(500, {'error': {'code': 'internal_error', 'message': '服务暂时无法完成请求，请检查宿主状态。'}})

    do_GET = _handle
    do_POST = _handle


def serve_from_args(args):
    from genesisai.app.cli import load_environment
    from genesisai.app.runtime_factory import request_timeouts_from_args
    workspace = args.workspace or default_workspace(application_home())
    load_environment(args.env_file, workspace)
    token, path = service_token(application_home(), args.service_token_file)
    options = {'max_rounds': args.max_rounds, 'max_tools': args.max_tools, 'seconds': args.seconds,
               'token_budget': args.token_budget, 'request_timeouts': request_timeouts_from_args(args)}
    service = ApplicationService(application_home(), workspace=workspace, config=args.config,
                                 config_dir=args.config_dir, runtime_options=options)
    try:
        server = ServiceHTTPServer(service, host=args.listen, port=args.port, token=token,
                                   certificate=args.tls_cert, private_key=args.tls_key, allowed_hosts=args.allowed_host)
        try:
            scheme = 'https' if server.secure else 'http'
            host = '[' + args.listen + ']' if ':' in args.listen else args.listen
            print(f'GenesisAI 运行服务：{scheme}://{host}:{server.server_address[1]}', flush=True)
            print(f'服务令牌文件：{path}；客户端断开不会取消运行。', flush=True)
            server.serve_forever(poll_interval=.2)
        except KeyboardInterrupt:
            print('正在停止服务并保存运行状态……', flush=True)
        finally:
            server.server_close()
    finally:
        service.close()
    return 0

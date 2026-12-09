"""应用服务拥有的本机浏览器连接、显式标签页授权与请求回执。"""
from dataclasses import dataclass, field
import hashlib
import hmac
import json
import os
from pathlib import Path
import secrets
import select
import socket
import socketserver
import stat
import struct
import threading
import time
import errno

from genesisai.core.browser.protocol import BROWSER_ID, EXTENSION_ID, MAX_TO_BROWSER, OPERATIONS, PROTOCOL, READ_OPERATIONS, encode, fail, origin, read_frame

SEND_TIMEOUT = 2.0


def _windows_port_listening(port):
    """查询内核 IPv4/IPv6 监听表；Windows 回环被静默丢弃时不把探测超时误认失活。"""
    import ctypes
    from ctypes import wintypes
    api = ctypes.WinDLL('iphlpapi', use_last_error=True).GetExtendedTcpTable
    api.argtypes = (ctypes.c_void_p, ctypes.POINTER(wintypes.DWORD), wintypes.BOOL, wintypes.ULONG, ctypes.c_int, wintypes.ULONG)
    api.restype = wintypes.DWORD
    for family, row_size, port_offset in ((2, 24, 8), (23, 56, 20)):
        size = wintypes.DWORD()
        result = api(None, ctypes.byref(size), False, family, 3, 0)
        if result not in (0, 122):
            raise OSError('无法读取系统监听表')
        for _ in range(3):
            buffer = ctypes.create_string_buffer(max(4, size.value))
            result = api(buffer, ctypes.byref(size), False, family, 3, 0)
            if result == 122:
                continue
            if result != 0:
                raise OSError('无法读取系统监听表')
            count, = struct.unpack_from('=I', buffer.raw)
            if 4 + row_size * count > len(buffer):
                raise OSError('系统监听表长度无效')
            for index in range(count):
                network_port, = struct.unpack_from('=I', buffer.raw, 4 + index * row_size + port_offset)
                if socket.ntohs(network_port & 0xffff) == port:
                    return True
            break
        else:
            raise OSError('系统监听表持续变化')
    return False


class SocketReader:
    """非阻塞套接字的单读者视图；写超时不能改变空闲连接的读超时。"""
    def __init__(self, connection):
        self.connection = connection

    def read(self, size):
        while True:
            readable, _, _ = select.select([self.connection], [], [], 1)
            if readable:
                try:
                    return self.connection.recv(size)
                except BlockingIOError:
                    continue


@dataclass
class Pending:
    fingerprint: str
    operation: str
    tab_id: int
    event: threading.Event = field(default_factory=threading.Event)
    result: dict | None = None


@dataclass
class Peer:
    browser_id: str
    extension_id: str
    browser_version: str
    socket: object
    write_lock: threading.Lock = field(default_factory=threading.Lock)
    grants: dict = field(default_factory=dict)
    pending: dict = field(default_factory=dict)
    tab_locks: dict = field(default_factory=dict)
    connected: bool = True

    def send(self, message):
        """锁等待和写入共用期限；对端停读时关闭通道，不留下持锁写线程。"""
        data = memoryview(encode(message, MAX_TO_BROWSER))
        deadline = time.monotonic() + SEND_TIMEOUT
        locked = self.write_lock.acquire(timeout=SEND_TIMEOUT)
        try:
            if not locked:
                raise TimeoutError('浏览器发送锁超时')
            while data:
                remaining = deadline - time.monotonic()
                if remaining <= 0 or not select.select([], [self.socket], [], remaining)[1]:
                    raise TimeoutError('浏览器发送超时')
                try:
                    sent = self.socket.send(data)
                except BlockingIOError:
                    continue
                if not sent:
                    raise ConnectionError('浏览器发送通道已关闭')
                data = data[sent:]
        except (OSError, ValueError) as exc:
            try:
                self.socket.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            if isinstance(exc, ValueError):
                raise ConnectionError('浏览器发送通道已关闭') from exc
            raise
        finally:
            if locked:
                self.write_lock.release()


class BrowserBroker:
    """只处理本机已配对扩展；授权永远绑定用户在 popup 选择的会话和运行。"""
    def __init__(self, root, *, emit=None, extension_ids=()):
        self.root = Path(root).resolve() / 'browser'
        self.emit = emit or (lambda *_: None)
        self.extension_ids = frozenset(extension_ids)
        self.server_id = secrets.token_hex(16)
        self._token = secrets.token_urlsafe(48)
        self._lock = threading.RLock()
        self._peers, self._sessions = {}, {}
        self._server = self._thread = None
        self._endpoint = None
        self.closing = False

    def start(self, *, recover_stale=False):
        """仅已持有 HostLock 的应用服务可请求恢复异常退出遗留的端点。"""
        if self._server is not None:
            return self
        if self.closing:
            raise fail('browser_service_offline', '已关闭的浏览器服务实例不能重新启用')
        broker = self
        class Handler(socketserver.StreamRequestHandler):
            rbufsize = 0
            def handle(self):
                broker._connection(self.request, self.rfile)
        class Server(socketserver.ThreadingTCPServer):
            daemon_threads = True
            allow_reuse_address = False
        if self.root.is_symlink() or (self.root.exists() and self._is_reparse(self.root.lstat())) or (self.root / 'endpoint.json').is_symlink():
            raise fail('browser_endpoint', '浏览器私有端点不能通过符号链接写入')
        self.root.mkdir(parents=True, exist_ok=True)
        path = self.root / 'endpoint.json'
        if recover_stale and path.exists():
            self._preserve_stale_endpoint(path)
        server = Server(('127.0.0.1', 0), Handler)
        endpoint = {'protocol': PROTOCOL, 'host': '127.0.0.1', 'port': server.server_address[1],
                    'server_id': self.server_id, 'token': self._token}
        created = False
        try:
            descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            created = True
            with os.fdopen(descriptor, 'w', encoding='utf-8') as stream:
                json.dump(endpoint, stream)
            self._thread = threading.Thread(target=server.serve_forever, name='genesis-browser-broker', daemon=True)
            self._thread.start()
            self._server, self._endpoint = server, endpoint
        except BaseException:
            server.server_close()
            if created:
                path.unlink(missing_ok=True)
            raise
        return self

    @staticmethod
    def _is_reparse(value):
        return bool(getattr(value, 'st_file_attributes', 0) & getattr(stat, 'FILE_ATTRIBUTE_REPARSE_POINT', 0x400))

    def _preserve_stale_endpoint(self, path):
        """只保留重命名已验证的失活端点；连接不明、活动实例和异常文件均拒绝处理。"""
        before = path.lstat()
        if not stat.S_ISREG(before.st_mode) or self._is_reparse(before) or before.st_nlink != 1 or before.st_size > 4096:
            raise fail('browser_endpoint', '遗留端点不是独立普通文件，未移动或覆盖')
        with path.open('rb') as stream:
            opened = os.fstat(stream.fileno())
            raw = stream.read(4097)
        if (before.st_dev, before.st_ino) != (opened.st_dev, opened.st_ino):
            raise fail('browser_endpoint', '遗留端点在检查期间变化，未覆盖')
        try:
            old = json.loads(raw)
            valid = (isinstance(old, dict) and old.get('protocol') == PROTOCOL and old.get('host') == '127.0.0.1'
                     and type(old.get('port')) is int and 0 < old['port'] < 65536
                     and isinstance(old.get('server_id'), str) and len(old['server_id']) == 32
                     and isinstance(old.get('token'), str) and len(old['token']) >= 32)
        except (ValueError, UnicodeError):
            valid = False
        if not valid:
            raise fail('browser_endpoint', '遗留端点格式不能确认，原文件已保留')
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            probe.settimeout(2)
            status = probe.connect_ex(('127.0.0.1', old['port']))
        if status == 0:
            raise fail('browser_endpoint_active', '已有浏览器端点仍在监听，未移动或覆盖')
        if status not in {errno.ECONNREFUSED, 10061}:
            try:
                inactive = os.name == 'nt' and not _windows_port_listening(old['port'])
            except OSError:
                inactive = False
            if not inactive:
                raise fail('browser_endpoint', '无法确认遗留端点已失活，原文件已保留')
        after = path.lstat()
        if (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns) != (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns):
            raise fail('browser_endpoint', '遗留端点在检查期间变化，未覆盖')
        # 旧文件包含已失效的随机令牌，留在同一私有目录，既不删除也不回显其内容。
        path.rename(path.with_name('endpoint.stale.' + secrets.token_hex(16) + '.json'))

    def require_session(self, session_id, run_id):
        """工具只能使用服务登记的活动运行，无法复活已结束的旧上下文。"""
        with self._lock:
            if self.closing or (session_id, run_id) not in self._sessions:
                raise fail('browser_session', '当前任务未登记或已结束，请从应用服务启动新的任务')

    def _allowed_extensions(self):
        configured = set(self.extension_ids)
        path = self.root / 'allowed_extensions.json'
        if path.exists():
            try:
                value = json.loads(path.read_text(encoding='utf-8'))
                if isinstance(value, list):
                    configured.update(item for item in value if isinstance(item, str) and EXTENSION_ID.fullmatch(item))
            except (OSError, ValueError):
                pass
        return configured

    def register_session(self, session_id, run_id, goal):
        """登记待授权任务，不授予任何标签页或网站权限。"""
        if not all(isinstance(value, str) and 0 < len(value) <= 200 for value in (session_id, run_id)):
            raise fail('browser_session', '浏览器操作需要当前会话与运行编号')
        with self._lock:
            if self.closing:
                raise fail('browser_service_offline', '浏览器服务正在关闭')
            self._sessions[(session_id, run_id)] = {'session_id': session_id, 'run_id': run_id, 'goal': str(goal)[:500]}

    def _session_list(self):
        with self._lock:
            return list(self._sessions.values())[-100:]

    def tabs(self, session_id, run_id):
        with self._lock:
            tabs = [{**{key: grant[key] for key in ('tab_id', 'origin', 'url', 'title')},
                     'browser_id': peer.browser_id, 'browser_version': peer.browser_version}
                    for peer in self._peers.values() if peer.connected for grant in peer.grants.values()
                    if (grant['session_id'], grant['run_id']) == (session_id, run_id)]
            return {'connected_browsers': sum(peer.connected for peer in self._peers.values()),
                    'tabs': tabs, 'authorization_required': not bool(tabs)}

    def target(self, session_id, run_id, browser_id, tab_id):
        with self._lock:
            peer = self._peers.get(browser_id)
            grant = peer.grants.get(tab_id) if peer and peer.connected else None
            if self.closing or not grant or (grant['session_id'], grant['run_id']) != (session_id, run_id):
                raise fail('browser_not_authorized', '请在浏览器扩展中为当前任务明确授权该标签页；普通网页权限不能代替此授权')
            return peer, dict(grant)

    def _connection(self, connection, stream):
        peer = None
        try:
            connection.settimeout(5)
            hello = read_frame(stream)
            if not isinstance(hello, dict) or hello.get('type') != 'hello' or hello.get('protocol') != PROTOCOL:
                raise fail('browser_protocol', '浏览器握手版本无效')
            if (not isinstance(hello.get('token'), str) or not hmac.compare_digest(hello['token'], self._token)
                    or hello.get('extension_id') not in self._allowed_extensions()
                    or not isinstance(hello.get('browser_id'), str) or not BROWSER_ID.fullmatch(hello['browser_id'])):
                raise fail('browser_authentication', '浏览器桥接身份未通过验证')
            connection.setblocking(False)
            peer = Peer(hello['browser_id'], hello['extension_id'], str(hello.get('browser_version', ''))[:200], connection)
            with self._lock:
                old = self._peers.get(peer.browser_id)
            if old:
                self._disconnect(old)
            with self._lock:
                if self.closing:
                    raise fail('browser_service_offline', '浏览器服务正在关闭')
                self._peers[peer.browser_id] = peer
            peer.send({'type': 'hello_ack', 'protocol': PROTOCOL, 'server_id': self.server_id, 'sessions': self._session_list()})
            while message := read_frame(SocketReader(connection)):
                self._message(peer, message)
        except Exception as exc:
            # 通道错误不回显令牌、页面内容或任意异常参数。
            if peer is None:
                try:
                    connection.sendall(encode({'type': 'connection_error', 'code': getattr(exc, 'error_type', 'browser_disconnected')}))
                except OSError:
                    pass
        finally:
            if peer:
                self._disconnect(peer)

    def _message(self, peer, message):
        if message.get('type') == 'result':
            identity = message.get('id')
            with self._lock:
                pending = peer.pending.get(identity)
                if pending is None or pending.event.is_set():
                    return
                if type(message.get('ok')) is not bool or (message['ok'] and not isinstance(message.get('data'), dict)):
                    raise fail('browser_protocol', '浏览器回执格式无效')
                pending.result = message
                pending.event.set()
            return
        if message.get('type') == 'event' and message.get('event') == 'revoked':
            self._revoke(peer, message.get('tab_id'), str(message.get('reason', '用户已解除控制'))[:200])
            return
        if message.get('type') != 'ui_request' or not isinstance(message.get('id'), str):
            raise fail('browser_protocol', '未知浏览器消息')
        try:
            operation = message.get('operation')
            if operation == 'sessions':
                value = {'sessions': self._session_list()}
            elif operation == 'grant':
                value = self._grant(peer, message)
            elif operation == 'revoke':
                self._revoke(peer, message.get('tab_id'), '用户已解除控制')
                value = {'revoked': True}
            else:
                raise fail('browser_protocol', '未知用户授权操作')
            peer.send({'type': 'ui_result', 'id': message['id'], 'ok': True, 'data': value})
        except Exception as exc:
            peer.send({'type': 'ui_result', 'id': message['id'], 'ok': False,
                       'error': {'code': getattr(exc, 'error_type', 'browser_request'), 'message': str(exc)[:300]}})

    def _grant(self, peer, message):
        tab_id = message.get('tab_id')
        session = (message.get('session_id'), message.get('run_id'))
        grant_id = message.get('grant_id')
        if type(tab_id) is not int or tab_id < 0 or not isinstance(grant_id, str) or not 16 <= len(grant_id) <= 100:
            raise fail('browser_protocol', '标签页授权字段无效')
        page_origin = origin(message.get('url'))
        with self._lock:
            if self.closing or not peer.connected:
                raise fail('browser_service_offline', '浏览器连接已关闭，不能新增授权')
            if session not in self._sessions:
                raise fail('browser_session', '授权目标任务已结束或不存在，请刷新扩展任务列表')
            prior = peer.grants.get(tab_id)
            if prior and (prior['session_id'], prior['run_id']) != session:
                raise fail('browser_busy', '该标签页已授权另一个任务，请先解除控制')
            grant = {'tab_id': tab_id, 'session_id': session[0], 'run_id': session[1], 'grant_id': grant_id,
                     'origin': page_origin, 'url': message['url'], 'title': str(message.get('title', ''))[:300]}
            peer.grants[tab_id] = grant
            peer.tab_locks.setdefault(tab_id, threading.Lock())
        self.emit('browser_granted', session[0], {'browser_id': peer.browser_id, **grant})
        return {'granted': True, 'tab_id': tab_id}

    def _revoke(self, peer, tab_id, reason):
        with self._lock:
            grant = peer.grants.pop(tab_id, None)
            for pending in peer.pending.values():
                if pending.tab_id == tab_id and pending.operation != 'release' and not pending.event.is_set():
                    # 撤销先阻止同连接尚未确认的操作；实际执行与否交由未知回执核对。
                    pending.result = {'ok': False, 'error': {'code': 'browser_revoked', 'message': reason}}
                    pending.event.set()
        if grant:
            self.emit('browser_revoked', grant['session_id'], {'browser_id': peer.browser_id, 'tab_id': tab_id, 'reason': reason})

    def _disconnect(self, peer):
        with self._lock:
            peer.connected = False
            tabs = list(peer.grants)
        for tab in tabs:
            self._revoke(peer, tab, '浏览器桥接已断开；旧授权不自动恢复')
        try:
            peer.socket.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass

    def request(self, session_id, run_id, call_id, operation, arguments, timeout=20):
        """一次请求仅发送一次；目标/版本/授权在扩展端再次核对。"""
        if operation not in OPERATIONS or not isinstance(arguments, dict) or not 0 < timeout <= 30:
            raise fail('browser_invalid_request', '浏览器操作或等待时限无效')
        peer, grant = self.target(session_id, run_id, arguments.get('browser_id'), arguments.get('tab_id'))
        if operation not in {'observe', 'release'} and not isinstance(arguments.get('page_version'), str):
            raise fail('browser_stale_observation', '操作需要最近观察返回的 page_version')
        if operation == 'navigate' and origin(arguments.get('url')) != grant['origin']:
            raise fail('browser_origin_grant', '导航跨越已授权来源；请手动前往目标页面并在扩展中重新授权')
        request_id = hashlib.sha256(json.dumps([session_id, run_id, call_id], ensure_ascii=False).encode()).hexdigest()
        message = {'type': 'command', 'id': request_id, 'session_id': session_id, 'run_id': run_id,
                   'grant_id': grant['grant_id'], 'operation': operation, 'arguments': arguments}
        fingerprint = hashlib.sha256(encode(message)).hexdigest()
        with self._lock:
            pending = peer.pending.get(request_id)
            if pending and pending.fingerprint != fingerprint:
                raise fail('duplicate_call_id', '同一浏览器调用编号对应了不同操作，未再次发送')
            if pending is None:
                if len(peer.pending) >= 512:
                    raise fail('browser_receipt_limit', '本次浏览器连接的回执已达限额，请结束任务后重新连接')
                pending = Pending(fingerprint, operation, grant['tab_id'])
                peer.pending[request_id] = pending
                fresh = True
            else:
                fresh = False
            tab_lock = peer.tab_locks[grant['tab_id']]
        if fresh:
            if not tab_lock.acquire(timeout=min(timeout, 2)):
                with self._lock:
                    pending.result = {'ok': False, 'error': {'code': 'browser_busy', 'message': '标签页正在执行另一个操作', 'executed': False}}
                    pending.event.set()
                raise fail('browser_busy', '标签页正在执行另一个操作，请重新观察后继续')
            try:
                try:
                    self.target(session_id, run_id, peer.browser_id, grant['tab_id'])
                except Exception as exc:
                    pending.result = {'ok': False, 'error': {'code': getattr(exc, 'error_type', 'browser_not_authorized'),
                                                           'message': str(exc), 'executed': False}}
                    pending.event.set()
                    raise
                peer.send(message)
                if not pending.event.wait(timeout):
                    pending.result = {'ok': False, 'error': {'code': 'browser_timeout', 'message': '浏览器未在时限内返回完整回执'}}
                    pending.event.set()
            except OSError:
                pending.result = {'ok': False, 'error': {'code': 'browser_disconnected', 'message': '浏览器连接在请求期间断开'}}
                pending.event.set()
            finally:
                tab_lock.release()
        elif not pending.event.wait(timeout):
            raise fail('unknown_execution', '原浏览器调用仍未确认，请核对页面，不要重复动作', executed=None)
        result = pending.result or {}
        if not result.get('ok'):
            error = result.get('error') or {}
            uncertain = operation not in READ_OPERATIONS | {'release'} and error.get('executed') is not False
            code = 'unknown_execution' if uncertain else error.get('code', 'browser_error')
            raise fail(code, str(error.get('message', '浏览器操作失败'))[:500], executed=None if uncertain else error.get('executed', False))
        if operation == 'release':
            self._revoke(peer, grant['tab_id'], '任务已释放标签页')
        data = result['data']
        if operation != 'release':
            if data.get('browser_id') != peer.browser_id or data.get('tab_id') != grant['tab_id']:
                raise fail('unknown_execution' if operation not in READ_OPERATIONS else 'browser_protocol',
                           '浏览器回执目标与请求不一致，请重新观察，禁止重放动作', executed=None)
            if origin(data.get('url')) != grant['origin']:
                self._revoke(peer, grant['tab_id'], '页面已跨越授权来源')
                raise fail('unknown_execution' if operation not in READ_OPERATIONS else 'browser_origin_grant',
                           '页面已跨越授权来源，请用户重新授权', executed=None)
            with self._lock:
                if grant['tab_id'] in peer.grants:
                    peer.grants[grant['tab_id']].update(url=data['url'], title=str(data.get('title', ''))[:300])
        if len(encode(result)) > 64 * 1024:
            # 详细结果随后进入正式会话/图片存储，桥接不再无限保留大截图副本。
            with self._lock:
                pending.result = {'ok': False, 'error': {'code': 'browser_receipt_expired', 'executed': True,
                    'message': '原操作已完成，大结果请查会话记录；桥接不会重复执行原动作'}}
        return data

    def release_session(self, session_id, run_id=None):
        """任务退出即撤销服务端授权，通知扩展解除附加，不等待动作回放。"""
        with self._lock:
            for key in list(self._sessions):
                if key[0] == session_id and (run_id is None or key[1] == run_id):
                    self._sessions.pop(key)
            peers = list(self._peers.values())
        for peer in peers:
            for tab_id, grant in list(peer.grants.items()):
                if grant['session_id'] == session_id and (run_id is None or grant['run_id'] == run_id):
                    try:
                        peer.send({'type': 'revoke', 'tab_id': tab_id, 'grant_id': grant['grant_id'], 'reason': '任务已结束'})
                    except OSError:
                        pass
                    self._revoke(peer, tab_id, '任务已结束')

    def close(self):
        with self._lock:
            self.closing = True
            self._sessions.clear()
            peers = list(self._peers.values())
        for peer in peers:
            self._disconnect(peer)
        if self._server:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
        path = self.root / 'endpoint.json'
        try:
            if self._endpoint is not None and json.loads(path.read_text(encoding='utf-8')) == self._endpoint:
                path.unlink()
        except (OSError, ValueError):
            pass

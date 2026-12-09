"""浏览器桥接的有界 JSON 帧与目标校验。"""
import json
import re
import struct
from urllib.parse import urlsplit

from genesisai.shared.security import ToolError

PROTOCOL = 1
NATIVE_HOST_NAME = 'com.genesisai.browser'
MAX_FRAME = 16 * 1024 * 1024
MAX_TO_BROWSER = 1024 * 1024
HEADER = struct.Struct('=I')
EXTENSION_ID = re.compile(r'^[a-p]{32}$')
BROWSER_ID = re.compile(r'^browser_[a-zA-Z0-9_-]{16,80}$')
READ_OPERATIONS = frozenset({'observe', 'screenshot', 'inspect', 'diagnostics', 'wait'})
OPERATIONS = READ_OPERATIONS | {'navigate', 'click', 'type', 'scroll', 'release', 'hover', 'key', 'viewport'}


def fail(code, message, *, executed=False):
    return ToolError(code, message, executed=executed)


def origin(url):
    """只接受普通网页源，不把浏览器内部页或文件页纳入授权。"""
    if not isinstance(url, str) or len(url) > 8000:
        raise fail('browser_invalid_url', '网页地址无效')
    parsed = urlsplit(url)
    if parsed.scheme not in {'http', 'https'} or not parsed.hostname or parsed.username or parsed.password:
        raise fail('browser_restricted_page', '首版仅允许无内嵌凭据的 HTTP/HTTPS 页面')
    try:
        port = parsed.port
    except ValueError as exc:
        raise fail('browser_invalid_url', '网页端口无效') from exc
    host = parsed.hostname.lower()
    if ':' in host:
        host = '[' + host + ']'
    suffix = '' if port in (None, 443 if parsed.scheme == 'https' else 80) else ':' + str(port)
    return parsed.scheme + '://' + host + suffix


def _object(pairs):
    value = {}
    for key, child in pairs:
        if key in value:
            raise ValueError('重复字段')
        value[key] = child
    return value


def encode(value, limit=MAX_FRAME):
    if not isinstance(value, dict):
        raise fail('browser_protocol', '桥接消息必须为 JSON 对象')
    try:
        raw = json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(',', ':')).encode('utf-8')
    except (TypeError, ValueError, RecursionError) as exc:
        raise fail('browser_protocol', '桥接消息不是有效 JSON') from exc
    if not 0 < len(raw) <= limit:
        raise fail('browser_message_limit', '浏览器消息超过本机桥接限额')
    return HEADER.pack(len(raw)) + raw


def read_frame(stream, limit=MAX_FRAME):
    """处理短读，拒绝不完整帧、重复字段和非有限 JSON 数值。"""
    def read_exact(size, eof=False):
        chunks = bytearray()
        while len(chunks) < size:
            chunk = stream.read(size - len(chunks))
            if not chunk:
                if eof and not chunks:
                    return None
                raise EOFError('浏览器桥接帧未完整接收')
            chunks.extend(chunk)
        return bytes(chunks)
    head = read_exact(HEADER.size, eof=True)
    if head is None:
        return None
    length, = HEADER.unpack(head)
    if not 0 < length <= limit:
        raise fail('browser_message_limit', '浏览器帧长度超限')
    try:
        def invalid_constant(_):
            raise ValueError('非法数值')
        value = json.loads(read_exact(length).decode('utf-8'), object_pairs_hook=_object, parse_constant=invalid_constant)
    except (ValueError, UnicodeError, RecursionError) as exc:
        raise fail('browser_protocol', '浏览器帧不是有效 UTF-8 JSON') from exc
    if not isinstance(value, dict):
        raise fail('browser_protocol', '浏览器帧必须为 JSON 对象')
    return value

"""Native Messaging 的无业务桥接；标准输出只写浏览器协议帧。"""
import json
from pathlib import Path
import re
import socket
import sys
import threading

from genesisai.core.browser.installation import registered_manifest
from genesisai.core.browser.protocol import MAX_TO_BROWSER, PROTOCOL, encode, fail, read_frame


def bridge(incoming, outgoing, application_root, extension_id):
    """认证后双向转发；令牌只在本机 socket 中使用，永不发送给页面或扩展。"""
    path = Path(application_root).resolve() / 'browser' / 'endpoint.json'
    endpoint = json.loads(path.read_text(encoding='utf-8'))
    if (endpoint.get('protocol') != PROTOCOL or endpoint.get('host') != '127.0.0.1'
            or type(endpoint.get('port')) is not int or not 1 <= endpoint['port'] <= 65535
            or not isinstance(endpoint.get('token'), str) or len(endpoint['token']) < 32):
        raise fail('browser_endpoint', '本机浏览器服务端点无效')
    hello = read_frame(incoming)
    if not hello or hello.get('type') != 'hello' or hello.get('protocol') != PROTOCOL:
        raise fail('browser_protocol', '扩展需要先发送版本握手')
    with socket.create_connection(('127.0.0.1', endpoint['port']), timeout=5) as connection:
        connection.sendall(encode({**hello, 'extension_id': extension_id, 'token': endpoint['token']}))
        connection.settimeout(None)
        reader = connection.makefile('rb')
        stopped = threading.Event()
        def send():
            try:
                while not stopped.is_set() and (message := read_frame(incoming)):
                    if message.get('type') == 'hello' or 'token' in message or 'extension_id' in message:
                        raise fail('browser_protocol', '扩展不能替换已认证桥接身份')
                    connection.sendall(encode(message))
            except Exception:
                pass
            finally:
                stopped.set()
                try:
                    connection.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
        thread = threading.Thread(target=send, name='genesis-native-sender', daemon=True)
        thread.start()
        try:
            while not stopped.is_set() and (message := read_frame(reader, MAX_TO_BROWSER)):
                outgoing.write(encode(message, MAX_TO_BROWSER))
                outgoing.flush()
        finally:
            try:
                connection.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            reader.close()
            thread.join(1)


def main():
    """浏览器只传入扩展 origin；应用根目录由已注册清单旁的绑定文件提供。"""
    try:
        match = re.fullmatch(r'chrome-extension://([a-p]{32})/', sys.argv[1] if len(sys.argv) > 1 else '')
        if not match:
            raise fail('browser_host_origin', '原生宿主必须由已注册扩展启动')
        extension_id = match.group(1)
        manifest_path, _ = registered_manifest(extension_id)
        configuration = json.loads((manifest_path.parent / 'bridge.json').read_text(encoding='utf-8'))
        if configuration.get('protocol') != PROTOCOL or configuration.get('extension_id') != extension_id:
            raise fail('browser_host_binding', '扩展 ID 与安装绑定不一致')
        bridge(sys.stdin.buffer, sys.stdout.buffer, configuration['application_root'], extension_id)
    except Exception as exc:
        # Chrome 将 stderr 用于诊断；只输出固定错误码，不回显消息或认证数据。
        sys.stderr.write('GenesisAI browser bridge: ' + getattr(exc, 'error_type', 'browser_bridge_unavailable') + '\n')
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())

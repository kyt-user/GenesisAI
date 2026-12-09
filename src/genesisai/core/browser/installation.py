"""生成可复核的原生宿主安装材料；不安装扩展、不写注册表或浏览器策略。"""
import argparse
import json
import os
from pathlib import Path
import sys

from genesisai.core.browser.protocol import EXTENSION_ID, NATIVE_HOST_NAME, PROTOCOL, fail

REGISTRY_LOCATIONS = {
    'chrome': 'Software\\Google\\Chrome\\NativeMessagingHosts\\' + NATIVE_HOST_NAME,
    'edge': 'Software\\Microsoft\\Edge\\NativeMessagingHosts\\' + NATIVE_HOST_NAME,
}


def _new_json(path, value):
    """相同材料可重复核对，拒绝覆盖已有不同配置。"""
    encoded = json.dumps(value, ensure_ascii=False, indent=2) + '\n'
    if path.exists():
        if path.read_text(encoding='utf-8') != encoded:
            raise fail('browser_install_conflict', f'已有不同安装配置，未覆盖：{path}')
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('x', encoding='utf-8') as stream:
        stream.write(encoded)


def prepare(directory, application_root, extension_id, *, executable=None):
    """先生成宿主清单、根目录绑定及 HKCU 注册文件，由用户最后安装。"""
    if not isinstance(extension_id, str) or not EXTENSION_ID.fullmatch(extension_id):
        raise fail('browser_extension_id', '请从手动加载的扩展详情复制准确的 32 字符扩展 ID')
    directory = Path(directory).resolve()
    root = Path(application_root).resolve()
    executable = Path(executable or Path(sys.executable).with_name('genesisai-browser-host.exe' if os.name == 'nt' else 'genesisai-browser-host')).resolve()
    manifest = directory / (NATIVE_HOST_NAME + '.json')
    _new_json(manifest, {'name': NATIVE_HOST_NAME, 'description': 'GenesisAI 已授权标签页的本机桥接',
                        'path': str(executable), 'type': 'stdio', 'allowed_origins': [f'chrome-extension://{extension_id}/']})
    _new_json(directory / 'bridge.json', {'protocol': PROTOCOL, 'application_root': str(root), 'extension_id': extension_id})
    registrations = []
    for browser, key in REGISTRY_LOCATIONS.items():
        # 只写注册材料文件；此函数不调用 winreg.SetValue 或 reg.exe。
        content = 'Windows Registry Editor Version 5.00\r\n\r\n[HKEY_CURRENT_USER\\' + key + ']\r\n@="' + str(manifest).replace('\\', '\\\\').replace('"', '\\"') + '"\r\n'
        target = directory / (browser + '-native-host.reg')
        if target.exists():
            if target.read_text(encoding='utf-16') != content.replace('\r\n', '\n'):
                raise fail('browser_install_conflict', f'已有不同注册材料，未覆盖：{target}')
        else:
            with target.open('x', encoding='utf-16', newline='') as stream:
                stream.write(content)
        registrations.append(str(target))
    return {'manifest': str(manifest), 'application_root': str(root), 'extension_id': extension_id,
            'native_launcher': str(executable), 'native_launcher_exists': executable.is_file(),
            'registration_files': registrations, 'installed': False, 'activation_required': True,
            'manual_steps': ['先安装本地 Python 包以生成 genesisai-browser-host 入口',
                             '在 Chrome/Edge 扩展页手动加载 app/assets/browser_extension，核对扩展权限与 ID',
                             '用户确认后执行本模块 activate，再仅导入目标浏览器对应的 HKCU 注册文件；不修改任何浏览器策略',
                             '启动 GenesisAI 本机服务，点击扩展连接并为当前任务授权当前标签页']}


def activate(directory):
    """显式安装步骤：启用已复核材料中的扩展身份，不安装扩展或修改注册表。"""
    directory = Path(directory).resolve()
    binding = json.loads((directory / 'bridge.json').read_text(encoding='utf-8'))
    manifest = json.loads((directory / (NATIVE_HOST_NAME + '.json')).read_text(encoding='utf-8'))
    extension_id = binding.get('extension_id')
    if (binding.get('protocol') != PROTOCOL or not isinstance(extension_id, str) or not EXTENSION_ID.fullmatch(extension_id)
            or manifest.get('allowed_origins') != [f'chrome-extension://{extension_id}/']):
        raise fail('browser_host_binding', '安装材料中的扩展身份不一致')
    if not Path(manifest.get('path', '')).is_file():
        raise fail('browser_native_launcher', '原生宿主入口不存在，请先安装本地 Python 包')
    path = Path(binding['application_root']).resolve() / 'browser' / 'allowed_extensions.json'
    if path.is_symlink() or path.parent.is_symlink():
        raise fail('browser_host_binding', '安装绑定不能通过符号链接写入')
    existing = json.loads(path.read_text(encoding='utf-8')) if path.exists() else []
    if not isinstance(existing, list) or any(not isinstance(item, str) or not EXTENSION_ID.fullmatch(item) for item in existing):
        raise fail('browser_host_binding', '已有扩展启用配置无效，未修改')
    if extension_id not in existing:
        path.parent.mkdir(parents=True, exist_ok=True)
        from genesisai.shared.changes import atomic_write_bytes
        atomic_write_bytes(path, (json.dumps([*existing, extension_id], indent=2) + '\n').encode('utf-8'))
    return {'activated_extension_id': extension_id, 'application_root': binding['application_root'],
            'browser_extension_installed': False, 'registry_modified': False, 'tab_access_granted': False}


def registered_manifest(extension_id):
    """从当前用户已安装的宿主注册读取绑定，不猜测浏览器用户目录。"""
    if os.name != 'nt':
        raise fail('browser_host_platform', '当前安装诊断和注册仅支持 Windows Chrome/Edge')
    import winreg
    matches = {}
    for location in REGISTRY_LOCATIONS.values():
        for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
            try:
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, location, 0, winreg.KEY_READ | view) as key:
                    manifest_path, _ = winreg.QueryValueEx(key, '')
                path = Path(manifest_path).resolve()
                value = json.loads(path.read_text(encoding='utf-8'))
                if value.get('name') == NATIVE_HOST_NAME and f'chrome-extension://{extension_id}/' in value.get('allowed_origins', []):
                    matches[path] = value
            except (OSError, ValueError, TypeError):
                continue
    if len(matches) == 1:
        return next(iter(matches.items()))
    if matches:
        raise fail('browser_host_ambiguous', '此扩展 ID 在不同浏览器注册了不同宿主绑定，请先统一安装材料；未猜测根目录')
    raise fail('browser_host_registration', '当前用户未注册允许此扩展 ID 的 GenesisAI 原生宿主')


def diagnose(application_root, extension_id=None):
    """只返回连接诊断摘要，不输出端口认证令牌。"""
    root = Path(application_root).resolve()
    endpoint = root / 'browser' / 'endpoint.json'
    result = {'platform': sys.platform, 'supported_platform': os.name == 'nt', 'endpoint_present': endpoint.is_file(),
              'native_host_registered': False, 'extension_id_valid': bool(extension_id and EXTENSION_ID.fullmatch(extension_id))}
    if endpoint.is_file():
        try:
            value = json.loads(endpoint.read_text(encoding='utf-8'))
            result.update(protocol=value.get('protocol'), broker_loopback=value.get('host') == '127.0.0.1')
        except (OSError, ValueError):
            result['endpoint_valid'] = False
    if result['extension_id_valid']:
        try:
            path, manifest = registered_manifest(extension_id)
            result.update(native_host_registered=True, manifest=str(path), native_launcher_exists=Path(manifest['path']).is_file())
        except Exception as exc:
            result['registration_issue'] = getattr(exc, 'error_type', 'browser_host_registration')
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='operation', required=True)
    setup = sub.add_parser('prepare')
    setup.add_argument('--directory', required=True)
    setup.add_argument('--root', required=True)
    setup.add_argument('--extension-id', required=True)
    setup.add_argument('--executable')
    check = sub.add_parser('diagnose')
    check.add_argument('--root', required=True)
    check.add_argument('--extension-id')
    enable = sub.add_parser('activate')
    enable.add_argument('--directory', required=True)
    args = parser.parse_args()
    result = (prepare(args.directory, args.root, args.extension_id, executable=args.executable)
              if args.operation == 'prepare' else activate(args.directory) if args.operation == 'activate'
              else diagnose(args.root, args.extension_id))
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()

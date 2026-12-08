"""验证 Linux 长路径作业通过私有短目录提供本地输入通道。"""
import json
from multiprocessing.connection import Client
import os
from pathlib import Path
import stat
import sys
from types import SimpleNamespace

import pytest

from genesisai.core.jobs import input_channel

pytestmark = pytest.mark.skipif(sys.platform != 'linux', reason='仅验证 Linux Unix socket 私有目录')


def server(root, control):
    return input_channel.InputServer(root, control, 1024,
        write=lambda _: None, close_input=lambda: None, resize=lambda *_: None,
        validate=lambda _: None, redactor=SimpleNamespace(clean=str))


def test_long_unicode_job_path_uses_private_short_directory_and_cleans_up(tmp_path, monkeypatch):
    root = tmp_path / ('中文状态目录' * 8) / ('session_' + 'a' * 16) / ('job_' + 'b' * 16)
    root.mkdir(parents=True)
    monkeypatch.setenv('TMPDIR', str(root))
    control = input_channel.create_control(root, 'session_a', 'job_a')
    stored = json.loads((root / 'control.json').read_text(encoding='utf-8'))
    assert control == stored
    assert len(str(root).encode()) > 108
    assert len(os.fsencode(stored['address'])) < 108
    directory = Path(stored['address']).parent
    assert directory.parent == Path('/tmp')
    assert not directory.exists()
    host = server(root, stored)
    try:
        host.start()
        assert stat.S_IMODE(directory.stat().st_mode) == 0o700
        assert Path(stored['address']).is_socket()
        # 使用落盘后读回的地址与密钥完成真实握手，并获得服务端拒绝无效请求的回应。
        with Client(stored['address'], family=stored['family'], authkey=bytes.fromhex(stored['key'])) as client:
            client.send_bytes(b'{}')
            assert client.poll(2)
            assert json.loads(client.recv_bytes())['code'] == 'validation_error'
    finally:
        host.close()
    assert not directory.exists()
    assert (root / 'control.json').is_file()


def test_preexisting_control_directory_is_rejected_and_preserved(tmp_path):
    control = input_channel.create_control(tmp_path, 'session_a', 'job_a')
    directory = Path(control['address']).parent
    directory.mkdir(mode=0o700)
    marker = directory / 'existing-owner'
    marker.write_text('已有目录', encoding='utf-8')
    host = server(tmp_path, control)
    try:
        with pytest.raises(FileExistsError):
            host.start()
        host.close()
        assert marker.read_text(encoding='utf-8') == '已有目录'
    finally:
        marker.unlink()
        directory.rmdir()


def test_listener_start_failure_releases_only_its_empty_directory(tmp_path, monkeypatch):
    control = input_channel.create_control(tmp_path, 'session_a', 'job_a')
    directory = Path(control['address']).parent

    def fail(*args, **kwargs):
        raise OSError('监听失败')

    monkeypatch.setattr(input_channel, 'Listener', fail)
    with pytest.raises(OSError, match='监听失败'):
        server(tmp_path, control).start()
    assert not directory.exists()


def test_close_preserves_additional_files_and_does_not_retry_removal(tmp_path):
    control = input_channel.create_control(tmp_path, 'session_a', 'job_a')
    directory = Path(control['address']).parent
    host = server(tmp_path, control)
    marker = directory / 'retain'
    try:
        host.start()
        marker.write_text('保留', encoding='utf-8')
        host.close()
        assert marker.read_text(encoding='utf-8') == '保留'
        assert not Path(control['address']).exists()
        marker.unlink()
        host.close()
        assert directory.is_dir()
    finally:
        host.close()
        marker.unlink(missing_ok=True)
        directory.rmdir()

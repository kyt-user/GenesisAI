import socket

import pytest


@pytest.fixture(autouse=True)
def no_network(monkeypatch, request):
    connect = socket.socket.connect

    def denied(connection, address, *args, **kwargs):
        # Unix socket 仅用于本机作业输入，不属于外网；Linux 的真实 pipe/PTY 测试需要它。
        if hasattr(socket, 'AF_UNIX') and connection.family == socket.AF_UNIX:
            return connect(connection, address, *args, **kwargs)
        if (request.node.get_closest_marker('local_service') and isinstance(address, tuple)
                and address[0] in {'127.0.0.1', '::1', 'localhost'}):
            return connect(connection, address, *args, **kwargs)
        raise AssertionError('Offline tests must not access network')
    monkeypatch.setattr(socket.socket, 'connect', denied)


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path, monkeypatch):
    """使用真实路径解析逻辑，但不接触用户已有的历史记录。"""
    from pathlib import Path as _Path
    monkeypatch.delenv("GENESISAI_HOME", raising=False)
    monkeypatch.setattr(_Path, 'home', classmethod(lambda cls: tmp_path / 'home'))


@pytest.fixture(autouse=True)
def _isolated_model_config(tmp_path, monkeypatch):
    """将终端管理的模型配置隔离到临时目录，不写入开发者的真实用户目录。"""
    monkeypatch.setenv('GENESISAI_CONFIG_DIR', str(tmp_path / 'genesisai-config'))
    monkeypatch.setenv('GENESISAI_MODEL_CATALOG_OFFLINE', '1')

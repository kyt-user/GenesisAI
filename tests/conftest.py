import socket
import sys
from pathlib import Path

import pytest

# 桌宠进程内测试需要系统 PyGObject；venv 不含 gi，借用同 ABI 的 dist-packages。
for _system in ('/usr/lib/python3/dist-packages', '/usr/lib64/python3/dist-packages'):
    if Path(_system).is_dir() and _system not in sys.path:
        sys.path.append(_system)


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def denied(*args, **kwargs):
        raise AssertionError('Offline tests must not access network')
    monkeypatch.setattr(socket.socket, 'connect', denied)


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path, monkeypatch):
    """Exercise real path resolution without touching the user's history."""
    from pathlib import Path as _Path
    monkeypatch.delenv("GENESISAI_HOME", raising=False)
    monkeypatch.setattr(_Path, 'home', classmethod(lambda cls: tmp_path / 'home'))


@pytest.fixture(autouse=True)
def _isolated_model_config(tmp_path, monkeypatch):
    """Keep CLI-managed model config out of the developer's real user directory."""
    monkeypatch.setenv('GENESISAI_CONFIG_DIR', str(tmp_path / 'genesisai-config'))

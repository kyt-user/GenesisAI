import builtins
import os
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from genesisai.app import desktop_pet


@pytest.mark.parametrize(('platform', 'wayland_display', 'session_type', 'configured', 'expected'), [
    ('win32', 'wayland-0', 'wayland', None, None),
    ('darwin', 'wayland-0', 'wayland', None, None),
    ('linux', None, None, None, None),
    ('linux', None, 'x11', None, None),
    ('linux', 'wayland-0', None, None, 'xcb'),
    ('linux', None, 'wayland', None, 'xcb'),
    ('linux', 'wayland-0', 'wayland', 'offscreen', 'offscreen'),
    ('win32', None, None, 'windows', 'windows'),
])
def test_pet_selects_qt_backend_for_current_desktop(
        monkeypatch, platform, wayland_display, session_type, configured, expected):
    for name, value in (('WAYLAND_DISPLAY', wayland_display), ('XDG_SESSION_TYPE', session_type),
                        ('QT_QPA_PLATFORM', configured)):
        if value is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, value)
    monkeypatch.setattr(desktop_pet, 'sys', SimpleNamespace(platform=platform))
    observed = []
    monkeypatch.setitem(sys.modules, 'genesisai.app.pet_window', SimpleNamespace(
        run_window=lambda channel: observed.append(os.environ.get('QT_QPA_PLATFORM'))))
    channel = Mock()

    desktop_pet._run_window(channel)

    assert observed == [expected]
    channel.send.assert_not_called()
    channel.close.assert_called_once_with()


def fail_window_import(monkeypatch, error):
    original = builtins.__import__

    def import_module(name, *args, **kwargs):
        if name == 'genesisai.app.pet_window':
            raise error
        return original(name, *args, **kwargs)

    monkeypatch.setattr(builtins, '__import__', import_module)


@pytest.mark.parametrize('missing', ['PySide6.QtWidgets', 'shiboken6', 'lunardate', 'imageio_ffmpeg'])
@pytest.mark.parametrize(('platform', 'executable', 'command'), [
    ('win32', r'C:\Python Test\python.exe', r"& 'C:\Python Test\python.exe'"),
    ('linux', '/home/user/venv space/bin/python', "'/home/user/venv space/bin/python'"),
])
def test_missing_pet_dependency_uses_running_python(monkeypatch, missing, platform, executable, command):
    monkeypatch.setattr(desktop_pet, 'sys', SimpleNamespace(platform=platform, executable=executable))
    fail_window_import(monkeypatch, ModuleNotFoundError(f"No module named '{missing}'", name=missing))
    channel = Mock()

    desktop_pet._run_window(channel)

    message, = channel.send.call_args.args
    assert f'{command} -m pip install -e ".[pet]"' in message
    assert missing in message
    channel.close.assert_called_once_with()


@pytest.mark.parametrize('error', [
    ModuleNotFoundError("No module named 'genesisai.app.broken'", name='genesisai.app.broken'),
    ImportError('cannot import name run_window'),
    OSError('DLL load failed'),
])
def test_internal_load_failure_does_not_suggest_reinstall(monkeypatch, error):
    fail_window_import(monkeypatch, error)
    channel = Mock()

    desktop_pet._run_window(channel)

    message, = channel.send.call_args.args
    assert str(error) in message
    assert 'pip install' not in message
    channel.close.assert_called_once_with()


def test_runtime_import_error_does_not_suggest_reinstall(monkeypatch):
    runner = Mock(side_effect=ImportError('runtime plugin failed'))
    monkeypatch.setitem(sys.modules, 'genesisai.app.pet_window', SimpleNamespace(run_window=runner))
    channel = Mock()

    desktop_pet._run_window(channel)

    message, = channel.send.call_args.args
    assert 'runtime plugin failed' in message
    assert 'pip install' not in message
    channel.close.assert_called_once_with()

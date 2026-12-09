from session_helpers import persisted_sessions
from multiprocessing import Pipe, active_children
from threading import Event
import sys

import pytest

from genesisai.app import cli
from genesisai.app.desktop_pet import DesktopPet
from genesisai.shared.messages import Response

from test_acceptance import FakeModel, call, response


def test_pet_tracks_confirmation_restore_and_cancel(tmp_path, monkeypatch):
    states = []
    monkeypatch.setattr(DesktopPet, 'show', lambda pet: states.append(pet.status))
    model = FakeModel(response(call('editor', {
        'operation': 'create', 'path': 'approval.txt', 'content': 'pending', 'source_refs': [],
    })))
    monkeypatch.setattr(cli, 'build_model', lambda _: (model, False))
    assert cli.main(['--workspace', str(tmp_path), '--prompt', 'create file']) == 2
    assert not states
    session, = persisted_sessions()
    commands = iter(['/pet', '/cancel', '/pet', '/new', '/pet', '/exit'])
    monkeypatch.setattr(cli.CliView, 'prompt', lambda self: next(commands))
    assert cli.main(['--session', session['id']]) == 0
    assert states == ['awaiting_confirmation', 'cancelled', 'idle']
    assert not (tmp_path / 'approval.txt').exists()


def test_pet_reuses_window_and_reopens_after_close(monkeypatch):
    pytest.importorskip('PySide6.QtWidgets')
    monkeypatch.setenv('QT_QPA_PLATFORM', 'offscreen')
    pet = DesktopPet()
    try:
        pet.show()
        child, = [p for p in active_children() if p.name == 'GenesisPet']
        pet.show()
        assert pet.process is child
        pet.update('awaiting_confirmation')
        assert pet.status == 'awaiting_confirmation'
        child.terminate()
        child.join(timeout=5)
        pet.update('completed')
        pet.show()
        assert pet.process is not child and pet.process.is_alive()
    finally:
        pet.close()
    assert not [p for p in active_children() if p.name == 'GenesisPet']


def test_pet_command_during_run(tmp_path, monkeypatch):
    release = Event()
    states = []

    def model_reply(_):
        assert release.wait(5)
        return Response(content='done')

    def show(pet):
        states.append(pet.status)
        release.set()

    def busy(view, runs, render):
        if not release.is_set():
            return '/pet'
        runs.future.result(timeout=5)

    commands = iter(['hello', '/exit'])
    monkeypatch.setattr(cli.sys.stdin, 'isatty', lambda: True)
    monkeypatch.setattr(cli, 'is_interactive', lambda _: True)
    monkeypatch.setattr(cli.onboarding, 'env_key', lambda _: 'fixture')
    monkeypatch.setattr(cli, 'build_model', lambda _: (FakeModel(model_reply), False))
    monkeypatch.setattr(cli.CliView, 'prompt', lambda view: next(commands))
    monkeypatch.setattr(cli.CliView, '_get_input', lambda view: None)
    monkeypatch.setattr(cli.CliView, 'prompt_running', busy)
    monkeypatch.setattr(DesktopPet, 'show', show)
    assert cli.main(['--workspace', str(tmp_path)]) == 0
    assert states == ['running']


def test_pet_toggle_opens_and_closes(tmp_path, monkeypatch):
    from types import SimpleNamespace
    calls = []

    def show(pet):
        calls.append('show')
        pet.process = SimpleNamespace(is_alive=lambda: True)

    def close(pet):
        calls.append('close')
        pet.process = None

    monkeypatch.setattr(DesktopPet, 'show', show)
    monkeypatch.setattr(DesktopPet, 'close', close)
    commands = iter(['/pet', '/pet', '/pet', '/exit'])
    monkeypatch.setattr(cli.CliView, 'prompt', lambda self: next(commands))
    monkeypatch.setattr(cli, 'build_model', lambda _: pytest.fail('开关桌宠不应启动模型'))
    assert cli.main(['--workspace', str(tmp_path)]) == 0
    assert calls == ['show', 'close', 'show', 'close']


def test_pet_window_status_bubble_and_exit(monkeypatch):
    pytest.importorskip('PySide6.QtWidgets')
    monkeypatch.setenv('QT_QPA_PLATFORM', 'offscreen')
    from genesisai.app import pet_window

    seen = []
    original = pet_window.FishPetWindow.set_status

    def record(window, status):
        original(window, status)
        seen.append((window.status, window.bubble.full_text))
        if status == 'awaiting_confirmation':
            window.set_status('completed')
            from PySide6.QtCore import QTimer
            QTimer.singleShot(500, lambda: parent.send({'type': 'close'}))

    monkeypatch.setattr(pet_window.FishPetWindow, 'set_status', record)
    parent, child = Pipe()
    parent.send({'type': 'status', 'status': 'awaiting_confirmation'})
    with parent, child:
        pet_window.run_window(child)
        assert parent.recv() is None
    assert seen == [('awaiting_confirmation', '等待确认'), ('completed', '已完成')]


def test_bubble_typewriter_and_reply_limit(monkeypatch):
    pytest.importorskip('PySide6.QtWidgets')
    monkeypatch.setenv('QT_QPA_PLATFORM', 'offscreen')
    from PySide6.QtTest import QTest
    from genesisai.app import pet_window

    app = pet_window.QApplication.instance() or pet_window.QApplication([])
    window = pet_window.FishPetWindow()
    greeting = '主人你好呀，鱼鱼给你请安啦~'
    window.bubble.show_text(greeting)
    assert window.bubble.displayed_text == ''
    QTest.qWait(200)
    assert 0 < len(window.bubble.displayed_text) < len(greeting)
    QTest.qWait(700)
    assert window.bubble.displayed_text == greeting
    assert window.bubble.dwell.isActive()
    window.say('长' * 400)
    assert window.bubble.full_text == '长' * 300 + '…'
    window.bubble.hide()
    window.player.stop()


def test_video_player_decodes_transparent_frames(monkeypatch):
    pytest.importorskip('PySide6.QtWidgets')
    monkeypatch.setenv('QT_QPA_PLATFORM', 'offscreen')
    from PySide6.QtCore import QEventLoop, QTimer
    from genesisai.app import pet_window

    app = pet_window.QApplication.instance() or pet_window.QApplication([])
    player = pet_window.VideoPlayer()
    frames = []
    done = []
    player.frame.connect(lambda image: frames.append(image))
    player.finished.connect(lambda: done.append(True))
    player.play(pet_window.FISH / '待机呼吸休闲.webm')
    loop = QEventLoop()
    player.finished.connect(loop.quit)
    QTimer.singleShot(20000, loop.quit)
    loop.exec()
    assert done
    assert len(frames) > 100
    image = frames[len(frames) // 2]
    assert image.hasAlphaChannel()
    alpha = bytes(image.constBits())[3::4]
    assert min(alpha) == 0 and max(alpha) == 255
    player.stop()
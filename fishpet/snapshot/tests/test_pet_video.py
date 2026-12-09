"""不打开桌面窗口，检查视频播放的生命周期。"""

import io
import subprocess
import threading
import time
from types import SimpleNamespace

import pytest


@pytest.fixture
def video_runtime(monkeypatch):
    monkeypatch.setenv('QT_QPA_PLATFORM', 'offscreen')
    pytest.importorskip('PySide6.QtWidgets')
    pytest.importorskip('imageio_ffmpeg')
    pytest.importorskip('lunardate')
    from genesisai.app import pet_window

    app = pet_window.QApplication.instance() or pet_window.QApplication([])
    # 这些测试只检查生命周期，无需使用完整尺寸的精灵图。
    monkeypatch.setattr(pet_window, 'DECODE_WIDTH', 32)
    monkeypatch.setattr(pet_window, 'DECODE_HEIGHT', 32)
    yield pet_window, app
    app.processEvents()


@pytest.fixture
def make_player(video_runtime):
    module, app = video_runtime
    players = []

    def create():
        player = module.VideoPlayer()
        seen = SimpleNamespace(frames=[], finished=[], failed=[])
        player.frame.connect(lambda image: seen.frames.append((time.monotonic(), image)))
        player.finished.connect(lambda: seen.finished.append(time.monotonic()))
        player.failed.connect(seen.failed.append)
        players.append(player)
        return player, seen

    yield create
    for player in players:
        player.stop()
    app.processEvents()


@pytest.fixture(scope='module')
def short_clip(tmp_path_factory):
    ffmpeg = pytest.importorskip('imageio_ffmpeg')
    path = tmp_path_factory.mktemp('pet-video') / 'short.webm'
    subprocess.run([
        ffmpeg.get_ffmpeg_exe(), '-hide_banner', '-loglevel', 'error', '-nostdin',
        '-f', 'lavfi', '-i', 'color=c=blue:s=32x32:r=20:d=0.6',
        '-c:v', 'libvpx-vp9', '-threads', '1', '-pix_fmt', 'yuv420p', str(path),
    ], check=True, capture_output=True, timeout=15,
        creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    return path


def wait_until(app, condition, timeout=8):
    deadline = time.monotonic() + timeout
    while not condition() and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.002)
    assert condition(), 'Timed out waiting for the video player'


def join_decoder(player):
    """让解码器在后台完成，同时将 Qt 事件保留在队列中。"""
    thread = player._thread
    assert thread is not None
    thread.join(timeout=8)
    assert not thread.is_alive(), 'Video decoder did not exit'


def record_processes(monkeypatch, module):
    # imageio 会用 Popen 校验一次可执行文件；这里只统计解码进程。
    module.get_ffmpeg_exe()
    original = module.subprocess.Popen
    processes = []

    def start(*args, **kwargs):
        process = original(*args, **kwargs)
        processes.append(process)
        return process

    monkeypatch.setattr(module.subprocess, 'Popen', start)
    return processes


@pytest.mark.parametrize('old_exit_code', [0, 1], ids=['finished', 'failed'])
@pytest.mark.parametrize('action', ['stop', 'switch'])
def test_queued_old_frames_and_terminal_signals_are_discarded(
        tmp_path, monkeypatch, video_runtime, make_player, old_exit_code, action):
    module, app = video_runtime
    old_clip, new_clip = tmp_path / 'old.webm', tmp_path / 'new.webm'
    old_clip.touch()
    new_clip.touch()
    processes = []

    class CompletedDecoder:
        def __init__(self, command, **kwargs):
            is_old = command[command.index('-i') + 1] == str(old_clip)
            pixel = bytes((255, 0, 0, 255) if is_old else (0, 255, 0, 255))
            self.stdout = io.BytesIO(pixel * module.DECODE_WIDTH * module.DECODE_HEIGHT)
            self.returncode = old_exit_code if is_old else 0
            if self.returncode:
                kwargs['stderr'].write(b'corrupt old clip')
            processes.append(self)

        def poll(self):
            return self.returncode

        def wait(self, timeout=None):
            return self.returncode

        def kill(self):
            self.returncode = -9

    monkeypatch.setattr(module, 'get_ffmpeg_exe', lambda: 'fixture-ffmpeg')
    monkeypatch.setattr(module.subprocess, 'Popen', CompletedDecoder)
    player, seen = make_player()
    player.play(old_clip)
    join_decoder(player)
    # 此时故意让 Qt 线程尚未处理旧片段的事件。
    assert not seen.frames and not seen.finished and not seen.failed
    if action == 'stop':
        player.stop()
    else:
        player.play(new_clip)
        join_decoder(player)
    app.processEvents()

    expected_colors = [] if action == 'stop' else ['#00ff00']
    assert [image.pixelColor(0, 0).name() for _, image in seen.frames] == expected_colors
    assert len(seen.finished) == (0 if action == 'stop' else 1)
    assert not seen.failed
    assert all(process.stdout.closed for process in processes)


def test_delayed_old_process_cannot_replace_current_decoder(
        tmp_path, monkeypatch, video_runtime, make_player):
    module, app = video_runtime
    old_clip, new_clip = tmp_path / 'old.webm', tmp_path / 'new.webm'
    old_clip.touch()
    new_clip.touch()
    old_launch_started = threading.Event()
    release_old_launch = threading.Event()
    new_read_started = threading.Event()
    processes = {}

    class TimedOutJoinThread(threading.Thread):
        def join(self, timeout=None):
    # 模拟启动耗时超过 stop 等待线程结束的时限，无需实际休眠 2 秒。
            if timeout == 2 and not release_old_launch.is_set():
                return
            super().join(timeout)

    class BlockingOutput:
        def __init__(self, process, is_old):
            self.process = process
            self.is_old = is_old
            self.closed = False

        def read(self, size):
            if not self.is_old:
                new_read_started.set()
            assert self.process.killed.wait(8), 'Decoder was not stopped'
            return b''

        def close(self):
            self.closed = True

    class DelayedDecoder:
        def __init__(self, command, **kwargs):
            is_old = command[command.index('-i') + 1] == str(old_clip)
            self.returncode = None
            self.killed = threading.Event()
            self.stdout = BlockingOutput(self, is_old)
            processes['old' if is_old else 'new'] = self
            if is_old:
                old_launch_started.set()
                assert release_old_launch.wait(8), 'Old launch was not released'

        def poll(self):
            return self.returncode

        def kill(self):
            self.returncode = -9
            self.killed.set()

        def wait(self, timeout=None):
            assert self.killed.wait(timeout if timeout is not None else 8)
            return self.returncode

    monkeypatch.setattr(module, 'threading', SimpleNamespace(
        Thread=TimedOutJoinThread, Lock=threading.Lock, Event=threading.Event))
    monkeypatch.setattr(module, 'get_ffmpeg_exe', lambda: 'fixture-ffmpeg')
    monkeypatch.setattr(module.subprocess, 'Popen', DelayedDecoder)
    player, seen = make_player()
    workers = []
    try:
        player.play(old_clip)
        workers.append(player._thread)
        assert old_launch_started.wait(3)
        player.play(new_clip)
        workers.append(player._thread)
        assert new_read_started.wait(3)
        release_old_launch.set()
        workers[0].join(timeout=3)
        assert not workers[0].is_alive()
        assert player._process is processes['new']
        player.stop()
        app.processEvents()

        assert not workers[1].is_alive()
        assert player._process is None
        assert not seen.frames and not seen.finished and not seen.failed
        assert all(process.stdout.closed for process in processes.values())
    finally:
        release_old_launch.set()
        for process in processes.values():
            process.kill()
        player.stop()
        for worker in workers:
            worker.join(timeout=3)


@pytest.mark.parametrize('rate', [0.5, 1.0, 2.0])
def test_playback_rate_changes_duration_and_delivers_paced_frames(
        short_clip, video_runtime, make_player, rate):
    module, app = video_runtime
    player, seen = make_player()
    player.play(short_clip, rate=rate)
    wait_until(app, lambda: seen.finished or seen.failed)
    assert not seen.failed
    assert len(seen.finished) == 1
    # 按帧率重采样时，末个源帧的舍入可能造成一个输出帧的误差。
    expected_frames = 0.6 * module.DECODE_FPS / rate
    assert len(seen.frames) == pytest.approx(expected_frames, abs=2)
    duration = seen.finished[0] - seen.frames[0][0]
    # 排除解码器启动时间，只设置宽松的耗时下限：较慢的 CI 机器可以耗时更长，
    # 但播放时不能一次性输出所有帧。
    assert duration >= 0.6 / rate * 0.75
    join_decoder(player)
    assert player._process is None


def test_loop_has_no_finished_signal_and_stop_reaps_decoder(
        short_clip, monkeypatch, video_runtime, make_player):
    module, app = video_runtime
    processes = record_processes(monkeypatch, module)
    player, seen = make_player()
    player.play(short_clip, loop=True)
    wait_until(app, lambda: len(processes) >= 2 and len(seen.frames) > 36)
    assert not seen.finished and not seen.failed
    worker = player._thread
    player.stop()
    count = len(seen.frames)
    app.processEvents()

    assert len(seen.frames) == count
    assert not seen.finished and not seen.failed
    assert not worker.is_alive()
    assert player._process is None
    assert all(process.poll() is not None for process in processes)
    assert all(process.stdout.closed for process in processes)


@pytest.mark.parametrize('exists', [False, True], ids=['missing', 'corrupt'])
def test_unplayable_loop_fails_once_and_does_not_restart(
        tmp_path, monkeypatch, video_runtime, make_player, exists):
    module, app = video_runtime
    path = tmp_path / 'broken.webm'
    if exists:
        path.write_bytes(b'This is not a WebM file.')
    processes = record_processes(monkeypatch, module)
    player, seen = make_player()
    player.play(path, loop=True)
    wait_until(app, lambda: seen.failed or seen.finished)
    join_decoder(player)
    app.processEvents()

    assert len(seen.failed) == 1
    assert seen.failed[0]
    assert not seen.frames and not seen.finished
    assert len(processes) == (1 if exists else 0)
    assert player._process is None
    assert all(process.poll() is not None for process in processes)
    assert all(process.stdout.closed for process in processes)

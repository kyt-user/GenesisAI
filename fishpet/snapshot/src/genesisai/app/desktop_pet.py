"""CLI 只向桌宠进程发送会话状态与文本；Qt 在子进程中加载。"""

import multiprocessing
import os
import shlex
import sys


def _run_window(channel):
    try:
        # GNOME Wayland 下原生后端无法保证置顶；XWayland 的 xcb 后端行为已验证。
        if sys.platform.startswith('linux') and (
                os.environ.get('WAYLAND_DISPLAY') or os.environ.get('XDG_SESSION_TYPE') == 'wayland'):
            os.environ.setdefault('QT_QPA_PLATFORM', 'xcb')
        try:
            from genesisai.app.pet_window import run_window
        except ModuleNotFoundError as exc:
            if (exc.name or '').split('.')[0] not in {'PySide6', 'shiboken6', 'lunardate', 'imageio_ffmpeg'}:
                raise
            if sys.platform == 'win32':
                python = "& '" + sys.executable.replace("'", "''") + "'"
            else:
                python = shlex.quote(sys.executable)
            channel.send(f'缺少桌宠依赖，请退出 Genesis 后在仓库根目录运行 {python} -m pip install -e ".[pet]"。{exc}')
            return
        run_window(channel)
    except (ImportError, OSError, RuntimeError) as exc:
        channel.send(f'桌宠启动失败：{exc}')
    finally:
        channel.close()


class DesktopPet:
    def __init__(self):
        self.status = 'idle'
        self.process = None
        self.channel = None

    def show(self):
        if self.process is not None and self.process.is_alive():
            return
        self.close()
        context = multiprocessing.get_context('spawn')
        self.channel, child = context.Pipe()
        try:
            self.process = context.Process(target=_run_window, args=(child,), name='GenesisPet', daemon=True)
            self.process.start()
            child.close()
            if not self.channel.poll(20):
                raise RuntimeError('桌宠窗口启动超时。')
            try:
                error = self.channel.recv()
            except EOFError as exc:
                raise RuntimeError('桌宠窗口未能启动。') from exc
            if error:
                raise RuntimeError(error)
            self.update(self.status)
        except BaseException:
            self.close()
            raise
        finally:
            child.close()

    def toggle(self):
        if self.process is not None and self.process.is_alive():
            self.close()
        else:
            self.show()

    def _send(self, message):
        if self.process is not None and self.process.is_alive():
            try:
                self.channel.send(message)
            except OSError:
                pass  # 用户可以在 CLI 运行中单独关闭桌宠。

    def update(self, status):
        self.status = status
        self._send({'type': 'status', 'status': status})

    def say(self, text):
        if text:
            self._send({'type': 'say', 'text': text})

    def close(self):
        if self.process is not None:
            if self.process.pid is not None:
                self._send({'type': 'close'})
                self.process.join(timeout=6)
                if self.process.is_alive():
                    self.process.terminate()
                    self.process.join()
            self.process.close()
            self.process = None
        if self.channel is not None:
            self.channel.close()
            self.channel = None

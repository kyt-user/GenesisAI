"""CLI 只向桌宠进程发送会话状态与文本；Qt 在子进程中加载。"""

import multiprocessing
import os
import site


# 系统 PyGObject 不在 venv 里；spawn 子进程会继承父进程的搜索路径，
# 故在子进程入口用 addsitedir 补上同 ABI 的系统 site 目录。
_SYSTEM_PACKAGES = ('/usr/lib/python3/dist-packages', '/usr/lib64/python3/dist-packages')


def _run_window(channel):
    try:
        # GNOME Wayland 下原生后端无法保证置顶；XWayland 的 xcb 后端行为已验证。
        os.environ.setdefault('QT_QPA_PLATFORM', 'xcb')
        for system in _SYSTEM_PACKAGES:
            if os.path.isdir(system):
                site.addsitedir(system)
        from genesisai.app.pet_window import run_window
        run_window(channel)
    except ImportError as exc:
        channel.send(f'无法加载桌宠依赖，请运行 python -m pip install -e ".[pet]"。{exc}')
    except (OSError, RuntimeError) as exc:
        channel.send(str(exc))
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
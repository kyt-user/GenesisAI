"""仅在用户主动粘贴时读取剪贴板，将图片保存为不可变的内存附件。"""

import io
import sys
import warnings

from PIL import Image, ImageGrab, ImageOps

from genesisai.core.media.images import prepare_image
from genesisai.shared.ids import uid
from genesisai.shared.messages import ImageAttachment


class _ImageBuffer(io.BytesIO):
    def __init__(self, limit):
        super().__init__()
        self.limit = limit

    def write(self, data):
        if self.tell() + len(data) > self.limit:
            raise ValueError('剪贴板图片超过单张文件大小限制，请缩小图片')
        return super().write(data)


def _windows_text():
    """在剪贴板保持打开、句柄保持锁定期间复制 CF_UNICODETEXT 内容。"""
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL('user32', use_last_error=True)
    kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
    user32.IsClipboardFormatAvailable.argtypes = [wintypes.UINT]
    user32.IsClipboardFormatAvailable.restype = wintypes.BOOL
    user32.OpenClipboard.argtypes = [wintypes.HWND]
    user32.OpenClipboard.restype = wintypes.BOOL
    user32.GetClipboardData.argtypes = [wintypes.UINT]
    user32.GetClipboardData.restype = wintypes.HANDLE
    user32.CloseClipboard.argtypes = []
    user32.CloseClipboard.restype = wintypes.BOOL
    kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalUnlock.restype = wintypes.BOOL
    kernel32.GlobalSize.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalSize.restype = ctypes.c_size_t

    if not user32.IsClipboardFormatAvailable(13):  # CF_UNICODETEXT
        return None
    if not user32.OpenClipboard(None):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        handle = user32.GetClipboardData(13)
        if not handle:
            raise ctypes.WinError(ctypes.get_last_error())
        pointer = kernel32.GlobalLock(handle)
        if not pointer:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            size = kernel32.GlobalSize(handle)
            if not size:
                raise ctypes.WinError(ctypes.get_last_error())
            # 即使剪贴板提供方遗漏 NUL 终止符，也只读取已分配的内存范围。
            raw = ctypes.string_at(pointer, size)
            end = raw.find(b'\0\0')
            while end >= 0 and end % 2:
                end = raw.find(b'\0\0', end + 1)
            return raw[:end if end >= 0 else len(raw)].decode('utf-16-le')
        finally:
            kernel32.GlobalUnlock(handle)
    finally:
        user32.CloseClipboard()


def read_clipboard(config) -> ImageAttachment | str | None:
    """返回冻结的图片像素或 Windows 文字；不支持的内容返回 None。

    仅在用户主动粘贴时调用。复制文件列表不代表授权打开其中的文件；
    文件附件仍需经过正常的路径检查。
    """
    try:
        with warnings.catch_warnings():
            warnings.simplefilter('error', Image.DecompressionBombWarning)
            captured = ImageGrab.grabclipboard()
            if isinstance(captured, list):
                return None
            if captured is None:
                return _windows_text() if sys.platform == 'win32' else None
            if not isinstance(captured, Image.Image):
                return None
            with captured:
                if captured.width * captured.height > config.max_image_pixels:
                    raise ValueError('剪贴板图片像素超过解码上限，请缩小图片')
                if getattr(captured, 'n_frames', 1) != 1:
                    raise ValueError('当前不支持粘贴动画图片，请复制静态截图')
                mode = 'RGBA' if 'A' in captured.getbands() or 'transparency' in captured.info else 'RGB'
                with ImageOps.exif_transpose(captured).convert(mode) as pixels:
                    pixels.info.clear()
                    with _ImageBuffer(config.max_image_bytes) as output:
                        pixels.save(output, format='PNG')
                        return prepare_image(output.getvalue(), uid('clipboard') + '.png', config)
    except (Image.DecompressionBombError, Image.DecompressionBombWarning) as exc:
        raise ValueError('剪贴板图片像素过多，无法安全解码') from exc
    except NotImplementedError as exc:
        raise ValueError('当前桌面无法读取剪贴板图片；Linux 需安装 wl-clipboard（Wayland）或 xclip（X11）') from exc
    except (OSError, UnicodeError) as exc:
        raise ValueError(f'无法读取剪贴板，请重新复制后重试：{exc}') from exc

import io
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

from PIL import Image
import pytest

from genesisai.app import clipboard
from genesisai.app.attachments import Attachments
from genesisai.shared.context_config import ContextConfig
from genesisai.shared.messages import ImageAttachment


def supply(monkeypatch, image):
    monkeypatch.setattr(clipboard.ImageGrab, 'grabclipboard', lambda: image)


def test_image_paste_freezes_pixels_preserves_alpha_and_does_not_create_files(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    source = Image.new('RGBA', (4, 2), (20, 30, 40, 128))
    source.putpixel((0, 0), (0, 0, 0, 0))
    supply(monkeypatch, source.copy())
    image = clipboard.read_clipboard(ContextConfig())
    source.paste('white', (0, 0, 4, 2))

    assert isinstance(image, ImageAttachment)
    assert image.name.startswith('clipboard_') and image.name.endswith('.png')
    assert (image.original_width, image.original_height) == (4, 2)
    for content in (image.original, image.data):
        with Image.open(io.BytesIO(content)) as result:
            assert result.mode == 'RGBA'
            assert result.getpixel((0, 0)) == (0, 0, 0, 0)
            assert result.getpixel((1, 1)) == (20, 30, 40, 128)
    assert not list(tmp_path.iterdir())


def test_paste_preserves_full_size_and_uses_normal_preview_budget(monkeypatch):
    supply(monkeypatch, Image.new('RGB', (40, 20), 'red'))
    image = clipboard.read_clipboard(replace(ContextConfig(), image_max_side=10))
    assert (image.original_width, image.original_height) == (40, 20)
    assert (image.width, image.height) == (10, 5)


def test_image_pixel_limit_is_checked_before_loading(monkeypatch):
    source = Image.new('RGB', (11, 10))
    load = Mock(side_effect=AssertionError('oversized image must not be decoded'))
    monkeypatch.setattr(source, 'load', load)
    supply(monkeypatch, source)
    with pytest.raises(ValueError, match='像素'):
        clipboard.read_clipboard(replace(ContextConfig(), max_image_pixels=100))
    load.assert_not_called()


def test_png_byte_limit_is_enforced_during_encoding(monkeypatch):
    supply(monkeypatch, Image.new('RGB', (10, 10), 'red'))
    with pytest.raises(ValueError, match='大小限制'):
        clipboard.read_clipboard(replace(ContextConfig(), max_image_bytes=20))


def test_animated_clipboard_image_is_rejected(monkeypatch):
    data = io.BytesIO()
    Image.new('RGB', (3, 3), 'red').save(data, format='PNG', save_all=True,
                                       append_images=[Image.new('RGB', (3, 3), 'blue')])
    supply(monkeypatch, Image.open(io.BytesIO(data.getvalue())))
    with pytest.raises(ValueError, match='动画'):
        clipboard.read_clipboard(ContextConfig())


def test_windows_text_is_returned_without_mutation(monkeypatch):
    supply(monkeypatch, None)
    monkeypatch.setattr(clipboard, 'sys', SimpleNamespace(platform='win32'))
    monkeypatch.setattr(clipboard, '_windows_text', lambda: '中文 🌈\r\n second line ')
    assert clipboard.read_clipboard(ContextConfig()) == '中文 🌈\r\n second line '


@pytest.mark.parametrize('valid', [True, False])
def test_windows_text_handle_is_released_even_for_invalid_unicode(monkeypatch, valid):
    import ctypes

    # NUL 终止符之后的字节属于已分配内存，不属于复制的文字。
    raw = ('中文 🌈\r\n'.encode('utf-16-le') if valid else b'\x00\xd8') + b'\0\0\x00\xd8\xff'
    storage = ctypes.create_string_buffer(raw, len(raw))
    user = SimpleNamespace(
        IsClipboardFormatAvailable=Mock(return_value=True), OpenClipboard=Mock(return_value=True),
        GetClipboardData=Mock(return_value=123), CloseClipboard=Mock(return_value=True))
    kernel = SimpleNamespace(
        GlobalLock=Mock(return_value=ctypes.addressof(storage)),
        GlobalUnlock=Mock(return_value=True), GlobalSize=Mock(return_value=len(raw)))
    monkeypatch.setattr(ctypes, 'WinDLL', lambda name, **kwargs: user if name == 'user32' else kernel,
                        raising=False)

    if valid:
        assert clipboard._windows_text() == '中文 🌈\r\n'
    else:
        with pytest.raises(UnicodeError):
            clipboard._windows_text()
    kernel.GlobalUnlock.assert_called_once_with(123)
    user.CloseClipboard.assert_called_once_with()


def test_copied_file_list_does_not_open_files_or_fall_through_to_text(tmp_path, monkeypatch):
    supply(monkeypatch, [str(tmp_path / 'private.png')])
    text = Mock(side_effect=AssertionError('file drops do not imply a text paste'))
    monkeypatch.setattr(clipboard, '_windows_text', text)
    assert clipboard.read_clipboard(ContextConfig()) is None
    text.assert_not_called()


@pytest.mark.parametrize('platform', ['win32', 'linux', 'darwin'])
def test_empty_clipboard_is_not_an_error(monkeypatch, platform):
    supply(monkeypatch, None)
    monkeypatch.setattr(clipboard, 'sys', SimpleNamespace(platform=platform))
    monkeypatch.setattr(clipboard, '_windows_text', lambda: None)
    assert clipboard.read_clipboard(ContextConfig()) is None


@pytest.mark.parametrize(('error', 'message'), [
    (OSError('clipboard is busy'), '重新复制'),
    (NotImplementedError('no wl-paste or xclip'), 'wl-clipboard'),
    (Image.DecompressionBombError('too large'), '像素'),
    (Image.DecompressionBombWarning('too large'), '像素'),
])
def test_clipboard_os_failures_are_actionable(monkeypatch, error, message):
    monkeypatch.setattr(clipboard.ImageGrab, 'grabclipboard', Mock(side_effect=error))
    with pytest.raises(ValueError, match=message):
        clipboard.read_clipboard(ContextConfig())


def test_pending_quota_failure_preserves_existing_draft_and_new_pixels(tmp_path, monkeypatch):
    supply(monkeypatch, Image.new('RGB', (5, 5), 'red'))
    first = clipboard.read_clipboard(ContextConfig())
    supply(monkeypatch, Image.new('RGB', (5, 5), 'blue'))
    second = clipboard.read_clipboard(ContextConfig())
    config = replace(ContextConfig(), max_pending_image_bytes=first.storage_bytes)
    draft = Attachments()
    assert draft.add_image(first, config) is first
    with pytest.raises(ValueError, match='配额'):
        draft.add_image(second, config)
    assert draft.request('keep my words').images == (first,)
    assert draft.request('keep my words').text == 'keep my words'
    assert second.original

    # 文件附件与剪贴板附件共用同一个总配额。
    path = tmp_path / 'second.png'
    path.write_bytes(second.original)
    access = SimpleNamespace(read=lambda value: value)
    with pytest.raises(ValueError, match='配额'):
        draft.add(path, access, config)
    assert draft.request('').images == (first,)
    draft.consume((first,))
    assert not draft.request('').images

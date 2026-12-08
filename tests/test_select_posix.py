"""通过真实 POSIX 伪终端验证菜单按键读取，不连接模型或图形桌面。"""

import json
import os
import subprocess
import sys
import time

import pytest


pytestmark = pytest.mark.skipif(os.name == "nt", reason="需要 POSIX 伪终端")


def read_keys(chunks, count=1, *, setup=""):
    """在隔离进程中读按键，并验证退出时恢复终端属性。"""
    import termios

    master, slave = os.openpty()
    script = (
        "import json, termios\n"
        "from genesisai.app import select\n"
        "old = termios.tcgetattr(0)\n"
        + setup
        + f"values = [select._read_key() for _ in range({count})]\n"
        "print(json.dumps({'values': values, 'restored': termios.tcgetattr(0) == old}))\n"
    )
    process = None
    try:
        process = subprocess.Popen(
            [sys.executable, "-c", script], stdin=slave,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        if chunks:
            deadline = time.monotonic() + 5
            while termios.tcgetattr(slave)[3] & termios.ICANON:
                if process.poll() is not None:
                    raise AssertionError(process.communicate()[1].decode("utf-8"))
                if time.monotonic() >= deadline:
                    raise AssertionError("菜单未进入按键读取状态")
                time.sleep(0.005)
            for delay, content in chunks:
                if delay:
                    time.sleep(delay)
                os.write(master, content)
        output, errors = process.communicate(timeout=3)
        assert process.returncode == 0, errors.decode("utf-8")
        result = json.loads(output)
        assert result["restored"]
        return result["values"]
    finally:
        if process is not None and process.poll() is None:
            process.kill()
            process.communicate(timeout=3)
        os.close(master)
        os.close(slave)


@pytest.mark.parametrize("character", ["é", "中", "🌈"])
def test_utf8_character_is_read_whole(character):
    assert read_keys([(0, character.encode("utf-8"))]) == [character]


def test_utf8_bytes_can_arrive_separately():
    assert read_keys([(0, b"\xe4"), (0.02, b"\xb8"), (0.02, b"\xad")]) == ["中"]


def test_pasted_characters_and_following_arrow_are_not_discarded():
    assert read_keys([(0, "中文🌈A".encode("utf-8") + b"\x1b[A")], 5) == [
        "中", "文", "🌈", "A", "up",
    ]


@pytest.mark.parametrize(("keys", "expected"), [
    (b"\x1b", "esc"), (b"\x1b[A", "up"), (b"\x1b[1~", "home"),
    (b"\x03", "interrupt"), (b"\x7f", "backspace"), (b"\t", "tab"),
    (b"\r", "enter"),
])
def test_control_keys_keep_their_meaning(keys, expected):
    assert read_keys([(0, keys)]) == [expected]


def test_arrow_does_not_consume_the_following_character():
    assert read_keys([(0, b"\x1b[A" + "中".encode("utf-8"))], 2) == ["up", "中"]


@pytest.mark.parametrize("keys", [b"\xff", b"\xe4"])
def test_invalid_or_incomplete_utf8_does_not_wait_forever(keys):
    assert read_keys([(0, keys)]) == [""]


@pytest.mark.parametrize("pieces", [[b""], [b"\x1b", b""], [b"\xe4", b""]])
def test_eof_cancels_without_spinning_and_restores_terminal(pieces):
    # 真实 PTY 断开会同时撤销终端属性；只替换读取结果，单独检查 EOF 分支及属性恢复。
    setup = (
        "import select as native_select\n"
        f"pieces = iter({pieces!r})\n"
        "select.os.read = lambda fd, size: next(pieces)\n"
        "native_select.select = lambda read, write, error, timeout: (read, [], [])\n"
    )
    assert read_keys([], setup=setup) == ["esc"]

"""验证共享项目中的解释器选择遵循当前平台和 POSIX 执行权限。"""

import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from genesisai.core.extensions.tools.shell import python_support


def interpreter(root, environment, relative):
    path = root / environment / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("测试解释器", encoding="utf-8")
    return path


@pytest.mark.parametrize(("platform", "relative"), [
    ("nt", "Scripts/python.exe"),
    ("posix", "bin/python"),
])
def test_select_python_uses_current_platform_and_prefers_dot_venv(tmp_path, monkeypatch, platform, relative):
    for environment in (".venv", "venv"):
        for layout in ("Scripts/python.exe", "bin/python"):
            interpreter(tmp_path, environment, layout)
    access = Mock(return_value=True)
    monkeypatch.setattr(python_support, "os", SimpleNamespace(name=platform, access=access, X_OK=os.X_OK))

    assert python_support.select_python(tmp_path) == ((tmp_path / ".venv" / relative).absolute(), ".venv")
    if platform == "nt":
        access.assert_not_called()


@pytest.mark.parametrize(("platform", "foreign_layout"), [
    ("nt", "bin/python"),
    ("posix", "Scripts/python.exe"),
])
def test_foreign_virtualenv_uses_running_interpreter(tmp_path, monkeypatch, platform, foreign_layout):
    for environment in (".venv", "venv"):
        interpreter(tmp_path, environment, foreign_layout)
    monkeypatch.setattr(python_support, "os", SimpleNamespace(name=platform, access=lambda *_: True, X_OK=os.X_OK))

    assert python_support.select_python(tmp_path) == (Path(sys.executable).absolute(), "genesisai")


@pytest.mark.parametrize("second_usable", [False, True])
def test_posix_skips_nonexecutable_interpreter(tmp_path, monkeypatch, second_usable):
    first = interpreter(tmp_path, ".venv", "bin/python")
    second = interpreter(tmp_path, "venv", "bin/python")
    access = Mock(side_effect=lambda path, mode: second_usable and path == second)
    monkeypatch.setattr(python_support, "os", SimpleNamespace(name="posix", access=access, X_OK=os.X_OK))

    expected = (second.absolute(), "venv") if second_usable else (Path(sys.executable).absolute(), "genesisai")
    assert python_support.select_python(tmp_path) == expected
    assert [call.args for call in access.call_args_list] == [(first, os.X_OK), (second, os.X_OK)]


@pytest.mark.skipif(os.name == "nt", reason="需要真实 POSIX 文件执行权限")
def test_posix_uses_actual_executable_permission(tmp_path):
    path = interpreter(tmp_path, ".venv", "bin/python")
    path.chmod(0o600)
    assert python_support.select_python(tmp_path) == (Path(sys.executable).absolute(), "genesisai")

    path.chmod(0o700)
    assert python_support.select_python(tmp_path) == (path.absolute(), ".venv")


@pytest.fixture
def symlink_environment(tmp_path):
    """创建不含 pip 的真实虚拟环境，验证链接入口而非模拟路径。"""
    import venv

    environment = tmp_path / ".venv"
    venv.EnvBuilder(with_pip=False, symlinks=True).create(environment)
    entry = environment / "bin" / "python"
    assert entry.is_symlink()
    return environment, entry


def assert_runtime_prefix(entry, environment):
    """实际运行被选中的解释器，防止路径断言掩盖虚拟环境失效。"""
    result = subprocess.run(
        [str(entry), "-c", "import json, sys; print(json.dumps([sys.prefix, sys.base_prefix]))"],
        check=True, capture_output=True, text=True, encoding="utf-8", timeout=10,
    )
    prefix, base_prefix = map(Path, json.loads(result.stdout))
    assert prefix.resolve() == environment.resolve()
    assert prefix.resolve() != base_prefix.resolve()


@pytest.mark.skipif(os.name == "nt", reason="需要真实 POSIX 虚拟环境解释器链接")
def test_project_virtualenv_symlink_keeps_runtime_prefix(tmp_path, symlink_environment):
    environment, entry = symlink_environment
    selected, source = python_support.select_python(tmp_path)
    assert source == ".venv"
    assert selected == entry.absolute()
    assert_runtime_prefix(selected, environment)


@pytest.mark.skipif(os.name == "nt", reason="需要真实 POSIX 虚拟环境解释器链接")
def test_running_virtualenv_fallback_keeps_runtime_prefix(tmp_path, monkeypatch, symlink_environment):
    environment, entry = symlink_environment
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.setattr(python_support, "sys", SimpleNamespace(executable=str(entry)))
    selected, source = python_support.select_python(project)
    assert source == "genesisai"
    assert selected == entry.absolute()
    assert_runtime_prefix(selected, environment)


@pytest.mark.skipif(os.name == "nt", reason="需要真实 POSIX 虚拟环境解释器链接")
def test_frontend_command_keeps_host_virtualenv_prefix(tmp_path, monkeypatch, symlink_environment):
    environment, entry = symlink_environment
    project = tmp_path / "frontend"
    project.mkdir()
    (project / "index.html").write_text("<!doctype html><title>测试</title>", encoding="utf-8")
    monkeypatch.setattr(python_support, "sys", SimpleNamespace(executable=str(entry)))
    command, details = python_support.automatic_frontend_command(project)
    assert details["test_framework"] == "frontend_static"
    assert command[0] == str(entry.absolute())
    assert command[1:] == ["-m", "genesisai.core.extensions.tools.shell.static_validate", "."]
    assert_runtime_prefix(command[0], environment)

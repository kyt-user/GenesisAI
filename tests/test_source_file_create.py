import json
import time

import pytest

from genesisai.agent.loop import Runner
from genesisai.core.development.policy import DevelopmentPolicy
from genesisai.core.tools.tool_runtime import ToolRuntime
from genesisai.shared.security import Access
from genesisai.core.persistence.session import Session
from genesisai.shared.messages import Response
from test_acceptance import FakeModel, call, response


@pytest.fixture
def source_runtime(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    store = Session(workspace / ".genesis", workspace=workspace)
    store.record.apply(grants=[str(workspace)], output=str(workspace), deadline=time.time() + 300)
    store.commit()
    runtime = ToolRuntime(
        store,
        Access([workspace], workspace, store.root, workspace_root=workspace),
        permission_mode="auto",
        providers=[],
    )
    return workspace, store, runtime


def create(runtime, path, content, call_id="create"):
    return runtime.execute({
        "id": call_id,
        "name": "editor",
        "arguments": json.dumps({
            "operation": "create", "path": path, "content": content, "source_refs": [],
        }),
    })


@pytest.mark.parametrize(
    ("path", "content"),
    [
        ("main.py", "src_index = 1\nprint(src_index)\n"),
        ("src/Main.java", "public class Main { public static void main(String[] args) {} }\n"),
        ("index.html", "<!doctype html><html><body>ok</body></html>\n"),
        ("app.css", "body { color: #123; }\n"),
        ("app.js", "const answer = 42;\n"),
        ("pyproject.toml", "[project]\nname = \"demo\"\n"),
        ("config.yaml", "enabled: true\n"),
        ("Makefile", "all:\n\t@echo ok\n"),
        ("schema.custom", "type Query { answer: Int }\n"),
    ],
)
def test_source_and_config_files_are_created_verbatim_and_recorded(source_runtime, path, content):
    workspace, store, runtime = source_runtime

    result = create(runtime, path, content, call_id="create_" + path.replace("/", "_"))

    assert result["ok"]
    assert result["data"]["kind"] == "source"
    # 文件分类不等于软件工程验收要求；代码任务仍由策略强制验证。
    assert 'requires_verification' not in result['data']
    assert DevelopmentPolicy().requires_change_verification(result, run_state={'protocols': ['coding']})
    assert not DevelopmentPolicy().requires_change_verification(result, run_state={'profile': 'local_files', 'protocols': []})
    assert (workspace / path).read_text(encoding="utf-8") == content
    assert any((change.get('path') == str((workspace / path).resolve()) for change in store.record.changes))


@pytest.mark.parametrize("path", ["game.exe", "plugin.dll", "bundle.zip", "image.png", "document.pdf"])
def test_binary_formats_are_rejected(source_runtime, path):
    workspace, _, runtime = source_runtime

    result = create(runtime, path, "not really binary")

    assert result["error"]["code"] == "unsupported_format"
    assert not (workspace / path).exists()


@pytest.mark.parametrize("path", ["../escape.py", ".env", ".env.local", ".genesis/secret.py"])
def test_source_create_respects_workspace_and_secret_boundaries(source_runtime, path):
    workspace, _, runtime = source_runtime

    runtime.set_permission("user")
    result = create(runtime, path, "secret")

    assert result["error"]["code"] == "permission_denied"
    assert not (workspace / path).exists()


def test_existing_source_is_not_overwritten(source_runtime):
    workspace, _, runtime = source_runtime
    target = workspace / "main.py"
    target.write_text("original\n", encoding="utf-8")

    result = create(runtime, "main.py", "replacement\n")

    assert result["error"]["code"] == "target_exists"
    assert target.read_text(encoding="utf-8") == "original\n"


def test_malformed_html_is_created_but_not_marked_verified(source_runtime):
    _, _, runtime = source_runtime

    result = create(runtime, "broken.html", "<html><body><script>function x( {</script></body></html>")

    assert result["ok"]
    assert result["data"]["validation"]["passed"] is False
    assert result["data"]["validation"]["errors"]


@pytest.mark.parametrize('path,content', [('report.json', '{"count": 3}'), ('report.csv', 'name,count\na,3\n')])
def test_report_classification_does_not_require_software_verification(source_runtime, path, content):
    """报告仍明确免于软件专项验证，JSON 不因未在策略后缀表中而改变语义。"""
    _, _, runtime = source_runtime
    result = create(runtime, path, content)
    assert result['ok'] and result['data']['kind'] == 'report'
    assert result['data']['requires_verification'] is False
    assert not DevelopmentPolicy().requires_change_verification(result, run_state={'protocols': ['coding']})


def test_code_creation_without_actual_verification_cannot_complete(source_runtime):
    """去掉源文件的推断字段后，真实代码任务仍不能只凭创建成功完成。"""
    workspace, store, runtime = source_runtime
    model = FakeModel(
        response(call('editor', {'operation': 'create', 'path': 'main.py',
                                 'content': 'def add(a, b):\n    return a + b\n'}, 'create_code')),
        *(Response(content='代码已经完成。') for _ in range(4)),
    )
    result = Runner(model, runtime).start('编写代码，实现 main.py 中的 add 函数。')
    assert result['status'] == 'partial', result
    assert (workspace / 'main.py').is_file()
    state = store.record.run_runtime
    assert 'coding' in state['protocols'] and state['verification_required']
    assert not state['verification_succeeded']

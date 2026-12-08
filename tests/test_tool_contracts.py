from genesisai.core.extensions.tools.web.contracts import SearchPage
import json
from pathlib import Path

import pytest

from genesisai.shared.security import Access
from genesisai.core.persistence.session import Session
from genesisai.core.tools.tool_runtime import ToolRuntime
import genesisai.core.tools.executor as executor_module


BUSINESS = [
    "read_files",
    "list_files",
    "search_codebase",
    "editor",
    "run_commands",
    "fetch_web_content",
    "plan",
    "attempt_completion",
    "use_skill",
]
RESULT_FIELDS = {"call_id", "ok", "data", "error", "source_refs", "artifact_refs", "truncated", "observations"}


def tool_call(name, args, call_id):
    return {"id": call_id, "name": name, "arguments": json.dumps(args, ensure_ascii=False)}


@pytest.fixture
def runtime(tmp_path):
    inputs = tmp_path / "input"
    inputs.mkdir()
    (inputs / "note.md").write_text("needle", encoding="utf-8")
    (inputs / "needle.bin").write_bytes(b"\x00\x01")
    store = Session(tmp_path / "work")
    output = tmp_path / "output"
    store.record.apply(grants=[str(inputs)], output=str(output))
    store.commit()
    runtime = ToolRuntime(store, Access([inputs], output, store.root), providers=[], permission_mode="auto")
    return inputs, output, store, runtime


def test_business_specs_are_the_single_model_schema_source(runtime):
    expected_permissions = {
        "read_files": "read",
        "list_files": "read",
        "search_codebase": "read",
        "editor": "write",
        "run_commands": "shell",
        "fetch_web_content": "network",
        "plan": "core",
        "attempt_completion": "core",
        "use_skill": "core",
    }
    definitions = {item["function"]["name"]: item["function"] for item in (desc.definition() for desc in runtime[3].catalog.available_tools())}

    assert set(BUSINESS).issubset(definitions)
    for name in BUSINESS:
        descriptor = runtime[3].registry.get(name)
        assert definitions[name]["parameters"] is descriptor.spec.parameters
        assert descriptor.spec.permission == expected_permissions[name]


def test_success_and_failure_results_use_one_outer_shape(runtime):
    success = runtime[3].execute(tool_call("read_files", {"path": "note.md"}, "ok"))
    failure = runtime[3].execute(tool_call("read_files", {"path": "missing.md"}, "bad"))

    assert set(success) == set(failure) == RESULT_FIELDS
    assert success["ok"] and success["error"] is None
    assert not failure["ok"] and set(failure["error"]) == {"code", "message", "retryable", "execution_state"}
    assert failure["error"]["execution_state"] == "finished"


def test_search_codebase_matches_filename_even_if_content_is_unsupported(runtime):
    result = runtime[3].execute(
        tool_call("search_codebase", {"path": ".", "query": "needle", "mode": "content"}, "search")
    )
    names = {Path(item["path"]).name for item in result["data"]["files"]}

    assert {"note.md", "needle.bin"}.issubset(names)
    assert any(Path(path).name == "needle.bin" for path in result["data"]["skipped"])


def test_list_files_reaches_files_beyond_old_scan_cap(runtime):
    for index in range(1000):
        (runtime[0] / f"bulk-{index:04}.txt").write_text("x", encoding="utf-8")
    result = runtime[3].execute(tool_call("list_files", {"path": ".", "offset": 999}, "scan_cap"))

    assert result["ok"]
    assert not result["truncated"]
    assert len(result["data"]["files"]) == 3
    assert result["data"]["next_offset"] is None


def test_editor_copy_rejects_directory_source(runtime):
    (runtime[0] / "folder").mkdir()
    result = runtime[3].execute(
        tool_call("editor", {"operation": "copy", "source": "folder", "path": "folder-copy"}, "copy_dir")
    )

    assert result["error"]["code"] == "invalid_source"
    assert not (runtime[1] / "folder-copy").exists()


def test_fetch_web_content_uses_requested_result_count(runtime):
    class Provider:
        name = "many"

        def search(self, query, limit=5):
            values = [{"title": str(index), "url": f"https://example.com/{index}"} for index in range(10)]
            end = query.offset + limit
            return SearchPage(values[query.offset:end], end if end < len(values) else None)

    runtime[3].providers = [Provider()]
    result = runtime[3].execute(tool_call("fetch_web_content", {"query": "bounded", 'result_count': 8}, "many"))

    assert result["ok"]
    assert len(result["data"]["hits"]) == 8 and result['data']['next_offset'] == 8


def test_unexpected_implementation_error_does_not_expose_message(runtime):
    class Broken:
        def prepare(self, context, args):
            return None

        def execute(self, context, args):
            raise RuntimeError("API_KEY=private-secret")

    runtime[3].loader._cache["read_files"] = Broken()
    result = runtime[3].execute(tool_call("read_files", {"path": "note.md"}, "secret"))

    assert result["error"]["code"] == "execution_error"
    assert "private-secret" not in result["error"]["message"]


def test_executor_has_no_business_dispatch_and_tools_do_not_call_models():
    root = Path(__file__).resolve().parents[1] / "src" / "genesisai"
    executor = (root / "core" / "tools" / "executor.py").read_text(encoding="utf-8")
    assert {"DEFIN" + "ITIONS"}.isdisjoint(vars(executor_module))
    assert not any(f'call["name"] == "{name}"' in executor for name in BUSINESS)
    for implementation in (root / "core" / "extensions" / "tools").glob("*/*/implementation.py"):
        text = implementation.read_text(encoding="utf-8")
        assert ".chat(" not in text and "build_model" not in text

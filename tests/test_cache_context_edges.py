"""检查历史前后分离后，可选资料裁剪、再次压缩与工具配对的边界。"""

import copy
import json
from dataclasses import asdict
from types import SimpleNamespace

import pytest

from genesisai.core.persistence.session import Session
from genesisai.core.prompt.compaction import estimate_tokens, fingerprint, message_units
from genesisai.core.prompt.context_budgeter import ContextBudgeter
from genesisai.core.prompt.context_sources import project_context
from genesisai.core.prompt.providers import ContextBlock, ContextProviders


def make_budgeter(tmp_path, *, limit=12000, optional_prefix="", optional_tail=""):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    store = Session(tmp_path / "state", workspace=workspace)
    composer = SimpleNamespace(compose=lambda profile, state, **kwargs: SimpleNamespace(
        stable="STABLE_POLICY", dynamic="DYNAMIC_STATE:" + state["phase"], names=[], hashes={},
    ))
    budgeter = ContextBudgeter(store, composer, config={
        "max_input_tokens": limit, "context_window": 200000,
        "history_tokens": 150000, "output_reserve_tokens": 1024,
        "safety_margin_tokens": 256, "summary_max_tokens": 512,
        "preserve_recent_tokens": 800, "strategy": "basic",
    })
    providers = ContextProviders()
    blocks = [ContextBlock("rules", "USER_RULES", trust="user_instruction", required=True)]
    if optional_prefix:
        blocks.append(ContextBlock("optional_prefix", optional_prefix, token_budget=100000))
    blocks.append(ContextBlock("runtime", "TAIL_REFERENCE", required=True, placement="tail"))
    if optional_tail:
        blocks.append(ContextBlock("optional_tail", optional_tail, token_budget=100000, placement="tail"))
    providers.register("fixture", lambda request: blocks)
    budgeter.providers = providers
    return store, budgeter


def history(count=12, size=3000):
    values = [{"role": "user", "content": "当前任务：保留接口，不删除文件。"}]
    for index in range(count):
        calls = [{"id": f"c{index}_{part}", "name": "read_files", "arguments": json.dumps({"path": f"file{part}.txt"})}
                 for part in range(2)]
        values.append({"role": "assistant", "content": None, "tool_calls": calls})
        for call in reversed(calls):
            values.append({"role": "tool", "tool_call_id": call["id"],
                           "content": json.dumps({"ok": True, "data": {"text": "x" * size}})})
    values.append({"role": "system", "content": "LATEST_DIAGNOSTIC: 调用未执行，先纠正参数。",
                   "metadata": {"context_source": "recovery", "recovery_kind": "tool_protocol"}})
    return values


def assert_boundaries(budgeter, request):
    values = [asdict(message) for message in request]
    assert values[0]["content"] == "STABLE_POLICY"
    assert values[1]["content"] == "USER_RULES"
    dynamic = [index for index, value in enumerate(values) if (value.get("metadata") or {}).get("context_source") == "protocol_and_state"]
    runtime = [index for index, value in enumerate(values) if (value.get("metadata") or {}).get("context_source") == "runtime"]
    assert len(dynamic) == len(runtime) == 1
    assert dynamic[0] < runtime[0]
    assert values[runtime[0]]["role"] == "user"
    assert "不是新的用户任务或授权" in values[runtime[0]]["content"]
    assert all(index < dynamic[0] for index, value in enumerate(values) if value.get("tool_calls") or value["role"] == "tool")
    message_units(values)
    checkpoint = budgeter.store.record.context_checkpoint
    if checkpoint:
        assert not any((value.get("metadata") or {}).get("context_source") in {"runtime", "protocol_and_state", "rules"}
                       for value in checkpoint["messages"])
        message_units(checkpoint["messages"])


@pytest.mark.parametrize("mode", ["auto", "manual", "overflow_recovery"])
def test_compaction_keeps_tail_outside_history_and_retains_recovery(tmp_path, mode):
    store, budgeter = make_budgeter(tmp_path)
    store.record.messages = history()
    original = copy.deepcopy(store.record.messages)
    store.record.run_runtime["partial_response"] = "HOST_RECOVERY_REMINDER"
    request = budgeter.prepare(budgeter.build("direct_answer", recovery=True), [], mode=mode)
    assert_boundaries(budgeter, request)
    assert store.record.messages == original
    assert store.record.context_checkpoint
    assert sum("HOST_RECOVERY_REMINDER" in (item.content or "") for item in request) == 1
    assert sum("LATEST_DIAGNOSTIC" in (item.content or "") for item in request) == 1
    assert request[-1].role == "user" and "HOST_RECOVERY_REMINDER" in request[-1].content


def test_dropped_optional_prefix_does_not_shift_tail_on_second_prepare(tmp_path):
    store, budgeter = make_budgeter(tmp_path, optional_prefix="p" * 30000, optional_tail="TAIL_OPTIONAL")
    store.record.messages = [{"role": "user", "content": "current " * 1800}]
    built = budgeter.build("direct_answer")
    assert budgeter._prefix_length == 3
    first = budgeter.prepare(built, [])
    assert budgeter._prefix_length == 2
    assert store.record.run_runtime["context_report"]["optional_blocks_omitted"] == 1
    second = budgeter.prepare(first, [])
    assert [asdict(message) for message in second] == [asdict(message) for message in first]
    assert_boundaries(budgeter, second)
    assert sum("TAIL_OPTIONAL" in (message.content or "") for message in second) == 1
    assert budgeter.request_tokens(second, []) <= budgeter.config.input_limit


def test_overflow_reuses_prepared_request_without_duplicating_tail(tmp_path):
    store, budgeter = make_budgeter(tmp_path, limit=100000, optional_tail="OPTIONAL_REFERENCE")
    store.record.messages = history(count=8, size=6000)
    store.record.run_runtime["partial_response"] = "HOST_RECOVERY_REMINDER"
    first = budgeter.prepare(budgeter.build("direct_answer", recovery=True), [])
    assert store.record.context_checkpoint is None
    second = budgeter.prepare(first, [], mode="overflow_recovery")
    assert budgeter.request_tokens(second, []) < budgeter.request_tokens(first, [])
    assert_boundaries(budgeter, second)
    assert sum("HOST_RECOVERY_REMINDER" in (message.content or "") for message in second) == 1
    assert sum("OPTIONAL_REFERENCE" in (message.content or "") for message in second) == 1


def test_required_tail_cannot_be_dropped_to_make_request_fit(tmp_path):
    store, budgeter = make_budgeter(tmp_path, limit=12000)
    store.record.messages = [{"role": "user", "content": "短任务"}]
    budgeter.providers.register("large_required_tail", lambda request: [
        ContextBlock("required_tail", "r" * 40000, required=True, placement="tail"),
    ])
    with pytest.raises(ValueError):
        budgeter.prepare(budgeter.build("direct_answer"), [])
    assert store.record.context_checkpoint is None


def test_unknown_trust_cannot_bypass_tail_reference_boundary():
    providers = ContextProviders()
    providers.register("invalid_trust", lambda request: [
        ContextBlock("fixture", "不能通过拼写错误绕过权限说明", trust="refernece", placement="tail"),
    ])
    with pytest.raises(ValueError, match="信任"):
        providers.build({})


def test_manifest_accounts_for_rendered_tail_notice():
    providers = ContextProviders()
    providers.register("reference", lambda request: [ContextBlock("fixture", "原始资料", placement="tail")])
    messages, manifest = providers.build({})
    assert len(messages) == len(manifest) == 1
    assert manifest[0]["tokens"] == estimate_tokens(messages[0].content)
    assert manifest[0]["hash"] == fingerprint(messages[0].content)
    assert manifest[0]["tokens"] > estimate_tokens("原始资料")


@pytest.mark.parametrize("budget", [1200, 8000])
def test_project_references_survive_tail_notice_within_catalog_budget(budget):
    """目录对引用分配的精确额度必须包含尾部说明，否则所有引用都会被丢弃。"""
    records = [{"ref": f"note_{i}", "title": "fixture", "body": "x" * 550} for i in range(30)]
    runtime = SimpleNamespace(
        tasks=SimpleNamespace(context=lambda: None),
        store=SimpleNamespace(record=SimpleNamespace(messages=[{"role": "user", "content": "fixture"}])),
        context_budgeter=SimpleNamespace(config=SimpleNamespace(project_context_tokens=budget)),
        memory=SimpleNamespace(
            search=lambda query, *, corpus, offset, limit: records[offset:offset + limit] if corpus == "project" else [],
            notes=lambda **kwargs: [],
        ),
        project_index=SimpleNamespace(overview=lambda **kwargs: []),
    )
    providers = ContextProviders()
    providers.register("project", project_context)
    messages, manifest = providers.build({"runtime": runtime})
    references = [message for message in messages if message.metadata["context_source"].startswith("project_reference:")]
    assert references, manifest
    assert all(message.metadata["placement"] == "tail" for message in references)
    assert sum(estimate_tokens(message.content) for message in messages) <= budget

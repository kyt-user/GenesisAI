"""任务内工具定义保持稳定前缀，同时遵守实时权限、定义更新和预算。"""

from dataclasses import replace
import json
from pathlib import Path

import pytest

from genesisai.agent.loop import Runner
from genesisai.core.persistence.session import Session
from genesisai.core.prompt.compaction import estimate_tokens
from genesisai.core.tools.base import ToolDescriptor, ToolSpec, object_schema
from genesisai.core.tools.selection import select_tools
from genesisai.core.tools.tool_runtime import ToolRuntime
from genesisai.shared.messages import Response
from genesisai.shared.security import Access
from test_acceptance import FakeModel, env


@pytest.fixture
def runtime(env):
    value = env[3]
    yield value
    value.close()


def descriptor(name, *, routes=("local_files",), description=None, **policy):
    return ToolDescriptor(
        name, True, "kernel", description or name, Path("."),
        ToolSpec(parameters=object_schema([]), permission=policy.pop("permission", "read"),
                 routes=routes, **policy),
    )


def install(runtime, *items):
    # 测试只读取定义，不会执行工具实现。
    class DefinitionOnly:
        def prepare(self, *_):
            raise AssertionError("工具选择测试不应准备执行")

        def execute(self, *_):
            raise AssertionError("工具选择测试不应产生副作用")

    for item in items:
        runtime.register_tool(item, DefinitionOnly())
    runtime.tool_allowlist = {item.name for item in items}
    runtime.store.record.run_runtime["profile"] = "local_files"


def names(definitions):
    return [item["function"]["name"] for item in definitions]


def wire(definitions):
    return json.dumps(definitions, ensure_ascii=False, separators=(",", ":"))


def test_unchanged_rounds_and_route_changes_keep_identical_payload(runtime):
    install(runtime, descriptor("cache_alpha"), descriptor("cache_zulu"))
    first = runtime.definitions()
    state = runtime.store.record.run_runtime
    assert names(first) == ["cache_alpha", "cache_zulu"]

    state.update(profile="creative", protocols=[], capability_routes=[], phase="answer")
    second = runtime.definitions()
    assert wire(second) == wire(first)
    state["discovered_tools"] = ["cache_zulu", "cache_alpha"]
    assert wire(runtime.definitions()) == wire(first)
    state["discovered_tools"].reverse()

    assert wire(second) == wire(first) == wire(runtime.definitions())
    assert state["offered_tools"] == names(first)


def test_discovery_appends_without_inserting_into_existing_prefix(runtime):
    install(runtime, descriptor("cache_zulu"), descriptor("cache_alpha", routes=()))
    first = runtime.definitions()
    assert names(first) == ["cache_zulu"]

    result = runtime.discover_tools("cache_alpha")
    second = runtime.definitions()

    assert names(second) == ["cache_zulu", "cache_alpha"]
    assert second[:len(first)] == first
    assert [item["name"] for item in result["available_next_round"]] == ["cache_alpha"]


def test_smaller_budget_drops_old_tail_without_promoting_it_to_required():
    available = [descriptor(f"cache_{i}", description="x" * 300) for i in range(4)]
    state = {"offered_tools": ["cache_2", "cache_0", "cache_3", "cache_1"]}
    budget = sum(estimate_tokens(item.definition()) for item in available[:2])

    selected = select_tools(available, state, token_budget=budget)

    assert [item.name for item in selected] == ["cache_2", "cache_0"]
    assert sum(estimate_tokens(item.definition()) for item in selected) <= budget


def test_larger_old_schema_drops_its_tail_even_when_later_item_is_small():
    available = [descriptor("cache_first"), descriptor("cache_large", description="x" * 600),
                 descriptor("cache_tail")]
    state = {"offered_tools": [item.name for item in available]}
    budget = sum(estimate_tokens(item.definition()) for item in (available[0], available[2]))

    selected = select_tools(available, state, token_budget=budget)

    assert [item.name for item in selected] == ["cache_first"]


def test_new_required_tool_reserves_space_and_appends_after_retained_items():
    available = [descriptor(f"cache_{i}", description="x" * 300) for i in range(4)]
    state = {"offered_tools": ["cache_3", "cache_2", "cache_1"], "recovery_tools": ["cache_0"]}
    budget = sum(estimate_tokens(item.definition()) for item in available[:3])

    selected = select_tools(available, state, token_budget=budget)

    assert [item.name for item in selected] == ["cache_3", "cache_2", "cache_0"]
    assert sum(estimate_tokens(item.definition()) for item in selected) <= budget


@pytest.mark.parametrize("restriction", ["disabled", "allowlist", "read_only", "network_forbidden"])
def test_restrictions_immediately_remove_previously_offered_tool(runtime, restriction):
    policy = ({"permission": "network", "network": True} if restriction == "network_forbidden"
              else {"permission": "write", "side_effect": True})
    install(runtime, descriptor("cache_read"), descriptor("cache_restricted", **policy))
    assert names(runtime.definitions()) == ["cache_read", "cache_restricted"]
    if restriction == "disabled":
        runtime.registry.register(replace(runtime.registry.get("cache_restricted"), enabled=False))
    elif restriction == "allowlist":
        runtime.tool_allowlist = {"cache_read"}
    else:
        runtime.store.record.run_runtime["constraints"][restriction] = True

    assert names(runtime.definitions()) == ["cache_read"]
    assert runtime.store.record.run_runtime["offered_tools"] == ["cache_read"]


def test_schema_and_description_changes_are_not_frozen_for_cache(runtime):
    install(runtime, descriptor("cache_tool"))
    first = runtime.definitions()
    current = runtime.registry.get("cache_tool")
    schema = object_schema([])
    schema["properties"]["new_option"] = {"type": "string"}
    runtime.registry.register(replace(current, description="工具定义已经更新",
                                      spec=replace(current.spec, parameters=schema)))

    second = runtime.definitions()

    assert names(second) == names(first)
    assert wire(second) != wire(first)
    assert second[0]["function"]["parameters"] == schema
    assert second[0]["function"]["description"] == "工具定义已经更新"


def test_named_definition_query_does_not_change_normal_selection(runtime):
    install(runtime, descriptor("cache_zulu"), descriptor("cache_alpha", routes=()))
    first = runtime.definitions()

    assert names(runtime.definitions(names=["cache_alpha"])) == ["cache_alpha"]
    assert runtime.store.record.run_runtime["offered_tools"] == ["cache_zulu"]
    assert runtime.definitions() == first


def test_selection_order_survives_session_restore_and_resets_on_new_run(runtime):
    items = (descriptor("cache_zulu"), descriptor("cache_alpha", routes=()))
    install(runtime, *items)
    runtime.definitions()
    runtime.discover_tools("cache_alpha")
    expected = runtime.definitions()
    store = runtime.store
    store.record.run_runtime.update(profile="creative", discovered_tools=[], explicit_discovery=None)
    store.commit()
    restored = Session(store.root, store.id)
    access = Access(restored.record.grants, restored.record.output, restored.root)
    resumed = ToolRuntime(restored, access, permission_mode="auto", providers=[])
    try:
        install(resumed, *items)
        restored.record.run_runtime["profile"] = "creative"
        assert resumed.definitions() == expected
        assert restored.record.run_runtime["offered_tools"] == ["cache_zulu", "cache_alpha"]

        model = FakeModel(Response(content="你好"))
        assert Runner(model, resumed).start("你好")["status"] == "completed"
        assert model.tool_definitions == [[]]
        assert restored.record.run_runtime["offered_tools"] == []
    finally:
        resumed.close()


def test_large_catalog_does_not_become_fully_offered_for_cache():
    available = [descriptor(f"cache_{i:03}", description="x" * 2000) for i in range(100)]
    state = {"profile": "local_files", "offered_tools": []}

    selected = select_tools(available, state, token_budget=8000)

    assert 1 < len(selected) < 15
    assert sum(estimate_tokens(item.definition()) for item in selected) <= 8000

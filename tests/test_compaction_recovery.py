"""压缩投影必须保留当前任务的最新宿主纠错事实及持久化恢复状态。"""

import copy
import json

import pytest

from genesisai.agent.progress import ProgressTracker
from genesisai.core.persistence.session import Session
from genesisai.core.prompt.compaction import message_units, project
from genesisai.core.prompt.composer import PromptComposer
from genesisai.core.prompt.context_budgeter import ContextBudgeter


def diagnostic(attempt=3, *, tool="missing_tool"):
    feedback = {
        "kind": "tool_protocol", "attempt": attempt, "action": "tools_loaded",
        "code": "tool_not_offered", "message": "工具未下发，本批次没有执行。",
        "tools": [tool], "loaded_tools": [tool], "execution_state": "not_started",
        "calls": [{"tool": f"{tool}_{i}", "execution_state": "not_started"} for i in range(16)],
    }
    return feedback, {
        "role": "system", "content": "运行时纠错记录：\n" + json.dumps(feedback, ensure_ascii=False),
        "metadata": {"context_source": "recovery", "recovery_kind": "tool_protocol"},
    }


def tool_batch(index, size=3000):
    return [
        {"role": "assistant", "content": None, "tool_calls": [
            {"id": f"call_{index}", "name": "read_files", "arguments": '{"path":"fixture.txt"}'},
        ]},
        {"role": "tool", "tool_call_id": f"call_{index}",
         "content": json.dumps({"ok": True, "data": {"text": "x" * size}})},
    ]


def summary_callback(strategy):
    if strategy == "basic":
        return None

    def summarize(*_):
        if strategy == "basic_fallback":
            raise RuntimeError("测试用摘要失败")
        # 摘要模型即使不复述纠错记录，宿主事实仍须完整保留。
        return "已读取历史资料，继续完成当前任务。"

    return summarize


@pytest.mark.parametrize("strategy", ["basic", "agentic", "basic_fallback"])
def test_latest_recovery_survives_when_recent_tail_cannot_fit_it(strategy):
    _, note = diagnostic()
    batch = tool_batch(1)
    messages = [{"role": "user", "content": "完成当前任务"}, *batch, note]
    original = copy.deepcopy(messages)

    projected, report = project(messages, 2000, 20000, summary_callback(strategy))

    assert note in projected
    assert all(message in projected for message in batch)
    assert messages == original
    message_units(projected)
    # 所有单元均为必需内容时，无需再调用摘要模型。
    assert report["folded"]


def test_only_latest_host_recovery_in_current_task_is_protected():
    _, old_task = diagnostic(1, tool="previous_task")
    _, old_attempt = diagnostic(2, tool="previous_attempt")
    _, latest = diagnostic(3)
    other_system = {"role": "system", "content": "可压缩的普通历史资料"}
    messages = [
        {"role": "user", "content": "旧任务"}, old_task,
        {"role": "user", "content": "当前任务"}, old_attempt, other_system,
        *tool_batch(1), latest,
    ]

    projected, _ = project(messages, 2500, 1)

    retained = [m for m in projected if (m.get("metadata") or {}).get("context_source") == "recovery"]
    assert retained == [latest]
    assert other_system not in projected
    message_units(projected)


@pytest.mark.parametrize("mode,strategy", [
    ("auto", "basic"), ("auto", "agentic"),
    ("auto", "basic_fallback"), ("overflow_recovery", "agentic"),
])
def test_compaction_checkpoint_and_session_restore_keep_recovery_state(tmp_path, mode, strategy):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    store = Session(tmp_path / "state", workspace=workspace)
    feedback, note = diagnostic()
    messages = [{"role": "user", "content": "完成当前任务，不删除任何用户文件。"}]
    for i in range(18):
        messages.extend(tool_batch(i))
    messages.append(note)
    store.record.messages = messages
    store.record.status = "running"
    state = store.record.run_runtime
    identity = {"code": "tool_not_offered", "tools": ["missing_tool"]}
    tracker = ProgressTracker(state)
    # 作业归属与未进展计数均属于执行状态，不能被上下文投影重置。
    assert tracker.observe(
        {"name": "run_commands", "arguments": '{"command":["fixture"]}'},
        {"ok": True, "data": {"job_id": "job_fixture", "status": "queued"}},
    )
    for _ in range(3):
        assert tracker.retry("tool_protocol", identity)
    state["last_recovery"] = feedback
    state["recovery_tool_attempts"] = ["missing_tool"]
    state["recovery_counts"]["tool_protocol"] = 3
    state["response_issue"] = feedback["message"]
    keys = ("progress", "last_recovery", "recovery_tool_attempts", "recovery_counts", "response_issue")
    saved_state = {key: copy.deepcopy(state[key]) for key in keys}
    original = copy.deepcopy(messages)
    config = {
        "max_input_tokens": 16000, "context_window": 40000,
        "history_tokens": 8000, "preserve_recent_tokens": 1,
        "summary_max_tokens": 512, "strategy": "basic" if strategy == "basic" else "agentic",
    }
    budgeter = ContextBudgeter(store, PromptComposer(), config=config)
    budgeter.summarize = summary_callback(strategy)

    request = budgeter.prepare(budgeter.build("local_files"), [], mode=mode)

    assert store.record.context_checkpoint is not None
    assert store.record.messages == original
    assert {key: state[key] for key in keys} == saved_state
    assert any(message.role == "system" and message.content == note["content"] for message in request)
    expected_strategy = "basic" if mode == "overflow_recovery" else strategy
    assert state["context_summary"]["strategy"] == expected_strategy
    message_units(budgeter.working_messages())

    restored = Session(store.root, store.id, workspace=workspace)
    assert restored.record.status == "interrupted"
    assert restored.record.messages == original
    assert {key: restored.record.run_runtime[key] for key in keys} == saved_state
    resumed = ContextBudgeter(restored, PromptComposer(), config=config)
    projected = resumed.working_messages()
    assert any(m["role"] == "system" and m["content"] == note["content"] for m in projected)
    assert restored.record.context_checkpoint == store.record.context_checkpoint
    message_units(projected)
    # 恢复后第四次同类失败仍触发停止，不能因摘要或重新载入而重新计数。
    assert not ProgressTracker(restored.record.run_runtime).retry("tool_protocol", identity)

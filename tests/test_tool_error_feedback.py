"""校验安全错误诊断、执行事实与工具账本终态的一致性。"""

import json
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest

from genesisai.core.tools.base import (
    PartialToolResult,
    SchemaValidationError,
    Tool,
    ToolContext,
    ToolDescriptor,
    ToolSpec,
    object_schema,
)
from genesisai.core.tools.executor import ToolExecutor
from genesisai.core.tools.ledger import CallLedger
from genesisai.core.tools.tool_runtime import ToolRuntime
from genesisai.core.tools.worker import error_info, raise_error
from genesisai.shared.security import ToolError


@pytest.fixture
def executor_fixture(monkeypatch, tmp_path):
    """保留真实执行器、账本和结果校验；只将工具进程替换为内存桩。"""
    def build(*, side_effect=False, payload=None, failure=None, prepare_failure=None,
              parameters=None, applies_effect=True, awaits_input=False, preview=None):
        record = SimpleNamespace(calls={}, status="idle", deadline=0, run_runtime={})
        store = SimpleNamespace(record=record, workspace=tmp_path, commit=lambda: None, event=lambda *a, **k: None)
        runtime = SimpleNamespace(
            observations=SimpleNamespace(adapters={}),
            logger=SimpleNamespace(error=lambda *a, **k: None),
            registry={},
        )
        descriptor = ToolDescriptor(
            "fixture_tool", True, "kernel", "纯内存工具", Path("."),
            ToolSpec(parameters=parameters or object_schema([]), permission="write" if side_effect else "read",
                     side_effect=side_effect, awaits_input=awaits_input),
        )
        runtime.registry[descriptor.name] = descriptor
        context = ToolContext(store, None, None, [], runtime=runtime)
        entered, effects = [], []

        class Worker:
            def request(self, operation, args):
                if operation == "prepare":
                    if prepare_failure:
                        raise prepare_failure
                    return preview if preview is not None else {}
                if operation == "authorize":
                    return None
                assert operation == "execute"
                entered.append(args)
                if applies_effect:
                    effects.append("内存状态已改变")
                if failure:
                    raise failure
                return (payload if payload is not None else {"value": "done"}), []

            def check_deadline(self):
                pass

        @contextmanager
        def worker(*args, **kwargs):
            yield Worker()

        monkeypatch.setattr("genesisai.core.tools.executor.tool_worker", worker)
        executor = ToolExecutor(
            catalog=SimpleNamespace(descriptor_for_execution=lambda name: descriptor),
            loader=SimpleNamespace(load=lambda item: None),
            policy=SimpleNamespace(requires_confirmation=lambda *a: False, authorization_for=lambda *a: None),
            ledger=CallLedger(store), context=context,
            validate_result=lambda call, result: ToolRuntime._validate_result(runtime, call, result),
        )
        return SimpleNamespace(executor=executor, store=store, entered=entered, effects=effects)
    return build


def call(identity="first", arguments=None):
    return {"id": identity, "name": "fixture_tool", "arguments": json.dumps(arguments or {})}


def test_parameter_type_feedback_is_structured_without_argument_text(executor_fixture):
    fixture = executor_fixture(parameters=object_schema(
        ["command"], command={"type": "array", "items": {"type": "string"}},
    ))
    secret = "private-value-must-not-appear"
    result = fixture.executor.execute(call(arguments={"command": secret}))
    assert result["error"]["code"] == "validation_error"
    assert result["error"]["execution_state"] == "not_started"
    assert result["error"]["details"] == {
        "path": "$.command", "constraint": "type", "expected": "array", "actual_type": "string",
    }
    assert "期望类型 array，实际类型 string" in result["error"]["message"]
    assert secret not in json.dumps(result, ensure_ascii=False)
    assert not fixture.entered
    assert fixture.store.record.calls["first"]["executed"] is False


def test_parameter_range_feedback_records_schema_bounds():
    tool = Tool(name="fixture", description="范围", parameters=object_schema(
        ["limit"], limit={"type": "integer", "minimum": 1, "maximum": 100},
    ))
    with pytest.raises(SchemaValidationError) as caught:
        tool._validate_args({"limit": 101})
    assert caught.value.details == {
        "path": "$.limit", "constraint": "maximum", "expected": "integer",
        "actual_type": "integer", "bounds": {"minimum": 1, "maximum": 100},
    }


def test_missing_parameter_reports_schema_field_names():
    tool = Tool(name="fixture", description="缺失字段", parameters=object_schema(
        ["command"], command={"type": "array"},
    ))
    with pytest.raises(SchemaValidationError) as caught:
        tool._validate_args({})
    assert caught.value.details["missing"] == ["command"]
    assert caught.value.details["path"] == "$"


@pytest.mark.parametrize("property_schema", [{"type": "integer"}, {"type": "string", "pattern": "^allowed$"}, False])
def test_external_schema_diagnostics_never_echo_argument_values(property_schema):
    descriptor = ToolDescriptor(
        "external_fixture", True, "mcp", "外部工具", Path("."),
        ToolSpec(parameters={"type": "object", "properties": {"value": property_schema}},
                 permission="read", external_schema=True),
    )
    secret = "private-external-argument"
    with pytest.raises(SchemaValidationError) as caught:
        descriptor.validate_arguments({"value": secret})
    assert secret not in str(caught.value)
    assert secret not in json.dumps(caught.value.details)
    assert caught.value.details["actual_type"] == "string"


@pytest.mark.parametrize("failure", [RuntimeError("响应丢失"), ToolError("patch_conflict", "执行后的冲突")])
def test_side_effect_failure_without_local_target_is_unknown(executor_fixture, failure):
    fixture = executor_fixture(side_effect=True, failure=failure)
    first = fixture.executor.execute(call())
    repeated = fixture.executor.execute(call())
    assert first["error"]["code"] == repeated["error"]["code"] == "unknown_execution"
    assert first["error"]["execution_state"] == repeated["error"]["execution_state"] == "unknown"
    assert first["error"]["retryable"] is False
    assert fixture.store.record.calls["first"]["state"] == "unknown"
    assert len(fixture.effects) == len(fixture.entered) == 1


def test_explicit_unexecuted_failure_does_not_claim_uncertainty(executor_fixture):
    fixture = executor_fixture(
        side_effect=True, failure=ToolError("fixture_precondition", "前提不满足", executed=False),
        applies_effect=False,
    )
    result = fixture.executor.execute(call())
    assert result["error"]["code"] == "fixture_precondition"
    assert result["error"]["execution_state"] == "not_started"
    assert fixture.store.record.calls["first"]["state"] == "failed"
    assert not fixture.effects
    # 账本仍诚实记录执行器已进入实现，不把这个布尔值当成操作成功。
    assert fixture.store.record.calls["first"]["executed"] is True


@pytest.mark.parametrize("executed", [False, True, None])
def test_worker_error_roundtrip_preserves_execution_fact(executed):
    error = ToolError("fixture_failure", "明确的执行事实", executed=executed)
    with pytest.raises(ToolError) as caught:
        raise_error(error_info(error))
    assert caught.value.executed is executed
    assert caught.value.error_type == "fixture_failure"
    assert caught.value.retryable is False


def test_prepare_failure_never_enters_side_effect_implementation(executor_fixture):
    fixture = executor_fixture(side_effect=True, prepare_failure=RuntimeError("预检失败"))
    result = fixture.executor.execute(call())
    assert result["error"]["execution_state"] == "not_started"
    assert fixture.store.record.calls["first"]["state"] == "failed"
    assert not fixture.entered


def test_invalid_question_preview_is_rejected_before_awaiting_input(executor_fixture):
    fixture = executor_fixture(awaits_input=True, preview={"question": 42, "options": []})
    result = fixture.executor.execute(call())
    assert result["error"]["code"] == "invalid_result"
    assert result["error"]["execution_state"] == "not_started"
    assert fixture.store.record.calls["first"]["state"] == "failed"
    assert not fixture.entered


def test_valid_question_is_checked_before_becoming_pending(executor_fixture):
    preview = {"question": "选择一项", "options": ["第一项", "第二项"]}
    fixture = executor_fixture(awaits_input=True, preview=preview)
    assert fixture.executor.execute(call())["input_request"] == preview
    assert fixture.store.record.calls["first"]["state"] == "awaiting_input"
    assert not fixture.entered


@pytest.mark.parametrize("side_effect, expected_state", [(False, "failed"), (True, "unknown")])
def test_result_validation_happens_before_ledger_terminal_state(executor_fixture, side_effect, expected_state):
    fixture = executor_fixture(side_effect=side_effect, payload={"source_refs": [3]})
    result = fixture.executor.execute(call())
    entry = fixture.store.record.calls["first"]
    assert entry["state"] == expected_state
    assert entry["result"] == result
    assert result["error"]["code"] == ("unknown_execution" if side_effect else "invalid_result")
    assert result["error"]["execution_state"] == ("unknown" if side_effect else "finished")
    fixture.executor.execute(call())
    assert len(fixture.entered) == 1


def test_partial_result_preserves_known_effects_and_failure(executor_fixture):
    payload = PartialToolResult("batch_incomplete", "第二项冲突", applied=["first"], failed_path="second", unattempted=["third"])
    fixture = executor_fixture(side_effect=True, payload=payload)
    result = fixture.executor.execute(call())
    assert result["error"]["execution_state"] == "finished"
    assert result["data"]["applied"] == ["first"]
    assert result["data"]["unattempted"] == ["third"]
    assert fixture.store.record.calls["first"]["state"] == "failed"
    assert fixture.executor.execute(call()) == result
    assert len(fixture.entered) == 1


def test_partial_invalid_result_preserves_explicit_no_effect(executor_fixture):
    payload = PartialToolResult("invalid_result", "预检结果无效")
    payload.error["execution_state"] = "not_started"
    fixture = executor_fixture(side_effect=True, payload=payload, applies_effect=False)
    result = fixture.executor.execute(call())
    assert result["error"]["code"] == "invalid_result"
    assert result["error"]["execution_state"] == "not_started"
    assert fixture.store.record.calls["first"]["state"] == "failed"
    assert not fixture.effects


def test_different_arguments_cannot_reuse_completed_call_id(executor_fixture):
    fixture = executor_fixture(parameters=object_schema([], value={"type": "integer"}))
    fixture.executor.execute(call(arguments={"value": 1}))
    result = fixture.executor.execute(call(arguments={"value": 2}))
    assert result["error"]["code"] == "duplicate_call_id"
    assert result["error"]["execution_state"] == "not_started"
    assert fixture.store.record.calls["first"]["state"] == "succeeded"
    assert len(fixture.entered) == 1


def test_successful_execution_keeps_same_id_idempotent(executor_fixture):
    fixture = executor_fixture(side_effect=True)
    first = fixture.executor.execute(call())
    assert fixture.executor.execute(call()) == first
    assert first["ok"]
    assert fixture.store.record.calls["first"]["state"] == "succeeded"
    assert len(fixture.effects) == 1


@pytest.fixture
def job_runtime(tmp_path, monkeypatch):
    """在 pytest 临时目录中运行真实独立作业，验证错误事实跨进程不丢失。"""
    from genesisai.core.jobs import tool_operation
    from genesisai.core.persistence.session import Session
    from genesisai.shared.security import Access

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    store = Session(tmp_path / "state", workspace=workspace)
    store.record.apply(grants=[str(workspace)], output=str(workspace))
    store.commit()
    runtime = ToolRuntime(store, Access([workspace], workspace, store.root, workspace_root=workspace),
                          providers=[], permission_mode="auto")
    monkeypatch.setattr(tool_operation, "FOREGROUND_SECONDS", 0)

    class ControlledJob:
        def prepare(self, context, args):
            return {"target": str(context.access.write(args["path"]))}

        def execute(self, context, args):
            if args["mode"] == "refuse":
                raise ToolError("fixture_precondition", "当前前提不满足", executed=False)
            target = context.access.write(args["path"])
            target.write_text("fixture effect", encoding="utf-8")
            if args["mode"] == "unknown":
                # 旧白名单错误码也可能发生在写入之后，不能视为没有修改。
                raise ToolError("patch_conflict", "private-error-body-must-not-leak")
            if args["mode"] == "partial":
                from genesisai.shared.changes import current_sha, record_change
                record_change(context.store, operation="create", path=target, after_sha=current_sha(target))
                return PartialToolResult("batch_incomplete", "后续项冲突", applied=[str(target)],
                                         failed_path="second", unattempted=["third"])
            return {"path": str(target)}

    spec = ToolSpec(permission="write", side_effect=True, path_scope="output", execution="job",
                    parameters=object_schema(["path", "mode"], path={"type": "string"}, mode={"type": "string"}))
    runtime.register_tool(ToolDescriptor("fixture_job", True, "office", "临时作业", Path("."), spec), ControlledJob())
    try:
        yield runtime
    finally:
        runtime.jobs.stop_all()
        runtime.close()


def _job_call(name, arguments, identity):
    return {"id": identity, "name": name, "arguments": json.dumps(arguments)}


@pytest.mark.parametrize("mode", ["unknown", "refuse", "partial"])
def test_job_execution_fact_survives_host_collection_and_ledger(job_runtime, mode):
    runtime = job_runtime
    arguments = {"path": "result.txt", "mode": mode}
    original = _job_call("fixture_job", arguments, "submit")
    submitted = runtime.execute(original)
    identity = submitted["data"]["job_id"]
    info = runtime.jobs.wait(identity, 20)
    read_call = _job_call("read_job", {"job_id": identity}, "collect")
    collected = runtime.execute(read_call)
    target = runtime.store.workspace / "result.txt"
    assert not collected["ok"], collected
    if mode == "unknown":
        assert info["status"] == "unknown"
        assert target.read_text(encoding="utf-8") == "fixture effect"
        assert collected["error"]["code"] == "unknown_execution"
        assert collected["error"]["execution_state"] == "unknown"
        assert "private-error-body-must-not-leak" not in info["error"]
        assert runtime.store.record.calls["collect"]["state"] == "unknown"
        assert identity in runtime.store.record.run_runtime["pending_execution_jobs"]
        # 使用真实 Runner 的待执行分支验证 read_job 的未知结果会中断，不会再进入模型循环。
        from genesisai.agent.loop import Runner
        runtime.store.record.pending = [_job_call("read_job", {"job_id": identity}, "runner_collect")]
        def unexpected_append(*args):
            pytest.fail("未知结果不能作为普通工具反馈继续执行")
        runner = SimpleNamespace(
            store=runtime.store, on_event=lambda *a: None,
            _execute_tool_call=runtime.execute,
            status=lambda state, message: {"status": state, "message": message},
            append_result=unexpected_append,
        )
        assert Runner._execute_pending(runner, {})["status"] == "interrupted"
    elif mode == "refuse":
        assert info["status"] == "failed" and info["executed"] is False
        assert not target.exists()
        assert collected["error"]["code"] == "fixture_precondition"
        assert collected["error"]["execution_state"] == "not_started"
        assert runtime.store.record.calls["collect"]["state"] == "failed"
        # 前提修正后的新操作正常执行；已知未知结果的分支不会做这种重放。
        corrected = runtime.execute(_job_call("fixture_job", {**arguments, "mode": "success"}, "corrected"))
        corrected_id = corrected["data"]["job_id"]
        assert runtime.jobs.wait(corrected_id, 20)["status"] == "succeeded"
        assert runtime.execute(_job_call("read_job", {"job_id": corrected_id}, "corrected_result"))["ok"]
    else:
        assert info["status"] == "succeeded"
        assert collected["error"]["code"] == "batch_incomplete", collected
        assert collected["error"]["execution_state"] == "finished"
        assert collected["data"]["result"]["applied"] == [str(target)]
        assert collected["data"]["result"]["unattempted"] == ["third"]
        assert runtime.store.record.calls["collect"]["state"] == "failed"
        assert collected["observations"]
        reread = runtime.execute(_job_call("read_job", {"job_id": identity}, "recollect"))
        assert reread["error"]["execution_state"] == "finished"
        assert reread["data"]["result"] == collected["data"]["result"]
        assert reread["data"]["operation_error"] == collected["data"]["operation_error"]
        assert not reread["observations"]
    repeated = runtime.execute(read_call)
    if mode == "unknown":
        assert repeated["error"]["code"] == "unknown_execution"
        assert repeated["error"]["execution_state"] == "unknown"
    else:
        assert repeated == collected
    assert runtime.execute(original) == submitted


def test_editor_patch_race_is_explicitly_unexecuted(job_runtime):
    from genesisai.core.extensions.tools.kernel.editor.implementation import Implementation
    target = job_runtime.store.workspace / "source.py"
    target.write_text("before\n", encoding="utf-8")
    arguments = {"operation": "patch", "path": str(target), "patch": "@@ -1 +1 @@\n-before\n+after"}
    implementation = Implementation()
    implementation.prepare(job_runtime.context, arguments)
    target.write_text("user change\n", encoding="utf-8")
    with pytest.raises(ToolError) as caught:
        implementation.execute(job_runtime.context, arguments)
    assert caught.value.error_type == "patch_conflict"
    assert caught.value.executed is False
    assert target.read_text(encoding="utf-8") == "user change\n"

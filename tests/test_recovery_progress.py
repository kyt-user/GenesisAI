"""恢复计数只由真实新结果推进，作业受理和失败不能伪装成进展。"""

import json

import pytest

from genesisai.agent.progress import ProgressTracker


def call(name="run_commands", **arguments):
    return {"name": name, "arguments": json.dumps(arguments)}


def command(target="sample.py"):
    return call(command=["python", target], cwd="fixture", background=True)


def job(identifier, status, **changes):
    return {
        "ok": True,
        "data": {
            "job_id": identifier, "kind": "command", "status": status,
            "command": ["python", "sample.py"], "cwd": "fixture",
            "started": len(identifier), "heartbeat": len(identifier) * 2,
            "output_ref": f"jobs/{identifier}/output",
            "output_refs": {"stdout": {"path": f"jobs/{identifier}/stdout"}},
            "process_id": len(identifier), **changes,
        },
    }


def prime_recovery(tracker):
    for _ in range(3):
        assert tracker.retry("tool_protocol", "missing_tool")


@pytest.mark.parametrize("status", ["queued", "running", "stopping"])
def test_submissions_with_new_job_ids_do_not_reset_or_evade_recovery(status):
    tracker = ProgressTracker({})
    prime_recovery(tracker)
    outcomes = [tracker.observe(command(), job(f"job_{i}", status)) for i in range(4)]
    assert outcomes == [True, True, True, False]
    assert tracker.data["epoch"] == 0
    assert not tracker.retry("tool_protocol", "missing_tool")


@pytest.mark.parametrize("status", ["failed", "timed_out", "stopped", "unknown", "resource_exhausted"])
def test_terminal_job_failures_ignore_new_transport_identity(status):
    tracker = ProgressTracker({})
    prime_recovery(tracker)
    outcomes = []
    for index in range(4):
        identifier = f"job_{index}"
        result = job(identifier, status, exit_code=1, passed=False,
                     error=f"作业 {identifier} 执行失败", finished=index,
                     execution_started=index, elapsed_ms=index * 10)
        outcomes.append(tracker.observe(command(), result))
    assert outcomes == [True, True, True, False]
    assert tracker.data["epoch"] == 0
    assert not tracker.retry("tool_protocol", "missing_tool")


@pytest.mark.parametrize("data", [
    {"exit_code": 1}, {"passed": False}, {"report": {"passed": False}},
    {"operation_error": {"code": "failed"}},
])
def test_successful_envelope_does_not_hide_business_failure(data):
    tracker = ProgressTracker({})
    prime_recovery(tracker)
    assert tracker.observe(command(), {"ok": True, "data": data})
    assert tracker.data["epoch"] == 0
    assert not tracker.retry("tool_protocol", "missing_tool")


def test_new_failure_diagnostic_keeps_other_recovery_counts():
    tracker = ProgressTracker({})
    prime_recovery(tracker)
    for index in range(12):
        assert tracker.observe(command(), job(f"job_{index}", "failed", stderr=f"错误位置 {index}"))
    assert tracker.data["epoch"] == 0
    assert not tracker.retry("tool_protocol", "missing_tool")


def test_different_commands_and_user_job_arguments_are_distinct_actions():
    tracker = ProgressTracker({})
    for index in range(20):
        assert tracker.observe(command(f"part_{index}.py"), job(f"job_{index}", "failed"))
        target = call("inspect_business_job", job_id=f"customer_{index}", path=f"part_{index}")
        assert tracker.observe(target, {"ok": False, "error": {"code": "not_found"}})
    assert tracker.data["epoch"] == 0


def test_polling_waits_do_not_count_or_clear_recovery():
    tracker = ProgressTracker({})
    prime_recovery(tracker)
    assert tracker.observe(command(), job("job_one", "queued"))
    attempts = dict(tracker.data["attempts"])
    for index in range(20):
        assert tracker.observe(call("read_job", job_id="job_one", wait_seconds=index),
                               job("job_one", "running", heartbeat=index))
    assert tracker.data["epoch"] == 0
    assert tracker.data["attempts"] == attempts
    assert not tracker.retry("tool_protocol", "missing_tool")


def test_failed_collection_does_not_clear_repeated_submission_count():
    state = {}
    tracker = ProgressTracker(state)
    for index in range(3):
        identifier = f"job_{index}"
        assert tracker.observe(command(), job(identifier, "queued"))
        assert tracker.observe(call("read_job", job_id=identifier), job(identifier, "failed", exit_code=1))
    restored = ProgressTracker(json.loads(json.dumps(state)))
    assert not restored.observe(command(), job("job_four", "queued"))
    assert restored.data["epoch"] == 0


def test_job_mapping_survives_restore_and_success_advances_progress():
    state = {}
    tracker = ProgressTracker(state)
    prime_recovery(tracker)
    assert tracker.observe(command(), job("job_one", "running"))
    restored = ProgressTracker(json.loads(json.dumps(state)))
    assert restored.observe(call("read_job", job_id="job_one"),
                            job("job_one", "succeeded", exit_code=0, passed=True, text="已完成"))
    assert restored.data["epoch"] == 1 and not restored.data["attempts"]
    assert restored.retry("tool_protocol", "missing_tool")


def test_unseen_failed_job_uses_command_identity_instead_of_job_id():
    tracker = ProgressTracker({})
    outcomes = [tracker.observe(call("read_job", job_id=f"job_{i}"),
                                job(f"job_{i}", "failed", exit_code=1)) for i in range(4)]
    assert outcomes == [True, True, True, False]
    assert tracker.data["epoch"] == 0


def test_repeated_successful_job_result_needs_new_content_to_advance():
    tracker = ProgressTracker({})
    assert tracker.observe(command(), job("job_one", "succeeded", exit_code=0, stdout="same"))
    prime_recovery(tracker)
    assert tracker.observe(command(), job("job_two", "succeeded", exit_code=0, stdout="same"))
    assert tracker.data["epoch"] == 1
    assert not tracker.retry("tool_protocol", "missing_tool")
    assert tracker.observe(command(), job("job_three", "succeeded", exit_code=0, stdout="changed"))
    assert tracker.data["epoch"] == 2 and not tracker.data["attempts"]


@pytest.mark.parametrize("name, before, after", [
    ("read_files", {"text": "before"}, {"text": "after"}),
    ("editor", {"after_sha256": "before"}, {"after_sha256": "after"}),
    ("run_commands", {"passed": False}, {"passed": True}),
])
def test_real_new_content_changes_and_verification_reset_recovery(name, before, after):
    tracker = ProgressTracker({})
    invocation = call(name, path="sample.py")
    tracker.observe(invocation, {"ok": True, "data": before})
    prime_recovery(tracker)
    previous_epoch = tracker.data["epoch"]
    assert tracker.observe(invocation, {"ok": True, "data": after})
    assert tracker.data["epoch"] == previous_epoch + 1
    assert not tracker.data["attempts"]


def test_changed_resource_observation_can_distinguish_successful_results():
    tracker = ProgressTracker({})
    invocation = call("editor", path="sample.py")
    for digest in ("before", "after"):
        result = {"ok": True, "data": {}, "observations": [
            {"kind": "resource_changed", "path": "sample.py", "sha256": digest},
        ]}
        assert tracker.observe(invocation, result)
        assert tracker.data["epoch"] == (1 if digest == "before" else 2)


def test_failed_verification_observation_does_not_reset_recovery():
    tracker = ProgressTracker({})
    prime_recovery(tracker)
    assert tracker.observe(command(), {"ok": True, "data": {}, "observations": [
        {"kind": "verification", "passed": False, "detail": "测试失败"},
    ]})
    assert tracker.data["epoch"] == 0
    assert not tracker.retry("tool_protocol", "missing_tool")


def test_confirmed_partial_change_advances_even_when_operation_fails():
    tracker = ProgressTracker({})
    prime_recovery(tracker)
    result = {"ok": False, "data": {}, "error": {"code": "verification_failed"}, "observations": [
        {"kind": "resource_changed", "path": "sample.py", "sha256": "a" * 64},
        {"kind": "verification", "passed": False},
    ]}
    assert tracker.observe(command(), result)
    assert tracker.data["epoch"] == 1 and not tracker.data["attempts"]
    prime_recovery(tracker)
    assert tracker.observe(command(), result)
    assert tracker.data["epoch"] == 1
    assert not tracker.retry("tool_protocol", "missing_tool")
    result["observations"][0]["sha256"] = "b" * 64
    assert tracker.observe(command(), result)
    assert tracker.data["epoch"] == 2 and not tracker.data["attempts"]


@pytest.mark.parametrize("observation", [
    {"kind": "resource_changed", "path": "sample.py"},
    {"kind": "resource_changed", "path": "sample.py", "sha256": "claimed"},
    {"kind": "resource_changed", "sha256": "a" * 64},
    {"kind": "resource_read", "path": "sample.py", "sha256": "a" * 64},
])
def test_unconfirmed_change_does_not_turn_failure_into_progress(observation):
    tracker = ProgressTracker({})
    prime_recovery(tracker)
    assert tracker.observe(command(), {"ok": False, "data": {}, "observations": [observation]})
    assert tracker.data["epoch"] == 0
    assert not tracker.retry("tool_protocol", "missing_tool")


def test_business_result_job_identifier_is_not_transport_metadata():
    tracker = ProgressTracker({})
    for index in range(2):
        assert tracker.observe(call("lookup_order"), {"ok": True, "data": {"job_id": f"customer_{index}"}})
    assert tracker.data["epoch"] == 2 and "jobs" not in tracker.data


@pytest.mark.parametrize("identifier", ["external-123", "job_" + "a" * 129])
def test_external_business_job_status_cannot_break_checkpoint(identifier):
    from genesisai.core.persistence.validation import validate_record
    tracker = ProgressTracker({})
    for suffix in ("a", "b"):
        assert tracker.observe(call("external_lookup"), {
            "ok": True, "data": {"status": "succeeded", "job_id": identifier + suffix},
        })
    assert tracker.data["epoch"] == 2 and "jobs" not in tracker.data
    validate_record(checkpoint(tracker.data))


def test_job_read_result_business_content_is_preserved():
    tracker = ProgressTracker({})
    for index, text in enumerate(("before", "after")):
        assert tracker.observe(command(), job(f"job_{index}", "succeeded", read_result={"text": text}))
    assert tracker.data["epoch"] == 2


def test_collected_async_file_content_remains_progress():
    tracker = ProgressTracker({})
    invocation = call("read_files", path="sample.py")
    for index, text in enumerate(("before", "after")):
        identifier = f"job_read_{index}"
        submitted = job(identifier, "running", kind="builtin_tool", complete=False,
                        read_result={"tool": "read_job", "job_id": identifier})
        assert tracker.observe(invocation, submitted)
        assert tracker.data["epoch"] == index
        completed = job(identifier, "succeeded", kind="builtin_tool",
                        result={"files": [{"path": "sample.py", "text": text}]})
        assert tracker.observe(call("read_job", job_id=identifier), completed)
        assert tracker.data["epoch"] == index + 1


@pytest.mark.parametrize("status", ["queued", "failed"])
def test_job_list_transport_changes_do_not_reset_recovery(status):
    tracker = ProgressTracker({})
    prime_recovery(tracker)
    for index in range(3):
        snapshot = job(f"job_{index}", status)["data"]
        assert tracker.observe(call("read_job"), {"ok": True, "data": {"jobs": [snapshot], "total": 1}})
    assert tracker.data["epoch"] == 0
    assert not tracker.retry("tool_protocol", "missing_tool")


def test_new_failed_job_does_not_make_existing_successful_list_new_progress():
    tracker = ProgressTracker({})
    completed = job("job_done", "succeeded", exit_code=0)["data"]
    assert tracker.observe(call("read_job"), {"ok": True, "data": {"jobs": [completed]}})
    prime_recovery(tracker)
    for index in range(3):
        failure = job(f"job_failed_{index}", "failed")["data"]
        assert tracker.observe(call("read_job"), {"ok": True, "data": {"jobs": [failure, completed]}})
    assert tracker.data["epoch"] == 1
    assert not tracker.retry("tool_protocol", "missing_tool")


def checkpoint(progress):
    from genesisai.shared.session import SessionRecord
    record = SessionRecord("session_fixture", "memory-workspace", "project_fixture", "workspace_fixture")
    record.run_runtime["progress"] = progress
    return record.snapshot()


def test_progress_checkpoint_accepts_optional_job_mapping():
    from genesisai.core.persistence.validation import validate_record
    state = {}
    tracker = ProgressTracker(state)
    assert "jobs" not in tracker.data
    validate_record(checkpoint(tracker.data))
    assert tracker.observe(command(), job("job_fixture", "running"))
    validate_record(checkpoint(tracker.data))


@pytest.mark.parametrize("mapping", [
    [], {"job_fixture": "invalid"}, {"job_fixture": "a" * 63},
    {"job_fixture": "A" * 64}, {"not_a_job": "a" * 64},
    {"job_" + "a" * 129: "a" * 64}, {1: "a" * 64}, {"job_fixture": 1},
])
def test_progress_checkpoint_rejects_invalid_job_mapping(mapping):
    from genesisai.core.persistence.validation import validate_record
    progress = {"epoch": 0, "observed": {}, "attempts": {}, "jobs": mapping}
    with pytest.raises(ValueError, match="作业动作关联"):
        validate_record(checkpoint(progress))


def test_progress_checkpoint_still_rejects_unknown_fields():
    from genesisai.core.persistence.validation import validate_record
    progress = {"epoch": 0, "observed": {}, "attempts": {}, "arbitrary": {}}
    with pytest.raises(ValueError, match="进展检查点"):
        validate_record(checkpoint(progress))

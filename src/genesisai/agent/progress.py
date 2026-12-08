"""按真实结果识别重复无进展动作，不为整个任务设置失败次数上限。

作业受理、轮询和失败诊断不代表业务进展；新的成功结果或已确认的内容变化才推进进度。
动作计数与作业归属保存在运行状态中，恢复会话后继续生效。
"""

import hashlib
import json
import re


_VOLATILE = frozenset({
    "call_id", "source_ref", "source_refs", "artifact_refs", "fetched_at",
    "timestamp", "elapsed_ms", "duration_ms", "started_at", "updated_at",
})

_ACTIVE = frozenset({"queued", "running", "stopping"})
_FAILED = frozenset({
    "failed", "stopped", "cancelled", "timed_out", "resource_exhausted",
    "unknown", "unknown_execution",
})
_JOB_METADATA = frozenset({
    "job_id", "origin_call", "authorization_id", "session_id", "run_id", "task_id",
    "state_root", "started", "finished", "execution_started", "heartbeat",
    "process_id", "host_pid", "output_ref", "output_refs",
    "offset_unit", "control_ready", "log_bytes", "output_bytes",
})


def _arguments(call):
    try:
        return json.loads(call.get("arguments", "{}"))
    except (TypeError, ValueError):
        return call.get("arguments")


def _action_key(name, arguments):
    # 工具参数可能把 job_id、path 等作为业务目标，不能套用结果元数据过滤。
    payload = json.dumps([name, arguments], sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _host_job_id(value):
    """只关联宿主格式的作业标识，外部工具自己的业务编号仍属于结果。"""
    return isinstance(value, str) and re.fullmatch(r"job_[a-zA-Z0-9_-]{1,128}", value) is not None


def _replace_job_reference(value, job_id):
    """仅归一化当前作业的引用，不抹去输出中的其他业务标识。"""
    if isinstance(value, dict):
        return {key: _replace_job_reference(item, job_id) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_replace_job_reference(item, job_id) for item in value]
    if isinstance(value, str) and isinstance(job_id, str) and job_id:
        return value.replace(job_id, "<当前作业>")
    return value


def _job_snapshot(data):
    """保留作业业务结果，移除只描述运输与进程实例的字段。"""
    value = {key: item for key, item in data.items() if key not in _JOB_METADATA}
    # 这里只移除提交回执的导航提示；完成后的 result 或同名业务内容必须保留。
    if _host_job_id(data.get("job_id")) and value.get("read_result") == {
        "tool": "read_job", "job_id": data["job_id"],
    }:
        value.pop("read_result")
    return _replace_job_reference(value, data.get("job_id"))


def _failed(result, data):
    """外层成功可能仅表示已取得结果，命令或验证仍可能失败。"""
    return (
        not result.get("ok")
        or data.get("status") in _FAILED
        or (type(data.get("exit_code")) is int and data["exit_code"] != 0)
        or data.get("passed") is False
        or bool(data.get("operation_error"))
        or (isinstance(data.get("report"), dict) and data["report"].get("passed") is False)
        or any(item.get("kind") == "verification" and item.get("passed") is False
               for item in result.get("observations") or [])
    )


def fingerprint(value):
    def stable(item):
        if isinstance(item, dict):
            return {k: stable(v) for k, v in item.items() if k not in _VOLATILE}
        if isinstance(item, (list, tuple)):
            return [stable(v) for v in item]
        return item

    payload = json.dumps(stable(value), sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


class ProgressTracker:
    def __init__(self, state, *, repeated_action_limit=4):
        if type(repeated_action_limit) is not int or repeated_action_limit < 2:
            raise ValueError("repeated_action_limit must be an integer >= 2")
        self.data = state.setdefault("progress", {"epoch": 0, "observed": {}, "attempts": {}})
        self.limit = repeated_action_limit
        self.state = state

    def repair(self, kind, identity):
        """相同验收错误只因内容修改或用户新要求重置，不被无关读取清零。"""
        revision = [self.state.get('change_revision', 0), len(self.state.get('applied_steering', []))]
        guard = self.state.setdefault('repair_guard', {'revision': revision, 'attempts': {}})
        if guard['revision'] != revision:
            guard.update(revision=revision, attempts={})
        key = fingerprint([kind, identity])
        count = guard['attempts'].get(key, 0) + 1
        guard['attempts'][key] = count
        return count < 3

    def retry(self, kind, identity):
        """仅限制没有新进展的同类动作，不合并不同探索目标的失败。"""
        key = fingerprint([kind, identity])
        count = self.data["attempts"].get(key, 0) + 1
        self.data["attempts"][key] = count
        return count < self.limit

    def _job_action(self, data, job_id, fallback):
        if _host_job_id(job_id) and job_id in self.data.get("jobs", {}):
            return self.data["jobs"][job_id]
        if isinstance(data.get("origin_call"), dict):
            origin = data["origin_call"]
            return _action_key(origin.get("name"), _arguments(origin))
        if data.get("command"):
            # 未观察到提交时，也可用作业记录中的真实命令区分业务动作。
            return _action_key("run_commands", {"command": data["command"], "cwd": data.get("cwd")})
        return fallback

    def observe(self, call, result):
        """区分提交、等待、失败与成功；作业编号变化本身不推进进度。"""
        data = result.get("data") or {}
        arguments = _arguments(call)
        action = _action_key(call["name"], arguments)
        job_id = data.get("job_id")
        if call["name"] == "read_job":
            job_id = job_id or (arguments.get("job_id") if isinstance(arguments, dict) else None)
            action = self._job_action(data, job_id, action)
        job_result = (call["name"] in {"run_commands", "read_job"}
                      or (_host_job_id(job_id) and data.get("status") in _ACTIVE | _FAILED | {"succeeded"}))
        if job_result and _host_job_id(job_id):
            self.data.setdefault("jobs", {})[job_id] = action

        if job_result and result.get("ok") and data.get("status") in _ACTIVE:
            if call["name"] == "read_job":
                # 轮询原作业既不清空恢复计数，也不消耗重复动作次数。
                return True
            # 反复提交同一动作不能靠新的作业编号无限重启。
            return self.retry("tool_result", [action, "awaiting_result"])

        failed = _failed(result, data)
        semantic_data = _job_snapshot(data) if job_result else data
        if call["name"] == "read_job" and isinstance(data.get("jobs"), list):
            jobs = data["jobs"]
            successful = [item for item in jobs if item.get("status") == "succeeded"
                          and not _failed({"ok": True}, item)]
            if not successful and result.get("ok") and any(item.get("status") in _ACTIVE for item in jobs):
                return True
            # 作业列表新增等待或失败条目，不能冲掉已有恢复计数；已有成功项也不会被其掩盖。
            snapshots = [[self._job_action(item, item.get("job_id"), action), _job_snapshot(item)]
                         for item in successful or jobs]
            semantic_data = {"jobs": sorted(snapshots, key=lambda item: json.dumps(item, sort_keys=True, default=str))}
            failed = failed or (bool(jobs) and not successful)
        outcome = [semantic_data, result.get("error"), result.get("observations") or []]
        if job_result:
            outcome = _replace_job_reference(outcome, job_id)
        identity = [action, outcome]
        changes = sorted({(item["path"], item["sha256"])
                          for item in result.get("observations") or []
                          if item.get("kind") == "resource_changed" and isinstance(item.get("path"), str)
                          and item["path"] and isinstance(item.get("sha256"), str)
                          and re.fullmatch(r"[a-f0-9]{64}", item["sha256"])})
        if changes or not failed:
            # 部分操作失败时也可能确有修改；只认路径与有效内容指纹，不能靠新错误洗掉计数。
            signature = fingerprint(["resource_changes", changes] if changes else identity)
            if signature not in self.data["observed"]:
                self.data["observed"][signature] = self.data["epoch"] + 1
                self.data["epoch"] += 1
                self.data["attempts"].clear()
                return True
        return self.retry("tool_result", identity)

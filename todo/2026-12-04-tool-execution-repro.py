"""修复后：工具进度、执行状态和参数诊断的纯内存回归。

在仓库根目录运行：.venv\Scripts\python.exe -B todo/2026-12-04-tool-execution-repro.py
不调用模型、不连接网络、不启动工具工作进程、不读写用户文件。
执行器使用真实 ToolExecutor 与 CallLedger，worker 明确替换为内存桩。
验证重复作业不冒充进展、副作用结果不确定时停止重放及安全参数诊断。
这验证的是当前代码行为，不证明历史会话实际发生过副作用重放。
"""

from __future__ import annotations

from contextlib import contextmanager
import json
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import patch

# 直接定位同仓库源码，避免导入其他安装副本；导入本脚本时也不生成字节码。
sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from genesisai.agent.progress import ProgressTracker
from genesisai.core.tools.base import (
    SchemaValidationError, Tool, ToolContext, ToolDescriptor, ToolSpec, object_schema,
)
from genesisai.core.tools.executor import ToolExecutor
from genesisai.core.tools.ledger import CallLedger
from genesisai.core.tools.tool_runtime import ToolRuntime
from genesisai.shared.security import ToolError


def progress_repro() -> dict:
    """相同动作仅更换作业编号不得推进进度，真实新信息仍能重置计数。"""
    call = {"name": "run_commands", "arguments": '{"command":["fixture"]}'}
    same_failure = {"ok": False, "error": {"code": "fixture_error"}}
    control = ProgressTracker({})
    control_results = [control.observe(call, same_failure) for _ in range(4)]
    assert control_results == [True, True, True, False]

    results = {"identical_failure_control": control_results}
    for status in ("failed", "queued"):
        tracker = ProgressTracker({})
        allowed = []
        for index in range(4):
            # ok 表示工具接口返回成功；失败命令的真实状态仍在 data 内。
            data = {"status": status, "job_id": f"fixture_job_{index}"}
            if status == "failed":
                data.update(exit_code=1, stdout="", stderr="same fixture failure")
            allowed.append(tracker.observe(call, {"ok": True, "data": data}))
        results[status] = {
            "allowed": allowed,
            "epoch": tracker.data["epoch"],
            "retry_keys_remaining": len(tracker.data["attempts"]),
        }
        assert allowed == [True, True, True, False]
        assert tracker.data["epoch"] == 0
        assert tracker.data["attempts"]

    progress = ProgressTracker({})
    assert all(progress.retry("fixture_repair", "same_action") for _ in range(3))
    assert progress.observe(call, {
        "ok": True,
        "data": {"job_id": "successful_fixture", "status": "succeeded", "exit_code": 0,
                 "stdout": "新的有效结果", "stderr": ""},
    })
    assert progress.data["epoch"] == 1 and not progress.data["attempts"]
    assert progress.retry("fixture_repair", "same_action")
    results["new_information_control"] = {"epoch": progress.data["epoch"], "retry_allowed": True}
    return results


def executor_repro(*, explicit_unknown: bool, invalid_result: bool = False) -> list[dict]:
    """对比副作用后的普通异常、显式不确定异常和结果校验失败。"""
    assert not (explicit_unknown and invalid_result)
    state = SimpleNamespace(calls={}, status="idle", deadline=0, run_runtime={})
    store = SimpleNamespace(
        record=state,
        commit=lambda: None,
        event=lambda *args, **kwargs: None,
    )
    runtime = SimpleNamespace(
        observations=SimpleNamespace(adapters={}),
        logger=SimpleNamespace(error=lambda *args, **kwargs: None),
        registry={},
    )
    descriptor = ToolDescriptor(
        "fixture_side_effect",
        True,
        "kernel",
        "纯内存副作用桩",
        Path("."),
        ToolSpec(parameters=object_schema([]), permission="write", side_effect=True),
    )
    context = ToolContext(store, None, None, [], runtime=runtime)
    policy = SimpleNamespace(
        requires_confirmation=lambda *args: False,
        authorization_for=lambda *args: None,
    )
    effects = []

    class StubWorker:
        """只修改本函数列表；不执行命令、不启动子进程、不访问文件。"""

        def request(self, operation, args):
            if operation == "prepare":
                # 无本地 target，模拟远程或非文件型副作用工具的预览。
                return {}
            if operation == "authorize":
                return None
            assert operation == "execute"
            effects.append("内存副作用已发生")
            if invalid_result:
                # 不合法引用必须在成功终态落账前被识别，副作用结果转为不确定。
                return {"source_refs": [3]}, []
            if explicit_unknown:
                raise ToolError("unknown_execution", "内存桩：副作用后的响应丢失")
            raise RuntimeError("内存桩：副作用后的普通异常")

        def check_deadline(self):
            pass

    @contextmanager
    def stub_worker(*args, **kwargs):
        yield StubWorker()

    executor = ToolExecutor(
        catalog=SimpleNamespace(descriptor_for_execution=lambda name: descriptor),
        loader=SimpleNamespace(load=lambda item: None),
        policy=policy,
        ledger=CallLedger(store),
        context=context,
        validate_result=lambda call, result: ToolRuntime._validate_result(runtime, call, result),
    )
    # 三种不确定结果均只重送同 ID；不绕过 Runner 用新 ID 重做已知不确定动作。
    identities = ("first", "first")
    rows = []
    with patch("genesisai.core.tools.executor.tool_worker", stub_worker):
        for identity in identities:
            call = {"id": identity, "name": descriptor.name, "arguments": "{}"}
            result = executor.execute(call)
            rows.append({
                "call_id": identity,
                "code": result["error"]["code"],
                "retryable": result["error"]["retryable"],
                "execution_state": result["error"]["execution_state"],
                "ledger_state": state.calls[identity]["state"],
                "effects": len(effects),
            })
    assert all(row["retryable"] is False for row in rows)
    assert [row["effects"] for row in rows] == [1, 1]
    assert all(row["ledger_state"] == "unknown" for row in rows)
    assert all(row["execution_state"] == "unknown" for row in rows)
    assert all(row["code"] == "unknown_execution" for row in rows)
    return rows


def parameter_diagnostic_repro() -> dict:
    """使用真实参数校验，检查类型错误是否提供期望类型和实际类型。"""
    tool = Tool(
        name="fixture_parameter",
        description="纯内存参数校验",
        parameters=object_schema(
            ["command"], command={"type": "array", "items": {"type": "string"}},
        ),
    )
    private_argument = '["private-fixture-value"]'
    try:
        tool._validate_args({"command": private_argument})
    except SchemaValidationError as exc:
        message = str(exc)
        assert exc.details == {
            "path": "$.command", "constraint": "type", "expected": "array", "actual_type": "string",
        }
        assert "期望类型 array，实际类型 string" in message
        assert "private-fixture-value" not in message
        assert "private-fixture-value" not in json.dumps(exc.details)
        return {
            "fixture_expected_type": "array",
            "fixture_actual_type": "string",
            "actual_message": message,
            "actual_structured_details": exc.details,
        }
    raise AssertionError("字符串参数本应被 array 类型约束拒绝")


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    # 即使未来导入路径变化，也禁止本复现脚本意外连接外部服务。
    with patch("socket.socket.connect", side_effect=AssertionError("复现禁止网络连接")):
        report = {
            "progress": progress_repro(),
            "ordinary_exception": executor_repro(explicit_unknown=False),
            "explicit_unknown_control": executor_repro(explicit_unknown=True),
            "post_execution_invalid_result": executor_repro(explicit_unknown=False, invalid_result=True),
            "parameter_diagnostic": parameter_diagnostic_repro(),
            "limits": [
                "worker 为纯内存桩，未运行真实工具或历史命令",
                "普通异常的 error.retryable 为 false，不存在执行器自行重试",
                "普通异常、显式 unknown 和副作用后的结果校验失败均为 unknown，同 ID 重送未重做",
                "没有尝试使用新 ID 重做已知不确定操作；真实 Runner 遇到 unknown 会中断",
            ],
            "assertions": "passed",
        }
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

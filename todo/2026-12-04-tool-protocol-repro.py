"""离线回归工具协议恢复：从仓库根目录运行 python -B todo/2026-12-04-tool-protocol-repro.py。

原先只重复提示、缺少纠错历史的缺陷已修复；本脚本验证当前修复行为。
使用当前 Runner.drive、RecoveryMixin 与 ProgressTracker 的真实实现。
模型响应、会话存储、工具执行、上下文组装和最终回答验收采用纯内存桩。
脚本不调用模型、不联网、不启动子进程、不读取用户会话或执行工作区操作。
精确工具发现也使用内存桩，仅验证新定义下发后的控制流，不覆盖真实目录、
参数校验、权限检查或最终验收实现；它不是模型成功率或完整产品集成测试。
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
import sys
from types import SimpleNamespace


# 即使调用方漏写 -B，也不让本次源码导入生成字节码文件。
sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from genesisai.agent.loop import Runner
from genesisai.agent.progress import ProgressTracker
from genesisai.shared.messages import Response, ToolCall


class MemoryStore:
    """仅保存在内存中的最小会话和事件记录。"""

    def __init__(self):
        self.record = SimpleNamespace(
            calls={}, sources={},
            run_runtime={"recovery_counts": {}, "evidence_refs": []},
            messages=[{"role": "user", "content": "读取入口并说明调用主线"}],
            limits={"rounds": None, "tools": None, "total_tokens": None},
            usage={}, pending=[], deadline=0, rounds=0, tool_count=0,
        )
        self.events = []

    def commit(self):
        """内存状态无需落盘。"""

    def event(self, event, **payload):
        self.events.append({"event": event, **copy.deepcopy(payload)})


class ProtocolHarness(Runner):
    """保留真实驱动循环，只替换会触及外部状态或超出审计范围的端口。"""

    def __init__(self, responses):
        self.store = MemoryStore()
        self.machine = SimpleNamespace(state="execute")
        self.cancel_requested = False
        self.completion = SimpleNamespace(decide=lambda state: "continue")
        self.offered = ["discover_tools", "read_files"]
        self.runtime = SimpleNamespace(definitions=self.definitions, recover_tools=self.recover_tools)
        self.responses = iter(responses)
        self.requests = []
        self.executions = []
        self.recovery_events = []

    def on_event(self, kind, value):
        if kind == "recovery":
            self.recovery_events.append(copy.deepcopy(value))

    def recover_tools(self, names):
        """模拟当前允许发现的精确名称；未知名称不会获得执行资格。"""
        loaded, unavailable = [], []
        for name in names:
            if name == "run_commands":
                if name not in self.offered:
                    self.offered.append(name)
                loaded.append(name)
            else:
                unavailable.append(name)
        return {"loaded": loaded, "unavailable": unavailable}

    def definitions(self):
        # 此复现只验证工具名称和 ID；参数 Schema 校验属于真实执行器的职责。
        return [{"function": {"name": name}} for name in self.offered]

    def status(self, value, answer=None):
        self.store.record.status = value
        return {"status": value, "answer": answer}

    def context(self, **kwargs):
        record = self.store.record
        snapshot = {
            "round": record.rounds + 1,
            "offered": list(self.offered),
            "history": copy.deepcopy(record.messages),
            "recovery_issue": record.run_runtime.get("response_issue"),
            "executions_so_far": len(self.executions),
        }
        self.requests.append(snapshot)
        return snapshot

    def _call_model(self, context, definitions):
        self.store.record.rounds += 1
        try:
            return next(self.responses)
        except StopIteration as exc:
            raise AssertionError("预设响应已用完，循环行为与本次审计预期不同") from exc

    def _execute_pending(self, limits):
        """仅模拟成功工具结果；任何名称都不会触发真实文件或命令操作。"""
        record = self.store.record
        for call in list(record.pending):
            name = call["name"]
            assert name in self.offered, "未下发的调用不应进入执行路径"
            if name == "discover_tools":
                if "run_commands" not in self.offered:
                    self.offered.append("run_commands")
                data = {"available_next_round": ["run_commands"]}
            elif name == "run_commands":
                data = {"simulated": True, "exit_code": 0}
            elif name == "read_files":
                data = {"simulated": True, "text": "内存中的示例文件"}
            else:
                raise AssertionError("未定义的内存工具")
            result = {"ok": True, "data": data}
            self.executions.append(copy.deepcopy(call))
            record.calls[call["id"]] = {"executed": True}
            record.tool_count += 1
            record.messages.append({
                "role": "tool", "tool_call_id": call["id"],
                "content": json.dumps(result, ensure_ascii=False),
            })
            ProgressTracker(record.run_runtime).observe(call, result)
        record.pending = []
        return None

    def _finish_answer(self, answer_text, **kwargs):
        # 本脚本不测试产品的证据与验收门，只记录工具协议链恢复后的文字出口。
        self.store.record.messages.append({"role": "assistant", "content": answer_text})
        return self.status("completed", answer_text)

    def _evidence_fallback(self, text):
        return text

    def stop(self, status, message, reason):
        self.store.record.run_runtime["stop_reason"] = reason
        return {"status": status, "reason": reason}

    def fail(self, exc, **kwargs):
        # 出现非预期异常时立即失败，避免错误被伪装成复现成功。
        raise exc


def tool(name, identifier, **arguments):
    return ToolCall(id=identifier, name=name, arguments=json.dumps(arguments))


def response(*calls):
    return Response(content="读取所需信息", tool_calls=list(calls), finish_reason="tool_calls")


def check_stalled(harness):
    result = harness.drive()
    record = harness.store.record
    assert result == {"status": "partial", "reason": "recovery_stalled"}
    assert record.rounds == 4 and not harness.executions and not record.pending
    assert record.run_runtime["recovery_counts"]["tool_protocol"] == 4
    assert [len(item["history"]) for item in harness.requests] == [1, 2, 3, 4]
    assert len(record.messages) == 5
    assert all(item["role"] == "system" and item["metadata"]["context_source"] == "recovery"
               for item in record.messages[1:])
    assert len(harness.recovery_events) == 4 and harness.recovery_events[-1]["action"] == "stop"
    return result


def report(name, harness, result):
    """输出每轮下发工具、历史结构、恢复提示及模拟执行次数。"""
    return {
        "场景": name, "结果": result,
        "模型轮数": harness.store.record.rounds,
        "模拟执行工具": [item["name"] for item in harness.executions],
        "最终历史条数": len(harness.store.record.messages),
        "协议恢复次数": harness.store.record.run_runtime["recovery_counts"].get("tool_protocol", 0),
        "公开恢复事件": harness.recovery_events,
        "请求": [{
            "轮次": item["round"], "已下发工具": item["offered"],
            "历史条数": len(item["history"]),
            "历史角色": [message["role"] for message in item["history"]],
            "已模拟执行次数": item["executions_so_far"],
            "恢复提示": item["recovery_issue"],
        } for item in harness.requests],
    }


def main():
    outputs = []

    # A：宿主自动加载可发现工具，但不执行原调用；模型必须重新提交。
    a = ProtocolHarness([
        response(tool("run_commands", "missing", command=["模拟命令"])),
        response(tool("run_commands", "loaded", command=["模拟命令"])),
        Response(content="已取得模拟结果", finish_reason="stop"),
    ])
    result = a.drive()
    assert result["status"] == "completed" and a.store.record.rounds == 3
    assert [item["id"] for item in a.executions] == ["loaded"]
    assert "missing" not in a.store.record.calls
    assert "run_commands" not in a.requests[0]["offered"] and "run_commands" in a.requests[1]["offered"]
    assert a.requests[1]["executions_so_far"] == 0
    assert a.recovery_events[0]["action"] == "tools_loaded"
    assert a.requests[1]["history"][-1]["metadata"]["context_source"] == "recovery"
    outputs.append(report("A：加载已知工具后重新提交可推进", a, result))

    # B：未知工具不能靠反复猜测获得能力，持续失败仍有界停止并保留逐次诊断。
    b = ProtocolHarness([
        response(tool("no_such_tool", f"missing_{i}", target=f"目标{i}")) for i in range(4)
    ])
    outputs.append(report("B：未知工具持续失败后停止", b, check_stalled(b)))

    # C：混合批次首次全部不执行，下一轮纠正后才能执行重新提交的两项。
    c = ProtocolHarness([
        response(tool("run_commands", "old_missing", command=["模拟命令"]),
                 tool("read_files", "old_valid", paths=["memory-only/sample.py"])),
        response(tool("run_commands", "new_command", command=["模拟命令"]),
                 tool("read_files", "new_read", paths=["memory-only/sample.py"])),
        Response(content="已取得两项模拟结果", finish_reason="stop"),
    ])
    result = c.drive()
    assert result["status"] == "completed" and c.store.record.rounds == 3
    assert c.requests[1]["executions_so_far"] == 0
    assert [item["id"] for item in c.executions] == ["new_command", "new_read"]
    assert not {"old_missing", "old_valid"} & c.store.record.calls.keys()
    feedback = c.store.record.run_runtime["last_recovery"]
    assert len(feedback["calls"]) == 2
    assert all(item["execution_state"] == "not_started" for item in feedback["calls"])
    outputs.append(report("C：混合批次整批拒绝后可纠正", c, result))

    # D：分别覆盖已记账 ID 重复与同批 ID 重复；均走协议恢复的同一上限。
    for variant in ("已记账 ID 重复", "同批 ID 重复"):
        calls = [tool("read_files", "duplicate", paths=["memory-only/sample.py"])]
        if variant == "同批 ID 重复":
            calls.append(tool("read_files", "duplicate", paths=["memory-only/other.py"]))
        d = ProtocolHarness([response(*calls) for _ in range(4)])
        if variant == "已记账 ID 重复":
            d.store.record.calls["duplicate"] = {"executed": True}
        outputs.append(report("D：" + variant, d, check_stalled(d)))

    print(json.dumps({"全部断言通过": True, "复现结果": outputs}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    main()

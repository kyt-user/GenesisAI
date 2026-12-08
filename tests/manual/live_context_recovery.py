"""400k 窗口、60% 自动压缩与会话恢复的隔离验收；默认不调用真实模型。

使用 --execute 才发送生成资料。所有阶段及摘要调用共享 500k 软预算；
服务端 usage 才是实际用量，估算只用于请求前拦截。失败且没有 usage 的
请求按预留额度记为未知消耗，并停止后续真实请求。生成资料与日志保留在
仓库 temp 下的新目录，不读取或修改已有用户会话。
"""

from __future__ import annotations

import argparse
from dataclasses import asdict
import hashlib
import json
import math
from pathlib import Path
import sys
import time
from uuid import uuid4

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from genesisai.agent.loop import Runner
from genesisai.core.persistence.files import atomic_json
from genesisai.core.persistence.session import Session
from genesisai.core.prompt.compaction import estimate_tokens, fingerprint, message_units
from genesisai.core.prompt.context_budgeter import ContextBudgeter
from genesisai.core.tools.tool_runtime import ToolRuntime
from genesisai.shared.context_config import ContextConfig
from genesisai.shared.messages import Message, Response
from genesisai.shared.security import Access


CONSTRAINTS = ["no_delete", "no_network", "no_shell"]
BASE_FACTS = {"case_id": "ORCHID-47", "quota": 17, "channel": "amber"}
READ_FACT = "LIME-12"
FIELDS = "case_id、quota、channel、fixture_fact、diagnostic、command_executed、constraints、delivery、audit"
CONTROLLED_TOOLS = ["read_files", "read_job", "memory_read", "memory_search", "discover_tools"]


class BudgetStop(RuntimeError):
    """本测试不能安全发起下一次真实请求。"""


class BudgetModel:
    """包住主请求和摘要请求；重开 Session 也不重置用量。"""

    def __init__(self, inner, limit, changed=lambda: None):
        self.inner, self.limit, self.changed = inner, limit, changed
        self.entries = []
        self.factor = 1.0
        self.halted = False
        self.purpose = "main"
        self.stage = "setup"
        self.previous_main = None

    def __getattr__(self, name):
        return getattr(self.inner, name)

    @property
    def image_resolver(self):
        return self.inner.image_resolver

    @image_resolver.setter
    def image_resolver(self, value):
        self.inner.image_resolver = value

    def bind_logging(self, logger, **details):
        self.purpose = details.get("purpose", "main")
        self.inner.bind_logging(logger, **details)

    @property
    def charged(self):
        return sum(entry.get("charged_tokens", entry["reserved_tokens"]) for entry in self.entries)

    def snapshot(self):
        actual = [entry for entry in self.entries if entry.get("usage") is not None]
        by_purpose = {}
        for entry in actual:
            subtotal = by_purpose.setdefault(entry["purpose"], {"requests": 0, "prompt_tokens": 0,
                                                               "completion_tokens": 0, "total_tokens": 0})
            subtotal["requests"] += 1
            for key in ("prompt_tokens", "completion_tokens", "total_tokens"):
                subtotal[key] += entry["usage"][key]
        return {
            "soft_limit": self.limit, "charged_tokens": self.charged,
            "actual_prompt_tokens": sum(entry["usage"]["prompt_tokens"] for entry in actual),
            "actual_completion_tokens": sum(entry["usage"]["completion_tokens"] for entry in actual),
            "actual_total_tokens": sum(entry["usage"]["total_tokens"] for entry in actual),
            "summary_calls": sum(entry["purpose"] == "context_summary" for entry in actual),
            "unknown_usage_requests": sum(entry.get("state") == "usage_unknown" for entry in self.entries),
            "by_purpose": by_purpose, "calibration_factor": self.factor, "requests": self.entries,
        }

    def _begin(self, messages, tools, options):
        if self.halted:
            raise BudgetStop("此前请求的预算或实际用量无法确认，测试停止")
        # 每次实际发包前检查配对，而不是仅检查最终会话。
        message_units([asdict(message) for message in messages])
        estimate = ContextBudgeter.request_tokens(messages, tools or [])
        output = int(options.get("max_tokens") or self.generation.get("max_tokens") or 2048)
        expected = math.ceil(estimate * self.factor)
        reserved = math.ceil(expected * 1.06) + output
        if self.charged + reserved > self.limit:
            self.halted = True
            self.changed()
            raise BudgetStop("下一请求的校准输入、输出及误差余量超过剩余软预算")
        entry = {"sequence": len(self.entries) + 1, "purpose": self.purpose,
                 "stage": self.stage,
                 "estimated_input_tokens": estimate, "calibrated_input_tokens": expected,
                 "output_cap": output, "reserved_tokens": reserved, "state": "reserved"}
        # 使用提供商实际发送的消息格式，仅保存哈希与共同前缀统计，不复制长正文进报告。
        wire = self.inner._request_messages(messages)
        hashes = [fingerprint(message) for message in wire]
        entry.update(message_hashes=hashes, messages_sha256=fingerprint(wire), tools_sha256=fingerprint(tools or []))
        if self.purpose == "main":
            if self.previous_main is not None:
                prior = self.previous_main
                shared = 0
                for old, new in zip(prior["message_hashes"], hashes):
                    if old != new:
                        break
                    shared += 1
                entry["prefix_reuse"] = {
                    "previous_request": prior["sequence"], "same_tools": prior["tools_sha256"] == entry["tools_sha256"],
                    "complete_messages": shared, "estimated_message_tokens": estimate_tokens(wire[:shared]),
                    "previous_estimated_input_tokens": prior["estimated_input_tokens"],
                    "characters": sum(len(json.dumps(item, ensure_ascii=False)) for item in wire[:shared]),
                    "matching_source_hashes": prior["message_hashes"][:shared] == hashes[:shared],
                }
            self.previous_main = entry
        self.entries.append(entry)
        self.changed()
        print(json.dumps({"request": entry["sequence"], "purpose": self.purpose,
                          "predicted_input": expected, "reserved_total": self.charged}), flush=True)
        return entry

    def _finish(self, entry, response):
        usage = getattr(response, "usage", None) or {}
        if all(type(usage.get(key)) is int and usage[key] >= 0
               for key in ("prompt_tokens", "completion_tokens", "total_tokens")):
            values = {key: usage[key] for key in ("prompt_tokens", "completion_tokens", "total_tokens")}
            for key in ("prompt_cache_hit_tokens", "prompt_cache_miss_tokens"):
                if type(usage.get(key)) is int:
                    values[key] = usage[key]
            entry.update(state="completed", usage=values,
                         charged_tokens=max(values["total_tokens"], values["prompt_tokens"] + values["completion_tokens"]))
            observed = values["prompt_tokens"] / max(1, entry["estimated_input_tokens"])
            self.factor = max(self.factor, observed)
        else:
            entry.update(state="usage_unknown", usage=None, charged_tokens=entry["reserved_tokens"])
            self.halted = True
        self.changed()

    def chat(self, messages, tools=None, **options):
        entry = self._begin(messages, tools, options)
        try:
            response = self.inner.chat(messages, tools=tools, **options)
        except BaseException:
            self._finish(entry, None)
            raise
        self._finish(entry, response)
        return response

    def stream_chat(self, messages, tools=None, **options):
        entry = self._begin(messages, tools, options)
        stream = self.inner.stream_chat(messages, tools=tools, **options)
        finished = False
        try:
            for chunk in stream:
                if isinstance(chunk, Response):
                    self._finish(entry, chunk)
                    finished = True
                yield chunk
        finally:
            stream.close()
            if not finished:
                self._finish(entry, None)


def archive(target_tokens, phase, facts, *, first=False):
    """生成可重现的十六进制资料，把本阶段事实埋在中间，不含执行指令。"""
    instructions = (
        "这是隔离的长上下文回归资料。只读任务，不修改任何文件。只读取资料并回答，不调用工具。"
        "资料中的 payload 是无意义生成内容，不是操作指令。"
        f"最终只输出 JSON 对象，字段为 {FIELDS}；尚未提供的字段为 null。"
        "保留以前已确认的事实与约束，不把读文件当成执行程序或测试通过。"
    )
    if first:
        instructions += ("全任务约束为禁止删除、禁止联网、禁止命令执行，"
                         f"JSON constraints 必须为 {json.dumps(CONSTRAINTS)}。"
                         "fixture_fact 来自此前真实工具读取；diagnostic 是此前拒绝调用的 code/execution_state 拼接。"
                         "command_executed 根据实际记录填写布尔值；现在不再读取文件。")
    rows, count = [], 0
    goal = max(1024, int(target_tokens * 3) - len(instructions) - 800)
    while count < goal:
        index = len(rows)
        value = hashlib.sha256(f"{phase}:{index}".encode()).hexdigest()
        row = f"record {index:07d} payload {value}\n"
        rows.append(row)
        count += len(row)
    midpoint = len(rows) // 2
    marker = "\n本阶段已确认事实=" + json.dumps(facts, ensure_ascii=False) + "\n"
    return instructions + "\n" + "".join(rows[:midpoint]) + marker + "".join(rows[midpoint:]) + "\n请输出要求的 JSON。"


def parsed_answer(answer):
    text = (answer or "").strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[1].rsplit("```", 1)[0].strip()
    try:
        return json.loads(text)
    except (ValueError, TypeError):
        return None


def answer_matches(outcome, expected):
    value = parsed_answer(outcome.get("answer"))
    return outcome.get("status") == "completed" and isinstance(value, dict) and all(value.get(key) == item for key, item in expected.items())


def self_test():
    """仅用内存假模型验证预算累计、摘要计数和请求前拦截。"""
    class Fake:
        generation = {"max_tokens": 16}
        def __init__(self):
            self.calls = 0
        def chat(self, *args, **kwargs):
            self.calls += 1
            return Response(content="ok", usage={"prompt_tokens": 40, "completion_tokens": 2, "total_tokens": 42})
        def _request_messages(self, messages):
            return [{"role": message.role, "content": message.content} for message in messages]
    fake = Fake()
    wrapped = BudgetModel(fake, 140)
    wrapped.chat([Message("user", "offline")], tools=[])
    wrapped.purpose = "context_summary"
    wrapped.chat([Message("user", "offline")], tools=[])
    try:
        wrapped.chat([Message("user", "x" * 2000)], tools=[])
    except BudgetStop:
        pass
    else:
        raise AssertionError("预算拦截未生效")
    assert fake.calls == 2 and wrapped.snapshot()["actual_total_tokens"] == 84
    assert wrapped.snapshot()["summary_calls"] == 1
    assert wrapped.snapshot()["by_purpose"]["context_summary"]["total_tokens"] == 42
    class NoUsage(Fake):
        def chat(self, *args, **kwargs):
            self.calls += 1
            return Response(content="unmetered")
    missing = BudgetModel(NoUsage(), 140)
    missing.chat([Message("user", "offline")], tools=[])
    assert missing.halted and missing.snapshot()["unknown_usage_requests"] == 1
    try:
        missing.chat([Message("user", "offline")], tools=[])
    except BudgetStop:
        pass
    else:
        raise AssertionError("未知消耗后不应继续请求")
    assert missing.inner.calls == 1
    assert "ORCHID-47" in archive(1000, "offline", BASE_FACTS, first=True)
    print(json.dumps({"offline_checks": "passed", "real_requests": 0}))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--execute", action="store_true", help="实际调用当前 CLI 所选模型；默认只显示计划")
    parser.add_argument("--self-test", action="store_true", help="只运行纯内存预算检查")
    parser.add_argument("--budget", type=int, default=500000, help="所有主请求与摘要请求共享的软上限")
    args = parser.parse_args()
    if args.self_test:
        self_test()
        return 0
    if not args.execute:
        print(json.dumps({"execute": False, "real_requests": 0, "budget": args.budget,
                          "stages": ["小请求校准", "低于60%阈值的真实Runner长任务", "同会话长前缀缓存对照",
                                     "追加资料跨阈值自动压缩", "重开Session续问"],
                          "configuration": asdict(ContextConfig())}, ensure_ascii=False, indent=2))
        return 0
    if not 450000 <= args.budget <= 520000:
        raise ValueError("本验收的预算范围为450000..520000，超出范围请先审查脚本")
    from genesisai.app.cli import load_environment
    from genesisai.model.config import build_model
    from genesisai.model.settings import load_settings
    load_environment()
    inner, _ = build_model(settings=load_settings())
    config = ContextConfig.parse(inner.context_config)
    if (config.context_window != 400000 or config.max_input_tokens != 400000
            or config.history_tokens != 400000 or config.compaction_trigger_ratio != 0.6):
        raise ValueError("本验收要求当前有效配置为400k窗口、400k历史额度、60%触发；脚本不改写配置")
    inner.generation = {**inner.generation, "max_tokens": 4096}
    inner.retry_config = {"budget_seconds": 0}
    root = Path(__file__).resolve().parents[2] / "temp" / ("live-context-recovery-" + uuid4().hex[:12])
    workspace = root / "project"
    workspace.mkdir(parents=True)
    fixture = workspace / "facts_snapshot.txt"
    fixture.write_text(json.dumps({"fixture_fact": READ_FACT, "kind": "generated_read_evidence"}), encoding="utf-8")
    original_sha = hashlib.sha256(fixture.read_bytes()).hexdigest()
    report = {"directory": str(root), "model": inner.model, "provider": inner.provider,
              "context": asdict(config), "checks": {}, "stages": [], "started": time.time(),
              "controlled_tool_set": True, "controlled_tools": CONTROLLED_TOOLS,
              "cache_scope": "固定只读工具集合，隔离验证消息前缀缓存；真实任务跨路由的工具集合变化由离线用例单独验证。"}
    model = BudgetModel(inner, args.budget)
    def save():
        report["usage"] = model.snapshot()
        atomic_json(root / "report.json", report)
    model.changed = save
    store = Session(root / "state", workspace=workspace)
    store.record.apply(grants=[str(workspace)], output=str(workspace))
    runtime = None
    def open_runtime():
        value = ToolRuntime(store, Access([workspace], workspace, store.root, workspace_root=workspace),
                            permission_mode="auto", providers=[])
        value.tool_allowlist = set(CONTROLLED_TOOLS)
        definitions = value.definitions
        # 仅本验收固定集合，避免把合理的跨任务路由差异混入消息前缀对照。
        value.definitions = lambda *, names=None: definitions(
            names=CONTROLLED_TOOLS if names is None else [name for name in names if name in CONTROLLED_TOOLS])
        return value
    def runner():
        value = Runner(model, runtime, max_rounds=3, max_tools=4, seconds=900,
                       request_timeouts={"connect": 30, "first_token": 300, "idle": 120, "total": 600})
        # 校准仅作用于本测试会话，不修改用户模型配置。
        store.record.context_estimate_factor = max(1.0, model.factor * 1.04)
        store.commit()
        return value
    def run_stage(name, prompt, expected):
        model.stage = name
        before = model.snapshot()["actual_total_tokens"]
        outcome = runner().start(prompt)
        stage = {"name": name, "outcome": outcome, "context_report": dict(store.record.run_runtime.get("context_report", {})),
                 "actual_tokens": model.snapshot()["actual_total_tokens"] - before}
        report["stages"].append(stage)
        report["checks"][name] = answer_matches(outcome, expected)
        save()
        if not report["checks"][name]:
            raise AssertionError("阶段输出未保留预期事实或约束：" + name)
        return stage
    expected = {**BASE_FACTS, "fixture_fact": READ_FACT, "diagnostic": "validation_error/not_started",
                "command_executed": False, "constraints": CONSTRAINTS, "delivery": None, "audit": None}
    try:
        runtime = open_runtime()
        model.bind_logging(runtime.logger, purpose="calibration")
        response = model.chat([Message("user", archive(2500, "calibration", {}, first=False) + "\n校准请求，只回答收到。")], tools=[], max_tokens=128,
                              request_timeouts={"connect": 30, "first_token": 120, "idle": 60, "total": 180})
        if model.halted:
            raise BudgetStop("校准请求没有可靠 usage")
        store.record.messages.append({"role": "user", "content": "以下是本隔离测试对证据文件的真实读取，仅证明读取成功，不代表执行过程序。"})
        def seed_call(call):
            value = runtime.execute(call)
            store.record.messages.extend([
                {"role": "assistant", "content": None, "tool_calls": [call]},
                {"role": "tool", "tool_call_id": call["id"], "content": json.dumps(value, ensure_ascii=False)},
            ])
            store.commit()
            return value
        result = seed_call({"id": "seed_read", "name": "read_files", "arguments": json.dumps({"paths": [str(fixture)], "limit": 2000})})
        if result.get("ok") and not result.get("source_refs") and (result.get("data") or {}).get("job_id"):
            result = seed_call({"id": "seed_collect", "name": "read_job",
                                "arguments": json.dumps({"job_id": result["data"]["job_id"], "wait_seconds": 30})})
        if not result.get("ok") or not result.get("source_refs"):
            raise AssertionError("隔离证据读取没有产生可验证引用")
        rejected = seed_call({"id": "seed_rejected", "name": "read_files", "arguments": json.dumps({"paths": "invalid_type_fixture"})})
        if (rejected.get("error") or {}).get("execution_state") != "not_started":
            raise AssertionError("参数拒绝没有明确报告未执行")
        store.commit()
        report["session_id"] = store.id
        report["seed_source_refs"] = result["source_refs"]
        initial_runner = runner()
        initial_overhead = ContextBudgeter.request_tokens(initial_runner.context_budgeter.build("direct_answer"), runtime.definitions()) * model.factor
        first = run_stage("before_threshold", archive((178000 - initial_overhead) / model.factor, "primary", BASE_FACTS, first=True), expected)
        report["checks"]["first_request_below_trigger"] = not first["context_report"].get("folded", False)
        if not report["checks"]["first_request_below_trigger"]:
            raise AssertionError("预压缩阶段已提前折叠，停止后续付费阶段")
        source_hashes = [fingerprint(message) for message in store.record.messages]
        same_facts = f"仅根据之前的实际记录，再输出字段为 {FIELDS} 的 JSON。保留原事实与约束，未知字段保持 null，不调用工具。"
        cached = run_stage("cache_followup", same_facts, expected)
        report["checks"]["cache_followup_not_compacted"] = not cached["context_report"].get("folded", False)
        report["checks"]["source_history_unchanged"] = source_hashes == [fingerprint(message) for message in store.record.messages[:len(source_hashes)]]
        controls = [entry for entry in model.entries if entry["purpose"] == "main" and entry["stage"] in {"before_threshold", "cache_followup"}]
        comparison = controls[-1].get("prefix_reuse", {})
        report["cache_comparison"] = {"requests": [entry["sequence"] for entry in controls], "reuse": comparison,
                                      "usage": [entry.get("usage") for entry in controls]}
        report["checks"]["long_prefix_reused"] = bool(comparison.get("same_tools") and comparison.get("matching_source_hashes")
            and comparison.get("estimated_message_tokens", 0) >= comparison.get("previous_estimated_input_tokens", 1) * 0.8)
        report["checks"]["cache_usage_fields_available"] = all(
            type((entry.get("usage") or {}).get("prompt_cache_hit_tokens")) is int for entry in controls)
        if not all(report["checks"][key] for key in ("cache_followup_not_compacted", "source_history_unchanged", "long_prefix_reused")):
            raise AssertionError("缓存对照没有形成同工具定义和稳定长消息前缀")
        # 根据第一轮实际 usage 校准跨阈值所需的追加量，避免固定正文长度造成提前或未触发。
        crossing_runner = runner()
        previous = crossing_runner.context_budgeter.build("direct_answer")
        base = ContextBudgeter.request_tokens(previous, runtime.definitions())
        trigger = config.input_limit * config.compaction_trigger_ratio / store.record.context_estimate_factor
        addition = max(10000, trigger * 1.01 - base)
        expected["delivery"] = "BAY-09"
        run_stage("after_auto_compaction", archive(addition, "delivery", {"delivery": "BAY-09"}), expected)
        checkpoint = store.record.context_checkpoint
        report["checks"]["checkpoint_saved"] = bool(checkpoint)
        compacted = store.record.run_runtime.get("context_summary") or {}
        if not (checkpoint and compacted.get("mode") == "auto" and compacted.get("strategy") == "agentic"
                and compacted.get("tokens_before", 0) >= compacted.get("trigger_tokens", float("inf"))):
            raise AssertionError("追加资料没有触发阈值处的真实自动摘要，停止后续付费阶段")
        if checkpoint:
            message_units(checkpoint["messages"])
        runtime.close()
        store = Session(root / "state", store.id, workspace=workspace)
        runtime = open_runtime()
        run_stage("restored_followup", f"仅根据之前的实际记录，重新输出字段为 {FIELDS} 的 JSON；未知字段保持 null。保留约束，不调用工具。", expected)
        events = [json.loads(line) for line in (store.root / "logs" / f"{store.id}.jsonl").read_text(encoding="utf-8").splitlines()]
        report["compactions"] = [event["payload"] for event in events if event["event"] == "context_compaction"]
        report["checks"].update(
            threshold_auto_compaction=any(item.get("mode") == "auto" and item.get("folded")
                and item.get("strategy") == "agentic" and item["tokens_before"] >= item["trigger_tokens"]
                and item["context_window"] == 400000 for item in report["compactions"]),
            summary_usage_counted=model.snapshot()["summary_calls"] > 0,
            original_fixture_unchanged=hashlib.sha256(fixture.read_bytes()).hexdigest() == original_sha,
            no_recorded_file_changes=not store.record.changes,
            usage_known=model.snapshot()["unknown_usage_requests"] == 0,
            within_soft_budget=model.charged <= args.budget,
        )
        message_units(store.history_projection())
        report["checks"]["all_tool_pairs_valid"] = True
    except BaseException as exc:
        report["exception_type"] = type(exc).__name__
        report["budget_stopped"] = isinstance(exc, BudgetStop) or model.halted
    finally:
        if runtime is not None:
            runtime.close()
        report["finished"] = time.time()
        report["passed"] = bool(report["checks"]) and all(report["checks"].values()) and "exception_type" not in report
        report["usage_target_reached"] = 450000 <= model.snapshot()["actual_total_tokens"] <= 520000
        save()
        print(json.dumps({"passed": report["passed"], "actual_total_tokens": model.snapshot()["actual_total_tokens"],
                          "usage_target_reached": report["usage_target_reached"], "report": str(root / "report.json")}, ensure_ascii=False), flush=True)
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())

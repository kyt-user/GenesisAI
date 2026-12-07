"""跨层共享的任务档位与初始运行状态契约。"""

from __future__ import annotations

import re
import time

# Profiles select a workflow, never grant or restrict execution budgets.
PROFILES = frozenset({"direct_answer", "web_quick", "web_normal", "web_deep", "local_files", "creative"})


def is_recall_request(text: str) -> bool:
    value = text.casefold()
    return any(word in value for word in ("复述", "再说一下", "刚才查到的", "重复刚才"))


def needs_history_lookup(text: str) -> bool:
    """识别依赖过往对话的请求；关键词只是入口，执行中仍可主动回读。"""
    value = text.casefold().strip()
    # 原样复述有独立路径，不把扩大检索范围变成扩大答案复用范围。
    if re.fullmatch(r"(?:复述|再说一下|重复刚才|复述上一条回答)[。！？!?\s]*", value):
        return False
    if re.search(r"(?:查|找|搜|回顾|回忆|检索).{0,12}(?:聊天|对话|历史记录|历史任务|过去的|记忆库)", value):
        return True
    if re.search(r"\b(?:what did (?:i|we|you)|remember when|previous conversation|our earlier|my previous)\b", value):
        return True
    # “修改之前先测试”是动作顺序，“前一天的日期计算”是功能描述，均不表示查旧对话。
    temporal = re.sub(r'(?:修改|实现|运行|执行|测试|开始|提交|部署|删除|安装|完成)(?:代码|测试|任务|功能|操作)?之前', '', value)
    prior = re.search(r"上次|上一轮|那次|当时|昨天|前天|昨晚|前一[次轮]|刚才|(?:之前|此前|原先|原来)(?:的|我|你|提|说|定|约定|讨论|要求|决定|查|做)|前一天的(?:任务|要求|决定)|\d{1,2}\s*月\s*\d{1,2}\s*[日号]|(?<![0-9])\d{1,2}/\d{1,2}(?![0-9])|\byesterday\b", temporal)
    subject = re.search(r"任务|要求|约定|决定|方案|计划|限制|参数|有效期|重试|验证码|配置|细节|原因|结论|结果|说过|说的|提过|提的|答应|讨论过|测试|实现|修复|修改|开发|完成|\b(?:task|requirement|decision|plan|limit|setting)\b", value)
    if prior and subject:
        return True
    return bool(re.search(r"(?:我|我们|你).{0,8}(?:说过|要求过|决定过|约定过|提过)|(?:按照|按|沿用|继续).{0,6}(?:原方案|原计划|原来的要求|之前的要求)", value))


def initial_history_recall():
    """每个运行独立保存历史核实状态，不复制原文正文。"""
    return {
        "required": False, "query": "", "generation": 0,
        "visible_evidence": [], "read_evidence": [],
        "search_refs": [],
        "snapshot": None,
        "search_attempts": 0, "stagnant_attempts": 0, "repair_attempts": 0,
        "exhausted": False,
    }


def initial_run_runtime(profile: str = "direct_answer", *, phase: str = "explore") -> dict:
    """构造一个新 Run 的确定性运行状态字典。"""
    if profile not in PROFILES:
        raise ValueError("Unknown task profile: " + profile)
    return {
        "profile": profile,
        "phase": phase,
        "lifecycle": "ready" if phase == "explore" else ("complete" if phase == "done" else "recover"),
        "state_history": [],
        "protocols": [],
        "capability_routes": [],
        "constraints": {},
        "capability_blocks": {},
        "context_summary": None,
        "context_report": {},
        "history_recall": initial_history_recall(),
        "budget": {"model_calls": None, "tools": None, "total_tokens": None},
        "usage": {
            "model_calls": 0,
            "search_queries": 0, "search_fetches": 0,
            "observations": 0, "total_tokens": 0,
        },
        "candidates": {},
        "candidate_count": 0,
        "fetched_count": 0,
        "content_hashes": [],
        "evidence": {},
        "evidence_refs": [],
        "failed_resources": {},
        "recovery_counts": {"length": 0, "empty": 0, "tool_protocol": 0, "provider": 0},
        "counted_calls": [],
        "completed_queries": [],
        "stop_reason": None,
        "partial_response": "",
        "last_tool_name": None,
        "last_query_relevant": False,
        "reuse_evidence": False,
        "allow_new_network": False,
        "confirmation_paused_at": None,
        "paused_seconds": 0,
        "last_failure": None,
        "observed_spans": [],
        "tool_activity": [],
        "search_diagnostics": {},
        "prompt_names": [],
        "prompt_hashes": {},
        "verification_rounds": 0,
        "verification_required": False,
        "started_at": time.time(),
    }

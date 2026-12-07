"""按能力选择工具，并在单次任务中保持已下发定义的顺序稳定。"""

import re
from genesisai.core.prompt.compaction import estimate_tokens

FORMAT_TERMS = {
    "xlsx": ("xlsx", "excel", "工作簿", "电子表格"),
    "docx": ("docx", "word", "word文档"),
    "pdf": ("pdf",),
    "pptx": ("pptx", "ppt", "powerpoint", "幻灯片", "演示文稿"),
}

CAPABILITY_TERMS = {
    "fetch_web_content": ("网络", "网页", "联网", "上网", "浏览", "网址", "抓取", "网页阅读", "网络查询"),
    "search_codebase": ("搜代码", "查找代码", "代码搜索", "代码索引", "函数定位"),
    "read_files": ("读取文件", "读文件", "文件内容"),
    "run_commands": ("执行命令", "终端", "运行测试", "跑测试"),
}


def allowed_by_constraints(item, state):
    constraints = state.get("constraints", {})
    return not ((constraints.get("network_forbidden") and item.spec.network)
                or (constraints.get("read_only") and item.spec.side_effect))


def task_routes(state):
    profile = state.get("profile", "direct_answer")
    routes = {"base", profile, *state.get("protocols", []), *state.get("capability_routes", [])}
    # 任务计划服务于所有实际执行流程，不需要借用 coding 协议。
    if state.get("execution_requested") or state.get("task_continuation"):
        routes.add("task")
    if profile.startswith("web") or state.get("reuse_evidence"):
        routes.add("web")
    if state.get("history_lookup") or state.get("history_recall", {}).get("required"):
        routes.add("memory")
    if state.get("background_jobs"):
        routes.add("jobs")
    if state.get("output_refs"):
        routes.add("tool_output")
    return routes


def select_tools(available, state, skill_tools=(), *, token_budget):
    routes = task_routes(state)
    protected = set(skill_tools) | {call["name"] for call in state.get("pending_tools", [])}
    # 恢复阶段加载的定义在当前任务保留，避免纠错后再次被选择预算挤掉。
    protected.update(state.get('recovery_tools', []))
    if state.get("explicit_discovery"):
        protected.add(state["explicit_discovery"])
    protected.update(item.get("tool") for item in state.get("tool_activity", []) if item.get("tool") != "discover_tools")
    protected.update(item.name for item in available if "base" in item.spec.routes or (
        state.get("history_lookup") and not state.get("history_recall", {}).get("required") and item.spec.history_lookup))
    # 历史核实仅保留检索和读取入口，不把维护或图片工具一并设成必需。
    if state.get("history_recall", {}).get("required"):
        protected.update(item.name for item in available if item.name in {"memory_search", "memory_read"})
    words = set(re.findall(r"[a-z][a-z0-9_]+", str(state.get("objective", "")).lower()))
    discovered = list(reversed(state.get("discovered_tools", ())))
    ranks = {name: i for i, name in enumerate(discovered)}
    offered = list(dict.fromkeys(state.get("offered_tools", ())))
    prior_ranks = {name: i for i, name in enumerate(offered)}
    candidates = [item for item in available if allowed_by_constraints(item, state) and (
        item.name in prior_ranks or item.name in protected or item.name in ranks
        or item.name in words or routes.intersection(item.spec.routes))]
    # 必需定义沿用原有优先级；普通旧定义按首次下发顺序争取剩余软额度，不升级为必需项。
    ordered = sorted(candidates, key=lambda item: (
        item.name not in protected, prior_ranks.get(item.name, len(prior_ranks)),
        ranks.get(item.name, len(ranks)), item.name))
    remaining = token_budget
    selected = set()
    retained_exhausted = False
    for item in ordered:
        size = estimate_tokens(item.definition())
        if item.name in prior_ranks and item.name not in protected:
            # 额度缩小时截去普通旧项的尾部，避免较晚的小定义反复挤换较早的定义。
            retained_exhausted = retained_exhausted or size > remaining
            if retained_exhausted:
                continue
        if item.name in protected or size <= remaining:
            selected.add(item.name)
            remaining -= size
    by_name = {item.name: item for item in candidates}
    # 仅记住名称，始终使用当前定义；新项追加到末尾，权限收紧或预算不足仍可移除旧项。
    order = [*offered, *(item.name for item in available if item.name not in prior_ranks)]
    return [by_name[name] for name in order if name in selected]


def discover(available, query, limit, *, offset=0, provider=None, category=None, source=None):
    words = re.findall(r"[a-z0-9_]+|[\u3400-\u9fff]+", query.casefold())
    words.extend(name for name, aliases in CAPABILITY_TERMS.items() if any(alias in query for alias in aliases))
    # 中文没有空格时，用短片段补召回；精确工具名仍有最高权重。
    fragments = {word[i:i+2] for word in words if re.fullmatch(r"[\u3400-\u9fff]+", word) for i in range(len(word)-1)}
    words.extend(
        fmt
        for fmt, aliases in FORMAT_TERMS.items()
        if any(alias in query.casefold() for alias in aliases) and fmt not in words
    )
    scored = []
    for item in available:
        if any(expected is not None and getattr(item, field) != expected
               for field, expected in (('provider', provider), ('category', category), ('source', source))):
            continue
        fields = " ".join(
            (item.name, item.category, *item.spec.routes, item.description)
        ).casefold()
        score = sum(
            20
            if word == item.name
            else 6
            if word in item.name or word in item.spec.routes
            else 3
            if word == item.category
            else 1
            if word in fields
            else 0
            for word in words
        )
        score += min(3, sum(fragment in fields for fragment in fragments))
        if score or not query.strip():
            scored.append((-score, item.name, item))
    return [
        {"name": name, "description": item.description, "provider": item.provider,
         "category": item.category, "source": item.source}
        for _, name, item in sorted(scored)[offset:offset + limit]
    ]

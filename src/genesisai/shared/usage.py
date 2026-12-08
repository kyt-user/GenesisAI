"""统一模型缓存用量口径；没有上报的数据不视为零命中。"""

from collections.abc import Mapping


TOKEN_FIELDS = ("prompt_tokens", "completion_tokens", "total_tokens")
CACHE_FIELDS = (
    "prompt_cache_hit_tokens", "prompt_cache_miss_tokens",
    "cache_observed_prompt_tokens", "cache_observed_calls", "cache_unobserved_calls",
)


def _count(value):
    """布尔值、负数和浮点数均不是服务端有效的 Token 计数。"""
    return type(value) is int and value >= 0


def normalize_usage(raw) -> dict[str, int]:
    """保留总用量，并将提供商的两种缓存字段归一到单一口径。"""
    raw = raw if isinstance(raw, Mapping) else {}
    result = {name: raw[name] for name in TOKEN_FIELDS if _count(raw.get(name))}
    details = raw.get("prompt_tokens_details")
    details = details if isinstance(details, Mapping) else {}
    alias = details.get("cached_tokens")
    hit = raw.get("prompt_cache_hit_tokens") if "prompt_cache_hit_tokens" in raw else alias
    prompt = result.get("prompt_tokens")
    miss = raw.get("prompt_cache_miss_tokens")
    valid = _count(prompt) and _count(hit) and hit <= prompt
    # 同时上报的字段必须相符，不用另一字段掩盖冲突或非法计数。
    if alias is not None:
        valid = valid and _count(alias) and alias == hit
    if "prompt_cache_miss_tokens" in raw:
        valid = valid and _count(miss) and hit + miss == prompt
    if not valid:
        result["cache_unobserved_calls"] = 1
        return result
    result.update(
        prompt_cache_hit_tokens=hit,
        prompt_cache_miss_tokens=prompt - hit,
        cache_observed_prompt_tokens=prompt,
        cache_observed_calls=1,
    )
    return result


def add_usage(target: dict, usage: Mapping) -> None:
    """只累计已归一化的数值字段，不重复读取流式片段或原始别名。"""
    for name in (*TOKEN_FIELDS, *CACHE_FIELDS):
        value = usage.get(name)
        if _count(value):
            previous = target.get(name, 0)
            target[name] = (previous if _count(previous) else 0) + value


def session_usage(data: Mapping) -> dict[str, int]:
    """由已归档任务和当前任务汇总会话，恢复后不另建重复累计账本。"""
    result = {}
    for run in data.get("history") or []:
        if isinstance(run, Mapping) and isinstance(run.get("usage"), Mapping):
            add_usage(result, run["usage"])
    if isinstance(data.get("usage"), Mapping):
        add_usage(result, data["usage"])
    return result


def cache_rates(usage: Mapping) -> tuple[float | None, float | None]:
    """分别返回已观测输入的命中率、占全部已知输入的覆盖率。"""
    prompt = usage.get("prompt_tokens")
    observed = usage.get("cache_observed_prompt_tokens", 0)
    hit = usage.get("prompt_cache_hit_tokens")
    coverage = observed / prompt if _count(prompt) and prompt > 0 and _count(observed) else None
    rate = hit / observed if _count(hit) and _count(observed) and observed > 0 else None
    return rate, coverage

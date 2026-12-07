"""校验并组合结构化 Prompt YAML。"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime
from importlib.resources import files

import yaml


PROMPT_FIELDS = frozenset({"name", "category", "description", "content"})
CONTENT_FIELDS = frozenset({"objective", "instructions", "constraints", "completion"})
PROMPT_CATEGORIES = frozenset(
    {"system", "policy", "protocol", "state", "tool", "completion"}
)


class PromptFormatError(ValueError):
    """Prompt 文件不符合固定结构。"""


@dataclass(frozen=True)
class ComposedPrompt:
    text: str
    names: list[str]
    hashes: dict[str, str]
    stable: str
    dynamic: str


class PromptComposer:
    """按身份+政策+协议+状态+工具+完成契约组合系统提示词。"""

    BASE = (
        "system/identity.prompt.yaml",
        "system/policies.prompt.yaml",
        "system/memory.prompt.yaml",
    )
    PROTOCOLS = {
        "direct_answer": "protocols/direct_answer.prompt.yaml",
        "web_quick": "protocols/web_research.prompt.yaml",
        "web_normal": "protocols/web_research.prompt.yaml",
        "web_deep": "protocols/web_research.prompt.yaml",
        "local_files": "protocols/local_files.prompt.yaml",
    }

    STATE_PROMPTS = {
        "prepare": "states/prepare.prompt.yaml",
        "plan": "states/plan.prompt.yaml",
        "execute": "states/execute.prompt.yaml",
        "await_confirmation": "states/execute.prompt.yaml",
        "verify": "states/verify.prompt.yaml",
        "recover": "states/recover.prompt.yaml",
        "complete": "states/answer.prompt.yaml",
        "partial": "states/answer.prompt.yaml",
        "failed": "states/answer.prompt.yaml",
    }

    EXTRA_PROTOCOLS = {
        "capability_builder": "protocols/capability_builder.prompt.yaml",
        "coding": "protocols/coding.prompt.yaml",
        "file_management": "protocols/file_management.prompt.yaml",
        "testing": "protocols/testing.prompt.yaml",
        "git_read": "protocols/git_read.prompt.yaml",
        "office": "protocols/office.prompt.yaml",
        "debugging": "protocols/debugging.prompt.yaml",
        "creative_writing": "protocols/creative_writing.prompt.yaml",
        "revision": "protocols/revision.prompt.yaml",
    }

    def __init__(self):
        self.templates = {}
        self.extra_protocols = dict(self.EXTRA_PROTOCOLS)

    def register(self, name, path, *, protocol=None):
        if name in self.templates or not name:
            raise PromptFormatError("Prompt registration requires a unique name")
        raw = path.read_text(encoding="utf-8")
        self.parse(raw, source=name)
        if protocol and protocol in self.extra_protocols:
            raise PromptFormatError("Protocol already registered")
        self.templates[name] = path
        if protocol:
            self.extra_protocols[protocol] = name

    def compose(
        self, profile: str, state: dict, *, recovery: bool = False, final: bool = False
    ) -> ComposedPrompt:
        """根据任务档位和运行状态组装完整的系统提示词。"""
        protocol = self.PROTOCOLS.get(profile, self.PROTOCOLS["direct_answer"])
        lifecycle = (
            "recover"
            if recovery
            else ("complete" if final else state.get("lifecycle", "execute"))
        )
        names = [
            *self.BASE,
            self.STATE_PROMPTS.get(lifecycle, self.STATE_PROMPTS["execute"]),
            protocol,
        ]
        for item in state.get("protocols", []):
            name = self.extra_protocols.get(item)
            if name and name not in names:
                names.append(name)
        if "web" in state.get("capability_routes", []) and "protocols/web_research.prompt.yaml" not in names:
            names.append("protocols/web_research.prompt.yaml")
        names.extend(("tools/catalog_usage.prompt.yaml", "tools/skill_usage.prompt.yaml"))
        names.append("tools/evidence_usage.prompt.yaml")
        names.append(
            "completion/recovery.prompt.yaml"
            if recovery
            else "completion/final_answer.prompt.yaml"
        )
        root = files("genesisai").joinpath("core/prompt/templates")
        parts, hashes = [], {}
        seen_prompt_names: set[str] = set()
        for name in names:
            raw = self.templates.get(name, root.joinpath(name)).read_text(
                encoding="utf-8"
            )
            prompt = self.parse(raw, source=name)
            if prompt["name"] in seen_prompt_names:
                raise PromptFormatError(f"Prompt 名称重复：{prompt['name']}")
            seen_prompt_names.add(prompt["name"])
            parts.append(self.render(prompt))
            hashes[name] = hashlib.sha256(raw.encode("utf-8")).hexdigest()
        now = datetime.now().astimezone()
        runtime = {
            "当前日期": now.date().isoformat(),
            "当前时间": now.isoformat(),
            "时区": str(now.tzinfo),
            "时间范围规则": "默认采用运行环境本地时区；用户明确指定时区时据此换算。历史查询使用带时区的 ISO8601 时间，开始包含、结束不包含。",
            "profile": profile,
            "phase": "recover"
            if recovery
            else ("answer" if final else state.get("phase", "explore")),
            "budget": state.get("budget", {}),
            "usage": state.get("usage", {}),
            "stop_reason": state.get("stop_reason"),
            "任务约束": state.get("constraints", {}),
            "局部能力限制": state.get("capability_blocks", {}),
            "进度检查点": state.get("progress_checkpoint"),
            "待完成验证作业": state.get("pending_verification_jobs", []),
            "沿用证据": state.get("reuse_evidence", False),
            "工具能力状态": state.get("capabilities", {}),
            "输出恢复要求": state.get("response_issue"),
            "任务延续": bool(state.get("pending_intent")),
            "已要求实际执行": state.get("execution_requested", False),
            "已记录文件或产物变更": state.get("project_changed", False),
        }
        recall = state.get('history_recall', {})
        if recall.get('required'):
            runtime['历史核实'] = {
                '问题': recall.get('query', '')[:2000],
                '已读取原文区间': recall.get('read_evidence', [])[-24:],
                '本轮原文候选': recall.get('visible_evidence', [])[-24:],
                '候选说明': '仅当相应原文实际包含在当前请求中时才能引用；已折叠或省略的内容必须重新 memory_read。曾读过某段不保证摘要保留了所问细节。',
                '搜索次数': recall.get('search_attempts', 0),
                '连续无新证据次数': recall.get('stagnant_attempts', 0),
                '检索已停止': recall.get('exhausted', False),
                '引用规则': '具体历史结论使用实际读取或当前可见的 [event_...] 引用，核对与本问题的关联及后续修改。不能用搜索片段或模型猜测补全细节。',
            }
        parts.append(
            "## 可信运行状态\n```json\n"
            + json.dumps(runtime, ensure_ascii=False, indent=2)
            + "\n```"
        )
        if final or recovery:
            parts.append(
                "核对实际验收状态；尚需执行或补证据时继续调用已授权工具，只有事实支持完成时才交付。"
            )
        return ComposedPrompt(
            "\n\n".join(parts),
            names,
            hashes,
            "\n\n".join(parts[: len(self.BASE)]),
            "\n\n".join(parts[len(self.BASE) :]),
        )

    @staticmethod
    def parse(raw: str, *, source: str = "<prompt>") -> dict:
        """解析并校验单个 Prompt YAML 文件的结构。"""
        try:
            value = yaml.safe_load(raw)
        except yaml.YAMLError as exc:
            raise PromptFormatError(f"Prompt YAML 无效：{source}") from exc
        if not isinstance(value, dict) or set(value) != PROMPT_FIELDS:
            raise PromptFormatError(f"Prompt 顶层字段无效：{source}")
        for field in ("name", "category", "description"):
            if not isinstance(value[field], str) or not value[field].strip():
                raise PromptFormatError(f"Prompt {field} 必须是非空字符串：{source}")
        if value["category"] not in PROMPT_CATEGORIES:
            raise PromptFormatError(f"Prompt category 无效：{source}")
        content = value["content"]
        if not isinstance(content, dict) or set(content) != CONTENT_FIELDS:
            raise PromptFormatError(f"Prompt content 字段无效：{source}")
        if (
            not isinstance(content["objective"], str)
            or not content["objective"].strip()
        ):
            raise PromptFormatError(f"Prompt objective 必须是非空字符串：{source}")
        for field in ("instructions", "constraints", "completion"):
            items = content[field]
            if not isinstance(items, list) or any(
                not isinstance(item, str) or not item.strip() for item in items
            ):
                raise PromptFormatError(f"Prompt {field} 必须是字符串数组：{source}")
        return value

    @staticmethod
    def render(prompt: dict) -> str:
        """将解析后的 Prompt 字典渲染为 Markdown 文本。"""
        content = prompt["content"]
        lines = [f"## {prompt['description']}", f"目标：{content['objective']}"]
        labels = (
            ("instructions", "指令"),
            ("constraints", "约束"),
            ("completion", "完成条件"),
        )
        for field, label in labels:
            if content[field]:
                lines.append(f"{label}：")
                lines.extend(f"- {item}" for item in content[field])
        return "\n".join(lines)

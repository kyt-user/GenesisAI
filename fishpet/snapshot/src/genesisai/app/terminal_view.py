"""GenesisAI 命令行界面的 Rich 展示层。"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, replace
import json
import re
import time

from rich import box
from rich.console import Console, Group
from rich.highlighter import JSONHighlighter
from rich.panel import Panel
from rich.table import Table
from rich.text import Text
from genesisai.app.answer_markdown import AnswerMarkdown
from genesisai.app.command_input import COMMANDS, TaskInput
from genesisai.app.run_queue import preview_tail
from genesisai.shared.messages import content_text
from genesisai.shared.usage import cache_rates, session_usage
from genesisai.app.select import is_interactive, select
from genesisai.app.terminal_text import terminal_text


@dataclass(frozen=True)
class CliSnapshot:
    """启动时可确定的会话和工作区状态。"""

    session_id: str
    model_name: str
    workspace: str
    input_roots: list[str]
    output: str
    permission_mode: str
    registered_tools: int
    enabled_tools: int | None = None
    skill_name: str | None = None
    git_state: str | None = None
    context_percent: int | None = None
    memory_status: str | None = None
    history_root: str | None = None


STATUS_STYLE = {
    "partial": ("! 部分完成", "yellow"),
    "completed": ("✓ 任务完成", "green"),
    "awaiting_input": ("？ 等待回答，可输入编号或文字", "yellow"),
    "awaiting_confirmation": ("◆ 等待确认", "yellow"),
    "running": ("● 运行中", "cyan"),
    "failed": ("× 运行失败", "red"),
    "cancelled": ("■ 已取消", "yellow"),
    "interrupted": ("! 执行中断", "red"),
    "limit_reached": ("! 达到限制", "yellow"),
    "idle": ("○ 就绪", "cyan"),
}


def _cache_usage_text(usage: dict) -> str:
    """同时展示命中与统计覆盖，避免把未上报请求当作零命中。"""
    rate, coverage = cache_rates(usage)
    if rate is not None:
        text = (f"命中 {usage['prompt_cache_hit_tokens']:,} / "
                f"{usage['cache_observed_prompt_tokens']:,}（{rate:.1%}），"
                f"未命中 {usage['prompt_cache_miss_tokens']:,}")
    elif usage.get('cache_observed_calls'):
        text = '已上报，输入为 0'
    else:
        text = '未提供可用缓存数据'
    text += f"；输入覆盖 {coverage:.1%}" if coverage is not None else '；输入覆盖未知'
    unknown = usage.get('cache_unobserved_calls', 0)
    if (coverage is not None and coverage < 1) or unknown:
        text += '（覆盖不足）'
    if unknown:
        text += f'；未上报或无效 {unknown} 次'
    return text

TOOL_LABELS = {
    'read_files': '读取文件', 'list_files': '查看目录', 'editor': '修改文件',
    'run_commands': '执行命令', 'search_codebase': '搜索代码',
    'plan': '记录任务计划', 'fetch_web_content': '查询网页',
    'use_skill': '加载 Skill', 'attempt_completion': '提交结果',
    'read_job': '读取作业结果', 'stop_job': '停止作业',
}


class CliView:
    """只渲染界面，不参与模型决策、授权或工具执行。"""

    def __init__(self, console: Console):
        self.console = console
        self._running_tools: list[str] = []
        self._streaming = False
        self._stream_chars = 0
        self._streamed_text = ''
        self._printed_stream = ''
        self._working_status = None
        self._reasoning_active = False
        self.show_thinking = False
        self._thinking_text = ''
        self._thinking_printed = 0
        self._thinking_open = False
        self._thinking_complete = False
        self._thinking_request = None
        self._steering_display = None
        self.show_details = False
        self._last_tool_result = None
        self.paste_clipboard = None
        self.attachment_summary = None
        self.remove_attachment = None

    @staticmethod
    def _value(value, pending="未启用") -> str:
        return str(value) if value not in {None, ""} else pending

    def render_help(self) -> None:
        table = Table(box=box.SIMPLE, show_header=True)
        table.add_column('分类')
        table.add_column('命令', style='cyan')
        table.add_column('操作')
        for command, description, group in COMMANDS:
            table.add_row(group, command, description)
        self.console.print(table)

    def toggle_details(self):
        self.show_details = not self.show_details
        self.console.print('工具详情已展开' if self.show_details else '工具详情已收起')
        if self.show_details and self._last_tool_result is not None:
            self.render_data('最近工具输出', self._last_tool_result)

    def _close_thinking(self):
        """结束当前显示段，保留最近一轮内容供主动查看。"""
        if self._thinking_open:
            self.console.print()
        self._thinking_open = False

    def _reset_thinking(self):
        self._close_thinking()
        self._thinking_text = ''
        self._thinking_printed = 0
        self._thinking_complete = False
        self._thinking_request = None
        self._reasoning_active = False

    def _show_thinking_delta(self):
        """只在用户展开时显示新增正文，按普通文本处理终端控制字符。"""
        if not self.show_thinking or self._thinking_printed >= len(self._thinking_text):
            return
        if not self._thinking_open:
            self.console.print(Text('思考内容 · 最近一轮（模型返回，非最终结果）', style='dim'))
            self._thinking_open = True
        self.console.print(Text(terminal_text(self._thinking_text[self._thinking_printed:])), end='', highlight=False)
        self._thinking_printed = len(self._thinking_text)

    def toggle_thinking(self):
        self.show_thinking = not self.show_thinking
        self._close_thinking()
        if not self.show_thinking:
            self.console.print('思考内容已收起，后续仅显示进度。')
            return
        self.console.print('已展开最近一轮思考；再次输入 /thinking 收起。')
        self._thinking_printed = 0
        if self._thinking_text:
            self._show_thinking_delta()
            if self._thinking_complete:
                self._close_thinking()
        else:
            message = '本轮模型未提供思考内容。' if self._thinking_complete else '当前没有可用思考内容，收到后会显示。'
            self.console.print(Text(message, style='dim'))

    def _current_thinking_request(self, value):
        identity = (value.get('model_call_id'), value.get('attempt'))
        return self._thinking_request is None or identity == self._thinking_request or not identity[0]

    def choose_command(self):
        if is_interactive(self.console):
            return self._get_input().read('选择操作 · 输入名称或中文说明搜索', default='/').strip()
        picked = select(self.console, '选择操作', [(cmd, group + ' / ' + desc) for cmd, desc, group in COMMANDS], searchable=True)
        return COMMANDS[picked][0] if picked is not None else None

    def bind_session(self, snapshot, data):
        if getattr(self, 'session_id', None) != snapshot.session_id:
            self._reset_thinking()
            self._steering_display = None
            self.show_thinking = False
            self._streaming = False
            self._streamed_text = ''
            self._printed_stream = ''
            self._stream_chars = 0
            latest = next((item for item in reversed(data.get('messages', []))
                           if item.get('role') == 'assistant'), None)
            if latest is not None:
                self._thinking_text = latest.get('reasoning') or ''
                self._thinking_complete = True
            self._input = None
            self._confirmation_seen = None
            self._last_tool_result = None
            self._running_tools.clear()
        self.session_id = snapshot.session_id
        self.snapshot, self.session_data = snapshot, data

    def _get_input(self):
        if getattr(self, '_input', None) is None:
            history = [content_text(m.get('content')) for m in getattr(self, 'session_data', {}).get('messages', [])
                       if m.get('role') == 'user' and content_text(m.get('content'))]
            self._input = TaskInput(
                history,
                paste=lambda: self.paste_clipboard() if self.paste_clipboard else None,
                attachments=lambda: self.attachment_summary() if self.attachment_summary else [],
                remove_attachment=lambda: self.remove_attachment() if self.remove_attachment else None,
            )
        return self._input

    def request_consent(self, purpose, title):
        if is_interactive(self.console):
            index = select(self.console, title, [(purpose, ''), ('取消', '')], index=1)
            return 'allow' if index == 0 else ''
        return self.console.input('allow > ').strip()

    def render_model(self, snapshot: CliSnapshot) -> None:
        body = Text()
        body.append("模型  ", style="dim")
        body.append(snapshot.model_name, style="bold cyan")
        body.append("\n协议  ", style="dim")
        body.append("OpenAI compatible", style="white")
        self.console.print(Panel(body, title="模型", title_align="left", border_style="cyan"))

    def render_model_settings(self, settings, *, path: str | None = None) -> None:
        """展示 CLI 当前生效的提供商、模型、密钥与写入位置。"""
        from genesisai.model.providers.catalog import get_provider, effective_base_url
        from genesisai.model.capabilities import image_capability
        from genesisai.model.settings import settings_path
        from genesisai.model.credentials import environment_key, resolve_api_key

        provider = get_provider(settings.provider)
        label = provider.label if provider else settings.provider
        body = Text()
        body.append("提供商  ", style="dim")
        body.append(label, style="bold cyan")
        body.append("\n模型    ", style="dim")
        body.append(settings.model, style="bold white")
        endpoint = effective_base_url(provider, settings.base_url) if provider else settings.base_url
        body.append("\n接口    ", style="dim")
        body.append(endpoint or "默认", style="white")
        capability = image_capability(settings.provider, settings.model, endpoint)
        body.append("\n图片    ", style="dim")
        body.append(capability.reason, style="white")
        if capability.source:
            body.append(f" · {capability.source}", style="dim")
        body.append("\n密钥    ", style="dim")
        effective = resolve_api_key(settings.provider, settings.api_key)
        body.append(replace(settings, api_key=effective).masked_key(), style="green")
        body.append("\n密钥来源 ", style="dim")
        body.append("环境变量 / .env" if environment_key(settings.provider) else "终端配置", style="white")
        body.append("\n配置    ", style="dim")
        body.append(str(path or settings_path()), style="dim")
        self.console.print(Panel(body, title="模型配置", title_align="left", border_style="green"))

    def render_permissions(self, mode: str) -> None:
        auto = mode == 'auto'
        table = Table.grid(padding=(0, 2))
        table.add_column(style="dim")
        table.add_column()
        table.add_row("当前模式", "自动审批" if auto else "用户审批")
        table.add_row("本地只读", "直接执行")
        table.add_row("写入、公开网络、命令、MCP", "自动执行" if auto else "逐次确认")
        table.add_row("内置文件工具", "可访问工作区外的宿主文件" if auto else "限已授权路径")
        footer = Text("\n/permissions user    /permissions auto", style="dim")
        self.console.print(Panel(Group(table, footer), title="权限", title_align="left", border_style="yellow"))

    def render_tools(self, snapshot: dict[str, list[dict]]) -> None:
        table = Table.grid(padding=(0, 2))
        table.add_column(style="bold", no_wrap=True)
        table.add_column(style="white")
        styles = {"builtin": "bright_green", "external": "cyan"}
        labels = {"builtin": "内置", "external": "外挂"}
        total = 0
        for group in ("builtin", "external"):
            entries = snapshot.get(group, [])
            total += len(entries)
            if entries:
                value = ", ".join(
                    item["name"] + (f"（{item['reason']}）" if item.get("reason") else "")
                    for item in entries
                )
            else:
                value = "—"
            table.add_row(Text(labels[group], style=styles[group]), value)
        footer = Text("\n模型按任务选用工具，需要其他能力时可通过 discover_tools 查找。", style="dim")
        self.console.print(Panel(Group(table, footer), title=f"Tools · {total}", title_align="left", border_style="cyan"))

    def render_changes(self, changes: list[dict], run_id: str | None) -> None:
        current = [item for item in changes if not run_id or item.get("run_id") == run_id]
        if not current:
            self.console.print(Panel("当前运行还没有文件变更。", title="Diff", border_style="cyan"))
            return
        table = Table(show_header=True, header_style="bold cyan", box=box.SIMPLE)
        table.add_column("操作")
        table.add_column("文件")
        table.add_column("变更")
        for item in current:
            before = (item.get("before_sha256") or "-")[:10]
            after = (item.get("after_sha256") or "-")[:10]
            target = item.get("destination") or item.get("path", "")
            table.add_row(str(item.get("operation")), str(target), f"{before} → {after}")
        self.console.print(Panel(table, title=f"Diff · {len(current)} 项", border_style="cyan"))

    def render_status(self, data: dict, snapshot: CliSnapshot) -> None:
        label, style = STATUS_STYLE.get(data.get("status"), (str(data.get("status", "unknown")), "white"))
        usage = data.get("usage") or {}
        table = Table.grid(padding=(0, 2))
        table.add_column(style="dim", no_wrap=True)
        table.add_column(style="white")
        table.add_row("状态", Text(label, style=f"bold {style}"))
        table.add_row("会话", data.get("id") or snapshot.session_id)
        table.add_row("运行", data.get("run_id") or "—")
        table.add_row("模型", snapshot.model_name)
        table.add_row('工作区', snapshot.workspace)
        table.add_row('授权输入', '、'.join(snapshot.input_roots))
        table.add_row('输出目录', snapshot.output)
        table.add_row('历史目录', snapshot.history_root or '—')
        table.add_row("权限", "自动审批" if snapshot.permission_mode == "auto" else "用户审批")
        table.add_row("轮次", str(data.get("rounds", 0)))
        table.add_row("工具", str(data.get("tool_count", 0)))
        table.add_row("Token", str(usage.get("total_tokens", "未知")))
        runtime = data.get("run_runtime") or {}

        now = runtime.get('confirmation_paused_at') or time.time()
        table.add_row('剩余执行时间', f"{max(0, data.get('deadline', 0) - now):.0f} 秒")
        table.add_row("Profile", str(runtime.get("profile", "—")))
        table.add_row("阶段", str(runtime.get("phase", "—")))
        table.add_row('任务时限', f"{runtime.get('execution_seconds_limit', '—')} 秒")
        timeouts = runtime.get('request_timeouts', {})
        for key, label in [('connect', '请求连接时限'), ('first_token', '首个有效输出时限'),
                           ('idle', '请求空闲时限'), ('total', '请求总时限')]:
            value = timeouts.get(key)
            table.add_row(label, '不限' if key == 'total' and value is None else f"{value if value is not None else '—'} 秒")
        table.add_row("停止原因", str(runtime.get("stop_reason") or "—"))
        table.add_row("Skill", self._value(snapshot.skill_name))
        table.add_row("Git", self._value(snapshot.git_state))
        self.console.print(Panel(table, title="状态", title_align="left", border_style=style, box=box.ROUNDED))

    def render_budget(self, data: dict) -> None:
        runtime = data.get("run_runtime") or {}
        budget = runtime.get("budget") or {}
        usage = runtime.get("usage") or {}
        table = Table.grid(padding=(0, 2))
        table.add_column(style="dim", no_wrap=True)
        table.add_column(style="white")
        table.add_row("Profile", str(runtime.get("profile", "—")))
        table.add_row("阶段", str(runtime.get("phase", "—")))
        for key in ("model_calls", "search_queries", "search_fetches"):
            label = {"model_calls": "模型调用", "search_queries": "网络检索", "search_fetches": "网页抓取"}[key]
            used = usage.get(key, 0)
            table.add_row(label, f"{used} / {budget.get(key, '—')}（余 {max(0, budget.get(key, 0) - used) if isinstance(budget.get(key), int) else '—'}）")
        table.add_row("累计 Token（用量）", str(usage.get('total_tokens', 0)))
        table.add_row('当前任务输入缓存', _cache_usage_text(data.get('usage') or {}))
        table.add_row('会话输入缓存', _cache_usage_text(session_usage(data)))
        if runtime.get('summary_usage'):
            table.add_row('其中摘要输入缓存', _cache_usage_text(runtime['summary_usage']))
        table.add_row("工具调用硬上限", f"{data.get('tool_count', 0)} / {(data.get('limits') or {}).get('tools', '—')}")
        meter = runtime.get('request_budget') or {}
        table.add_row('模型请求（含重试与摘要）', f"{meter.get('requests', 0)} / {(data.get('limits') or {}).get('rounds', '—')}")
        table.add_row('已结算或保守预留 Token', f"{meter.get('charged_tokens', 0):,} / {(data.get('limits') or {}).get('total_tokens', '—')}")
        table.add_row('用量未返回的请求', str(meter.get('unknown_usage_calls', 0)))
        table.add_row("进度检查点", str((runtime.get('progress_checkpoint') or {}).get('round', '—')))
        if runtime.get('capability_blocks'):
            table.add_row("局部能力限制", self._value(str(runtime['capability_blocks'])))
        context = runtime.get('context_report') or {}
        table.add_row('上下文窗口', str(context.get('context_window', 400000)))
        table.add_row("当前请求（估算 Token）", f"{context.get('tokens_after', '—')} / {context.get('input_limit', '—')}")
        table.add_row('图片（数量 / 估算 Token / 字节）', f"{context.get('image_count', 0)} / {context.get('image_tokens', 0)} / {context.get('image_bytes', 0)}")
        table.add_row("候选 / Evidence", f"{runtime.get('candidate_count', 0)} / {len(runtime.get('evidence_refs', []))}")
        table.add_row("停止原因", str(runtime.get("stop_reason") or "—"))
        self.console.print(Panel(table, title="预算", title_align="left", border_style="cyan", box=box.ROUNDED))

    def render_trace(self, store) -> None:
        path = store.root / "traces" / f"{store.id}.jsonl"
        if not path.is_file():
            self.console.print(Panel("当前会话还没有 Trace。", title="Trace", border_style="cyan"))
            return
        lines = path.read_text(encoding="utf-8").splitlines()[-20:]
        entries = []
        for line in lines:
            try:
                value = json.loads(line)
                entries.append({key: value[key] for key in (
                    "event", "run_id", "model_call_id", "tool_call_id", "tool", "profile",
                    "phase", "status", "code", "finish_reason", "stop_reason", "elapsed_ms",
                    "diagnostic", "kind_name", "attempt", "attempts", "action",
                    "tools", "retry_count", "delay_seconds",
                ) if key in value})
            except ValueError:
                continue
        self.render_data("Trace · 脱敏", entries)

    def render_home(self, workspace, recent):
        self.console.print(Text('GenesisAI', style='bold'))
        self.console.print(Text(f'工作区  {workspace}'))
        if recent:
            self.console.print('最近对话')
            for _, title, detail in recent:
                self.console.print(Text(f'  {title}  {detail.split(" · ")[0]}'))
            self.console.print('↑ 选择最近对话 · /sessions 浏览全部')
        self.console.print('直接输入开始新对话，输入 / 查看操作。')
        self.console.print(Text('/auth 切换模型提供商 · /model 切换模型', style='cyan'))

    def render_history(self, data, *, recent_turns=None):
        # Some answers (errors, cancellation, and attempt_completion) only exist in the run outcome.
        turns = []
        for message in data.get('messages', []):
            content = content_text(message.get('content'), images=True)
            if message['role'] == 'user':
                turns.append([content or '', None])
            elif turns and message['role'] == 'assistant' and not message.get('tool_calls') and content:
                turns[-1][1] = content.removeprefix('[[PARTIAL]]').lstrip()
        outcomes = [*data.get('history', []), data]
        if len(outcomes) == len(turns):
            for turn, outcome in zip(turns, outcomes):
                if outcome.get('answer'):
                    turn[1] = outcome['answer']
        if recent_turns and len(turns) > recent_turns:
            self.console.print(f'还有 {len(turns) - recent_turns} 轮更早对话，输入 /history 查看。')
            turns = turns[-recent_turns:]
        for question, answer in turns:
            self.console.print(Text('你', style='bold cyan'))
            self.console.print(Text(terminal_text(question)))
            if answer:
                self.console.print(Text('GenesisAI', style='bold cyan'))
                self._print_answer(answer)

    def render_opened(self, store):
        self.console.print(Text(f'已打开历史会话 · {store.id} · {store.workspace}', style='bold'))
        self.render_history(store.snapshot(), recent_turns=3)
        self.console.print(Text('/auth 切换模型提供商 · /model 切换模型', style='cyan'))
        if store.record.status == 'awaiting_confirmation' and store.record.pending:
            call = store.record.pending[0]
            self.render_confirmation(call['name'], store.record.calls[call['id']].get('preview') or {})
        elif store.record.status == 'awaiting_input':
            self.console.print(Text(terminal_text(store.record.answer)))
            self.console.print('输入选项编号或文字继续当前任务，也可以 /cancel。')
        elif store.record.status == 'interrupted':
            self.console.print('上次运行已中断。输入 /resume 继续，或 /cancel 取消。')

    def render_data(self, title: str, value) -> None:
        serialized = terminal_text(json.dumps(value, ensure_ascii=False, indent=2))
        self.console.print(Panel(JSONHighlighter()(Text(serialized)), title=title, title_align="left", border_style="cyan"))

    def render_logs(self, path: str) -> None:
        self.console.print(Text('完整输入输出日志（JSONL）', style='bold cyan'))
        self.console.print(Text(path, overflow='fold'))
        self.console.print(Text('每行一个事件；正文不截断，认证信息脱敏。', style='dim'))

    def render_image_receipt(self, count: int, *, queued=False) -> None:
        labels = ' '.join(f'[Image #{number}]' for number in range(1, count + 1))
        self.console.print(Text(f"{'已排队' if queued else '已提交'} {labels}"), highlight=False)

    def render_progress(self, kind: str, value: dict) -> None:
        if self._steering_display is not None:
            if kind in {'reasoning_token', 'model_response', 'stream_token', 'assistant_progress'}:
                return
            if kind == 'model':
                if self._steering_display == 'received':
                    return
                self._steering_display = None
        if kind == 'steering':
            if value.get('status') in {'received', 'applied'}:
                self._steering_display = value['status']
                self._reset_thinking()
                if self._streaming:
                    self._end_stream()
                self._printed_stream = ''
            labels = {
                'received': '✓ 补充已收到，等待当前操作到达安全边界；尚未应用。',
                'applied': '✓ 补充已加入当前任务，正在重新判断下一步。',
                'requested': '● 正在处理任务补充。',
            }
            if value.get('status') in labels:
                self._progress_notice(labels[value['status']])
            return
        if kind == 'image_submitted':
            self.render_image_receipt(value['count'])
            return
        if kind == 'assistant_progress':
            text = value.get('text') or ''
            already_printed = self._streaming and not self.console.is_terminal and self._streamed_text == text
            if self._streaming:
                self._end_stream()
            self._printed_stream = ''
            self._close_thinking()
            if text:
                label = '以上为过程说明，任务仍在进行。' if already_printed else '过程说明 · 进行中，尚未最终验收'
                self.console.print(Text(label, style='cyan'))
                if not already_printed:
                    self._print_answer(text)
            return
        if kind == 'model_response':
            if not self._current_thinking_request(value):
                return
            reasoning = value.get('reasoning')
            if isinstance(reasoning, str):
                if not reasoning.startswith(self._thinking_text):
                    self._close_thinking()
                    self._thinking_printed = 0
                self._thinking_text = reasoning
            self._thinking_complete = True
            self._show_thinking_delta()
            self._close_thinking()
            self._reasoning_active = False
            return
        if kind == 'answer_validation':
            if value.get('status') == 'started':
                self._progress_notice('⟳ 正在核对结果与完成条件…')
            return
        if kind == 'context_summary':
            messages = {
                'started': '⟳ 正在整理上下文，保留任务与执行记录…',
                'completed': '✓ 上下文整理完成，继续任务。',
                'failed': '! 模型摘要未采用，正在按现有规则保留必要记录。',
            }
            if value.get('status') in messages:
                self._progress_notice(messages[value['status']], style='yellow' if value['status'] == 'failed' else 'cyan')
            return
        if kind == 'command_output':
            self.console.print(Text(terminal_text(value['text'])), end='')
            return
        if kind == 'recovery':
            action = value.get('action')
            attempt = value.get('attempt', 1)
            labels = {
                'retry': ('↻ 正在纠正', 'yellow'),
                'tools_loaded': ('✓ 已加载所需工具', 'cyan'),
                'stop': ('! 已停止自动纠正', 'yellow'),
            }
            label, style = labels.get(action, ('↻ 正在纠正', 'yellow'))
            detail = f' · 第 {attempt} 次'
            if value.get('tools'):
                detail += ' · ' + '、'.join(value['tools'])
            if value.get('message'):
                detail += '：' + value['message']
            self._progress_notice(label + detail, style=style)
            return
        if kind == 'provider_retry':
            reasons = {
                'APIConnectionError': '模型服务连接失败',
                'APITimeoutError': '模型服务响应超时',
                'RequestTimeout': '模型服务响应超时',
                'RateLimitError': '模型服务限流',
                'InternalServerError': '模型服务暂时出错',
            }
            reason = reasons.get(value.get('code'), '模型请求暂时失败')
            delay = value.get('delay_seconds', 0)
            self._progress_notice(
                f"↻ {reason}，{delay:g} 秒后第 {value.get('attempt', 1)} 次重试。",
                style='yellow',
            )
            return
        if kind == "reasoning_token":
            if not self._current_thinking_request(value):
                return
            if not self._reasoning_active:
                self._reasoning_active = True
                self.console.print(Text("💭 正在规划… /thinking 可展开最近一轮思考", style="dim"))
            self._thinking_text += value.get('text') or ''
            self._show_thinking_delta()
            return
        if kind == "stream_token":
            if self._working_status is not None and not self.console.is_terminal:
                self._working_status.stop()
                self._working_status = None
            # 如果需要，退出推理模式。
            if self._reasoning_active:
                self._reasoning_active = False
                self._close_thinking()
            if not self._streaming:
                self._printed_stream = ''
            self._streaming = True
            text = value.get("text", "")
            self._stream_chars += len(text)
            self._streamed_text += text
            if self.console.is_terminal:
                if self._working_status is not None:
                    self._working_status.update(Text(terminal_text(preview_tail(self._streamed_text))))
            else:
                # Redirected output is append-only; preserve the Markdown source as it arrives.
                self.console.print(Text(terminal_text(text)), end="", highlight=False)
            return
        if kind == "model":
            if self._streaming:
                self._end_stream()
            self._printed_stream = ''
            self._reset_thinking()
            self._thinking_request = (value.get('model_call_id'), value.get('attempt'))
            if value.get("retry"):
                self.console.print("响应中断，正在重试…", style="dim")
            # 重置新一轮的推理状态。
            self._reasoning_active = False
            if self._working_status is not None:
                self._working_status.update('正在分析任务 · Ctrl+C 停止')
            return
        if kind == "task_budget":
            if not value.get('allowed'):
                self._progress_notice('剩余任务预算不足，保存进度后停止', style='yellow')
            return
        if kind == "job_wait":
            text = '等待作业完成 · 不调用模型' if value.get('status') == 'waiting' else '正在收取作业结果'
            if self._working_status is not None:
                self._working_status.update(text + ' · Ctrl+C 停止')
            else:
                self._progress_notice(text, style='dim')
            return
        if kind == "tool_start":
            if self._streaming:
                self._end_stream()
            self._close_thinking()
            name = value["name"]
            self._running_tools.append(name)
            label = TOOL_LABELS.get(name, name)
            if self._working_status is not None:
                self._working_status.update(f'{label} · Ctrl+C 停止')
            else:
                self.console.print(Text('● ' + terminal_text(label) + ' · 运行中'))
            return
        if kind == "tool_result":
            self._last_tool_result = value
            name = self._running_tools.pop(0) if self._running_tools else "tool"
            label = TOOL_LABELS.get(name, name)
            data = value.get('data') or {}
            target = data.get('path') or data.get('cwd') or ''
            if not target and isinstance(data.get('files'), list):
                target = '、'.join(str(item.get('path', '')) for item in data['files'][:3] if isinstance(item, dict))
            if not value.get("ok"):
                message = (value.get("error") or {}).get("message", "未知错误")
                code = (value.get("error") or {}).get("code")
                if code == 'superseded_by_steering' and value['error'].get('execution_state') == 'not_started':
                    if name == 'tool':
                        label = '未开始的工具'
                    self._progress_notice('■ ' + label + ' · 已撤回（未执行）', style='dim')
                else:
                    detail = f"[{code}] {message}" if code else message
                    self.console.print(Text.assemble(("× ", "red"), (terminal_text(label) + '失败 ', ''), (terminal_text(detail), '')))
                    self.console.print('使用 /logs 查看完整输入输出。', style='dim')
            else:
                # 工具返回成功只表示拿到了结果，异步作业仍须按自身状态展示。
                status = data.get('status')
                detail = f' · {target}' if target else ''
                exit_code = data.get('exit_code')
                # 能力测试与作业收取也可能通过报告或观察值表达业务失败。
                body = data.get('result') if isinstance(data.get('result'), dict) else data
                report = data.get('report')
                body_report = body.get('report')
                verification_failed = (
                    data.get('passed') is False
                    or body.get('passed') is False
                    or (isinstance(report, dict) and report.get('passed') is False)
                    or (isinstance(body_report, dict) and body_report.get('passed') is False)
                    or any(item.get('kind') == 'verification' and item.get('passed') is False
                           for item in value.get('observations') or [])
                )
                active_labels = {'queued': '已提交', 'running': '运行中', 'stopping': '正在停止'}
                failed_labels = {
                    'failed': '作业失败', 'timed_out': '作业超时',
                    'resource_exhausted': '作业资源不足',
                }
                if status in active_labels:
                    self._progress_notice('● ' + label + ' · ' + active_labels[status] + detail)
                elif status in {'unknown', 'unknown_execution'}:
                    self._progress_notice(
                        '! ' + label + ' · 结果未知' + detail + '；请核对实际结果，勿重复执行。',
                        style='yellow',
                    )
                elif status in {'stopped', 'cancelled'}:
                    self._progress_notice('■ ' + label + ' · 已停止' + detail, style='yellow')
                elif (status in failed_labels or verification_failed or data.get('operation_error') or body.get('operation_error')
                      or (type(exit_code) is int and exit_code != 0)):
                    outcome = failed_labels.get(status, '验证未通过' if verification_failed else '执行失败')
                    if exit_code is not None:
                        detail += f' · 退出码 {exit_code}'
                    self._progress_notice('× ' + label + ' · ' + outcome + detail, style='red')
                    self.console.print('使用 /logs 查看完整输入输出。', style='dim')
                else:
                    if exit_code is not None:
                        detail += f' · 退出码 {exit_code}'
                    facts = self._tool_result_facts(name, value)
                    if facts:
                        detail += ' · ' + '；'.join(facts)
                    self.console.print(Text.assemble(('✓ ', 'green'), (terminal_text(label + '完成' + detail), '')))
            if self.show_details:
                self.render_data('工具输出', value)
            return
        if kind == "verification_start":
            self.console.print(f"[yellow]⟳[/yellow] [dim]自动验证 · 第 {value.get('round', 1)} 轮[/dim]")
            return

    def _progress_notice(self, message: str, *, style='cyan') -> None:
        """只展示已选出的进度字段，避免回显调用参数或解释终端标记。"""
        if self._streaming:
            self._end_stream()
        self._close_thinking()
        text = Text(' '.join(terminal_text(message).split()), style=style)
        if self._working_status is not None:
            self._working_status.update(text)
        self.console.print(text)

    @staticmethod
    def _tool_result_facts(name, value):
        """从返回的结构化事实给出简短结果，不拼接命令正文或自由文本。"""
        data = value.get('data') or {}
        body = data.get('result') if isinstance(data.get('result'), dict) else data
        facts = []
        matches, files = body.get('matches'), body.get('files')
        summary = body.get('summary')
        indexed = summary.get('files_indexed') if isinstance(summary, dict) else None
        if isinstance(matches, list):
            facts.append(f'返回 {len(matches)} 条匹配')
        elif type(indexed) is int and indexed >= 0:
            facts.append(f'索引 {indexed} 个文件')
        elif isinstance(files, list):
            verb = {'read_files': '读取', 'list_files': '列出'}.get(name, '返回')
            facts.append(f'{verb} {len(files)} 个文件')
        report = body.get('report')
        if (data.get('passed') is True or body.get('passed') is True
                or (isinstance(report, dict) and report.get('passed') is True)
                or any(item.get('kind') == 'verification' and item.get('passed') is True
                       for item in value.get('observations') or [])):
            facts.append('验证通过')
        if (body.get('truncated') is True or body.get('scan_truncated') is True
                or body.get('next_offset') is not None or body.get('next_cursor') is not None):
            facts.append('结果有省略或分页，可继续读取')
        return facts

    def _end_stream(self):
        if not self.console.is_terminal:
            self._printed_stream = self._streamed_text
            self.console.print()
        self._streaming = False
        self._stream_chars = 0
        self._streamed_text = ''

    def _print_answer(self, answer, evidence=None):
        def readable_source(match):
            ref = match.group(1)
            item = evidence.get(ref)
            if not item:
                return match.group(0)
            title = str(item.get('title') or '来源').replace('[', '').replace(']', '').replace('\n', ' ')
            url = str(item.get('canonical_url') or '').replace('(', '%28').replace(')', '%29')
            return f'[{title}]({url})' if url else title
        if evidence:
            answer = re.sub(r'\[?(src_[0-9a-f]{16})\]?', readable_source, answer)
        hyperlinks = self.console.is_terminal and not self.console.legacy_windows
        self.console.print(AnswerMarkdown(answer, hyperlinks=hyperlinks))

    def render_result(self, result: dict, data: dict) -> None:
        self._steering_display = None
        self._close_thinking()
        self._running_tools.clear()
        answer = result.get('answer') or '(无内容)'
        printed = self._streamed_text if self._streaming else self._printed_stream
        already_printed = not self.console.is_terminal and printed == answer
        if self._streaming:
            self._end_stream()
        status = result.get('status', 'failed')
        label, style = STATUS_STYLE.get(status, (status, 'white'))
        self.console.print(Text(label, style=style))
        if not already_printed:
            evidence = {item['source_ref']: item for item in (data.get('run_runtime') or {}).get('evidence', {}).values()}
            self._print_answer(answer, evidence)
        self._printed_stream = ''
        footer = Text()
        footer.append(f"轮次 {data.get('rounds', 0)}", style="dim")
        footer.append(f"   工具 {data.get('tool_count', 0)}", style="dim")
        total_tokens = (data.get("usage") or {}).get("total_tokens")
        if total_tokens is not None:
            footer.append(f"   Token {total_tokens}", style="dim")
        self.console.print(footer)

    def render_confirmation(self, tool_name: str, preview: dict) -> None:
        body = Text()
        body.append("工具    ", style="dim")
        body.append(terminal_text(tool_name), style="bold yellow")
        body.append("\n目标    ", style="dim")
        target = preview.get("target") or (f"{len(preview['files'])} 个文件" if preview.get("files") else "未知")
        body.append(terminal_text(target), style="white")
        if preview.get("background"):
            body.append(f"\n后台作业 · 最长 {preview['timeout_seconds']} 秒", style="yellow")
        args = preview.get("args") or {}
        operation = preview.get("operation")
        if operation:
            body.append("\n操作    " + terminal_text(operation))
        if tool_name == "editor" and operation == "create":
            content = str(args.get("content", ""))
            body.append(f"\n内容    {len(content)} 字符", style="dim")
            if content:
                body.append('\n\n' + terminal_text(content[:800]))
                if len(content) > 800:
                    body.append('\n…预览已截断', style='dim')
        elif operation in {'patch', 'replace'}:
            for change in preview.get('files', [preview]):
                body.append('\n\n' + terminal_text(change.get('diff', '')))
                if change.get('diff_truncated'):
                    body.append('\n…预览已截断', style='dim')
        elif args.get('source'):
            body.append('\n来源  ' + terminal_text(args['source']))
        elif args and not preview.get('command') and tool_name != 'fetch_web_content':
            details = json.dumps(args, ensure_ascii=False)
            body.append('\n参数    ' + terminal_text(details[:1200]))
            if len(details) > 1200:
                body.append('\n…预览已截断', style='dim')
        if tool_name.startswith('mcp_'):
            body.append('\n发送参数    ' + terminal_text(json.dumps(args, ensure_ascii=False)))
        if not is_interactive(self.console):
            body.append("\n\n/approve  /reject  /cancel  /exit", style="cyan")
        body.append("\n仅本次操作 · 参数已冻结", style="dim")
        if preview.get('command'):
            body.append('\n执行命令  ' + terminal_text(json.dumps(preview['command'], ensure_ascii=False)))
        self.console.print(
            Panel(body, title="◆ 操作确认", title_align="left", border_style="yellow", box=box.ROUNDED)
        )

    def render_error(self, message: str, *, title="错误") -> None:
        self.console.print(Text.assemble(('× ' + title + '\n', 'red bold'), (message, '')))

    def render_goodbye(self) -> None:
        self.console.print('再见。', style='bright_green')

    def prompt_running(self, runs, render):
        raw, self.draft = self._get_input().read_running(runs, render, self.draft)
        return raw

    def prepare_run(self, snapshot, data):
        self.bind_session(snapshot, data)
        self._reset_thinking()
        self._steering_display = None
        self._running_tools.clear()
        self._printed_stream = ''
        # 会话仍空闲时准备输入历史，避免工作线程运行时读取可变消息。
        if is_interactive(self.console):
            self._get_input()

    def prompt(self) -> str:
        data = getattr(self, 'session_data', {})
        if is_interactive(self.console):
            pending = data.get('pending') or []
            if data.get('status') == 'awaiting_confirmation' and pending:
                call_id = pending[0]['id']
                if getattr(self, '_confirmation_seen', None) != call_id:
                    self._confirmation_seen = call_id
                    options = [('允许本次操作', ''), ('拒绝本次操作', ''), ('取消任务', ''), ('保存并退出', '')]
                    picked = select(self.console, '选择如何处理', options, index=1)
                    if picked is not None:
                        self.last_input_raw = ['/approve', '/reject', '/cancel', '/exit'][picked]
                        return self.last_input_raw
            snapshot = getattr(self, 'snapshot', None)
            status = snapshot.model_name if snapshot else 'GenesisAI'
            context = (data.get('run_runtime') or {}).get('context_report') or {}
            if context.get('input_limit'):
                status += f" · 上下文约 {context.get('tokens_after', 0) / context['input_limit']:.0%}"
            self.console.rule(style='dim')
            self.last_input_raw = self._get_input().read(status, default=getattr(self, 'draft', ''),
                recent=bool(getattr(self, 'recent', [])),
                steering=data.get('status') in {'running', 'awaiting_input', 'awaiting_confirmation', 'interrupted'})
            self.draft = ''
        else:
            if getattr(self, 'draft', ''):
                self.console.print(Text('草稿（回车重试）：' + self.draft))
            self.last_input_raw = self.console.input('\n> ') or getattr(self, 'draft', '')
            self.draft = ''
        return self.last_input_raw.strip()

    @contextmanager
    def working(self, message="GenesisAI 正在处理..."):
        status = self.console.status(Text(message + ' · Ctrl+C 停止'), spinner="dots")
        self._working_status = status
        status.start()
        try:
            yield
        finally:
            if self._working_status is not None:
                status.stop()
            self._working_status = None

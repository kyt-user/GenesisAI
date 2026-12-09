"""终端输入与共用命令目录。"""
import asyncio
from collections import deque
from prompt_toolkit import PromptSession
from prompt_toolkit.application import run_in_terminal
from prompt_toolkit.completion import Completer, Completion
from prompt_toolkit.filters import Condition
from prompt_toolkit.history import InMemoryHistory
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.styles import Style
from rich.cells import chop_cells

from genesisai.app.run_queue import PREVIEW_ROWS
from genesisai.app.terminal_text import terminal_text
from genesisai.app.job_input_commands import is_job_input
from genesisai.shared.messages import ImageAttachment


COMMANDS = [
    ('/sessions', '继续历史会话', '会话'),
    ('/new', '返回工作区首页', '会话'),
    ('/pet', '显示或关闭蓝色大肥鱼桌宠', '会话'),
    ('/workspace', '查看或切换工作区', '项目'),
    ('/auth', '切换模型提供商和配置密钥', '模型与权限'),
    ('/model', '切换当前提供商的模型', '模型与权限'),
    ('/permissions', '查看操作权限', '模型与权限'),
    ('/authorize', '创建会话或任务范围授权：JSON 指定工具、路径、域名与环境映射', '模型与权限'),
    ('/authorizations', '查看当前会话的范围授权与撤销状态', '模型与权限'),
    ('/revoke', '按授权 id 撤销并停止其排队或运行作业', '模型与权限'),
    ('/constraints', '查看或明确修改当前任务的只读/禁网约束', '模型与权限'),
    ('/compact', '压缩当前上下文', '会话'),
    ('/help', '查看全部操作', '帮助'),
    ('/status', '查看会话、工作区和运行状态', '诊断'),
    ('/budget', '查看时限和上下文用量', '诊断'),
    ('/history', '查看当前对话历史', '会话'),
    ('/logs', '查看完整日志路径', '诊断'),
    ('/trace', '查看执行摘要', '诊断'),
    ('/details', '展开或收起工具输出', '诊断'),
    ('/thinking', '展开或收起最近一轮模型思考', '诊断'),
    ('/diff', '查看本轮文件变更', '项目'),
    ('/project', '查看项目任务记录', '项目'),
    ('/project rebuild', '重建项目结构索引', '项目'),
    ('/memory', '查看知识库；支持 search/read/write/delete/export/rebuild/diagnostic/backup', '项目'),
    ('/tools', '查看可用工具', '项目'),
    ('/pdf-unlock', '以隐藏密码输入将加密 PDF 解锁至新文件', '文档'),
    ('/capabilities', '管理内置与外挂能力、草稿及测试报告', '能力'),
    ('/create_tool', '让 Agent 创建并测试外挂 Tool', '能力'),
    ('/create_skill', '让 Agent 创建并测试外挂 Skill', '能力'),
    ('/create_mcp', '让 Agent 创建或连接 MCP 并测试', '能力'),
    ('/skills', '列出可加载的 Skill', '项目'),
    ('/workflow', '列出工作区工作流', '项目'),
    ('/permissions user', '用户审批，范围授权内执行，范围外逐次确认', '模型与权限'),
    ('/permissions auto', '自动审批，允许读写宿主文件', '模型与权限'),
    ('/answer', '回答当前问题，可输入选项编号或自由文本', '运行'),
    ('/steer', '补充当前任务；不带内容时插入最新排队消息', '运行'),
    ('/approve', '允许当前操作一次', '运行'),
    ('/reject', '拒绝当前操作', '运行'),
    ('/resume', '继续中断的运行', '运行'),
    ('/cancel', '取消当前任务', '运行'),
    ('/job-input', '向交互作业发送 JSON 输入、关闭管道或调整终端；输入内容不记日志和历史', '运行'),
    ('/queue', '查看排队消息', '运行'),
    ('/queue resume', '继续已暂停的消息队列', '运行'),
    ('/queue clear', '移除尚未开始的排队消息', '运行'),
    ('/exit', '保存会话并退出', '会话'),
    ('/attach', '添加本地图片附件：/attach 路径', '图片'),
    ('/attachments', '查看待发送图片', '图片'),
    ('/attachments clear', '移除待发图片，保留原文件', '图片'),
    ('/send', '发送已附加图片，可不带文字', '图片'),
]


class CommandCompleter(Completer):
    def get_completions(self, document, complete_event):
        text = document.text_before_cursor
        if not text.startswith('/') or '\n' in text or document.text_after_cursor:
            return
        query = text[1:].casefold()
        for command, description, group in COMMANDS:
            if query in f'{command[1:]} {description} {group}'.casefold():
                yield Completion(command, start_position=-len(text),
                                 display_meta=f'{group} · {description}')


def input_bindings(palette=False, recent=False, *, steering=False, paste=None, has_attachments=None,
                   remove_attachment=None, clear_attachments=None):
    bindings = KeyBindings()

    def submit_steering(event):
        event.app.exit(result='/steer ' + event.current_buffer.text)

    if steering:
        # CSI-u 与 modifyOtherKeys 的 Ctrl+Enter 分开识别；普通 Enter 仍走原提交路径。
        bindings.add('escape', '[', '1', '3', ';', '5', 'u')(submit_steering)
        bindings.add('c-s')(submit_steering)

    if paste is not None:
        @bindings.add('c-v')
        @bindings.add('escape', 'v')
        def paste_clipboard(event):
            paste(event)

    if recent:
        from prompt_toolkit.application.current import get_app

        @bindings.add('up', filter=Condition(lambda: not get_app().current_buffer.text
                                            and not (has_attachments and has_attachments())))
        def select_recent(event):
            event.app.exit(result='/recent')

    if remove_attachment is not None:
        from prompt_toolkit.application.current import get_app

        @bindings.add('backspace', filter=Condition(
            lambda: get_app().current_buffer.cursor_position == 0
            and get_app().current_buffer.selection_state is None
            and bool(has_attachments and has_attachments())))
        def remove_image(event):
            remove_attachment()
            event.app.invalidate()

    @bindings.add('enter')
    def submit(event):
        if steering and event.key_sequence[-1].data == '\x1b[27;5;13~':
            submit_steering(event)
            return
        buffer = event.current_buffer
        if buffer.complete_state:
            completion = buffer.complete_state.current_completion
            if completion is None and buffer.complete_state.completions:
                completion = buffer.complete_state.completions[0]
            if completion is not None:
                buffer.apply_completion(completion)
        if not buffer.text.strip() and has_attachments is not None and has_attachments():
            event.app.exit(result='/send')
            return
        buffer.validate_and_handle()

    @bindings.add('escape', 'enter')
    @bindings.add('c-j')
    def newline(event):
        event.current_buffer.insert_text('\n')

    @bindings.add('tab')
    def complete(event):
        buffer = event.current_buffer
        if buffer.complete_state:
            selected = buffer.complete_state.current_completion or buffer.complete_state.completions[0]
            buffer.apply_completion(selected)
        else:
            buffer.start_completion(select_first=True)

    @bindings.add('escape')
    def dismiss(event):
        if palette:
            event.app.exit(result='')
        else:
            event.current_buffer.cancel_completion()

    @bindings.add('c-c')
    def clear_or_exit(event):
        if event.current_buffer.text or (has_attachments and has_attachments()):
            event.current_buffer.reset()
            if clear_attachments:
                clear_attachments()
            event.app.invalidate()
        else:
            event.app.exit(exception=KeyboardInterrupt())

    return bindings


class CommandHistory(InMemoryHistory):
    def __init__(self, strings=()):
        super().__init__(value for value in strings if not is_job_input(value))

    def append_string(self, string):
        if not is_job_input(string):
            super().append_string(string)


class TaskInput:
    def __init__(self, history=(), *, input=None, output=None, paste=None, attachments=None,
                 remove_attachment=None):
        self._paste = paste
        self._attachments = attachments or (lambda: [])
        self._remove_attachment = remove_attachment
        self._paste_message = ''
        self.session = PromptSession(
            history=CommandHistory(history), completer=CommandCompleter(),
            complete_while_typing=True, multiline=True,
            key_bindings=self._bindings(), reserve_space_for_menu=7,
            input=input, output=output,
            style=Style.from_dict({
                'prompt': 'ansicyan bold',
                'image-marker': 'ansicyan bold',
                'bottom-toolbar': 'noreverse',
                'completion-menu.completion.current': 'reverse bold',
            }),
            refresh_interval=.1,
        )

    def _bindings(self, **options):
        return input_bindings(**options, paste=self._paste_clipboard if self._paste else None,
                              has_attachments=lambda: bool(self._attachments()),
                              remove_attachment=self._remove_attachment,
                              clear_attachments=self._clear_attachments)

    def _clear_attachments(self):
        if self._remove_attachment:
            for _ in self._attachments():
                self._remove_attachment()
        self._paste_message = ''

    def _input_prompt(self):
        markers = ''.join(f'[Image #{index}] ' for index, _ in enumerate(self._attachments(), 1))
        return [('class:prompt', '› '), ('class:image-marker', markers)]

    def _paste_clipboard(self, event):
        try:
            content = self._paste()
            if isinstance(content, ImageAttachment):
                self._paste_message = ''
            elif isinstance(content, str) and content:
                # 与终端的 bracketed paste 一样，只编辑草稿，不执行粘贴的命令。
                event.current_buffer.insert_text(content.replace('\r\n', '\n').replace('\r', '\n'))
                self._paste_message = ''
            else:
                self._paste_message = '剪贴板中没有图片或可粘贴文字；请先复制图片或截图'
        except (ValueError, OSError, RuntimeError) as exc:
            self._paste_message = '粘贴失败：' + terminal_text(str(exc)).replace('\n', ' ')[:240]
        event.app.invalidate()

    def _toolbar(self, status, hints):
        rows = [status] if status else []
        if self._paste_message:
            rows.append(self._paste_message)
        rows.append(hints + (' · Alt+V 粘贴图片' if self._paste else ''))
        return '\n'.join(rows)

    def read_running(self, runs, render, draft):
        self._paste_message = ''
        app = self.session.app
        output = deque()

        def write_output():
            while output:
                render(*output.popleft())

        async def refresh():
            while not app.is_done:
                if not runs.events.empty():
                    previous = runs.stage, runs.preview
                    runs.drain(lambda kind, value: output.append((kind, value)), limit=128)
                    if output:
                        await run_in_terminal(write_output)
                    elif previous != (runs.stage, runs.preview):
                        app.invalidate()
                if runs.future.done():
                    if not app.is_done:
                        app.exit(result=None)
                    return
                await asyncio.sleep(.05)

        def prompt():
            width = max(1, app.output.get_size().columns - 1)
            rows = []
            for line in terminal_text(runs.preview).split('\n'):
                rows.extend(chop_cells(line.expandtabs(), width) or [''])
            rows = rows[-PREVIEW_ROWS:]
            rows.extend([''] * (PREVIEW_ROWS - len(rows)))
            return [('', '\n'.join(rows) + '\n'), *self._input_prompt()]

        app.erase_when_done = True
        try:
            result = self.session.prompt(
                prompt, default=draft, key_bindings=self._bindings(steering=True), prompt_continuation='  ',
                bottom_toolbar=lambda: self._toolbar(
                    f'{runs.stage} · 排队 {len(runs.pending)}', 'Enter 排队 · Ctrl+Enter / Ctrl+S 插入当前任务 · /cancel 取消'),
                pre_run=lambda: app.create_background_task(refresh()),
            )
        finally:
            app.erase_when_done = False
            # 写入终端历史输出尚未完成时，Enter 或 Ctrl+C 也可能先关闭输入提示。
            write_output()
        return result, self.session.default_buffer.text if result is None else ''

    def read(self, status='', *, default='', recent=False, steering=False):
        self._paste_message = ''
        return self.session.prompt(
            self._input_prompt, default=default,
            prompt_continuation='  ',
            key_bindings=self._bindings(palette=default == '/', recent=recent, steering=steering),
            bottom_toolbar=lambda: self._toolbar(
                status, ('Enter 发送 · Ctrl+Enter / Ctrl+S 补充任务 · Alt+Enter 换行' if steering else
                         'Enter 发送 · Alt+Enter 换行 · / 操作 · Ctrl+C 清空或退出')),
            pre_run=(lambda: self.session.default_buffer.start_completion()) if default == '/' else None,
        )

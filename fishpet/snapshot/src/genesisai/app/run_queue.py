"""单个工作线程负责执行；终端线程管理队列与过程展示。"""

from collections import deque
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from queue import Empty, SimpleQueue
from threading import Lock

from genesisai.shared.run_control import RunControl
from genesisai.shared.messages import ImageAttachment


PREVIEW_ROWS = 4


def preview_tail(text):
    """Bound the draft shown above the input while retaining the full answer separately."""
    return '\n'.join(text[-4096:].rsplit('\n', PREVIEW_ROWS)[-PREVIEW_ROWS:])


@dataclass
class QueueItem:
    id: str
    text: str
    run_id: str | None = None
    images: tuple[ImageAttachment, ...] = ()


class CommandPreview:
    """One bounded screen update; the complete stream is captured separately."""

    def __init__(self):
        self.text = ''
        self.lines = 0
        self.omitted = False

    def append(self, text):
        if self.omitted:
            return
        piece = text[:4096 - len(self.text)]
        lines = piece.splitlines(keepends=True)
        piece = ''.join(lines[:32 - self.lines])
        self.text += piece
        self.lines += piece.count('\n')
        self.omitted = len(piece) != len(text)


class RunQueue:
    def __init__(self):
        self.worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix='genesis-run')
        self.future = None
        self.control = None
        self.inbox = None
        self.pending = deque()
        self.starting = None
        self.paused = False
        self.events = SimpleQueue()
        self._output_lock = Lock()
        self._output = None
        self.stage = ''
        self.preview = ''
        self._steering_display = None
        self._after_stop = deque()

    def defer_until_stopped(self, action):
        """Apply a user control on the terminal thread after the runner releases state."""
        if self.future is None:
            raise RuntimeError('没有正在执行的任务')
        result = Future()
        self._after_stop.append((action, result))
        self.control.cancel()
        return result

    def _finish_controls(self):
        while self._after_stop:
            action, result = self._after_stop.popleft()
            try:
                result.set_result(action())
            except BaseException as exc:
                result.set_exception(exc)

    def emit(self, kind, value):
        with self._output_lock:
            if kind == 'command_output':
                if self._output is None:
                    self._output = CommandPreview()
                    self.events.put((kind, self._output))
                self._output.append(value['text'])
            else:
                self._output = None
                self.events.put((kind, value))

    def drain(self, render, *, limit=None):
        count = 0
        while limit is None or count < limit:
            try:
                kind, value = self.events.get_nowait()
            except Empty:
                return
            count += 1
            if self._steering_display is not None:
                if kind in {'reasoning_token', 'model_response', 'stream_token', 'assistant_progress'}:
                    continue
                if kind == 'model':
                    if self._steering_display == 'received':
                        continue
                    self._steering_display = None
            if kind == 'command_output':
                with self._output_lock:
                    if value is self._output:
                        self._output = None
                    text = value.text
                    if value.omitted:
                        text += '\n… 部分命令输出已省略，/logs 可查看完整记录。\n'
                render(kind, {'text': text})
                continue
            if kind == 'model':
                # 新请求可能来自验收拒绝或网络重试，旧预览不能变成已交付消息。
                self.preview = ''
                self.stage = f"等待模型 · 第 {value['round']} 轮"
            elif kind == 'reasoning_token':
                self.stage = '模型正在规划'
            elif kind == 'model_response':
                self.stage = '正在整理过程说明' if value.get('has_tool_calls') else '正在核对答复'
            elif kind == 'assistant_progress':
                self.preview = ''
                self.stage = '正在继续任务'
            elif kind == 'tool_start':
                self.preview = ''
                self.stage = '正在调用工具 · ' + value['name']
            elif kind == 'tool_result':
                self.stage = '已收到工具结果，正在继续处理'
            elif kind == 'job_wait':
                self.preview = ''
                self.stage = '等待作业完成 · 不调用模型' if value.get('status') == 'waiting' else '正在收取作业结果'
            elif kind == 'answer_validation':
                self.preview = ''
                self.stage = '正在核对答复与任务结果'
            elif kind == 'context_summary':
                self.stage = {
                    'started': '正在整理历史上下文',
                    'completed': '历史摘要已生成，继续处理',
                    'failed': '摘要未生成，正在处理上下文',
                }.get(value.get('status'), '正在处理上下文')
            elif kind == 'context_compaction':
                self.preview = ''
                self.stage = '正在压缩上下文'
            elif kind == 'steering':
                self.preview = ''
                if value.get('status') in {'received', 'applied'}:
                    self._steering_display = value['status']
                self.stage = {
                    'received': '补充已收到，等待安全边界',
                    'applied': '补充已加入当前任务，正在重新判断',
                    'requested': '正在处理任务补充',
                }.get(value.get('status'), '正在处理任务补充')
            elif kind in {'provider_retry', 'recovery'}:
                self.preview = ''
                self.stage = ('正在等待模型服务重试' if kind == 'provider_retry'
                              else '已停止自动纠正' if value.get('action') == 'stop' else '正在纠正并继续任务')
            elif kind == 'stream_token':
                self.stage = '模型正在回复'
                self.preview = preview_tail(self.preview + value['text'])
                continue
            render(kind, value)

    def request_steering(self, request, *, message_id=None):
        """只向当前逻辑运行投递；调用方确认成功后才能移除原队列项。"""
        if self.inbox is None:
            raise ValueError('当前没有可接收补充的任务')
        if self.control is not None:
            return self.control.request_steering(request, message_id=message_id)
        return self.inbox.submit(request, message_id=message_id)

    def start(self, action, *, inbox=None):
        if self.future is not None:
            raise RuntimeError('当前任务尚未收尾')
        self.stage = '正在启动'
        self.preview = ''
        self._steering_display = None
        self.inbox = inbox
        self.control = RunControl(self.emit, inbox=inbox)
        self.future = self.worker.submit(self.control.execute, action)

    def finish(self):
        # 最终答复仅由通过验收的运行结果提供，预览不能替代交付。
        self.preview = ''
        future, self.future = self.future, None
        item, self.starting = self.starting, None
        stopped = self.control.cancelled.is_set()
        self.control = None
        try:
            result = future.result()
        except BaseException:
            if item is not None and item.run_id is None:
                self.pending.appendleft(item)
            self.paused = bool(self.pending)
            raise
        finally:
            self._finish_controls()
        self.paused = bool(self.pending) and (stopped or result['status'] not in {'completed', 'awaiting_confirmation', 'awaiting_input'})
        return result

    def close(self):
        if self.control:
            self.control.cancel()
        self.worker.shutdown(wait=True)
        self._finish_controls()

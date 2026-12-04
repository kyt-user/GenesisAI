"""验证显式插入快捷键、队列投递边界和补充状态展示。"""

import asyncio
import socket
from io import StringIO
from threading import Event

import pytest
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput
from rich.console import Console

from genesisai.app.command_input import TaskInput
from genesisai.app.run_queue import RunQueue
from genesisai.app.terminal_view import CliView
from genesisai.shared.messages import UserInput
from genesisai.shared.run_control import SteeringInbox


_SOCKET_CONNECT = socket.socket.connect


@pytest.fixture(autouse=True)
def allow_only_event_loop_sockets(monkeypatch):
    """Windows 事件循环需要本机唤醒连接，其他网络仍禁止。"""
    def connect(sock, address):
        if not isinstance(address, tuple) or address[0] not in {'127.0.0.1', '::1'}:
            raise AssertionError('插入输入测试禁止外部网络')
        return _SOCKET_CONNECT(sock, address)
    monkeypatch.setattr(socket.socket, 'connect', connect)


def input_result(sequence, *, steering=True):
    async def collect():
        with create_pipe_input() as pipe:
            editor = TaskInput(input=pipe, output=DummyOutput())
            pending = asyncio.create_task(editor.session.prompt_async(
                '>', key_bindings=editor._bindings(steering=steering)))
            await asyncio.sleep(.03)
            pipe.send_text(sequence)
            return await asyncio.wait_for(pending, 3)
    return asyncio.run(collect())


@pytest.mark.parametrize('key', ['\x1b[13;5u', '\x1b[27;5;13~', '\x13'])
@pytest.mark.parametrize('text', ['', '补充当前任务'])
def test_explicit_steering_keys_use_real_terminal_sequences(key, text):
    assert input_result(text + key) == '/steer ' + text


def test_plain_enter_and_multiline_remain_ordinary_input():
    assert input_result('排队的新任务\r') == '排队的新任务'
    assert input_result('第一行\x1b\r第二行\r') == '第一行\n第二行'
    assert input_result('普通输入\r', steering=False) == '普通输入'


def test_queue_preserves_inbox_while_waiting_and_sealed_inbox_rejects_late_input():
    queue = RunQueue()
    inbox = SteeringInbox()
    inbox.bind('logical-run')
    try:
        queue.start(lambda: {'status': 'awaiting_input'}, inbox=inbox)
        queue.future.result(timeout=2)
        queue.finish()
        message = queue.request_steering(UserInput('等待时补充'))
        assert inbox.peek() == [message]
        inbox.ack([message['id']])
        assert inbox.seal_if_empty()
        with pytest.raises(ValueError, match='结束'):
            queue.request_steering(UserInput('结束后的补充'))
    finally:
        queue.close()


def test_running_queue_steering_does_not_cancel_tool_or_mark_applied_early():
    queue = RunQueue()
    inbox = SteeringInbox()
    inbox.bind('logical-run')
    entered, release = Event(), Event()
    try:
        def work():
            entered.set()
            assert release.wait(3)
            return {'status': 'awaiting_confirmation'}
        queue.start(work, inbox=inbox)
        assert entered.wait(2)
        receipt = queue.request_steering(UserInput('只检查，不写入'))
        assert not queue.control.cancelled.is_set()
        assert inbox.snapshot()['entries'][0]['state'] == 'pending'
        assert receipt['request'].text == '只检查，不写入'
        release.set()
        queue.future.result(timeout=2)
        queue.finish()
    finally:
        release.set()
        queue.close()


def test_received_applied_and_requested_are_distinct_and_clear_stale_previews():
    sink = StringIO()
    view = CliView(Console(file=sink, width=160, force_terminal=False))
    view.render_progress('reasoning_token', {'text': '旧轮思考内容'})
    queue = RunQueue()
    try:
        queue.preview = '旧响应预览'
        for status in ('received', 'requested', 'applied'):
            queue.emit('steering', {'status': status, 'ids': ['steer-1']})
            queue.drain(view.render_progress)
            assert not queue.preview
            if status == 'requested':
                assert queue.stage == '正在处理任务补充'
        view.toggle_thinking()
    finally:
        queue.close()
    shown = sink.getvalue()
    assert '尚未应用' in shown and '补充已加入当前任务' in shown and '正在处理任务补充' in shown
    assert '已将补充交给模型' not in shown and '重新请求模型' not in shown
    assert '旧轮思考内容' not in shown and '任务完成' not in shown


def test_old_model_fragments_stay_hidden_until_applied_and_new_request():
    sink = StringIO()
    view = CliView(Console(file=sink, width=160, force_terminal=False))
    queue = RunQueue()
    try:
        queue.emit('steering', {'status': 'received'})
        queue.emit('reasoning_token', {'text': '旧思考尾部'})
        queue.emit('stream_token', {'text': '旧答复尾部'})
        queue.emit('assistant_progress', {'text': '旧计划'})
        queue.emit('tool_start', {'name': 'read_files'})
        queue.emit('tool_result', {'ok': True, 'data': {'files': []}})
        queue.emit('steering', {'status': 'applied'})
        queue.emit('model', {'round': 2})
        queue.emit('reasoning_token', {'text': '新请求思考'})
        queue.emit('stream_token', {'text': '新请求预览'})
        queue.drain(view.render_progress)
        view.toggle_thinking()
        assert queue.preview == '新请求预览'
    finally:
        queue.close()
    shown = sink.getvalue()
    assert all(text not in shown for text in ('旧思考尾部', '旧答复尾部', '旧计划'))
    assert '读取文件完成' in shown and '新请求思考' in shown


def test_withdrawn_unstarted_call_is_not_displayed_as_execution_failure():
    sink = StringIO()
    view = CliView(Console(file=sink, width=160, force_terminal=False))
    view.render_progress('tool_result', {'ok': False, 'error': {
        'code': 'superseded_by_steering', 'execution_state': 'not_started', 'message': '旧操作已撤回',
    }})
    shown = sink.getvalue()
    assert '未开始的工具' in shown and '已撤回（未执行）' in shown
    assert '失败' not in shown and '/logs' not in shown and '×' not in shown
    view.toggle_details()
    assert 'superseded_by_steering' in sink.getvalue()

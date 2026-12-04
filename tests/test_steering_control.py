"""消息插入的持久化顺序、执行阶段及模型传输中断；全程离线。"""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import socket
from threading import Barrier, Event, Thread
import time

import httpx
import pytest

from genesisai.model.providers.qwen import QwenClient
from genesisai.shared.messages import Response, UserInput
from genesisai.shared.run_control import RunControl, SteeringInbox, SteeringInterrupt
from model_transport import mock_model_http
from test_request_timeouts import event


_CONNECT = socket.socket.connect


def bound_inbox(**options):
    inbox = SteeringInbox(**options)
    inbox.bind('run_fixture')
    return inbox


def test_inbox_preserves_order_ack_history_and_restores_pending():
    saved = []
    inbox = bound_inbox(persist=saved.append)
    first = inbox.submit(UserInput('先保留原文件'), 'first')
    second = inbox.submit(UserInput('只生成预览'), 'second')
    assert inbox.peek() == [first, second]
    inbox.ack(['first'])
    assert inbox.peek() == [second]
    assert [(item['id'], item['state']) for item in saved[-1]['entries']] == [
        ('first', 'applied'), ('second', 'pending')]
    restored = SteeringInbox(initial=saved[-1])
    restored.bind('run_fixture')
    assert restored.peek() == [second]
    assert restored.seal_if_empty() is False
    restored.ack(['first', 'second'])
    assert restored.seal_if_empty() is True
    closed = SteeringInbox(initial=restored.snapshot())
    assert closed.closed and len(closed.snapshot()['entries']) == 2
    with pytest.raises(ValueError):
        closed.submit(UserInput('任务结束后的输入'))


def test_inbox_rejects_wrong_run_unbound_empty_and_duplicate_identity():
    inbox = SteeringInbox()
    with pytest.raises(ValueError):
        inbox.submit(UserInput('尚未绑定'))
    inbox.bind('run_first')
    with pytest.raises(ValueError):
        inbox.bind('run_other')
    with pytest.raises(ValueError):
        inbox.submit(UserInput('  '))
    inbox.submit(UserInput('已接收'), 'same')
    inbox.ack(['same'])
    with pytest.raises(ValueError):
        inbox.submit(UserInput('不能借同编号重送'), 'same')
    with pytest.raises(ValueError):
        inbox.ack(['absent'])


@pytest.mark.parametrize('operation', ['submit', 'ack', 'seal'])
def test_failed_persistence_does_not_publish_mutation(operation):
    failing = [False]
    seen = []

    def persist(snapshot):
        seen.append(snapshot)
        if failing[0]:
            raise OSError('离线持久化失败')

    inbox = bound_inbox(persist=persist)
    if operation == 'ack':
        inbox.submit(UserInput('仍待应用'), 'pending')
    before = inbox.snapshot()
    failing[0] = True
    with pytest.raises(OSError):
        if operation == 'submit':
            inbox.submit(UserInput('尚未接收'), 'new')
        elif operation == 'ack':
            inbox.ack(['pending'])
        else:
            inbox.seal_if_empty()
    assert inbox.snapshot() == before
    assert seen[-1] != before


def test_snapshots_cannot_mutate_inbox_or_accepted_requests():
    inbox = bound_inbox()
    item = inbox.submit(UserInput('保留原消息'), 'm1')
    exposed = inbox.snapshot()
    exposed['entries'][0]['state'] = 'applied'
    exposed['entries'].clear()
    item['id'] = 'changed'
    peek = inbox.peek()
    peek[0]['request'] = UserInput('不能修改内部消息')
    assert inbox.peek() == [{'id': 'm1', 'request': UserInput('保留原消息')}]


def test_terminal_close_preserves_unapplied_messages_across_restore():
    inbox = bound_inbox()
    message = inbox.submit(UserInput('终止前已接收的要求'), 'retained')
    inbox.close()
    restored = SteeringInbox(initial=inbox.snapshot())
    assert restored.closed and restored.peek() == [message]
    with pytest.raises(ValueError):
        restored.submit(UserInput('终止后不接收新消息'))
    assert restored.seal_if_empty() is False


def test_closed_pending_messages_do_not_interrupt_or_revive_terminal_model_scope():
    control = RunControl(lambda *_: None, bound_inbox())
    interrupted = []
    with control.model_scope():
        control.request_steering(UserInput('失败前接收的要求'), 'retained')
        control.inbox.close()
        control.raise_if_interrupted()
        with control.interruptible(lambda: interrupted.append(True)):
            control.raise_if_interrupted()
    assert not interrupted and control.inbox.peek()[0]['id'] == 'retained'
    with pytest.raises(ValueError):
        control.request_steering(UserInput('不能向结束任务继续提交'))


@pytest.mark.parametrize('diagnostic_fails', [False, True])
def test_interrupt_notification_failure_does_not_change_durable_acceptance(diagnostic_fails):
    saved, events = [], []
    inbox = bound_inbox(persist=saved.append)

    def emit(kind, value):
        events.append((kind, value))
        if diagnostic_fails:
            raise OSError('诊断通道异常')

    def interrupt():
        raise OSError('传输中断通知异常及内部路径')

    control = RunControl(emit, inbox)
    with pytest.raises(SteeringInterrupt), control.model_scope():
        with control.interruptible(interrupt):
            accepted = control.request_steering(UserInput('只接收一次'), 'persisted')
            assert inbox.peek() == [accepted]
            assert saved[-1]['entries'][0]['id'] == accepted['id']
    assert events == [
        ('steering', {'status': 'received', 'ids': ['persisted']}),
        ('steering_interrupt_failed', {'message_id': 'persisted', 'code': 'OSError'}),
    ]
    assert not control.cancelled.is_set()


def test_interrupt_notification_does_not_swallow_explicit_keyboard_interrupt():
    control = RunControl(lambda *_: None, bound_inbox())

    def interrupt():
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt), control.model_scope():
        with control.interruptible(interrupt):
            control.request_steering(UserInput('接收后用户中断'), 'saved')
    assert control.inbox.peek()[0]['id'] == 'saved'


def test_received_event_precedes_worker_visibility_and_interrupt():
    events, saved = [], []
    receiving, release, peeking = Event(), Event(), Event()
    inbox = bound_inbox(persist=saved.append)

    def emit(kind, value):
        assert saved[-1]['entries'][0]['id'] == value['ids'][0]
        receiving.set()
        assert release.wait(2)
        events.append('received')

    control = RunControl(emit, inbox)

    def submit():
        with pytest.raises(SteeringInterrupt), control.model_scope():
            with control.interruptible(lambda: events.append('interrupt')):
                control.request_steering(UserInput('有序回执'), 'ordered')

    def peek():
        peeking.set()
        result = inbox.peek()
        events.append('visible')
        return result

    with ThreadPoolExecutor(max_workers=2) as pool:
        sending = pool.submit(submit)
        assert receiving.wait(2)
        reading = pool.submit(peek)
        assert peeking.wait(2) and not reading.done()
        release.set()
        sending.result(timeout=2)
        assert reading.result(timeout=2)[0]['id'] == 'ordered'
    assert events.index('received') < events.index('visible')
    assert events.index('received') < events.index('interrupt')


def test_atomic_submit_and_seal_never_lose_an_accepted_message():
    with ThreadPoolExecutor(max_workers=2) as pool:
        for _ in range(40):
            inbox = bound_inbox()
            barrier = Barrier(2)

            def submit():
                barrier.wait(timeout=2)
                try:
                    inbox.submit(UserInput('结束时抵达'), 'race')
                    return True
                except ValueError:
                    return False

            def seal():
                barrier.wait(timeout=2)
                return inbox.seal_if_empty()

            submitted = pool.submit(submit)
            sealed = pool.submit(seal)
            accepted, ended = submitted.result(timeout=2), sealed.result(timeout=2)
            assert accepted != ended
            assert bool(inbox.peek()) == accepted
            assert inbox.closed == ended
            if accepted:
                inbox.ack(['race'])
                assert inbox.seal_if_empty()
                assert inbox.snapshot()['entries'][0]['state'] == 'applied'


def test_steering_does_not_interrupt_tool_or_set_cancelled():
    control = RunControl(lambda *_: None, bound_inbox())
    interrupted = []
    with control.tool_scope(), control.interruptible(lambda: interrupted.append(True)):
        control.request_steering(UserInput('停止新增操作'), 'message')
        control.raise_if_interrupted()
    assert not interrupted and not control.cancelled.is_set()
    with pytest.raises(SteeringInterrupt), control.model_scope():
        raise AssertionError('已有补充时不得启动旧模型请求')
    assert control.inbox.peek()[0]['id'] == 'message'


@pytest.mark.parametrize('state', ['pending', 'cancelled', 'closed'])
def test_tool_admission_checks_pending_and_gives_explicit_cancel_priority(state):
    control = RunControl(lambda *_: None, bound_inbox())
    control.request_steering(UserInput('工具启动前接收'), 'before_tool')
    if state == 'cancelled':
        control.cancel()
    elif state == 'closed':
        control.inbox.close()
    if state == 'closed':
        with control.tool_scope():
            control.raise_if_interrupted()
    else:
        with pytest.raises(KeyboardInterrupt if state == 'cancelled' else SteeringInterrupt):
            with control.tool_scope():
                pytest.fail('准入检查必须阻止旧工具启动')
    assert control.inbox.peek()[0]['id'] == 'before_tool'


def test_tool_admission_waits_for_atomic_steering_receipt_then_rejects_old_work():
    accepting, release, dispatching = Event(), Event(), Event()
    executed = []

    def persist(snapshot):
        if snapshot['entries']:
            accepting.set()
            assert release.wait(2)

    control = RunControl(lambda *_: None, bound_inbox(persist=persist))

    def dispatch():
        dispatching.set()
        with control.tool_scope():
            executed.append('旧操作')

    with ThreadPoolExecutor(max_workers=2) as pool:
        submit = pool.submit(control.request_steering, UserInput('持久化期间抵达'), 'admission_race')
        assert accepting.wait(2)
        dispatched = pool.submit(dispatch)
        assert dispatching.wait(2) and not dispatched.done()
        release.set()
        assert submit.result(timeout=2)['id'] == 'admission_race'
        with pytest.raises(SteeringInterrupt):
            dispatched.result(timeout=2)
    assert not executed and not control.cancelled.is_set()


def test_steering_interrupts_model_after_persist_and_final_scope_check():
    order = []
    inbox = bound_inbox(persist=lambda _: order.append('persist'))
    control = RunControl(lambda *_: None, inbox)
    order.clear()
    with pytest.raises(SteeringInterrupt), control.model_scope():
        with control.interruptible(lambda: order.append('interrupt')):
            control.request_steering(UserInput('新的目标'))
            assert order == ['persist', 'interrupt']
    assert not control.cancelled.is_set()
    control.inbox.ack([item['id'] for item in control.inbox.peek()])
    with control.model_scope():
        control.raise_if_interrupted()


def test_failed_submit_does_not_cancel_active_model_transport():
    fail = [False]

    def persist(_):
        if fail[0]:
            raise OSError('离线存储错误')

    inbox = bound_inbox(persist=persist)
    control = RunControl(lambda *_: None, inbox)
    interrupted = []
    with control.model_scope(), control.interruptible(lambda: interrupted.append(True)):
        fail[0] = True
        with pytest.raises(OSError):
            control.request_steering(UserInput('未收到的要求'))
    assert not interrupted and not inbox.peek()


def test_pending_message_interrupts_a_new_model_transport_wait():
    control = RunControl(lambda *_: None, bound_inbox())
    interrupted = []
    with pytest.raises(SteeringInterrupt), control.model_scope():
        control.request_steering(UserInput('在两个传输等待之间到达'))
        with control.interruptible(lambda: interrupted.append(True)):
            assert interrupted == [True]
    assert not control.cancelled.is_set()


def test_cancel_wins_against_steering_race_without_erasing_received_message():
    with ThreadPoolExecutor(max_workers=2) as pool:
        for _ in range(30):
            control = RunControl(lambda *_: None, bound_inbox())
            barrier = Barrier(2)

            def steer():
                barrier.wait(timeout=2)
                try:
                    control.request_steering(UserInput('竞态消息'), 'race')
                    return True
                except ValueError:
                    return False

            def cancel():
                barrier.wait(timeout=2)
                control.cancel()

            with pytest.raises(KeyboardInterrupt), control.model_scope():
                submitted = pool.submit(steer)
                cancelled = pool.submit(cancel)
                accepted = submitted.result(timeout=2)
                cancelled.result(timeout=2)
                assert bool(control.inbox.peek()) == accepted
                control.raise_if_interrupted()
            assert control.cancelled.is_set()


@pytest.mark.parametrize('cancel', [False, True])
def test_steering_and_cancel_wake_model_retry_without_waiting_for_delay(cancel):
    control = RunControl(lambda *_: None, bound_inbox())
    ready = Event()
    errors = []

    def waiting():
        try:
            with control.model_scope():
                ready.set()
                control.wait_for_model_retry(60)
        except BaseException as exc:
            errors.append(type(exc))

    thread = Thread(target=waiting, daemon=True)
    thread.start()
    assert ready.wait(2)
    started = time.monotonic()
    control.cancel() if cancel else control.request_steering(UserInput('退避时补充'))
    thread.join(timeout=2)
    assert not thread.is_alive() and time.monotonic() - started < 2
    assert errors == [KeyboardInterrupt if cancel else SteeringInterrupt]


@pytest.mark.parametrize('stream', [False, True])
@pytest.mark.parametrize('cancel', [False, True])
def test_native_transport_wait_maps_steering_separately_from_cancel(monkeypatch, stream, cancel):
    control = RunControl(lambda *_: None, bound_inbox())
    called, cancelled = [], []

    async def handle(request):
        called.append(True)
        control.request_steering(UserInput('传输中补充要求'))
        if cancel:
            control.cancel()
        try:
            await asyncio.sleep(60)
        except asyncio.CancelledError:
            cancelled.append(True)
            raise

    mock_model_http(monkeypatch, handle)
    model = QwenClient('fixture', api_key='offline-fixture')

    def action():
        with control.model_scope():
            return list(model.stream_chat([])) if stream else model.chat([])

    with pytest.raises(KeyboardInterrupt if cancel else SteeringInterrupt):
        control.execute(action)
    assert called == cancelled == [True]
    assert control.cancelled.is_set() == cancel
    assert len(control.inbox.peek()) == 1


def test_partial_tool_stream_is_closed_without_constructing_response(monkeypatch):
    control = RunControl(lambda *_: None, bound_inbox())
    closed, yielded = [], []

    class Stream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield event({'tool_calls': [{'index': 0, 'id': 'partial', 'type': 'function',
                        'function': {'name': 'read_files', 'arguments': '{"paths":'}}]})
            control.request_steering(UserInput('不要继续这次读取'))
            await asyncio.sleep(60)

        async def aclose(self):
            closed.append(True)

    mock_model_http(monkeypatch, lambda _: httpx.Response(200, stream=Stream(),
                    headers={'content-type': 'text/event-stream'}))
    model = QwenClient('fixture', api_key='offline-fixture')

    def action():
        with control.model_scope():
            for chunk in model.stream_chat([]):
                yielded.append(chunk)

    with pytest.raises(SteeringInterrupt):
        control.execute(action)
    assert yielded == [('tool_call', '')]
    assert not any(isinstance(item, Response) for item in yielded)
    assert closed == [True] and not control.cancelled.is_set()


@pytest.mark.parametrize('send_partial_tool', [False, True])
def test_steering_closes_actual_model_socket_without_cancelling_task(monkeypatch, send_partial_tool):
    """用本地 HTTP 服务确认物理断连，禁止访问任何外部地址。"""
    def local_only(sock, address):
        assert address[0] in ('127.0.0.1', '::1')
        return _CONNECT(sock, address)

    monkeypatch.setattr(socket.socket, 'connect', local_only)
    waiting, disconnected, saw_chunk = Event(), Event(), Event()

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers['Content-Length']))
            if send_partial_tool:
                self.send_response(200)
                self.send_header('Content-Type', 'text/event-stream')
                self.end_headers()
                self.wfile.write(event({'tool_calls': [{'index': 0, 'id': 'half', 'type': 'function',
                    'function': {'name': 'read_files', 'arguments': '{"paths":'}}]}))
                self.wfile.flush()
            waiting.set()
            self.connection.settimeout(8)
            if self.connection.recv(1) == b'':
                disconnected.set()

    with ThreadingHTTPServer(('127.0.0.1', 0), Handler) as server:
        thread = Thread(target=server.serve_forever)
        thread.start()
        control = RunControl(lambda *_: None, bound_inbox())
        model = QwenClient('fixture', api_key='offline-fixture', base_url=f'http://127.0.0.1:{server.server_port}')
        try:
            with ThreadPoolExecutor(max_workers=1) as worker:
                def consume():
                    with control.model_scope():
                        for chunk in model.stream_chat([]):
                            assert not isinstance(chunk, Response)
                            saw_chunk.set()

                future = worker.submit(control.execute, consume)
                assert waiting.wait(5)
                if send_partial_tool:
                    assert saw_chunk.wait(3)
                control.request_steering(UserInput('调整当前任务'), 'actual_socket')
                with pytest.raises(SteeringInterrupt):
                    future.result(timeout=3)
                assert disconnected.wait(3)
                assert not control.cancelled.is_set()
                assert control.inbox.peek()[0]['id'] == 'actual_socket'
        finally:
            control.cancel()
            server.shutdown()
            thread.join(timeout=3)

"""当前任务的取消、消息插入及执行阶段控制。"""

from contextlib import contextmanager
from contextvars import ContextVar
from threading import Event, RLock
from uuid import uuid4

from genesisai.shared.messages import UserInput


current_run = ContextVar('current_run', default=None)


class SteeringInterrupt(BaseException):
    """模型请求因新要求中断；不等于取消任务，也不参与服务错误重试。"""


class SteeringInbox:
    """绑定逻辑任务的持久收件箱；写入成功后才公开新状态。"""

    def __init__(self, *, persist=None, initial=None):
        self._lock = RLock()
        self._persist = persist or (lambda snapshot: None)
        self._state = self._validate(initial) if initial is not None else {
            'run_id': None, 'closed': False, 'entries': [],
        }

    @staticmethod
    def _validate(value):
        if not isinstance(value, dict) or set(value) != {'run_id', 'closed', 'entries'}:
            raise ValueError('插入消息记录结构无效')
        run_id = value['run_id']
        if (run_id is not None and (not isinstance(run_id, str) or not run_id.strip())) or type(value['closed']) is not bool:
            raise ValueError('插入消息的任务标识或结束状态无效')
        if not isinstance(value['entries'], list):
            raise ValueError('插入消息记录必须为列表')
        entries, seen = [], set()
        for item in value['entries']:
            if not isinstance(item, dict) or set(item) != {'id', 'request', 'state'}:
                raise ValueError('插入消息条目无效')
            identity = item['id']
            if not isinstance(identity, str) or not identity.strip() or identity in seen:
                raise ValueError('插入消息编号为空或重复')
            request = item['request']
            if not isinstance(request, UserInput) or (not request.text.strip() and not request.images):
                raise ValueError('插入消息需要非空 UserInput')
            if item['state'] not in {'pending', 'applied'}:
                raise ValueError('插入消息状态无效')
            seen.add(identity)
            entries.append(dict(item))
        if entries and run_id is None:
            raise ValueError('插入消息未绑定任务')
        return {'run_id': run_id, 'closed': value['closed'], 'entries': entries}

    @staticmethod
    def _copy(state):
        # UserInput 与附件是不可变对象；仅复制可变的记录容器。
        return {**state, 'entries': [dict(item) for item in state['entries']]}

    def _save(self, state):
        # 持久化失败时内存和可见回执均保持旧状态，不先报告已接收。
        self._persist(self._copy(state))
        self._state = state

    @property
    def run_id(self):
        with self._lock:
            return self._state['run_id']

    @property
    def closed(self):
        with self._lock:
            return self._state['closed']

    def snapshot(self):
        with self._lock:
            return self._copy(self._state)

    def bind(self, run_id):
        if not isinstance(run_id, str) or not run_id.strip():
            raise ValueError('插入消息必须绑定有效任务编号')
        with self._lock:
            if self._state['closed']:
                raise ValueError('当前任务已结束，不再接受插入消息')
            if self._state['run_id'] not in {None, run_id}:
                raise ValueError('插入消息收件箱已绑定其他任务')
            if self._state['run_id'] is None:
                self._save({**self._state, 'run_id': run_id})

    def submit(self, request, message_id=None, *, on_received=None):
        if not isinstance(request, UserInput) or (not request.text.strip() and not request.images):
            raise ValueError('插入消息需要非空 UserInput')
        identity = message_id if message_id is not None else 'steer_' + uuid4().hex
        if not isinstance(identity, str) or not identity.strip():
            raise ValueError('插入消息编号无效')
        with self._lock:
            if self._state['closed']:
                raise ValueError('当前任务已结束，不再接受插入消息')
            if self._state['run_id'] is None:
                raise ValueError('当前任务尚未就绪，请稍后插入')
            if any(item['id'] == identity for item in self._state['entries']):
                raise ValueError('插入消息编号重复')
            item = {'id': identity, 'request': request, 'state': 'pending'}
            self._save({**self._state, 'entries': [*self._state['entries'], item]})
            receipt = {'id': identity, 'request': request}
            if on_received is not None:
                try:
                    # 回执先于其他线程读取待应用消息，避免界面先显示已应用再显示已接收。
                    on_received(dict(receipt))
                except Exception:
                    pass
            return receipt

    def peek(self):
        with self._lock:
            return [{'id': item['id'], 'request': item['request']}
                    for item in self._state['entries'] if item['state'] == 'pending']

    def ack(self, ids):
        identities = set(ids)
        with self._lock:
            known = {item['id'] for item in self._state['entries']}
            if not identities.issubset(known):
                raise ValueError('不能确认不存在的插入消息')
            if any(item['id'] in identities and item['state'] == 'pending' for item in self._state['entries']):
                entries = [{**item, 'state': 'applied'} if item['id'] in identities else dict(item)
                           for item in self._state['entries']]
                self._save({**self._state, 'entries': entries})

    def seal_if_empty(self):
        """封口与投递使用同一把锁，保证被接收的消息不会遗漏到任务完成之后。"""
        with self._lock:
            if any(item['state'] == 'pending' for item in self._state['entries']):
                return False
            if not self._state['closed']:
                self._save({**self._state, 'closed': True})
            return True

    def close(self):
        """失败、取消或预算耗尽时关闭投递，保留尚未应用的原消息供核对。"""
        with self._lock:
            if not self._state['closed']:
                self._save({**self._state, 'closed': True})

    def reopen(self, run_id):
        """恢复封口后未完成收尾的同一运行；已应用历史保留，待处理消息不得重开。"""
        with self._lock:
            if not isinstance(run_id, str) or not run_id or self._state['run_id'] != run_id:
                raise ValueError('只能重新开放同一任务的补充收件箱')
            if any(item['state'] == 'pending' for item in self._state['entries']):
                raise ValueError('仍有未应用补充，不能重新开放已停止的收件箱')
            if self._state['closed']:
                self._save({**self._state, 'closed': False})


class RunControl:
    def __init__(self, emit, inbox=None):
        self.emit = emit
        self.cancelled = Event()
        self.inbox = inbox if inbox is not None else SteeringInbox()
        self._lock = RLock()
        self._interrupt = None
        self._stage = 'tool'
        self._wake = Event()

    def request_steering(self, request, message_id=None):
        with self._lock:
            if self.cancelled.is_set():
                raise ValueError('当前任务正在取消，不再接受插入消息')
            item = self.inbox.submit(request, message_id, on_received=lambda receipt:
                self.emit('steering', {'status': 'received', 'ids': [receipt['id']]}))
            self._wake.set()
            if self._stage == 'model' and self._interrupt:
                try:
                    self._interrupt()
                except Exception as exc:
                    # 消息已经持久化，中断通知失败不能把接收回执变成失败。
                    # 模型阶段的退出检查仍会读取收件箱；诊断不包含异常正文。
                    try:
                        self.emit('steering_interrupt_failed', {'message_id': item['id'], 'code': type(exc).__name__})
                    except Exception:
                        pass
            return item

    def raise_if_interrupted(self):
        """用户取消优先；插入只在模型阶段产生专门中断，不打断工具。"""
        with self._lock:
            if self.cancelled.is_set():
                raise KeyboardInterrupt
            if self._stage == 'model' and not self.inbox.closed and self.inbox.peek():
                raise SteeringInterrupt

    @contextmanager
    def model_scope(self):
        with self._lock:
            previous, self._stage = self._stage, 'model'
        try:
            self.raise_if_interrupted()
            yield
            self.raise_if_interrupted()
        except SteeringInterrupt:
            # 中断传播期间收到取消时，以用户取消为最终原因。
            self.raise_if_interrupted()
            raise
        finally:
            with self._lock:
                self._stage = previous

    @contextmanager
    def tool_scope(self):
        """原子准入后不因补充打断工具；准入前收到的补充先交回任务循环。"""
        with self._lock:
            if self.cancelled.is_set():
                raise KeyboardInterrupt
            if not self.inbox.closed and self.inbox.peek():
                raise SteeringInterrupt
            previous, self._stage = self._stage, 'tool'
        try:
            yield
        finally:
            with self._lock:
                self._stage = previous

    def cancel(self):
        with self._lock:
            self.cancelled.set()
            self._wake.set()
            if self._interrupt:
                self._interrupt()

    def wait_for_model_retry(self, delay):
        """退避期间也能立即接收补充或取消，不把消息等待算成服务错误。"""
        with self._lock:
            self.raise_if_interrupted()
            self._wake.clear()
        self._wake.wait(delay)
        self.raise_if_interrupted()

    @contextmanager
    def interruptible(self, interrupt):
        with self._lock:
            self._interrupt = interrupt
            if self.cancelled.is_set() or (self._stage == 'model' and not self.inbox.closed and self.inbox.peek()):
                interrupt()
        try:
            yield
        finally:
            with self._lock:
                self._interrupt = None

    def execute(self, action):
        token = current_run.set(self)
        try:
            return action()
        finally:
            current_run.reset(token)


def cancellation_requested():
    control = current_run.get()
    return control is not None and control.cancelled.is_set()

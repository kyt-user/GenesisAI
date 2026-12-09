"""单用户应用宿主：会话单写者、可重连广播和持久请求回执。"""

from collections import deque
from copy import deepcopy
from contextlib import suppress
from dataclasses import dataclass, field, replace
import os
from pathlib import Path
import re
import threading
import time
import uuid

from genesisai.app.runtime_factory import bind_runtime
from genesisai.app.service_journal import ServiceError, ServiceJournal
from genesisai.app.scheduler import Scheduler, OPERATIONS as SCHEDULE_OPERATIONS
from genesisai.app import browser_runtime
from genesisai.core.memory.maintenance import Maintenance
from genesisai.core.persistence.database import Database
from genesisai.core.persistence.locking import HostLock
from genesisai.core.persistence.session import Session
from genesisai.core.persistence.steering import load_steering_inbox
from genesisai.model.config import build_model, load_model_config
from genesisai.model.credentials import resolve_api_key
from genesisai.model.providers.catalog import PROVIDERS, get_provider
from genesisai.model.settings import ProviderSettings, load_settings, save_settings
from genesisai.shared.messages import UserInput, content_text
from genesisai.shared.paths import default_workspace, is_private_app_path
from genesisai.shared.run_control import RunControl


_ACTIVE = {'running', 'awaiting_confirmation', 'awaiting_input', 'interrupted'}
_OPERATIONS = {
    'create_session': {'workspace', 'permission_mode'}, 'submit': {'text'},
    'steer': {'text', 'run_id'}, 'approve': {'run_id', 'call_id', 'digest', 'approve'},
    'answer': {'run_id', 'call_id', 'text'}, 'cancel': {'run_id'}, 'resume': set(),
    'permissions': {'mode'}, 'configure': {'provider', 'model'}, 'queue_remove': {'request_id'},
    **SCHEDULE_OPERATIONS,
}


@dataclass
class SessionActor:
    """只有线程执行体能修改 Session，HTTP 线程仅排队或发送控制信号。"""

    session_id: str
    queue: deque = field(default_factory=deque)
    binding: object = None
    thread: object = None
    control: object = None
    busy: bool = False
    active_request: str | None = None
    last_error: dict | None = None


class ApplicationService:
    def __init__(self, root, *, workspace=None, config=None, config_dir=None, model_factory=None, runtime_options=None,
                 schedule_clock=None, start_scheduler=True):
        self.root = Path(root).resolve()
        self.workspace = Path(workspace).resolve() if workspace else default_workspace(self.root)
        self.config, self.config_dir = config, config_dir
        self.runtime_options = dict(runtime_options or {})
        self._model_factory = model_factory
        self._lock = threading.RLock()
        self._condition = threading.Condition(self._lock)
        self._actors = {}
        self._stopping = False
        self._closed = False
        self.browser_broker = None
        self.scheduler = None
        self.server_id = uuid.uuid4().hex
        self._secrets = set()
        self._host = HostLock(self.root)
        self._host.__enter__()
        try:
            self.workspace = self._workspace(self.workspace)
            Maintenance.recover_after_host_lock(Database(self.root))
            self.journal = ServiceJournal(self.root)
            self._refresh_secrets()
            self._emit('service_started', None, {'server_id': self.server_id})
            self.scheduler = Scheduler(self, clock=schedule_clock)
            browser_runtime.initialize(self)
            for row in Session.list(self.root):
                if row['status'] in _ACTIVE:
                    self._register_browser_run(self._read(row['id']))
            if start_scheduler:
                self.scheduler.start()
        except BaseException:
            self._stopping = True
            try:
                if self.scheduler is not None:
                    with suppress(Exception):
                        self.scheduler.stop()
                with suppress(Exception):
                    browser_runtime.close(self)
            finally:
                self._host.__exit__(None, None, None)
                self._closed = True
            raise

    def _workspace(self, value):
        path = Path(value).expanduser()
        if not path.is_absolute():
            raise ServiceError('invalid_workspace', '工作区必须是运行宿主上的绝对路径。')
        path = path.resolve()
        if is_private_app_path(path, self.root):
            raise ServiceError('invalid_workspace', '工作区不能位于应用历史和配置目录内。')
        path.mkdir(parents=True, exist_ok=True)
        if not path.is_dir():
            raise ServiceError('invalid_workspace', '工作区必须是目录。')
        return path

    def _refresh_secrets(self):
        self._secrets.update(value for provider in PROVIDERS if (value := os.environ.get(provider.api_key_env, '').strip()))
        settings = load_settings(self.config_dir)
        if settings and settings.api_key:
            self._secrets.add(settings.api_key)

    def clean(self, value):
        """界面仅取得脱敏数据；配置密钥不会成为事件、回执或异常正文。"""
        if isinstance(value, str):
            for secret in sorted(self._secrets, key=len, reverse=True):
                value = value.replace(secret, '[已隐藏密钥]')
            return value
        if isinstance(value, dict):
            return {str(key): ('[已隐藏]' if str(key).casefold() in {'api_key', 'authorization', 'password', 'token'}
                              else self.clean(child)) for key, child in value.items()}
        if isinstance(value, (list, tuple)):
            return [self.clean(child) for child in value]
        return value if value is None or type(value) in {int, float, bool} else str(value)

    def _emit(self, kind, session_id, payload):
        with self._condition:
            version = self.journal.emit(kind, session_id, self.clean(payload))
            self._condition.notify_all()
            return version

    def _progress(self, session_id, kind, payload):
        self._emit('progress', session_id, {'kind': kind, 'data': payload})

    def _registered(self, session_id, request_id, run_id):
        self.scheduler.registered(request_id, run_id)
        self._register_browser_run(self._read(session_id))
        self._emit('session_changed', session_id, {'run_id': run_id})

    def _register_browser_run(self, state):
        if self.browser_broker is not None and state['run_id'] and state['status'] in _ACTIVE:
            goal = state['run_runtime'].get('objective', '')
            if not goal:
                goal = next((content_text(item.get('content'), images=True) for item in reversed(state['messages']) if item['role'] == 'user'), '')
            self.browser_broker.register_session(state['id'], state['run_id'], self.clean(goal))

    def _read(self, session_id):
        if not isinstance(session_id, str) or re.fullmatch(r'session_[a-f0-9]{16}', session_id) is None:
            raise ServiceError('session_missing', '会话不存在。', 404)
        try:
            return Session.inspect(self.root, session_id)[0]
        except FileNotFoundError as exc:
            raise ServiceError('session_missing', '会话不存在。', 404) from exc

    def configuration(self):
        settings = load_settings(self.config_dir)
        configured = settings or load_model_config(self.config)
        return {'provider': configured.provider, 'model': configured.model,
                'credential_available': bool(resolve_api_key(configured.provider, settings.api_key if settings else ''))}

    def state(self):
        with self._lock:
            rows = Session.list(self.root)
            sessions = []
            for row in rows:
                actor = self._actors.get(row['id'])
                sessions.append({key: row.get(key) for key in ('id', 'workspace', 'status', 'run_id', 'answer', 'updated_at')}
                                | {'busy': bool(actor and actor.busy), 'queue_length': len(actor.queue) if actor else 0})
            return self.clean({'server_id': self.server_id, 'version': self.journal.version(),
                               'sessions': sessions, 'config': self.configuration()})

    def snapshot(self, session_id):
        with self._lock:
            state = self._read(session_id)
            actor = self._actors.get(session_id)
            confirmation = question = None
            if state['status'] == 'awaiting_confirmation' and state['pending']:
                call = state['pending'][0]
                prepared = state['calls'].get(call['id'], {})
                confirmation = {'call_id': call['id'], 'name': call['name'],
                                'digest': prepared.get('digest'), 'preview': prepared.get('preview')}
            if state['status'] == 'awaiting_input':
                pending = state['run_runtime'].get('pending_question', {})
                question = {'call_id': pending.get('call_id'), 'prompt': pending.get('question', pending.get('prompt', '')),
                            'choices': pending.get('options', [])}
            messages = [{'role': item['role'], 'content': content_text(item.get('content'), images=True)}
                        for item in state['messages'] if item['role'] in {'user', 'assistant'} and item.get('content')]
            value = {key: state.get(key) for key in ('id', 'workspace', 'status', 'run_id', 'answer', 'permission_mode', 'usage', 'rounds')}
            value.update(messages=messages[-200:], messages_truncated=len(messages) > 200,
                         request_budget={key: state['run_runtime'].get('request_budget', {})[key]
                                         for key in ('known_usage_tokens', 'retained_tokens', 'baseline_tokens', 'charged_tokens',
                                                     'requests', 'request_limit', 'tools', 'tool_limit', 'unknown_usage_calls', 'token_limit')
                                         if key in state['run_runtime'].get('request_budget', {})},
                         busy=bool(actor and actor.busy),
                         recovery_required=state['status'] == 'running' and not (actor and actor.busy),
                         queue=[{'request_id': item['request_id'], 'text': item['payload'].get('text', ''),
                                 'operation': item['operation']} for item in actor.queue] if actor else [],
                         pending_confirmation=confirmation, pending_question=question,
                         last_error=actor.last_error if actor else None)
            return self.clean({'server_id': self.server_id, 'version': self.journal.version(), 'session': value})

    def events(self, after, *, wait=0, session_id=None, server_id=None):
        if type(after) is not int or after < 0 or not 0 <= wait <= 25:
            raise ServiceError('invalid_cursor', '事件游标或等待时间无效。')
        with self._condition:
            if session_id:
                self._read(session_id)
            deadline = time.monotonic() + wait
            while self.journal.version() <= after and not self._stopping and server_id in {None, self.server_id}:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                self._condition.wait(remaining)
            version = self.journal.version()
            reset = server_id not in {None, self.server_id} or after > version or version - after > 1000
            result = {'server_id': self.server_id, 'version': version, 'reset': reset,
                      'events': [] if reset else self.journal.events(after, session_id)}
            if reset:
                result['snapshot'] = self.snapshot(session_id) if session_id else self.state()
            return self.clean(result)

    def receipt(self, request_id):
        return self.clean({**self.journal.receipt(request_id), 'version': self.journal.version()})

    def schedules(self, identity=None):
        with self._condition:
            result = {'schedules': self.scheduler.list()} if identity is None else {
                'schedule': self.scheduler.view(identity), 'runs': self.scheduler.runs(identity)}
            return self.clean({'server_id': self.server_id, 'version': self.journal.version(), **result})

    def _validate(self, command):
        if not isinstance(command, dict) or set(command) - {'request_id', 'operation', 'session_id', 'payload'}:
            raise ServiceError('invalid_command', '指令字段无效。')
        identity, operation, payload = (command.get(key) for key in ('request_id', 'operation', 'payload'))
        if not isinstance(identity, str) or re.fullmatch(r'[A-Za-z0-9._:-]{1,128}', identity) is None:
            raise ServiceError('invalid_request_id', '请求编号必须是 1 至 128 个字母、数字或 . _ : -。')
        if not isinstance(operation, str) or operation not in _OPERATIONS or not isinstance(payload, dict) or payload.keys() - _OPERATIONS[operation]:
            raise ServiceError('invalid_command', '操作或参数无效。')
        required = _OPERATIONS[operation] if operation not in {'create_session'} else set()
        if not required <= payload.keys():
            raise ServiceError('invalid_command', '缺少该操作的必要参数。')
        if operation in {'submit', 'steer', 'answer'}:
            limit = 8000 if operation == 'answer' else 100000
            if not isinstance(payload.get('text'), str) or not payload['text'].strip() or len(payload['text']) > limit:
                raise ServiceError('invalid_text', f'文字须为 1 至 {limit} 个字符。')
        if operation == 'approve' and type(payload.get('approve')) is not bool:
            raise ServiceError('invalid_approval', '审批决定必须为布尔值。')
        if operation == 'approve' and (not isinstance(payload.get('digest'), str)
                                      or re.fullmatch(r'[a-f0-9]{64}', payload['digest']) is None):
            raise ServiceError('invalid_approval', '审批需要当前资源预览的完整摘要。')
        if operation in {'create_session', 'permissions'}:
            mode = payload.get('permission_mode', payload.get('mode', 'user'))
            if not isinstance(mode, str) or mode not in {'user', 'auto'}:
                raise ServiceError('invalid_permissions', '权限模式须为 user 或 auto。')
        if operation == 'create_session' and 'workspace' in payload and not isinstance(payload['workspace'], str):
            raise ServiceError('invalid_workspace', '工作区必须是绝对路径文本。')
        if operation not in {'create_session', 'configure', *SCHEDULE_OPERATIONS}:
            self._read(command.get('session_id'))
        elif command.get('session_id') is not None:
            raise ServiceError('invalid_command', '此操作不接受会话编号。')

    def _actor(self, session_id):
        actor = self._actors.get(session_id)
        if actor is None:
            actor = self._actors[session_id] = SessionActor(session_id)
            actor.thread = threading.Thread(target=self._work, args=(actor,), name='genesis-' + session_id)
            actor.thread.start()
        return actor

    def submit(self, command):
        """统一指令入口，未来调度器也从此提交，不创建第二个 Runner。"""
        with self._condition:
            if self._stopping:
                raise ServiceError('service_stopping', '服务正在停止。', 503)
            command = deepcopy(command)
            self._validate(command)
            if not self.journal.claim(command):
                return self.receipt(command['request_id'])
            identity, operation, payload = command['request_id'], command['operation'], command['payload']
            try:
                if operation in SCHEDULE_OPERATIONS:
                    result = self.scheduler.command(operation, payload, identity)
                    self.journal.update(identity, 'succeeded', result=result)
                elif operation == 'create_session':
                    workspace = self._workspace(payload.get('workspace', self.workspace))
                    store = Session(self.root, workspace=workspace)
                    store.record.apply(grants=[str(workspace)], output=str(workspace),
                                       permission_mode=payload.get('permission_mode', 'user'))
                    store.commit()
                    self.journal.update(identity, 'succeeded', session_id=store.id, result={'session_id': store.id})
                    self._emit('session_created', store.id, {})
                elif operation == 'configure':
                    self._configure(payload)
                    self.journal.update(identity, 'succeeded', result=self.configuration())
                    self._emit('config_changed', None, self.configuration())
                else:
                    actor = self._actor(command['session_id'])
                    state = self._read(actor.session_id)
                    self._check_binding(command, state, actor)
                    if operation == 'steer' and actor.busy:
                        if actor.control is None or actor.control.inbox.run_id != payload['run_id']:
                            raise ServiceError('run_not_ready', '运行正在准备，请稍后补充。', 409)
                        actor.control.request_steering(UserInput(payload['text']), message_id=identity)
                        self.journal.update(identity, 'succeeded', result={'received': True})
                    elif operation == 'cancel' and actor.busy:
                        if actor.control is None:
                            raise ServiceError('run_not_ready', '运行正在准备，请稍后取消。', 409)
                        actor.control.cancel()
                        self.journal.update(identity, 'succeeded', result={'cancel_requested': True})
                    elif operation == 'queue_remove':
                        queued = next((item for item in actor.queue if item['request_id'] == payload.get('request_id')), None)
                        if queued is None or queued['operation'] != 'submit':
                            raise ServiceError('queue_missing', '该消息已开始执行或不在当前队列中。', 409)
                        actor.queue.remove(queued)
                        self.journal.update(queued['request_id'], 'cancelled', result={'removed_from_queue': True})
                        self.journal.update(identity, 'succeeded', result={'removed': queued['request_id']})
                        self._emit('command_changed', actor.session_id, self.receipt(queued['request_id']))
                    else:
                        actor.queue.append({**command, 'expected_run_id': state['run_id']})
                        self.journal.update(identity, 'queued')
                    self._emit('session_changed', actor.session_id, {})
            except ServiceError as exc:
                self.journal.update(identity, 'failed', error={'code': exc.code, 'message': exc.message})
                self._emit('command_changed', command.get('session_id'), self.receipt(identity))
                raise
            except Exception as exc:
                self.journal.update(identity, 'failed', error={'code': 'command_failed', 'message': '指令未完成，请核对会话状态后重试。'})
                self._emit('command_changed', command.get('session_id'), self.receipt(identity))
                raise ServiceError('command_failed', '指令未完成，请核对会话状态后重试。', 500) from exc
            self._emit('command_changed', command.get('session_id'), self.receipt(identity))
            self._condition.notify_all()
            return self.receipt(identity)

    def _check_binding(self, command, state, actor):
        operation, payload = command['operation'], command['payload']
        if operation in {'steer', 'approve', 'answer', 'cancel'}:
            if not payload.get('run_id') or payload['run_id'] != state['run_id']:
                raise ServiceError('stale_run', '该指令对应的运行已变化，请刷新后操作。', 409)
        if operation in {'approve', 'answer'}:
            expected = 'awaiting_confirmation' if operation == 'approve' else 'awaiting_input'
            if actor.busy or state['status'] != expected or not state['pending'] or payload.get('call_id') != state['pending'][0]['id']:
                raise ServiceError('stale_pending', '该待处理请求已变化或已被其他入口处理。', 409)
            if operation == 'approve' and payload.get('digest') != state['calls'][payload['call_id']].get('digest'):
                raise ServiceError('stale_approval', '审批内容已变化，请重新核对具体资源。', 409)
            if any(item['operation'] in {'approve', 'answer', 'cancel', 'resume', 'steer'} for item in actor.queue):
                raise ServiceError('pending_claimed', '当前请求已由另一条指令受理。', 409)
        if operation == 'permissions' and (actor.busy or state['status'] in _ACTIVE or actor.queue):
            raise ServiceError('session_busy', '请在会话没有运行或待处理请求时调整权限。', 409)
        if operation == 'resume' and (actor.busy or state['status'] not in {'running', 'interrupted', 'awaiting_confirmation', 'awaiting_input'}):
            raise ServiceError('nothing_to_resume', '没有可恢复的中断任务。', 409)
        if operation == 'steer' and state['status'] not in _ACTIVE:
            raise ServiceError('run_finished', '运行已结束，请提交新消息。', 409)
        if operation == 'cancel' and state['status'] not in _ACTIVE:
            raise ServiceError('run_finished', '运行已结束。', 409)

    def _configure(self, payload):
        if any(actor.busy or actor.queue for actor in self._actors.values()) or any(row['status'] in _ACTIVE for row in Session.list(self.root)):
            raise ServiceError('service_busy', '请先完成或取消全部运行，再调整服务模型。', 409)
        provider, model = payload.get('provider'), payload.get('model')
        if not isinstance(provider, str) or not isinstance(model, str) or not model.strip() or len(model) > 200:
            raise ServiceError('invalid_config', '需要有效提供商与模型名称。')
        try:
            if get_provider(provider) is None:
                raise ValueError('unknown provider')
        except (ValueError, KeyError) as exc:
            raise ServiceError('invalid_config', '不支持该提供商。') from exc
        current = load_settings(self.config_dir)
        settings = replace(current, model=model.strip()) if current and current.provider == provider else ProviderSettings(provider, model.strip())
        save_settings(settings, self.config_dir)
        self._refresh_secrets()
        for actor in self._actors.values():
            self._close_binding(actor)

    def _bind(self, actor):
        if actor.binding is not None:
            return actor.binding
        store = Session(self.root, actor.session_id)
        if self._model_factory is None and not self.configuration()['credential_available']:
            raise ServiceError('model_credentials_missing', '宿主尚未配置模型密钥；请设置提供商环境变量，或停止服务后在宿主终端运行 --auth。', 409)
        model = self._model_factory() if self._model_factory else build_model(self.config, settings=load_settings(self.config_dir))[0]
        if getattr(model, 'api_key', None):
            with self._lock:
                self._secrets.add(model.api_key)
        actor.binding = bind_runtime(store, model=model, roots=store.record.grants or [str(store.workspace)],
                                     output=store.record.output or str(store.workspace), permission_mode=store.record.permission_mode,
                                     on_event=lambda kind, payload: self._progress(actor.session_id, kind, payload), **self.runtime_options)
        try:
            self._register_browser_run(store.record.snapshot())
            browser_runtime.bind(self, actor.binding.runtime)
        except BaseException:
            self._close_binding(actor)
            raise
        return actor.binding

    def _work(self, actor):
        while True:
            with self._condition:
                command = None
                while command is None and not self._stopping:
                    state = self._read(actor.session_id)
                    command = next((item for item in actor.queue if item['operation'] != 'submit' or state['status'] not in _ACTIVE), None)
                    if command is None:
                        self._condition.wait()
                if self._stopping:
                    return
                actor.queue.remove(command)
                actor.busy, actor.active_request = True, command['request_id']
                self.journal.update(command['request_id'], 'running')
                self._emit('command_changed', actor.session_id, self.receipt(command['request_id']))
            execution_started = execution_failed = False
            try:
                if command['operation'] == 'permissions':
                    # 空闲会话调整权限无需初始化模型或发送模型请求。
                    if actor.binding is not None:
                        actor.binding.runtime.set_permission(command['payload']['mode'])
                        self._close_binding(actor)
                    else:
                        store = Session(self.root, actor.session_id)
                        store.record.apply(permission_mode=command['payload']['mode'])
                        store.commit()
                    with self._condition:
                        actor.last_error = None
                        self.journal.update(command['request_id'], 'succeeded', result={'permission_mode': command['payload']['mode']})
                    continue
                binding = self._bind(actor)
                state = binding.store.record
                operation, payload = command['operation'], command['payload']
                if operation in {'cancel', 'steer', 'resume'}:
                    if state.run_id != command['expected_run_id'] or state.status not in _ACTIVE:
                        raise ServiceError('stale_run', '排队期间运行已变化，原控制指令未执行。', 409)
                inbox = load_steering_inbox(binding.store, state.run_id if operation != 'submit' and state.run_id else None)
                control = RunControl(lambda kind, value: self._progress(actor.session_id, kind, value), inbox=inbox)
                with self._condition:
                    actor.control = control
                    if self._stopping:
                        control.cancel()
                if operation == 'submit':
                    action = lambda: binding.runner.start(payload['text'], on_registered=lambda run_id: self._registered(actor.session_id, command['request_id'], run_id))
                elif operation == 'approve':
                    self._validate_current_pending(command, binding.store)
                    action = lambda: binding.runner.confirm(payload['approve'])
                elif operation == 'answer':
                    self._validate_current_pending(command, binding.store)
                    action = lambda: binding.runner.answer(payload['text'])
                elif operation == 'cancel':
                    action = binding.runner.cancel
                elif operation == 'resume':
                    action = binding.runner.resume
                elif operation == 'steer':
                    control.request_steering(UserInput(payload['text']), message_id=command['request_id'])
                    action = binding.runner.steer
                else:
                    raise ServiceError('invalid_command', '操作不能进入运行队列。')
                if operation in {'resume', 'steer', 'approve', 'answer'}:
                    # 只有已核对当前运行/待处理调用的用户操作才能重新登记异常撤权后的任务。
                    self._register_browser_run(binding.store.record.snapshot())
                execution_started = True
                result = control.execute(action)
                with self._condition:
                    actor.last_error = None
                    self.scheduler.record_result(actor.session_id, binding.store.record)
                    self.journal.update(command['request_id'], 'succeeded', result=self.clean(result))
            except BaseException as exc:
                execution_failed = execution_started
                error = {'code': exc.code, 'message': exc.message} if isinstance(exc, ServiceError) else {
                    'code': 'execution_failed', 'message': '执行未完成，请检查会话状态和宿主日志；未自动重放。'}
                with self._condition:
                    actor.last_error = error
                    self.journal.update(command['request_id'], 'failed', error=error)
            finally:
                with self._condition:
                    if actor.binding is not None:
                        state = actor.binding.store.record
                        try:
                            browser_runtime.finished(self, actor.session_id, state.run_id, 'failed' if execution_failed else state.status)
                        except Exception:
                            actor.last_error = {'code': 'browser_cleanup_failed', 'message': '浏览器任务权限清理失败，已关闭连接；请核对页面后重新启动服务。'}
                            with suppress(Exception):
                                browser_runtime.close(self)
                    actor.busy, actor.active_request, actor.control = False, None, None
                    self._emit('session_changed', actor.session_id, {})
                    self._emit('command_changed', actor.session_id, self.receipt(command['request_id']))
                    self._condition.notify_all()

    def _validate_current_pending(self, command, store):
        """执行线程再次绑定具体待处理调用，队列中的旧审批不得作用于新调用。"""
        payload, state = command['payload'], store.record
        expected = 'awaiting_confirmation' if command['operation'] == 'approve' else 'awaiting_input'
        if state.status != expected or state.run_id != payload['run_id'] or not state.pending or state.pending[0]['id'] != payload['call_id']:
            raise ServiceError('stale_pending', '待处理请求已变化，原指令未执行。', 409)
        if command['operation'] == 'approve' and state.calls[payload['call_id']].get('digest') != payload['digest']:
            raise ServiceError('stale_approval', '审批资源摘要已变化，原指令未执行。', 409)

    @staticmethod
    def _close_binding(actor):
        if actor.binding is None:
            return
        binding, actor.binding = actor.binding, None
        try:
            binding.runtime.close()
        finally:
            client = getattr(binding.runner.model, 'client', None)
            if client is not None:
                client.close()

    def close(self):
        """显式停止宿主才取消运行；客户端断开不调用这里。"""
        with self._condition:
            if self._closed:
                return
            self._stopping = True
            for actor in self._actors.values():
                if actor.control is not None:
                    actor.control.cancel()
                for command in actor.queue:
                    self.journal.update(command['request_id'], 'interrupted', error={
                        'code': 'service_stopped', 'message': '服务已停止，排队消息未自动执行；恢复后请核对。'})
                actor.queue.clear()
            self._condition.notify_all()
        # 先等全部写入线程退出，随后逐个关闭组件；单个关闭异常不能泄漏宿主锁。
        self.scheduler.stop()
        for actor in self._actors.values():
            actor.thread.join()
        errors = []
        try:
            try:
                self.scheduler.reconcile()
            except Exception as exc:
                errors.append(exc)
            for actor in self._actors.values():
                try:
                    self._close_binding(actor)
                except Exception as exc:
                    errors.append(exc)
        finally:
            try:
                browser_runtime.close(self)
            except Exception as exc:
                errors.append(exc)
            finally:
                self._host.__exit__(None, None, None)
                self._closed = True
        if errors:
            raise RuntimeError('运行线程已停止，部分组件关闭异常；请检查宿主日志。') from errors[0]

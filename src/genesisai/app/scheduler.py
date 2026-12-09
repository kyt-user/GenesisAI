"""运行宿主内的持久调度：同规则单次占用，错过的触发合并补一次。"""

from contextlib import closing
import json
from pathlib import Path
import threading
import time

from genesisai.app.schedule_time import due_batch, format_time, initial_due, validate_timing
from genesisai.app.service_journal import ServiceError
from genesisai.shared.security import digest


OPERATIONS = {
    'schedule_create': {'name', 'text', 'scope', 'timing', 'enabled'},
    'schedule_update': {'schedule_id', 'definition'},
    'schedule_enabled': {'schedule_id', 'enabled'},
    'schedule_cancel': {'schedule_id', 'occurrence_id'},
}
_TERMINAL = {'completed', 'failed', 'partial', 'limit_reached', 'cancelled'}


class Scheduler:
    def __init__(self, service, *, clock=None):
        self.service, self.clock = service, clock or time.time
        self._stop = threading.Event()
        self.thread = None
        with closing(self.service.journal.connect()) as db, db:
            db.execute('CREATE TABLE IF NOT EXISTS schedules (id TEXT PRIMARY KEY, definition TEXT NOT NULL, revision INTEGER NOT NULL, next_due REAL, pending_first REAL, pending_last REAL, pending_count INTEGER NOT NULL, active TEXT, created REAL NOT NULL, updated REAL NOT NULL)')
            db.execute('CREATE TABLE IF NOT EXISTS schedule_runs (id TEXT PRIMARY KEY, schedule_id TEXT NOT NULL, definition TEXT NOT NULL, revision INTEGER NOT NULL, scheduled REAL NOT NULL, last_scheduled REAL NOT NULL, due_count INTEGER NOT NULL, session_id TEXT, request_id TEXT NOT NULL, status TEXT NOT NULL, run_id TEXT, result TEXT, error TEXT, created REAL NOT NULL, finished REAL)')
            db.execute("UPDATE schedule_runs SET status='unknown', error=? WHERE status IN ('dispatching','queued','running')",
                       (json.dumps({'code': 'host_restarted', 'message': '宿主曾中断；请核对会话并显式恢复或取消，不自动重放。'}, ensure_ascii=False),))

    def start(self):
        self.thread = threading.Thread(target=self._loop, name='genesis-scheduler')
        self.thread.start()

    def stop(self):
        self._stop.set()
        if self.thread:
            self.thread.join()

    def _loop(self):
        while not self._stop.is_set():
            try:
                self.tick()
            except Exception:
                # 固定诊断不包含配置和用户正文；下一次检查不会重放已占用的运行。
                with self.service._condition:
                    if not self.service._stopping:
                        self.service._emit('schedule_error', None, {'message': '调度检查未完成，请核对定时任务状态。'})
            self._stop.wait(.5)

    def _rows(self, query, values=()):
        with closing(self.service.journal.connect()) as db:
            return [dict(row) for row in db.execute(query, values)]

    def _rule(self, identity):
        if not isinstance(identity, str):
            raise ServiceError('schedule_missing', '定时任务不存在。', 404)
        rows = self._rows('SELECT * FROM schedules WHERE id=?', (identity,))
        if not rows:
            raise ServiceError('schedule_missing', '定时任务不存在。', 404)
        row = rows[0]
        row['definition'] = json.loads(row['definition'])
        return row

    def _save(self, rule):
        rule['updated'] = self.clock()
        with closing(self.service.journal.connect()) as db, db:
            db.execute('UPDATE schedules SET definition=?,revision=?,next_due=?,pending_first=?,pending_last=?,pending_count=?,active=?,updated=? WHERE id=?',
                       (json.dumps(rule['definition'], ensure_ascii=False), rule['revision'], rule['next_due'], rule['pending_first'], rule['pending_last'],
                        rule['pending_count'], rule['active'], rule['updated'], rule['id']))

    def _changed(self, identity):
        self.service._emit('schedule_changed', None, {'schedule_id': identity})

    def _definition(self, value):
        if not isinstance(value, dict) or set(value) != OPERATIONS['schedule_create']:
            raise ServiceError('invalid_schedule', '规则需要完整的 name/text/scope/timing/enabled，不能包含其他字段。')
        if not isinstance(value['name'], str) or not value['name'].strip() or len(value['name']) > 100:
            raise ServiceError('invalid_schedule', '名称须为 1 至 100 个字符。')
        if not isinstance(value['text'], str) or not value['text'].strip() or len(value['text']) > 100000:
            raise ServiceError('invalid_schedule', '任务目标须为 1 至 100000 个字符。')
        if type(value['enabled']) is not bool:
            raise ServiceError('invalid_schedule', '启用状态必须为布尔值。')
        scope = value['scope']
        if not isinstance(scope, dict) or set(scope) != {'workspace', 'permission_mode'}:
            raise ServiceError('invalid_schedule', '必须明确设置工作区和权限模式，不能继承已有会话授权。')
        if not isinstance(scope['workspace'], str) or not Path(scope['workspace']).is_absolute():
            raise ServiceError('invalid_schedule', '定时工作区必须是宿主绝对路径。')
        if not isinstance(scope['permission_mode'], str) or scope['permission_mode'] not in {'user', 'auto'}:
            raise ServiceError('invalid_schedule', '必须明确选择 user 或 auto 权限。')
        try:
            timing = validate_timing(value['timing'])
        except ValueError as exc:
            raise ServiceError('invalid_schedule', str(exc)) from exc
        workspace = self.service._workspace(scope['workspace'])
        return {'name': value['name'].strip(), 'text': value['text'], 'scope': {**scope, 'workspace': str(workspace)},
                'timing': timing, 'enabled': value['enabled']}

    def command(self, operation, payload, request_id):
        """由统一指令入口持锁调用；所有修改复用外层持久请求去重。"""
        now = self.clock()
        if operation == 'schedule_create':
            definition = self._definition(payload)
            identity = 'schedule_' + digest(request_id)[:16]
            next_due = initial_due(definition['timing'], now) if definition['enabled'] else None
            with closing(self.service.journal.connect()) as db, db:
                db.execute('INSERT INTO schedules VALUES(?,?,?,?,?,?,?,?,?,?)',
                           (identity, json.dumps(definition, ensure_ascii=False), 1, next_due, None, None, 0, None, now, now))
        else:
            identity = payload['schedule_id']
            rule = self._rule(identity)
            if operation == 'schedule_update':
                if rule['active']:
                    raise ServiceError('schedule_busy', '当前规则仍有活动或待核对运行；请先完成或取消。', 409)
                definition = self._definition(payload['definition'])
                if definition != rule['definition']:
                    changed = any(definition[key] != rule['definition'][key] for key in ('text', 'scope', 'timing'))
                    toggled = definition['enabled'] != rule['definition']['enabled']
                    rule.update(definition=definition, revision=rule['revision'] + int(changed))
                    if changed or toggled:
                        rule.update(next_due=initial_due(definition['timing'], now, reactivate=not changed) if definition['enabled'] else None,
                                    pending_first=None, pending_last=None, pending_count=0)
                    self._save(rule)
            elif operation == 'schedule_enabled':
                if type(payload['enabled']) is not bool:
                    raise ServiceError('invalid_schedule', '启用状态必须为布尔值。')
                if rule['definition']['enabled'] != payload['enabled']:
                    rule['definition']['enabled'] = payload['enabled']
                    rule.update(next_due=initial_due(rule['definition']['timing'], now, reactivate=True) if payload['enabled'] else None,
                                pending_first=None, pending_last=None, pending_count=0)
                    self._save(rule)
            elif operation == 'schedule_cancel':
                self._cancel(rule, payload['occurrence_id'], request_id)
        self._changed(identity)
        return {'schedule_id': identity, 'schedule': self.view(identity)}

    @staticmethod
    def _run_view(row):
        result = json.loads(row['result']) if row['result'] else {}
        return {'id': row['id'], 'schedule_id': row['schedule_id'], 'definition': json.loads(row['definition']), 'revision': row['revision'],
                'scheduled_at': format_time(row['scheduled']), 'last_scheduled_at': format_time(row['last_scheduled']),
                'due_count': row['due_count'], 'missed_count': row['due_count'] - 1,
                'status': row['status'], 'session_id': row['session_id'], 'run_id': row['run_id'], 'request_id': row['request_id'],
                'created_at': format_time(row['created']), 'finished_at': format_time(row['finished']),
                'answer': result.get('answer', ''), 'usage': result.get('usage', {}),
                'error': json.loads(row['error']) if row['error'] else None}

    def runs(self, identity):
        self._rule(identity)
        return [self._run_view(row) for row in self._rows('SELECT * FROM schedule_runs WHERE schedule_id=? ORDER BY created DESC,rowid DESC LIMIT 100', (identity,))]

    def view(self, identity):
        rule = self._rule(identity)
        rows = self._rows('SELECT * FROM schedule_runs WHERE schedule_id=? ORDER BY created DESC,rowid DESC LIMIT 1', (identity,))
        latest = self._run_view(rows[0]) if rows else None
        active = self._run_view(self._rows('SELECT * FROM schedule_runs WHERE id=?', (rule['active'],))[0]) if rule['active'] else None
        if active:
            status = active['status'] if active['status'] in {'awaiting_confirmation', 'awaiting_input'} else 'blocked' if active['status'] in {'unknown', 'interrupted'} else 'running'
        else:
            status = 'disabled' if not rule['definition']['enabled'] else 'ready' if rule['next_due'] is not None or rule['pending_count'] else latest['status'] if latest and latest['status'] in _TERMINAL else 'completed'
        return {**rule['definition'], 'id': identity, 'revision': rule['revision'], 'next_at': format_time(rule['next_due']),
                'pending_count': rule['pending_count'], 'pending_first_at': format_time(rule['pending_first']),
                'pending_last_at': format_time(rule['pending_last']), 'status': status, 'active_occurrence': active,
                'last_run': latest, 'created_at': format_time(rule['created']), 'updated_at': format_time(rule['updated'])}

    def list(self):
        return [self.view(row['id']) for row in self._rows('SELECT id FROM schedules ORDER BY created DESC,rowid DESC')]

    def _update_run(self, occurrence, status, *, result=None, error=None, run_id=None):
        prior = self._rows('SELECT status,result,error,run_id FROM schedule_runs WHERE id=?', (occurrence,))[0]
        encoded = json.dumps(self.service.clean(result), ensure_ascii=False) if result is not None else None
        encoded_error = json.dumps(self.service.clean(error), ensure_ascii=False) if error else None
        if prior == {'status': status, 'result': encoded, 'error': encoded_error, 'run_id': run_id}:
            return False
        with closing(self.service.journal.connect()) as db, db:
            db.execute('UPDATE schedule_runs SET status=?,result=?,error=?,run_id=?,finished=? WHERE id=?',
                       (status, encoded, encoded_error, run_id, self.clock() if status in _TERMINAL else None, occurrence))
        return True

    def _refresh(self, rule):
        if not rule['active']:
            return False
        row = self._rows('SELECT * FROM schedule_runs WHERE id=?', (rule['active'],))[0]
        if row['status'] in _TERMINAL:
            rule['active'] = None
            self._save(rule)
            return True
        if not row['session_id']:
            return False
        state = self.service._read(row['session_id'])
        actor = self.service._actors.get(row['session_id'])
        try:
            receipt = self.service.journal.receipt(row['request_id'])
        except ServiceError as exc:
            if exc.code != 'request_missing':
                raise
            receipt = {'status': 'interrupted', 'error': None}
        status, error = state['status'], None
        if status in _TERMINAL and not (actor and actor.busy):
            pass
        elif status in {'awaiting_confirmation', 'awaiting_input', 'interrupted'}:
            pass
        elif actor and (actor.busy or actor.queue):
            status = 'running' if state['run_id'] else 'queued'
        elif receipt['status'] == 'failed':
            status, error = 'failed', receipt['error']
        else:
            status, error = 'unknown', {'code': 'execution_unknown', 'message': '运行未结束且宿主没有活动执行者；请显式恢复或取消。'}
        result = {key: state[key] for key in ('answer', 'usage')}
        changed = self._update_run(row['id'], status, result=result, error=error, run_id=state['run_id'])
        if status in _TERMINAL:
            rule['active'] = None
            self._save(rule)
            changed = True
        return changed

    def registered(self, request_id, run_id):
        """运行登记时绑定编号，后来复用同一会话的新任务不能改写历史。"""
        with self.service._condition, closing(self.service.journal.connect()) as db, db:
            db.execute('UPDATE schedule_runs SET run_id=?,status=? WHERE request_id=?', (run_id, 'running', request_id))

    def record_result(self, session_id, state):
        """在会话写入者返回之前保存本次实际结果，审批和回答沿用同一运行。"""
        rows = self._rows('SELECT * FROM schedule_runs WHERE session_id=? AND run_id=? AND id IN (SELECT active FROM schedules)',
                          (session_id, state.run_id))
        for row in rows:
            if self._update_run(row['id'], state.status, result={'answer': state.answer, 'usage': state.usage}, run_id=state.run_id):
                self._changed(row['schedule_id'])

    def _launch(self, rule):
        occurrence = 'occurrence_' + digest([rule['id'], rule['revision'], rule['pending_first']])[:24]
        request_id = 'scheduled-submit.' + occurrence
        now = self.clock()
        with closing(self.service.journal.connect()) as db, db:
            db.execute('INSERT INTO schedule_runs VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                       (occurrence, rule['id'], json.dumps(rule['definition'], ensure_ascii=False), rule['revision'], rule['pending_first'], rule['pending_last'],
                        rule['pending_count'], None, request_id, 'dispatching', None, None, None, now, None))
            db.execute('UPDATE schedules SET active=?,pending_first=NULL,pending_last=NULL,pending_count=0,updated=? WHERE id=?',
                       (occurrence, now, rule['id']))
        rule.update(active=occurrence, pending_first=None, pending_last=None, pending_count=0)
        try:
            definition = rule['definition']
            created = self.service.submit({'request_id': 'scheduled-create.' + occurrence, 'operation': 'create_session',
                                           'payload': definition['scope']})
            session_id = created['result']['session_id']
            with closing(self.service.journal.connect()) as db, db:
                db.execute('UPDATE schedule_runs SET session_id=? WHERE id=?', (session_id, occurrence))
            self.service.submit({'request_id': request_id, 'operation': 'submit', 'session_id': session_id,
                                 'payload': {'text': definition['text']}})
            self._update_run(occurrence, 'queued')
        except ServiceError as exc:
            # 500 可能发生在指令已入队之后，不能释放占用后自动重复提交。
            self._update_run(occurrence, 'unknown' if exc.status >= 500 else 'failed', error={'code': exc.code, 'message': exc.message})
            if exc.status < 500:
                rule['active'] = None
                self._save(rule)
        except Exception:
            self._update_run(occurrence, 'unknown', error={'code': 'dispatch_unknown', 'message': '提交结果尚未确认，禁止自动重放；请核对运行记录。'})

    def tick(self):
        """可注入时钟验收；正式宿主由单个线程调用，不在界面进程中调度。"""
        with self.service._condition:
            if self.service._stopping:
                return
            now = self.clock()
            for row in self._rows('SELECT id FROM schedules ORDER BY created,rowid'):
                rule = self._rule(row['id'])
                changed = self._refresh(rule)
                if rule['definition']['enabled']:
                    # 同一定义版本去重；用户明确修改后的新时间不被旧版本覆盖。
                    covered = self._rows('SELECT MAX(last_scheduled) AS latest FROM schedule_runs WHERE schedule_id=? AND revision=?', (rule['id'], rule['revision']))[0]['latest']
                    if covered is not None and rule['next_due'] is not None and rule['next_due'] <= covered:
                        _, _, rule['next_due'] = due_batch(rule['definition']['timing'], rule['next_due'], covered)
                        self._save(rule)
                        changed = True
                    last, count, following = due_batch(rule['definition']['timing'], rule['next_due'], now)
                    if count:
                        if not rule['pending_count']:
                            rule['pending_first'] = rule['next_due']
                        rule.update(pending_count=rule['pending_count'] + count, pending_last=last, next_due=following)
                        self._save(rule)
                        changed = True
                    if not rule['active'] and rule['pending_count']:
                        self._launch(rule)
                        changed = True
                if changed:
                    self._changed(rule['id'])

    def reconcile(self):
        """宿主退出时只保存真实最终状态，不检查或触发未来任务。"""
        with self.service._condition:
            for row in self._rows('SELECT id FROM schedules WHERE active IS NOT NULL'):
                rule = self._rule(row['id'])
                if self._refresh(rule):
                    self._changed(rule['id'])

    def _cancel(self, rule, occurrence, request_id):
        if self._refresh(rule):
            self._changed(rule['id'])
        if not isinstance(occurrence, str) or rule['active'] != occurrence:
            raise ServiceError('stale_occurrence', '此定时运行已结束或已改变，请刷新后操作。', 409)
        row = self._rows('SELECT * FROM schedule_runs WHERE id=?', (occurrence,))[0]
        payload = None
        if row['session_id']:
            state = self.service._read(row['session_id'])
            actor = self.service._actors.get(row['session_id'])
            if actor and any(item['request_id'] == row['request_id'] for item in actor.queue):
                operation, payload = 'queue_remove', {'request_id': row['request_id']}
            elif state['status'] in {'running', 'interrupted', 'awaiting_confirmation', 'awaiting_input'}:
                operation, payload = 'cancel', {'run_id': state['run_id']}
            elif actor and actor.busy:
                raise ServiceError('run_not_ready', '运行正在准备，请稍后取消。', 409)
        if payload is not None:
            self.service.submit({'request_id': 'schedule-cancel.' + digest(request_id)[:32], 'operation': operation,
                                 'session_id': row['session_id'], 'payload': payload})
            if operation == 'cancel':
                return
        self._update_run(occurrence, 'cancelled', error={'code': 'user_cancelled', 'message': '用户取消该次定时运行；现有文件保留。'}, run_id=row['run_id'])
        rule['active'] = None
        self._save(rule)

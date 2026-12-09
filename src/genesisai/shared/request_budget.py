"""父任务与子 Skill 共用的持久预算账本，跨进程原子预留与幂等结算。"""
from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
import math
import sqlite3
import time


class BudgetConflict(ValueError):
    """同一预算或调用标识被赋予不同的含义。"""


class SharedBudget:
    """只保存额度和计数，不保存请求正文、凭据或模型输出。"""

    def __init__(self, path):
        self.path = Path(path).resolve()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connection() as db:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS budget_scopes (
                    id TEXT PRIMARY KEY, parent TEXT REFERENCES budget_scopes(id),
                    token_limit INTEGER, request_limit INTEGER, tool_limit INTEGER, deadline REAL,
                    charged_tokens INTEGER NOT NULL DEFAULT 0, requests INTEGER NOT NULL DEFAULT 0,
                    tools INTEGER NOT NULL DEFAULT 0, own_tools INTEGER NOT NULL DEFAULT 0,
                    unknown_usage_calls INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS budget_ancestry (
                    descendant TEXT NOT NULL, ancestor TEXT NOT NULL,
                    PRIMARY KEY (descendant, ancestor)
                );
                CREATE TABLE IF NOT EXISTS model_reservations (
                    scope TEXT NOT NULL, id TEXT NOT NULL, reserved INTEGER NOT NULL,
                    state TEXT NOT NULL, actual INTEGER,
                    PRIMARY KEY (scope, id)
                );
                CREATE TABLE IF NOT EXISTS tool_claims (
                    scope TEXT NOT NULL, id TEXT NOT NULL,
                    PRIMARY KEY (scope, id)
                );
                CREATE TABLE IF NOT EXISTS budget_pauses (
                    scope TEXT NOT NULL, paused_at REAL NOT NULL, duration REAL NOT NULL,
                    PRIMARY KEY (scope, paused_at)
                );
                CREATE TABLE IF NOT EXISTS budget_closures (
                    scope TEXT PRIMARY KEY, reason TEXT NOT NULL, closed_at REAL NOT NULL
                );
            ''')

    @contextmanager
    def _connection(self):
        db = sqlite3.connect(self.path, timeout=30, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA busy_timeout=30000')
        db.execute('PRAGMA foreign_keys=ON')
        try:
            yield db
        finally:
            db.close()

    @contextmanager
    def _transaction(self):
        with self._connection() as db:
            db.execute('BEGIN IMMEDIATE')
            try:
                yield db
                db.commit()
            except BaseException:
                db.rollback()
                raise

    @staticmethod
    def _identity(value):
        if type(value) is not str or not value:
            raise ValueError('预算和调用标识必须为非空字符串')

    @staticmethod
    def _amount(value, name, *, optional=False):
        if optional and value is None:
            return
        if type(value) is not int or value < 0:
            raise ValueError(name + ' 必须为非负整数')

    def create_scope(self, identity, *, parent=None, tokens=None, requests=None, tools=None,
                     deadline=None, initial=None):
        """创建运行范围；已有范围只核验身份，绝不以会话快照重置实时计数。"""
        self._identity(identity)
        for name, value in (('tokens', tokens), ('requests', requests), ('tools', tools)):
            self._amount(value, name, optional=True)
        if deadline is not None and (type(deadline) not in (int, float) or not math.isfinite(deadline)):
            raise ValueError('预算时限必须为有限绝对时间')
        initial = initial or {}
        charged = initial.get('charged_tokens', 0)
        used_requests = initial.get('requests', 0)
        used_tools = initial.get('tools', 0)
        unknown = initial.get('unknown_usage_calls', 0)
        for value in (charged, used_requests, used_tools, unknown):
            self._amount(value, '初始计数')
        with self._transaction() as db:
            old = db.execute('SELECT * FROM budget_scopes WHERE id=?', (identity,)).fetchone()
            if old is not None:
                if tuple(old[key] for key in ('parent', 'token_limit', 'request_limit', 'tool_limit', 'deadline')) != (parent, tokens, requests, tools, deadline):
                    raise BudgetConflict('预算范围标识已用于其它额度或父范围')
                return self._snapshot(db, identity)
            if parent is not None:
                self._identity(parent)
                if db.execute('SELECT 1 FROM budget_scopes WHERE id=?', (parent,)).fetchone() is None:
                    raise BudgetConflict('父预算范围不存在，禁止创建脱离父任务的额度')
                if any((charged, used_requests, used_tools, unknown)):
                    raise BudgetConflict('新的子预算范围不能携带未登记的历史支出')
            db.execute('INSERT INTO budget_scopes VALUES (?,?,?,?,?,?,?,?,?,?,?)',
                       (identity, parent, tokens, requests, tools, deadline, charged, used_requests,
                        used_tools, used_tools, unknown))
            db.execute('INSERT INTO budget_ancestry VALUES (?,?)', (identity, identity))
            if parent is not None:
                db.execute('INSERT INTO budget_ancestry SELECT ?, ancestor FROM budget_ancestry WHERE descendant=?',
                           (identity, parent))
            return self._snapshot(db, identity)

    @staticmethod
    def _scopes(db, identity):
        scopes = db.execute('SELECT s.*, c.reason AS closed_reason FROM budget_scopes s JOIN budget_ancestry a ON a.ancestor=s.id LEFT JOIN budget_closures c ON c.scope=s.id WHERE a.descendant=?',
                            (identity,)).fetchall()
        if not scopes:
            raise BudgetConflict('预算范围不存在')
        return scopes

    def _snapshot(self, db, identity):
        scopes = self._scopes(db, identity)
        own = next(scope for scope in scopes if scope['id'] == identity)
        pending = db.execute('SELECT r.scope, r.id, r.reserved FROM model_reservations r JOIN budget_ancestry a ON a.descendant=r.scope WHERE a.ancestor=? AND r.state=?',
                             (identity, 'pending')).fetchall()
        usage = db.execute('SELECT COALESCE(SUM(CASE WHEN r.state=\'settled\' THEN r.actual ELSE 0 END),0) AS known, COALESCE(SUM(CASE WHEN r.state!=\'settled\' THEN r.reserved ELSE 0 END),0) AS retained FROM model_reservations r JOIN budget_ancestry a ON a.descendant=r.scope WHERE a.ancestor=?', (identity,)).fetchone()
        deadlines = [scope['deadline'] for scope in scopes if scope['deadline'] is not None]
        return {'requests': own['requests'], 'charged_tokens': own['charged_tokens'],
                'tools': own['tools'], 'own_tools': own['own_tools'],
                'unknown_usage_calls': own['unknown_usage_calls'],
                'known_usage_tokens': usage['known'], 'retained_tokens': usage['retained'],
                'baseline_tokens': own['charged_tokens'] - usage['known'] - usage['retained'],
                'closed_by': next((scope['id'] for scope in scopes if scope['closed_reason'] is not None), None),
                'pending': {row['scope'] + '/' + row['id']: row['reserved'] for row in pending},
                'deadline': min(deadlines) if deadlines else None,
                'token_limit': own['token_limit'], 'request_limit': own['request_limit'],
                'tool_limit': own['tool_limit']}

    def snapshot(self, identity):
        with self._transaction() as db:
            return self._snapshot(db, identity)

    @staticmethod
    def _blocked(scopes, now, *, tokens=0, model=False, tool=False):
        for scope in scopes:
            if scope['closed_reason'] is not None:
                return scope['id'], 'closed'
            if scope['deadline'] is not None and now >= scope['deadline']:
                return scope['id'], 'deadline'
            if model and scope['token_limit'] is not None and scope['charged_tokens'] + tokens > scope['token_limit']:
                return scope['id'], 'tokens'
            if model and scope['request_limit'] is not None and scope['requests'] >= scope['request_limit']:
                return scope['id'], 'requests'
            if tool and scope['tool_limit'] is not None and scope['tools'] >= scope['tool_limit']:
                return scope['id'], 'tools'
        return None

    def reserve(self, scope, identity, tokens):
        """每个实际模型尝试只获一次发送资格；重复标识不能再次付费调用。"""
        self._identity(identity)
        self._amount(tokens, '预留额度')
        with self._transaction() as db:
            scopes = self._scopes(db, scope)
            old = db.execute('SELECT * FROM model_reservations WHERE scope=? AND id=?', (scope, identity)).fetchone()
            if old is not None:
                if old['reserved'] != tokens:
                    raise BudgetConflict('同一模型调用标识已用于不同预留额度')
                return {**self._snapshot(db, scope), 'allowed': False, 'reason': 'duplicate_request', 'blocking_scope': scope}
            blocked = self._blocked(scopes, time.time(), tokens=tokens, model=True)
            if blocked:
                return {**self._snapshot(db, scope), 'allowed': False, 'blocking_scope': blocked[0], 'reason': blocked[1]}
            db.execute('INSERT INTO model_reservations VALUES (?,?,?,?,NULL)', (scope, identity, tokens, 'pending'))
            db.execute('UPDATE budget_scopes SET charged_tokens=charged_tokens+?, requests=requests+1 WHERE id IN (SELECT ancestor FROM budget_ancestry WHERE descendant=?)',
                       (tokens, scope))
            return {**self._snapshot(db, scope), 'allowed': True, 'reason': None, 'blocking_scope': None}

    def settle(self, scope, identity, actual):
        """实际用量只结算一次；缺失用量不释放预留，重复结算不能退款。"""
        self._amount(actual, '实际用量', optional=True)
        with self._transaction() as db:
            row = db.execute('SELECT * FROM model_reservations WHERE scope=? AND id=?', (scope, identity)).fetchone()
            if row is None:
                raise BudgetConflict('不能结算未登记的模型请求')
            if row['state'] != 'pending':
                if row['actual'] != actual:
                    raise BudgetConflict('模型请求已有不同的最终用量，禁止重复修改预算')
                return self._snapshot(db, scope)
            delta = 0 if actual is None else actual - row['reserved']
            db.execute('UPDATE model_reservations SET state=?, actual=? WHERE scope=? AND id=?',
                       ('unknown' if actual is None else 'settled', actual, scope, identity))
            db.execute('UPDATE budget_scopes SET charged_tokens=charged_tokens+?, unknown_usage_calls=unknown_usage_calls+? WHERE id IN (SELECT ancestor FROM budget_ancestry WHERE descendant=?)',
                       (delta, int(actual is None), scope))
            return self._snapshot(db, scope)

    def claim_tool(self, scope, identity):
        """沿 Runner 现有首次尝试计数语义扣额度，确认或恢复同一调用不重复扣。"""
        self._identity(identity)
        with self._transaction() as db:
            scopes = self._scopes(db, scope)
            blocked = self._blocked(scopes, time.time())
            if blocked:
                return {**self._snapshot(db, scope), 'allowed': False, 'reused': False, 'reason': blocked[1], 'blocking_scope': blocked[0]}
            if db.execute('SELECT 1 FROM tool_claims WHERE scope=? AND id=?', (scope, identity)).fetchone():
                return {**self._snapshot(db, scope), 'allowed': True, 'reused': True, 'reason': None}
            blocked = self._blocked(scopes, time.time(), tool=True)
            if blocked:
                return {**self._snapshot(db, scope), 'allowed': False, 'reused': False, 'reason': blocked[1], 'blocking_scope': blocked[0]}
            db.execute('INSERT INTO tool_claims VALUES (?,?)', (scope, identity))
            db.execute('UPDATE budget_scopes SET tools=tools+1 WHERE id IN (SELECT ancestor FROM budget_ancestry WHERE descendant=?)', (scope,))
            db.execute('UPDATE budget_scopes SET own_tools=own_tools+1 WHERE id=?', (scope,))
            return {**self._snapshot(db, scope), 'allowed': True, 'reused': False, 'reason': None}

    def close_scope(self, scope, reason):
        """终态和切换任务封口所有后代；已预留请求仍须结算，不能退款重置。"""
        self._identity(reason)
        with self._transaction() as db:
            self._scopes(db, scope)
            db.execute('INSERT OR IGNORE INTO budget_closures VALUES (?,?,?)', (scope, reason, time.time()))
            return self._snapshot(db, scope)

    def resume_clock(self, scope, paused_at, resumed_at):
        """仅明确的用户等待补回时限；会话提交失败后重试不能重复延长。"""
        if any(type(value) not in (int, float) or not math.isfinite(value) for value in (paused_at, resumed_at)):
            raise ValueError('等待时间必须为有限时间戳')
        with self._transaction() as db:
            self._scopes(db, scope)
            row = db.execute('SELECT duration FROM budget_pauses WHERE scope=? AND paused_at=?', (scope, paused_at)).fetchone()
            duration = row['duration'] if row is not None else max(0, resumed_at - paused_at)
            if row is None:
                db.execute('INSERT INTO budget_pauses VALUES (?,?,?)', (scope, paused_at, duration))
                db.execute('UPDATE budget_scopes SET deadline=deadline+? WHERE id=? AND deadline IS NOT NULL', (duration, scope))
            return {**self._snapshot(db, scope), 'resumed_seconds': duration}

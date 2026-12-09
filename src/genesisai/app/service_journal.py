"""运行服务的请求回执与广播事件，不复制会话业务状态。"""

from contextlib import closing
import json
from pathlib import Path
import sqlite3
import time

from genesisai.shared.security import digest


class ServiceError(Exception):
    """允许交付给客户端的固定错误说明。"""

    def __init__(self, code, message, status=400):
        super().__init__(message)
        self.code, self.message, self.status = code, message, status


class ServiceJournal:
    def __init__(self, root):
        self.path = Path(root) / 'service' / 'journal.sqlite3'
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self.connect()) as db, db:
            db.execute('CREATE TABLE IF NOT EXISTS requests (id TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, command TEXT NOT NULL, status TEXT NOT NULL, session_id TEXT, result TEXT, error TEXT, created REAL NOT NULL, updated REAL NOT NULL)')
            db.execute('CREATE TABLE IF NOT EXISTS events (seq INTEGER PRIMARY KEY AUTOINCREMENT, type TEXT NOT NULL, session_id TEXT, payload TEXT NOT NULL, created REAL NOT NULL)')
            db.execute("UPDATE requests SET status='interrupted', error=?, updated=? WHERE status IN ('accepted','queued','running')",
                       (json.dumps({'code': 'service_restarted', 'message': '服务曾中断；请核对会话和执行结果后显式恢复，不自动重放。'}, ensure_ascii=False), time.time()))

    def connect(self):
        db = sqlite3.connect(self.path, timeout=15)
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA synchronous=FULL')
        return db

    def claim(self, command):
        fingerprint = digest(command)
        with closing(self.connect()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT * FROM requests WHERE id=?', (command['request_id'],)).fetchone()
            if row:
                if row['fingerprint'] != fingerprint:
                    raise ServiceError('request_conflict', '该请求编号已用于不同内容。', 409)
                return False
            now = time.time()
            db.execute('INSERT INTO requests VALUES(?,?,?,?,?,?,?,?,?)',
                       (command['request_id'], fingerprint, json.dumps(command, ensure_ascii=False), 'accepted',
                        command.get('session_id'), None, None, now, now))
            return True

    def update(self, request_id, status, *, session_id=None, result=None, error=None):
        with closing(self.connect()) as db, db:
            db.execute('UPDATE requests SET status=?, session_id=COALESCE(?,session_id), result=?, error=?, updated=? WHERE id=?',
                       (status, session_id, json.dumps(result, ensure_ascii=False) if result is not None else None,
                        json.dumps(error, ensure_ascii=False) if error else None, time.time(), request_id))

    def receipt(self, request_id):
        with closing(self.connect()) as db:
            row = db.execute('SELECT * FROM requests WHERE id=?', (request_id,)).fetchone()
        if not row:
            raise ServiceError('request_missing', '请求不存在。', 404)
        return {'request_id': row['id'], 'status': row['status'], 'session_id': row['session_id'],
                'result': json.loads(row['result']) if row['result'] else None,
                'error': json.loads(row['error']) if row['error'] else None}

    def emit(self, kind, session_id, payload):
        with closing(self.connect()) as db, db:
            cursor = db.execute('INSERT INTO events(type,session_id,payload,created) VALUES(?,?,?,?)',
                                (kind, session_id, json.dumps(payload, ensure_ascii=False), time.time()))
            return cursor.lastrowid

    def version(self):
        with closing(self.connect()) as db:
            return db.execute('SELECT COALESCE(MAX(seq),0) FROM events').fetchone()[0]

    def events(self, after, session_id=None):
        with closing(self.connect()) as db:
            rows = db.execute('SELECT * FROM events WHERE seq>? ORDER BY seq LIMIT 1000', (after,)).fetchall()
        return [{'seq': row['seq'], 'type': row['type'], 'session_id': row['session_id'],
                 'payload': json.loads(row['payload']), 'time': row['created']}
                for row in rows if session_id is None or row['session_id'] in {None, session_id}]

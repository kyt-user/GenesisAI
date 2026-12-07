"""Project-scoped reads, revisioned knowledge, and exact history references."""

import json
from pathlib import Path
import re
from genesisai.core.persistence.database import Database, encode
from genesisai.core.memory.invalidation import invalidate_sources
from genesisai.core.memory.scope import CodeScope
from genesisai.core.memory import history
from genesisai.shared.messages import content_text

class MemoryService:
    def __init__(self, session, code_scope=None):
        self.session = session
        self.database = session.database
        self.project_id = session.record.project_id
        self.workspace_id = session.record.workspace_id
        self.code_scope = code_scope or CodeScope(
            session.workspace, [*session.record.grants, session.record.output]
        )

    def search(self, query=None, *, corpus="all", limit=8, offset=0, start_time=None,
               end_time=None, session_id=None, run_id=None, task_id=None, current_session_first=True, snapshot=None):
        if query is not None and (not isinstance(query, str) or len(query) > 4000):
            raise ValueError("搜索词必须是最多 4000 字符的文本")
        filtered = any(value is not None for value in (start_time, end_time, session_id, run_id, task_id))
        if filtered and corpus != "history":
            raise ValueError("日期、会话、运行和任务筛选仅用于 corpus=history")
        if snapshot is not None and corpus not in {"all", "history"}:
            raise ValueError("snapshot 仅用于 all 或 history 中的历史部分")
        if snapshot is not None and (type(snapshot) is not int or snapshot < 0):
            raise ValueError("snapshot 必须是非负整数历史水位")
        if not (query or "").strip() and not filtered:
            raise ValueError("必须提供搜索词或历史筛选条件")
        if corpus not in {"all", "history", "project", "code"}:
            raise ValueError("Unknown search corpus")
        if type(limit) is not int or not 1 <= limit <= 101 or type(offset) is not int or offset < 0:
            raise ValueError('Invalid search range')
        if type(current_session_first) is not bool:
            raise ValueError("current_session_first 必须是布尔值")
        scopes = "d.project_id=? AND (d.workspace_id=? OR d.workspace_id IS NULL)"
        args = [self.project_id, self.workspace_id]
        # 历史索引必须与当前权威事件及其会话范围一致，不能只相信派生索引。
        scopes += " AND (d.kind != 'history' OR (e.kind='message' AND s.project_id=? AND s.workspace_id=?))"
        args.extend((self.project_id, self.workspace_id))
        if corpus in {"all", "code"} and not self.code_scope.unrestricted:
            allowed, paths = self.code_scope.sql("d.title")
            scopes += f" AND (d.kind != 'code' OR ({allowed}))"
            args.extend(paths)
        if corpus != "all":
            scopes += " AND d.kind=?"
            args.append({"project": "note"}.get(corpus, corpus))
        conditions, values = history.filters(self, start_time=start_time, end_time=end_time,
                                            session_id=session_id, run_id=run_id, task_id=task_id)
        for condition in conditions:
            scopes += " AND " + condition
        args.extend(values)
        if snapshot is not None:
            scopes += " AND (d.kind!='history' OR e.rowid<=?)"
            args.append(snapshot)
        terms = re.findall(r"[A-Za-z0-9_./\\-]+|[\u3400-\u9fff]+", query or "")
        long = [t for t in terms if len(t) >= 3]
        # 中文长词同时检索相邻三字片段。
        for term in list(long):
            if re.fullmatch(r"[\u3400-\u9fff]+", term) and len(term) > 3:
                long.extend(
                    term[i : i + 3] for i in range(0, len(term) - 2, 2)
                )
        joins = " LEFT JOIN events e ON d.kind='history' AND e.id=d.id LEFT JOIN sessions s ON s.id=e.session_id "
        leading = []
        rank = "(0+0)"
        if long:
            expression = " OR ".join(
                '"' + t.replace('"', '""') + '"' for t in dict.fromkeys(long)
            )
            joins += " LEFT JOIN (SELECT id,bm25(search_fts) AS score FROM search_fts WHERE search_fts MATCH ?) f ON f.id=d.id "
            leading.append(expression)
            rank = "COALESCE(f.score,1000000)"
        if terms:
            predicates = " OR ".join(
                "(instr(lower(d.title),lower(?))>0 OR instr(lower(d.body),lower(?))>0)"
                for _ in terms
            )
            values = [value for term in terms for value in (term, term)]
            scopes += " AND (" + ("f.id IS NOT NULL OR " if long else "") + predicates + ")"
            args.extend(values)
        elif (query or "").strip():
            raise ValueError("搜索词需要包含可检索的文字、数字或路径")
        ordering = []
        if current_session_first:
            ordering.append("CASE WHEN e.session_id=? THEN 0 ELSE 1 END")
            args.append(self.session.id)
        ordering.extend((rank, "COALESCE(e.created,0) DESC", "COALESCE(e.seq,0) DESC", "d.id"))
        # 全文与短词命中先合并到同一条 SQL，再排序分页，避免重复结果挤占页数。
        found = self.database.rows(
            "SELECT d.*,e.session_id,e.run_id,e.seq,e.created,e.payload AS event_payload FROM search_documents d "
            + joins + " WHERE " + scopes + " ORDER BY " + ",".join(ordering) + " LIMIT ? OFFSET ?",
            (*leading, *args, limit, offset),
        )
        results = []
        for row in found:
            item = dict(
                ref=row["id"],
                kind=row["kind"],
                title=row["title"],
                excerpt=self._excerpt(row["body"], terms),
                workspace_id=row["workspace_id"],
            )
            if row["kind"] == "history":
                item.update({key: row[key] for key in ("session_id", "run_id", "seq", "created")})
                item["role"] = json.loads(row["event_payload"]).get("role")
            if row["kind"] == "note":
                note = self.database.rows(
                    "SELECT status,revision FROM notes WHERE id=?", (row["id"],)
                )
                if note:
                    item.update(note[0])
            results.append(item)
        return results

    @staticmethod
    def _excerpt(body, terms):
        positions = [body.lower().find(t.lower()) for t in terms]
        start = max(0, min((p for p in positions if p >= 0), default=0) - 120)
        return body[start : start + 1200]

    def read(self, ref, *, offset=0, limit=200000, revision=None, view='record', page_tokens=None,
             before=None, after=None, cursor_seq=None, end_seq=None):
        if view == 'conversation':
            if revision is not None or offset != 0 or limit != 200000:
                raise ValueError('conversation 使用消息游标，不接受 revision、offset 或 limit')
            return history.conversation(self, ref, before=2 if before is None else before,
                                        after=2 if after is None else after, cursor_seq=cursor_seq,
                                        end_seq=end_seq, page_tokens=page_tokens)
        if view not in {'record', 'content'}:
            raise ValueError('memory_read view 必须为 record、content 或 conversation')
        if any(value is not None for value in (before, after, cursor_seq, end_seq)):
            raise ValueError('相邻消息参数仅用于 view=conversation')
        if (
            type(offset) is not int
            or offset < 0
            or type(limit) is not int
            or not 1 <= limit <= 200000
        ):
            raise ValueError("Invalid read range")
        if page_tokens is not None and (type(page_tokens) is not int or page_tokens < 1):
            raise ValueError('Invalid page token budget')
        scope = (ref, self.project_id, self.workspace_id)
        notes = self.database.rows(
            "SELECT * FROM notes WHERE id=? AND project_id=? AND (workspace_id=? OR workspace_id IS NULL)",
            scope,
        )
        events = self.database.rows(
            "SELECT e.* FROM events e JOIN sessions s ON e.session_id=s.id WHERE e.id=? AND s.project_id=? AND s.workspace_id=?",
            scope,
        )
        allowed, paths = self.code_scope.sql("path")
        files = self.database.rows(
            f"SELECT * FROM file_snapshots WHERE id=? AND project_id=? AND workspace_id=? AND ({allowed})",
            (*scope, *paths),
        )
        if notes:
            note = notes[0]
            if revision is not None and (type(revision) is not int or revision < 1):
                raise ValueError("Invalid memory revision")
            versions = self.database.rows(
                "SELECT payload FROM note_versions WHERE note_id=? AND revision=?",
                (ref, revision or note["revision"]),
            )
            if not versions:
                raise ValueError("知识版本不存在")
            note = json.loads(versions[0]["payload"])
            body = note["body"]
            metadata = {
                k: note[k]
                for k in (
                    "revision",
                    "status",
                    "kind",
                    "updated",
                    "sources",
                    "source_versions",
                )
            }
            if 'body_reference' in note:
                metadata['body_reference'] = note['body_reference']
        elif events:
            event = events[0]
            body = event["payload"]
            metadata = {k: event[k] for k in ("session_id", "seq", "run_id", "created")}
            metadata.update(kind='history', view=view)
            if view == 'content':
                message = json.loads(body)
                if event['kind'] != 'message' or message.get('role') != 'user':
                    raise ValueError('content 视图只读取用户消息原文')
                body = content_text(message.get('content'))
                metadata.update(role='user', view='content', total_chars=len(body))
        elif files:
            row = files[0]
            body = row["body"]
            current = self.database.rows(
                "SELECT digest FROM files f WHERE workspace_id=? AND path=? "
                "AND NOT EXISTS (SELECT 1 FROM index_dirty d WHERE d.workspace_id=f.workspace_id AND d.path=f.path)",
                (self.workspace_id, row["path"]),
            )
            metadata = {
                "kind": "code",
                "historical_snapshot": True,
                "path": row["path"],
                "sha256": row["digest"],
                "current": bool(current and current[0]["digest"] == row["digest"]),
            }
        else:
            raise ValueError("引用不存在或不属于当前工作区")
        if revision is not None and not notes:
            raise ValueError("Only knowledge entries have revision numbers")
        if view == 'content' and not events:
            raise ValueError('content 视图只读取用户消息原文')
        def page(count):
            value = {**metadata, 'ref': ref, 'text': body[offset:offset + count], 'offset': offset,
                    'next_offset': offset + count if len(body) > offset + count else None,
                    'total_chars': len(body)}
            if events:
                value['history_evidence'] = history.evidence(event, view, offset, offset + count, len(body))
            return value
        count = min(limit, max(0, len(body) - offset))
        if page_tokens is not None:
            # The page is JSON inside tool-message JSON. Count both escaping
            # layers and reserve the tool-result envelope; offsets count source
            # characters, never escaped wire bytes.
            def cost(size):
                return (len(encode(encode(page(size)))) + 2) // 3 + 256
            if cost(min(1, count)) > page_tokens:
                raise ValueError('当前分页预算无法容纳引用与元数据')
            low, high = min(1, count), count
            while low < high:
                middle = (low + high + 1) // 2
                if cost(middle) <= page_tokens:
                    low = middle
                else:
                    high = middle - 1
            count = low
        return page(count)

    def write_notes(self, entries):
        from genesisai.core.memory.note_writes import write
        return write(self, entries)

    def prepare_notes(self, entries):
        from genesisai.core.memory.note_writes import prepare_batch
        return prepare_batch(self, entries)

    def commit_notes(self, prepared):
        from genesisai.core.memory.note_writes import commit
        return commit(self, prepared)

    def notes(self, *, offset=0, limit=None):
        if type(offset) is not int or offset < 0 or (limit is not None and (type(limit) is not int or limit < 1)):
            raise ValueError('Invalid note range')
        return self.database.rows(
            "SELECT id,title,kind,status,revision,updated FROM notes WHERE project_id=? AND (workspace_id=? OR workspace_id IS NULL) ORDER BY updated DESC,id LIMIT ? OFFSET ?",
            (self.project_id, self.workspace_id, limit if limit is not None else -1, offset),
        )

    def delete_note(self, ref, expected_revision):
        with self.database.transaction() as db:
            invalidate_sources(db, self.project_id, [ref])
            count = db.execute(
                "DELETE FROM notes WHERE id=? AND project_id=? AND (workspace_id=? OR workspace_id IS NULL) AND revision=?",
                (ref, self.project_id, self.workspace_id, expected_revision),
            ).rowcount
            if not count:
                raise ValueError("记忆不存在或版本已变化")
            db.execute("DELETE FROM search_documents WHERE id=?", (ref,))
            db.execute("DELETE FROM search_fts WHERE id=?", (ref,))

    def export(self, destination):
        destination = Path(destination).resolve()
        if destination.exists():
            raise ValueError("导出目标必须是新文件")
        rows = self.database.rows(
            "SELECT * FROM notes WHERE project_id=? AND (workspace_id=? OR workspace_id IS NULL)",
            (self.project_id, self.workspace_id),
        )
        body = "\n\n".join(
            f"## {r['title']}\n\n{r['body']}\n\n状态：{r['status']} · {r['id']} · v{r['revision']}\n来源：{r['sources']}"
            for r in rows
        )
        destination.parent.mkdir(parents=True, exist_ok=True)
        with destination.open("x", encoding="utf-8") as output:
            output.write(body or "# 尚无项目记忆\n")
        return str(destination)

    def rebuild_search(self):
        # Rebuild both derived tables from authoritative events, notes and file snapshots.
        from genesisai.shared.run_control import cancellation_requested
        from genesisai.shared.security import ToolError
        def check_cancelled():
            if cancellation_requested():
                raise ToolError('cancelled', '记忆搜索维护已取消；派生索引事务已回滚')
        check_cancelled()
        with self.database.transaction() as db:
            ids = [
                r[0]
                for r in db.execute(
                    "SELECT id FROM search_documents WHERE project_id=? AND (workspace_id=? OR workspace_id IS NULL)",
                    (self.project_id, self.workspace_id),
                )
            ]
            for identity in ids:
                check_cancelled()
                db.execute("DELETE FROM search_fts WHERE id=?", (identity,))
                db.execute("DELETE FROM search_documents WHERE id=?", (identity,))
            events = db.execute(
                "SELECT e.*,s.project_id,s.workspace_id FROM events e JOIN sessions s ON s.id=e.session_id WHERE s.project_id=? AND s.workspace_id=? AND e.kind='message'",
                (self.project_id, self.workspace_id),
            ).fetchall()
            for event in events:
                check_cancelled()
                message = json.loads(event["payload"])
                Database.index(
                    db,
                    event["id"],
                    self.project_id,
                    self.workspace_id,
                    "history",
                    message["role"],
                    content_text(message.get("content"), images=True)
                    + "\n"
                    + encode(message.get("tool_calls") or []),
                )
            for row in db.execute(
                "SELECT * FROM notes WHERE project_id=? AND (workspace_id=? OR workspace_id IS NULL) AND status IN ('active','unverified')",
                (self.project_id, self.workspace_id),
            ).fetchall():
                check_cancelled()
                Database.index(
                    db,
                    row["id"],
                    self.project_id,
                    row["workspace_id"],
                    "note",
                    row["title"],
                    row["body"],
                )
            for row in db.execute(
                "SELECT s.*,f.payload AS structure FROM file_snapshots s JOIN files f ON s.workspace_id=f.workspace_id AND s.path=f.path AND s.digest=f.digest "
                "WHERE s.workspace_id=? AND NOT EXISTS (SELECT 1 FROM index_dirty d WHERE d.workspace_id=f.workspace_id AND d.path=f.path)",
                (self.workspace_id,),
            ).fetchall():
                check_cancelled()
                Database.index(
                    db,
                    row["id"],
                    self.project_id,
                    self.workspace_id,
                    "code",
                    row["path"],
                    row["structure"] + "\n" + row["body"],
                )
            check_cancelled()
        return {
            "documents": len(
                self.database.rows(
                    "SELECT id FROM search_documents WHERE project_id=? AND (workspace_id=? OR workspace_id IS NULL)",
                    (self.project_id, self.workspace_id),
                )
            )
        }

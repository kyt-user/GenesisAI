class Implementation:
    def prepare(self, context, args):
        return {
            "project_id": context.store.record.project_id,
            "workspace_id": context.store.record.workspace_id,
        }

    def execute(self, context, args):
        offset, limit = args.get('offset', 0), args.get('limit', 8)
        corpus = args.get('corpus', 'all')
        filters = {key: args[key] for key in ('start_time', 'end_time', 'session_id', 'run_id', 'task_id',
                                            'current_session_first', 'snapshot') if key in args}
        if corpus in {'all', 'history'}:
            state = context.store.record.run_runtime.get('history_recall') or {}
            captured = state.get('snapshot')
            if captured is not None:
                if 'snapshot' in args and args['snapshot'] != captured:
                    raise ValueError('本轮历史召回必须沿用首次查询的 snapshot')
                filters['snapshot'] = captured
            elif 'snapshot' not in filters:
                invocation = context.store.database.rows(
                    "SELECT e.rowid AS position FROM events e JOIN json_each(e.payload,'$.tool_calls') c "
                    "WHERE e.session_id=? AND e.kind='message' AND json_extract(e.payload,'$.role')='assistant' "
                    "AND json_extract(c.value,'$.id')=? ORDER BY e.rowid LIMIT 1",
                    (context.store.id, context.call_id),
                ) if context.call_id else []
                # 冻结在本次检索调用写入前，保留同一长任务更早的真实观察。
                filters['snapshot'] = (invocation[0]['position'] - 1 if invocation else
                    context.store.database.rows('SELECT COALESCE(MAX(rowid),0) AS snapshot FROM events')[0]['snapshot'])
        matches = context.runtime.memory.search(args.get('query'), corpus=corpus,
                                                limit=limit + 1, offset=offset, **filters)
        result = {
            "matches": matches[:limit],
            "next_offset": offset + limit if len(matches) > limit else None,
        }
        if corpus in {'all', 'history'}:
            result['snapshot'] = filters['snapshot']
        return result

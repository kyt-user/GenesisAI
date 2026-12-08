"""历史问题的原文依据与停止条件；不把检索片段当作已读取正文。"""

from __future__ import annotations

import json
import re

from genesisai.shared.budgets import initial_history_recall, needs_history_lookup
from genesisai.shared.messages import content_text


HISTORY_REF = re.compile(r"\b(event_[0-9a-f]{16})\b")
HISTORY_GAP = '尚未取得足以核实这项历史细节的原文依据，不能据摘要或猜测给出确定结论。请补充任务名称、关键词或日期，以便继续定位；未检索到记录不表示此前没有提出过。'
MAX_STAGNANT = 3
MAX_REPAIRS = 2


def _arguments(call):
    value = call.get('arguments', {})
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (ValueError, TypeError):
            return {}
    return value if isinstance(value, dict) else {}


def _payload(content):
    try:
        value = json.loads(content_text(content))
    except (ValueError, TypeError):
        return {}
    return value if isinstance(value, dict) else {}


class RecallMixin:
    """在主循环中记录可核对的来源，不增加独立模型或数据库。"""

    def _recall_state(self):
        return self.store.record.run_runtime.setdefault('history_recall', initial_history_recall())

    def _current_history_question_ref(self):
        """恢复待执行读取时，也从持久化会话识别本轮提问，避免提问自证。"""
        messages = self.store.record.messages
        latest = next((index for index in range(len(messages) - 1, -1, -1)
                       if messages[index]['role'] == 'user'), -1)
        identity = (self.store.record.run_id, latest)
        if getattr(self, '_history_question_identity', None) != identity:
            projection = self.store.history_projection()
            reference = ((projection[latest].get('metadata') or {}).get('history_ref')
                         if latest >= 0 else None)
            self._history_current_ref = reference
            # 新提问尚未提交时不缓存空引用，提交后必须重新解析。
            self._history_question_identity = identity if reference else None
        return getattr(self, '_history_current_ref', None)

    def _start_history_recall(self, text, *, steering=False):
        state = self.store.record.run_runtime
        prior = self._recall_state()
        if steering:
            recall = initial_history_recall()
            recall['generation'] = prior['generation'] + 1
            recall['read_evidence'] = prior['read_evidence']
            # 补充可能只是给原问题增加线索；已激活的核实流程继续有效。
            replaced = bool(re.search(r'不用(?:再)?(?:查|回忆)|不需要(?:再)?(?:查|回忆)|忽略(?:上个|之前的)问题|换个问题|新任务', text))
            recall['required'] = (prior['required'] and not replaced) or needs_history_lookup(text)
            state['history_recall'] = recall
        else:
            recall = prior
            recall['required'] = bool(state.get('history_lookup')) or needs_history_lookup(text)
        recall['query'] = text
        if recall['required']:
            state['history_lookup'] = True

    def _activate_history_call(self, call, data=None):
        """项目知识和代码查询不自动变成历史消息核实。"""
        args = _arguments(call)
        # 本轮超长输入的分页回读属于当前资料读取，不能因此新建历史核实要求。
        current_ref = self._current_history_question_ref()
        history = (call.get('name') == 'memory_read' and HISTORY_REF.fullmatch(str(args.get('ref', '')))
                   and args.get('ref') != current_ref)
        if call.get('name') == 'memory_read' and not history:
            # 以当前输入为锚的邻文页可能实际交付旧消息，仅这些非当前原文激活核实。
            for item in (data or {}).get('history_evidence', []) or []:
                if (not isinstance(item, dict) or item.get('ref') == current_ref
                        or not HISTORY_REF.fullmatch(str(item.get('ref', '')))):
                    continue
                start, end, total = (item.get(key) for key in ('offset', 'end_offset', 'total_chars'))
                if (item.get('view') in {'record', 'content'}
                        and all(type(value) is int for value in (start, end, total))
                        and 0 <= start < end <= total):
                    history = True
                    break
        if call.get('name') == 'memory_search':
            history = (args.get('corpus') == 'history'
                       or (args.get('corpus', 'all') == 'all' and self._recall_state()['required'])) or any(
                key in args for key in ('session_id', 'run_id', 'task_id', 'start_time', 'end_time'))
            history = history or any(item.get('kind') == 'history' and item.get('ref') != current_ref
                                     for item in (data or {}).get('matches', [])
                                     if isinstance(item, dict))
        if history:
            recall = self._recall_state()
            recall['required'] = True
            self.store.record.run_runtime['history_lookup'] = True
        return bool(history)

    def _capture_visible_history(self, messages):
        """仅记录本次工作视图中的原文；摘要、分页预览和本次提问不算证据。"""
        recall = self._recall_state()
        values = [m if isinstance(m, dict) else {
            'role': m.role, 'content': m.content, 'metadata': m.metadata,
            'tool_calls': m.tool_calls, 'tool_call_id': m.tool_call_id,
        } for m in messages]
        last_user = max((i for i, m in enumerate(values) if m['role'] == 'user'
                         and (m.get('metadata') or {}).get('history_ref')), default=-1)
        self._current_history_question_ref()
        if not recall['required']:
            return
        call_names = {}
        for message in values:
            for call in message.get('tool_calls') or []:
                identity = call.get('id') if isinstance(call, dict) else call.id
                call_names[identity] = call.get('name') if isinstance(call, dict) else call.name
        evidence = []
        for message in values[:last_user if last_user >= 0 else 0]:
            metadata = message.get('metadata') or {}
            ref = metadata.get('history_ref', '')
            if (not HISTORY_REF.fullmatch(ref) or message['role'] not in {'user', 'assistant', 'tool'}
                    or message.get('tool_calls') or any(metadata.get(key) for key in (
                        'context_summary', 'input_projection', 'image_projection'))):
                continue
            if message['role'] == 'tool':
                payload = _payload(message.get('content'))
                if (call_names.get(message.get('tool_call_id')) == 'memory_search'
                        or payload.get('body_omitted') or payload.get('truncated')):
                    continue
            text = content_text(message.get('content'))
            if not text:
                continue
            evidence.append({'ref': ref, 'view': 'visible', 'offset': 0, 'end_offset': len(text),
                             'total_chars': len(text), 'role': message['role'], 'excerpt': text[:120]})
        recall['visible_evidence'] = evidence[-32:]

    def _observe_history_result(self, call, delivered_content):
        """只认可真正进入工具消息的读取范围；大结果归档引用不等于已读。"""
        if call.get('name') not in {'memory_search', 'memory_read'}:
            return
        result = _payload(delivered_content)
        data = result.get('data') or {}
        if not isinstance(data, dict):
            data = {}
        recall = self._recall_state()
        current_question = self._current_history_question_ref()
        # all 可能暂时只命中项目资料；仍需冻结历史水位，避免下次把查询自身当成旧记录。
        if (call['name'] == 'memory_search' and _arguments(call).get('corpus', 'all') in {'all', 'history'}
                and result.get('ok') and recall.get('snapshot') is None
                and type(data.get('snapshot')) is int and data['snapshot'] >= 0):
            recall['snapshot'] = data['snapshot']
        history_call = self._activate_history_call(call, data)
        if not history_call:
            return
        new_information = False
        if call['name'] == 'memory_search':
            recall['search_attempts'] += 1
            seen = set(recall.setdefault('search_refs', []))
            found = {item['ref'] for item in data.get('matches', []) if isinstance(item, dict)
                     and item.get('kind') == 'history' and HISTORY_REF.fullmatch(str(item.get('ref', '')))
                     and item['ref'] != current_question}
            if result.get('ok'):
                new_information = bool(found - seen)
                recall['search_refs'] = sorted(seen | found)
        elif result.get('ok'):
            for item in data.get('history_evidence', []):
                if not isinstance(item, dict) or not HISTORY_REF.fullmatch(str(item.get('ref', ''))):
                    continue
                if item['ref'] == current_question:
                    continue
                start, end, total = (item.get(key) for key in ('offset', 'end_offset', 'total_chars'))
                if any(type(value) is not int for value in (start, end, total)) or not 0 <= start < end <= total:
                    continue
                ranges = sorted((old['offset'], old['end_offset']) for old in recall['read_evidence']
                                if old['ref'] == item['ref'] and old.get('view') == item.get('view')
                                and old.get('generation') == recall['generation'])
                cursor = start
                for left, right in ranges:
                    if left > cursor:
                        break
                    cursor = max(cursor, right)
                covered = cursor >= end
                if not covered:
                    recall['read_evidence'].append({**item, 'generation': recall['generation']})
                    new_information = True
        recall['stagnant_attempts'] = 0 if new_information else recall['stagnant_attempts'] + 1
        recall['exhausted'] = recall['stagnant_attempts'] >= MAX_STAGNANT

    def _history_refs(self):
        recall = self._recall_state()
        references = {item['ref'] for item in recall['visible_evidence']} | {
            item['ref'] for item in recall['read_evidence'] if item.get('generation') == recall['generation']}
        return references - {self._current_history_question_ref()}

    def _history_gap_message(self):
        recall = self._recall_state()
        read = {item['ref'] for item in recall['read_evidence']
                if item.get('generation') == recall['generation']}
        return f"已尝试搜索 {recall['search_attempts']} 次，已回读本问题的 {len(read)} 条原文。\n" + HISTORY_GAP

    def _history_answer_issue(self, text):
        recall = self._recall_state()
        cited = set(HISTORY_REF.findall(text or ''))
        if cited - self._history_refs():
            return '回答引用了尚未实际读取、也不在当前原文视图中的历史记录。请按引用读取原文并核对相关上下文，不得编造引用。'
        if recall['required'] and not cited:
            return ('本问题依赖历史细节，但回答没有可核对的原文引用。已有原文引用时直接 memory_read；'
                    '否则先 memory_search(corpus="history") 定位。核对相关要求及后续修改，回答需引用实际已读或当前可见的 event_ 原文标识；'
                    '搜索片段和摘要不能代替原文，一次无关读取不表示已核实。找不到时明确说明缺口。')
        return None

    def _repair_history_answer(self, issue, *, terminal=False, partial=False):
        recall = self._recall_state()
        if terminal or partial or recall['exhausted'] or recall['repair_attempts'] >= MAX_REPAIRS:
            return self.stop('partial', self._history_gap_message(), 'history_evidence_gap')
        recall['required'] = True
        self.store.record.run_runtime['history_lookup'] = True
        recall['repair_attempts'] += 1
        return self._request_repair('history_evidence', issue, identity='history_evidence',
                                    public_message='历史细节尚缺原文依据，正在核对记录。')

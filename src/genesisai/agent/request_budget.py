"""实际模型请求和工具尝试共享持久预算，预留后才允许跨进程执行。"""
import math
from pathlib import Path

from genesisai.shared.request_budget import SharedBudget


class RequestBudgetMixin:
    def _initialize_budget(self):
        """每个新 Run 建立范围；子 Skill 绑定父范围，恢复不执行本步骤。"""
        record = self.store.record
        parent = getattr(self, 'budget_parent', None)
        path = parent['path'] if parent is not None else str(Path(self.store.root) / 'request_budgets.sqlite3')
        scope = record.id + '/' + record.run_id
        ledger = SharedBudget(path)
        snapshot = ledger.create_scope(scope, parent=parent['scope'] if parent is not None else None,
            tokens=record.limits.get('total_tokens'), requests=record.limits.get('rounds'),
            tools=record.limits.get('tools'), deadline=record.deadline)
        record.run_runtime['shared_budget'] = {'path': str(ledger.path), 'scope': scope}
        if snapshot['deadline'] is not None:
            record.deadline = min(record.deadline, snapshot['deadline']) if record.deadline is not None else snapshot['deadline']
        self._sync_budget(snapshot)

    def _budget_account(self):
        """恢复时只打开已登记范围；缺失账本会报错，不能从零重新授额。"""
        record = self.store.record
        reference = record.run_runtime.get('shared_budget')
        if reference is None:
            # 已有会话的累计计数作为不可退款基线保留；不清空历史记录。
            meter = record.run_runtime.get('request_budget', {})
            path = Path(self.store.root) / 'request_budgets.sqlite3'
            ledger = SharedBudget(path)
            scope = record.id + '/' + record.run_id
            ledger.create_scope(scope, tokens=record.limits.get('total_tokens'), requests=record.limits.get('rounds'),
                tools=record.limits.get('tools'), deadline=record.deadline,
                initial={'charged_tokens': max(meter.get('charged_tokens', 0), record.usage.get('total_tokens', 0)),
                         'requests': meter.get('requests', record.rounds), 'tools': record.tool_count,
                         'unknown_usage_calls': meter.get('unknown_usage_calls', 0)})
            reference = record.run_runtime['shared_budget'] = {'path': str(ledger.path), 'scope': scope}
        ledger = SharedBudget(reference['path'])
        ledger.snapshot(reference['scope'])
        return ledger, reference['scope']

    def _sync_budget(self, snapshot):
        meter = self.store.record.run_runtime.setdefault('request_budget', {})
        meter.clear()
        meter.update(snapshot)
        self.store.record.tool_count = snapshot['own_tools']

    def _reserve_model_request(self, identity, messages, tools, output_tokens):
        record = self.store.record
        factor = max(1.0, record.context_estimate_factor)
        reserved = math.ceil(self.context_budgeter.request_tokens(messages, tools) * factor) + output_tokens
        ledger, scope = self._budget_account()
        result = ledger.reserve(scope, identity, reserved)
        self._sync_budget(result)
        event = {'used_tokens': result['charged_tokens'] - (reserved if result['allowed'] else 0),
                 'reserved_tokens': reserved, 'token_limit': result['token_limit'],
                 'requests': result['requests'], 'request_limit': result['request_limit'],
                 'allowed': result['allowed'], 'reason': result['reason'],
                 'blocking_scope': result['blocking_scope']}
        record.run_runtime['budget_status'] = event
        self.on_event('task_budget', event)
        self.store.commit()
        return result['allowed']

    def _settle_model_request(self, identity, usage):
        actual = usage.get('total_tokens') if isinstance(usage, dict) else None
        if type(actual) is not int or actual < 0:
            actual = None
        ledger, scope = self._budget_account()
        self._sync_budget(ledger.settle(scope, identity, actual))
        self.store.commit()

    def _claim_tool_budget(self, identity):
        ledger, scope = self._budget_account()
        result = ledger.claim_tool(scope, identity)
        self._sync_budget(result)
        self.store.record.run_runtime['tool_budget_status'] = result
        return result['allowed']

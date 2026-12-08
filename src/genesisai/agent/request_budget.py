"""在模型请求发出前预留预算，用实际用量结算，未知用量保守保留。"""

import math


class RequestBudgetMixin:
    def _reserve_model_request(self, identity, messages, tools, output_tokens):
        record = self.store.record
        meter = record.run_runtime.setdefault('request_budget', {
            'requests': 0, 'charged_tokens': 0, 'pending': {}, 'unknown_usage_calls': 0,
        })
        factor = max(1.0, record.context_estimate_factor)
        reserved = math.ceil(self.context_budgeter.request_tokens(messages, tools) * factor) + output_tokens
        used = max(meter['charged_tokens'], record.usage.get('total_tokens', 0))
        token_limit = record.limits.get('total_tokens')
        call_limit = record.limits.get('rounds')
        allowed = ((token_limit is None or used + reserved <= token_limit)
                   and (call_limit is None or meter['requests'] < call_limit))
        event = {'used_tokens': used, 'reserved_tokens': reserved, 'token_limit': token_limit,
                 'requests': meter['requests'], 'request_limit': call_limit, 'allowed': allowed}
        record.run_runtime['budget_status'] = event
        self.on_event('task_budget', event)
        if not allowed:
            self.store.commit()
            return False
        meter['requests'] += 1
        meter['charged_tokens'] += reserved
        meter['pending'][identity] = reserved
        self.store.commit()
        return True

    def _settle_model_request(self, identity, usage):
        meter = self.store.record.run_runtime['request_budget']
        reserved = meter['pending'].pop(identity)
        actual = usage.get('total_tokens') if isinstance(usage, dict) else None
        if type(actual) is int and actual >= 0:
            meter['charged_tokens'] += actual - reserved
        else:
            meter['unknown_usage_calls'] += 1
        self.store.commit()

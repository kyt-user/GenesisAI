"""真实请求入口的预留、结算与恢复预算验证。"""

import copy
import pytest

from genesisai.agent.loop import Runner
from genesisai.shared.messages import Response, Message
from test_acceptance import FakeModel, env, call, response


def waiting_response(usage=None):
    """保留活动预算范围，便于直接验证摘要和后续预留。"""
    result = response(call('ask_user', {'question': '需要继续吗？', 'options': ['继续', '停止']}))
    result.usage = usage or {}
    return result


def test_no_request_is_sent_when_next_input_cannot_fit(env):
    model = FakeModel(Response(content='不应调用'))
    result = Runner(model, env[3], token_budget=1).start('你好')
    assert result['status'] == 'limit_reached'
    assert not model.contexts
    assert env[2].record.run_runtime['stop_reason'] == 'request_budget'


def test_task_defaults_are_finite_and_explicit_values_win(env):
    store, runtime = env[2:]
    Runner(FakeModel(Response(content='你好')), runtime).start('你好')
    assert store.record.limits == {'rounds': 8, 'tools': 16, 'total_tokens': 100000}
    assert store.record.deadline > 0
    Runner(FakeModel(Response(content='你好')), runtime, max_rounds=30, max_tools=90,
           token_budget=900000, seconds=1800).start('你好')
    assert store.record.limits == {'rounds': 30, 'tools': 90, 'total_tokens': 900000}
    assert store.record.run_runtime['execution_seconds_limit'] == 1800


def test_usage_settles_reservation_and_unknown_usage_remains_charged(env):
    store, runtime = env[2:]
    runner = Runner(FakeModel(waiting_response({'prompt_tokens': 20,
                    'completion_tokens': 5, 'total_tokens': 25})), runtime)
    runner.start('你好')
    meter = store.record.run_runtime['request_budget']
    assert meter['charged_tokens'] == 25 and meter['requests'] == 1 and not meter['pending']
    assert runner._reserve_model_request('unknown', [Message(role='user', content='小请求')], [], 128)
    charged = meter['charged_tokens']
    runner._settle_model_request('unknown', None)
    assert meter['charged_tokens'] == charged and meter['unknown_usage_calls'] == 1
    saved = copy.deepcopy(meter)
    Runner(FakeModel(), runtime)
    assert store.record.run_runtime['request_budget'] == saved


def test_summary_shares_call_budget_and_uses_no_paid_fallback(env):
    store, runtime = env[2:]
    model = FakeModel(waiting_response())
    runner = Runner(model, runtime, max_rounds=1)
    runner.start('你好')
    assert not runner._reserve_model_request('summary_extra', [Message(role='user', content='摘要')], [], 128)
    assert store.record.run_runtime['request_budget']['requests'] == 1


def test_provider_retries_consume_physical_request_limit(env):
    class APIConnectionError(Exception):
        pass
    model = FakeModel(APIConnectionError('临时失败'), APIConnectionError('再次失败'))
    model.retry_config = {'budget_seconds': 10, 'initial_delay_seconds': .01,
                          'max_delay_seconds': .01, 'jitter_ratio': 0}
    result = Runner(model, env[3], max_rounds=2).start('你好')
    assert result['status'] == 'limit_reached'
    assert len(model.contexts) == 2 and env[2].record.rounds == 1
    meter = env[2].record.run_runtime['request_budget']
    assert meter['requests'] == 2 and meter['unknown_usage_calls'] == 2
    assert meter['charged_tokens'] > 0 and not meter['pending']


def test_actual_summary_is_settled_and_prevents_third_request(env):
    model = FakeModel(waiting_response({'total_tokens': 25}),
                      Response(content='目标与未完成项已保留。', usage={'total_tokens': 7}))
    runner = Runner(model, env[3], max_rounds=2)
    runner.start('你好')
    assert runner._summarize_context([{'role': 'user', 'content': '保留目标'}], 128)
    meter = env[2].record.run_runtime['request_budget']
    assert meter['requests'] == 2 and meter['charged_tokens'] == 32
    with pytest.raises(ValueError, match='任务预算'):
        runner._summarize_context([{'role': 'user', 'content': '保留目标'}], 128)
    assert len(model.contexts) == 2

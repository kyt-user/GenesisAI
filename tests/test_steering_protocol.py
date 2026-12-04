"""插入后继续使用正式工具校验、约束与同任务预算，不绕过失败恢复。"""

from dataclasses import replace
import json

import pytest

from genesisai.shared.messages import Response, ToolCall, UserInput
from test_acceptance import FakeModel, call, env, response
from test_steering_loop import setup_runner, assert_paired
from test_tool_governance import register
from test_tool_recovery_flow import probe


@pytest.fixture(autouse=True)
def close_runtime(env):
    yield
    env[3].close()


def test_unknown_names_after_steering_still_stop_with_bounded_recovery(env):
    def steer(_):
        control.request_steering(UserInput('补充：继续核对已有资料'))
        return Response(content='旧说明')

    model = FakeModel(steer, *[
        response(call('absent_after_steering', {}, f'bad_{i}')) for i in range(4)])
    runner, control, events = setup_runner(env, model)
    result = control.execute(lambda: runner.start('你好'))
    store = env[2]
    assert result['status'] == 'partial' and 'absent_after_steering' in result['answer']
    assert store.record.run_runtime['stop_reason'] == 'recovery_stalled'
    assert store.record.run_runtime['recovery_counts']['tool_protocol'] == 4
    assert store.record.rounds == 5 and store.record.tool_count == 0 and not store.record.calls
    assert len([kind for kind, _ in events if kind == 'recovery']) == 4
    assert len([item for item in control.inbox.snapshot()['entries'] if item['state'] == 'applied']) == 1
    assert_paired(store)


def test_parameter_error_after_steering_reaches_model_then_corrects(env):
    def steer(_):
        control.request_steering(UserInput('补充：读取 note.md 并确认内容'))
        return Response(content='旧说明')

    def correct(messages):
        delivered = json.loads(next(message.content for message in messages
                                    if message.role == 'tool' and message.tool_call_id == 'bad_args'))
        assert delivered['error']['code'] == 'validation_error'
        assert delivered['error']['execution_state'] == 'not_started'
        assert delivered['error']['details']['expected'] == 'string'
        return response(call('read_files', {'path': 'note.md'}, 'corrected'))

    model = FakeModel(steer, response(call('read_files', {'path': ['note.md']}, 'bad_args')),
                      correct, Response(content='已核对内容。'))
    runner, control, _ = setup_runner(env, model)
    assert control.execute(lambda: runner.start('你好'))['status'] == 'completed'
    store = env[2]
    assert store.record.calls['bad_args']['executed'] is False
    assert store.record.calls['corrected']['result']['ok']
    assert store.record.rounds == 4 and store.record.tool_count == 2
    assert_paired(store)


def test_steering_does_not_allow_reusing_an_executed_call_id(env, monkeypatch):
    store, runtime = env[2:]
    execute = runtime.execute
    executed = []

    def capture(call, approved=None):
        executed.append(call['id'])
        result = execute(call, approved=approved)
        if call['id'] == 'already_executed':
            control.request_steering(UserInput('补充：根据刚才的读取继续说明'))
        return result

    monkeypatch.setattr(runtime, 'execute', capture)
    model = FakeModel(*[
        response(call('read_files', {'path': 'note.md'}, 'already_executed')) for _ in range(5)])
    runner, control, _ = setup_runner(env, model)
    result = control.execute(lambda: runner.start('你好'))
    assert result['status'] == 'partial'
    assert executed == ['already_executed']
    assert store.record.calls['already_executed']['result']['ok']
    assert store.record.run_runtime['last_recovery']['code'] == 'duplicate_call_id'
    assert store.record.run_runtime['recovery_counts']['tool_protocol'] == 4
    assert store.record.tool_count == 1
    assert_paired(store)


def test_new_request_after_steering_uses_updated_tool_schema(env):
    store, runtime = env[2:]
    register(runtime, 'updated_probe', probe(), permission='read', routes=('base',))

    def update(_):
        old = runtime.registry.get('updated_probe')
        schema = {'type': 'object', 'properties': {'mode': {'type': 'string', 'enum': ['new']}},
                  'required': ['mode'], 'additionalProperties': False}
        runtime.registry.register(replace(old, description='新的参数声明',
                                           spec=replace(old.spec, parameters=schema)))
        control.request_steering(UserInput('补充：按最新声明读取探测值'))
        return response(call('updated_probe', {}, 'obsolete_schema'))

    def use_current(_):
        definition = next(item['function'] for item in model.tool_definitions[-1]
                          if item['function']['name'] == 'updated_probe')
        assert definition['description'] == '新的参数声明'
        assert definition['parameters']['required'] == ['mode']
        return response(call('updated_probe', {'mode': 'new'}, 'fresh_schema'))

    model = FakeModel(update, use_current, Response(content='42'))
    runner, control, _ = setup_runner(env, model)
    assert control.execute(lambda: runner.start('你好'))['status'] == 'completed'
    assert set(store.record.calls) == {'fresh_schema'}
    assert store.record.calls['fresh_schema']['result']['data']['value'] == 42
    assert_paired(store)


@pytest.mark.parametrize('constraint,instruction,policy', [
    ('read_only', '补充：只读，不要修改文件', {'permission': 'write', 'side_effect': True}),
    ('network_forbidden', '补充：禁止联网，继续整理信息', {'permission': 'network', 'network': True}),
])
def test_tightened_constraints_remove_offered_tools_and_reject_recovery(env, constraint, instruction, policy):
    store, runtime = env[2:]
    register(runtime, 'restricted_probe', probe(), routes=('base',), **policy)

    def steer(_):
        assert 'restricted_probe' in {item['function']['name'] for item in model.tool_definitions[0]}
        control.request_steering(UserInput(instruction))
        return Response(content='旧说明')

    model = FakeModel(steer, *[
        response(call('restricted_probe', {}, f'restricted_{i}')) for i in range(4)])
    runner, control, _ = setup_runner(env, model)
    result = control.execute(lambda: runner.start('你好'))
    assert result['status'] == 'partial'
    assert store.record.run_runtime['constraints'][constraint] is True
    assert all('restricted_probe' not in {item['function']['name'] for item in tools}
               for tools in model.tool_definitions[1:])
    assert runtime.recover_tools(['restricted_probe']) == {'loaded': [], 'unavailable': ['restricted_probe']}
    assert not store.record.calls and store.record.tool_count == 0
    assert store.record.run_runtime['recovery_counts']['tool_protocol'] == 4
    assert_paired(store)


def test_completed_old_response_usage_and_limits_survive_steering(env):
    class Model:
        count = 0

        def stream_chat(self, *args, **kwargs):
            self.count += 1
            if self.count == 1:
                control.request_steering(UserInput('补充：按剩余额度继续'))
                yield Response(tool_calls=[ToolCall(**call('absent_old_tool', {}, 'old'))],
                    finish_reason='tool_calls', usage={'prompt_tokens': 40, 'completion_tokens': 10, 'total_tokens': 50})
            elif self.count == 2:
                yield Response(tool_calls=[ToolCall(**call('read_files', {'path': 'note.md'}, 'over_budget'))],
                    finish_reason='tool_calls', usage={'prompt_tokens': 60, 'completion_tokens': 5, 'total_tokens': 65})
            else:
                pytest.fail('累计预算耗尽后不应继续请求模型')

    model = Model()
    runner, control, _ = setup_runner(env, model, max_rounds=4, max_tools=3, token_budget=100)
    result = control.execute(lambda: runner.start('你好'))
    store = env[2]
    assert result['status'] == 'limit_reached'
    assert store.record.usage['total_tokens'] == 115
    assert store.record.usage['prompt_tokens'] == 100
    assert store.record.limits == {'rounds': 4, 'tools': 3, 'total_tokens': 100}
    assert store.record.rounds == model.count == 2 and store.record.tool_count == 0
    assert store.record.history == []
    assert 'old' not in store.record.calls
    assert not store.record.pending and control.inbox.closed
    assert store.record.run_runtime['model_interruptions'][0]['usage_unknown'] is False
    assert_paired(store)

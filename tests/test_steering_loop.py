"""离线验证插入消息不会破坏工具协议、执行事实与同任务预算。"""

import pytest

from genesisai.agent.loop import Runner
from genesisai.shared.messages import Response, ToolCall, UserInput
from genesisai.shared.run_control import RunControl
from test_acceptance import FakeModel, call, response, env


@pytest.fixture(autouse=True)
def close_runtime(env):
    yield
    env[3].close()


def setup_runner(env, model, **kwargs):
    events = []
    control = RunControl(lambda kind, data: events.append((kind, data)))
    runner = Runner(model, env[3], on_event=control.emit, **kwargs)
    return runner, control, events


def users(store):
    return [m['content'] for m in store.record.messages if m['role'] == 'user']


def assert_paired(store):
    pending = []
    for message in store.record.messages:
        if message.get('tool_calls'):
            assert not pending
            pending = [c['id'] for c in message['tool_calls']]
        elif message['role'] == 'tool':
            assert message['tool_call_id'] == pending.pop(0)
        else:
            assert not pending
    assert not pending


@pytest.mark.parametrize('old', [
    response(call('unknown_old_tool', {}, 'old_unknown')),
    Response(tool_calls=[ToolCall(id='old_half', name='editor', arguments='{"path":')], finish_reason='length'),
    response(call('read_files', {'path': 12}, 'old_bad_args')),
])
def test_outdated_model_response_never_reaches_tool_dispatch(env, old):
    def interrupt(_):
        control.request_steering(UserInput('补充：只读取 note.md'))
        return old
    model = FakeModel(interrupt, response(call('read_files', {'path': 'note.md'}, 'new_read')),
                      Response(content='已读取。'))
    runner, control, events = setup_runner(env, model)
    result = control.execute(lambda: runner.start('你好'))
    store = env[2]
    assert result['status'] == 'completed'
    assert set(store.record.calls) == {'new_read'}
    assert store.record.calls['new_read']['result']['ok']
    assert store.record.rounds == 3 and store.record.tool_count == 1
    assert store.record.history == [] and control.inbox.run_id == store.record.run_id
    assert users(store) == ['你好', '补充：只读取 note.md']
    assert not [e for e, _ in events if e == 'recovery']
    assert control.inbox.closed and not control.inbox.peek()
    assert_paired(store)


def test_streamed_half_arguments_are_not_recorded_or_executed(env):
    class Model:
        calls = 0
        def stream_chat(self, *args, **kwargs):
            self.calls += 1
            if self.calls == 1:
                yield ('tool_call', '{"path":')
                control.request_steering(UserInput('先不要执行，只解释'))
                yield ('tool_call', '"old.txt"}')
                pytest.fail('已中断的流不应再被消费')
            yield Response(content='这是说明。')
    runner, control, _ = setup_runner(env, Model())
    assert control.execute(lambda: runner.start('你好'))['status'] == 'completed'
    assert not env[2].record.calls and not env[2].record.pending
    assert env[2].record.rounds == 2
    assert env[2].record.run_runtime['recovery_counts']['provider'] == 0


def test_running_tool_finishes_and_remaining_batch_is_withdrawn(env, monkeypatch):
    store, runtime = env[2:]
    executed = []
    execute = runtime.execute
    def inject(call, approved=None):
        executed.append(call['id'])
        result = execute(call, approved=approved)
        if call['id'] == 'first':
            control.request_steering(UserInput('请改为解释读取结果'))
        return result
    monkeypatch.setattr(runtime, 'execute', inject)
    model = FakeModel(response(call('read_files', {'path': 'note.md'}, 'first'),
                               call('editor', {'operation': 'create', 'path': 'old.txt', 'content': 'old', 'source_refs': []}, 'rest')),
                      Response(content='已按补充解释。'))
    runner, control, _ = setup_runner(env, model)
    assert control.execute(lambda: runner.start('你好'))['status'] == 'completed'
    assert executed == ['first']
    assert store.record.calls['first']['result']['ok']
    withdrawn = store.record.calls['rest']
    assert withdrawn['executed'] is False
    assert withdrawn['result']['error']['code'] == 'superseded_by_steering'
    assert withdrawn['result']['error']['execution_state'] == 'not_started'
    assert store.record.failures == 0
    assert not (env[1] / 'old.txt').exists()
    assert_paired(store)
    messages = store.record.messages
    new_user = next(i for i, m in enumerate(messages) if m.get('metadata', {}).get('steering_id'))
    assert messages[new_user - 1]['tool_call_id'] == 'rest'


@pytest.mark.parametrize('waiting', ['approval', 'question'])
def test_waiting_instruction_does_not_approve_or_answer_old_call(env, waiting):
    store, runtime = env[2:]
    runtime.set_permission('user')
    old = (call('editor', {'operation': 'create', 'path': 'old.txt', 'content': 'old', 'source_refs': []}, 'old')
           if waiting == 'approval' else call('ask_user', {'question': '旧问题'}, 'old'))
    runner, control, _ = setup_runner(env, FakeModel(response(old), Response(content='改为说明。')))
    first = control.execute(lambda: runner.start('你好'))
    assert first['status'] == ('awaiting_confirmation' if waiting == 'approval' else 'awaiting_input')
    run_id = store.record.run_id
    control.request_steering(UserInput('只做说明，不要写文件'))
    result = control.execute(runner.steer)
    assert result['status'] == 'completed' and store.record.run_id == run_id
    assert not store.record.calls['old']['executed']
    assert store.record.calls['old']['result']['error']['code'] == 'superseded_by_steering'
    assert not store.record.run_runtime.get('pending_question')
    assert store.record.run_runtime['confirmation_paused_at'] is None
    assert not (env[1] / 'old.txt').exists()
    with pytest.raises(ValueError):
        control.execute(lambda: runner.confirm(True))
    assert_paired(store)


def test_steering_received_at_tool_start_prevents_unstarted_execution(env):
    runner, control, _ = setup_runner(env, FakeModel(
        response(call('read_files', {'path': 'note.md'}, 'old')), Response(content='已调整。')))
    def event(kind, data):
        if kind == 'tool_start':
            control.request_steering(UserInput('改为只做说明'))
    runner.on_event = event
    assert control.execute(lambda: runner.start('你好'))['status'] == 'completed'
    assert env[2].record.calls['old']['executed'] is False
    assert_paired(env[2])


def test_unknown_execution_is_not_withdrawn_replayed_or_acknowledged(env, monkeypatch):
    store, runtime = env[2:]
    def unknown(call, approved=None):
        result = runtime.error(call, 'unknown_execution', '执行状态未知')
        runtime.ledger.unknown(call, result)
        control.request_steering(UserInput('换个方法继续'))
        return result
    monkeypatch.setattr(runtime, 'execute', unknown)
    runner, control, _ = setup_runner(env, FakeModel(response(call('read_files', {'path': 'note.md'}, 'uncertain'))))
    assert control.execute(lambda: runner.start('你好'))['status'] == 'interrupted'
    assert control.execute(runner.steer)['status'] == 'interrupted'
    assert control.execute(runner.resume)['status'] == 'interrupted'
    assert store.record.calls['uncertain']['state'] == 'unknown'
    assert store.record.rounds == 1 and store.record.tool_count == 1
    assert len(control.inbox.peek()) == 1
    assert users(store) == ['你好']


def test_final_validation_race_processes_received_message_before_completion(env):
    runner, control, _ = setup_runner(env, FakeModel(Response(content='旧答案'), Response(content='新答案')))
    inserted = []
    def event(kind, data):
        if kind == 'answer_validation' and not inserted:
            inserted.append(control.request_steering(UserInput('改成新的要求')))
    runner.on_event = event
    result = control.execute(lambda: runner.start('你好'))
    assert result['answer'] == '新答案' and result['status'] == 'completed'
    assert not any(m.get('content') == '旧答案' for m in env[2].record.messages)
    with pytest.raises(ValueError, match='已结束'):
        control.request_steering(UserInput('太晚的补充'))


def test_multiple_messages_are_ordered_once_with_shared_budget(env):
    def insert(_):
        control.request_steering(UserInput('先使用英文'))
        control.request_steering(UserInput('再缩短到一句'))
        return Response(content='旧答案')
    model = FakeModel(insert, Response(content='Hello.'))
    runner, control, _ = setup_runner(env, model, max_rounds=4, max_tools=3, token_budget=100000)
    assert control.execute(lambda: runner.start('你好'))['status'] == 'completed'
    store = env[2]
    assert users(store) == ['你好', '先使用英文', '再缩短到一句']
    assert store.record.limits == {'rounds': 4, 'tools': 3, 'total_tokens': 100000}
    assert len(store.record.run_runtime['applied_steering']) == 2
    assert len(store.record.history) == 0
    assert len(store.record.run_runtime['applied_steering']) == len(set(store.record.run_runtime['applied_steering']))


def test_steering_cannot_reset_model_call_limit(env):
    def insert(_):
        control.request_steering(UserInput('请继续'))
        return response(call('unknown_old', {}, 'old'))
    runner, control, _ = setup_runner(env, FakeModel(insert), max_rounds=1)
    result = control.execute(lambda: runner.start('你好'))
    assert result['status'] == 'limit_reached'
    assert env[2].record.rounds == 1 and not env[2].record.calls
    assert control.inbox.closed


def test_cancel_wins_and_retains_unapplied_input(env):
    def insert(_):
        control.request_steering(UserInput('收到但尚未应用的要求'))
        control.cancel()
        return Response(content='旧答案')
    runner, control, _ = setup_runner(env, FakeModel(insert))
    result = control.execute(lambda: runner.start('你好'))
    assert result['status'] == 'cancelled'
    assert result['unapplied_steering'] == 1
    assert '已保存但未应用' in result['answer']
    assert control.inbox.closed and len(control.inbox.peek()) == 1
    assert users(env[2]) == ['你好']


def test_terminal_model_failure_cannot_be_restarted_by_retained_inbox(env, monkeypatch):
    runner, control, _ = setup_runner(env, FakeModel())
    def fail_with_pending(*args):
        control.request_steering(UserInput('这条补充需要保留'))
        return runner.stop('failed', '模拟运行组件失败', 'runtime_error')
    monkeypatch.setattr(runner, '_call_model', fail_with_pending)
    result = control.execute(lambda: runner.start('你好'))
    assert result['status'] == 'failed' and result['unapplied_steering'] == 1
    assert users(env[2]) == ['你好']
    assert control.inbox.closed and len(control.inbox.peek()) == 1

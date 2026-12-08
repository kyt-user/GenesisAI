"""封口与最终会话提交之间退出时，恢复必须补齐结果或重新开放当前任务。"""

import copy

import pytest

from genesisai.shared.messages import Response, UserInput
from genesisai.shared.run_control import SteeringInbox
from test_acceptance import FakeModel, call, response, env
from test_steering_safety import ProcessExit, create_runner, reopen


@pytest.fixture(autouse=True)
def close_runtime(env):
    yield
    env[3].close()


@pytest.mark.parametrize('prior_handoff', [False, True])
def test_resume_after_seal_before_task_finish_accepts_new_steering(env, monkeypatch, prior_handoff):
    store, runtime = env[2:]
    if prior_handoff:
        earlier, earlier_control = create_runner(runtime, FakeModel(Response(content='[[PARTIAL]] 先前未完成。')))
        assert earlier_control.execute(lambda: earlier.start('先前任务'))['status'] == 'partial'
        earlier_run = store.record.run_id
    runner, control = create_runner(runtime, FakeModel(
        response(call('read_files', {'path': 'note.md'}, 'read_once')),
        Response(content='旧的最终说明。')))
    seal = control.inbox.seal_if_empty

    def crash_after_seal():
        assert seal()
        raise ProcessExit

    monkeypatch.setattr(control.inbox, 'seal_if_empty', crash_after_seal)
    with pytest.raises(ProcessExit):
        control.execute(lambda: runner.start('你好'))
    assert control.inbox.closed and not control.inbox.peek()
    handoff = runtime.tasks.active_task()['handoff']
    assert handoff['run_id'] == earlier_run if prior_handoff else handoff is None
    old_run = store.record.run_id
    recovered_runtime = reopen(runtime)
    try:
        recovered = recovered_runtime.store
        original_tools = copy.deepcopy(recovered.record.calls)
        assert recovered.record.status == 'interrupted'

        def insert_after_resume(_):
            assert not resumed_control.inbox.closed
            resumed_control.request_steering(UserInput('补充：用英文解释'), 'after_reopen')
            return Response(content='恢复时的过时回复。')

        model = FakeModel(insert_after_resume, Response(content='The note was read.'))
        resumed, resumed_control = create_runner(recovered_runtime, model, run_id=old_run)
        outcome = resumed_control.execute(resumed.resume)
        assert outcome['status'] == 'completed' and outcome['answer'] == 'The note was read.'
        assert recovered.record.run_id == old_run and len(recovered.record.history) == int(prior_handoff)
        assert recovered.record.calls == original_tools
        assert recovered.record.tool_count == 1 and recovered.record.rounds == 4
        assert [item['content'] for item in recovered.record.messages if item['role'] == 'user'] == [
            *(['先前任务'] if prior_handoff else []), '你好', '补充：用英文解释']
        assert len([item for item in recovered.record.messages if item.get('tool_call_id') == 'read_once']) == 1
        assert resumed_control.inbox.closed and not resumed_control.inbox.peek()
    finally:
        recovered_runtime.close()


@pytest.mark.parametrize('terminal', ['completed', 'partial', 'limit_reached', 'failed', 'cancelled'])
def test_resume_after_task_finish_only_commits_terminal_result(env, monkeypatch, terminal):
    store, runtime = env[2:]
    runner, control = create_runner(runtime, FakeModel(
        response(call('read_files', {'path': 'note.md'}, 'read_once')),
        Response(content='最终说明。')))
    finish = runtime.tasks.finish

    def crash_after_finish(status, answer=''):
        finish(status, answer)
        raise ProcessExit

    monkeypatch.setattr(runtime.tasks, 'finish', crash_after_finish)
    if terminal != 'completed':
        monkeypatch.setattr(runner, '_finish_answer', lambda *_args, **_kwargs:
                            runner.stop(terminal, '已经终止的实际结果。', 'fixture_terminal'))
    with pytest.raises(ProcessExit):
        control.execute(lambda: runner.start('你好'))
    task = runtime.tasks.active_task()
    assert task['handoff']['outcome'] == terminal
    assert control.inbox.closed and not control.inbox.peek()
    recovered_runtime = reopen(runtime)
    try:
        recovered = recovered_runtime.store
        assert recovered.record.status == 'interrupted'
        before = recovered.record.snapshot()
        model = FakeModel()
        resumed, resumed_control = create_runner(recovered_runtime, model, run_id=store.record.run_id)

        def forbidden_execution(*_args, **_kwargs):
            pytest.fail('已记录终态的运行不能再次调用工具')

        monkeypatch.setattr(recovered_runtime, 'execute', forbidden_execution)
        result = resumed_control.execute(resumed.resume)
        assert result['status'] == terminal and result['answer'] == task['handoff']['answer']
        assert not model.contexts
        after = recovered.record.snapshot()
        for key in ('run_id', 'messages', 'calls', 'pending', 'usage', 'rounds', 'tool_count', 'history'):
            assert after[key] == before[key]
        assert resumed_control.inbox.closed and not resumed_control.inbox.peek()
        final_session = reopen(recovered_runtime)
        try:
            assert final_session.store.record.status == terminal
            assert final_session.store.record.answer == task['handoff']['answer']
        finally:
            final_session.close()
    finally:
        recovered_runtime.close()


def test_reopen_only_accepts_same_run_without_pending():
    inbox = SteeringInbox()
    inbox.bind('run_original')
    inbox.submit(UserInput('先前已经应用的补充'), 'applied')
    inbox.ack(['applied'])
    assert inbox.seal_if_empty()
    before = inbox.snapshot()
    with pytest.raises(ValueError, match='同一任务'):
        inbox.reopen('run_other')
    assert inbox.snapshot() == before
    inbox.reopen('run_original')
    assert not inbox.closed and inbox.snapshot()['entries'] == before['entries']
    inbox.submit(UserInput('尚未应用的补充'), 'retained')
    inbox.close()
    before = inbox.snapshot()
    with pytest.raises(ValueError, match='未应用'):
        inbox.reopen('run_original')
    assert inbox.snapshot() == before


def test_reopen_does_not_publish_success_when_persistence_fails():
    def fail_if_open(snapshot):
        if not snapshot['closed']:
            raise OSError('模拟收件箱写入失败')

    inbox = SteeringInbox(persist=fail_if_open,
                          initial={'run_id': 'run_original', 'closed': True, 'entries': []})
    with pytest.raises(OSError):
        inbox.reopen('run_original')
    assert inbox.closed

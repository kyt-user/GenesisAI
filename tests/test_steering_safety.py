"""插入要求的进程退出恢复与执行边界验证；只使用离线模型和临时工作区。"""

from contextlib import contextmanager
import io
from types import SimpleNamespace

from PIL import Image
import pytest

from genesisai.agent.loop import Runner
from genesisai.core.media.images import prepare_image
from genesisai.core.persistence.session import Session
from genesisai.core.persistence.steering import load_steering_inbox
from genesisai.core.prompt.compaction import message_units
from genesisai.core.tools.tool_runtime import ToolRuntime
from genesisai.shared.context_config import ContextConfig
from genesisai.shared.messages import Response, UserInput
from genesisai.shared.run_control import RunControl
from test_acceptance import FakeModel, call, response, env


class ProcessExit(BaseException):
    """模拟进程直接退出，绕过业务层普通异常收尾。"""


@pytest.fixture(autouse=True)
def close_runtime(env):
    yield
    env[3].close()


def create_runner(runtime, model, *, run_id=None):
    inbox = load_steering_inbox(runtime.store, run_id)
    control = RunControl(lambda *_: None, inbox)
    runner = Runner(model, runtime, on_event=control.emit)
    return runner, control


def reopen(runtime):
    recovered = Session(runtime.store.root, runtime.store.id)
    return ToolRuntime(recovered, runtime.access, permission_mode='auto', providers=[])


def user_steering_messages(store):
    return [item for item in store.record.messages if item.get('metadata', {}).get('steering_id')]


@pytest.mark.parametrize('cutpoint', ['task_saved', 'session_saved'])
@pytest.mark.parametrize('image_only', [False, True])
def test_process_exit_before_ack_replays_once_across_task_session_and_inbox(env, monkeypatch, cutpoint, image_only):
    store, runtime = env[2:]
    if image_only:
        output = io.BytesIO()
        Image.new('RGB', (4, 4), 'blue').save(output, format='PNG')
        picture = prepare_image(output.getvalue(), '补充.png', ContextConfig())
        request = UserInput(images=(picture,))
    else:
        request = UserInput('补充：只读，禁止联网')

    def insert(_):
        control.request_steering(request, 'stable_instruction')
        return Response(content='已过时的答案')

    model = FakeModel(insert)
    model.image_capability = SimpleNamespace(supported=True)
    runner, control = create_runner(runtime, model)
    if cutpoint == 'task_saved':
        add_instruction = runtime.tasks.add_instruction

        def crash_after_task(*args, **kwargs):
            result = add_instruction(*args, **kwargs)
            assert result['instructions'][-1]['id'] == 'stable_instruction'
            raise ProcessExit

        monkeypatch.setattr(runtime.tasks, 'add_instruction', crash_after_task)
    else:
        monkeypatch.setattr(control.inbox, 'ack', lambda *_: (_ for _ in ()).throw(ProcessExit()))
    with pytest.raises(ProcessExit):
        control.execute(lambda: runner.start('你好'))
    run_id = store.record.run_id
    task_before = runtime.tasks.active_task()
    assert len(control.inbox.peek()) == 1
    recovered_runtime = reopen(runtime)
    try:
        recovered = recovered_runtime.store
        assert len(user_steering_messages(recovered)) == (cutpoint == 'session_saved')
        def check_constraints(_):
            if not image_only:
                assert recovered.record.run_runtime['constraints'] == {'read_only': True, 'network_forbidden': True}
            return Response(content='按补充要求继续。')

        final = FakeModel(check_constraints)
        final.image_capability = SimpleNamespace(supported=True)
        resumed, resumed_control = create_runner(recovered_runtime, final, run_id=run_id)
        outcome = resumed_control.execute(resumed.resume)
        assert outcome['status'] == 'completed'
        task_after = recovered_runtime.tasks.active_task()
        assert task_after['id'] == task_before['id']
        assert task_after['run_ids'] == [run_id]
        assert len([item for item in task_after['instructions'] if item['id'] == 'stable_instruction']) == 1
        assert len(user_steering_messages(recovered)) == 1
        assert recovered.record.run_runtime['applied_steering'] == ['stable_instruction']
        assert recovered.record.run_id == run_id and recovered.record.rounds == 2
        assert not recovered.record.history
        assert not resumed_control.inbox.peek() and resumed_control.inbox.closed
        if not image_only:
            assert {item['key']: item['value'] for item in task_after['constraints']
                    if item['source_id'] == 'stable_instruction'} == {'read_only': True, 'network_forbidden': True}
        else:
            assert len(recovered.record.sources) == 1
            assert user_steering_messages(recovered)[0]['content'][0]['type'] == 'image'
    finally:
        recovered_runtime.close()


def test_crash_after_executed_tool_before_delivery_does_not_repeat_old_batch(env, monkeypatch):
    store, runtime = env[2:]
    model = FakeModel(response(
        call('read_files', {'path': 'note.md'}, 'already_executed'),
        call('editor', {'operation': 'create', 'path': 'must-not-exist.txt',
                        'content': 'old', 'source_refs': []}, 'never_started')))
    runner, control = create_runner(runtime, model)

    def crash_before_delivery(*_args, **_kwargs):
        control.request_steering(UserInput('补充：改为只做说明'), 'new_request')
        raise ProcessExit

    monkeypatch.setattr(runner, 'append_result', crash_before_delivery)
    with pytest.raises(ProcessExit):
        control.execute(lambda: runner.start('你好'))
    assert store.record.calls['already_executed']['result']['ok']
    assert len(store.record.pending) == 2
    recovered_runtime = reopen(runtime)
    try:
        resumed, resumed_control = create_runner(recovered_runtime, FakeModel(Response(content='已调整。')),
                                                  run_id=store.record.run_id)

        def forbidden_replay(*_args, **_kwargs):
            pytest.fail('恢复时不能重新执行旧批次')

        monkeypatch.setattr(recovered_runtime, 'execute', forbidden_replay)
        assert resumed_control.execute(resumed.resume)['status'] == 'completed'
        recovered = recovered_runtime.store
        assert recovered.record.tool_count == 1
        assert recovered.record.calls['already_executed']['executed']
        assert not recovered.record.calls['never_started']['executed']
        assert recovered.record.calls['never_started']['result']['error']['code'] == 'superseded_by_steering'
        assert not (env[1] / 'must-not-exist.txt').exists()
        assert len([item for item in recovered.record.messages if item.get('tool_call_id') == 'already_executed']) == 1
        message_units(recovered.record.messages)
    finally:
        recovered_runtime.close()


def test_steering_received_before_submission_dispatch_withdraws_unstarted_call(env, monkeypatch):
    store, runtime = env[2:]
    runner, control = create_runner(runtime, FakeModel(
        response(call('read_files', {'path': 'note.md'}, 'old')), Response(content='仅说明。')))
    submission_batch = runtime.submission_batch

    @contextmanager
    def insert_before_dispatch(calls):
        with submission_batch(calls):
            control.request_steering(UserInput('补充：不要再运行旧工具'), 'at_dispatch')
            assert 'old' not in store.record.calls
            yield

    monkeypatch.setattr(runtime, 'submission_batch', insert_before_dispatch)
    outcome = control.execute(lambda: runner.start('你好'))
    assert outcome['status'] == 'completed'
    assert store.record.calls['old']['executed'] is False
    assert store.record.calls['old']['result']['error']['code'] == 'superseded_by_steering'


@pytest.mark.parametrize('before_session_commit', [False, True])
def test_closed_pending_recovery_cannot_restart_failed_task(env, monkeypatch, before_session_commit):
    store, runtime = env[2:]

    def fail_with_pending(*_args, **_kwargs):
        control.request_steering(UserInput('已接收但未应用'), 'retained')
        return runner.stop('failed', '离线不可恢复组件失败', 'runtime_error')

    runner, control = create_runner(runtime, FakeModel())
    monkeypatch.setattr(runner, '_call_model', fail_with_pending)
    if before_session_commit:
        close = control.inbox.close

        def crash_after_close():
            close()
            raise ProcessExit

        monkeypatch.setattr(control.inbox, 'close', crash_after_close)
        with pytest.raises(ProcessExit):
            control.execute(lambda: runner.start('你好'))
    else:
        outcome = control.execute(lambda: runner.start('你好'))
        assert outcome['status'] == 'failed' and outcome['unapplied_steering'] == 1
    recovered_runtime = reopen(runtime)
    try:
        model = FakeModel()
        resumed, resumed_control = create_runner(recovered_runtime, model, run_id=store.record.run_id)
        before_task = recovered_runtime.tasks.active_task()
        before_inbox = resumed_control.inbox.snapshot()
        if before_session_commit:
            outcome = resumed_control.execute(resumed.resume)
            assert outcome['status'] == 'interrupted'
            assert '未应用' in outcome['answer']
        else:
            with pytest.raises(ValueError, match='当前没有可插入'):
                resumed_control.execute(resumed.resume)
        assert resumed_control.inbox.snapshot() == before_inbox
        assert resumed_control.inbox.closed and len(resumed_control.inbox.peek()) == 1
        assert recovered_runtime.tasks.active_task() == before_task
        assert not user_steering_messages(recovered_runtime.store)
        assert not model.contexts and not recovered_runtime.store.record.calls
    finally:
        recovered_runtime.close()


def test_new_request_can_change_method_without_clearing_repeated_action_facts(env, monkeypatch):
    store, runtime = env[2:]
    execute = runtime.execute
    repeated = []

    def insert_after_fifth(call, approved=None):
        result = execute(call, approved=approved)
        repeated.append(call['id'])
        if len(repeated) == 5:
            control.request_steering(UserInput('不要继续重复读取，直接解释已有结果'), 'change_method')
        return result

    def check_old_attempts(_):
        assert not store.record.run_runtime.get('stalled_action')
        assert max(store.record.run_runtime['progress']['attempts'].values()) == 4
        return Response(content='直接说明已有结果。')

    model = FakeModel(*[response(call('read_files', {'path': 'note.md'}, f'read_{index}'))
                        for index in range(5)], check_old_attempts)
    runner, control = create_runner(runtime, model)
    monkeypatch.setattr(runtime, 'execute', insert_after_fifth)
    outcome = control.execute(lambda: runner.start('你好'))
    assert outcome['status'] == 'completed'
    assert store.record.tool_count == 5 and store.record.rounds == 6
    assert len(repeated) == 5


def test_latest_steering_is_present_after_compaction_and_session_restore(env):
    store, runtime = env[2:]
    for index in range(16):
        store.record.messages.extend([
            {'role': 'user', 'content': f'历史问题 {index}'},
            {'role': 'assistant', 'content': ('历史资料 ' + str(index)) * 1200},
        ])
    store.commit()

    def insert(_):
        assert store.record.context_checkpoint is not None
        control.request_steering(UserInput('最新要求：只读，不要修改文件，使用一句中文回答。'), 'latest')
        return Response(content='过时草稿')

    def check_latest(messages):
        assert any(message.role == 'user' and message.content == '最新要求：只读，不要修改文件，使用一句中文回答。'
                   for message in messages)
        raise ProcessExit

    model = FakeModel(insert, check_latest)
    model.context_config = {
        'max_input_tokens': 16000, 'context_window': 40000, 'history_tokens': 8000,
        'preserve_recent_tokens': 1, 'summary_max_tokens': 512, 'strategy': 'basic',
    }
    runner, control = create_runner(runtime, model)
    with pytest.raises(ProcessExit):
        control.execute(lambda: runner.start('你好'))
    recovered_runtime = reopen(runtime)
    try:
        final = FakeModel(Response(content='已遵守最新要求。'))
        final.context_config = model.context_config
        resumed, resumed_control = create_runner(recovered_runtime, final, run_id=store.record.run_id)
        assert resumed_control.execute(resumed.resume)['status'] == 'completed'
        latest = [message for message in final.contexts[-1] if message.role == 'user'
                  and message.content == '最新要求：只读，不要修改文件，使用一句中文回答。']
        assert len(latest) == 1
        assert len(user_steering_messages(recovered_runtime.store)) == 1
        message_units(recovered_runtime.store.record.messages)
    finally:
        recovered_runtime.close()

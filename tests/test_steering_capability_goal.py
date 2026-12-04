"""能力构建补充应同步验收目标，并保留计划复核与崩溃重放约束。"""

import pytest

from genesisai.agent.loop import Runner
from genesisai.core.persistence.session import Session
from genesisai.core.persistence.steering import load_steering_inbox
from genesisai.core.tools.tool_runtime import ToolRuntime
from genesisai.shared.messages import Response, UserInput
from genesisai.shared.run_control import RunControl
from genesisai.shared.security import ToolError
from test_acceptance import FakeModel, env
from test_task_steering import task_env, completed_plan


@pytest.fixture
def goal_env(env):
    yield env
    env[3].close()


def controller(runtime, model, run_id=None):
    control = RunControl(lambda *_: None, load_steering_inbox(runtime.store, run_id))
    return Runner(model, runtime), control


@pytest.mark.parametrize('instruction,goal', [
    ('继续创建 skill，但只创建草稿，不要注册', 'draft'),
    ('继续创建 skill，但只测试', 'tested'),
])
def test_steering_updates_capability_acceptance_goal(goal_env, monkeypatch, instruction, goal):
    store, runtime = goal_env[2:]
    # 能力状态由库事实提供，测试保留真实验收器判断目标等级。
    monkeypatch.setattr(runtime.capabilities.store, 'get', lambda _: {'id': 'cap_existing'})
    monkeypatch.setattr(runtime.capabilities, 'summary', lambda _: {'state': goal})

    def insert(_):
        assert store.record.run_runtime['capability_goal'] == 'registered'
        control.request_steering(UserInput(instruction))
        return Response(content='旧草稿')

    def inspect(_):
        assert store.record.run_runtime['capability_goal'] == goal
        assert runtime.tasks.active_task()['execution_context']['capability_goal'] == goal
        store.record.run_runtime['capability_target'] = {'id': 'cap_existing'}
        assert runtime.completion_issue() is None
        return Response(content='按更新后的目标交付。')

    model = FakeModel(insert, inspect)
    runner, control = controller(runtime, model)
    result = control.execute(lambda: runner.start('创建一个 skill 并注册'))
    assert result['status'] == 'completed'
    assert len(model.contexts) == 2
    assert runtime.tasks.active_task()['instructions'][-1]['capability_goal'] == goal


def test_ordinary_supplement_does_not_promote_draft_to_registration(goal_env):
    store, runtime = goal_env[2:]

    def insert(_):
        assert store.record.run_runtime['capability_goal'] == 'draft'
        control.request_steering(UserInput('描述再简短一点'))
        return Response(content='旧草稿')

    def inspect(_):
        assert store.record.run_runtime['capability_goal'] == 'draft'
        task = runtime.tasks.active_task()
        assert task['execution_context']['capability_goal'] == 'draft'
        assert 'capability_goal' not in task['instructions'][-1]
        return Response(content='[[PARTIAL]] 已保留草稿目标，能力尚未创建。')

    runner, control = controller(runtime, FakeModel(insert, inspect))
    assert control.execute(lambda: runner.start('创建一个 skill，只创建草稿，不要注册'))['status'] == 'partial'


def test_goal_change_preserves_plan_review_and_rejects_conflicting_replay(task_env):
    store, manager = task_env
    before = completed_plan(store, manager)
    task = manager.add_instruction('改为只交付草稿', instruction_id='new_goal',
                                   run_id='run_current', capability_goal='draft')
    assert task['execution_context']['capability_goal'] == 'draft'
    assert task['nodes'] == before['nodes'] and task['verification_passed']
    assert '用户补充' in manager.completion_issue()
    reviewed = manager.update_plan(expected_revision=task['plan_revision'], upsert=[])
    assert manager.completion_issue() is None
    assert manager.add_instruction('改为只交付草稿', instruction_id='new_goal',
                                   run_id='run_current', capability_goal='draft') == reviewed
    with pytest.raises(ToolError) as caught:
        manager.add_instruction('改为只交付草稿', instruction_id='new_goal',
                                run_id='run_current', capability_goal='registered')
    assert caught.value.error_type == 'instruction_conflict'


@pytest.mark.parametrize('goal', ['unknown', '', True, ['draft']])
def test_invalid_capability_goal_cannot_partially_write_instruction(task_env, goal):
    _, manager = task_env
    before = manager.active_task()
    with pytest.raises(ValueError):
        manager.add_instruction('新目标', instruction_id='bad_goal', run_id='run_current', capability_goal=goal)
    assert manager.active_task() == before


@pytest.mark.parametrize('cutpoint', ['task_saved', 'session_saved'])
def test_goal_change_restores_once_across_task_and_session_checkpoints(goal_env, monkeypatch, cutpoint):
    store, runtime = goal_env[2:]

    class ProcessExit(BaseException):
        """模拟进程退出，不执行普通失败收尾。"""

    def insert(_):
        control.request_steering(UserInput('继续创建 skill，但只创建草稿，不要注册'), 'new_goal')
        return Response(content='旧草稿')

    runner, control = controller(runtime, FakeModel(insert))
    if cutpoint == 'task_saved':
        add_instruction = runtime.tasks.add_instruction

        def crash_after_task(*args, **kwargs):
            add_instruction(*args, **kwargs)
            raise ProcessExit

        monkeypatch.setattr(runtime.tasks, 'add_instruction', crash_after_task)
    else:
        def crash_before_ack(_):
            raise ProcessExit

        monkeypatch.setattr(control.inbox, 'ack', crash_before_ack)
    with pytest.raises(ProcessExit):
        control.execute(lambda: runner.start('创建一个 skill 并注册'))
    recovered = Session(store.root, store.id)
    resumed_runtime = ToolRuntime(recovered, runtime.access, permission_mode='auto', providers=[])
    try:
        def inspect(_):
            assert recovered.record.run_runtime['capability_goal'] == 'draft'
            assert resumed_runtime.tasks.active_task()['execution_context']['capability_goal'] == 'draft'
            return Response(content='[[PARTIAL]] 已恢复草稿目标，能力尚未创建。')

        resumed, resumed_control = controller(resumed_runtime, FakeModel(inspect), recovered.record.run_id)
        assert resumed_control.execute(resumed.resume)['status'] == 'partial'
        assert len([item for item in resumed_runtime.tasks.active_task()['instructions'] if item['id'] == 'new_goal']) == 1
        assert recovered.record.run_runtime['applied_steering'] == ['new_goal']
        assert not resumed_control.inbox.peek()
    finally:
        resumed_runtime.close()

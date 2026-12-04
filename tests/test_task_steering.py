"""验证同一逻辑运行的补充审计、崩溃重放和计划复核边界。"""

import pytest

from genesisai.core.memory import TaskService
from genesisai.core.persistence.session import Session
from genesisai.shared.security import ToolError


@pytest.fixture
def task_env(tmp_path):
    workspace = tmp_path / 'workspace'
    workspace.mkdir()
    store = Session(tmp_path / 'app', workspace=workspace)
    store.record.run_id = 'run_current'
    store.record.run_runtime.update(execution_requested=True, constraints={'read_only': False})
    store.record.run_runtime['budget'].update(model_calls=20, total_tokens=50000)
    store.record.run_runtime['usage'].update(model_calls=4, total_tokens=3000)
    store.record.usage = {'prompt_tokens': 2500, 'completion_tokens': 500, 'total_tokens': 3000}
    store.record.limits = {'rounds': 20, 'tools': None, 'total_tokens': 50000}
    store.commit()
    manager = TaskService(store)
    manager.begin_task('保留原始目标并完成验证', run_id=store.record.run_id)
    return store, manager


def completed_plan(store, manager):
    """使用真实计划证据规则准备已完成节点，任务尚未最终交付。"""
    manager.update_plan(expected_revision=0, upsert=[
        {'id': 'work', 'kind': 'step', 'text': '检查当前实现'},
        {'id': 'accept', 'kind': 'acceptance', 'text': '通过验证', 'requires_verification': True},
    ])
    facts = [{'kind': 'verification', 'passed': True}]
    store.record.calls['verified_call'] = {
        'call': {'name': 'run_commands'}, 'state': 'succeeded',
        'result': {'ok': True, 'data': {}, 'observations': facts},
    }
    manager.observe(facts, call_id='verified_call')
    return manager.update_plan(expected_revision=1, upsert=[
        {'id': 'work', 'status': 'completed', 'evidence_calls': ['verified_call']},
        {'id': 'accept', 'status': 'completed', 'evidence_calls': ['verified_call']},
    ])


def test_instruction_and_constraint_replay_survive_crash_without_runtime_reset(task_env):
    store, manager = task_env
    before_task = manager.active_task()
    before_record = store.record.snapshot()
    task = manager.add_instruction('保持离线，补充检查边界条件', instruction_id='instruction_one',
                                   run_id='run_current', constraint_changes=[{'key': 'network_forbidden', 'value': True}])
    source = task['instructions'][-1]
    assert source['id'] == 'instruction_one' and source['source'] == 'steering'
    assert source['run_id'] == 'run_current' and source['text'] == '保持离线，补充检查边界条件'
    assert source['constraint_changes'] == [{'key': 'network_forbidden', 'value': True, 'scope': 'task'}]
    assert task['id'] == before_task['id'] and task['objective'] == before_task['objective']
    assert task['run_ids'] == ['run_current']
    assert store.record.snapshot() == before_record
    # 任务补充已经独立落库；模拟在同步 Session 运行态之前中断并重新打开。
    restored = TaskService(Session(store.root, store.id, workspace=store.workspace))
    replay = restored.add_instruction('保持离线，补充检查边界条件', instruction_id='instruction_one',
        run_id='run_current', constraint_changes=[{'key': 'network_forbidden', 'value': True, 'scope': 'task'}])
    assert replay == task
    assert len(replay['instructions']) == len(before_task['instructions']) + 1
    assert len(replay['constraints']) == 1
    assert restored.effective_constraints(replay, 'run_current')['network_forbidden'] is True


def test_plan_review_keeps_verified_facts_and_rejects_old_plan_version(task_env):
    store, manager = task_env
    before = completed_plan(store, manager)
    task = manager.add_instruction('交付前解释边界条件', instruction_id='review_one', run_id='run_current')
    assert task['plan_revision'] == before['plan_revision'] + 1
    assert task['plan_ready'] is False and task['plan_review_required'] is True
    assert task['status'] == 'planning'
    for key in ('nodes', 'observations', 'observed_calls', 'call_versions', 'verification_passed',
                'verification_required', 'verification_revision', 'last_verification_at', 'change_revision'):
        assert task[key] == before[key]
    assert '用户补充' in manager.completion_issue()
    assert manager.read()['plan_review_required'] is True
    assert manager.context()['plan_ready'] is False
    with pytest.raises(ToolError) as exc:
        manager.update_plan(expected_revision=before['plan_revision'], upsert=[])
    assert exc.value.error_type == 'revision_conflict'
    assert manager.active_task()['plan_review_required'] is True
    manager.finish('completed', '旧完成状态不能直接交付')
    assert manager.active_task()['status'] == 'planning'
    reviewed = manager.update_plan(expected_revision=task['plan_revision'], upsert=[])
    assert reviewed['plan_ready'] is True and reviewed['plan_review_required'] is False
    assert reviewed['nodes'] == before['nodes']
    assert reviewed['verification_passed'] is True and manager.completion_issue() is None
    # 后续状态已推进时重放旧补充，不再次使计划失效。
    assert manager.add_instruction('交付前解释边界条件', instruction_id='review_one', run_id='run_current') == reviewed
    manager.finish('completed', '已按补充要求完成')
    assert manager.active_task()['status'] == 'completed'


def test_replanning_does_not_erase_a_failed_verification(task_env):
    store, manager = task_env
    completed_plan(store, manager)
    manager.observe([{'kind': 'verification', 'passed': False}], call_id='failed_check')
    before = manager.active_task()
    task = manager.add_instruction('保留失败记录，继续修复', instruction_id='failed_review', run_id='run_current')
    assert task['status'] == 'needs_verification'
    assert task['verification_required'] is True and task['verification_passed'] is False
    assert task['observations'] == before['observations'] and task['nodes'] == before['nodes']
    reviewed = manager.update_plan(expected_revision=task['plan_revision'], upsert=[])
    assert reviewed['status'] == 'needs_verification'
    assert reviewed['verification_required'] is True and reviewed['verification_passed'] is False
    assert reviewed['observations'] == before['observations']
    assert '未通过' in manager.completion_issue()
    manager.finish('completed', '不能忽略原失败')
    assert manager.active_task()['status'] == 'needs_verification'


def test_unplanned_question_does_not_require_a_plan_after_short_supplement(task_env):
    store, manager = task_env
    task = manager.add_instruction('请简短一些', instruction_id='brief', run_id='run_current')
    assert task['plan_revision'] == 0 and task['nodes'] == []
    assert task['plan_review_required'] is False
    assert manager.completion_issue() is None
    manager.finish('completed', '简短答复')
    assert manager.active_task()['status'] == 'completed'


def test_constraint_revocation_has_source_and_keeps_other_scope(task_env):
    _, manager = task_env
    first = manager.add_instruction('当前只读且禁止联网', instruction_id='limits_one', run_id='run_current',
        constraint_changes=[{'key': 'read_only', 'value': True},
                            {'key': 'network_forbidden', 'value': True, 'scope': 'turn'}])
    second = manager.add_instruction('仅取消任务只读限制', instruction_id='limits_two', run_id='run_current',
        constraint_changes=[{'key': 'read_only', 'value': False}])
    old = next(item for item in second['constraints'] if item['id'] == first['constraints'][0]['id'])
    assert old['status'] == 'revoked' and old['revoked_by'] == 'limits_two'
    assert old['revoked_at'] == second['instructions'][-1]['created_at']
    assert second['constraints'][-1]['source_id'] == 'limits_two'
    assert second['constraints'][-1]['source_run_id'] == 'run_current'
    assert second['constraints'][-1]['expires'] == 'task_end'
    assert manager.effective_constraints(second, 'run_current') == {'read_only': False, 'network_forbidden': True}
    assert manager.effective_constraints(second, 'run_other') == {'read_only': False, 'network_forbidden': False}


@pytest.mark.parametrize('changes', [
    {}, 'read_only', [None], [{}], [{'key': 'read_only'}],
    [{'key': 'unknown', 'value': True}], [{'key': ['read_only'], 'value': True}],
    [{'key': 'read_only', 'value': 1}], [{'key': 'read_only', 'value': 'false'}],
    [{'key': 'read_only', 'value': True, 'scope': 'session'}],
    [{'key': 'read_only', 'value': True, 'scope': []}],
    [{'key': 'read_only', 'value': True, 'source': 'system'}],
    [{'key': 'read_only', 'value': True}, {'key': 'network_forbidden', 'value': None}],
])
def test_invalid_constraint_batch_has_no_partial_audit_or_revocation(task_env, changes):
    _, manager = task_env
    before = manager.active_task()
    with pytest.raises(ValueError):
        manager.add_instruction('无效约束不得部分落库', instruction_id='invalid', run_id='run_current',
                                constraint_changes=changes)
    assert manager.active_task() == before


@pytest.mark.parametrize('instruction, identifier', [('', 'one'), ('  ', 'one'), (None, 'one'),
                                                    ('补充', ''), ('补充', None), ('补充', ' bad ')])
def test_invalid_instruction_identity_does_not_mutate_task(task_env, instruction, identifier):
    _, manager = task_env
    before = manager.active_task()
    with pytest.raises(ValueError):
        manager.add_instruction(instruction, instruction_id=identifier, run_id='run_current')
    assert manager.active_task() == before


@pytest.mark.parametrize('text, changes', [('不同正文', None),
                                         ('原正文', [{'key': 'read_only', 'value': True}])])
def test_reused_instruction_id_with_different_payload_is_rejected(task_env, text, changes):
    _, manager = task_env
    first = manager.add_instruction('原正文', instruction_id='same_id', run_id='run_current')
    with pytest.raises(ToolError) as exc:
        manager.add_instruction(text, instruction_id='same_id', run_id='run_current', constraint_changes=changes)
    assert exc.value.error_type == 'instruction_conflict'
    assert manager.active_task() == first


def test_redacted_instruction_still_replays_by_original_request_digest(task_env):
    store, manager = task_env
    secret = 'fixture-private-steering-value'
    store.get_logger().add_secret(secret)
    text = '本地凭据占位值 ' + secret
    first = manager.add_instruction(text, instruction_id='redacted_one', run_id='run_current')
    assert secret not in first['instructions'][-1]['text']
    assert manager.add_instruction(text, instruction_id='redacted_one', run_id='run_current') == first


def test_new_or_previous_run_cannot_append_to_current_logical_run(task_env):
    store, manager = task_env
    before = manager.active_task()
    with pytest.raises(ToolError) as exc:
        manager.add_instruction('不能隐式新建运行', instruction_id='new_run', run_id='run_new')
    assert exc.value.error_type == 'task_run_mismatch'
    assert manager.active_task() == before
    manager.begin_task('后续运行', run_id='run_next')
    store.record.run_id = 'run_next'
    before = manager.active_task()
    with pytest.raises(ToolError) as exc:
        manager.add_instruction('拒绝旧运行迟到补充', instruction_id='old_run', run_id='run_current')
    assert exc.value.error_type == 'task_run_mismatch'
    assert manager.active_task() == before
    store.record.run_id = 'run_unregistered'
    with pytest.raises(ToolError) as exc:
        manager.add_instruction('当前运行尚未参与此任务', instruction_id='not_registered', run_id='run_unregistered')
    assert exc.value.error_type == 'task_run_mismatch'
    assert manager.active_task() == before


@pytest.mark.parametrize('status', ['completed', 'cancelled', 'superseded'])
def test_terminal_task_is_not_reopened_by_steering(task_env, status):
    _, manager = task_env
    task = manager.active_task()
    task['status'] = status
    before = manager._put(task)
    with pytest.raises(ToolError) as exc:
        manager.add_instruction('不能重开旧任务', instruction_id='late', run_id='run_current')
    assert exc.value.error_type == 'project_task_missing'
    assert manager.active_task() == before


def test_missing_task_is_not_created_by_steering(tmp_path):
    store = Session(tmp_path / 'app', workspace=tmp_path)
    store.record.run_id = 'run_current'
    manager = TaskService(store)
    with pytest.raises(ToolError) as exc:
        manager.add_instruction('不存在的任务', instruction_id='missing', run_id='run_current')
    assert exc.value.error_type == 'project_task_missing'
    assert manager.active_task() is None

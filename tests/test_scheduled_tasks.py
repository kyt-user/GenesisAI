"""定时任务经过统一应用宿主和真实 Runner，不复制业务执行或恢复逻辑。"""

from copy import deepcopy
import json
import threading
import time
import uuid

import pytest

from genesisai.app.service import ApplicationService
from genesisai.app.service_journal import ServiceError
from genesisai.app.schedule_time import format_time, parse_time
from genesisai.core.persistence.session import Session
from genesisai.shared.messages import Response
from test_acceptance import FakeModel
from test_application_service import EchoModel, GateModel, tool


class Clock:
    def __init__(self, now='2026-12-09T00:00:00Z'):
        self.now = parse_time(now)

    def __call__(self):
        return self.now


@pytest.fixture
def make_host(tmp_path):
    services = []
    def create(clock, factory=EchoModel, *, root=None, background=False):
        service = ApplicationService(root or tmp_path / ('app-' + str(len(services))), workspace=tmp_path / 'workspace',
                                     model_factory=factory, runtime_options={'providers': [], 'seconds': 30},
                                     schedule_clock=clock, start_scheduler=background)
        services.append(service)
        return service
    yield create
    for service in reversed(services):
        service.close()


def command(service, operation, payload, request_id=None):
    return service.submit({'request_id': request_id or uuid.uuid4().hex, 'operation': operation, 'payload': payload})


def definition(service, clock, *, kind='once', mode='user', delta=0):
    timing = {'kind': kind, 'timezone': 'Asia/Shanghai'}
    timing.update({'at': format_time(clock.now + delta)} if kind == 'once' else {'start_at': format_time(clock.now + delta), 'seconds': 10})
    return {'name': '定时问候', 'text': '你好', 'scope': {'workspace': str(service.workspace), 'permission_mode': mode},
            'timing': timing, 'enabled': True}


def create(service, payload):
    return command(service, 'schedule_create', payload)['result']['schedule_id']


def wait_for(service, identity, predicate, timeout=12):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        service.scheduler.tick()
        state = service.schedules(identity)
        if predicate(state):
            return state
        time.sleep(.02)
    pytest.fail('调度状态未达到预期：' + json.dumps(service.schedules(identity), ensure_ascii=False))


def test_once_runs_via_application_service_exactly_once(make_host):
    clock = Clock()
    service = make_host(clock)
    payload = definition(service, clock)
    first = command(service, 'schedule_create', payload, 'same-rule')
    assert command(service, 'schedule_create', payload, 'same-rule') == first
    identity = first['result']['schedule_id']
    state = wait_for(service, identity, lambda row: row['schedule']['status'] == 'completed')
    for _ in range(3):
        service.scheduler.tick()
    assert len(service.schedules(identity)['runs']) == 1
    run = state['runs'][0]
    assert run['status'] == 'completed' and run['due_count'] == 1
    assert service.receipt(run['request_id'])['result']['status'] == 'completed'
    assert Session.inspect(service.root, run['session_id'])[0]['permission_mode'] == 'user'


def test_background_scheduler_keeps_running_without_clients(make_host):
    clock = Clock()
    service = make_host(clock, background=True)
    identity = create(service, definition(service, clock, delta=5))
    clock.now += 5
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline and not service.schedules(identity)['runs']:
        time.sleep(.05)
    assert service.schedules(identity)['runs']
    assert service.scheduler.thread.is_alive()


def test_restart_coalesces_downtime_and_preserves_history(make_host):
    clock = Clock()
    service = make_host(clock)
    identity = create(service, definition(service, clock, kind='interval', delta=10))
    root = service.root
    service.close()
    clock.now += 35
    assert not service.schedules(identity)['runs']
    restored = make_host(clock, root=root)
    state = wait_for(restored, identity, lambda row: row['runs'] and row['runs'][0]['status'] == 'completed')
    assert len(state['runs']) == 1
    assert state['runs'][0]['due_count'] == 3 and state['runs'][0]['missed_count'] == 2
    assert state['schedule']['next_at'] == format_time(clock.now + 5)
    restored.close()
    again = make_host(clock, root=root)
    again.scheduler.tick()
    assert len(again.schedules(identity)['runs']) == 1


def test_closed_host_cannot_reconcile_after_new_host_acquires_lock(make_host, monkeypatch):
    clock = Clock()
    old = make_host(clock)
    old.close()
    restored = make_host(clock, root=old.root)
    def forbidden():
        raise AssertionError('已释放HostLock的旧宿主不能再写调度状态')
    monkeypatch.setattr(old.scheduler, 'reconcile', forbidden)
    old.close()
    assert not restored._stopping


def test_busy_rule_merges_ticks_and_never_overlaps(make_host):
    clock, entered, gate = Clock(), threading.Event(), threading.Event()
    models = []
    def factory():
        model = GateModel(gate, entered) if not models else EchoModel()
        models.append(model)
        return model
    service = make_host(clock, factory)
    identity = create(service, definition(service, clock, kind='interval'))
    service.scheduler.tick()
    assert entered.wait(5)
    clock.now += 35
    service.scheduler.tick()
    assert service.schedules(identity)['schedule']['pending_count'] == 3
    assert len(models) == 1
    gate.set()
    state = wait_for(service, identity, lambda row: len(row['runs']) == 2 and all(run['status'] == 'completed' for run in row['runs']))
    assert state['runs'][0]['due_count'] == 3
    assert state['runs'][0]['session_id'] != state['runs'][1]['session_id']


def test_waiting_approval_occupies_rule_without_inherited_grants(make_host):
    clock = Clock()
    service = make_host(clock, lambda: FakeModel(tool('editor', {'operation': 'create', 'path': 'scheduled.py', 'content': 'value = 1\n'}, 'scheduled-edit'), Response(content='完成')))
    identity = create(service, definition(service, clock, kind='interval'))
    state = wait_for(service, identity, lambda row: row['schedule']['status'] == 'awaiting_confirmation')
    first = state['schedule']['active_occurrence']
    assert not (service.workspace / 'scheduled.py').exists()
    clock.now += 25
    service.scheduler.tick()
    assert len(service.schedules(identity)['runs']) == 1
    assert service.schedules(identity)['schedule']['pending_count'] == 2
    with pytest.raises(ServiceError, match='当前规则仍有'):
        command(service, 'schedule_update', {'schedule_id': identity, 'definition': definition(service, clock)})
    command(service, 'schedule_cancel', {'schedule_id': identity, 'occurrence_id': first['id']})
    state = wait_for(service, identity, lambda row: len(row['runs']) == 2 and row['schedule']['status'] == 'awaiting_confirmation')
    second = state['schedule']['active_occurrence']
    assert second['session_id'] != first['session_id']
    store, _ = Session.inspect(service.root, second['session_id'])
    assert store['permission_mode'] == 'user' and not store['authorizations']
    assert not (service.workspace / 'scheduled.py').exists()


def test_separate_rules_keep_workspaces_permissions_and_approvals_isolated(make_host):
    clock = Clock()
    service = make_host(clock, lambda: FakeModel(tool('editor', {'operation': 'create', 'path': 'isolated.py', 'content': 'value = 1\n'}, 'isolated-edit'), Response(content='完成')))
    first_payload = definition(service, clock)
    second_payload = definition(service, clock, mode='auto')
    second_payload['scope']['workspace'] = str(service.workspace.parent / 'second-workspace')
    first, second = create(service, first_payload), create(service, second_payload)
    waiting = wait_for(service, first, lambda row: row['schedule']['status'] == 'awaiting_confirmation')
    done = wait_for(service, second, lambda row: row['schedule']['status'] == 'completed')
    from pathlib import Path
    assert not (service.workspace / 'isolated.py').exists()
    assert (Path(second_payload['scope']['workspace']) / 'isolated.py').is_file()
    pending_session = waiting['runs'][0]['session_id']
    snapshot = service.snapshot(pending_session)['session']
    approval = {'call_id': snapshot['pending_confirmation']['call_id'], 'digest': snapshot['pending_confirmation']['digest'],
                'run_id': done['runs'][0]['run_id'], 'approve': True}
    with pytest.raises(ServiceError) as stale:
        service.submit({'request_id': 'wrong-rule-approval', 'operation': 'approve', 'session_id': pending_session, 'payload': approval})
    assert stale.value.status == 409
    approval['run_id'] = snapshot['run_id']
    service.submit({'request_id': 'right-rule-approval', 'operation': 'approve', 'session_id': pending_session, 'payload': approval})
    wait_for(service, first, lambda row: row['schedule']['status'] == 'completed')
    assert (service.workspace / 'isolated.py').is_file()


def test_pause_keeps_active_task_and_resume_skips_paused_period(make_host):
    clock, entered, gate = Clock(), threading.Event(), threading.Event()
    service = make_host(clock, lambda: GateModel(gate, entered))
    identity = create(service, definition(service, clock, kind='interval'))
    service.scheduler.tick()
    assert entered.wait(5)
    command(service, 'schedule_enabled', {'schedule_id': identity, 'enabled': False})
    assert service.schedules(identity)['schedule']['active_occurrence']
    clock.now += 95
    service.scheduler.tick()
    assert service.schedules(identity)['schedule']['pending_count'] == 0
    gate.set()
    wait_for(service, identity, lambda row: row['schedule']['status'] == 'disabled')
    command(service, 'schedule_enabled', {'schedule_id': identity, 'enabled': True})
    state = service.schedules(identity)
    assert state['schedule']['next_at'] == format_time(clock.now + 5)
    assert len(state['runs']) == 1


def test_unknown_dispatch_after_restart_blocks_new_runs_until_explicit_cancel(make_host, monkeypatch):
    clock = Clock()
    service = make_host(clock)
    identity = create(service, definition(service, clock, kind='interval'))
    original = service.submit
    def interrupted(command_value):
        if command_value['operation'] == 'submit':
            raise RuntimeError('模拟创建会话后宿主中断')
        return original(command_value)
    monkeypatch.setattr(service, 'submit', interrupted)
    service.scheduler.tick()
    state = service.schedules(identity)
    occurrence = state['schedule']['active_occurrence']['id']
    assert state['schedule']['status'] == 'blocked'
    root = service.root
    service.close()
    clock.now += 35
    restored = make_host(clock, root=root)
    restored.scheduler.tick()
    state = restored.schedules(identity)
    assert len(state['runs']) == 1 and state['schedule']['status'] == 'blocked'
    assert state['schedule']['pending_count'] == 3
    command(restored, 'schedule_cancel', {'schedule_id': identity, 'occurrence_id': occurrence})
    state = wait_for(restored, identity, lambda row: len(row['runs']) == 2 and row['runs'][0]['status'] == 'completed')
    assert state['runs'][1]['status'] == 'cancelled'


def test_definition_revision_does_not_skip_new_time_covered_by_old_definition(make_host):
    clock = Clock()
    service = make_host(clock)
    old = definition(service, clock)
    identity = create(service, old)
    wait_for(service, identity, lambda row: row['schedule']['status'] == 'completed')
    command(service, 'schedule_update', {'schedule_id': identity, 'definition': old})
    service.scheduler.tick()
    assert len(service.schedules(identity)['runs']) == 1
    renamed = {**old, 'name': '仅修改显示名称'}
    command(service, 'schedule_update', {'schedule_id': identity, 'definition': renamed})
    service.scheduler.tick()
    assert len(service.schedules(identity)['runs']) == 1
    assert service.schedules(identity)['schedule']['revision'] == 1
    revised = deepcopy(old)
    revised['text'] = '你好，新目标'
    revised['timing']['at'] = format_time(clock.now - 60)
    command(service, 'schedule_update', {'schedule_id': identity, 'definition': revised})
    state = wait_for(service, identity, lambda row: len(row['runs']) == 2 and row['runs'][0]['status'] == 'completed')
    assert state['schedule']['revision'] == 2
    assert [run['revision'] for run in state['runs']] == [2, 1]


def test_once_dst_offset_catchup_is_one_run_after_downtime(make_host):
    clock = Clock('2026-11-01T04:00:00Z')
    service = make_host(clock)
    payload = definition(service, clock)
    payload['timing'] = {'kind': 'once', 'timezone': 'America/New_York', 'at': '2026-11-01T01:30:00-05:00'}
    identity = create(service, payload)
    root = service.root
    service.close()
    clock.now = parse_time('2026-11-02T12:00:00Z')
    restored = make_host(clock, root=root)
    state = wait_for(restored, identity, lambda row: row['schedule']['status'] == 'completed')
    assert len(state['runs']) == 1
    assert state['runs'][0]['scheduled_at'] == '2026-11-01T06:30:00Z'


@pytest.mark.parametrize('mutation', [
    lambda value: value.pop('scope'),
    lambda value: value['scope'].pop('permission_mode'),
    lambda value: value['scope'].update(authorizations=['inherited']),
    lambda value: value['scope'].update(workspace='relative/path'),
    lambda value: value['timing'].update(unrecognized_time='09:00'),
    lambda value: value['timing'].update(timezone='No/SuchZone'),
    lambda value: value.update(enabled='true'),
])
def test_rule_schema_rejects_implicit_scope_or_unknown_time_fields(make_host, mutation):
    clock = Clock()
    service = make_host(clock)
    payload = definition(service, clock)
    mutation(payload)
    with pytest.raises(ServiceError) as error:
        create(service, payload)
    assert error.value.status == 400
    assert not service.schedules()['schedules']


def test_business_failure_is_recorded_and_does_not_become_success(make_host):
    clock = Clock()
    service = make_host(clock, lambda: FakeModel(RuntimeError('fixture failure')))
    identity = create(service, definition(service, clock))
    state = wait_for(service, identity, lambda row: row['runs'] and row['runs'][0]['status'] == 'failed')
    assert state['runs'][0]['answer']
    assert service.receipt(state['runs'][0]['request_id'])['status'] == 'succeeded'
    service.scheduler.tick()
    assert service.schedules(identity)['schedule']['status'] == 'failed'


def test_late_cancellation_cannot_overwrite_completed_schedule_result(make_host):
    clock = Clock()
    service = make_host(clock)
    identity = create(service, definition(service, clock))
    service.scheduler.tick()
    occurrence = service.schedules(identity)['runs'][0]
    deadline = time.monotonic() + 10
    while service.receipt(occurrence['request_id'])['status'] != 'succeeded' and time.monotonic() < deadline:
        time.sleep(.02)
    with pytest.raises(ServiceError) as stale:
        command(service, 'schedule_cancel', {'schedule_id': identity, 'occurrence_id': occurrence['id']})
    assert stale.value.status == 409
    assert service.schedules(identity)['runs'][0]['status'] == 'completed'


def test_unknown_500_during_dispatch_keeps_rule_occupied(make_host, monkeypatch):
    clock = Clock()
    service = make_host(clock)
    identity = create(service, definition(service, clock, kind='interval'))
    original = service.submit
    def failed_after_create(command_value):
        if command_value['operation'] == 'submit':
            raise ServiceError('internal_error', '未知受理结果', 500)
        return original(command_value)
    monkeypatch.setattr(service, 'submit', failed_after_create)
    service.scheduler.tick()
    clock.now += 35
    service.scheduler.tick()
    state = service.schedules(identity)
    assert state['schedule']['status'] == 'blocked'
    assert len(state['runs']) == 1 and state['schedule']['pending_count'] == 3


def test_manual_followup_in_execution_session_cannot_replace_scheduled_result(make_host):
    clock = Clock()
    service = make_host(clock)
    identity = create(service, definition(service, clock))
    service.scheduler.tick()
    occurrence = service.schedules(identity)['runs'][0]
    deadline = time.monotonic() + 10
    while service.receipt(occurrence['request_id'])['status'] != 'succeeded' and time.monotonic() < deadline:
        time.sleep(.02)
    scheduled = service.schedules(identity)['runs'][0]
    # 此处刻意不让调度器轮询；用户紧接着在执行会话提交另一项任务。
    followup = service.submit({'request_id': 'manual-next', 'operation': 'submit', 'session_id': occurrence['session_id'], 'payload': {'text': '你好，手动后续'}})
    while service.receipt(followup['request_id'])['status'] != 'succeeded' and time.monotonic() < deadline:
        time.sleep(.02)
    service.scheduler.tick()
    preserved = service.schedules(identity)['runs'][0]
    assert preserved['run_id'] == scheduled['run_id']
    assert preserved['answer'] == scheduled['answer']
    assert preserved['status'] == 'completed'
    assert service.snapshot(occurrence['session_id'])['session']['run_id'] != preserved['run_id']


@pytest.mark.local_service
def test_http_clients_share_schedule_definitions_and_idempotent_commands(tmp_path, monkeypatch, capsys):
    from genesisai.app.client import ServiceClient, ServiceClientError
    from genesisai.app.server import ServiceHTTPServer
    from test_application_service import TOKEN
    clock = Clock()
    service = ApplicationService(tmp_path / 'root', workspace=tmp_path / 'workspace', model_factory=EchoModel,
                                 runtime_options={'providers': []}, schedule_clock=clock, start_scheduler=False)
    server = ServiceHTTPServer(service, port=0, token=TOKEN)
    thread = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': .02}, daemon=True)
    thread.start()
    try:
        first = ServiceClient('http://127.0.0.1:' + str(server.server_address[1]), TOKEN)
        second = ServiceClient(first.endpoint, TOKEN)
        payload = definition(service, clock, delta=30)
        receipt = first.command('schedule_create', payload, request_id='same-definition')
        assert second.command('schedule_create', payload, request_id='same-definition') == receipt
        identity = receipt['result']['schedule_id']
        assert second.request('/schedules')['schedules'][0]['id'] == identity
        second.command('schedule_enabled', {'schedule_id': identity, 'enabled': False})
        assert not first.request('/schedules/' + identity)['schedule']['enabled']
        payload['name'] = '另一任务'
        with pytest.raises(ServiceClientError) as conflict:
            second.command('schedule_create', payload, request_id='same-definition')
        assert conflict.value.status == 409
        from genesisai.app.cli import main
        plan = tmp_path / '终端 计划.json'
        plan.write_text(json.dumps(payload, ensure_ascii=False), encoding='utf-8')
        monkeypatch.setenv('GENESISAI_SERVICE_TOKEN', TOKEN)
        inputs = iter(['/schedule-create ' + str(plan), '/schedules', '/schedule-off ' + identity,
                       '/schedule ' + identity, '/quit'])
        monkeypatch.setattr('builtins.input', lambda *args: next(inputs))
        assert main(['--connect', first.endpoint]) == 0
        assert '定时问候' in capsys.readouterr().out
        assert len(service.schedules()['schedules']) == 2
    finally:
        server.shutdown()
        server.server_close()
        thread.join(5)
        service.close()

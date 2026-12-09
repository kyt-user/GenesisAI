"""跨进程共享额度、异常保留、重复提交与恢复的确定性测试。"""
import json
import subprocess
import sys
import time
import pytest

from genesisai.shared.request_budget import BudgetConflict, SharedBudget
from test_capability_lifecycle import capability_runtime  # noqa: F401
from test_request_budget import waiting_response


def account(tmp_path, **limits):
    budget = SharedBudget(tmp_path / 'budget.sqlite3')
    budget.create_scope('parent', **limits)
    budget.create_scope('child', parent='parent', tokens=1000, requests=20, tools=20)
    return budget


def test_parent_and_child_charge_both_levels_and_settle_once(tmp_path):
    budget = account(tmp_path, tokens=100, requests=3, tools=2)
    assert budget.reserve('child', 'one', 60)['allowed']
    assert budget.snapshot('parent')['charged_tokens'] == 60
    assert not budget.reserve('parent', 'two', 50)['allowed']
    budget.settle('child', 'one', 20)
    budget.settle('child', 'one', 20)
    assert budget.snapshot('parent')['charged_tokens'] == 20
    assert budget.reserve('parent', 'two', 50)['allowed']
    assert not budget.reserve('parent', 'two', 50)['allowed']
    with pytest.raises(BudgetConflict):
        budget.settle('child', 'one', 0)
    assert budget.snapshot('parent')['requests'] == 2


def test_unknown_usage_and_abandoned_reservations_survive_reopen(tmp_path):
    budget = account(tmp_path, tokens=100, requests=4)
    assert budget.reserve('child', 'unknown', 60)['allowed']
    budget.settle('child', 'unknown', None)
    assert budget.reserve('child', 'lost_process', 30)['allowed']
    reopened = SharedBudget(budget.path)
    state = reopened.snapshot('parent')
    assert state['charged_tokens'] == 90 and state['unknown_usage_calls'] == 1
    assert list(state['pending'].values()) == [30]
    assert not reopened.reserve('parent', 'after_restart', 11)['allowed']
    reopened.create_scope('parent', tokens=100, requests=4)
    assert reopened.snapshot('parent')['charged_tokens'] == 90


def test_child_cannot_expand_parent_request_deadline_or_tool_budget(tmp_path):
    budget = account(tmp_path, requests=1, tools=1)
    assert budget.reserve('child', 'request', 1)['allowed']
    assert budget.reserve('parent', 'blocked', 1)['reason'] == 'requests'
    assert budget.claim_tool('child', 'call')['allowed']
    assert budget.claim_tool('child', 'call')['reused']
    assert budget.claim_tool('parent', 'other')['reason'] == 'tools'
    expired = SharedBudget(tmp_path / 'expired.sqlite3')
    expired.create_scope('parent', deadline=time.time() - 1)
    expired.create_scope('child', parent='parent', deadline=time.time() + 1000)
    assert expired.reserve('child', 'blocked', 1)['reason'] == 'deadline'
    assert not expired.claim_tool('child', 'blocked')['allowed']


def test_shared_budget_atomic_admission_across_real_processes(tmp_path):
    budget = SharedBudget(tmp_path / 'concurrent.sqlite3')
    budget.create_scope('parent', tokens=250, requests=100)
    for i in range(8):
        budget.create_scope(str(i), parent='parent')
    script = "from genesisai.shared.request_budget import SharedBudget; import sys,json; print(json.dumps(SharedBudget(sys.argv[1]).reserve(sys.argv[2],'request',100)['allowed']))"
    workers = [subprocess.Popen([sys.executable, '-B', '-c', script, str(budget.path), str(i)],
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for i in range(8)]
    outcomes = []
    try:
        for worker in workers:
            stdout, stderr = worker.communicate(timeout=30)
            assert worker.returncode == 0, stderr
            outcomes.append(json.loads(stdout))
    finally:
        for worker in workers:
            if worker.poll() is None:
                worker.kill()
                worker.wait()
    assert sum(outcomes) == 2
    assert budget.snapshot('parent')['charged_tokens'] == 200
    assert budget.snapshot('parent')['requests'] == 2


def test_final_usage_above_estimate_is_not_hidden_or_refunded(tmp_path):
    budget = account(tmp_path, tokens=100)
    budget.reserve('child', 'request', 80)
    budget.settle('child', 'request', 120)
    assert budget.snapshot('parent')['charged_tokens'] == 120
    assert not budget.reserve('parent', 'next', 1)['allowed']


def test_identity_conflicts_and_missing_parent_never_reset_budget(tmp_path):
    budget = account(tmp_path, tokens=100)
    with pytest.raises(BudgetConflict):
        budget.create_scope('parent', tokens=200)
    with pytest.raises(BudgetConflict):
        budget.create_scope('orphan', parent='missing')
    budget.reserve('parent', 'request', 20)
    with pytest.raises(BudgetConflict):
        budget.reserve('parent', 'request', 21)
    with pytest.raises(BudgetConflict):
        budget.settle('parent', 'missing', 1)
    assert budget.snapshot('parent')['charged_tokens'] == 20


def test_user_pause_extends_only_once_and_cannot_expand_parent_deadline(tmp_path):
    budget = SharedBudget(tmp_path / 'pause.sqlite3')
    budget.create_scope('parent', deadline=100)
    budget.create_scope('child', parent='parent', deadline=80)
    result = budget.resume_clock('child', 20, 50)
    assert result['deadline'] == 100 and result['resumed_seconds'] == 30
    assert budget.resume_clock('child', 20, 500)['resumed_seconds'] == 30
    assert budget.snapshot('child')['deadline'] == 100
    assert budget.resume_clock('parent', 20, 50)['deadline'] == 130
    assert budget.snapshot('child')['deadline'] == 110


@pytest.mark.parametrize('parent_requests,passed,expected_requests,expected_tokens', [(3, True, 3, 41), (2, False, 2, 24)])
def test_durable_skill_worker_shares_parent_requests_and_settles_failed_trials(capability_runtime, parent_requests, passed, expected_requests, expected_tokens):
    from genesisai.agent.loop import Runner
    from genesisai.shared.messages import Response
    from test_acceptance import FakeModel, call, response
    from test_capability_lifecycle import created, invoke, reference, skill_package
    runtime = capability_runtime
    parent = Runner(FakeModel(waiting_response({'total_tokens': 11})), runtime,
                    max_rounds=parent_requests, max_tools=4, token_budget=1000000)
    parent.start('你好')
    first = response(call('editor', {'operation': 'create', 'path': 'note.txt', 'content': 'hello'}, 'write'))
    first.usage = {'total_tokens': 13}
    child_model = FakeModel(first, Response(content='已生成', usage={'total_tokens': 17}))
    runtime.bind_model(child_model)
    item = created(runtime, skill_package())
    _, tested = invoke(runtime, 'test_capability', reference(item), wait=True)
    assert tested['ok'], tested
    assert tested['data']['report']['passed'] is passed, tested
    reference = runtime.store.record.run_runtime['shared_budget']
    snapshot = SharedBudget(reference['path']).snapshot(reference['scope'])
    assert snapshot['requests'] == expected_requests
    assert snapshot['charged_tokens'] == expected_tokens
    assert snapshot['tools'] == 2
    assert not snapshot['pending']
    assert not child_model.contexts
    assert not parent._reserve_model_request('after_child', [], [], 1)
    if not passed:
        assert tested['data']['report']['cases'][0]['code'] == 'skill_trial_failed'


def test_unknown_provider_usage_in_failed_skill_worker_remains_in_parent(capability_runtime):
    from genesisai.agent.loop import Runner
    from genesisai.shared.messages import Response
    from test_acceptance import FakeModel
    from test_capability_lifecycle import created, invoke, reference, skill_package
    runtime = capability_runtime
    parent = Runner(FakeModel(waiting_response({'total_tokens': 11})), runtime,
                    max_rounds=2, token_budget=1000000)
    parent.start('你好')
    runtime.bind_model(FakeModel(RuntimeError('独立作业模型故障，缺少实际用量')))
    item = created(runtime, skill_package())
    _, tested = invoke(runtime, 'test_capability', reference(item), wait=True)
    assert tested['ok'] and not tested['data']['report']['passed'], tested
    ref = runtime.store.record.run_runtime['shared_budget']
    snapshot = SharedBudget(ref['path']).snapshot(ref['scope'])
    assert snapshot['requests'] == 2 and snapshot['unknown_usage_calls'] == 1
    assert snapshot['charged_tokens'] > 11 and not snapshot['pending']
    assert not parent._reserve_model_request('after_failure', [], [], 1)


def test_closed_parent_denies_descendants_but_allows_inflight_settlement(tmp_path):
    budget = account(tmp_path, tokens=100, requests=5, tools=5)
    budget.reserve('child', 'inflight', 60)
    budget.claim_tool('child', 'already_claimed')
    budget.close_scope('parent', 'cancelled')
    assert budget.reserve('child', 'next', 1)['reason'] == 'closed'
    assert not budget.claim_tool('child', 'already_claimed')['allowed']
    budget.settle('child', 'inflight', None)
    assert budget.snapshot('parent')['charged_tokens'] == 60
    assert budget.snapshot('parent')['unknown_usage_calls'] == 1
    assert not SharedBudget(budget.path).reserve('child', 'after_reopen', 1)['allowed']


def test_parent_close_reaches_a_live_skill_worker_before_its_next_action(capability_runtime, tmp_path, monkeypatch):
    from genesisai.agent.loop import Runner
    from genesisai.shared.messages import Response
    from test_acceptance import FakeModel, call, response
    from test_capability_lifecycle import created, invoke, reference, skill_package
    runtime = capability_runtime
    parent = Runner(FakeModel(waiting_response({'total_tokens': 11})), runtime,
                    max_rounds=8, max_tools=8, token_budget=1000000)
    parent.start('你好')
    marker, gate = tmp_path / 'request_started', tmp_path / 'release_response'
    class WaitingModel:
        """已发送的请求等待父范围封口；随后返回工具动作供真实子循环处理。"""
        calls = 0
        def stream_chat(self, messages, tools=None, **kwargs):
            self.calls += 1
            if self.calls != 1:
                raise AssertionError('封口后不应再发模型请求')
            marker.write_text('started', encoding='utf-8')
            deadline = time.monotonic() + 30
            while not gate.exists() and time.monotonic() < deadline:
                time.sleep(.02)
            from genesisai.shared.messages import ToolCall
            result = Response(tool_calls=[ToolCall(id='after_close', name='editor',
                arguments=json.dumps({'operation': 'create', 'path': 'note.txt', 'content': 'hello'}))],
                finish_reason='tool_calls', usage={'total_tokens': 13})
            yield result
    runtime.bind_model(WaitingModel())
    item = created(runtime, skill_package())
    original_wait = runtime.jobs.wait
    def briefly(job_id, seconds=0, cancel_on_interrupt=False, emit_output=False):
        return original_wait(job_id, min(seconds, .01) if cancel_on_interrupt else seconds,
                             cancel_on_interrupt=cancel_on_interrupt, emit_output=emit_output)
    monkeypatch.setattr(runtime.jobs, 'wait', briefly)
    _, submitted = invoke(runtime, 'test_capability', reference(item))
    assert submitted['ok'] and submitted['data']['kind'] == 'capability_test', submitted
    deadline = time.monotonic() + 20
    while not marker.exists() and time.monotonic() < deadline:
        time.sleep(.05)
    assert marker.exists()
    parent.status('cancelled', '父任务已终止')
    gate.write_text('release', encoding='utf-8')
    job_id = submitted['data']['job_id']
    final = original_wait(job_id, 30)
    assert final['status'] == 'succeeded', final
    report = runtime.jobs.operation_result(job_id)['report']
    assert not report['passed']
    ref = runtime.store.record.run_runtime['shared_budget']
    snapshot = SharedBudget(ref['path']).snapshot(ref['scope'])
    assert snapshot['requests'] == 2 and snapshot['charged_tokens'] == 24
    assert snapshot['known_usage_tokens'] == 24 and snapshot['retained_tokens'] == 0
    assert snapshot['tools'] == 1 and snapshot['closed_by'] == ref['scope']
    assert not list((runtime.jobs.root / job_id).rglob('note.txt'))

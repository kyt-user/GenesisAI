"""进程在历史读取执行前退出时，恢复仍须排除本轮提问的自我引用。"""

import pytest

from genesisai.agent.loop import Runner
from genesisai.core.persistence.session import Session
from genesisai.core.tools.tool_runtime import ToolRuntime
from genesisai.shared.messages import Response
from test_acceptance import FakeModel, call, env, response


@pytest.fixture(autouse=True)
def close_runtime(env):
    yield
    env[3].close()


@pytest.mark.parametrize('read_current_question', [True, False])
def test_pending_read_after_session_restore_keeps_original_evidence_boundary(env, monkeypatch, read_current_question):
    store, runtime = env[2:]
    old = Session(store.root, workspace=store.workspace)
    old.record.messages.append({'role': 'user', 'content': '旧任务的验证码有效期明确为七分钟。'})
    old.commit()
    old_ref = old.history_projection()[-1]['metadata']['history_ref']
    target = {}

    def request_read(messages):
        current = next(message.metadata['history_ref'] for message in reversed(messages)
                       if message.role == 'user' and (message.metadata or {}).get('history_ref'))
        target['ref'] = current if read_current_question else old_ref
        return response(call('memory_read', {'ref': target['ref'], 'view': 'content'}, 'pending_history_read'))

    runner = Runner(FakeModel(request_read), runtime, max_rounds=8)

    def exit_before_pending(_):
        raise SystemExit('模拟读取已排队但尚未执行时进程退出')

    monkeypatch.setattr(runner, '_execute_pending', exit_before_pending)
    with pytest.raises(SystemExit, match='模拟'):
        runner.start('昨天任务的验证码有效期是七分钟吗？')
    assert store.record.pending[0]['id'] == 'pending_history_read'
    assert not store.record.run_runtime['history_recall']['read_evidence']
    assert 'pending_history_read' not in store.record.calls

    reopened = Session(store.root, store.id, workspace=store.workspace)
    assert reopened.record.status == 'interrupted'
    restored = ToolRuntime(reopened, runtime.access, permission_mode='auto', providers=[])
    answer = f'旧任务要求七分钟。[{target["ref"]}]'
    model = FakeModel(*(Response(content=answer) for _ in range(3)))
    resumed = Runner(model, restored, max_rounds=8)
    assert not hasattr(resumed, '_history_current_ref')
    try:
        result = resumed.resume()
        evidence = reopened.record.run_runtime['history_recall']['read_evidence']
        assert reopened.record.calls['pending_history_read']['result']['ok']
        assert reopened.record.tool_count == 1
        if read_current_question:
            assert evidence == []
            assert target['ref'] not in resumed._history_refs()
            assert result['status'] == 'partial'
            assert answer not in result['answer']
            assert reopened.record.run_runtime['stop_reason'] == 'history_evidence_gap'
        else:
            assert result['status'] == 'completed'
            assert old_ref in resumed._history_refs()
            assert [item['ref'] for item in evidence] == [old_ref]
            assert result['answer'] == answer
    finally:
        restored.close()


def test_current_question_anchor_registers_only_delivered_old_neighbor(env):
    """本轮输入只是邻文锚点；已交付的旧原文可以成为依据，提问本身不可以。"""
    store, runtime = env[2:]
    store.record.messages.append({'role': 'user', 'content': '旧约定：登录验证码有效期为七分钟。'})
    store.commit()
    old_ref = store.history_projection()[-1]['metadata']['history_ref']
    target = {}

    def read_neighbors(messages):
        assert not store.record.run_runtime['history_recall']['required']
        target['current'] = next(message.metadata['history_ref'] for message in reversed(messages)
                                 if message.role == 'user' and (message.metadata or {}).get('history_ref'))
        return response(call('memory_read', {'ref': target['current'], 'view': 'conversation',
                                            'before': 1, 'after': 0}, 'read_current_neighbors'))

    def answer_from_old_neighbor(_):
        recall = store.record.run_runtime['history_recall']
        assert recall['required']
        assert [item['ref'] for item in recall['read_evidence']] == [old_ref]
        return Response(content=f'前面的旧约定是七分钟。[{old_ref}]')

    runner = Runner(FakeModel(read_neighbors, answer_from_old_neighbor), runtime, max_rounds=6)
    result = runner.start('请查看这段输入前面的消息。')
    assert result['status'] == 'completed', result
    assert old_ref in runner._history_refs()
    assert target['current'] not in runner._history_refs()
    assert store.record.tool_count == 1

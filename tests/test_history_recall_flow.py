"""历史核实主循环：真实原文来源、检索停滞和所有回答展示出口。"""

import json

import pytest

from genesisai.agent.loop import Runner
from genesisai.core.persistence.session import Session
from genesisai.shared.messages import Response
from test_acceptance import FakeModel, call, env, response


@pytest.fixture(autouse=True)
def close_runtime(env):
    yield
    env[3].close()


def old_message(store, text, *, another_session=False):
    target = Session(store.root, workspace=store.workspace) if another_session else store
    target.record.messages.append({'role': 'user', 'content': text})
    target.commit()
    return target.history_projection()[-1]['metadata']['history_ref']


def run(env, model, text):
    events = []
    runner = Runner(model, env[3], on_event=lambda kind, value: events.append((kind, value)))
    return runner, runner.start(text), events


def test_visible_original_can_support_answer_without_another_read(env):
    store = env[2]
    ref = old_message(store, '登录任务约定：验证码有效期五分钟。')
    runner, result, events = run(env, FakeModel(Response(content=f'当时约定五分钟。[{ref}]')),
                                 '昨天登录任务验证码有效期是多少？')
    assert result['status'] == 'completed'
    assert not store.record.run_runtime['tool_activity']
    assert ref in runner._history_refs()
    assert not [value for kind, value in events if kind == 'stream_token']


def test_unverified_precise_answer_is_repaired_then_stops_without_preview(env):
    guess = '昨天约定有效期五分钟。'
    _, result, events = run(env, FakeModel(*(Response(content=guess) for _ in range(3))),
                            '昨天登录任务验证码有效期是多少？')
    state = env[2].record.run_runtime
    assert result['status'] == 'partial' and guess not in result['answer']
    assert state['history_recall']['repair_attempts'] == 2
    assert state['stop_reason'] == 'history_evidence_gap'
    assert not [value for kind, value in events if kind in {'stream_token', 'assistant_progress'}]
    assert not [m for m in env[2].record.messages if m['role'] == 'assistant' and m.get('content') == guess]


def test_fabricated_history_reference_cannot_satisfy_answer(env):
    guess = '约定五分钟。[event_0000000000000000]'
    _, result, _ = run(env, FakeModel(*(Response(content=guess) for _ in range(3))),
                       '昨天的任务约定是什么？')
    assert result['status'] == 'partial' and 'event_0000000000000000' not in result['answer']
    assert not env[2].record.run_runtime['history_recall']['read_evidence']


def test_search_excerpt_is_not_original_evidence(env):
    ref = old_message(env[2], '旧任务验证码要求十分钟，标签 RecallSearchOnly。', another_session=True)
    guess = f'有效期十分钟。[{ref}]'
    model = FakeModel(response(call('memory_search', {'query': 'RecallSearchOnly', 'corpus': 'history'}, 'find')),
                      *(Response(content=guess) for _ in range(3)))
    _, result, _ = run(env, model, '昨天任务的验证码要求是什么？')
    state = env[2].record.run_runtime['history_recall']
    assert ref in state['search_refs']
    assert not state['read_evidence'] and not state['visible_evidence']
    assert result['status'] == 'partial' and guess not in result['answer']


def test_actual_read_original_can_be_cited(env):
    ref = old_message(env[2], '旧任务验证码要求十分钟。', another_session=True)
    model = FakeModel(response(call('memory_read', {'ref': ref, 'view': 'content'}, 'read_original')),
                      Response(content=f'原始要求是十分钟。[{ref}]'))
    _, result, _ = run(env, model, '昨天任务的验证码要求是什么？')
    assert result['status'] == 'completed'
    evidence = env[2].record.run_runtime['history_recall']['read_evidence']
    assert any(item['ref'] == ref and item['end_offset'] > item['offset'] for item in evidence)


def test_changed_queries_with_empty_results_do_not_reset_stagnation(env):
    model = FakeModel(*(response(call('memory_search', {'query': query, 'corpus': 'history'}, f'search_{i}'))
                        for i, query in enumerate(['EmptyRecallAlpha', 'EmptyRecallBeta', 'EmptyRecallGamma'])))
    _, result, _ = run(env, model, '昨天任务的具体参数是什么？')
    state = env[2].record.run_runtime['history_recall']
    assert result['status'] == 'partial' and state['exhausted']
    assert state['search_attempts'] == state['stagnant_attempts'] == 3


def test_project_knowledge_lookup_does_not_require_event_reference(env):
    runner = Runner(FakeModel(), env[3])
    runner._observe_history_result(call('memory_search', {'query': '编码约定', 'corpus': 'project'}),
                                   json.dumps({'ok': True, 'data': {'matches': []}}))
    assert not runner._recall_state()['required']
    assert runner._history_answer_issue('项目知识中尚未找到相关条目。') is None


def test_tool_narrative_does_not_publish_unverified_history_fact(env):
    runner = Runner(FakeModel(), env[3])
    events = []
    runner.on_event = lambda kind, value: events.append((kind, value))
    runner._emit_assistant_progress('昨天要求是十分钟，接下来确认。',
                                   [call('memory_read', {'ref': 'event_0000000000000000'})])
    assert runner._recall_state()['required']
    assert not events


def test_strict_repeat_preserves_previous_answer_without_new_model_call(env):
    runner = Runner(FakeModel(Response(content='这里是一条回答。')), env[3])
    first = runner.start('你好')
    runner.model = FakeModel()
    second = runner.start('复述上一条回答')
    assert second['status'] == first['status'] == 'completed'
    assert second['answer'] == first['answer']
    assert not runner.model.contexts


def test_archived_tool_envelope_does_not_record_unseen_body_as_read(env):
    runner = Runner(FakeModel(), env[3])
    ref = 'event_0000000000000001'
    runner._observe_history_result(call('memory_read', {'ref': ref}), json.dumps({
        'ok': True, 'truncated': True, 'preview': '{"history_evidence": ...}', 'output_ref': 'artifact_example'}))
    assert not runner._recall_state()['read_evidence']


def test_partial_draft_without_evidence_does_not_bypass_history_gate(env):
    _, result, _ = run(env, FakeModel(Response(content='[[PARTIAL]] 昨天要求十分钟，尚未核实。')),
                       '昨天任务的验证码要求是什么？')
    assert result['status'] == 'partial' and '十分钟' not in result['answer']


def test_search_snapshot_is_persisted_and_new_steering_resets_it(env):
    _, result, _ = run(env, FakeModel(
        response(call('memory_search', {'query': 'SnapshotMissing', 'corpus': 'history'}, 'search')),
        Response(content='[[PARTIAL]] 尚无原文依据。')),
        '昨天任务的要求是什么？')
    store = env[2]
    assert result['status'] == 'partial'
    snapshot = store.record.run_runtime['history_recall']['snapshot']
    assert type(snapshot) is int and snapshot >= 0
    restored = Session(store.root, store.id, workspace=store.workspace)
    assert restored.record.run_runtime['history_recall']['snapshot'] == snapshot
    runner = Runner(FakeModel(), env[3])
    rounds, tools = store.record.rounds, store.record.tool_count
    runner._start_history_recall('补充：查询前天另一个任务。', steering=True)
    assert store.record.run_runtime['history_recall']['snapshot'] is None
    assert (store.record.rounds, store.record.tool_count) == (rounds, tools)


def test_reading_current_question_does_not_supply_historical_evidence(env):
    def read_question(messages):
        ref = next(m.metadata['history_ref'] for m in reversed(messages)
                   if m.role == 'user' and (m.metadata or {}).get('history_ref'))
        return response(call('memory_read', {'ref': ref, 'view': 'content'}, 'self_read'))
    runner, result, _ = run(env, FakeModel(read_question, Response(content='[[PARTIAL]] 无其他记录。')),
                            '昨天任务的验证码要求是什么？')
    assert result['status'] == 'partial'
    assert not runner._recall_state()['read_evidence']

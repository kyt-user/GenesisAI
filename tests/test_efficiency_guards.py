"""验证恢复次数、宿主版本和工作上下文的实际边界。"""

import copy
import json

from genesisai.agent.progress import ProgressTracker
from genesisai.core.prompt.compaction import message_units
from test_context_pipeline import budgeter, history


def test_same_repair_survives_unrelated_reads_and_restore():
    state = {}
    for index in range(3):
        tracker = ProgressTracker(state)
        tracker.observe({'name': 'read_files', 'arguments': json.dumps({'path': f'{index}.txt'})},
                        {'ok': True, 'data': {'text': str(index)}})
        assert tracker.repair('acceptance', '相同验证失败') is (index < 2)
        state = json.loads(json.dumps(state))
    state['change_revision'] = 1
    assert ProgressTracker(state).repair('acceptance', '相同验证失败')
    state['applied_steering'] = ['新要求']
    assert ProgressTracker(state).repair('acceptance', '相同验证失败')


def test_large_window_still_compacts_at_working_target(tmp_path):
    _, store, b = budgeter(tmp_path, {'max_input_tokens': 400000, 'strategy': 'basic'})
    store.record.messages = history(count=30, size=14000)
    for message in store.record.messages:
        if message['role'] == 'assistant':
            message['content'] = '已完成的详细过程说明。' * 900
    original = copy.deepcopy(store.record.messages)
    result = b.prepare(b.build('local_files'), [])
    report = store.record.run_runtime['context_report']
    assert report['trigger_tokens'] == 48000
    assert report['tokens_after'] < report['tokens_before'] * .6
    assert store.record.messages == original
    assert store.record.context_checkpoint
    message_units(b.working_messages())
    text = '\n'.join(m.content or '' for m in result)
    assert 'keep the API' in text and 'FAILED: add returns wrong value' in text


def test_current_task_old_tool_bodies_are_archived_without_model(tmp_path):
    from genesisai.core.prompt.compaction import estimate_tokens
    _, store, b = budgeter(tmp_path, {'strategy': 'basic'})
    store.record.messages = history(count=12, size=10000)
    store.commit()
    original = copy.deepcopy(store.record.messages)
    projected = b.working_messages()
    assert estimate_tokens(projected) < estimate_tokens(original) * .6
    assert store.record.messages == original
    omitted = [json.loads(m['content']) for m in projected if m['role'] == 'tool'
               and json.loads(m['content']).get('body_omitted')]
    assert omitted and all(m.get('history_ref') for m in omitted)
    assert projected[-1]['content'] == original[-1]['content']
    message_units(projected)


def test_working_target_uses_observed_token_calibration(tmp_path):
    _, store, b = budgeter(tmp_path, {'strategy': 'basic'})
    store.record.context_estimate_factor = 2
    store.record.messages = [{'role': 'user', 'content': '保留当前目标'}]
    store.commit()
    b.prepare(b.build('local_files'), [])
    assert store.record.run_runtime['context_report']['trigger_tokens'] == 24000


def test_changed_loaded_source_stops_old_host_repair(tmp_path, monkeypatch):
    import importlib.util
    import sys
    from genesisai.agent.loop import Runner
    from test_acceptance import FakeModel, call, response
    from test_development_continuation import development_env
    path = tmp_path / 'loaded.py'
    path.write_text('VALUE = 1\n', encoding='utf-8')
    name = 'genesisai._host_probe'
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setitem(sys.modules, name, module)
    (tmp_path / 'runtime').mkdir()
    _, _, _, store, runtime = development_env(tmp_path / 'runtime')
    def changed(_):
        path.write_text('VALUE = 2\n', encoding='utf-8')
        store.record.run_runtime['changed_files'] = {str(path): 'new'}
        return response(call('missing_tool', {}, 'bad'))
    model = FakeModel(changed)
    try:
        result = Runner(model, runtime).start('你好')
        assert result['status'] == 'partial'
        assert store.record.run_runtime['stop_reason'] == 'host_restart_required'
        assert store.record.run_runtime['host_restart_required'] == [name]
        assert module.VALUE == 1 and len(model.contexts) == 1
    finally:
        runtime.close()

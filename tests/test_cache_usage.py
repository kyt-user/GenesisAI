"""离线验证缓存字段、累计边界、恢复和用户可见的统计覆盖。"""

from io import StringIO
import json
import time

import httpx
import pytest
from rich.console import Console

from genesisai.agent.loop import Runner
from genesisai.app.terminal_view import CliView
from genesisai.core.persistence.session import Session
from genesisai.core.tools.tool_runtime import ToolRuntime
from genesisai.model.providers.deepseek import DeepSeekClient
from genesisai.shared.messages import Response
from genesisai.shared.security import Access
from genesisai.shared.usage import add_usage, cache_rates, normalize_usage, session_usage
from test_acceptance import FakeModel


# 只复用日志中出现的字段形状和数值，不携带原始请求或响应正文。
DEEPSEEK_USAGE = {
    'prompt_tokens': 6619, 'completion_tokens': 401, 'total_tokens': 7020,
    'prompt_tokens_details': {'audio_tokens': None, 'cache_write_tokens': None, 'cached_tokens': 5632},
    'completion_tokens_details': {'reasoning_tokens': 294},
    'prompt_cache_hit_tokens': 5632, 'prompt_cache_miss_tokens': 987,
}
COMPATIBLE_USAGE = {
    'prompt_tokens': 44262, 'completion_tokens': 100, 'total_tokens': 44362,
    'prompt_tokens_details': {'cached_tokens': 5120},
    'completion_tokens_details': {'reasoning_tokens': 20},
}


@pytest.fixture
def runtime(tmp_path):
    workspace = tmp_path / 'workspace'
    workspace.mkdir()
    store = Session(tmp_path / 'app', workspace=workspace)
    store.record.apply(grants=[str(workspace)], output=str(workspace), deadline=time.time() + 300)
    store.commit()
    rt = ToolRuntime(store, Access([workspace], workspace, store.root, workspace_root=workspace),
                     permission_mode='auto', providers=[])
    try:
        yield rt
    finally:
        rt.close()


@pytest.mark.parametrize('raw, hit, miss', [(DEEPSEEK_USAGE, 5632, 987), (COMPATIBLE_USAGE, 5120, 39142)])
def test_real_usage_shapes_have_one_cache_total(raw, hit, miss):
    usage = normalize_usage(raw)
    assert usage['prompt_cache_hit_tokens'] == hit
    assert usage['prompt_cache_miss_tokens'] == miss
    assert usage['cache_observed_prompt_tokens'] == raw['prompt_tokens']
    assert usage['cache_observed_calls'] == 1
    assert 'cache_unobserved_calls' not in usage
    assert all(type(value) is int for value in usage.values())


@pytest.mark.parametrize('raw', [
    None, {}, [], {'prompt_tokens': 100},
    {'prompt_tokens': 100, 'prompt_cache_hit_tokens': None},
    {'prompt_tokens': 100, 'prompt_cache_hit_tokens': True},
    {'prompt_tokens': 100, 'prompt_cache_hit_tokens': -1},
    {'prompt_tokens': 100, 'prompt_cache_hit_tokens': 20.5},
    {'prompt_tokens': 100, 'prompt_cache_hit_tokens': '20'},
    {'prompt_tokens': 100, 'prompt_cache_hit_tokens': 101},
    {'prompt_tokens': True, 'prompt_cache_hit_tokens': 0},
    {'prompt_tokens': 100, 'prompt_tokens_details': {'cached_tokens': -1}},
    {'prompt_tokens': 100, 'prompt_tokens_details': 'invalid'},
    {'prompt_tokens': 100, 'prompt_cache_hit_tokens': 80, 'prompt_cache_miss_tokens': 30},
    {'prompt_tokens': 100, 'prompt_cache_hit_tokens': 80, 'prompt_cache_miss_tokens': True},
    {'prompt_tokens': 100, 'prompt_cache_hit_tokens': 80, 'prompt_tokens_details': {'cached_tokens': 70}},
    {'prompt_tokens': 100, 'prompt_cache_hit_tokens': '80', 'prompt_tokens_details': {'cached_tokens': 80}},
])
def test_missing_invalid_or_conflicting_cache_is_unknown(raw):
    usage = normalize_usage(raw)
    assert usage['cache_unobserved_calls'] == 1
    assert 'prompt_cache_hit_tokens' not in usage
    assert 'prompt_cache_miss_tokens' not in usage
    assert 'cache_observed_prompt_tokens' not in usage
    assert cache_rates(usage)[0] is None


def test_weighted_rate_uses_observed_input_and_coverage_uses_all_known_input():
    usage = {}
    for raw in (
        {'prompt_tokens': 100, 'prompt_cache_hit_tokens': 80},
        {'prompt_tokens': 300, 'prompt_tokens_details': {'cached_tokens': 0}},
        {'prompt_tokens': 600}, None,
    ):
        add_usage(usage, normalize_usage(raw))
    assert usage['prompt_tokens'] == 1000
    assert usage['cache_observed_prompt_tokens'] == 400
    assert usage['prompt_cache_hit_tokens'] == 80
    assert usage['prompt_cache_miss_tokens'] == 320
    assert usage['cache_unobserved_calls'] == 2
    assert cache_rates(usage) == (0.2, 0.4)
    assert cache_rates(normalize_usage({'prompt_tokens': 100, 'prompt_cache_hit_tokens': 0})) == (0.0, 1.0)


@pytest.mark.parametrize('raw', [DEEPSEEK_USAGE, COMPATIBLE_USAGE])
def test_sdk_stream_usage_chunks_are_only_accounted_once(runtime, monkeypatch, raw):
    from model_transport import mock_model_http

    chunks = [
        {'id': 'fixture', 'object': 'chat.completion.chunk', 'created': 1, 'model': 'fixture',
         'choices': [{'index': 0, 'finish_reason': 'stop', 'delta': {'content': '完成'}}], 'usage': raw},
        {'id': 'fixture', 'object': 'chat.completion.chunk', 'created': 1, 'model': 'fixture',
         'choices': [], 'usage': raw},
    ]
    sse = ''.join('data: ' + json.dumps(chunk) + '\n\n' for chunk in chunks) + 'data: [DONE]\n\n'
    mock_model_http(monkeypatch, lambda request: httpx.Response(
        200, headers={'Content-Type': 'text/event-stream'}, content=sse))
    model = DeepSeekClient('fixture', api_key='sk-offline-fixture')
    runner = Runner(model, runtime)
    response = runner._call_model(runner.context(), [])
    expected = normalize_usage(raw)
    assert runtime.store.record.usage == expected
    assert response.usage['prompt_tokens_details']['cached_tokens'] == expected['prompt_cache_hit_tokens']
    trace_path = runtime.store.root / 'traces' / f'{runtime.store.id}.jsonl'
    trace = [json.loads(line) for line in trace_path.read_text(encoding='utf-8').splitlines()]
    assert [event['usage'] for event in trace if event['event'] == 'model_end'] == [expected]
    events = [json.loads(line) for line in runtime.logger.journal.path.read_text(encoding='utf-8').splitlines()]
    assert sum(event['event'] == 'provider_stream_chunk' for event in events) == 2
    assert sum(event['event'] == 'model_output' for event in events) == 1


def test_main_summary_and_archived_session_usage_survive_restore(runtime):
    store = runtime.store
    main = {'prompt_tokens': 100, 'completion_tokens': 20, 'total_tokens': 120, 'prompt_cache_hit_tokens': 80}
    summary = {'prompt_tokens': 50, 'completion_tokens': 10, 'total_tokens': 60,
               'prompt_tokens_details': {'cached_tokens': 0}}
    model = FakeModel(Response(content='你好', usage=main), Response(content='保留任务事实', usage=summary))
    runner = Runner(model, runtime)
    assert runner.start('hello')['status'] == 'completed'
    runner._summarize_context([{'role': 'user', 'content': '内存测试任务'}], 512)
    assert store.record.run_runtime['summary_usage'] == normalize_usage(summary)
    assert store.record.run_runtime['usage']['summary_calls'] == 1
    restored = Session(store.root, store.id, workspace=store.workspace)
    assert restored.record.usage == store.record.usage
    assert restored.record.run_runtime['summary_usage'] == normalize_usage(summary)
    restored_runtime = ToolRuntime(restored, runtime.access, permission_mode='auto', providers=[])
    try:
        model = FakeModel(Response(content='再次问候', usage={'prompt_tokens': 100, 'completion_tokens': 20, 'total_tokens': 120}))
        assert Runner(model, restored_runtime).start('hello again')['status'] == 'completed'
        aggregate = session_usage(restored.record.snapshot())
        assert aggregate['total_tokens'] == 300
        assert aggregate['prompt_tokens'] == 250
        assert aggregate['cache_observed_prompt_tokens'] == 150
        assert aggregate['prompt_cache_hit_tokens'] == 80
        assert aggregate['cache_unobserved_calls'] == 1
        assert cache_rates(aggregate) == (80 / 150, 0.6)
        assert 'summary_usage' not in restored.record.run_runtime
    finally:
        restored_runtime.close()


def test_rejected_summary_is_accounted_even_when_its_content_cannot_be_used(runtime):
    runner = Runner(FakeModel(Response(content='不完整摘要', finish_reason='length', usage=DEEPSEEK_USAGE)), runtime)
    with pytest.raises(ValueError, match='Incomplete'):
        runner._summarize_context([{'role': 'user', 'content': '内存测试任务'}], 512)
    assert runtime.store.record.usage == normalize_usage(DEEPSEEK_USAGE)
    assert runtime.store.record.run_runtime['summary_usage'] == normalize_usage(DEEPSEEK_USAGE)


def test_success_without_usage_is_unknown_and_retry_does_not_invent_usage(runtime):
    class APIConnectionError(Exception):
        pass

    model = FakeModel(APIConnectionError('离线暂时失败'), Response(content='完成'))
    model.retry_config = {'initial_delay_seconds': 0, 'max_delay_seconds': 0}
    runner = Runner(model, runtime)
    assert runner._call_model(runner.context(), []).content == '完成'
    assert runtime.store.record.usage == {'cache_unobserved_calls': 1}
    assert runtime.store.record.run_runtime['recovery_counts']['provider'] == 1


def test_budget_shows_cache_coverage_session_and_summary_without_raw_fields():
    usage = normalize_usage({'prompt_tokens': 100, 'prompt_cache_hit_tokens': 80})
    add_usage(usage, normalize_usage({'prompt_tokens': 100}))
    data = {
        'usage': usage, 'history': [{'usage': {'prompt_tokens': 200}}],
        'run_runtime': {'summary_usage': normalize_usage({'prompt_tokens': 50}), 'usage': {}},
    }
    output = StringIO()
    CliView(Console(file=output, width=220, force_terminal=False)).render_budget(data)
    shown = output.getvalue()
    assert '当前任务输入缓存' in shown and '会话输入缓存' in shown and '其中摘要输入缓存' in shown
    assert '80.0%' in shown and '输入覆盖 50.0%' in shown and '输入覆盖 25.0%' in shown
    assert '覆盖不足' in shown and '未提供可用缓存数据' in shown
    assert 'prompt_cache_hit_tokens' not in shown

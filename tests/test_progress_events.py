"""过程反馈事件的归属、交付边界与中断回归；全部使用离线模型。"""

import pytest

from genesisai.agent.loop import Runner
from genesisai.shared.messages import Response, ToolCall, UserInput
from genesisai.shared.run_control import RunControl, SteeringInbox, SteeringInterrupt
from test_acceptance import FakeModel, call, env


@pytest.fixture(autouse=True)
def close_runtime(env):
    yield
    env[3].close()


def capture(model, runtime):
    events = []
    runner = Runner(model, runtime, on_event=lambda kind, data: events.append((kind, data)))
    return runner, events


def values(events, kind):
    return [data for event, data in events if event == kind]


def test_guarded_response_keeps_reasoning_details_without_publishing_draft(env):
    _, _, store, runtime = env

    class Model:
        def stream_chat(self, *args, **kwargs):
            yield ('reasoning', '先核对')
            yield ('reasoning', '调用记录。')
            yield '尚未验收的正文'
            yield Response(content='尚未验收的正文', reasoning='先核对调用记录。', finish_reason='stop')

    runner, events = capture(Model(), runtime)
    store.record.run_runtime['execution_requested'] = True
    reply = runner._call_model(runner.context(), [])
    assert reply.content == '尚未验收的正文'
    assert not values(events, 'stream_token')
    assert not values(events, 'assistant_progress')
    assert not store.record.answer
    started, = values(events, 'model')
    parts = values(events, 'reasoning_token')
    ended, = values(events, 'model_response')
    assert ''.join(item['text'] for item in parts) == ended['reasoning'] == '先核对调用记录。'
    assert ended['text'] == reply.content and ended['has_tool_calls'] is False
    assert ended['finish_reason'] == 'stop'
    for item in [*parts, ended]:
        assert {key: item[key] for key in ('model_call_id', 'attempt', 'round')} == {
            key: started[key] for key in ('model_call_id', 'attempt', 'round')}


def test_tool_narrative_is_emitted_once_before_execution_and_final_validation(env):
    _, _, store, runtime = env
    model = FakeModel(
        Response(content='先读取笔记，再整理结果。', reasoning='检查资料。',
                 tool_calls=[ToolCall(**call('read_files', {'path': 'note.md'}, 'read_note'))],
                 finish_reason='tool_calls'),
        Response(content='已完成读取。', finish_reason='stop'),
    )
    runner, events = capture(model, runtime)
    result = runner.start('你好')
    assert result['status'] == 'completed' and result['answer'] == '已完成读取。'
    progress, = values(events, 'assistant_progress')
    assert progress['text'] == '先读取笔记，再整理结果。'
    assert progress['tools'] == ['read_files'] and 'arguments' not in progress
    assert progress['model_call_id'] == values(events, 'model_response')[0]['model_call_id']
    kinds = [kind for kind, _ in events]
    assert kinds.index('model_response') < kinds.index('assistant_progress') < kinds.index('tool_start')
    assert kinds.index('tool_result') < kinds.index('answer_validation')
    assert store.record.calls['read_note']['result']['ok']
    assert len(values(events, 'answer_validation')) == 1


@pytest.mark.parametrize('bad_response', [
    Response(content='即将调用不存在的工具。',
             tool_calls=[ToolCall(**call('absent_capability', {}, 'bad_name'))], finish_reason='tool_calls'),
    Response(content='未完整生成的操作说明。',
             tool_calls=[ToolCall(id='unfinished', name='read_files', arguments='{"path":')], finish_reason='length'),
])
def test_rejected_batch_does_not_publish_process_narrative(env, bad_response):
    _, _, store, runtime = env
    runner, events = capture(FakeModel(bad_response, Response(content='已说明当前缺口。')), runtime)
    assert runner.start('你好')['status'] == 'completed'
    assert not values(events, 'assistant_progress')
    assert values(events, 'recovery')
    assert len(values(events, 'model_response')) == 2
    assert not store.record.calls


@pytest.mark.parametrize('text', [
    '[[PARTIAL]] 暂缺证据。',
    '<DSML function_calls>协议内容</DSML>',
    '来源证明已经完成。[src_0123456789abcdef]',
    '价格为 USD 999。',
])
def test_process_narrative_preserves_protocol_reference_and_price_gates(env, text):
    runner, events = capture(FakeModel(), env[3])
    runner._emit_assistant_progress(text, [call('read_files', {'path': 'note.md'})])
    assert not values(events, 'assistant_progress')


def test_price_gap_is_inactive_for_non_price_task(env):
    """非询价任务不因历史计数被判为价格缺口。"""
    runner, _ = capture(FakeModel(), env[3])
    assert runner._price_context_active() is False


@pytest.mark.parametrize('objective', [
    '这个商品多少钱？', 'What is the price of this product?', 'What does this product cost?',
])
def test_price_recovery_keeps_missing_quote_partial(env, objective):
    """真实询价不能靠删掉无依据报价就把任务标为完成。"""
    runner, _ = capture(FakeModel(
        Response(content='售价 USD 999。'), Response(content='暂时没有查到相关资料。'),
    ), env[3])
    result = runner.start(objective)
    assert result['status'] == 'partial'
    assert env[2].record.run_runtime['stop_reason'] == 'unsupported_evidence_claim'
    assert 'USD 999' not in result['answer']


@pytest.mark.parametrize('with_old_calculation', [False, True])
@pytest.mark.parametrize('objective', [
    '解释工程任务编号的含义。', '解释 token 预算和上下文预算的区别。', '解释算法的时间成本。',
])
def test_non_price_recovery_delivers_corrected_answer(env, with_old_calculation, objective):
    """工程任务纠正无依据价格后正常交付，未引用的旧计算不影响本轮。"""
    _, _, store, runtime = env
    if with_old_calculation:
        store.record.sources['src_0123456789abcdef'] = {'kind': 'price_calculation', 'text': 'USD 10'}
    answer = 'UID-03 元素检查负责检查页面元素。'
    runner, _ = capture(FakeModel(Response(content='USD 999。'), Response(content=answer)), runtime)
    result = runner.start(objective)
    assert result['status'] == 'completed' and result['answer'] == answer
    assert store.record.run_runtime['recovery_counts']['evidence_claim'] == 1


@pytest.mark.parametrize('followup', [False, True])
@pytest.mark.parametrize('reread', [False, True])
def test_price_context_distinguishes_inherited_evidence_from_followup(env, followup, reread):
    """历史报价仅在追问或本轮主动重读时有效，不污染另一个工程任务。"""
    _, _, store, runtime = env
    ref = 'src_0123456789abcdef'
    store.record.history.append({'evidence_refs': [ref]})
    state = store.record.run_runtime
    state.update(objective='解释工程编号。', followup=followup, evidence_refs=[ref],
                 evidence={'quoted': {'source_ref': ref, 'text_span': '售价 USD 10'}})
    if reread:
        store.record.calls['read_again'] = {'result': {'ok': True, 'data': {'source_refs': [ref]}}}
        state['tool_activity'] = [{'call_id': 'read_again', 'tool': 'fetch_web_content', 'ok': True}]
    runner, _ = capture(FakeModel(), runtime)
    assert runner._price_context_active() is (followup or reread)


def test_retries_isolate_reasoning_and_only_close_complete_response(env):
    class APIConnectionError(Exception):
        pass

    class Model:
        retry_config = {'initial_delay_seconds': 0, 'max_delay_seconds': 0}
        attempts = 0

        def stream_chat(self, *args, **kwargs):
            self.attempts += 1
            if self.attempts == 1:
                yield ('reasoning', '第一次尝试的片段')
                raise APIConnectionError('内部连接细节')
            yield ('reasoning', '第二次尝试的思考')
            yield Response(content='已恢复。', reasoning='第二次尝试的思考', finish_reason='stop')

    runner, events = capture(Model(), env[3])
    assert runner.start('你好')['status'] == 'completed'
    starts = values(events, 'model')
    assert [item['attempt'] for item in starts] == [1, 2]
    assert starts[0]['model_call_id'] == starts[1]['model_call_id']
    assert [item['attempt'] for item in values(events, 'reasoning_token')] == [1, 2]
    closed, = values(events, 'model_response')
    assert closed['attempt'] == 2 and closed['reasoning'] == '第二次尝试的思考'
    assert len(values(events, 'provider_retry')) == 1
    assert not values(events, 'assistant_progress')


def test_interrupt_keeps_received_reasoning_but_does_not_deliver_partial_response(env):
    class Model:
        def stream_chat(self, *args, **kwargs):
            yield ('reasoning', '已收到的思考片段')
            raise KeyboardInterrupt

    runner, events = capture(Model(), env[3])
    result = runner.start('你好')
    assert result['status'] == 'cancelled'
    assert values(events, 'reasoning_token')[0]['text'] == '已收到的思考片段'
    assert not values(events, 'model_response')
    assert not values(events, 'assistant_progress')
    assert not values(events, 'answer_validation')


def test_rejected_final_draft_still_uses_acceptance_and_never_becomes_progress(env, monkeypatch):
    _, _, store, runtime = env
    monkeypatch.setattr(runtime, 'completion_issue', lambda: '当前任务仍未通过验收。')
    runner, events = capture(FakeModel(*[Response(content='未核实的完成声明') for _ in range(4)]), runtime)
    result = runner.start('你好')
    assert result['status'] == 'partial'
    assert '未核实的完成声明' not in result['answer']
    assert len(values(events, 'answer_validation')) == 3
    assert not values(events, 'assistant_progress')
    assert not any(message.get('role') == 'assistant' for message in store.record.messages)


@pytest.mark.parametrize('response, expected', [
    (Response(content='保留目标与来源。', finish_reason='stop'), 'completed'),
    (Response(content='不完整摘要', finish_reason='length'), 'failed'),
    (ValueError('内部摘要异常细节'), 'failed'),
])
def test_summary_has_separate_status_without_overwriting_main_response(env, response, expected):
    runner, events = capture(FakeModel(response), env[3])
    if expected == 'completed':
        assert runner._summarize_context([{'role': 'user', 'content': '只读核对资料'}], 512) == response.content
    else:
        with pytest.raises(ValueError):
            runner._summarize_context([{'role': 'user', 'content': '只读核对资料'}], 512)
    updates = values(events, 'context_summary')
    assert [item['status'] for item in updates] == ['started', expected]
    assert updates[0]['model_call_id'] == updates[1]['model_call_id']
    assert not values(events, 'model') and not values(events, 'model_response')
    assert '内部摘要异常细节' not in str(updates)


def steering_control():
    inbox = SteeringInbox()
    inbox.bind('run_fixture')
    return RunControl(lambda *_: None, inbox)


def model_under_control(control, action):
    def run():
        with control.model_scope():
            return action()
    return control.execute(run)


def test_incomplete_stream_steering_records_unknown_usage_without_retry_or_output(env):
    _, _, store, runtime = env
    control = steering_control()

    class Model:
        def stream_chat(self, *args, **kwargs):
            control.request_steering(UserInput('先调整要求'))
            yield ('tool_call', '')
            raise AssertionError('插入之后不应继续消费旧工具参数')

    runner, events = capture(Model(), runtime)
    with pytest.raises(SteeringInterrupt):
        model_under_control(control, lambda: runner._call_model(runner.context(), []))
    notice, = values(events, 'model_interrupted')
    assert notice['usage_unknown'] is True
    assert store.record.run_runtime['model_interruptions'] == [notice]
    assert store.record.usage == {'cache_unobserved_calls': 1}
    assert not values(events, 'provider_retry') and not values(events, 'model_response')
    assert not store.record.messages and not store.record.calls


def test_completed_response_usage_is_counted_before_steering_discards_response(env):
    _, _, store, runtime = env
    control = steering_control()

    class Model:
        def stream_chat(self, *args, **kwargs):
            control.request_steering(UserInput('完整响应同时抵达的新要求'))
            yield Response(content='尚未交付的旧答复',
                           usage={'prompt_tokens': 10, 'completion_tokens': 3, 'total_tokens': 13},
                           finish_reason='stop')

    runner, events = capture(Model(), runtime)
    with pytest.raises(SteeringInterrupt):
        model_under_control(control, lambda: runner._call_model(runner.context(), []))
    assert store.record.usage['total_tokens'] == 13
    assert store.record.usage['cache_unobserved_calls'] == 1
    assert values(events, 'model_interrupted')[0]['usage_unknown'] is False
    assert len(values(events, 'model_response')) == 1
    assert not store.record.messages and not values(events, 'assistant_progress')


@pytest.mark.parametrize('complete', [False, True])
@pytest.mark.parametrize('failure', ['keyboard', 'transport', 'cleanup'])
def test_cancel_preserves_reported_usage_without_executing_old_response(env, complete, failure, monkeypatch):
    _, _, store, runtime = env
    control = RunControl(lambda *_: None)
    closed = []
    usage = {'prompt_tokens': 60, 'completion_tokens': 8, 'total_tokens': 68,
             'prompt_cache_hit_tokens': 40, 'prompt_cache_miss_tokens': 20}

    class Stream:
        def __init__(self):
            parts = [('reasoning', '取消前收到的内容')]
            if complete:
                parts.append(Response(content='取消后不能交付的旧答复', usage=usage,
                    tool_calls=[ToolCall(**call('read_files', {'path': 'note.md'}, 'cancelled_old'))],
                    finish_reason='tool_calls'))
            self.parts = iter(parts)

        def __iter__(self):
            return self

        def __next__(self):
            try:
                return next(self.parts)
            except StopIteration:
                if failure == 'cleanup':
                    raise
                if failure == 'transport':
                    control.cancel()
                    raise OSError('取消与传输错误同时发生')
                # 终端直接产生的中断也必须保留，不能只依赖控制器标志。
                raise KeyboardInterrupt

        def close(self):
            closed.append(True)
            if failure == 'cleanup':
                control.cancel()
                raise KeyboardInterrupt

    class Model:
        def stream_chat(self, *args, **kwargs):
            return Stream()

    runner, events = capture(Model(), runtime)
    errors = []
    monkeypatch.setattr(runner.run_logger, 'error', lambda kind, *args, **kwargs: errors.append(kind))
    result = control.execute(lambda: runner.start('你好'))
    assert result['status'] == 'cancelled' and closed == [True]
    assert not errors and not store.record.calls and store.record.tool_count == 0
    assert not values(events, 'assistant_progress') and not values(events, 'answer_validation')
    assert not values(events, 'provider_retry') and not values(events, 'model_interrupted')
    assert len(values(events, 'model_response')) == int(complete)
    assert not any(message.get('role') == 'assistant' for message in store.record.messages)
    if complete:
        assert all(store.record.usage[key] == count for key, count in usage.items())
        assert store.record.usage['cache_observed_calls'] == 1
        assert store.record.run_runtime['usage']['total_tokens'] == 68
        assert store.record.run_runtime['usage']['model_calls'] == 1
    else:
        assert not any(key in store.record.usage for key in ('prompt_tokens', 'completion_tokens', 'total_tokens'))


@pytest.mark.parametrize('complete', [False, True])
def test_transport_error_after_receipt_is_steering_and_preserves_complete_usage(env, complete, monkeypatch):
    _, _, store, runtime = env
    control = steering_control()

    class Model:
        def stream_chat(self, *args, **kwargs):
            control.request_steering(UserInput('传输异常同时接收的补充'))
            if complete:
                yield Response(content='尚未交付的旧响应', finish_reason='stop',
                    usage={'prompt_tokens': 30, 'completion_tokens': 7, 'total_tokens': 37})
            raise OSError('传输清理失败')

    runner, events = capture(Model(), runtime)
    errors = []
    monkeypatch.setattr(runner.run_logger, 'error', lambda kind, *args, **kwargs: errors.append(kind))
    with pytest.raises(SteeringInterrupt):
        model_under_control(control, lambda: runner._call_model(runner.context(), []))
    notice, = values(events, 'model_interrupted')
    assert notice['usage_unknown'] is not complete
    assert not errors and not values(events, 'provider_retry')
    assert store.record.run_runtime['recovery_counts']['provider'] == 0
    assert store.record.run_runtime['usage']['model_calls'] == 1
    if complete:
        assert store.record.usage['total_tokens'] == 37
    else:
        assert store.record.usage == {'cache_unobserved_calls': 1}


@pytest.mark.parametrize('summary', [False, True])
@pytest.mark.parametrize('cancel', [False, True])
def test_synchronous_model_failure_prefers_received_steering_or_explicit_cancel(env, summary, cancel, monkeypatch):
    _, _, store, runtime = env
    control = steering_control()
    original = store.record.context_checkpoint

    class Model:
        def chat(self, *args, **kwargs):
            control.request_steering(UserInput('请求失败时到达的新要求'))
            if cancel:
                control.cancel()
            raise OSError('连接已关闭')

        def stream_chat(self, *args, **kwargs):
            self.chat(*args, **kwargs)
            yield

    runner, events = capture(Model(), runtime)
    errors = []
    monkeypatch.setattr(runner.run_logger, 'error', lambda kind, *args, **kwargs: errors.append(kind))
    action = (lambda: runner._summarize_context([{'role': 'user', 'content': '原要求'}], 512)) if summary else (
        lambda: runner._call_model(runner.context(), []))
    with pytest.raises(KeyboardInterrupt if cancel else SteeringInterrupt):
        model_under_control(control, action)
    assert not errors and not values(events, 'provider_retry')
    assert store.record.context_checkpoint == original
    assert bool(values(events, 'model_interrupted')) is not cancel
    assert not any(item['status'] == 'failed' for item in values(events, 'context_summary'))
    if summary and not cancel:
        assert [item['status'] for item in values(events, 'context_summary')] == ['started', 'interrupted']


def test_steering_during_provider_retry_wakes_without_another_attempt(env):
    _, _, store, runtime = env
    control = steering_control()

    class APIConnectionError(Exception):
        pass

    class Model:
        retry_config = {'initial_delay_seconds': 30, 'max_delay_seconds': 30, 'budget_seconds': 60}
        calls = 0

        def stream_chat(self, *args, **kwargs):
            self.calls += 1
            raise APIConnectionError('真实连接错误的离线替身')
            yield

    model = Model()
    runner, events = capture(model, runtime)

    def callback(kind, data):
        events.append((kind, data))
        if kind == 'provider_retry':
            control.request_steering(UserInput('退避中补充要求'))

    runner.on_event = callback
    with pytest.raises(SteeringInterrupt):
        model_under_control(control, lambda: runner._call_model(runner.context(), []))
    assert model.calls == 1
    assert len(values(events, 'model_interrupted')) == 1
    assert store.record.run_runtime['recovery_counts']['provider'] == 0
    assert store.record.usage == {'cache_unobserved_calls': 1}


@pytest.mark.parametrize('complete', [False, True])
def test_summary_steering_keeps_original_checkpoint_and_correct_usage(env, complete):
    _, _, store, runtime = env
    control = steering_control()
    original = store.record.context_checkpoint

    class Model:
        def chat(self, *args, **kwargs):
            control.request_steering(UserInput('摘要时更新要求'))
            if not complete:
                control.raise_if_interrupted()
            return Response(content='旧要求的摘要', finish_reason='stop',
                usage={'prompt_tokens': 20, 'completion_tokens': 5, 'total_tokens': 25})

    runner, events = capture(Model(), runtime)
    with pytest.raises(SteeringInterrupt):
        model_under_control(control, lambda: runner._summarize_context([{'role': 'user', 'content': '旧要求'}], 512))
    assert store.record.context_checkpoint == original
    assert [item['status'] for item in values(events, 'context_summary')] == ['started', 'interrupted']
    notice, = values(events, 'model_interrupted')
    assert notice['purpose'] == 'context_summary' and notice['usage_unknown'] is not complete
    assert store.record.run_runtime['usage']['summary_calls'] == 1
    summary = store.record.run_runtime['summary_usage']
    if complete:
        assert summary['total_tokens'] == store.record.usage['total_tokens'] == 25
    else:
        assert summary == store.record.usage == {'cache_unobserved_calls': 1}

"""验证过程事件完整交付，未验收的预览不能混入正式结果。"""

import pytest

from genesisai.app.run_queue import RunQueue


def test_reasoning_chunks_are_preserved_even_when_stage_unchanged():
    queue = RunQueue()
    rendered = []
    try:
        queue.emit('model', {'round': 1, 'model_call_id': 'm1', 'attempt': 1})
        for text in ['先检查', '输入', '再验证']:
            queue.emit('reasoning_token', {'text': text, 'model_call_id': 'm1', 'attempt': 1})
        queue.drain(lambda kind, data: rendered.append((kind, data)))
        assert ''.join(data['text'] for kind, data in rendered if kind == 'reasoning_token') == '先检查输入再验证'
        assert queue.stage == '模型正在规划'
        assert queue.preview == ''
    finally:
        queue.close()


@pytest.mark.parametrize('kind, payload', [
    ('model', {'round': 2, 'retry': True}),
    ('provider_retry', {'code': 'RateLimitError', 'attempt': 1, 'delay_seconds': 1}),
    ('recovery', {'action': 'retry', 'attempt': 1}),
    ('answer_validation', {'status': 'started'}),
    ('context_compaction', {'mode': 'overflow_recovery'}),
    ('tool_start', {'name': 'read_files'}),
])
def test_round_boundaries_discard_draft_without_publishing_it(kind, payload):
    queue = RunQueue()
    rendered = []
    try:
        queue.emit('stream_token', {'text': '尚未核实的草稿'})
        queue.drain(lambda *event: rendered.append(event))
        assert queue.preview == '尚未核实的草稿'
        queue.emit(kind, payload)
        queue.drain(lambda *event: rendered.append(event))
        assert rendered == [(kind, payload)]
        assert not queue.preview
    finally:
        queue.close()


def test_complete_process_message_replaces_preview_without_duplication():
    queue = RunQueue()
    rendered = []
    try:
        queue.emit('stream_token', {'text': '先检查'})
        queue.emit('model_response', {'text': '先检查入口。', 'has_tool_calls': True})
        queue.emit('assistant_progress', {'text': '先检查入口。', 'tools': ['read_files']})
        queue.emit('tool_start', {'name': 'read_files'})
        queue.drain(lambda kind, data: rendered.append((kind, data)))
        assert [data['text'] for kind, data in rendered if kind == 'assistant_progress'] == ['先检查入口。']
        assert not any(kind in {'stream_token', 'assistant_message'} for kind, _ in rendered)
        assert queue.preview == ''
    finally:
        queue.close()


def test_summary_and_final_validation_have_distinct_stages():
    queue = RunQueue()
    try:
        queue.emit('context_summary', {'status': 'started'})
        queue.drain(lambda *_: None)
        assert queue.stage == '正在整理历史上下文'
        queue.emit('context_summary', {'status': 'completed'})
        queue.drain(lambda *_: None)
        assert '摘要已生成' in queue.stage
        queue.emit('answer_validation', {'status': 'started'})
        queue.drain(lambda *_: None)
        assert queue.stage == '正在核对答复与任务结果'
    finally:
        queue.close()

"""Bound the model-facing text while retaining the complete result for exact reads."""

import time
from hashlib import sha256

from genesisai.core.persistence.database import encode
from genesisai.shared.messages import image_parts
from genesisai.shared.results import result_content


def project_output(store, call, result, limit):
    # Completion control is host metadata. The model gets the tool's payload.
    visible = {k: v for k, v in result.items() if k != "completion_candidate"}
    content = result_content(visible)
    text = content if isinstance(content, str) else content[0]["text"]
    if len(text) <= limit:
        return content
    identity = (
        "output_" + sha256(encode([store.id, call["id"], text]).encode()).hexdigest()
    )
    with store.database.transaction() as db:
        db.execute(
            "INSERT OR IGNORE INTO events(id,session_id,seq,run_id,kind,payload,created) "
            "SELECT ?,?,coalesce(max(seq),0)+1,?,'tool_output',?,? FROM events WHERE session_id=?",
            (identity, store.id, store.record.run_id, text, time.time(), store.id),
        )
    store.record.run_runtime["output_refs"] = True
    envelope = {
        "ok": visible["ok"],
        "truncated": True,
        "ref": identity,
        "chars": len(text),
    }
    if not visible["ok"]:
        envelope["code"] = str((visible.get("error") or {}).get("code", "tool_error"))[
            :32
        ]
        if len(encode({**envelope, "preview": ""})) > limit:
            del envelope["code"]
    # 状态和导航先于正文参与预算，避免正文截断隐藏可执行的续读参数。
    data = visible.get('data') or {}
    navigation = {}
    for key in ('job_id', 'status', 'exit_code', 'passed', 'operation_error',
                'next', 'next_offset', 'more', 'read_result', 'remaining_requests', 'failure_tail',
                'failed_index', 'failed_request', 'unattempted', 'decoding_warnings'):
        if key in data:
            candidate = {**navigation, key: data[key]}
            if len(encode({**envelope, 'data': candidate, 'preview': ''})) <= limit // 2:
                navigation = candidate
    if navigation:
        envelope['data'] = navigation
    if visible.get('error'):
        error = {key: value for key, value in visible['error'].items()
                 if key in {'code', 'execution_state', 'retryable'}}
        error['message'] = str(visible['error'].get('message', ''))[:600]
        if len(encode({**envelope, 'error': error, 'preview': ''})) <= limit * .75:
            envelope['error'] = error
    continuation = {'tool': 'memory_read', 'arguments': {'ref': identity, 'offset': 0, 'limit': 4000}}
    if len(encode({**envelope, 'continuation': continuation, 'preview': ''})) <= limit:
        envelope['continuation'] = continuation
    # JSON escaping varies. Find a prefix that fits the actual serialized cap.
    lo, hi = 0, min(limit, len(text))
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if len(encode({**envelope, "preview": text[:mid]})) <= limit:
            lo = mid
        else:
            hi = mid - 1
    bounded = encode({**envelope, "preview": text[:lo]})
    images = image_parts(content)
    return [{"type": "text", "text": bounded}, *images] if images else bounded

"""历史召回的日期、真实任务归属、工作区与原文证据边界。"""

from datetime import datetime
import json

import pytest

from genesisai.core.memory.service import MemoryService
from genesisai.core.memory.tasks import TaskService
from genesisai.core.persistence.session import Session
from genesisai.core.prompt.compaction import message_units


@pytest.fixture
def archive(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    store = Session(tmp_path / "state", workspace=workspace)
    return store, MemoryService(store)


def append(store, text, *, run_id=None, at=None, role="user"):
    store.record.run_id = run_id
    store.record.messages.append({"role": role, "content": text})
    store.commit()
    ref = store.history_projection()[-1]["metadata"]["history_ref"]
    if at is not None:
        with store.database.transaction() as db:
            db.execute("UPDATE events SET created=? WHERE id=?", (datetime.fromisoformat(at).timestamp(), ref))
    return ref


def test_dates_filter_events_before_limit_and_allow_no_keyword(archive):
    store, memory = archive
    append(store, "无关日期的 needle", at="2026-12-05T23:59:59+08:00")
    start = append(store, "当天起点 needle", at="2026-12-06T00:00:00+08:00")
    append(store, "终点不包含 needle", at="2026-12-07T00:00:00+08:00")
    filters = dict(corpus="history", start_time="2026-12-05T16:00:00Z", end_time="2026-12-06T16:00:00Z", limit=1)
    assert [item["ref"] for item in memory.search(**filters)] == [start]
    hit = memory.search("needle", **filters)[0]
    assert hit["session_id"] == store.id and hit["role"] == "user" and hit["seq"] == 2
    assert "history_evidence" not in hit


@pytest.mark.parametrize("filters", [
    {"start_time": "2026-12-06"}, {"start_time": "2026-12-06T00:00:00"},
    {"end_time": "不是时间"}, {"start_time": "2026-12-07T00:00:00+08:00", "end_time": "2026-12-06T00:00:00+08:00"},
    {"session_id": " "}, {"run_id": True}, {"current_session_first": 1},
])
def test_invalid_history_filters_are_rejected(archive, filters):
    with pytest.raises(ValueError):
        archive[1].search("needle", corpus="history", **filters)


def test_filters_do_not_silently_apply_to_notes_or_code(archive):
    with pytest.raises(ValueError, match="history"):
        archive[1].search("needle", start_time="2026-12-06T00:00:00Z")
    with pytest.raises(ValueError):
        archive[1].search()


def test_current_session_priority_and_stable_deduplicated_pages(archive):
    store, memory = archive
    other = Session(store.root, workspace=store.workspace)
    other_ref = append(other, "needle 约定", at="2026-12-07T12:00:00+08:00")
    current = [append(store, "needle 约定", at="2026-12-06T12:00:00+08:00") for _ in range(5)]
    whole = memory.search("needle 约定", corpus="history", limit=20)
    assert [row["ref"] for row in whole] == list(reversed(current)) + [other_ref]
    pages = [memory.search("needle 约定", corpus="history", offset=i, limit=1)[0] for i in range(6)]
    assert pages == whole
    assert memory.search("needle 约定", corpus="history", current_session_first=False)[0]["ref"] == other_ref
    assert [row["ref"] for row in memory.search(corpus="history", session_id=other.id)] == [other_ref]


def test_snapshot_keeps_old_same_run_messages_and_excludes_new_matches(archive):
    store, memory = archive
    refs = [append(store, f"needle 旧细节 {i}", run_id="run_current") for i in range(4)]
    snapshot = store.database.rows('SELECT MAX(rowid) AS mark FROM events')[0]['mark']
    first = memory.search('needle', corpus='history', limit=2, snapshot=snapshot)
    append(store, 'needle 新的检索结果重复旧细节', run_id='run_current', role='assistant')
    second = memory.search('needle', corpus='history', offset=2, limit=2, snapshot=snapshot)
    assert [row['ref'] for row in first + second] == list(reversed(refs))
    assert {row['ref'] for row in memory.search('旧细节', corpus='history', snapshot=snapshot)} == set(refs)
    assert memory.search('needle', corpus='history', snapshot=0) == []


def test_all_snapshot_only_limits_history_and_preserves_project_notes(archive):
    store, memory = archive
    ref = append(store, 'needle 原始来源')
    note = memory.write_notes([dict(title='needle 决策', kind='decision', body='needle 已核实的项目知识',
                                   sources=[ref])])['entries'][0]
    matches = memory.search('needle', corpus='all', snapshot=0)
    assert [row['ref'] for row in matches] == [note['id']]
    with pytest.raises(ValueError, match='snapshot'):
        memory.search('needle', corpus='project', snapshot=0)


def test_task_mapping_spans_registered_runs_and_rejects_other_workspaces(archive, tmp_path):
    store, memory = archive
    manager = TaskService(store)
    task = manager.begin_task("跨天修复", run_id="run_one")
    first = append(store, "第一轮参数 17", run_id="run_one")
    manager.begin_task("继续修复", run_id="run_two")
    second = append(store, "第二轮参数 29", run_id="run_two")
    append(store, "另一任务参数 91", run_id="run_other")
    found = memory.search(corpus="history", task_id=task["id"])
    assert {item["ref"] for item in found} == {first, second}
    assert [item["ref"] for item in memory.search(corpus="history", task_id=task["id"], run_id="run_one")] == [first]
    foreign_path = tmp_path / "foreign"
    foreign_path.mkdir()
    foreign = MemoryService(Session(store.root, workspace=foreign_path))
    assert foreign.search(corpus="history", session_id=store.id) == []
    with pytest.raises(ValueError, match="工作区"):
        foreign.search(corpus="history", task_id=task["id"])
    with pytest.raises(ValueError, match="工作区"):
        foreign.read(first, view="conversation")


def tool_batch(store, size=10):
    store.record.messages.extend([
        {"role": "assistant", "content": None, "tool_calls": [
            {"id": "a", "name": "read_files", "arguments": "{}"},
            {"id": "b", "name": "read_files", "arguments": "{}"}]},
        {"role": "tool", "tool_call_id": "b", "content": "乙" * size},
        {"role": "tool", "tool_call_id": "a", "content": "甲" * size},
    ])
    store.commit()
    return [item["metadata"]["history_ref"] for item in store.history_projection()[-3:]]


@pytest.mark.parametrize("anchor", [0, 1, 2])
def test_neighbor_window_expands_whole_parallel_batch(archive, anchor):
    store, memory = archive
    append(store, "之前说明")
    refs = tool_batch(store)
    append(store, "之后说明")
    result = memory.read(refs[anchor], view="conversation", before=0, after=0, page_tokens=10000)
    assert [item["ref"] for item in result["records"]] == refs
    assert all(item["content_complete"] and item["batch_complete"] for item in result["records"])
    message_units([json.loads(item["text"]) for item in result["records"]])
    assert {item["ref"] for item in result["history_evidence"]} == set(refs)
    assert all(item["view"] == "record" for item in result["history_evidence"])


def test_oversized_batch_returns_directory_without_claiming_original_read(archive):
    store, memory = archive
    refs = tool_batch(store, size=30000)
    result = memory.read(refs[1], view="conversation", before=0, after=0, page_tokens=1800)
    assert [item["ref"] for item in result["records"]] == refs
    assert not result["content_complete"] and result["history_evidence"] == []
    assert all(item["text"] is None and item["read_more"]["view"] == "record" for item in result["records"])
    page = memory.read(refs[1], page_tokens=1800)
    assert page["text"] and page["next_offset"]
    assert page["history_evidence"][0]["end_offset"] == len(page["text"])


def test_neighbor_pages_freeze_end_across_append_and_restore(archive):
    store, memory = archive
    refs = [append(store, f"第 {i} 条 " + "原文" * 450) for i in range(6)]
    first = memory.read(refs[0], view="conversation", before=0, after=20, page_tokens=1800)
    assert first["next_cursor_seq"]
    append(store, "读取开始之后新增，不应进入已冻结窗口")
    reopened = MemoryService(Session(store.root, store.id))
    all_records = first["records"][:]
    page = first
    while page["next_cursor_seq"] is not None:
        page = reopened.read(refs[0], view="conversation", before=0, after=20,
                             cursor_seq=page["next_cursor_seq"], end_seq=first["end_seq"], page_tokens=1800)
        all_records += page["records"]
    assert [item["ref"] for item in all_records] == refs
    assert len({item["ref"] for item in all_records}) == len(refs)


def test_read_evidence_uses_only_delivered_original_range(archive):
    store, memory = archive
    ref = append(store, "原文🙂" * 1000)
    page = memory.read(ref, view="content", offset=17, limit=19)
    assert page["kind"] == "history"
    proof = page["history_evidence"][0]
    assert proof["offset"] == 17 and proof["end_offset"] == 36 and proof["total_chars"] == 3000
    assert proof["session_id"] == store.id and proof["view"] == "content"
    assert memory.read(ref, view="content", offset=5000)["history_evidence"] == []


@pytest.mark.parametrize("args", [
    {"before": 21}, {"after": -1}, {"cursor_seq": 1}, {"end_seq": 1}, {"offset": 1}, {"limit": 10},
])
def test_conversation_rejects_ambiguous_or_unbounded_paging(archive, args):
    store, memory = archive
    ref = append(store, "原文")
    with pytest.raises(ValueError):
        memory.read(ref, view="conversation", **args)

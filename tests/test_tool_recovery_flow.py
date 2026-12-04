"""真实工具运行时的发现恢复、拒绝反馈及会话持久化回归。"""

import json

import pytest

from genesisai.agent.loop import Runner
from genesisai.core.persistence.session import Session
from genesisai.shared.messages import Response
from test_acceptance import FakeModel, call, env, response
from test_tool_governance import register


@pytest.fixture(autouse=True)
def close_runtime(env):
    yield
    env[3].close()


def probe():
    """局部实现可跨测试工作进程序列化，不要求工作进程导入测试模块。"""

    class Probe:
        def prepare(self, context, arguments):
            return None

        def execute(self, context, arguments):
            return {"value": 42}

    return Probe()


def test_known_missing_tool_is_loaded_without_replaying_rejected_call(env):
    _, _, store, runtime = env
    register(runtime, "external_measure", probe(), permission="read")
    model = FakeModel(
        response(call("external_measure", {"password": "never-copy-arguments"}, "rejected")),
        response(call("external_measure", {}, "corrected")),
        Response(content="42"),
        Response(content="你好"),
    )
    events = []
    runner = Runner(model, runtime, on_event=lambda kind, data: events.append((kind, data)))
    assert runner.start("你好")["status"] == "completed"
    assert "external_measure" not in {item["function"]["name"] for item in model.tool_definitions[0]}
    assert "external_measure" in {item["function"]["name"] for item in model.tool_definitions[1]}
    assert "rejected" not in store.record.calls
    corrected = store.record.calls["corrected"]["result"]
    assert corrected['ok'], corrected
    assert corrected["data"]["value"] == 42
    feedback = [message for message in model.contexts[1] if (message.metadata or {}).get("context_source") == "recovery"]
    assert len(feedback) == 1 and feedback[0].role == "system"
    assert "not_started" in feedback[0].content and "never-copy-arguments" not in feedback[0].content
    assert any(kind == "recovery" and data["action"] == "tools_loaded" for kind, data in events)
    assert runner.start("你好")["status"] == "completed"
    assert "external_measure" not in {item["function"]["name"] for item in model.tool_definitions[-1]}


def test_unknown_tool_stops_with_specific_cause_and_persistent_feedback(env):
    _, _, store, runtime = env
    model = FakeModel(*[response(call("no_such_capability", {}, f"bad{i}")) for i in range(4)])
    result = Runner(model, runtime).start("你好")
    assert result["status"] == "partial"
    assert "no_such_capability" in result["answer"] and "4" in result["answer"]
    assert not store.record.calls and store.record.tool_count == 0
    notes = [message for message in store.record.messages if (message.get("metadata") or {}).get("context_source") == "recovery"]
    assert len(notes) == 4
    assert len(model.contexts[3]) > len(model.contexts[0])
    restored = Session(store.root, store.id)
    assert restored.record.run_runtime["last_recovery"]["action"] == "stop"
    assert [m for m in restored.record.messages if (m.get("metadata") or {}).get("context_source") == "recovery"] == notes


def test_mixed_batch_reports_every_call_not_started_before_resubmission(env):
    _, _, store, runtime = env
    register(runtime, "external_measure", probe(), permission="read")
    register(runtime, "ready_probe", probe(), permission="read", routes=("base",))
    model = FakeModel(
        response(call("external_measure", {}, "missing"), call("ready_probe", {}, "blocked_with_batch")),
        response(call("ready_probe", {}, "resubmitted")),
        Response(content="42"),
    )
    assert Runner(model, runtime).start("你好")["status"] == "completed"
    assert set(store.record.calls) == {"resubmitted"}
    assert store.record.calls['resubmitted']['result']['ok']
    feedback = store.record.run_runtime["last_recovery"]
    assert len(feedback["calls"]) == 2
    assert all(item["execution_state"] == "not_started" for item in feedback["calls"])


def test_recovery_loading_respects_constraints_and_allowlist(env):
    _, _, store, runtime = env
    register(runtime, "external_write", probe(), permission="write", side_effect=True)
    register(runtime, "external_read", probe(), permission="read")
    store.record.run_runtime["constraints"] = {"read_only": True}
    assert runtime.recover_tools(["external_write"]) == {"loaded": [], "unavailable": ["external_write"]}
    runtime.tool_allowlist = {"read_files", "discover_tools"}
    assert runtime.recover_tools(["external_read"]) == {"loaded": [], "unavailable": ["external_read"]}
    assert not store.record.calls


def test_duplicate_ids_are_not_automatically_loaded_or_executed(env):
    _, _, store, runtime = env
    model = FakeModel(*[
        response(call("read_files", {"path": "note.md"}, "duplicate"),
                 call("read_files", {"path": "note.md"}, "duplicate"))
        for _ in range(4)
    ])
    result = Runner(model, runtime).start("你好")
    assert result["status"] == "partial" and "ID" in result["answer"]
    assert not store.record.calls
    assert store.record.run_runtime["last_recovery"]["code"] == "duplicate_call_id"


def test_provider_retry_event_is_emitted_before_next_attempt(env):
    _, _, _, runtime = env
    events = []

    class APIConnectionError(Exception):
        pass

    class Model:
        retry_config = {"initial_delay_seconds": 0, "max_delay_seconds": 0}
        count = 0

        def stream_chat(self, *args, **kwargs):
            self.count += 1
            if self.count == 1:
                raise APIConnectionError("private transport detail")
            assert any(kind == "provider_retry" for kind, _ in events)
            yield Response(content="恢复成功")

    assert Runner(Model(), runtime, on_event=lambda kind, data: events.append((kind, data))).start("你好")["status"] == "completed"
    retry = next(data for kind, data in events if kind == "provider_retry")
    assert retry == {"code": "APIConnectionError", "attempt": 1, "delay_seconds": 0}
    assert "private transport detail" not in json.dumps(retry)


def test_public_recovery_feedback_excludes_model_only_details(env):
    _, _, store, runtime = env
    events = []
    runner = Runner(FakeModel(), runtime, on_event=lambda kind, data: events.append((kind, data)))
    detail = "来源诊断 https://example.test/private?token=hidden-fixture"
    for _ in range(4):
        result = runner._request_repair('citations', detail, public_message='引用失效，需要重新核对来源。')
    assert result['status'] == 'partial'
    assert 'hidden-fixture' not in result['answer']
    assert 'hidden-fixture' not in json.dumps(events, ensure_ascii=False)
    assert detail in store.record.messages[0]['content']


def test_loading_event_only_names_tools_actually_loaded(env):
    _, _, _, runtime = env
    register(runtime, "external_measure", probe(), permission="read")
    events = []
    model = FakeModel(
        response(call('external_measure', {}, 'loadable'), call('does_not_exist', {}, 'unavailable')),
        Response(content='已说明缺口'),
    )
    Runner(model, runtime, on_event=lambda kind, data: events.append((kind, data))).start('你好')
    loaded = next(data for kind, data in events if kind == 'recovery' and data['action'] == 'tools_loaded')
    assert loaded['tools'] == ['external_measure']
    assert '仍不可用：does_not_exist' in loaded['message']


def test_parameter_feedback_reaches_next_model_turn_and_allows_correction(env):
    _, _, store, runtime = env

    def correct_after_diagnostic(messages):
        delivered = json.loads(next(message.content for message in messages
                                    if message.role == 'tool' and message.tool_call_id == 'bad_path'))
        error = delivered['error']
        assert error['execution_state'] == 'not_started'
        assert error['details']['expected'] == 'string'
        assert error['details']['actual_type'] == 'array'
        return response(call('read_files', {'path': 'note.md'}, 'fixed_path'))

    model = FakeModel(
        response(call('read_files', {'path': ['note.md']}, 'bad_path')),
        correct_after_diagnostic,
        Response(content='已完成读取'),
    )
    result = Runner(model, runtime).start('你好')
    assert result['status'] == 'completed'
    assert store.record.calls['bad_path']['state'] == 'failed'
    assert store.record.calls['bad_path']['executed'] is False
    assert store.record.calls['fixed_path']['result']['ok']


@pytest.mark.parametrize('gate, expected_code', [('allowlist', 'tool_unavailable'), ('constraints', 'task_constraint')])
def test_runtime_rejection_explicitly_reports_no_execution(env, gate, expected_code):
    _, _, store, runtime = env
    register(runtime, 'external_write', probe(), permission='write', side_effect=True)
    if gate == 'allowlist':
        runtime.tool_allowlist = {'read_files'}
    else:
        store.record.run_runtime['constraints'] = {'read_only': True}
    result = runtime.execute(call('external_write', {}, 'denied'))
    assert result['error']['code'] == expected_code
    assert result['error']['execution_state'] == 'not_started'
    assert not store.record.calls.get('denied', {}).get('executed')

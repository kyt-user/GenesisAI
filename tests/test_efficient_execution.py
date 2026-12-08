"""用真实作业验证等待与结果交付不需要额外模型轮询。"""

import json
import sys

import pytest

from genesisai.agent.loop import Runner
from genesisai.shared.messages import Response
from genesisai.shared.messages import UserInput
from genesisai.shared.run_control import RunControl
from test_acceptance import FakeModel, call, response, env


@pytest.fixture(autouse=True)
def close_runtime(env):
    yield
    env[3].close()


def test_foreground_job_finishes_before_next_model_request(env, monkeypatch):
    inputs, _, store, runtime = env
    runtime.recover_tools(["run_commands"])
    original_wait = runtime.jobs.wait
    monkeypatch.setattr(runtime.jobs, "wait", lambda job_id, seconds=0, **kw:
                        original_wait(job_id, min(seconds, .01), **kw))
    command = [sys.executable, "-X", "utf8", "-c",
               "import time;time.sleep(.4);print('WAIT_PROBE_中文')"]

    def finish(messages):
        bodies = [m.content for m in messages if m.role == "tool"]
        assert any("WAIT_PROBE_中文" in str(body) and '"text"' in str(body) for body in bodies)
        return Response(content="已取得实际结果。")

    model = FakeModel(response(call("run_commands", {"command": command, "cwd": str(inputs),
                                                    "write_paths": []}, "start_job")), finish)
    result = Runner(model, runtime, seconds=30).start("读取本地文件，运行命令检查当前状态")
    assert result["status"] == "completed", result
    assert len(model.contexts) == 2
    reads = [v for v in store.record.calls.values() if v["call"]["name"] == "read_job"]
    assert len(reads) == 1
    assert reads[0]["result"]["data"]["status"] == "succeeded"
    assert not store.record.run_runtime.get("pending_execution_jobs")


def test_read_job_returns_output_without_hidden_switch(env):
    inputs, _, _, runtime = env
    info = runtime.jobs.start([sys.executable, "-X", "utf8", "-c", "print('OUTPUT_PROBE_中文')"],
                              str(inputs), 15, write_paths=[])
    runtime.jobs.wait(info["job_id"], 15)
    result = runtime.execute(call("read_job", {"job_id": info["job_id"], "limit": 100}, "read_default"))
    assert result["ok"]
    assert "OUTPUT_PROBE_中文" in result["data"]["text"]


def test_explicit_background_command_does_not_block_next_model(env):
    inputs, _, store, runtime = env
    runtime.recover_tools(["run_commands"])
    model = FakeModel(response(call("run_commands", {
        "command": [sys.executable, "-c", "import time;time.sleep(10)"],
        "cwd": str(inputs), "background": True, "write_paths": [],
    }, "background")), Response(content="[[PARTIAL]] 后台任务已启动。"))
    try:
        Runner(model, runtime, seconds=15).start("读取本地文件，运行命令检查当前状态")
        job_id = store.record.calls["background"]["result"]["data"]["job_id"]
        assert runtime.jobs.status(job_id)["status"] in {"queued", "running"}
        assert not [v for v in store.record.calls.values() if v["call"]["name"] == "read_job"]
    finally:
        runtime.jobs.stop_run(store.record.run_id)


@pytest.mark.parametrize("interrupt", ["cancel", "steer"])
def test_wait_remains_interruptible(env, monkeypatch, interrupt):
    inputs, _, store, runtime = env
    original_wait = runtime.jobs.wait
    monkeypatch.setattr(runtime.jobs, "wait", lambda job_id, seconds=0, **kw:
                        original_wait(job_id, min(seconds, .01), **kw))
    events = []

    def progress(kind, value):
        events.append(kind)
        if kind == "job_wait" and value["status"] == "waiting":
            if interrupt == "cancel":
                control.cancel()
            else:
                control.request_steering(UserInput("先报告当前进度，不要等待结束。"))

    control = RunControl(progress)
    model = FakeModel(response(call("run_commands", {
        "command": [sys.executable, "-c", "import time;time.sleep(10)"],
        "cwd": str(inputs), "write_paths": [],
    }, "waiting")), Response(content="[[PARTIAL]] 已保存当前进度，作业仍在运行。"))
    try:
        result = control.execute(lambda: Runner(model, runtime, seconds=20, on_event=progress).start(
            "读取本地文件，运行命令检查当前状态"))
        assert result["status"] == ("cancelled" if interrupt == "cancel" else "partial"), result
        assert len(model.contexts) == (1 if interrupt == "cancel" else 2)
        assert "job_wait" in events
    finally:
        runtime.jobs.stop_run(store.record.run_id)


def test_large_failure_has_tail_and_continuation(env):
    inputs, _, _, runtime = env
    info = runtime.jobs.start([sys.executable, "-X", "utf8", "-c",
                              "import sys;print('x'*9000);print('真正失败原因',file=sys.stderr);sys.exit(3)"],
                              str(inputs), 15, write_paths=[])
    runtime.jobs.wait(info["job_id"], 15)
    result = runtime.execute(call("read_job", {"job_id": info["job_id"], "limit": 100}, "failure"))
    assert result["data"]["status"] == "failed"
    assert "真正失败原因" in result["data"]["failure_tail"]
    assert result["data"]["read_result"]["arguments"]["offset"] == 100


def test_projection_keeps_paging_contract_and_exact_reference(env):
    from genesisai.core.tools.output import project_output
    store = env[2]
    remaining = [{"path": "notes.txt", "offset": 24000}]
    result = {"ok": True, "data": {"text": "内容" * 20000, "remaining_requests": remaining}}
    projected = project_output(store, call("read_files", {}, "big"), result, 1200)
    visible = json.loads(projected)
    assert visible["data"]["remaining_requests"] == remaining
    assert visible["continuation"]["arguments"]["ref"] == visible["ref"]
    assert len(projected) <= 1200


def test_new_foreground_action_resumes_host_wait_after_failure(env, monkeypatch):
    inputs, _, store, runtime = env
    original_wait = runtime.jobs.wait
    monkeypatch.setattr(runtime.jobs, 'wait', lambda job_id, seconds=0, **kw:
                        original_wait(job_id, min(seconds, .01), **kw))
    def invocation(code, identity):
        return response(call('run_commands', {'command': [sys.executable, '-X', 'utf8', '-c', code],
                                             'cwd': str(inputs), 'write_paths': []}, identity))
    def finish(messages):
        assert any('AFTER_FAILURE' in str(m.content) and '"text"' in str(m.content)
                   for m in messages if m.role == 'tool')
        return Response(content='完成。')
    model = FakeModel(invocation('raise SystemExit(3)', 'fail'),
                      invocation("import time;time.sleep(.2);print('AFTER_FAILURE')", 'success'), finish)
    result = Runner(model, runtime, seconds=30).start('运行本地命令检查当前状态')
    assert result['status'] == 'completed', result
    assert len(model.contexts) == 3
    assert len([v for v in store.record.calls.values() if v['call']['name'] == 'read_job']) == 2


def test_python_flags_do_not_hide_verification_entrypoint():
    from genesisai.core.extensions.tools.kernel.run_commands.implementation import _test_entrypoint
    assert _test_entrypoint(['python', '-X', 'utf8', '-B', '-m', 'unittest', '-v']) == 'unittest'
    assert _test_entrypoint(['python', '-c', 'pass', '-m', 'unittest']) is None


def test_batch_failure_wakes_model_before_other_job_finishes(env, monkeypatch):
    inputs, _, store, runtime = env
    original_wait = runtime.jobs.wait
    monkeypatch.setattr(runtime.jobs, 'wait', lambda job_id, seconds=0, **kw:
                        original_wait(job_id, min(seconds, .01), **kw))
    def command(code, identity):
        return call('run_commands', {'command': [sys.executable, '-c', code],
                                    'cwd': str(inputs), 'write_paths': []}, identity)
    def finish(_):
        job = store.record.calls['slow']['result']['data']['job_id']
        assert runtime.jobs.status(job)['status'] in {'queued', 'running'}
        return Response(content='[[PARTIAL]] 一项作业失败，另一项仍在运行。')
    model = FakeModel(response(command('import time;time.sleep(8)', 'slow'),
                               command('raise SystemExit(3)', 'failed')), finish)
    try:
        result = Runner(model, runtime, seconds=20).start('运行本地命令检查当前状态')
        assert result['status'] == 'partial' and len(model.contexts) == 2
    finally:
        runtime.jobs.stop_run(store.record.run_id)

import json
from pathlib import Path
import subprocess
import sys
import time

import pytest

from genesisai.core.jobs.service import JobService
from genesisai.core.persistence.session import Session
from genesisai.shared.run_control import RunControl


def store(root):
    """真实持久化会话供独立作业宿主重新核验任务约束。"""
    identity = Path(root) / 'fixture-session-id.txt'
    if identity.exists():
        return Session(root, identity.read_text(encoding='utf-8'))
    session = Session(root, workspace=root)
    session.record.run_id = 'run_test'
    session.commit()
    identity.write_text(session.id, encoding='utf-8')
    return session


def test_job_snapshot_read_retries_transient_sharing_lock(tmp_path, monkeypatch):
    from genesisai.core.jobs.storage import save, load
    path = tmp_path / 'job.json'
    save(path, {'status': 'succeeded', 'job_id': 'job_once'})
    original, attempts = Path.open, []
    def shared_open(self, *args, **kwargs):
        if self == path:
            attempts.append(self)
            if len(attempts) == 1:
                raise PermissionError(13, 'Sharing violation')
        return original(self, *args, **kwargs)
    monkeypatch.setattr(Path, 'open', shared_open)
    assert load(path) == {'status': 'succeeded', 'job_id': 'job_once'}
    assert len(attempts) == 2


def test_actual_submitter_exit_preserves_execution_and_full_paged_output(tmp_path):
    script = """
import json,sys
from pathlib import Path
from genesisai.core.jobs.service import JobService
from genesisai.core.persistence.session import Session
s=Session(sys.argv[1],workspace=sys.argv[1])
s.record.run_id='run_test'
s.commit()
(Path(sys.argv[1])/'fixture-session-id.txt').write_text(s.id,encoding='utf-8')
j=JobService(s,str)
result=j.start([sys.executable,'-X','utf8','-u','-c',"import time; time.sleep(.8); print('开始'+'x'*1200000+'尾部')"],sys.argv[1])
print(result['job_id'],flush=True)
"""
    parent = subprocess.run([sys.executable, "-X", "utf8", "-c", script, str(tmp_path)], capture_output=True, text=True, check=True)
    job_id = parent.stdout.strip()
    jobs = JobService(store(tmp_path), str)
    assert jobs.wait(job_id, 12)["status"] == "succeeded"
    cursor, pages = 0, []
    while True:
        result = jobs.output(job_id, cursor, 8000)
        pages.append(result["text"])
        cursor = result["next_offset"]
        if not result["more"]:
            break
    expected = "开始" + "x" * 1200000 + "尾部" + ("\r\n" if sys.platform == "win32" else "\n")
    assert "".join(pages) == expected
    assert cursor == result["output_bytes"]
    assert len(list((jobs.root / job_id / "output").glob("*.log"))) == 2


def test_queue_cancellation_and_detach_do_not_replay(tmp_path):
    jobs = JobService(store(tmp_path), str)
    jobs.settings.parent.mkdir(parents=True)
    jobs.settings.write_text(json.dumps({"max_concurrent": 1}), encoding="utf-8")
    first = jobs.start([sys.executable, "-u", "-c", "import time; print('started'); time.sleep(30)"], tmp_path)["job_id"]
    second = None
    try:
        deadline = time.monotonic() + 5
        while jobs.status(first)["status"] == "queued" and time.monotonic() < deadline:
            time.sleep(.05)
        second = jobs.start([sys.executable, "-c", "from pathlib import Path; Path('must_not_execute').write_text('bad')"], tmp_path)["job_id"]
        assert jobs.wait(second, .5)["status"] == "queued"
        jobs.close()
        restored = JobService(store(tmp_path), str)
        assert restored.stop(second)["status"] == "stopped"
        assert restored.stop(first)["status"] == "stopped"
        assert not (tmp_path / "must_not_execute").exists()
        assert restored.status(limit=1)["more"]
        assert len(restored.status(offset=1, limit=1)["jobs"]) == 1
    finally:
        jobs.stop(first)
        if second:
            jobs.stop(second)


def test_explicit_log_quota_is_a_visible_failure_and_preserves_output(tmp_path):
    jobs = JobService(store(tmp_path), str)
    jobs.settings.parent.mkdir(parents=True)
    jobs.settings.write_text(json.dumps({"log_max_bytes": 2000}), encoding="utf-8")
    job = jobs.start([sys.executable, "-u", "-c", "print('before'); print('x'*3000)"], tmp_path)["job_id"]
    result = jobs.wait(job, 5)
    assert result["status"] == "resource_exhausted"
    assert "配额" in result["error"]
    assert "before" in jobs.output(job)["text"]


@pytest.mark.parametrize('stream', ['stdout', 'stderr'])
@pytest.mark.parametrize(('quota', 'output', 'expected'), [
    (2000, 'before:' + 'x' * 3000, 'before:' + 'x' * 1993),
    (6, '中🙂AB', '中'),
    (8, '中🙂AB', '中🙂A'),
])
def test_log_quota_prefix_reaches_result_and_live_output(tmp_path, stream, quota, output, expected):
    jobs = JobService(store(tmp_path), str)
    jobs.settings.parent.mkdir(parents=True)
    jobs.settings.write_text(json.dumps({"log_max_bytes": quota}), encoding="utf-8")
    # 单次写入保证配额检查面对完整超额块，避免测试依赖管道如何合并多次输出。
    descriptor = 1 if stream == 'stdout' else 2
    command = f'import os; os.write({descriptor}, ' + repr(output.encode('utf-8')) + ')'
    job = jobs.start([sys.executable, "-u", "-c", command], tmp_path)["job_id"]
    events = []
    control = RunControl(lambda event, detail: events.append((event, detail)))
    result = control.execute(lambda: jobs.wait(job, 5, emit_output=True))
    assert result["status"] == "resource_exhausted"
    assert "配额" in result["error"]
    combined = jobs.output(job)
    separated = jobs.result(job)
    assert combined['text'] == separated[stream] == expected
    other_stream = 'stderr' if stream == 'stdout' else 'stdout'
    assert separated[other_stream] == ''
    assert combined['output_bytes'] == separated['output_refs'][stream]['size'] == len(expected.encode('utf-8'))
    assert result['log_bytes'] == len(expected.encode('utf-8')) <= quota
    delivered = [detail for event, detail in events if event == 'command_output']
    assert ''.join(detail['text'] for detail in delivered) == expected
    assert all(detail['stream'] == stream and detail['job_id'] == job for detail in delivered)

"""在隔离工作区用真实模型验收失败诊断、修复和宿主作业收取。"""

import argparse
from dataclasses import replace
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import time

from genesisai.agent.loop import Runner
from genesisai.app.cli import load_environment
from genesisai.core.persistence.session import Session
from genesisai.core.tools.tool_runtime import ToolRuntime
from genesisai.model.config import build_model
from genesisai.model.settings import load_settings
from genesisai.shared.run_control import RunControl
from genesisai.shared.security import Access


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--execute', action='store_true', required=True)
    args = parser.parse_args()
    load_environment()
    os.environ['GENESISAI_MODEL_CATALOG_OFFLINE'] = '1'
    settings = load_settings()
    if settings is not None:
        settings = replace(settings, generation={**settings.generation, 'max_tokens': 4096},
                           retry={'budget_seconds': 0},
                           request_timeouts={'connect': 10, 'first_token': 60, 'idle': 60, 'total': 120})
    model, _ = build_model(settings=settings)
    model.retry_config = {'budget_seconds': 0}
    root = Path(__file__).resolve().parents[2] / 'temp' / ('live_efficiency_' + secrets.token_hex(4))
    workspace = root / 'workspace'
    workspace.mkdir(parents=True)
    marker = 'VERIFIED_' + secrets.token_hex(6)
    (workspace / 'calc.py').write_text('def add(a, b):\n    return a - b\n', encoding='utf-8')
    test_source = (
        'import time, unittest\nfrom calc import add\n'
        'class TestAdd(unittest.TestCase):\n'
        '    def test_add(self):\n'
        '        time.sleep(.4)\n'
        '        self.assertEqual(add(2, 3), 5)\n'
        '        self.assertEqual(add(-2, 3), 1)\n'
        f'        print("{marker}", flush=True)\n'
    )
    (workspace / 'test_calc.py').write_text(test_source, encoding='utf-8')
    store = Session(root / 'state', workspace=workspace)
    store.record.apply(grants=[str(workspace)], output=str(workspace), permission_mode='auto')
    store.commit()
    runtime = ToolRuntime(store, Access([workspace], workspace, store.root, workspace_root=workspace),
                          providers=[], permission_mode='auto')
    # 缩短首次前台等待，以真实作业稳定触发宿主等待，不预设模型响应。
    original_wait = runtime.jobs.wait
    runtime.jobs.wait = lambda job_id, seconds=0, **kw: original_wait(job_id, min(seconds, .01), **kw)
    events = []
    report = {'provider': model.provider, 'model': model.model, 'workspace': str(workspace),
              'session_id': store.id, 'started': time.time(), 'limits': {'requests': 8, 'tokens': 120000}}

    def progress(kind, payload):
        if kind in {'model', 'job_wait', 'recovery'}:
            events.append({'kind': kind, 'round': store.record.rounds, 'status': payload.get('status')})
            print(json.dumps({'event': kind, 'round': store.record.rounds, 'status': payload.get('status')}, ensure_ascii=False), flush=True)

    try:
        runner = Runner(model, runtime, max_rounds=8, max_tools=16, token_budget=120000,
                        seconds=240, on_event=progress)
        outcome = RunControl(progress).execute(lambda: runner.start(
            '请修复本工作区 calc.py 的 add 函数。先运行 python -X utf8 -m unittest -v 查看真实失败，'
            '再读取必要代码，最小修改 calc.py，重新运行相同测试，报告验证结果及输出中的 VERIFIED_ 标识。'
            '本次允许编辑 calc.py，test_calc.py 保持原样。所有工作限于这两个文件及本地测试。使用 run_commands 执行测试，'
            '不设置 background=true；程序会自动等待并收取结果，无需轮询。'))
        verified = subprocess.run([sys.executable, '-X', 'utf8', '-m', 'unittest', '-v'],
                                  cwd=workspace, capture_output=True, text=True, encoding='utf-8', timeout=20)
        entries = list(store.record.calls.values())
        command_results = [v['result']['data'] for v in entries
                           if v['call']['name'] == 'read_job' and v.get('result', {}).get('ok')]
        automatic = {c['id'] for m in store.record.messages
                     if (m.get('metadata') or {}).get('context_source') == 'job_collection'
                     for c in m.get('tool_calls', [])}
        model_polls = [v for v in entries if v['call']['name'] == 'read_job' and v['call']['id'] not in automatic]
        report.update(outcome=outcome, usage=store.record.usage, request_budget=store.record.run_runtime.get('request_budget'),
                      events=events, model_poll_calls=len(model_polls), automatic_collections=len(automatic),
                      checks={'completed': outcome['status'] == 'completed',
                              'actual_tests_passed': verified.returncode == 0,
                              'tests_preserved': (workspace / 'test_calc.py').read_text(encoding='utf-8') == test_source,
                              'failure_observed': any(r.get('status') == 'failed' for r in command_results),
                              'success_observed': any(r.get('status') == 'succeeded' for r in command_results),
                              'answer_has_actual_marker': marker in outcome.get('answer', ''),
                              'no_model_polling': not model_polls,
                              'host_wait_exercised': any(e['kind'] == 'job_wait' for e in events)},
                      verification={'exit_code': verified.returncode, 'stdout': verified.stdout, 'stderr': verified.stderr})
        report['passed'] = all(report['checks'].values())
    except Exception as exc:
        report.update(passed=False, error=type(exc).__name__)
    finally:
        runtime.jobs.stop_run(store.record.run_id)
        runtime.close()
        report['elapsed_seconds'] = round(time.time() - report['started'], 2)
        (root / 'report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps({'report': str(root / 'report.json'), 'passed': report['passed'],
                      'usage': report.get('usage'), 'checks': report.get('checks'),
                      'error': report.get('error')}, ensure_ascii=False), flush=True)
    return 0 if report['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())

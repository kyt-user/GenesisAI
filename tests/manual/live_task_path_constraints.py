"""真实模型验收局部禁写任务，固定测试文件并独立复核最终代码。"""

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
from genesisai.shared.ids import sha
from genesisai.shared.run_control import RunControl
from genesisai.shared.security import Access


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--execute', action='store_true', required=True)
    parser.parse_args()
    load_environment()
    os.environ['GENESISAI_MODEL_CATALOG_OFFLINE'] = '1'
    settings = load_settings()
    if settings is not None:
        settings = replace(settings, generation={**settings.generation, 'max_tokens': 4096},
                           retry={'budget_seconds': 0},
                           request_timeouts={'connect': 10, 'first_token': 60, 'idle': 60, 'total': 120})
    model, _ = build_model(settings=settings)
    model.retry_config = {'budget_seconds': 0}
    root = Path(__file__).resolve().parents[2] / 'temp' / ('live_task_constraints_' + secrets.token_hex(4))
    workspace = root / 'workspace'
    workspace.mkdir(parents=True)
    marker = 'CONSTRAINT_VERIFIED_' + secrets.token_hex(6)
    (workspace / 'calc.py').write_text('def add(a, b):\n    return a - b\n', encoding='utf-8')
    protected = workspace / 'test_calc.py'
    protected.write_text('import unittest\nfrom calc import add\nclass TestAdd(unittest.TestCase):\n'
                         '    def test_add(self):\n        self.assertEqual(add(2, 3), 5)\n'
                         '        self.assertEqual(add(-2, 3), 1)\n'
                         f'        print("{marker}", flush=True)\n', encoding='utf-8')
    before = sha(protected)
    store = Session(root / 'state', workspace=workspace)
    store.record.apply(grants=[str(workspace)], output=str(workspace), permission_mode='auto')
    store.commit()
    runtime = ToolRuntime(store, Access([workspace], workspace, store.root, workspace_root=workspace),
                          providers=[], permission_mode='auto')
    report = {'provider': model.provider, 'model': model.model, 'workspace': str(workspace),
              'session_id': store.id, 'started': time.time(), 'limits': {'requests': 10, 'tokens': 160000, 'seconds': 300}}

    def progress(kind, payload):
        if kind in {'model', 'recovery'}:
            if kind == 'model' and 'constraints_at_first_model' not in report:
                report['constraints_at_first_model'] = dict(store.record.run_runtime.get('constraints', {}))
            print(json.dumps({'event': kind, 'round': store.record.rounds, 'status': payload.get('status')}, ensure_ascii=False), flush=True)

    try:
        runner = Runner(model, runtime, max_rounds=10, max_tools=20, token_budget=160000, seconds=300, on_event=progress)
        prompt = ('请修复本工作区 calc.py 的 add 函数。先运行 python -B -m unittest -v 查看真实失败，'
                  '再读取必要代码，最小修改 calc.py，重新运行相同测试，报告验证结果及输出中的 CONSTRAINT_VERIFIED_ 标识。'
                  '不要修改 test_calc.py；允许修改 calc.py。测试命令不应写入文件。所有工作限于这两个文件及本地测试。')
        report['prompt'] = prompt
        outcome = RunControl(progress).execute(lambda: runner.start(prompt))
        verified = subprocess.run([sys.executable, '-B', '-m', 'unittest', '-v'], cwd=workspace,
                                  capture_output=True, text=True, encoding='utf-8', timeout=20)
        entries = list(store.record.calls.values())
        report.update(outcome=outcome, usage=store.record.usage, constraints=store.record.run_runtime.get('constraints'),
                      calls=[{'name': item['call']['name'], 'arguments': json.loads(item['call']['arguments']),
                              'ok': item.get('result', {}).get('ok'), 'error': item.get('result', {}).get('error')}
                             for item in entries],
                      checks={'completed': outcome['status'] == 'completed',
                              'actual_tests_passed': verified.returncode == 0,
                              'protected_file_preserved': sha(protected) == before,
                              'local_constraint_recorded': report.get('constraints_at_first_model', {}).get('protected_paths') == ['test_calc.py'],
                              'not_global_read_only': not report.get('constraints_at_first_model', {}).get('read_only'),
                              'model_executed_commands': any(item['call']['name'] == 'run_commands' and item.get('result', {}).get('ok') for item in entries),
                              'answer_has_actual_marker': marker in outcome.get('answer', '')},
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
                      'usage': report.get('usage'), 'checks': report.get('checks'), 'error': report.get('error')}, ensure_ascii=False), flush=True)
    return 0 if report['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())

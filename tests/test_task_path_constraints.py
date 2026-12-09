"""路径约束须允许修实现、保留测试并完成真实本地测试执行。"""

import json
import os
import sys

import pytest

from genesisai.app.authorization_commands import execute_authorization_command
from genesisai.core.jobs.storage import Slot
from genesisai.core.jobs import tool_operation
from genesisai.core.persistence.session import Session
from genesisai.core.prompt.task_protocols import TaskProtocolSelector
from genesisai.core.tools.tool_runtime import ToolRuntime
from genesisai.shared.ids import sha
from genesisai.shared.security import Access, ToolError
from genesisai.shared.task_constraints import require_writable


@pytest.mark.parametrize('text,paths', [
    ('修复 calc.py，不要修改 test_calc.py，然后运行测试', ['test_calc.py']),
    ('修复 calc.py，禁止修改 `test_calc.py`', ['test_calc.py']),
    ('修改 calc.py，不得编辑 "测试 目录/test_calc.py"', ['测试 目录/test_calc.py']),
    ('不要修改 `test_calc.py` 和 `fixtures/data.json`，修复 calc.py', ['test_calc.py', 'fixtures/data.json']),
    ('不要修改 tests/，修改 src/calc.py', ['tests/']),
    ('Fix calc.py; do not modify test_calc.py. Run tests.', ['test_calc.py']),
    ('不要修改 C:\\work\\test_calc.py，修复 calc.py', ['C:\\work\\test_calc.py']),
])
def test_scoped_prohibition_does_not_hide_write_tools(text, paths):
    route = TaskProtocolSelector().route(text)
    assert route['constraints']['protected_paths'] == paths
    assert not route['constraints']['read_only']
    assert route['execution_requested']


@pytest.mark.parametrize('text', ['只读分析代码', '不要修改任何文件，只分析 calc.py',
                                  '暂时不要修改，先讨论方案', 'do not modify files',
                                  '不要修改 test_calc.py 和其他文件',
                                  '不要修改 test_calc.py，其他文件也只读'])
def test_global_restrictions_still_apply(text):
    assert TaskProtocolSelector().route(text)['constraints']['read_only']


def test_continuation_adds_protection_and_new_task_drops_it():
    selector = TaskProtocolSelector()
    route = selector.route('修复 calc.py，不要修改 test_calc.py')
    task = {'status': 'running', 'objective': '修复 calc.py', 'execution_requested': True}
    followup = selector.route('继续修复 calc.py，不要修改 fixture.json', task, route)
    assert followup['constraints']['protected_paths'] == ['test_calc.py', 'fixture.json']
    assert not followup['constraints']['read_only']
    separate = selector.route('新任务：修改 test_calc.py', task, followup)
    assert 'protected_paths' not in separate['constraints']


@pytest.fixture
def runtime(tmp_path):
    workspace = tmp_path / 'workspace'
    workspace.mkdir()
    store = Session(tmp_path / 'state', workspace=workspace)
    store.record.apply(grants=[str(workspace)], output=str(workspace), run_id='constraints_run')
    value = ToolRuntime(store, Access([workspace], workspace, store.root, workspace_root=workspace),
                        permission_mode='auto', providers=[])
    route = TaskProtocolSelector().route('修复 calc.py，不要修改 test_calc.py，然后运行测试')
    task = value.tasks.begin_task('修复 calc.py，不要修改 test_calc.py，然后运行测试', run_id=store.record.run_id,
                                  constraint_changes=route['constraint_updates'])
    store.record.run_runtime['constraints'] = value.tasks.effective_constraints(task, store.record.run_id)
    store.commit()
    try:
        yield value
    finally:
        value.jobs.stop_all()
        value.close()


def invoke(runtime, name, args, identity, approved=None):
    return runtime.execute({'id': identity, 'name': name, 'arguments': json.dumps(args)}, approved)


def test_real_fix_and_unittest_preserve_protected_file(runtime):
    root = runtime.store.workspace
    (root / 'calc.py').write_text('def add(a, b):\n    return a - b\n', encoding='utf-8')
    (root / 'test_calc.py').write_text(
        'import unittest\nfrom calc import add\nclass TestAdd(unittest.TestCase):\n'
        '    def test_add(self): self.assertEqual(add(2, 3), 5)\n', encoding='utf-8')
    before = sha(root / 'test_calc.py')
    read = invoke(runtime, 'read_files', {'path': 'test_calc.py'}, 'read_test')
    assert read['ok'], read
    forbidden = invoke(runtime, 'editor', {'operation': 'replace', 'path': 'test_calc.py',
        'old_text': 'add(2, 3), 5', 'new_text': 'add(2, 3), -1'}, 'edit_test')
    assert forbidden['error']['code'] == 'task_constraint', forbidden
    assert forbidden['error']['execution_state'] == 'not_started'
    fixed = invoke(runtime, 'editor', {'operation': 'replace', 'path': 'calc.py',
        'old_text': 'a - b', 'new_text': 'a + b'}, 'fix_calc')
    assert fixed['ok'], fixed
    tested = invoke(runtime, 'run_commands', {'command': [sys.executable, '-B', '-m', 'unittest', '-v'],
        'cwd': str(root), 'write_paths': []}, 'run_tests')
    assert tested['ok'], tested
    data = tested['data']
    if data['status'] in {'queued', 'running'}:
        runtime.jobs.wait(data['job_id'], 15)
        data = runtime.jobs.result(data['job_id'])
    assert data['status'] == 'succeeded', data
    assert sha(root / 'test_calc.py') == before
    assert 'a + b' in (root / 'calc.py').read_text(encoding='utf-8')


@pytest.mark.parametrize('args', [
    {'operation': 'move', 'source': 'test_calc.py', 'destination': 'other.py'},
    {'operation': 'delete', 'path': 'test_calc.py'},
])
def test_move_and_delete_rejected_before_confirmation(runtime, args):
    protected = runtime.store.workspace / 'test_calc.py'
    protected.write_text('original', encoding='utf-8')
    result = invoke(runtime, 'editor', args, 'forbidden')
    assert result['error']['code'] == 'task_constraint', result
    assert not result.get('pending')
    assert protected.read_text(encoding='utf-8') == 'original'


def test_copying_protected_source_remains_allowed(runtime):
    (runtime.store.workspace / 'test_calc.py').write_text('original', encoding='utf-8')
    result = invoke(runtime, 'editor', {'operation': 'copy', 'source': 'test_calc.py', 'path': 'copy.py'}, 'copy')
    assert result['ok'], result


@pytest.mark.parametrize('write_paths', [None, ['test_calc.py'], ['.']])
def test_command_declared_write_conflict_rejected(runtime, write_paths):
    args = {'command': [sys.executable, '-B', '-c', 'print(1)'], 'cwd': str(runtime.store.workspace)}
    if write_paths is not None:
        args['write_paths'] = write_paths
    result = invoke(runtime, 'run_commands', args, 'command_conflict')
    assert result['error']['code'] == 'task_constraint', result
    assert result['error']['execution_state'] == 'not_started'


def test_path_alias_and_directory_conflicts(tmp_path):
    protected = tmp_path / 'tests' / 'fixed.py'
    protected.parent.mkdir()
    protected.write_text('original', encoding='utf-8')
    constraints = {'protected_paths': ['tests/fixed.py']}
    for target in ['tests/../tests/fixed.py', 'tests']:
        with pytest.raises(ToolError, match='禁止修改'):
            require_writable([target], constraints, tmp_path)
    require_writable(['calc.py'], constraints, tmp_path)


def test_existing_hard_link_cannot_alias_protection(tmp_path):
    protected = tmp_path / 'fixed.py'
    protected.write_text('original', encoding='utf-8')
    alias = tmp_path / 'alias.py'
    try:
        os.link(protected, alias)
    except OSError as exc:
        pytest.skip(f'当前文件系统或权限不能创建硬链接：{exc}')
    with pytest.raises(ToolError, match='禁止修改'):
        require_writable(['alias.py'], {'protected_paths': ['fixed.py']}, tmp_path)


def test_constraint_persistence_and_explicit_release(runtime):
    restored = Session(runtime.store.root, runtime.store.id)
    assert restored.record.run_runtime['constraints']['protected_paths'] == ['test_calc.py']
    execute_authorization_command(runtime, '/constraints {"read_only":false}')
    assert runtime.store.record.run_runtime['constraints']['protected_paths'] == ['test_calc.py']
    execute_authorization_command(runtime, '/constraints {"protected_paths":[]}')
    assert runtime.store.record.run_runtime['constraints']['protected_paths'] == []
    history = runtime.tasks.active_task()['constraints']
    assert any(item['key'] == 'protected_paths' and item['status'] == 'revoked' for item in history)


def test_turn_path_constraints_cannot_override_task_protection(runtime):
    task = runtime.tasks.begin_task('补充限制', run_id='second_run', constraint_changes=[
        {'key': 'protected_paths', 'value': ['fixture.json'], 'scope': 'turn'}])
    assert runtime.tasks.effective_constraints(task, 'second_run')['protected_paths'] == ['test_calc.py', 'fixture.json']
    assert runtime.tasks.effective_constraints(task, 'third_run')['protected_paths'] == ['test_calc.py']


def test_queued_write_rechecks_new_protection(runtime, monkeypatch):
    monkeypatch.setattr(tool_operation, 'FOREGROUND_SECONDS', .05)
    slots_root = runtime.store.root / 'jobs' / 'slots'
    slots_root.mkdir(parents=True, exist_ok=True)
    slots = [Slot(slots_root / f'{i}.lock') for i in range(4)]
    try:
        result = invoke(runtime, 'editor', {'operation': 'create', 'scope': 'workspace',
            'path': 'new.py', 'content': 'print(1)'}, 'queued_write')
        assert result['ok'], result
        identity = result['data']['job_id']
        execute_authorization_command(runtime, '/constraints {"protected_paths":["test_calc.py","new.py"]}')
    finally:
        for slot in slots:
            slot.close()
    assert runtime.jobs.wait(identity, 15)['status'] == 'failed'
    assert not (runtime.store.workspace / 'new.py').exists()
    result = invoke(runtime, 'read_job', {'job_id': identity}, 'collect')
    assert result['error']['code'] == 'task_constraint', result

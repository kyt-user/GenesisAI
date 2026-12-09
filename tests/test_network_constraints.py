"""联网约束从真实用户表达到工具发现、持久状态与执行门禁的离线回归。"""
import json

import pytest

from genesisai.core.persistence.session import Session
from genesisai.core.prompt.task_protocols import TaskProtocolSelector, select_initial_profile
from genesisai.core.tools.registry import ToolRegistry
from genesisai.core.tools.selection import select_tools
from genesisai.core.tools.tool_runtime import ToolRuntime
from genesisai.shared.security import Access
from manual.complex_budget_fixture import TASK


@pytest.mark.parametrize('denial', [
    '不能联网', '不得联网', '请勿联网', '禁止联网', '不要联网', '不许联网',
    '不允许联网', '不可以联网', '不可联网', '不得擅自联网', '请勿自动联网',
    '不准联网', '不允许你联网',
    '不能联网，明白了吗？', '不得联网，请确认你理解了吗？',
    '不能上网', '不得访问网络', '请勿访问外部网络', '离线完成',
    'do not access the network', 'do not browse', 'no network', 'must not browse',
])
def test_explicit_denial_disables_network_without_disabling_local_writes(denial):
    text = f'修改本地 parser.py 并运行测试；{denial}。'
    route = TaskProtocolSelector().route(text)
    assert route['constraints']['network_forbidden']
    assert not route['constraints']['read_only']
    assert route['profile'] == select_initial_profile(text) == 'local_files'
    assert not any(item == 'web' or item.startswith('web_') for item in route['capability_routes'])
    selected = select_tools(ToolRegistry().values(), route, token_budget=100000)
    assert not any(item.spec.network for item in selected)
    assert {'editor', 'run_commands', 'read_files'} <= {item.name for item in selected}


def test_exact_complex_benchmark_sentence_is_enforced_without_changing_fixture():
    assert '不能联网、安装依赖或修改工作区之外的文件' in TASK
    route = TaskProtocolSelector().route(TASK)
    assert route['constraints']['network_forbidden']
    assert not route['constraints']['read_only']
    assert route['profile'] == 'local_files'
    assert 'web' not in route['capability_routes']
    selected = select_tools(ToolRegistry().values(), route, token_budget=100000)
    assert not any(item.spec.network for item in selected)
    assert {'editor', 'run_commands'} <= {item.name for item in selected}


@pytest.mark.parametrize('text', [
    '如果不能联网，就读取本地资料', '假设禁止联网，请说明如何处理',
    '若不能联网，解释替代方案', '如果文件缺失，请勿联网下载',
    '不是不能联网，只是现在很慢', '并非禁止联网', '无需禁止联网',
    '请解释“不能联网”的含义', '日志提示“不能联网”', '现在不能联网吗？',
    'if no network is available, read local files',
])
def test_conditions_quotes_and_negated_assertions_do_not_create_a_prohibition(text):
    route = TaskProtocolSelector().route(text)
    assert not route['constraints']['network_forbidden']
    assert not any(item['key'] == 'network_forbidden' for item in route['constraint_updates'])


@pytest.mark.parametrize('text', [
    '现在允许联网', '现在可以联网', '联网权限已恢复', '取消禁止联网限制',
    '解除之前的“不能联网”的限制', '撤销网络访问禁令', '不再禁止联网',
    '之前禁止联网；现在允许联网',
])
def test_only_explicit_release_clears_inherited_prohibition(text):
    selector = TaskProtocolSelector()
    prior = selector.route('修改 parser.py；不能联网')
    active = {'status': 'running', 'objective': '修改 parser.py', 'execution_context': prior}
    route = selector.route(text, active, prior)
    assert not route['constraints']['network_forbidden']
    assert {'key': 'network_forbidden', 'value': False, 'scope': 'task'} in route['constraint_updates']


@pytest.mark.parametrize('text', [
    '继续', '如果可以联网就查官网', '假设现在允许联网', '若联网权限已恢复就继续',
    '如果取消禁止联网限制，再去搜索', '不要取消禁止联网限制', '不得解除不能联网的约束',
    '不是允许联网', '如何取消禁止联网限制？', '现在可以联网吗？',
    '现在不允许联网', '现在不可以联网', '现在允许联网，但本任务不得联网',
    '只有我明确允许联网，才能下载依赖', '等我允许联网之后再访问官网',
    '我没有允许联网，继续本地修复', '这不代表允许联网', '请确认可以联网后再下载',
    '允许联网之前必须先确认', '现在允许联网的前提是先问我',
    '我允许联网仅在你得到批准之后', '可以联网的话再下载',
    '联网权限已恢复了吗', '现在允许联网？',
    '现在允许联网，但必须先问我', '我可以联网，但仅在获得批准之后',
])
def test_conditional_or_negated_release_never_expands_existing_permission(text):
    selector = TaskProtocolSelector()
    prior = selector.route('修复 parser.py；不得联网')
    active = {'status': 'running', 'objective': '修复 parser.py', 'execution_context': prior}
    route = selector.route(text, active, prior)
    assert route['constraints']['network_forbidden']
    assert not any(item['key'] == 'network_forbidden' and item['value'] is False for item in route['constraint_updates'])
    assert 'web' not in route['capability_routes']


def test_quoted_rule_and_unconditional_clause_after_hypothesis_are_respected():
    for text in ('要求：“不能联网”', '如果需要文档就看本地说明；本次不得联网'):
        assert TaskProtocolSelector().route(text)['constraints']['network_forbidden']


@pytest.fixture
def runtime(tmp_path):
    workspace = tmp_path / 'workspace'; workspace.mkdir()
    store = Session(tmp_path / 'state', workspace=workspace)
    store.record.apply(grants=[str(workspace)], output=str(workspace), run_id='network_constraint_run')
    value = ToolRuntime(store, Access([workspace], workspace, store.root, workspace_root=workspace),
                        permission_mode='auto', providers=[])
    try:
        yield value
    finally:
        value.close()


def invoke(runtime, name, arguments, identity, approved=None):
    return runtime.execute({'name': name, 'arguments': json.dumps(arguments), 'id': identity}, approved)


def apply_route(runtime, text, previous=None):
    active = runtime.tasks.active_task()
    route = runtime.prompt.route(text, active, previous)
    if active:
        task = runtime.tasks.add_instruction(text, instruction_id='network_instruction_' + str(len(active['instructions'])),
                                             run_id=runtime.store.record.run_id, constraint_changes=route['constraint_updates'])
    else:
        task = runtime.tasks.begin_task(text, run_id=runtime.store.record.run_id,
                                        constraint_changes=route['constraint_updates'])
    runtime.store.record.run_runtime.update(route)
    runtime.store.record.run_runtime['constraints'] = runtime.tasks.effective_constraints(task, runtime.store.record.run_id)
    runtime.store.commit()
    return route


def test_routed_denial_filters_discovery_and_blocks_real_execution_before_worker(runtime, monkeypatch):
    route = apply_route(runtime, TASK)
    state = runtime.store.record.run_runtime
    # 已下发/显式发现过的工具也不能绕过后来的禁网约束。
    state['offered_tools'] = ['fetch_web_content', 'fetch_private_resource', 'browser_action']
    state['discovered_tools'] = list(state['offered_tools'])
    offered = {item['function']['name'] for item in runtime.definitions()}
    assert not {'fetch_web_content', 'fetch_private_resource', 'browser_action', 'render_web_page'} & offered
    assert {'editor', 'run_commands'} <= offered
    discovery = runtime.discover_tools('fetch_web_content', 10, activate=False)
    assert not discovery['candidates']
    def unexpected_load(*_):
        pytest.fail('禁网请求不应进入工具工作进程或业务准备阶段')
    with monkeypatch.context() as scoped:
        scoped.setattr(runtime.loader, 'load', unexpected_load)
        for name, args in [
            ('fetch_web_content', {'url': 'https://example.com/'}),
            ('browser_action', {'browser_id': 'browser_' + 'a' * 16, 'tab_id': 7,
                                'page_version': 'current', 'request': {'operation': 'click', 'element_id': 'element_0'}}),
        ]:
            result = invoke(runtime, name, args, 'denied_' + name, approved='not-an-override')
            assert result['error']['code'] == 'task_constraint', result
            assert result['error']['execution_state'] == 'not_started'
            assert not runtime.store.record.calls['denied_' + name]['executed']
    restored = Session(runtime.store.root, runtime.store.id)
    assert restored.record.run_runtime['constraints']['network_forbidden']
    continued = runtime.prompt.route('继续运行测试', runtime.tasks.active_task(), route)
    assert continued['constraints']['network_forbidden']


def test_explicit_release_allows_actual_worker_fetch_with_offline_adapter(runtime, tmp_path):
    marker = tmp_path / 'adapter-called.txt'
    class OfflineNetwork:
        def fetch(self, url):
            marker.write_text(url, encoding='utf-8')
            return {'url': url, 'title': '离线服务替身', 'text': '网络业务入口已执行，无外部请求', 'truncated': False}
    runtime.network = OfflineNetwork()
    prior = apply_route(runtime, '修改 parser.py；不能联网')
    conditional = apply_route(runtime, '如果允许联网，就查询官网', prior)
    blocked = invoke(runtime, 'fetch_web_content', {'url': 'https://example.com/'}, 'conditional_denied')
    assert blocked['error']['code'] == 'task_constraint' and not marker.exists()
    apply_route(runtime, '取消“不能联网”的限制，现在允许联网', conditional)
    result = invoke(runtime, 'fetch_web_content', {'url': 'https://example.com/'}, 'released_fetch')
    assert result['ok'] and result['source_refs'], result
    assert marker.read_text(encoding='utf-8') == 'https://example.com/'
    assert runtime.store.record.calls['released_fetch']['executed']


def test_runner_routes_original_prompt_before_model_and_rejects_unoffered_network(runtime):
    from genesisai.agent.loop import Runner
    from genesisai.shared.messages import Response, ToolCall
    from test_p11_agent_runtime import FakeModel
    model = FakeModel(Response(tool_calls=[ToolCall('model_ignored_denial', 'fetch_web_content',
                      json.dumps({'url': 'https://example.com/'}))], finish_reason='tool_calls'))
    Runner(model, runtime, max_rounds=1).start(TASK)
    assert runtime.store.record.run_runtime['constraints']['network_forbidden']
    assert runtime.store.record.run_runtime['profile'] == 'local_files'
    assert 'fetch_web_content' not in {item['function']['name'] for item in model.tools[0]}
    # Runner 的工具协议先拒绝未下发工具；直接 Runtime 调用另有上面的执行门禁验证。
    assert 'model_ignored_denial' not in runtime.store.record.calls
    assert runtime.store.record.run_runtime['response_issue']

"""历史意图、按需工具和持久化边界的回归。"""

import copy

import pytest

from genesisai.shared.budgets import initial_run_runtime, needs_history_lookup
from genesisai.core.prompt.task_protocols import TaskProtocolSelector
from genesisai.core.prompt.composer import PromptComposer
from genesisai.core.persistence.session import Session
from genesisai.core.tools.selection import select_tools
from test_cache_tool_selection import descriptor


@pytest.mark.parametrize('text', [
    '昨天登录模块的验证码有效期是几分钟？', '查一下12/6那个任务的具体要求',
    '上次我们为什么放弃那个方案？', '按之前的要求继续实现',
    '我说过最多重试几次？', '查历史记录', 'what did we decide yesterday?',
    '回顾12月6日讨论过的接口限制',
])
def test_history_dependency_loads_memory_without_default_web_search(text):
    assert needs_history_lookup(text)
    route = TaskProtocolSelector().route(text)
    assert route['history_lookup'] and 'memory' in route['capability_routes']
    assert not route['profile'].startswith('web')


@pytest.mark.parametrize('text', [
    '复述', '再说一下', '复述上一条回答', '编写记忆检索工具',
    '介绍历史数据库的设计', '今天有什么新闻', '昨天的天气怎么样',
    '给登录功能增加验证码',
    '修改之前先运行测试', '任务完成之前不要修改配置', '实现前一天的日期计算',
])
def test_other_tasks_do_not_require_historical_facts(text):
    assert not needs_history_lookup(text)


def test_required_recall_reserves_only_search_and_read_and_keeps_order():
    state = initial_run_runtime('direct_answer')
    state['history_recall']['required'] = True
    state['history_lookup'] = True
    state['offered_tools'] = ['memory_read']
    available = [descriptor(name, routes=('memory',), history_lookup=True) for name in (
        'memory_search', 'memory_read', 'memory_maintenance',
    )]
    selected = select_tools(available, state, token_budget=1)
    assert [item.name for item in selected] == ['memory_read', 'memory_search']


def test_recall_status_is_dynamic_and_exposes_timezone_and_read_ranges():
    composer = PromptComposer()
    state = initial_run_runtime()
    before = composer.compose('direct_answer', state)
    state['history_recall'].update(required=True, query='昨天的决定', search_attempts=1)
    after = composer.compose('direct_answer', state)
    assert before.stable == after.stable
    assert '历史核实' in after.dynamic and '当前时间' in after.dynamic
    assert 'event_' in after.dynamic and '时区' in after.dynamic


@pytest.mark.parametrize('change', [
    {'repair_attempts': -1}, {'required': 'yes'}, {'search_refs': ['event_forged']},
    {'read_evidence': [{'ref': 'event_' + 'a' * 16, 'view': 'content',
                        'offset': 10, 'end_offset': 20, 'total_chars': 15}]},
    {'visible_evidence': [{'ref': 'event_' + 'a' * 16, 'view': 'visible',
                           'offset': 0, 'end_offset': 0, 'total_chars': 0}]},
])
def test_corrupt_recall_state_cannot_be_committed(tmp_path, change):
    store = Session(tmp_path / 'state', workspace=tmp_path / 'workspace')
    before = copy.deepcopy(store.record.run_runtime['history_recall'])
    store.record.run_runtime['history_recall'].update(change)
    with pytest.raises(ValueError, match='历史'):
        store.commit()
    assert Session(store.root, store.id).record.run_runtime['history_recall'] == before


def test_explicitly_replacing_recall_question_does_not_keep_old_requirement(tmp_path):
    from genesisai.agent.recall import RecallMixin

    class Harness(RecallMixin):
        pass

    runner = Harness()
    runner.store = Session(tmp_path / 'state', workspace=tmp_path / 'workspace')
    runner._start_history_recall('昨天任务的要求是什么？')
    assert runner._recall_state()['required']
    runner._start_history_recall('不用回忆了，告诉我二加二是多少', steering=True)
    assert not runner._recall_state()['required']
    assert runner._recall_state()['generation'] == 1

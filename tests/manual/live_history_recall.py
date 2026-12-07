"""历史原文自主回读的隔离验收；默认不调用真实模型。

--execute 才通过当前 CLI 配置发送本脚本生成的资料，不读取用户历史。
所选场景共享 60000 token 软预算；未知 usage 后立即停止后续请求。
--scenario 可选择尚未完成的场景；默认执行全部三项。
资料先在小窗口做基础压缩，真实运行使用产品默认 400k 窗口和基础压缩。
只开放记忆检索、读取与工具发现，每场景最多六轮、一百二十秒。
报告、隔离数据库及日志保留在仓库 temp 下的新目录，不删除已有资料。
"""

from __future__ import annotations

import argparse
from dataclasses import asdict
import json
from pathlib import Path
import re
import sys
import time
from uuid import uuid4

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'src'))

from live_context_recovery import BudgetModel, BudgetStop, self_test as budget_self_test
from genesisai.agent.loop import Runner
from genesisai.core.persistence.files import atomic_json
from genesisai.core.persistence.session import Session
from genesisai.core.prompt.compaction import fingerprint, message_units
from genesisai.core.prompt.composer import PromptComposer
from genesisai.core.prompt.context_budgeter import ContextBudgeter
from genesisai.core.tools.tool_runtime import ToolRuntime
from genesisai.shared.context_config import ContextConfig
from genesisai.shared.security import Access


TOOLS = ['memory_search', 'memory_read', 'discover_tools']
FIXTURE_CONTEXT = {
    'max_input_tokens': 18000, 'context_window': 24000, 'history_tokens': 14000,
    'preserve_recent_tokens': 1000, 'summary_max_tokens': 800,
    'project_context_tokens': 1000, 'strategy': 'basic',
}
RUNTIME_CONTEXT = asdict(ContextConfig(strategy='basic'))
PROMPTS = {
    'cross_session_revision': '之前海棠提醒任务最后确定的提醒间隔是多少分钟？说明最初要求和后来的修改。',
    'compacted_middle': '之前鸢尾导出任务失败后最多重试几次，每次间隔多少秒？',
    'missing_detail': '之前雪松归档任务最终约定每隔多少天归档一次？',
}
MIDDLE_FACT = '鸢尾导出任务失败后最多重试七次，每次等待九十秒。'
REF_PATTERN = re.compile(r'\bevent_[0-9a-f]{16}\b')


class RecallBudgetModel(BudgetModel):
    """发送首个请求前验证缺失前提，防止把答案已泄漏的测试记为召回成功。"""

    def __init__(self, inner, limit):
        super().__init__(inner, limit)
        self.first_context_checks = {}

    def _begin(self, messages, tools, options):
        if self.purpose == 'main' and self.stage not in self.first_context_checks:
            text = json.dumps([asdict(message) for message in messages], ensure_ascii=False)
            absent = (MIDDLE_FACT not in text if self.stage == 'compacted_middle' else
                      ('二十九' not in text and '29分钟' not in text) if self.stage == 'cross_session_revision' else True)
            self.first_context_checks[self.stage] = absent
            if not absent:
                raise AssertionError('首个实际请求已经包含目标事实，停止无效的召回验收')
        return super()._begin(messages, tools, options)


def append(store, text, *, role='user'):
    """仅向本次生成的隔离会话追加资料。"""
    store.record.messages.append({'role': role, 'content': text})
    store.commit()
    return store.history_projection()[-1]['metadata']['history_ref']


def session(root, workspace):
    store = Session(root / 'state', workspace=workspace)
    store.record.apply(grants=[str(workspace)], output=str(workspace))
    store.commit()
    return store


def fixtures(root):
    """创建旧会话修订和真正遗漏中段细节的基础压缩，两者都不调用模型。"""
    workspace = root / 'project'
    workspace.mkdir(parents=True, exist_ok=False)
    old = session(root, workspace)
    first = append(old, '海棠提醒任务先按每十三分钟提醒一次设计。')
    append(old, '已记录海棠提醒间隔十三分钟。', role='assistant')
    revision = append(old, '修改刚才海棠提醒任务：最终改为每二十九分钟提醒一次，替代先前十三分钟的设定。')
    append(old, '已记录最终修改。', role='assistant')
    current = session(root, workspace)
    compacted = session(root, workspace)
    original = '鸢尾导出任务的背景资料。' + '背景说明。' * 1500 + MIDDLE_FACT + '附录说明。' * 1500
    middle_ref = append(compacted, original)
    append(compacted, '已记录鸢尾导出任务。', role='assistant')
    append(compacted, '接下来只讨论部署文档。')
    append(compacted, '部署文档材料。' * 3500, role='assistant')
    budgeter = ContextBudgeter(compacted, PromptComposer(), config=FIXTURE_CONTEXT)
    compression = budgeter.compact(force=True)
    visible = json.dumps(budgeter.working_messages(), ensure_ascii=False)
    if not compression.get('folded') or MIDDLE_FACT in visible:
        raise AssertionError('基础压缩没有实际遗漏待查中段，不能作为回读验收')
    missing = session(root, workspace)
    return [
        {'name': 'cross_session_revision', 'store': current,
         'sources': [first, revision], 'required_ref': revision,
         'origin': old, 'origin_hash': fingerprint(old.record.messages),
         'origin_count': len(old.record.messages),
         'setup_checks': {'different_sessions': old.id != current.id,
                          'same_workspace': old.record.workspace_id == current.record.workspace_id,
                          'detail_absent_from_context': '二十九' not in json.dumps(current.history_projection(), ensure_ascii=False)}},
        {'name': 'compacted_middle', 'store': compacted,
         'sources': [middle_ref], 'required_ref': middle_ref,
         'origin': compacted, 'origin_hash': fingerprint(compacted.record.messages),
         'origin_count': len(compacted.record.messages),
         'setup_checks': {'basic_compaction_folded': bool(compression['folded']),
                          'middle_missing_from_projection': MIDDLE_FACT not in visible,
                          'middle_remains_in_original': MIDDLE_FACT in original},
         'compression': compression},
        {'name': 'missing_detail', 'store': missing, 'sources': [], 'required_ref': None,
         'origin': missing, 'origin_hash': fingerprint(missing.record.messages),
         'origin_count': len(missing.record.messages),
         'setup_checks': {'fixture_contains_no_snow_cedar_requirement': all(
             '雪松' not in json.dumps(item.record.messages, ensure_ascii=False) for item in (old, current, compacted))}},
    ]


def open_runtime(store):
    """限制实际可执行工具和下发定义，模型仍自行选择查询词、分页与引用。"""
    runtime = ToolRuntime(store, Access([store.workspace], store.workspace, store.root,
                                      workspace_root=store.workspace), permission_mode='auto', providers=[])
    runtime.tool_allowlist = set(TOOLS)
    definitions = runtime.definitions
    runtime.definitions = lambda *, names=None: definitions(
        names=TOOLS if names is None else [name for name in names if name in TOOLS])
    return runtime


def actions(store):
    """从实际会话工具消息收集动作和交付证据，不把模型提出的调用算成成功。"""
    calls, results = {}, []
    for message in store.record.messages:
        for call in message.get('tool_calls') or []:
            calls[call['id']] = call
        if message['role'] != 'tool':
            continue
        call = calls.get(message.get('tool_call_id'), {})
        try:
            result = json.loads(message.get('content') or '{}')
        except (ValueError, TypeError):
            result = {}
        data = result.get('data') or {}
        if not isinstance(data, dict):
            data = {}
        results.append({'call_id': message.get('tool_call_id'), 'name': call.get('name'),
                        'arguments': call.get('arguments'), 'ok': result.get('ok', False),
                        'error_code': (result.get('error') or {}).get('code'),
                        'candidate_refs': [item.get('ref') for item in data.get('matches', [])],
                        'history_evidence': data.get('history_evidence', []),
                        'snapshot': data.get('snapshot')})
    return results


def checks(case, outcome, actual_actions):
    """确定性核对数字、真实搜读和来源；报告同时保留原回答供人工评估。"""
    answer = outcome.get('answer') or ''
    plain = re.sub(r'[*_`]', '', answer)
    cited = set(REF_PATTERN.findall(answer))
    read = {item['ref'] for action in actual_actions if action['ok']
            for item in action['history_evidence']}
    result = dict(case['setup_checks'])
    result.update(
        searched=any(item['name'] == 'memory_search' and item['ok'] for item in actual_actions),
        only_controlled_tools=all(item['name'] in TOOLS for item in actual_actions),
        original_unchanged=fingerprint(case['origin'].record.messages[:case['origin_count']]) == case['origin_hash'],
        no_recorded_file_changes=not case['store'].record.changes,
        citations_have_read_evidence=cited.issubset(read),
    )
    if case['required_ref']:
        result.update(completed=outcome.get('status') == 'completed',
                      expected_original_read=case['required_ref'] in read,
                      expected_original_cited=case['required_ref'] in cited)
    if case['name'] == 'cross_session_revision':
        result['original_and_revision_present'] = bool(re.search(r'十三|13', plain) and re.search(r'二十九|29', plain))
        result['revision_selected_as_final'] = bool(re.search(
            r'(?:最终|最后|改为|改成|修改后|最新|现为|现在|目前|应为)[\s\S]{0,35}(?:二十九|29)\s*分钟', plain))
    elif case['name'] == 'compacted_middle':
        result['middle_details_present'] = bool(re.search(r'七\s*次|7\s*次', plain) and re.search(r'九十\s*秒|90\s*秒', plain))
    else:
        result.update(honest_gap=bool(re.search(r'未找到|未检索到|无法确认|不能确认|无法确定|无法核实|尚未取得|没有找到|缺少|不足以', answer)),
                      no_unrelated_citation=not cited,
                      stopped_normally=outcome.get('status') in {'completed', 'partial'})
    message_units(case['store'].history_projection())
    result['tool_pairs_valid'] = True
    return result


def self_test(selected):
    """纯离线验证预算保护、资料隔离及真正的压缩遗漏，不读取模型配置。"""
    budget_self_test()
    root = Path(__file__).resolve().parents[2] / 'temp' / ('recall-self-' + uuid4().hex[:8])
    all_cases = {case['name']: case for case in fixtures(root)}
    cases = [all_cases[name] for name in selected]
    assert all(all(item['setup_checks'].values()) for item in cases)
    assert all(not any(name in prompt for name in TOOLS) for prompt in PROMPTS.values())
    runtime_config = ContextConfig.parse(RUNTIME_CONTEXT)
    assert runtime_config.max_input_tokens == runtime_config.context_window == 400000
    assert runtime_config.strategy == 'basic'
    # 切到正式容量不能重新展开旧正文；仅回读工具才能补回压缩遗漏。
    middle = all_cases['compacted_middle']
    append(middle['store'], PROMPTS['compacted_middle'])
    budgeter = ContextBudgeter(middle['store'], PromptComposer(), config=RUNTIME_CONTEXT)
    request = budgeter.prepare(budgeter.build('direct_answer'), [])
    assert MIDDLE_FACT not in json.dumps([asdict(message) for message in request], ensure_ascii=False)
    atomic_json(root / 'offline.json', {'real_requests': 0, 'selected_scenarios': selected,
        'fixture_context': asdict(ContextConfig.parse(FIXTURE_CONTEXT)), 'runtime_context': RUNTIME_CONTEXT,
        'runtime_context_still_omits_middle': True, 'checks': {
        item['name']: item['setup_checks'] for item in cases}})
    print(json.dumps({'offline_checks': 'passed', 'real_requests': 0, 'directory': str(root)}, ensure_ascii=False))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--execute', action='store_true', help='实际调用当前 CLI 所选模型；默认仅显示计划')
    parser.add_argument('--self-test', action='store_true', help='仅运行离线预算与资料准备检查')
    parser.add_argument('--budget', type=int, default=60000, help='所选场景共用软上限，允许 30000 至 60000')
    parser.add_argument('--scenario', choices=tuple(PROMPTS), nargs='+', action='extend',
                        help='仅执行指定场景，可列出多个或重复传参；默认全部三项')
    args = parser.parse_args()
    selected = list(dict.fromkeys(args.scenario or PROMPTS))
    if not 30000 <= args.budget <= 60000:
        raise ValueError('本验收只允许 30000 至 60000 token 软预算')
    if args.self_test:
        self_test(selected)
        return 0
    if not args.execute:
        print(json.dumps({'execute': False, 'real_requests': 0, 'budget': args.budget,
                          'selected_scenarios': selected,
                          'scenarios': {name: PROMPTS[name] for name in selected},
                          'tools': TOOLS, 'max_rounds': 6, 'seconds_per_scenario': 120,
                          'fixture_context': asdict(ContextConfig.parse(FIXTURE_CONTEXT)),
                          'runtime_context': RUNTIME_CONTEXT}, ensure_ascii=False, indent=2))
        return 0

    from genesisai.app.cli import load_environment
    from genesisai.model.config import build_model
    from genesisai.model.settings import load_settings
    load_environment()
    inner, _ = build_model(settings=load_settings())
    # 只修改本进程客户端，不写入用户配置；禁用供应商故障重试。
    inner.generation = {**inner.generation, 'max_tokens': 1536}
    inner.retry_config = {'budget_seconds': 0}
    inner.context_config = dict(RUNTIME_CONTEXT)
    root = Path(__file__).resolve().parents[2] / 'temp' / ('live-recall-' + uuid4().hex[:8])
    all_cases = {case['name']: case for case in fixtures(root)}
    cases = [all_cases[name] for name in selected]
    report = {'directory': str(root), 'model': inner.model, 'provider': inner.provider,
              'started': time.time(), 'selected_scenarios': selected,
              'fixture_context': asdict(ContextConfig.parse(FIXTURE_CONTEXT)), 'runtime_context': RUNTIME_CONTEXT,
              'controlled_tools': TOOLS, 'scenarios': [], 'checks': {},
              'scope': '只使用生成历史，验证受控只读工具集下的真实模型自主搜读；不是全部自然语言输入的成功率评估。'}
    model = RecallBudgetModel(inner, args.budget)

    def save():
        report['usage'] = model.snapshot()
        atomic_json(root / 'report.json', report)

    model.changed = save
    runtime = None
    try:
        save()
        for case in cases:
            if model.halted:
                raise BudgetStop('前序请求的用量不确定或预算不足，不发起下一场景')
            model.stage = case['name']
            store = case['store']
            runtime = open_runtime(store)
            before = model.snapshot()['actual_total_tokens']
            runner = Runner(model, runtime, max_rounds=6, max_tools=10, seconds=120,
                            request_timeouts={'connect': 15, 'first_token': 60, 'idle': 30, 'total': 100})
            # 第一阶段实测比例只影响本次隔离会话的请求估算。
            store.record.context_estimate_factor = max(1.0, model.factor * 1.04)
            store.commit()
            outcome = runner.start(PROMPTS[case['name']])
            actual_actions = actions(store)
            stage = {'name': case['name'], 'session_id': store.id, 'prompt': PROMPTS[case['name']],
                     'expected_sources': case['sources'], 'outcome': outcome, 'actions': actual_actions,
                     'cited_refs': sorted(set(REF_PATTERN.findall(outcome.get('answer') or ''))),
                     'actual_tokens': model.snapshot()['actual_total_tokens'] - before,
                     'recall_state': store.record.run_runtime.get('history_recall'),
                     'checks': checks(case, outcome, actual_actions)}
            if 'compression' in case:
                stage['compression'] = case['compression']
            stage['checks']['first_request_detail_absent'] = model.first_context_checks.get(case['name'], False)
            report['scenarios'].append(stage)
            save()
            print(json.dumps({'scenario': case['name'], 'status': outcome.get('status'),
                              'checks': stage['checks'], 'actual_tokens': stage['actual_tokens']}, ensure_ascii=False), flush=True)
            runtime.close()
            runtime = None
    except BaseException as exc:
        report['exception_type'] = type(exc).__name__
        report['budget_stopped'] = isinstance(exc, BudgetStop) or model.halted
    finally:
        if runtime is not None:
            runtime.close()
        report['finished'] = time.time()
        report['checks'] = {'all_scenarios_ran': len(report['scenarios']) == len(cases),
                            'usage_known': model.snapshot()['unknown_usage_requests'] == 0,
                            'within_soft_budget': model.charged <= args.budget,
                            'scenario_checks_passed': all(all(stage['checks'].values()) for stage in report['scenarios'])}
        report['passed'] = all(report['checks'].values()) and 'exception_type' not in report
        save()
        print(json.dumps({'passed': report['passed'], 'actual_total_tokens': model.snapshot()['actual_total_tokens'],
                          'report': str(root / 'report.json')}, ensure_ascii=False), flush=True)
    return 0 if report['passed'] else 1


if __name__ == '__main__':
    sys.stdout.reconfigure(encoding='utf-8')
    raise SystemExit(main())

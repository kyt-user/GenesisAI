"""CLI 与运行服务共用的会话运行组件组装，不持有界面状态。"""

from dataclasses import dataclass
from pathlib import Path

from genesisai.agent.loop import Runner
from genesisai.core.persistence.session import Session
from genesisai.core.tools.tool_runtime import ToolRuntime
from genesisai.shared.security import Access
from genesisai.shared.time_limits import DEFAULT_MAX_ROUNDS, DEFAULT_MAX_TOOLS, DEFAULT_TASK_SECONDS


def request_timeouts_from_args(args):
    """所有入口使用同一请求时限校验，不默默忽略服务启动参数。"""
    from genesisai.shared.request_timeouts import RequestTimeouts
    values = {phase: getattr(args, 'request_' + phase + '_timeout')
              for phase in ('connect', 'first_token', 'idle', 'total')
              if hasattr(args, 'request_' + phase + '_timeout')}
    if 'total' in values and isinstance(values['total'], str):
        values['total'] = None if values['total'].lower() == 'none' else float(values['total'])
    RequestTimeouts.parse(values)
    return values


@dataclass
class RuntimeSession:
    """由唯一宿主控制的持久化会话与执行组件。"""

    store: Session
    runtime: ToolRuntime
    runner: Runner


def bind_runtime(store, *, model, roots, output, permission_mode='user', workspace=None,
                 max_rounds=DEFAULT_MAX_ROUNDS, max_tools=DEFAULT_MAX_TOOLS,
                 seconds=DEFAULT_TASK_SECONDS, token_budget=None, request_timeouts=None,
                 on_event=None, logger=None, providers=None):
    """统一访问边界和预算配置；读取状态不能调用此函数。"""
    store.record.apply(grants=list(roots), output=str(output))
    store.commit()
    workspace = Path(workspace or store.workspace).resolve()
    runtime = ToolRuntime(store, Access(roots, output, store.root, workspace_root=workspace),
                          permission_mode=permission_mode, logger=logger, providers=providers)
    try:
        runner = Runner(model, runtime, max_rounds=max_rounds, max_tools=max_tools,
                        token_budget=token_budget, seconds=seconds, request_timeouts=request_timeouts,
                        on_event=on_event)
        store.record.run_runtime['execution_seconds_limit'] = seconds
        store.record.run_runtime['request_timeouts'] = runner.request_timeouts.as_dict()
        store.commit()
        return RuntimeSession(store, runtime, runner)
    except BaseException:
        runtime.close()
        raise

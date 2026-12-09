"""执行有限已授权浏览器动作，并再次观察实际页面。"""
from genesisai.core.tools import Access, Foreground, Output, ToolContext, tool
from genesisai.core.browser.contracts import Action, BrowserId, Observation, PageVersion, Released, TabId


def prepare(ctx, arguments):
    """冻结具体任务、标签页、来源、页面版本和动作，交由正常工具审批。"""
    from genesisai.core.browser.tool_service import action_arguments, context_service
    service, session_id, run_id = context_service(ctx)
    operation, payload = action_arguments(arguments)
    return service.prepare(session_id, run_id, operation, payload)


@tool(category='kernel', routes=('browser', 'ui_debugging'), access=Access('network', 'none', mutates_state=True),
      execution=Foreground(timeout_seconds=35), output=Output(max_chars=30000), prepare=prepare)
def browser_action(ctx: ToolContext, *, browser_id: BrowserId, tab_id: TabId,
                   page_version: PageVersion, request: Action) -> Observation | Released:
    """按最近观察的版本执行导航、点击、普通文本输入、滚动、悬停、按键、视口切换或释放控制。实际发送/提交/购买/删除等动作仍须遵守当前任务授权。禁止任意 JavaScript/CDP 指令和密码框输入。动作后重新观察；发送成功不等于任务完成，未知回执不得重放动作。跨来源导航需用户重新授权。"""
    from genesisai.core.browser.evidence import consume_observation
    from genesisai.core.browser.tool_service import action_arguments, context_service
    service, session_id, run_id = context_service(ctx)
    operation, payload = action_arguments({'browser_id': browser_id, 'tab_id': tab_id, 'page_version': page_version, 'request': request})
    result = service.execute_browser(session_id, run_id, ctx.call_id, operation, payload)
    return result if operation == 'release' else consume_observation(ctx, result)


TOOL = browser_action

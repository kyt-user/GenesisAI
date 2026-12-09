"""列出仅为当前任务明确授权的浏览器标签页。"""
from genesisai.core.tools import Access, ToolContext, tool
from genesisai.core.browser.contracts import BrowserTabs


@tool(category='kernel', routes=('browser', 'ui_debugging'), access=Access('read', 'none'))
def browser_tabs(ctx: ToolContext) -> BrowserTabs:
    """列出浏览器扩展已明确授权给当前任务的标签页；连接服务或网页网络权限均不等于标签页授权。没有授权时由用户在扩展中选择当前任务并授权当前标签页。"""
    from genesisai.core.browser.tool_service import context_service
    service, session_id, run_id = context_service(ctx)
    return service.tabs(session_id, run_id)


TOOL = browser_tabs

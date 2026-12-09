"""受管工具到应用宿主 BrowserBroker 的窄接口。"""
from dataclasses import asdict, is_dataclass

from genesisai.core.browser.protocol import fail


class BrowserToolService:
    """挂到 runtime.browser；连接由应用服务拥有，不由工具工作进程持有。"""
    def __init__(self, broker):
        self.broker = broker

    def _session(self, session_id, run_id):
        self.broker.require_session(session_id, run_id)

    def tabs(self, session_id, run_id):
        self._session(session_id, run_id)
        return self.broker.tabs(session_id, run_id)

    def prepare(self, session_id, run_id, operation, arguments):
        self._session(session_id, run_id)
        _, grant = self.broker.target(session_id, run_id, arguments['browser_id'], arguments['tab_id'])
        return {'name': 'browser_action', 'operation': operation, 'browser_id': arguments['browser_id'],
                'tab_id': arguments['tab_id'], 'page_version': arguments.get('page_version'),
                'url': grant['url'], 'origin': grant['origin'], 'title': grant['title'], 'arguments': arguments}

    def execute_browser(self, session_id, run_id, call_id, operation, arguments, timeout=20):
        """避开工作进程 Remote.request 的内部协议名称，使用独立宿主方法名。"""
        self._session(session_id, run_id)
        return self.broker.request(session_id, run_id, call_id, operation, arguments, timeout)


def context_service(ctx):
    """模型不能自行指定会话或任务，身份来自当前受管调用上下文。"""
    try:
        service = ctx.runtime.browser
    except AttributeError as exc:
        raise fail('browser_service_offline', '当前入口未连接 GenesisAI 本机浏览器服务') from exc
    if service is None:
        raise fail('browser_service_offline', '当前入口未连接 GenesisAI 本机浏览器服务')
    run_id = ctx.store.record.run_id
    if not isinstance(run_id, str) or not run_id:
        raise fail('browser_session', '浏览器工具需要当前运行任务；请先从已启动的应用服务提交任务')
    return service, ctx.store.id, run_id


def action_arguments(bound):
    request = asdict(bound['request']) if is_dataclass(bound['request']) else dict(bound['request'])
    operation = request.pop('operation')
    return operation, {'browser_id': bound['browser_id'], 'tab_id': bound['tab_id'],
                       'page_version': bound['page_version'], **{key: value for key, value in request.items() if value is not None}}

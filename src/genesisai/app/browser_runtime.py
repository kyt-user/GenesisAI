"""由唯一应用宿主持有浏览器连接；界面登录不授予标签页控制权。"""

from genesisai.core.browser.broker import BrowserBroker
from genesisai.core.browser.tool_service import BrowserToolService


def initialize(service):
    """浏览器桥接只监听回环；未配对扩展或未授权标签页时不能执行动作。"""
    broker = BrowserBroker(service.root)
    def emit(kind, session_id, payload):
        # 回调和卸载都通过宿主锁，旧连接不能在 HostLock 释放后写入日志。
        with service._condition:
            if service.browser_broker is broker and not broker.closing:
                service._emit(kind, session_id, payload)
    broker.emit = emit
    service.browser_broker = broker
    try:
        broker.start(recover_stale=True)
    except BaseException:
        try:
            close(service)
        except Exception:
            pass  # 保留原始初始化错误；应用宿主仍负责最终释放锁。
        raise


def bind(service, runtime):
    """工作进程通过已有宿主 RPC 访问窄接口，不持有连接凭据。"""
    if service.browser_broker is None:
        raise RuntimeError('浏览器服务尚未启动或已经关闭。')
    runtime.browser = BrowserToolService(service.browser_broker)


def finished(service, session_id, run_id, status):
    """等待用户审批或回答仍属当前任务；所有终态立即撤销标签页授权。"""
    if service.browser_broker is not None and run_id and status not in {'running', 'awaiting_confirmation', 'awaiting_input', 'interrupted'}:
        service.browser_broker.release_session(session_id, run_id)


def close(service):
    """宿主停止时撤销连接；网页断开不会调用此处。"""
    with service._condition:
        broker, service.browser_broker = service.browser_broker, None
    if broker is not None:
        broker.close()

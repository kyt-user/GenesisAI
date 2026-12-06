"""按来源定位模型请求中的真实用户输入，排除宿主附加的参考资料。"""


def latest_user_input(messages):
    """保留图片及正文断言的独立性，不通过内容或图片是否存在来挑选消息。"""
    inputs = [message for message in messages
              if message.role == 'user' and not (message.metadata or {}).get('context_source')]
    assert inputs, '模型请求没有真实用户输入'
    message = inputs[-1]
    assert (message.metadata or {}).get('history_ref'), '用户输入缺少可回查的历史引用'
    return message

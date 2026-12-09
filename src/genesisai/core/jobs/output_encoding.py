"""校验命令输出的文本编码；日志统一保存为 UTF-8。"""

import codecs

from genesisai.shared.security import ToolError


def normalize_output_encoding(value, interaction=None):
    try:
        codec = codecs.lookup(value)
        decoder = codecs.getincrementaldecoder(codec.name)
        if not isinstance(decoder().decode(b'', final=True), str):
            raise ValueError('不是文本编码')
    except (LookupError, TypeError, ValueError) as exc:
        raise ToolError('validation_error', 'output_encoding 必须是有效的文本编码，例如 utf-8、gbk 或 cp1252', executed=False) from exc
    if interaction and interaction.get('mode') == 'pty' and codec.name != 'utf-8':
        raise ToolError('validation_error', 'PTY 通道固定使用 UTF-8；其他输出编码请使用非 PTY 命令', executed=False)
    return codec.name

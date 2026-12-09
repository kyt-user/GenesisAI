"""终端定时任务命令读取显式 JSON 定义，时间和权限由服务统一校验。"""

import json
from pathlib import Path


def _definition(filename):
    path = Path(filename).expanduser()
    try:
        if path.stat().st_size > 1024 * 1024:
            raise ValueError('定时规则文件不能超过 1 MiB。')
        value = json.loads(path.read_text(encoding='utf-8-sig'))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError('无法读取定时规则，请使用本机有效 UTF-8 JSON 文件。') from exc
    if not isinstance(value, dict):
        raise ValueError('定时规则文件必须包含一个 JSON 对象。')
    return value


def schedule_command(text):
    if not text.startswith('/schedule-'):
        return None
    parts = text.split(maxsplit=1)
    command, rest = parts[0], parts[1] if len(parts) == 2 else ''
    if command == '/schedule-create' and rest:
        return 'schedule_create', _definition(rest)
    if command == '/schedule-update' and rest:
        values = rest.split(maxsplit=1)
        if len(values) == 2:
            return 'schedule_update', {'schedule_id': values[0], 'definition': _definition(values[1])}
    if command in {'/schedule-on', '/schedule-off'} and rest and len(rest.split()) == 1:
        return 'schedule_enabled', {'schedule_id': rest, 'enabled': command == '/schedule-on'}
    if command == '/schedule-cancel' and len(rest.split()) == 2:
        identity, occurrence = rest.split()
        return 'schedule_cancel', {'schedule_id': identity, 'occurrence_id': occurrence}
    raise ValueError('使用 /schedule-create JSON文件、/schedule-update ID JSON文件、/schedule-on ID、/schedule-off ID 或 /schedule-cancel ID 运行编号。')

"""显式时区的计划计算；每日夏令时缺口跳过、重复时刻只取较早一次。"""

from datetime import datetime, time, timedelta, timezone
import math
import re
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


def format_time(value):
    return datetime.fromtimestamp(value, timezone.utc).isoformat().replace('+00:00', 'Z') if value is not None else None


def parse_time(value):
    if not isinstance(value, str):
        raise ValueError('触发时间须为带时区偏移的 ISO 8601 字符串。')
    try:
        parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
    except ValueError as exc:
        raise ValueError('触发时间不是有效 ISO 8601 时间。') from exc
    if parsed.tzinfo is None or not 1970 <= parsed.year <= 2099:
        raise ValueError('触发时间须带时区偏移，年份为 1970 至 2099。')
    return parsed.timestamp()


def validate_timing(value):
    fields = {'once': {'kind', 'timezone', 'at'}, 'interval': {'kind', 'timezone', 'start_at', 'seconds'},
              'daily': {'kind', 'timezone', 'time'}}
    if not isinstance(value, dict) or not isinstance(value.get('kind'), str) or value['kind'] not in fields or set(value) != fields[value['kind']]:
        raise ValueError('时间规则字段须严格符合 once、interval 或 daily 格式。')
    if not isinstance(value['timezone'], str) or not value['timezone']:
        raise ValueError('必须明确设置 IANA 时区。')
    try:
        ZoneInfo(value['timezone'])
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ValueError('IANA 时区不存在，请检查名称或安装 tzdata。') from exc
    result = dict(value)
    if value['kind'] == 'daily':
        if not isinstance(value['time'], str) or re.fullmatch(r'(?:[01][0-9]|2[0-3]):[0-5][0-9]', value['time']) is None:
            raise ValueError('每日时间须为 24 小时制 HH:MM。')
    else:
        key = 'at' if value['kind'] == 'once' else 'start_at'
        result[key] = format_time(parse_time(value[key]))
        if value['kind'] == 'interval' and (type(value['seconds']) is not int or not 1 <= value['seconds'] <= 31536000):
            raise ValueError('固定间隔须为 1 至 31536000 的整数秒。')
    return result


def _daily_at(timing, day):
    zone = ZoneInfo(timing['timezone'])
    hour, minute = map(int, timing['time'].split(':'))
    wall = datetime.combine(day, time(hour, minute))
    candidates = []
    for fold in (0, 1):
        instant = wall.replace(tzinfo=zone, fold=fold).timestamp()
        if datetime.fromtimestamp(instant, zone).replace(tzinfo=None) == wall:
            candidates.append(instant)
    return min(candidates) if candidates else None


def _next_daily(timing, earliest):
    day = datetime.fromtimestamp(earliest, ZoneInfo(timing['timezone'])).date()
    for _ in range(370):
        instant = _daily_at(timing, day)
        if instant is not None and instant >= earliest:
            return instant
        day += timedelta(days=1)
    raise ValueError('一年内没有可用的每日触发时刻。')


def initial_due(timing, now, *, reactivate=False):
    if timing['kind'] == 'daily':
        return _next_daily(timing, now)
    instant = parse_time(timing['at'] if timing['kind'] == 'once' else timing['start_at'])
    if not reactivate or instant >= now:
        return instant
    if timing['kind'] == 'once':
        return None
    return instant + math.ceil((now - instant) / timing['seconds']) * timing['seconds']


def due_batch(timing, next_due, now):
    """返回本批末次时刻、应触发次数、下次时刻；调用方将多次合为一次。"""
    if next_due is None or next_due > now:
        return None, 0, next_due
    if timing['kind'] == 'once':
        return next_due, 1, None
    if timing['kind'] == 'interval':
        count = math.floor((now - next_due) / timing['seconds']) + 1
        return next_due + (count - 1) * timing['seconds'], count, next_due + count * timing['seconds']
    count, last, current = 0, None, next_due
    while current <= now:
        count, last = count + 1, current
        current = _next_daily(timing, current + .000001)
    return last, count, current

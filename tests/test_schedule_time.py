"""验证时区、夏令时、遗漏合并及严格规则字段。"""

from copy import deepcopy
import json

import pytest

from genesisai.app.schedule_time import due_batch, format_time, initial_due, parse_time, validate_timing
from genesisai.app.schedule_cli import schedule_command


def test_interval_coalesces_missed_ticks_without_clock_drift():
    timing = validate_timing({'kind': 'interval', 'timezone': 'Asia/Shanghai', 'start_at': '2026-12-09T08:00:00+08:00', 'seconds': 60})
    first = initial_due(timing, parse_time('2026-12-09T00:03:17Z'))
    last, count, next_due = due_batch(timing, first, parse_time('2026-12-09T00:03:17Z'))
    assert count == 4
    assert format_time(last) == '2026-12-09T00:03:00Z'
    assert format_time(next_due) == '2026-12-09T00:04:00Z'


def test_daily_shanghai_is_independent_of_host_timezone():
    timing = validate_timing({'kind': 'daily', 'timezone': 'Asia/Shanghai', 'time': '09:30'})
    assert format_time(initial_due(timing, parse_time('2026-12-09T00:00:00Z'))) == '2026-12-09T01:30:00Z'
    assert format_time(initial_due(timing, parse_time('2026-12-09T02:00:00Z'))) == '2026-12-10T01:30:00Z'


def test_daily_spring_gap_skips_nonexistent_wall_time():
    timing = validate_timing({'kind': 'daily', 'timezone': 'America/New_York', 'time': '02:30'})
    first = initial_due(timing, parse_time('2026-03-07T00:00:00Z'))
    last, count, following = due_batch(timing, first, parse_time('2026-03-09T12:00:00Z'))
    assert count == 2
    assert format_time(last) == '2026-03-09T06:30:00Z'
    assert format_time(following) == '2026-03-10T06:30:00Z'


def test_daily_fall_fold_runs_earlier_instant_once():
    timing = validate_timing({'kind': 'daily', 'timezone': 'America/New_York', 'time': '01:30'})
    first = initial_due(timing, parse_time('2026-11-01T00:00:00Z'))
    assert format_time(first) == '2026-11-01T05:30:00Z'
    last, count, following = due_batch(timing, first, parse_time('2026-11-01T07:00:00Z'))
    assert count == 1 and last == first
    assert format_time(following) == '2026-11-02T06:30:00Z'


def test_once_uses_exact_offset_and_reactivation_does_not_replay_paused_time():
    timing = validate_timing({'kind': 'once', 'timezone': 'America/New_York', 'at': '2026-11-01T01:30:00-05:00'})
    first = initial_due(timing, parse_time('2026-11-02T00:00:00Z'))
    assert format_time(first) == '2026-11-01T06:30:00Z'
    assert due_batch(timing, first, parse_time('2026-11-02T00:00:00Z')) == (first, 1, None)
    assert initial_due(timing, parse_time('2026-11-02T00:00:00Z'), reactivate=True) is None


def test_reactivated_interval_keeps_original_alignment_and_skips_pause():
    timing = validate_timing({'kind': 'interval', 'timezone': 'UTC', 'start_at': '2026-12-09T00:00:00Z', 'seconds': 60})
    assert format_time(initial_due(timing, parse_time('2026-12-09T00:03:17Z'), reactivate=True)) == '2026-12-09T00:04:00Z'


@pytest.mark.parametrize('timing', [
    {'kind': 'daily', 'timezone': 'No/SuchZone', 'time': '09:00'},
    {'kind': 'daily', 'timezone': 'Asia/Shanghai', 'time': '24:00'},
    {'kind': 'daily', 'timezone': 'UTC', 'time': '9:00'},
    {'kind': 'daily', 'timezone': 'UTC', 'time': '09:00', 'at': '2026-12-09T00:00:00Z'},
    {'kind': 'once', 'timezone': 'UTC', 'at': '2026-12-09T00:00:00'},
    {'kind': 'once', 'timezone': 'UTC', 'at': '2100-01-01T00:00:00Z'},
    {'kind': 'interval', 'timezone': 'UTC', 'start_at': '2026-12-09T00:00:00Z', 'seconds': True},
    {'kind': 'interval', 'timezone': 'UTC', 'start_at': '2026-12-09T00:00:00Z', 'seconds': 0},
    {'kind': 'interval', 'timezone': 'UTC', 'start_at': '2026-12-09T00:00:00Z', 'seconds': 1.5},
    {'kind': 'once', 'at': '2026-12-09T00:00:00Z'},
    {'kind': [], 'timezone': 'UTC'},
])
def test_time_schema_rejects_unknown_missing_or_invalid_fields(timing):
    with pytest.raises(ValueError):
        validate_timing(timing)


def test_cli_schedule_definition_and_operations_are_explicit(tmp_path):
    path = tmp_path / '每日检查 定义.json'
    definition = {'name': '检查', 'text': '你好', 'scope': {'workspace': str(tmp_path), 'permission_mode': 'user'},
                  'timing': {'kind': 'daily', 'timezone': 'Asia/Shanghai', 'time': '09:30'}, 'enabled': True}
    path.write_text(json.dumps(definition, ensure_ascii=False), encoding='utf-8')
    assert schedule_command('/schedule-create ' + str(path)) == ('schedule_create', definition)
    assert schedule_command('/schedule-update fixture ' + str(path)) == ('schedule_update', {'schedule_id': 'fixture', 'definition': definition})
    assert schedule_command('/schedule-off fixture') == ('schedule_enabled', {'schedule_id': 'fixture', 'enabled': False})
    assert schedule_command('/schedule-cancel fixture occurrence') == ('schedule_cancel', {'schedule_id': 'fixture', 'occurrence_id': 'occurrence'})
    with pytest.raises(ValueError):
        schedule_command('/schedule-create missing.json')


def test_packaged_timezone_data_is_declared_and_available_without_system_database():
    import importlib.resources
    import tomllib
    from pathlib import Path
    from zoneinfo import ZoneInfo
    configuration = tomllib.loads((Path(__file__).parents[1] / 'pyproject.toml').read_text(encoding='utf-8'))
    assert any(item.startswith('tzdata') for item in configuration['project']['dependencies'])
    with importlib.resources.files('tzdata.zoneinfo.Asia').joinpath('Shanghai').open('rb') as stream:
        zone = ZoneInfo.from_file(stream, key='Asia/Shanghai')
    from datetime import datetime
    assert datetime(2026, 12, 9, tzinfo=zone).utcoffset().total_seconds() == 8 * 3600

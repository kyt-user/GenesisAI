"""动画策略：节日历法、门控、权重插值与抽取。"""

import random
from datetime import date, datetime
from pathlib import Path

import pytest

from genesisai.app.pet_policy import Context, Policy, Rule, season

FISH = Path(__file__).resolve().parents[1] / 'src/genesisai/app/assets/pet/fish'


def ctx(month=6, day=15, hour=14, minute=0, **kw):
    return Context(datetime(2025, month, day, hour, minute), **kw)


def test_load_real_assets():
    policy = Policy.load(FISH)
    assert len(policy.rules) == 106
    assert policy.find('女仆屈膝礼仪').pool == 'Greeting'
    assert policy.find('工作状态-垂头叹气冒汗').pool == 'Disabled'


def test_lunar_festivals():
    policy = Policy([])
    assert policy.festival_distance(date(2025, 1, 29), 'SpringFestival') == 0
    assert policy.festival_distance(date(2026, 2, 17), 'SpringFestival') == 0
    assert policy.festival_distance(date(2025, 10, 6), 'MidAutumn') == 0
    assert policy.festival_distance(date(2025, 1, 7), 'Laba') == 0


def test_leap_month_2025_does_not_shift_festivals():
    policy = Policy([])
    assert policy.festival_distance(date(2025, 5, 31), 'DragonBoat') == 0
    assert policy.festival_distance(date(2025, 8, 29), 'Qixi') == 0
    assert policy.festival_distance(date(2025, 1, 29), 'SpringFestival') == 0


def test_fixed_festivals_and_year_wrap():
    policy = Policy([])
    assert policy.festival_distance(date(2025, 12, 25), 'Christmas') == 0
    assert policy.festival_distance(date(2026, 1, 1), 'Christmas') == 7
    assert policy.festival_distance(date(2025, 5, 20), 'ValentineOrMay20') == 0
    assert policy.festival_distance(date(2025, 2, 14), 'ValentineOrMay20') == 0


def test_season():
    assert season(date(2025, 3, 1)) == 'Spring'
    assert season(date(2025, 8, 31)) == 'Summer'
    assert season(date(2025, 11, 30)) == 'Autumn'
    assert season(date(2025, 1, 1)) == 'Winter'


def test_disabled_and_night_gates():
    policy = Policy([])
    disabled = Rule(id='x', file='x.webm', pool='Disabled', weight=500)
    assert policy.weight(disabled, ctx()) == 0
    night = Rule(id='n', file='n.webm', night_only=True, weight=100)
    assert policy.weight(night, ctx(hour=14)) == 0
    assert policy.weight(night, ctx(hour=23)) == 100
    assert policy.weight(night, ctx(hour=7)) == 100


def test_season_and_morning_overrides():
    policy = Policy([])
    rule = Rule(id='s', file='s.webm', weight=100, summer_weight=300, morning_weight=50)
    assert policy.weight(rule, ctx(month=7, hour=14)) == 300
    assert policy.weight(rule, ctx(month=7, hour=9)) == 50
    assert policy.weight(rule, ctx(month=1, hour=14)) == 100
    gated = Rule(id='g', file='g.webm', season_only='Winter', weight=100)
    assert policy.weight(gated, ctx(month=7)) == 0
    assert policy.weight(gated, ctx(month=1)) == 100


def test_move_kind_gate():
    policy = Policy([])
    rule = Rule(id='m', file='m.webm', move_kind='Run', hour_parity=0, weight=100)
    assert policy.weight(rule, ctx(hour=14, minute=30)) == 100
    assert policy.weight(rule, ctx(hour=15, minute=30)) == 0
    assert policy.weight(rule, ctx(hour=14, minute=4)) == 0
    assert policy.weight(rule, ctx(hour=14, minute=55)) == 0


def test_festival_triangle():
    policy = Policy([])
    rule = Rule(id='f', file='f.webm', weight=0, festival='MidAutumn',
                radius_days=7, festival_mode='Triangle', festival_weight=1000)
    assert policy.weight(rule, ctx(month=10, day=6)) == 1000
    assert policy.weight(rule, ctx(month=10, day=13)) == 0
    assert policy.weight(rule, ctx(month=10, day=9, hour=12)) == pytest.approx(1000 * (1 - 3 / 7))


def test_festival_window_blocks_meal_boost():
    policy = Policy([])
    rule = Rule(id='f', file='f.webm', weight=10, festival='MidAutumn', radius_days=7,
                festival_weight=500, meal='Any', meal_boost=100)
    inside = ctx(month=10, day=6, hour=12)
    assert policy.weight(rule, inside) == 600
    outside = ctx(month=10, day=20, hour=12)
    assert policy.weight(rule, outside) == 10


def test_meal_wrap_around_midnight():
    policy = Policy([])
    rule = Rule(id='b', file='b.webm', weight=10, meal='Breakfast', meal_boost=90)
    assert policy.weight(rule, ctx(hour=23, minute=30, breakfast_hour=0)) == 100
    assert policy.weight(rule, ctx(hour=12, breakfast_hour=0)) == 10


def test_work_override():
    policy = Policy([])
    rule = Rule(id='w', file='w.webm', weight=100, work_kind='Coding', work_weight=900)
    assert policy.weight(rule, ctx(work_recognition_enabled=True, is_coding=True)) == 900
    assert policy.weight(rule, ctx(work_recognition_enabled=True, is_coding=False)) == 100
    assert policy.weight(rule, ctx(is_coding=True)) == 100


def test_choose_weighted_and_empty_pool():
    rules = [Rule(id='a', file='a.webm', pool='Idle', weight=1),
             Rule(id='b', file='b.webm', pool='Idle', weight=3)]
    policy = Policy(rules)
    rng = random.Random(42)
    picks = [policy.choose('Idle', ctx(), rng).id for _ in range(4000)]
    assert 0.6 < picks.count('b') / len(picks) < 0.9
    with pytest.raises(ValueError):
        policy.choose('Click', ctx(), rng)


def test_find_disabled_rule_still_playable():
    policy = Policy.load(FISH)
    rule = policy.find('工作状态-垂头叹气冒汗')
    assert policy.weight(rule, ctx()) == 0
    assert rule.file == '工作状态-垂头叹气冒汗.webm'
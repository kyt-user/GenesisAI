"""动画选择策略：权重、季节、饭点、节日门控，移植自 CompanionAnimationPolicy.cs。"""

import json
import math
import random
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

from lunardate import LunarDate


@dataclass
class Rule:
    id: str
    file: str
    pool: str = 'Event'
    weight: float = 100
    night_only: bool = False
    season_only: str | None = None
    summer_weight: float | None = None
    winter_weight: float | None = None
    morning_weight: float | None = None
    meal: str | None = None
    meal_boost: float = 0
    festival: str | None = None
    radius_days: int = 0
    festival_mode: str | None = None
    festival_weight: float = 0
    work_kind: str | None = None
    work_weight: float = 0
    move_kind: str | None = None
    hour_parity: int = 0


@dataclass
class Context:
    local_time: datetime
    work_recognition_enabled: bool = False
    is_working: bool = False
    is_coding: bool = False
    breakfast_hour: int = 8
    lunch_hour: int = 12
    dinner_hour: int = 18


_FIELDS = {
    'Id': 'id', 'File': 'file', 'Pool': 'pool', 'Weight': 'weight',
    'NightOnly': 'night_only', 'SeasonOnly': 'season_only',
    'SummerWeight': 'summer_weight', 'WinterWeight': 'winter_weight',
    'MorningWeight': 'morning_weight', 'Meal': 'meal', 'MealBoost': 'meal_boost',
    'Festival': 'festival', 'RadiusDays': 'radius_days', 'FestivalMode': 'festival_mode',
    'FestivalWeight': 'festival_weight', 'WorkKind': 'work_kind', 'WorkWeight': 'work_weight',
    'MoveKind': 'move_kind', 'HourParity': 'hour_parity',
}

_LUNAR_FESTIVALS = {
    'SpringFestival': (1, 1), 'Lantern': (1, 15), 'DragonBoat': (5, 5),
    'Qixi': (7, 7), 'MidAutumn': (8, 15), 'Laba': (12, 8),
}


def season(day: date) -> str:
    if 3 <= day.month <= 5:
        return 'Spring'
    if 6 <= day.month <= 8:
        return 'Summer'
    if 9 <= day.month <= 11:
        return 'Autumn'
    return 'Winter'


def _near_hour(time: datetime, hour: int) -> bool:
    minutes = abs(time.hour * 60 + time.minute - hour * 60)
    return min(minutes, 1440 - minutes) <= 60


def _at_meal(rule: Rule, ctx: Context) -> bool:
    if rule.meal == 'Breakfast':
        return _near_hour(ctx.local_time, ctx.breakfast_hour)
    if rule.meal == 'Lunch':
        return _near_hour(ctx.local_time, ctx.lunch_hour)
    if rule.meal == 'Dinner':
        return _near_hour(ctx.local_time, ctx.dinner_hour)
    if rule.meal == 'Any':
        return any(_near_hour(ctx.local_time, h)
                   for h in (ctx.breakfast_hour, ctx.lunch_hour, ctx.dinner_hour))
    return False


class Policy:
    def __init__(self, rules: list[Rule]):
        self.rules = rules
        self._calendars: dict[int, dict[str, list[date]]] = {}

    @classmethod
    def load(cls, directory: str | Path) -> 'Policy':
        directory = Path(directory)
        entries = json.loads((directory / 'animations.json').read_text(encoding='utf-8'))
        rules = [Rule(**{py: entry[cs] for cs, py in _FIELDS.items() if cs in entry})
                 for entry in entries]
        if len(rules) != 106 or len({r.id for r in rules}) != len(rules):
            raise ValueError('动画规则不完整或有重复')
        for rule in rules:
            if Path(rule.file).name != rule.file or not (directory / rule.file).exists():
                raise FileNotFoundError(f'动画素材缺失：{rule.file}')
        return cls(rules)

    def find(self, rule_id: str) -> Rule:
        return next(r for r in self.rules if r.id == rule_id)

    def weight(self, rule: Rule, ctx: Context) -> float:
        time = ctx.local_time
        if (rule.pool == 'Disabled'
                or rule.night_only and 8 <= time.hour < 23
                or rule.season_only is not None and rule.season_only != season(time)
                or rule.move_kind is not None
                and (time.minute < 5 or time.minute >= 55 or time.hour % 2 != rule.hour_parity)):
            return 0
        weight = rule.weight
        if season(time) == 'Summer' and rule.summer_weight is not None:
            weight = rule.summer_weight
        if season(time) == 'Winter' and rule.winter_weight is not None:
            weight = rule.winter_weight
        if 8 <= time.hour < 11 and rule.morning_weight is not None:
            weight = rule.morning_weight
        meal_eligible = True
        if rule.festival is not None:
            distance = self.festival_distance(time.date(), rule.festival)
            if rule.festival_mode == 'Triangle':
                weight += (rule.festival_weight - weight) * max(0, 1 - distance / rule.radius_days)
            else:
                meal_eligible = distance <= rule.radius_days
                if meal_eligible:
                    weight = rule.festival_weight
        if meal_eligible and _at_meal(rule, ctx):
            weight += rule.meal_boost
        if ctx.work_recognition_enabled and (
                rule.work_kind == 'Working' and ctx.is_working
                or rule.work_kind == 'Coding' and ctx.is_coding):
            weight = rule.work_weight
        return max(0, weight)

    def choose(self, pool: str, ctx: Context, rng: random.Random) -> Rule:
        weighted = [(r, self.weight(r, ctx)) for r in self.rules if r.pool == pool]
        weighted = [(r, w) for r, w in weighted if w > 0]
        if not weighted:
            raise ValueError(f'动画池为空：{pool}')
        point = rng.random() * sum(w for _, w in weighted)
        for rule, weight in weighted:
            point -= weight
            if point < 0:
                return rule
        return weighted[-1][0]

    def festival_distance(self, day: date, festival: str) -> float:
        dates = []
        for year in range(max(1, day.year - 1), min(9999, day.year + 1) + 1):
            dates.extend(self._calendar(year).get(festival, []))
        return min((abs((day - d).days) for d in dates), default=math.inf)

    def _calendar(self, year: int) -> dict[str, list[date]]:
        if year in self._calendars:
            return self._calendars[year]
        result: dict[str, list[date]] = {}

        def add(name: str, day: date) -> None:
            result.setdefault(name, []).append(day)

        add('Christmas', date(year, 12, 25))
        add('Halloween', date(year, 10, 31))
        add('ValentineOrMay20', date(year, 2, 14))
        add('ValentineOrMay20', date(year, 5, 20))
        # 只构造非闰月，等价于 C# 扫描时「跳过闰月、闰月之后月份减一」。
        for name, (month, day) in _LUNAR_FESTIVALS.items():
            try:
                add(name, LunarDate(year, month, day, False).to_solar_date())
            except ValueError:
                pass
        if len(self._calendars) > 9:
            self._calendars.clear()
        self._calendars[year] = result
        return result
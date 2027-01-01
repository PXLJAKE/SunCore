# SPDX-License-Identifier: Apache-2.0
"""Feed in instead of charging (ADR-0031): when the plan keeps the battery from charging."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import datetime

import pytest

from suncore.core.config import BatteryTarget, GoalsConfig
from suncore.core.control import PlanInterval
from suncore.planner import reasons as rk
from suncore.planner.run import run
from suncore.sim.planner_scenarios import TZ, Situation, situation_inputs

MORNING = datetime(2027, 6, 14, 8, tzinfo=TZ)


def _sunny(**changes: object) -> Situation:
    """A clear June day: 10 kWp fill a 10 kWh battery several times over."""
    base = Situation(
        now=MORNING,
        kwp=10.0,
        p10_share=0.9,
        soc_pct=40.0,
        import_price=lambda _at: 0.34,
        export_price=lambda _at: 0.08,
    )
    return replace(base, **changes)  # type: ignore[arg-type]


def _noon_is_worthless(at: datetime) -> float:
    return 0.01 if 11 <= at.astimezone(TZ).hour < 15 else 0.08


def _held(s: Situation) -> list[PlanInterval]:
    """Intervals of the first day in which the battery is kept from charging."""
    plan = run(situation_inputs(s)).plan
    return [
        i
        for i in plan.intervals
        if i.battery is not None and i.battery.charge_lock and i.start.date() == s.now.date()
    ]


def _keys(intervals: list[PlanInterval]) -> set[str]:
    return {r.key for i in intervals for r in i.reasons if r.key.startswith("planner.battery.feed")}


def test_a_fixed_export_price_never_holds_the_battery_back() -> None:
    assert _held(_sunny()) == []


def test_the_morning_is_sold_when_noon_is_worth_less() -> None:
    held = _held(_sunny(export_price=_noon_is_worthless))
    assert len(held) >= 2
    assert all(i.start.astimezone(TZ).hour < 11 for i in held)
    assert _keys(held) == {rk.FEED_IN_PRICE}


def test_the_battery_keeps_room_for_the_sun_above_the_export_limit() -> None:
    held = _held(_sunny(export_limit_w=5000.0))
    assert held
    assert _keys(held) == {rk.FEED_IN_LIMIT}


def test_a_dear_export_is_sold_without_charging_later() -> None:
    s = _sunny(import_price=lambda at: 0.101 if at.minute else 0.10, export_price=lambda _at: 0.30)
    assert _keys(_held(s)) == {rk.FEED_IN_VALUE}


@pytest.mark.parametrize(
    "changes",
    [
        {"p10_share": 0.1},  # the cautious forecast does not fill the battery any more
        {"soc_pct": 10.0, "capacity_wh": 60_000.0},  # not enough sun for both
        {"export_price": lambda at: _noon_is_worthless(at) and 0.08 - 0.002 * (at.hour >= 11)},
        {"goals": GoalsConfig(battery_target=BatteryTarget(soc_pct=90, time="17:00"))},
    ],
    ids=["uncertain sun", "big battery", "gain too small", "target of the user"],
)
def test_without_a_sure_gain_the_battery_just_charges(
    changes: dict[str, Callable[[datetime], float]],
) -> None:
    assert _held(_sunny(**{"export_price": _noon_is_worthless, **changes})) == []


def test_every_hold_lasts_half_an_hour_at_least() -> None:
    held = _held(_sunny(export_price=lambda at: 0.08 if at.minute == 30 else 0.02))
    assert held == []

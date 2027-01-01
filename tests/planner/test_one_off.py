# SPDX-License-Identifier: Apache-2.0
"""One-off goals: full by a time, keep the energy, charge from the grid for it (ADR-0029)."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta

import pytest
from hypothesis import given
from hypothesis import strategies as st
from pydantic import ValidationError

from suncore.core.battery import GridChargePolicy
from suncore.core.config import (
    BatteryTarget,
    GoalsConfig,
    OneOffGoal,
    effective_grid_charge_policy,
)
from suncore.core.tariff import WeeklySchedule
from suncore.planner import reasons as rk
from suncore.planner.heuristic import heuristic_schedule
from suncore.planner.inputs import PlannerInputs
from suncore.planner.model import violations
from suncore.planner.run import run
from suncore.sim.planner_scenarios import (
    TZ,
    WINTER,
    Situation,
    battery_settings,
    situation_inputs,
)

NOW = datetime(WINTER.year, WINTER.month, WINTER.day, 20, tzinfo=TZ)
AT = NOW + timedelta(hours=12)
END = AT + timedelta(hours=4)
GOAL = OneOffGoal(soc_pct=100, at=AT, hold_until=END, allow_grid=True)


def flat(_at: datetime) -> float:
    return 0.3441


def house(goal: OneOffGoal | None, **changes: object) -> Situation:
    base = Situation(
        now=NOW,
        summer=False,
        day_factors=(0.1, 0.1, 0.1),
        load_base_w=600.0,
        capacity_wh=20_000.0,
        max_power_w=5_000.0,
        soc_pct=40.0,
        import_price=flat,
        goals=GoalsConfig(one_off=goal),
    )
    return replace(base, **changes)  # type: ignore[arg-type]


def _soc(inputs: PlannerInputs, soc_wh: tuple[float, ...], begin: datetime, end: datetime) -> float:
    """Lowest planned charge (%) at the slot ends in ``[begin, end]``."""
    assert inputs.battery is not None
    low = min(
        wh for wh, s in zip(soc_wh, inputs.starts, strict=True) if begin <= s + inputs.step <= end
    )
    return inputs.battery.model.wh_to_soc(low)


@pytest.mark.parametrize("with_prices", [True, False])
def test_a_power_cut_goal_fills_the_battery_and_keeps_it(with_prices: bool) -> None:
    inputs = situation_inputs(house(GOAL, with_prices=with_prices))
    result = run(inputs)
    assert violations(inputs, result.schedule) == []
    assert _soc(inputs, result.schedule.soc_wh, AT, END) >= 99.0
    charged = [
        s for s, w in zip(inputs.starts, result.schedule.grid_charge_w, strict=True) if w > 1
    ]
    assert charged
    assert max(charged) < AT
    later = next(i for i in result.plan.intervals if i.start == AT + timedelta(hours=1))
    assert later.battery is not None
    assert later.battery.discharge_lock
    assert rk.ONE_OFF_HOLD in {r.key for r in later.reasons}
    after = next(i for i in result.plan.intervals if i.start == END + timedelta(minutes=30))
    assert after.battery is not None
    assert not after.battery.discharge_lock


def test_inside_the_hold_the_charge_there_is_stays() -> None:
    inputs = situation_inputs(house(GOAL, now=AT + timedelta(hours=1), soc_pct=70.0))
    result = run(inputs)
    assert _soc(inputs, result.schedule.soc_wh, AT, END) >= 69.9
    assert max(result.schedule.grid_charge_w) < 1


def test_without_the_permission_the_grid_stays_out_and_the_plan_says_why() -> None:
    inputs = situation_inputs(house(GOAL.model_copy(update={"allow_grid": False})))
    result = run(inputs)
    assert max(inputs.grid_charge_w) == 0
    shown = {r.key: r.args for i in result.plan.intervals for r in i.reasons}
    assert shown[rk.SHORTFALL_CAUSE] == {"cause": "grid_off"}


def test_the_heuristic_keeps_the_energy_too() -> None:
    inputs = situation_inputs(house(GOAL))
    assert _soc(inputs, heuristic_schedule(inputs).soc_wh, AT, END) >= 97.0


def test_it_ends_by_itself_and_stands_in_for_the_daily_target_on_its_day() -> None:
    daily = BatteryTarget(soc_pct=60, time="10:00")
    goals = GoalsConfig(battery_target=daily, one_off=OneOffGoal(soc_pct=90, at=AT))
    both = situation_inputs(house(None, goals=goals))
    assert [(g.kind, g.soc_pct) for g in both.goals if g.kind in ("user_target", "one_off")] == [
        ("one_off", 90.0),
        ("user_target", 60.0),
    ]
    over = situation_inputs(house(None, goals=goals, now=AT + timedelta(minutes=1)))
    assert {g.kind for g in over.goals} & {"user_target", "one_off"} == {"user_target"}


def test_the_grant_is_bounded_and_keeps_the_stored_policy() -> None:
    s = house(GOAL, grid_charge=GridChargePolicy(enabled=True, max_price=0.2))
    policy = effective_grid_charge_policy(s.goals, battery_settings(s))
    for moment, price, allowed in (
        (AT - timedelta(hours=25), 0.34, False),
        (AT - timedelta(hours=25), 0.19, True),
        (AT - timedelta(hours=1), None, True),
        (AT, 0.34, False),
        (AT, None, False),
    ):
        assert policy.allows(moment, price, TZ) is allowed
    off = effective_grid_charge_policy(
        GoalsConfig(one_off=GOAL.model_copy(update={"allow_grid": False})), battery_settings(s)
    )
    assert type(off) is GridChargePolicy


@given(
    minutes=st.integers(-3 * 24 * 60, 3 * 24 * 60),
    price=st.one_of(st.none(), st.floats(-1, 2)),
    policy=st.sampled_from(
        [
            GridChargePolicy(),
            GridChargePolicy(enabled=True, max_price=0.2),
            GridChargePolicy(enabled=True, economic=True),
            GridChargePolicy(enabled=True, schedule=WeeklySchedule.daily("22:00", "05:00")),
        ]
    ),
)
def test_outside_its_window_the_grant_changes_nothing(
    minutes: int, price: float | None, policy: GridChargePolicy
) -> None:
    battery = battery_settings(house(GOAL, grid_charge=policy))
    standing = effective_grid_charge_policy(GoalsConfig(), battery)
    effective = effective_grid_charge_policy(GoalsConfig(one_off=GOAL), battery)
    moment = AT + timedelta(minutes=minutes)
    inside = AT - timedelta(hours=24) <= moment < AT
    assert effective.granted(moment) is inside
    assert effective.allows(moment, price, TZ) is (inside or standing.allows(moment, price, TZ))


def test_ending_the_goal_lifts_the_lock_with_the_next_plan() -> None:
    held = house(GOAL, now=AT + timedelta(hours=1), soc_pct=90.0)
    first = run(situation_inputs(held)).plan
    assert first.intervals[0].battery is not None
    assert first.intervals[0].battery.discharge_lock
    ended = replace(situation_inputs(replace(held, goals=GoalsConfig())), previous=first)
    after = run(ended).plan.intervals[0].battery
    assert after is not None
    assert not after.discharge_lock


@pytest.mark.parametrize("hold", [AT, AT - timedelta(hours=1), AT + timedelta(days=8)])
def test_the_end_must_follow_the_goal(hold: datetime) -> None:
    with pytest.raises(ValidationError):
        OneOffGoal(soc_pct=100, at=AT, hold_until=hold)

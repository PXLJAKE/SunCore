# SPDX-License-Identifier: Apache-2.0
"""Few changes of discharge lock and grid charging (ADR-0025): the trial of December 2026."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import datetime, timedelta
from itertools import pairwise

import pytest

from suncore.core.battery import GridChargePolicy
from suncore.planner.blocks import charge_blocks
from suncore.planner.calm import GAP_SLOTS, _simulate, carry_locks, held_slots
from suncore.planner.inputs import PlannerInputs
from suncore.planner.model import economics, objective, violations
from suncore.planner.run import PlannerRun, _charge_band, run
from suncore.sim.planner_flex import flex_situation
from suncore.sim.planner_scenarios import TZ, WINTER, Situation, situation_inputs

AUTO = GridChargePolicy(enabled=True, economic=True)
NOON = datetime(WINTER.year, WINTER.month, WINTER.day, 12, tzinfo=TZ)


def _hour(at: datetime) -> float:
    local = at.astimezone(TZ)
    return local.hour + local.minute / 60


def near_ties(at: datetime) -> float:
    """25 December at the maintainer's: 35 to 37 ct from noon to midnight, 30 ct at night."""
    hour = _hour(at)
    jitter = 0.003 if at.minute in (15, 45) else 0.0
    return (0.30 if hour < 7 else 0.355 if hour < 16 else 0.36) + jitter


def _situation(price: Callable[[datetime], float], **changes: object) -> Situation:
    base = Situation(
        now=NOON,
        summer=False,
        day_factors=(0.1, 0.1, 0.1),
        load_base_w=900.0,
        capacity_wh=20_000.0,
        max_power_w=8_000.0,
        soc_pct=60.0,
        import_price=price,
    )
    return replace(base, **changes)  # type: ignore[arg-type]


def _locks(result: PlannerRun) -> list[bool]:
    return [i.battery is not None and i.battery.discharge_lock for i in result.plan.intervals]


def _changes(flags: list[bool]) -> int:
    return sum(a != b for a, b in pairwise(flags))


def test_nearly_equal_prices_do_not_scatter_the_lock() -> None:
    inputs = situation_inputs(_situation(near_ties))
    result = run(inputs)
    assert violations(inputs, result.schedule) == []
    assert _changes(_locks(result)) <= 6
    assert result.solver is not None
    assert result.solver.objective is not None
    assert objective(inputs, result.schedule) - result.solver.objective < 0.10


def test_replans_through_the_afternoon_keep_the_state() -> None:
    """A run every five minutes with a load forecast that wobbles by 10 %."""
    states: list[bool] = []
    previous = None
    soc = 60.0
    for step in range(36):
        now = NOON + timedelta(minutes=5 * step, seconds=20)
        wobble = 1.0 + 0.1 * (-1) ** step
        s = _situation(near_ties, now=now, soc_pct=soc, load_base_w=900.0 * wobble)
        result = run(replace(situation_inputs(s), previous=previous))
        previous = result.plan
        states.append(_locks(result)[0])
        if not states[-1]:
            soc -= 900 / 12 / 200
    assert _changes(states) <= 2


def test_a_clear_gain_still_switches_at_once() -> None:
    calm_plan = run(situation_inputs(_situation(near_ties))).plan
    spike = situation_inputs(_situation(lambda at: 0.90 if _hour(at) >= 18 else 0.30, soc_pct=40.0))
    result = run(replace(spike, previous=calm_plan))
    assert _locks(result)[0]


@pytest.mark.parametrize(("gap", "kept"), [(GAP_SLOTS, True), (GAP_SLOTS + 1, False)])
def test_a_short_gap_without_deficit_does_not_lift_the_lock(gap: int, kept: bool) -> None:
    inputs = situation_inputs(_situation(near_ties))
    deficit = [500.0] + [0.0] * gap + [500.0] * (inputs.n - gap - 1)
    econ = replace(economics(inputs), deficit_w=tuple(deficit))
    locks = [True] + [False] * gap + [True] * (inputs.n - gap - 1)
    assert all(carry_locks(inputs, econ, locks)) is kept
    # A slot in which the battery serves the house is no gap.
    served = replace(econ, deficit_w=(500.0,) * inputs.n)
    assert carry_locks(inputs, served, locks) == locks


def _night(at: datetime) -> float:
    return 0.19 if _hour(at) < 7 else 0.35


def _charging(soc: float, hour: int, minute: int = 0) -> tuple[PlannerInputs, PlannerRun]:
    now = NOON.replace(hour=hour, minute=minute)
    inputs = situation_inputs(
        _situation(_night, now=now, soc_pct=soc, grid_charge=AUTO, max_power_w=4_000.0)
    )
    return inputs, run(inputs)


def test_the_charging_power_does_not_follow_the_forecast() -> None:
    """Trial, 27 December 02:00: the plan lowered 4200 W to 112 W and the gate ended the charge."""
    inputs, result = _charging(30.0, 1)
    begin, end = charge_blocks(result.schedule)[0]
    for t in range(begin, end + 1):
        band = result.plan.intervals[t].battery
        assert band is not None
        assert band.grid_charge_max_w == pytest.approx(inputs.grid_charge_w[t], abs=0.1)


def test_a_charge_may_finish_in_the_quarter_hour_after_its_block() -> None:
    """The next plan comes 20 s after the quarter hour; the charge must not stop in between."""
    inputs, result = _charging(30.0, 1)
    battery = inputs.battery
    assert battery is not None
    idle = (0.0,) * inputs.n
    short = replace(result.schedule, grid_charge_w=(1_000.0, *idle[1:]))
    bands = [_charge_band(inputs, battery, short, t) for t in range(4)]
    assert bands[0][0] == pytest.approx(4_000)
    assert bands[1] == bands[0]
    assert bands[2] == bands[3] == (None, None)
    # Later blocks keep their end: a newer plan is there long before.
    later = replace(result.schedule, grid_charge_w=(0.0, 0.0, 0.0, 1_000.0, *idle[4:]))
    assert _charge_band(inputs, battery, later, 4) == (None, None)
    # Where charging is not allowed, nothing is added.
    dear = replace(inputs, grid_charge_w=(4_000.0, *idle[1:]))
    assert _charge_band(dear, battery, short, 1) == (None, None)


def test_a_percent_below_full_is_not_worth_a_start() -> None:
    _, result = _charging(98.5, 3)
    assert not any(result.schedule.grid_charge_w[:16])


@pytest.mark.parametrize("fuse", [11_000.0, 13_800.0, 17_000.0])
def test_the_charging_power_leaves_room_for_the_car(fuse: float) -> None:
    """Band plus everything else the plan puts on the grid stays within the import limit."""
    base = flex_situation("ev_arrives_late")
    assert base.grid_limits is not None
    inputs = situation_inputs(
        replace(
            base,
            grid_charge=AUTO,
            soc_pct=15.0,
            grid_limits=replace(base.grid_limits, fuse_limit_w=fuse),
        )
    )
    result = run(inputs)
    seen = 0
    for t, interval in enumerate(result.plan.intervals):
        band, limit = interval.battery, inputs.import_limit_at(t)
        assert band is not None
        assert limit is not None
        if band.grid_charge_max_w is None:
            continue
        other = result.schedule.grid_load_w[t] + result.schedule.flex_grid_w(t)
        seen += result.schedule.flex_grid_w(t) > 1
        assert band.grid_charge_max_w + other <= limit + 1
    assert seen, "the car and the battery charge together at least once"


def test_a_battery_held_longer_does_not_export_at_a_negative_price() -> None:
    """Held through the morning it is full earlier; the PV left over is curtailed, as the solver
    would, and never exported while the export costs money."""
    inputs = situation_inputs(
        _situation(
            near_ties,
            kwp=12.0,
            day_factors=(1.0, 1.0, 1.0),
            soc_pct=100.0,
            export_price=lambda _at: -0.05,
        )
    )
    econ = economics(inputs)
    schedule = run(inputs).schedule
    held = [None if state is None else True for state in held_slots(inputs, econ, schedule)]
    longer = _simulate(inputs, econ, schedule, held)
    assert sum(schedule.pv_charge_w) > sum(longer.pv_charge_w)  # there is PV left over
    assert max(longer.export_w) <= 1.0
    assert sum(longer.curtail_w) > sum(schedule.curtail_w)
    assert violations(inputs, longer, econ) == []

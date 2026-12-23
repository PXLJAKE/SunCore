# SPDX-License-Identifier: Apache-2.0
"""What the quick profiles of step 8 (``frontend/src/lib/wizard/profiles.ts``) make the plan do."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime

import pytest

from suncore.core.battery import BatteryStrategy, GridChargePolicy
from suncore.planner.model import Schedule
from suncore.planner.run import run
from suncore.sim.planner_scenarios import SUMMER, TZ, WINTER, Situation, situation_inputs

SELF_WEIGHT = 0.5
COST_WEIGHT = 0.01
AUTO = GridChargePolicy(enabled=True, economic=True)
OFF = GridChargePolicy()


def _night_price(at: datetime) -> float:
    hour = at.astimezone(TZ).hour
    return 0.19 if hour < 7 else 0.35 if 16 <= hour < 23 else 0.29


def _run(
    policy: GridChargePolicy,
    weight: float,
    *,
    feed_in: float = 0.08,
    summer: bool = True,
    fixed: bool = False,
    strategy: BatteryStrategy = BatteryStrategy.SELF_CONSUMPTION,
) -> Schedule:
    day = SUMMER if summer else WINTER
    inputs = situation_inputs(
        Situation(
            now=datetime(day.year, day.month, day.day, 6, tzinfo=TZ),
            summer=summer,
            day_factors=(0.5, 0.5, 0.5),
            load_base_w=500.0,
            capacity_wh=10_000.0,
            max_power_w=5_000.0,
            soc_pct=40.0,
            import_price=(lambda _at: 0.3441) if fixed else _night_price,
            export_price=lambda _at: feed_in,
            grid_charge=policy,
            strategy=strategy,
        )
    )
    weights = replace(inputs.weights, autarky_per_kwh=weight)
    return run(replace(inputs, weights=weights)).schedule


@pytest.mark.parametrize("fixed", [True, False])
def test_economical_feeds_in_where_that_pays_more_and_self_consumption_stores(fixed: bool) -> None:
    economic = _run(AUTO, COST_WEIGHT, feed_in=0.40, fixed=fixed)
    own = _run(OFF, SELF_WEIGHT, feed_in=0.40, fixed=fixed)
    assert sum(economic.export_w) > 1.1 * sum(own.export_w)
    assert sum(own.pv_charge_w) > 2 * sum(economic.pv_charge_w)
    assert sum(own.grid_load_w) < 0.1 * sum(economic.grid_load_w)


def test_both_are_the_same_on_a_fixed_price_with_a_low_feed_in_tariff() -> None:
    economic = _run(AUTO, COST_WEIGHT, fixed=True)
    own = _run(OFF, SELF_WEIGHT, fixed=True)
    assert economic.battery_load_w == pytest.approx(own.battery_load_w, abs=1.0)
    assert economic.export_w == pytest.approx(own.export_w, abs=1.0)


def test_only_self_consumption_never_buys_for_the_battery() -> None:
    assert any(_run(AUTO, COST_WEIGHT, summer=False).grid_charge_w)
    assert any(
        _run(AUTO, COST_WEIGHT, summer=False, strategy=BatteryStrategy.PREFER_FULL).grid_charge_w
    )
    assert not any(_run(OFF, SELF_WEIGHT, summer=False).grid_charge_w)

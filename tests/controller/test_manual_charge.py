# SPDX-License-Identifier: Apache-2.0
"""The user's manual charge as controller intents (ADR-0024)."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest

from suncore.controller.battery import BatteryIntents
from suncore.controller.grid import GridInputs
from suncore.core.battery import BatteryAction, BatteryCapability, ManualCharge, PhaseGuard
from suncore.core.control import Plan
from suncore.core.decisions import DecisionKind, Origin, ReleaseAction
from suncore.core.grid import Para14aStatus
from tests.controller.test_battery_intents import CAPS, T0, decide, inputs, keys, plan

HANDOVER = CAPS | {BatteryCapability.MAX_SOC}


def wish(**kw: Any) -> ManualCharge:
    values: dict[str, Any] = {
        "power_w": 3000,
        "target_soc_pct": 60,
        "until": T0 + timedelta(hours=2),
        "requested_at": T0,
    }
    return ManualCharge(**{**values, **kw})


def grid(limit: float | None = 10_000, status: Para14aStatus = Para14aStatus.INACTIVE) -> Any:
    base = GridInputs(import_limit_w=limit)
    para = type(base.para14a)(status=status)
    return GridInputs(import_limit_w=limit, para14a=para)


def step(p: BatteryIntents, at: Any = T0, *, the_plan: Plan | None = None, **kw: Any) -> Any:
    g = kw.pop("grid", grid())
    deficit = kw.pop("deficit_w", 500)
    values: dict[str, Any] = {"manual": wish(), "capabilities": HANDOVER, **kw}
    return p.step(at, the_plan or Plan.default(), inputs(**values), 30, grid=g, deficit_w=deficit)


def test_power_and_target_go_out_as_the_users_intent_without_a_plan() -> None:
    intent = step(BatteryIntents())
    assert intent.action == BatteryAction(grid_charge_w=3000, max_soc_pct=60)
    assert intent.origin is Origin.USER
    assert intent.reasons[0].key == "controller.battery.manual_charge"
    without = step(BatteryIntents(), capabilities=CAPS)
    assert without.action == BatteryAction(grid_charge_w=3000)


def test_the_wish_wins_over_the_plan() -> None:
    lock = plan(discharge_lock=True)
    assert step(BatteryIntents(), the_plan=lock).action.grid_charge_w == 3000


def test_less_power_when_the_house_connection_is_busy() -> None:
    p = BatteryIntents()
    intent = step(p, grid=grid(4000), deficit_w=1500)
    assert intent.action.grid_charge_w == 2000  # 4000 - 1500 - 500 margin
    assert "controller.battery.manual_limited" in keys(p)
    full = BatteryIntents()
    assert step(full, grid=grid(2000), deficit_w=1500) is None
    assert keys(full) == ["controller.battery.manual_no_room"]
    phase = step(BatteryIntents(), phases=PhaseGuard(10, (6, 1, 1)), battery_w=0)
    assert phase.action.grid_charge_w == pytest.approx(2200)  # 4 A x 690 V - 500 W


def test_the_charge_ends_with_a_release() -> None:
    p = BatteryIntents()
    first = step(p)
    p.report(decide(first, DecisionKind.ACCEPTED))
    later = T0 + timedelta(minutes=5)
    held = BatteryAction(grid_charge_w=3000, max_soc_pct=60)
    assert step(p, later, held=held, under_control=True) is None
    end = step(p, later, held=held, under_control=True, manual=None)
    assert isinstance(end.action, ReleaseAction)


def test_no_manual_charge_under_14a() -> None:
    p = BatteryIntents()
    assert step(p, grid=grid(status=Para14aStatus.ACTIVE)) is None
    assert "controller.grid.battery_no_grid_charge" in keys(p)


def test_a_planned_charge_hands_over_the_plans_ceiling() -> None:
    band = plan(grid_charge_max_w=3000, max_soc_pct=70)
    intent = step(BatteryIntents(), the_plan=band, manual=None)
    assert intent.action == BatteryAction(grid_charge_w=3000, max_soc_pct=70)
    assert intent.origin is Origin.CONTROLLER


@pytest.mark.parametrize(("target", "handed_over"), [(55, 55), (90, 70), (None, 70)])
def test_the_plans_charge_target_is_handed_over_but_never_above_the_ceiling(
    target: float | None, handed_over: float
) -> None:
    band = plan(grid_charge_max_w=3000, max_soc_pct=70, grid_charge_target_soc_pct=target)
    intent = step(BatteryIntents(), the_plan=band, manual=None)
    assert intent.action.max_soc_pct == handed_over

# SPDX-License-Identifier: Apache-2.0
"""Letting go of the battery with the real integration driver (ADR-0024): what the user changed
stays, what SunCore wrote goes, and every release ends."""

from __future__ import annotations

from typing import Any

import pytest

from suncore.core.battery import BATTERY_ASSET_ID, BatteryAction, GridChargePolicy
from suncore.core.control import ControlSettings, GateInputs
from suncore.core.decisions import Decision, DecisionKind, OperatingMode, Reason
from suncore.safety.battery import BatteryGateConfig, BatteryWatch
from suncore.safety.gate import SafetyGate
from suncore.safety.modes import StaticModes
from suncore.safety.runtime import MemoryRuntimeStore
from tests.devices.battery.test_grid_charge_drivers import (
    BLOCK,
    MODEL,
    RATE,
    START,
    TARGET,
    calls,
    integration,
)
from tests.devices.drivers.fakes import Call, FakeHA
from tests.safety.helpers import FakeClock, flows, make_intent
from tests.safety.test_battery_gate import plan

LOCK = BatteryAction(max_discharge_w=0)
CHARGE = BatteryAction(grid_charge_w=3000, max_soc_pct=60)


class Rig:
    def __init__(self, *, verified: bool = True) -> None:
        self.ha = FakeHA()
        self.clock = FakeClock()
        self.decisions: list[Decision] = []

        async def sink(decision: Decision) -> None:
            self.decisions.append(decision)

        self.gate = SafetyGate(
            clock=self.clock,
            sink=sink,
            actuators={BATTERY_ASSET_ID: integration(self.ha)},
            modes=StaticModes(OperatingMode.AUTOMATIC, battery=OperatingMode.AUTOMATIC),
            inputs=lambda: GateInputs(
                flows=flows(grid_w=600, battery_w=0, soc_pct=40),
                import_limit_w=20_000,
                ts=self.clock.now,
            ),
            store=MemoryRuntimeStore(),
            settings=ControlSettings(min_write_interval_s=1),
            sleep=self.clock.sleep,
            battery=BatteryGateConfig(
                identity="bat-1",
                model=MODEL,
                reserve_pct=15.0,
                policy=GridChargePolicy(enabled=True, max_price=0.20),
                plan=lambda now: plan(now=now, grid_charge_max_w=3000, discharge_lock=True),
                import_price=lambda _now: 0.10,
                watch=BatteryWatch(frozen_s=30_000),
                setpoint_verified=verified,
            ),
        )

    async def submit(self, action: BatteryAction) -> DecisionKind:
        intent = make_intent(action, asset_id=BATTERY_ASSET_ID, ts=self.clock.now)
        return (await self.gate.submit(intent)).kind

    async def run(self, ticks: int) -> None:
        for _ in range(ticks):
            self.clock.advance(30)
            await self.gate.poll()

    def user(self, entity_id: str, value: Any) -> None:
        self.ha.set(entity_id, str(value), **self.ha.states[entity_id].attributes)

    def shows(self) -> tuple[str | float, ...]:
        on = (self.ha.states[e].state for e in (START, BLOCK))
        return (*on, *(float(self.ha.states[e].state) for e in (RATE, TARGET)))

    @property
    def controlled(self) -> bool:
        runtime = self.gate.runtime_of(BATTERY_ASSET_ID)
        return runtime is not None and runtime.under_control


@pytest.mark.parametrize("before", [(), (LOCK,)])
async def test_a_changed_charge_power_ends_the_charge_and_the_release(
    before: tuple[BatteryAction, ...],
) -> None:
    r = Rig()
    for action in (*before, CHARGE):
        assert await r.submit(action) is DecisionKind.ACCEPTED
        await r.run(3)
    r.user(RATE, 2500)
    await r.run(10)
    assert r.shows() == ("off", "off", 2500, 100)
    assert not r.controlled


async def test_a_target_changed_during_a_lock_ends_the_lock_and_stays() -> None:
    r = Rig()
    assert await r.submit(LOCK) is DecisionKind.ACCEPTED
    await r.run(3)
    r.user(TARGET, 80)
    await r.run(10)
    assert r.shows() == ("off", "off", 4200, 80)
    assert not r.controlled


async def test_a_charge_the_user_starts_during_a_lock_is_left_alone() -> None:
    r = Rig()
    assert await r.submit(LOCK) is DecisionKind.ACCEPTED
    await r.run(3)
    r.user(RATE, 3500)
    r.user(START, "on")
    await r.run(10)
    assert r.shows() == ("on", "off", 3500, 100)
    assert not r.controlled


async def test_without_the_confirmed_end_a_planned_charge_writes_nothing() -> None:
    r = Rig(verified=False)
    assert await r.submit(CHARGE) is DecisionKind.PROPOSED
    assert await r.submit(LOCK) is DecisionKind.ACCEPTED
    assert (START, "turn_on") not in calls(r.ha)


@pytest.mark.parametrize("emergency", [True, False])
async def test_a_failed_switch_off_never_makes_suncores_charge_the_users(emergency: bool) -> None:
    r = Rig()
    assert await r.submit(CHARGE) is DecisionKind.ACCEPTED
    await r.run(3)
    follow, failing = r.ha.on_call, True
    assert follow is not None

    def on_call(call: Call) -> None:
        if failing and call.target["entity_id"] == START and call.service == "turn_off":
            raise RuntimeError("timeout")
        follow(call)

    r.ha.on_call = on_call
    assert await r.submit(LOCK) is DecisionKind.FAILED
    failing = False
    r.user(RATE, 2500)
    if emergency:
        await r.gate.emergency_stop()
    else:
        await r.gate.release_device(BATTERY_ASSET_ID, Reason(key="safety.released"))
    await r.run(10)
    assert r.shows() == ("off", "off", 2500, 100)
    assert not r.controlled

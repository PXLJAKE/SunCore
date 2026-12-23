# SPDX-License-Identifier: Apache-2.0
"""The user's manual charge from the grid in the closed loop (ADR-0024), without any plan.

Two routes: an integration with a charge power, a target SoC and a start switch
(``battery_control_manual_charge``) and the Kostal set-point 1034
(``kostal_setpoint_manual_charge``). Evidence comes from the simulated inverter."""

from __future__ import annotations

import asyncio
import itertools
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any

import pytest

from suncore.core.battery import BatteryAction, ManualChargeRequest
from suncore.core.control import Plan
from suncore.core.controlstate import ManualChargeRefusedError
from suncore.core.decisions import DecisionKind, OperatingMode
from suncore.safety.modes import AllShadow
from suncore.sim.inverter import (
    CHARGE_RATE_ID,
    CHARGE_START_ID,
    DISCHARGE_START_ID,
    MAX_SOC_ID,
    SETPOINT_REGISTER,
    SimInverter,
)
from suncore.sim.runner import RunResult, ScenarioRunner
from suncore.sim.scenario import Scenario, load_scenario
from tests.sim.helpers import catalog

pytestmark = pytest.mark.simulator

INTEGRATION = "battery_control_manual_charge"
SETPOINT = "kostal_setpoint_manual_charge"
Step = Callable[[ScenarioRunner], Any]


def no_plan(_: datetime) -> Plan:
    return Plan.default()


def charge(power_w: float = 3000, target: float = 50, hours: float = 3) -> Step:
    async def start(runner: ScenarioRunner) -> None:
        assert runner.stack is not None
        await runner.stack.start_manual_charge(
            ManualChargeRequest(
                power_w=power_w,
                target_soc_pct=target,
                until=runner.vt.clock() + timedelta(hours=hours),
            )
        )

    return start


async def cancel(runner: ScenarioRunner) -> None:
    assert runner.stack is not None
    await runner.stack.cancel_manual_charge()


async def crash(runner: ScenarioRunner) -> None:
    assert runner.stack is not None
    await runner.stack.crash()


async def restart(runner: ScenarioRunner) -> None:
    await runner.restart()


def play(
    scenario: str | Scenario, actions: dict[float, Step], duration_s: float = 7200
) -> tuple[RunResult, ScenarioRunner, SimInverter]:
    async def go() -> tuple[RunResult, ScenarioRunner, SimInverter]:
        loaded = load_scenario(scenario) if isinstance(scenario, str) else scenario
        runner = ScenarioRunner(loaded, catalog(), plan_provider=no_plan)
        for at_s, action in actions.items():
            runner.at(at_s, action)
        result = await runner.run(duration_s)
        inverter = runner.inverter
        assert inverter is not None
        await runner.close()
        return result, runner, inverter

    return asyncio.run(go())


def at(result: RunResult, runner: ScenarioRunner, seconds: float) -> float:
    """Battery power at ``seconds`` after the start."""
    when = runner.scenario.start + timedelta(seconds=seconds)
    return next(s.battery_w for s in result.steps if s.t >= when)


def ended(runner: ScenarioRunner) -> str | None:
    assert runner.stack is not None
    reason = runner.stack.manual_charge_ended
    return None if reason is None else reason.key


def switches(inverter: SimInverter, entity_id: str) -> list[Any]:
    return [value for _, entity, value in inverter.log.writes if entity == entity_id]


# --- through the integration's entities ------------------------------------------------------


def test_the_integration_gets_target_and_power_and_stops_at_the_target() -> None:
    result, runner, inverter = play(INTEGRATION, {120: charge()})
    names = [entity for _, entity, _ in inverter.log.writes]
    # The target and the power first, the switch last; at the end the switch first.
    assert names[:3] == [MAX_SOC_ID, CHARGE_RATE_ID, CHARGE_START_ID]
    assert names[3:] == [CHARGE_START_ID, CHARGE_RATE_ID, MAX_SOC_ID]
    assert switches(inverter, CHARGE_START_ID) == [True, False]
    assert switches(inverter, CHARGE_RATE_ID) == [3000, 5000]  # the user's own value returns
    assert switches(inverter, MAX_SOC_ID) == [50, 100]
    assert at(result, runner, 600) == pytest.approx(3000)
    assert 49.5 <= max(s.true_soc_pct or 0 for s in result.steps) <= 51
    assert ended(runner) == "controller.battery.manual_done"
    assert at(result, runner, 7000) < 0  # the battery covers the house again


def test_no_charge_above_the_import_limit() -> None:
    scenario = load_scenario(INTEGRATION)
    tight = scenario.model_copy(
        update={"control": scenario.control.model_copy(update={"import_limit_w": 3500})}
    )
    result, _, inverter = play(tight, {120: charge(5000, 60)}, 3600)
    assert max(s.grid_w for s in result.steps) <= 3500
    assert 0 < max(switches(inverter, CHARGE_RATE_ID)) < 5000


def test_cancel_switches_the_charge_off_at_once() -> None:
    result, runner, inverter = play(INTEGRATION, {120: charge(target=90), 900: cancel}, 1800)
    assert at(result, runner, 800) == pytest.approx(3000)
    assert at(result, runner, 940) <= 0
    assert inverter.control_on is None
    assert ended(runner) == "controller.battery.manual_cancelled"


def test_the_end_time_ends_the_charge() -> None:
    result, runner, inverter = play(INTEGRATION, {120: charge(target=90, hours=0.25)}, 1800)
    assert at(result, runner, 900) == pytest.approx(3000)
    assert at(result, runner, 1200) <= 0
    assert inverter.control_on is None
    assert ended(runner) == "controller.battery.manual_time"


def test_a_dead_suncore_leaves_the_handed_over_target_in_force() -> None:
    """The integration has no dead-man (ADR-0024): the target SoC is what still bounds it."""
    result, _, inverter = play(INTEGRATION, {120: charge(target=45), 600: crash})
    assert inverter.control_on == CHARGE_START_ID  # nobody switched it off
    assert inverter.limit_soc_pct == 45
    assert max(s.true_soc_pct or 0 for s in result.steps) <= 45.1


def test_a_restart_switches_an_orphaned_charge_off() -> None:
    result, runner, inverter = play(
        INTEGRATION, {120: charge(target=90), 600: crash, 900: restart}, 1800
    )
    assert at(result, runner, 880) == pytest.approx(3000)
    assert inverter.control_on is None
    assert inverter.limit_soc_pct == 100
    assert inverter.charge_rate_w == 5000  # the user's own power, remembered across the restart
    assert at(result, runner, 1100) <= 0


async def stop_and_clear(runner: ScenarioRunner) -> None:
    assert runner.stack is not None
    await runner.stack.gate.emergency_stop()
    await runner.stack.gate.clear_emergency_stop()


async def shadow_and_back(runner: ScenarioRunner) -> None:
    assert runner.stack is not None
    gate = runner.stack.gate
    before, gate._modes = gate._modes, AllShadow()
    await gate.sync_modes()
    gate._modes = before


@pytest.mark.parametrize("name", [INTEGRATION, SETPOINT])
@pytest.mark.parametrize("step", [stop_and_clear, shadow_and_back])
def test_a_stop_ends_the_charge_for_good_even_without_a_tick(name: str, step: Step) -> None:
    result, runner, _ = play(name, {120: charge(target=90), 600: step}, 1800)
    assert at(result, runner, 580) == pytest.approx(3000)
    assert ended(runner) == "controller.battery.manual_stopped"
    assert (
        max(
            s.battery_w
            for s in result.steps
            if s.t > runner.scenario.start + timedelta(seconds=700)
        )
        <= 0
    )


def test_someone_else_in_control_is_left_alone() -> None:
    """The user started a discharge in the integration: SunCore refuses instead of fighting."""

    async def foreign(runner: ScenarioRunner) -> None:
        inverter = runner.inverter
        assert inverter is not None
        inverter.set_switch(runner.vt.clock(), DISCHARGE_START_ID, on=True)

    refused: list[str] = []

    async def attempt(runner: ScenarioRunner) -> None:
        with pytest.raises(ManualChargeRefusedError) as error:
            await charge()(runner)
        refused.append(error.value.reason.key)

    _, _, inverter = play(INTEGRATION, {60: foreign, 200: attempt}, 600)
    assert refused == ["safety.battery_foreign_control"]
    assert inverter.control_on == DISCHARGE_START_ID
    assert [e for _, e, _ in inverter.log.writes] == [DISCHARGE_START_ID]


@pytest.mark.parametrize("entity_id", [CHARGE_START_ID, DISCHARGE_START_ID])
def test_the_user_taking_over_ends_the_charge(entity_id: str) -> None:
    """Switched off, or another control switched on: SunCore neither starts the charge again nor
    leaves its low charge target behind."""

    async def foreign(runner: ScenarioRunner) -> None:
        inverter = runner.inverter
        assert inverter is not None
        inverter.set_switch(runner.vt.clock(), entity_id, on=entity_id != CHARGE_START_ID)

    _, runner, inverter = play(INTEGRATION, {120: charge(target=60), 600: foreign}, 1800)
    assert inverter.control_on == (None if entity_id == CHARGE_START_ID else entity_id)
    assert switches(inverter, CHARGE_START_ID).count(True) == 1
    assert inverter.limit_soc_pct == 100
    assert inverter.charge_rate_w == 5000
    assert ended(runner) == "controller.battery.manual_overridden"


def test_after_a_takeover_with_an_own_target_the_users_next_charge_is_left_alone() -> None:
    """Stopped *and* a third target set: SunCore's power still goes back, the user's target
    stays, and a charge the user starts later is foreign control (review N1)."""
    refused: list[str] = []

    async def take_over(runner: ScenarioRunner) -> None:
        inverter = runner.inverter
        assert inverter is not None
        inverter.set_switch(runner.vt.clock(), CHARGE_START_ID, on=False)
        inverter.set_number(runner.vt.clock(), MAX_SOC_ID, 80)

    async def own_charge(runner: ScenarioRunner) -> None:
        inverter = runner.inverter
        assert inverter is not None
        assert inverter.charge_rate_w == 5000
        assert inverter.limit_soc_pct == 80
        inverter.set_number(runner.vt.clock(), CHARGE_RATE_ID, 1500)
        inverter.set_switch(runner.vt.clock(), CHARGE_START_ID, on=True)

    async def attempt(runner: ScenarioRunner) -> None:
        with pytest.raises(ManualChargeRefusedError) as error:
            await charge(target=90)(runner)
        refused.append(error.value.reason.key)

    steps = {120: charge(target=60), 600: take_over, 1200: own_charge, 1300: attempt}
    _, _, inverter = play(INTEGRATION, steps, 1800)
    assert refused == ["safety.battery_foreign_control"]
    assert (inverter.charge_rate_w, inverter.limit_soc_pct) == (1500, 80)
    assert inverter.control_on == CHARGE_START_ID


def test_a_power_the_user_changed_meanwhile_is_kept() -> None:
    async def foreign(runner: ScenarioRunner) -> None:
        inverter = runner.inverter
        assert inverter is not None
        inverter.set_number(runner.vt.clock(), CHARGE_RATE_ID, 4200)

    _, runner, inverter = play(INTEGRATION, {120: charge(target=60), 600: foreign}, 1800)
    assert inverter.control_on is None
    assert inverter.charge_rate_w == 4200
    assert inverter.limit_soc_pct == 100
    assert ended(runner) == "controller.battery.manual_overridden"


@pytest.mark.parametrize("name", [INTEGRATION, SETPOINT])
def test_shadow_mode_never_charges(name: str) -> None:
    scenario = load_scenario(name)
    assert scenario.battery is not None
    battery = scenario.battery.model_copy(update={"mode": OperatingMode.SHADOW})

    async def attempt(runner: ScenarioRunner) -> None:
        with pytest.raises(ManualChargeRefusedError):
            await charge()(runner)

    shadow = scenario.model_copy(update={"battery": battery})
    _, _, inverter = play(shadow, {200: attempt}, 600)
    assert inverter.log.writes == []


# --- over the Kostal set-point ---------------------------------------------------------------


def test_the_setpoint_charges_with_a_heartbeat_and_ends_in_silence() -> None:
    result, runner, inverter = play(SETPOINT, {120: charge()})
    assert at(result, runner, 900) == pytest.approx(3000, abs=1)
    assert ended(runner) == "controller.battery.manual_done"
    writes = [(t, data["address"]) for t, _, data in inverter.log.writes]
    setpoints = [t for t, address in writes if address == SETPOINT_REGISTER]
    gaps = [(b - a).total_seconds() for a, b in itertools.pairwise(setpoints)]
    assert max(gaps) <= 30  # at least twice per 60 s timeout
    assert inverter.registers[SETPOINT_REGISTER] == 0
    last = max(setpoints)
    # Nothing is written while the inverter returns to its own control.
    assert not [t for t, _ in writes if last < t <= last + timedelta(seconds=75)]
    assert 49.5 <= max(s.true_soc_pct or 0 for s in result.steps) <= 51
    assert at(result, runner, 7000) < 0


def test_a_dead_suncore_ends_the_setpoint_by_the_inverters_timeout() -> None:
    result, runner, _ = play(SETPOINT, {120: charge(target=90), 900: crash}, 1800)
    assert at(result, runner, 890) == pytest.approx(3000, abs=1)
    assert at(result, runner, 1000) < 0


def test_every_accepted_write_was_the_users_charge() -> None:
    for name in (INTEGRATION, SETPOINT):
        _, runner, _ = play(name, {120: charge()}, 1800)
        accepted = [
            d.intent.action
            for d in runner.battery_decisions()
            if d.kind is DecisionKind.ACCEPTED and isinstance(d.intent.action, BatteryAction)
        ]
        assert accepted
        assert all((a.grid_charge_w or 0) > 0 for a in accepted)

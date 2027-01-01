# SPDX-License-Identifier: Apache-2.0
"""Grid rules for a device whose power is unknown, and the direction of a command.

Follow-up of the reviews of PR 8-A: a measured device without a nominal power looked like a load
of 0 to 10 W, a learned lower bound turned a raise into a reduction, the rules believed the base
set-point an action claimed, and "0 W" passed for a switch-off on a number that cannot go to 0.
"""

from __future__ import annotations

import asyncio

import pytest

from suncore.core.control import DeviceState, GateInputs, PowerEstimate
from suncore.core.decisions import (
    Action,
    BatteryAction,
    DecisionKind,
    OperatingMode,
    PowerSetpointAction,
    SetpointAction,
    SwitchAction,
)
from suncore.core.devices import ContinuousControl, DeviceConfig
from suncore.core.grid import GridState
from suncore.core.signals import Quality
from suncore.safety import invariants as inv
from suncore.safety.grid import GridSafety
from suncore.safety.runtime import DeviceRuntime
from tests.safety.helpers import (
    T0,
    climate_device,
    continuous_device,
    flows,
    make_intent,
    surplus,
    switch_device,
)
from tests.safety.test_battery_gate import plan, rig
from tests.safety.test_command_raises import without_nominal
from tests.safety.test_gate import make_harness
from tests.safety.test_invariants import SETTINGS

UNUSABLE = PowerEstimate(value_w=0.0, uncertainty_w=0.0, quality=Quality.UNAVAILABLE)
IDLE = PowerEstimate(value_w=3.0, uncertainty_w=10.0)
RUNNING = PowerEstimate(value_w=700.0, uncertainty_w=50.0)
ISLAND = GridSafety(grid_state=GridState.ISLAND)
COOL_24 = DeviceState(on=True, mode="cool", setpoint_c=24.0)


def context(
    action: Action,
    device: DeviceConfig,
    state: DeviceState | None,
    estimate: PowerEstimate | None,
    **kw: object,
) -> inv.InvariantContext:
    return inv.InvariantContext(
        action=action,
        device=device,
        state=state,
        runtime=kw.pop("runtime", DeviceRuntime(device_id=device.id)),  # type: ignore[arg-type]
        now=T0,
        settings=SETTINGS,
        flows=flows(grid_w=-9000.0),
        surplus=surplus(9000.0, 0.0),
        estimate=estimate,
        import_limit_w=10_000.0,
        **kw,  # type: ignore[arg-type]
    )


@pytest.mark.parametrize("estimate", [None, UNUSABLE, IDLE, RUNNING])
def test_a_switch_on_of_unknown_size_is_refused(estimate: PowerEstimate | None) -> None:
    pump = without_nominal(switch_device())
    ctx = context(SwitchAction(on=True), pump, DeviceState(on=False), estimate)
    assert inv.check_grid(ctx) == inv.REASON_POWER_UNKNOWN
    known = context(SwitchAction(on=True), switch_device(), DeviceState(on=False), estimate)
    assert inv.check_grid(known) is None


@pytest.mark.parametrize("estimate", [None, UNUSABLE, IDLE, RUNNING])
def test_a_shift_of_a_unit_of_unknown_size_is_refused(
    estimate: PowerEstimate | None,
) -> None:
    ac = without_nominal(climate_device())
    down = SetpointAction(setpoint_c=22.0, base_c=24.0)
    assert inv.check_grid(context(down, ac, COOL_24, estimate)) == inv.REASON_POWER_UNKNOWN
    assert inv.check_grid(context(down, climate_device(), COOL_24, estimate)) is None


def test_the_way_back_to_the_base_never_needs_a_known_power() -> None:
    ac = without_nominal(climate_device())
    base = SetpointAction(setpoint_c=24.0, base_c=24.0)
    rt = DeviceRuntime(device_id=ac.id, base_setpoint_c=24.0, baseline=base)
    shifted = DeviceState(on=True, mode="cool", setpoint_c=22.0)
    ctx = context(base, ac, shifted, UNUSABLE, runtime=rt, grid=ISLAND)
    assert inv.power_delta_w(ctx) == 0.0
    assert inv.check_grid(ctx) is None
    assert inv.check_grid_situation(ctx) is None


def test_a_set_point_write_to_a_unit_that_is_off_is_a_switch_on() -> None:
    """``set_temperature`` switches an lg_thinq unit on, also with the set-point it shows."""
    off = DeviceState(on=False, mode="off", setpoint_c=24.0)
    same = SetpointAction(setpoint_c=24.0, base_c=24.0)
    unknown = context(same, without_nominal(climate_device()), off, None)
    assert inv.check_grid(unknown) == inv.REASON_POWER_UNKNOWN
    known = context(same, climate_device(), off, RUNNING, grid=ISLAND)
    assert inv.power_delta_w(known) == climate_device().power_model.nominal_w
    assert inv.check_grid_situation(known) is not None


def test_a_shift_at_full_draw_is_still_an_increase_in_island() -> None:
    full = PowerEstimate(value_w=5000.0, uncertainty_w=0.0)
    down = context(
        SetpointAction(setpoint_c=22.0, base_c=24.0), climate_device(), COOL_24, full, grid=ISLAND
    )
    assert inv.check_grid_situation(down) is not None


def test_before_a_take_over_the_base_an_action_claims_counts_for_nothing() -> None:
    """24 °C observed, 22 °C asked for "on the way to my base of 20 °C" is more cooling."""
    ctx = context(
        SetpointAction(setpoint_c=22.0, base_c=22.0), climate_device(), COOL_24, IDLE, grid=ISLAND
    )
    assert inv.is_load_increase(ctx)
    assert inv.check_grid_situation(ctx) is not None


def test_a_raise_counts_in_island_whatever_the_learned_lower_bound_says() -> None:
    learned = PowerEstimate(value_w=3000.0, uncertainty_w=1500.0)
    dimmer = continuous_device()
    at_500 = DeviceState(on=True, value=500.0)
    up = context(PowerSetpointAction(power_w=1400.0), dimmer, at_500, learned, grid=ISLAND)
    assert inv.check_grid_situation(up) is not None
    assert inv.power_delta_w(up) == 900.0


@pytest.mark.parametrize("estimate", [None, UNUSABLE, IDLE, RUNNING])
def test_a_lower_level_is_never_a_raise_whatever_the_device_draws(
    estimate: PowerEstimate | None,
) -> None:
    """A rod whose thermostat is open draws nothing; lowering its limit must not need surplus."""
    at_2000 = DeviceState(on=True, value=2000.0)
    down = context(
        PowerSetpointAction(power_w=500.0), continuous_device(), at_2000, estimate, grid=ISLAND
    )
    assert inv.check_grid(down) is None
    assert inv.check_grid_situation(down) is None


def test_a_device_seen_off_starts_from_zero() -> None:
    """The meter still shows the run that just ended."""
    ctx = context(SwitchAction(on=True), switch_device(), DeviceState(on=False), RUNNING)
    nominal = switch_device().power_model.nominal_w
    assert inv.power_delta_w(ctx) == nominal


def floor_device() -> DeviceConfig:
    control = ContinuousControl(
        kind="continuous", role="power", unit="W", min=1000, max=3000, step=100
    )
    return continuous_device().model_copy(update={"control": control})


def test_zero_watts_on_a_number_with_a_floor_is_a_level_not_a_switch_off() -> None:
    rod = floor_device()
    zero = PowerSetpointAction(power_w=0.0)
    assert inv.action_turns_on(zero, rod) is True
    assert inv.action_turns_on(zero, continuous_device()) is False
    off = DeviceState(on=False, value=0.0)
    assert inv.check_grid_situation(context(zero, rod, off, IDLE, grid=ISLAND)) is not None
    at_2000 = DeviceState(on=True, value=2000.0)
    assert inv.check_grid_situation(context(zero, rod, at_2000, IDLE, grid=ISLAND)) is None
    assert not inv.is_switch_transition(zero, rod, at_2000)


def test_the_gate_names_the_seconds_left_of_the_write_interval() -> None:
    """Two intents that wait for the same lock: the second one meets the limiter."""
    device = switch_device()
    inputs = GateInputs(flows=flows(grid_w=-9000.0), surplus=surplus(9000.0, 0.0))

    async def both() -> list[object]:
        h = make_harness((device,), inputs=inputs)
        one = make_intent(SwitchAction(on=True), asset_id=device.id, intent_id="a")
        two = make_intent(SwitchAction(on=True), asset_id=device.id, intent_id="b")
        first, second = await asyncio.gather(h.gate.submit(one), h.gate.submit(two))
        return [*first.reasons, *second.reasons]

    limited = [r for r in asyncio.run(both()) if getattr(r, "key", "") == "safety.rate_limited"]
    assert limited
    assert all(r.args["remaining_s"] >= 1 for r in limited)  # type: ignore[attr-defined]


# --- the battery and the devices share one snapshot --------------------------------------------


async def test_a_grid_charge_takes_its_share_of_the_import_limit() -> None:
    r = rig(mode=OperatingMode.AUTOMATIC)
    r.plans["now"] = plan(grid_charge_max_w=3000)
    assert (await r.submit(BatteryAction(grid_charge_w=3000))).kind is DecisionKind.ACCEPTED
    assert r.gate._claimed_w() == 3000
    assert r.gate._claimed_w(but="battery") == 0  # not in its own way
    await r.tick()
    assert r.gate._claimed_w() == 0  # the next snapshot shows it


async def test_a_grid_charge_sees_what_was_just_let_through() -> None:
    r = rig(mode=OperatingMode.AUTOMATIC)
    r.plans["now"] = plan(grid_charge_max_w=3000)
    r.gate._claim("car", 7000.0)  # 600 W house + 7000 W, limit 10 kW
    refused = await r.submit(BatteryAction(grid_charge_w=3000))
    assert refused.kind is DecisionKind.REJECTED
    assert "safety.battery_grid_charge_bound" in [x.key for x in refused.reasons]
    assert r.gate._claimed_w() == 7000
    await r.tick()
    assert (await r.submit(BatteryAction(grid_charge_w=3000))).kind is DecisionKind.ACCEPTED


async def test_a_refused_second_write_leaves_the_first_claim() -> None:
    r = rig(mode=OperatingMode.AUTOMATIC)
    r.at(grid_w=0, battery_w=-1500, soc_pct=40)
    lock = make_intent(BatteryAction(max_discharge_w=0), asset_id="battery", intent_id="lock")
    other = make_intent(BatteryAction(max_discharge_w=100), asset_id="battery", intent_id="other")
    assert (await r.gate.submit(lock)).kind is DecisionKind.ACCEPTED
    r.clock.now = r.inputs["now"].ts  # the settle wait moved the clock: judge at once
    assert (await r.gate.submit(other)).kind is DecisionKind.REJECTED
    assert r.gate._claimed_w() == 1500


async def test_a_discharge_lock_claims_the_discharge_it_ends() -> None:
    r = rig(mode=OperatingMode.AUTOMATIC)
    r.at(grid_w=0, battery_w=-1500, soc_pct=40)
    assert (await r.submit(BatteryAction(max_discharge_w=0))).kind is DecisionKind.ACCEPTED
    assert r.gate._claimed_w() == 1500

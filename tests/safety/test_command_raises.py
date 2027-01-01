# SPDX-License-Identifier: Apache-2.0
"""W1 reads the direction of a command from the control, never from a power estimate.

Second control-safety review of PR 8-A. While an input of a device is bridged, the power
models know least, and two of them let a raise through as "no increase":

* a measured model without a nominal power that has not seen a sample yet expects 0 W from a
  switch-on or a set-point shift;
* a learned model keeps estimating from the on/off state, and its lower bound can sit above the
  level a load is set to.

So W1 (``invariants.command_raises``) compares the commanded level with the observed one. The
oracles in this file are physical (tables, currents, set-points) and written out by hand.
"""

from __future__ import annotations

import asyncio
import dataclasses
from datetime import timedelta
from typing import Final

import pytest
from hypothesis import given, settings

from suncore.core.control import ControlSettings, DeviceState, GateInputs, PowerEstimate
from suncore.core.decisions import (
    Action,
    ChargeAction,
    Decision,
    DecisionKind,
    LoadpointAction,
    ModeAction,
    PowerSetpointAction,
    ReleaseAction,
    SetpointAction,
    StepAction,
    SwitchAction,
)
from suncore.core.devices import (
    ContinuousControl,
    DeviceConfig,
    OnOffControl,
    SetpointControl,
    StepsControl,
)
from suncore.core.signals import Quality, Sample
from suncore.core.units import Unit
from suncore.devices.power.factory import create_power_model
from suncore.safety.evcc import LoadpointSafety
from suncore.safety.flex import EvSafety
from suncore.safety.invariants import (
    SETPOINT_TOLERANCE_C,
    InvariantContext,
    check_sensor_grace,
    command_raises,
    device_is_on,
    evaluate,
    expected_power_w,
    power_delta_w,
)
from suncore.safety.runtime import DeviceRuntime, MemoryRuntimeStore
from suncore.safety.watchdog import sensor_grace_reason
from tests.controller.test_levels import mode_device, relays_device
from tests.safety.helpers import (
    T0,
    climate_device,
    continuous_device,
    flows,
    make_intent,
    runtime,
    steps_device,
    surplus,
    surpluses,
    switch_device,
)
from tests.safety.test_ev_gate import charger
from tests.safety.test_gate import Harness, make_harness
from tests.safety.test_heatpump import sg_device
from tests.safety.test_invariants import SETTINGS, contexts
from tests.safety.test_phase6_gate import loadpoint_device

GRACE: Final = sensor_grace_reason("sensor.x_power")
FAST: Final = ControlSettings(min_write_interval_s=1.0, default_settle_s=0)
STEP_W: Final = (0.0, 1000.0, 3000.0)
"""The table of ``steps_device`` and of ``relays_device``."""
UNPRIMED: Final = PowerEstimate(value_w=0.0, uncertainty_w=0.0, quality=Quality.UNAVAILABLE)
"""A measured model before its first sample, its sensor unavailable (pinned below)."""
LEARNED: Final = PowerEstimate(value_w=3000.0, uncertainty_w=1500.0, quality=Quality.OK)
"""A learned model of a 3 kW load: it only knows "on", so 1500 W is its lower bound."""
ESTIMATES: Final = (None, UNPRIMED, LEARNED)


def bridged(
    device: DeviceConfig,
    state: DeviceState | None,
    action: Action,
    estimate: PowerEstimate | None = None,
    *,
    observed: ChargeAction | None = None,
    base_c: float | None = None,
    loadpoint: LoadpointAction | None = None,
) -> InvariantContext:
    """``base_c``: the user's set-point recorded at the take-over (``None`` = not taken over)."""
    baseline = None if base_c is None else SetpointAction(setpoint_c=base_c, base_c=base_c)
    return InvariantContext(
        action=action,
        device=device,
        state=state,
        runtime=runtime(device.id, base_setpoint_c=base_c, baseline=baseline),
        now=T0,
        settings=SETTINGS,
        estimate=estimate,
        flows=flows(),
        surplus=surplus(9000.0, 100.0),
        ev=EvSafety(observed=observed),
        lp=LoadpointSafety(observed=loadpoint),
        sensor_grace=GRACE,
    )


def refused(c: InvariantContext) -> bool:
    verdict = check_sensor_grace(c)
    assert verdict in (None, GRACE)
    assert (GRACE in evaluate(c)) is (verdict == GRACE)
    return verdict == GRACE


# --- the two gaps of the second review ---------------------------------------------------------


def without_nominal(device: DeviceConfig) -> DeviceConfig:
    """A measured power model as the set-up form writes it: a power sensor, no nominal power."""
    raw = device.model_dump(mode="json")
    raw["entities"]["power"] = {"entity_id": f"sensor.{device.id}_power"}
    raw["power_model"] = {"kind": "measured", "power_role": "power", "nominal_w": None}
    return DeviceConfig.model_validate(raw)


def test_a_measured_model_without_a_sample_estimates_nothing() -> None:
    """The premise: 0 W, unusable. That is no power at all: what a switch-on adds is unknown."""
    pump = without_nominal(switch_device())
    model = create_power_model(pump)
    gone = {"power": Sample(None, Unit.W, T0, Quality.UNAVAILABLE)}
    off = DeviceState(on=False)
    model.observe(T0, off, gone)
    assert model.estimate(T0, off, gone) == UNPRIMED
    assert power_delta_w(bridged(pump, off, SwitchAction(on=True), UNPRIMED)) is None


@pytest.mark.parametrize("estimate", ESTIMATES)
def test_a_switch_on_is_a_raise_whatever_the_model_expects(
    estimate: PowerEstimate | None,
) -> None:
    pump = without_nominal(switch_device())
    assert refused(bridged(pump, DeviceState(on=False), SwitchAction(on=True), estimate))
    assert refused(bridged(pump, None, SwitchAction(on=True), estimate))
    unknown = DeviceState(quality=Quality.UNAVAILABLE)
    assert refused(bridged(pump, unknown, SwitchAction(on=True), estimate))
    # already on: nothing is added; off and release: never a raise
    assert not refused(bridged(pump, DeviceState(on=True), SwitchAction(on=True), estimate))
    assert not refused(bridged(pump, DeviceState(on=True), SwitchAction(on=False), estimate))
    assert not refused(bridged(pump, DeviceState(on=True), ReleaseAction(), estimate))


def shift(setpoint_c: float, base_c: float = 24.0) -> SetpointAction:
    return SetpointAction(setpoint_c=setpoint_c, base_c=base_c)


@pytest.mark.parametrize("estimate", ESTIMATES)
def test_a_set_point_away_from_the_base_is_a_raise_whatever_the_model_expects(
    estimate: PowerEstimate | None,
) -> None:
    ac = without_nominal(climate_device())
    cooling = DeviceState(on=True, mode="cool", setpoint_c=24.0)
    # not taken over: the user's set-point is the observed one
    assert refused(bridged(ac, cooling, shift(22.0), estimate))
    assert not refused(bridged(ac, cooling, shift(24.0), estimate))
    # taken over at 24 °C and shifted to 22 °C
    shifted = DeviceState(on=True, mode="cool", setpoint_c=22.0)
    assert refused(bridged(ac, shifted, shift(21.0), estimate, base_c=24.0))
    assert not refused(bridged(ac, shifted, shift(22.0), estimate, base_c=24.0))
    assert not refused(bridged(ac, shifted, shift(23.0), estimate, base_c=24.0))
    assert not refused(bridged(ac, shifted, shift(24.0), estimate, base_c=24.0))
    # past the base on the other side is away from it again, by however little: whether the
    # unit heats or cools is not known here (confirmation pass, N2)
    assert refused(bridged(ac, shifted, shift(27.0), estimate, base_c=24.0))
    assert refused(bridged(ac, shifted, shift(26.0), estimate, base_c=24.0))
    assert refused(bridged(ac, shifted, shift(25.0), estimate, base_c=24.0))
    above = DeviceState(on=True, mode="cool", setpoint_c=25.0)
    assert refused(bridged(ac, above, shift(21.0, base_c=23.0), estimate, base_c=23.0))
    assert not refused(bridged(ac, above, shift(23.0, base_c=23.0), estimate, base_c=23.0))


def test_the_base_is_never_what_the_action_claims() -> None:
    """Review of PR 8-A, R3-3. Before the take-over the base is the observed set-point: an
    action that names its own target as the base, or a base on the far side of the observed
    value, does not turn a shift into "toward the base"."""
    ac = climate_device()
    at_24 = DeviceState(on=True, mode="cool", setpoint_c=24.0)
    assert refused(bridged(ac, at_24, shift(20.0, base_c=20.0)))
    at_25 = DeviceState(on=True, mode="cool", setpoint_c=25.0)
    assert refused(bridged(ac, at_25, shift(21.0, base_c=23.0)))
    # after the take-over the recorded base wins over the action's as well
    at_22 = DeviceState(on=True, mode="cool", setpoint_c=22.0)
    assert refused(bridged(ac, at_22, shift(20.0, base_c=20.0), base_c=24.0))


# --- a base recorded in an earlier control episode (confirmation pass, B1) -----------------------


def left_over(
    ac: DeviceConfig, state: DeviceState | None, action: SetpointAction
) -> InvariantContext:
    """Bridged, not under control, with a base of 24 °C left in the runtime by an earlier
    episode (a store written before the release cleared it)."""
    c = bridged(ac, state, action)
    return dataclasses.replace(c, runtime=runtime(ac.id, base_setpoint_c=24.0))


def test_a_base_left_from_an_earlier_episode_is_not_the_base() -> None:
    """The user moved the cooling unit from 24 to 27 °C after SunCore released it. 25 °C is a
    step away from today's set-point, however close it is to the old one."""
    ac = climate_device(min_c=18.0, max_c=30.0)
    at_27 = DeviceState(on=True, mode="cool", setpoint_c=27.0)
    for target in (26.0, 25.0, 24.0):
        c = left_over(ac, at_27, shift(target, base_c=27.0))
        assert refused(c)
        delta = power_delta_w(c)
        assert delta is not None
        assert delta > 0
    assert not refused(left_over(ac, at_27, shift(27.0, base_c=27.0)))
    # an unreadable set-point and no valid record: nothing is certain not to raise
    unreadable = DeviceState(on=None, setpoint_c=27.0, quality=Quality.UNAVAILABLE)
    assert refused(left_over(ac, unreadable, shift(24.0)))
    assert refused(left_over(ac, None, shift(24.0)))


def after_a_release(*, bridge: bool, clear_record: bool = True) -> tuple[Harness, Decision]:
    """The reviewer's sequence through the real gate: take over at 24 °C with surplus, release,
    the user sets 27 °C, the surplus is gone and the house imports 300 W; then the controller's
    first level (``controller/levels.py``): 25 °C with the base it read, 27 °C."""
    ac = climate_device(min_c=18.0, max_c=30.0)
    feeding = GateInputs(flows=flows(grid_w=-3000.0), surplus=surplus(3000.0, 0.0))
    h = make_harness(
        (ac,), settings=FAST, inputs=feeding, observed={"ac": shift(24.0, base_c=24.0)}
    )
    h.states["ac"] = DeviceState(on=True, mode="cool", setpoint_c=24.0)

    def submit(action: Action, intent_id: str) -> Decision:
        intent = make_intent(action, asset_id="ac", intent_id=intent_id, ts=h.clock.now)
        return asyncio.run(h.gate.submit(intent))

    assert submit(shift(23.0), "take-over").kind is DecisionKind.ACCEPTED
    h.clock.advance(60)
    assert submit(ReleaseAction(), "release").kind is DecisionKind.ACCEPTED
    released = h.gate.runtime_of("ac")
    assert released is not None
    assert not released.under_control
    if clear_record:
        assert released.base_setpoint_c is None  # the release drops the record
    else:  # a store written by a version that kept it
        asyncio.run(h.gate._save(released.model_copy(update={"base_setpoint_c": 24.0})))
    h.clock.advance(3600)
    h.states["ac"] = DeviceState(on=True, mode="cool", setpoint_c=27.0)
    h.actuators["ac"].observed = shift(27.0, base_c=27.0)
    importing = GateInputs(flows=flows(grid_w=300.0), surplus=surplus(0.0, 0.0))
    h.gate._inputs = lambda: dataclasses.replace(importing, ts=h.clock.now)
    if bridge:
        gone = {"sensor.ac_power": Sample(None, Unit.W, h.clock.now, Quality.UNAVAILABLE)}
        assert asyncio.run(h.gate.check_device("ac", gone, h.states["ac"])) == ()
        assert h.gate.watchdog.grace_reason("ac") is not None
    return h, submit(shift(25.0, base_c=27.0), "again")


@pytest.mark.parametrize("clear_record", [True, False])
@pytest.mark.parametrize("bridge", [False, True])
def test_the_gate_judges_a_new_take_over_against_todays_set_point(
    bridge: bool, clear_record: bool
) -> None:
    """Confirmation pass of PR 8-A, B1: with the base of the earlier episode, 27 -> 25 °C
    counted as a step toward the base and passed W1 and G1 while the house imported."""
    h, d = after_a_release(bridge=bridge, clear_record=clear_record)
    assert d.kind is DecisionKind.REJECTED
    keys = [r.key for r in d.reasons]
    assert "safety.grid_importing" in keys
    assert ("safety.sensor_grace" in keys) is bridge
    assert [i.action for i in h.actuators["ac"].applied] == [shift(23.0)]
    rt = h.gate.runtime_of("ac")
    assert rt is not None
    assert not rt.under_control


class Recording(MemoryRuntimeStore):
    """Keeps every runtime that was saved."""

    def __init__(self) -> None:
        super().__init__()
        self.saved: list[DeviceRuntime] = []

    async def save_runtime(self, runtime: DeviceRuntime) -> None:
        self.saved.append(runtime)
        await super().save_runtime(runtime)


def test_a_take_over_never_carries_an_older_record_along() -> None:
    """A unit whose baseline is not a set-point (it was off): the base is unknown until the
    first write names it, never the 24 °C of an earlier episode."""
    store = Recording()
    asyncio.run(store.save_runtime(runtime("ac", base_setpoint_c=24.0)))
    ac = climate_device(min_c=18.0, max_c=30.0, allow_switch_on=True)
    h = make_harness((ac,), settings=FAST, store=store, observed={"ac": SwitchAction(on=False)})
    h.states["ac"] = DeviceState(on=False, mode="off", setpoint_c=27.0)
    d = asyncio.run(
        h.gate.submit(
            make_intent(shift(26.0, base_c=27.0), asset_id="ac", intent_id="up", ts=h.clock.now)
        )
    )
    assert d.kind is DecisionKind.ACCEPTED
    controlled = [r for r in store.saved if r.under_control]
    assert controlled
    assert controlled[0].base_setpoint_c is None
    assert {r.base_setpoint_c for r in controlled} == {None, 27.0}
    assert controlled[-1].base_setpoint_c == 27.0


@pytest.mark.parametrize("quality", [Quality.UNAVAILABLE, Quality.INVALID])
def test_a_set_point_of_an_unreadable_unit_is_judged_against_the_base(quality: Quality) -> None:
    """The control entity is the bridged input: the set-point it still shows is not trusted.
    Only a move onto the recorded base is certain not to raise; without one, nothing is."""
    ac = climate_device()
    unreadable = DeviceState(on=None, setpoint_c=22.0, quality=quality)
    assert refused(bridged(ac, unreadable, shift(22.0), base_c=24.0))
    assert refused(bridged(ac, unreadable, shift(23.0), base_c=24.0))
    assert not refused(bridged(ac, unreadable, shift(24.0), base_c=24.0))
    for target in (22.0, 23.0, 24.0):
        assert refused(bridged(ac, unreadable, shift(target)))
    assert refused(bridged(ac, None, shift(24.0)))


@pytest.mark.parametrize("estimate", ESTIMATES)
def test_a_command_of_unknown_power_is_a_raise(estimate: PowerEstimate | None) -> None:
    """A mode outside the power table on a device without a nominal power: what it draws is
    unknown, and no estimate may stand in for it (the unprimed one says 0 W)."""
    hp = without_nominal(mode_device())
    running = DeviceState(on=True, mode="normal")
    assert refused(bridged(hp, running, ModeAction(mode="turbo"), estimate))
    assert not refused(bridged(hp, running, ModeAction(mode="off"), estimate))


def test_a_higher_value_is_a_raise_below_the_lower_bound_of_a_learned_model() -> None:
    """500 W -> 1400 W is 900 W more, although the learned model says "at least 1500 W now"."""
    dimmer = continuous_device()
    running = DeviceState(on=True, value=500.0)
    up = bridged(dimmer, running, PowerSetpointAction(power_w=1400.0), LEARNED)
    delta = power_delta_w(up)
    assert delta == 900.0  # from the observed level, not from the estimate
    assert refused(up)
    assert not refused(bridged(dimmer, running, PowerSetpointAction(power_w=300.0), LEARNED))


def gate_verdict(
    device: DeviceConfig,
    state: DeviceState,
    observed: Action,
    action: Action,
    estimate: PowerEstimate,
) -> tuple[DecisionKind, list[str], int]:
    """Through the real gate with plenty of surplus: only W1 can stand in the way."""
    inputs = GateInputs(
        flows=flows(), surplus=surplus(9000.0, 100.0), estimates={device.id: estimate}
    )
    h = make_harness((device,), settings=FAST, inputs=inputs, observed={device.id: observed})
    h.states[device.id] = state
    h.clock.advance(5)
    sensor = f"sensor.{device.id}_power"
    gone = {sensor: Sample(None, Unit.W, h.clock.now, Quality.UNAVAILABLE)}
    assert asyncio.run(h.gate.check_device(device.id, gone, state)) == ()
    assert h.gate.watchdog.grace_reason(device.id) is not None
    d = asyncio.run(
        h.gate.submit(make_intent(action, asset_id=device.id, intent_id="up", ts=h.clock.now))
    )
    return d.kind, [r.key for r in d.reasons], len(h.actuators[device.id].applied)


def test_the_gate_refuses_a_switch_on_of_an_unprimed_measured_device() -> None:
    pump = without_nominal(switch_device())
    verdict = gate_verdict(
        pump, DeviceState(on=False), SwitchAction(on=False), SwitchAction(on=True), UNPRIMED
    )
    assert verdict == (DecisionKind.REJECTED, ["safety.sensor_grace", "safety.power_unknown"], 0)


def test_the_gate_refuses_a_set_point_shift_of_an_unprimed_measured_device() -> None:
    ac = without_nominal(climate_device())
    verdict = gate_verdict(
        ac,
        DeviceState(on=True, mode="cool", setpoint_c=24.0),
        SetpointAction(setpoint_c=24.0, base_c=24.0),
        SetpointAction(setpoint_c=22.0, base_c=24.0),
        UNPRIMED,
    )
    assert verdict == (DecisionKind.REJECTED, ["safety.sensor_grace", "safety.power_unknown"], 0)


def test_the_gate_refuses_a_higher_value_under_a_learned_model() -> None:
    verdict = gate_verdict(
        continuous_device(),
        DeviceState(on=True, value=500.0),
        PowerSetpointAction(power_w=500.0),
        PowerSetpointAction(power_w=1400.0),
        LEARNED,
    )
    assert verdict == (DecisionKind.REJECTED, ["safety.sensor_grace"], 0)


def test_the_gate_still_lowers_under_a_learned_model() -> None:
    kind, reasons, written = gate_verdict(
        continuous_device(),
        DeviceState(on=True, value=1400.0),
        PowerSetpointAction(power_w=1400.0),
        PowerSetpointAction(power_w=500.0),
        LEARNED,
    )
    assert kind is DecisionKind.ACCEPTED
    assert "safety.sensor_grace" not in reasons
    assert written == 1


# --- properties ----------------------------------------------------------------------------------


@settings(max_examples=300, deadline=None)
@given(contexts, surpluses, surpluses)
def test_property_the_verdict_never_depends_on_the_power_estimate(
    c: InvariantContext, first: PowerEstimate | None, second: PowerEstimate | None
) -> None:
    a = dataclasses.replace(c, sensor_grace=GRACE, estimate=first)
    b = dataclasses.replace(c, sensor_grace=GRACE, estimate=second)
    assert check_sensor_grace(a) == check_sensor_grace(b)


def physically_raises(  # noqa: PLR0911, PLR0912 - one branch per action
    c: InvariantContext,
) -> bool | None:
    """The hand-written oracle for the devices of ``contexts``; ``None`` = a pair the gate
    rejects elsewhere (a step for a pump), or a value inside the tolerance band."""
    action, control = c.action, c.device.control
    state = c.state if c.state is not None and c.state.known else None
    match action:
        case ReleaseAction() | SwitchAction(on=False) | ModeAction(mode="off"):
            return False
        case SwitchAction() if isinstance(control, OnOffControl | SetpointControl):
            return device_is_on(state) is not True
        case SetpointAction() if isinstance(control, SetpointControl):
            if device_is_on(state) is False:
                return True  # a set-point write may switch the unit on
            seen = None if state is None else state.setpoint_c
            base = c.runtime.base_setpoint_c
            base = seen if base is None else base
            if base is None:
                return True  # nothing recorded, nothing readable
            current = base if seen is None else seen
            gap = abs(action.setpoint_c - base) - abs(current - base)
            if abs(gap - SETPOINT_TOLERANCE_C) < 1e-6:
                return None
            return gap > SETPOINT_TOLERANCE_C
        case StepAction(step=step) if isinstance(control, StepsControl):
            if state is None:
                return STEP_W[step] > 0
            return STEP_W[step] > STEP_W[state.step or 0]
        case PowerSetpointAction(power_w=target) if isinstance(control, ContinuousControl):
            if target <= 0:
                return False
            if state is None:
                return True
            now_w = state.value or 0.0
            if not 0 <= now_w <= 3000 or not 0 <= target <= 3000:
                return None  # clamped by the control: not the point here
            if abs(target - now_w) <= 50.0:
                return None
            return target > now_w
    return None


@settings(max_examples=600, deadline=None)
@given(contexts)
def test_property_w1_follows_the_physical_direction(c: InvariantContext) -> None:
    expected = physically_raises(c)
    c = dataclasses.replace(c, sensor_grace=GRACE)
    if expected is not None:
        assert command_raises(c) is expected
        assert (GRACE in evaluate(c)) is expected
    assert check_sensor_grace(dataclasses.replace(c, sensor_grace=None)) is None


# --- every control with levels -----------------------------------------------------------------


@pytest.mark.parametrize("estimate", ESTIMATES)
@pytest.mark.parametrize("observed", [0, 1, 2])
@pytest.mark.parametrize("target", [0, 1, 2])
def test_relays_follow_their_table(
    observed: int, target: int, estimate: PowerEstimate | None
) -> None:
    rod = relays_device()
    state = DeviceState(on=observed > 0, step=observed)
    c = bridged(rod, state, StepAction(step=target), estimate)
    assert refused(c) is (STEP_W[target] > STEP_W[observed])
    if estimate is None:
        assert power_delta_w(c) == STEP_W[target] - STEP_W[observed]


def test_relays_with_an_unreadable_step_count_as_off() -> None:
    rod = relays_device()
    c = bridged(rod, DeviceState(on=None, mode="relays:r2"), StepAction(step=1))
    assert refused(c)
    assert power_delta_w(c) == 1000.0
    assert not refused(bridged(rod, DeviceState(on=None, mode="relays:r2"), StepAction(step=0)))


MODE_W: Final = {"off": 0.0, "normal": 1000.0, "boost": 2000.0}


@pytest.mark.parametrize("estimate", ESTIMATES)
@pytest.mark.parametrize("observed", list(MODE_W))
@pytest.mark.parametrize("target", list(MODE_W))
def test_modes_follow_their_table(
    observed: str, target: str, estimate: PowerEstimate | None
) -> None:
    hp = mode_device()
    state = DeviceState(on=observed != "off", mode=observed)
    c = bridged(hp, state, ModeAction(mode=target), estimate)
    assert refused(c) is (MODE_W[target] > MODE_W[observed])
    if estimate is None:
        assert power_delta_w(c) == MODE_W[target] - MODE_W[observed]


def test_an_unknown_mode_counts_as_off() -> None:
    hp = mode_device()
    for state in (DeviceState(on=True, mode=None), DeviceState(on=True, mode="defrost")):
        c = bridged(hp, state, ModeAction(mode="normal"))
        assert refused(c)
        assert power_delta_w(c) == 1000.0
    assert refused(bridged(hp, None, ModeAction(mode="normal")))


def test_a_mode_without_a_power_table_raises_unless_it_is_the_observed_one() -> None:
    """An air conditioner asked for another running mode: the added demand is unknown."""
    ac = climate_device("ac_on", allow_switch_on=True)
    cooling = DeviceState(on=True, mode="cool", setpoint_c=24.0)
    assert refused(bridged(ac, cooling, ModeAction(mode="heat")))
    assert not refused(bridged(ac, cooling, ModeAction(mode="cool")))
    assert not refused(bridged(ac, cooling, ModeAction(mode="off")))
    assert refused(bridged(ac, DeviceState(on=False, mode="off"), ModeAction(mode="cool")))


SG_NORMAL, SG_MORE, SG_FORCED = 0, 1, 2
"""Steps of an SG-ready control: SG states 2, 3 and 4. The utility block (state 1) and an
unmapped contact pair have no step; they read back as a mode, the step is ``None``."""


def sg_state(step: int | None) -> DeviceState:
    return DeviceState(
        on=None, step=step, mode=None if step is not None else "sg:10", temperature_c=45.0
    )


@pytest.mark.parametrize("estimate", ESTIMATES)
@pytest.mark.parametrize(
    ("observed", "target", "raises"),
    [
        (SG_NORMAL, SG_MORE, True),
        (SG_NORMAL, SG_FORCED, True),
        (SG_MORE, SG_FORCED, True),
        (None, SG_MORE, True),  # blocked by the utility, or unreadable
        (SG_MORE, SG_MORE, False),
        (SG_FORCED, SG_MORE, False),
        (SG_MORE, SG_NORMAL, False),
        (SG_FORCED, SG_NORMAL, False),
        (SG_NORMAL, SG_NORMAL, False),
        (None, SG_NORMAL, False),  # the heat pump's own operation, nothing SunCore adds
    ],
)
def test_sg_ready_follows_its_state(
    observed: int | None, target: int, raises: bool, estimate: PowerEstimate | None
) -> None:
    hp = sg_device(allow_forced=True)
    c = bridged(hp, sg_state(observed), StepAction(step=target), estimate)
    assert command_raises(c) is raises
    assert check_sensor_grace(c) == (GRACE if raises else None)


def test_sg_ready_with_an_unknown_state_raises() -> None:
    hp = sg_device(allow_forced=True)
    assert command_raises(bridged(hp, None, StepAction(step=SG_MORE)))
    unknown = DeviceState(quality=Quality.UNAVAILABLE)
    assert command_raises(bridged(hp, unknown, StepAction(step=SG_MORE)))
    assert not command_raises(bridged(hp, unknown, StepAction(step=SG_NORMAL)))


@pytest.mark.parametrize(
    ("observed", "target", "delta_w"),
    [
        (SG_NORMAL, SG_MORE, 2000.0),
        (None, SG_MORE, 2000.0),
        (SG_MORE, SG_MORE, 0.0),
        (SG_MORE, SG_FORCED, 0.0),
        (SG_FORCED, SG_MORE, 0.0),
        (SG_MORE, SG_NORMAL, -2000.0),
        (SG_NORMAL, SG_NORMAL, 0.0),
    ],
)
def test_the_power_of_an_sg_ready_state_is_nominal_only_above_normal(
    observed: int | None, target: int, delta_w: float
) -> None:
    """``observed_level_w`` for the grid rules: the nominal 2000 W in states 3 and 4."""
    hp = sg_device(allow_forced=True)
    c = bridged(hp, sg_state(observed), StepAction(step=target))
    assert power_delta_w(c) == delta_w


def charging(current_a: float, phases: int = 3) -> ChargeAction:
    return ChargeAction(current_a=current_a, phases=phases)  # type: ignore[arg-type]


@pytest.mark.parametrize("estimate", ESTIMATES)
@pytest.mark.parametrize(
    ("observed", "action", "raises", "delta_w"),
    [
        (charging(6), charging(10), True, 4 * 3 * 230.0),
        (charging(10), charging(6), False, -4 * 3 * 230.0),
        (charging(10), charging(10), False, 0.0),
        (charging(10, 1), charging(10, 3), True, 2 * 10 * 230.0),
        (charging(10, 3), charging(10, 1), False, -2 * 10 * 230.0),
        (charging(10, 1), ChargeAction(current_a=10), False, 0.0),  # stays on one phase
        (charging(6), ChargeAction(current_a=0), False, -6 * 3 * 230.0),
        (ChargeAction(current_a=0), charging(6), True, 6 * 3 * 230.0),
        (None, charging(6), True, 6 * 3 * 230.0),  # nothing observed: counts as not charging
        (None, ChargeAction(current_a=0), False, 0.0),
    ],
)
def test_a_charger_follows_its_current_and_phases(
    observed: ChargeAction | None,
    action: ChargeAction,
    raises: bool,
    delta_w: float,
    estimate: PowerEstimate | None,
) -> None:
    wallbox = charger()
    state = DeviceState(on=observed is not None, phases=3, connected=True)
    c = bridged(wallbox, state, action, estimate, observed=observed)
    assert command_raises(c) is raises
    assert check_sensor_grace(c) == (GRACE if raises else None)
    if estimate is None:
        assert power_delta_w(c) == pytest.approx(delta_w)


def test_a_charger_that_is_switched_off_counts_as_not_charging() -> None:
    """The enable switch is off: the current that is still set draws nothing."""
    wallbox = charger()
    state = DeviceState(on=False, phases=3, connected=True)
    parked = ChargeAction(current_a=10, phases=3, enabled=False)
    c = bridged(wallbox, state, charging(6), observed=parked)
    assert command_raises(c)
    assert power_delta_w(c) == pytest.approx(6 * 3 * 230.0)


# --- a number entity in A or in % (review of PR 8-A, R3-2) ----------------------------------------
#
# A ``PowerSetpointAction`` carries W whatever the unit of the control; the observed value is in
# the control's unit. Both sides are compared in W.

AMPS: Final = continuous_device(unit="A")
"""0 to 16 A on three phases at 230 V: 690 W per ampere."""
PERCENT: Final = continuous_device().model_copy(
    update={"control": ContinuousControl(kind="continuous", role="power", unit="%", min=0, max=100)}
)
"""0 to 100 % of 3000 W: 30 W per percent."""


def test_a_power_set_point_is_in_watts_for_every_unit() -> None:
    assert expected_power_w(PowerSetpointAction(power_w=4140.0), AMPS) == 4140.0
    assert expected_power_w(PowerSetpointAction(power_w=1500.0), PERCENT) == 1500.0
    # clamped like the driver: never above the control's maximum
    assert expected_power_w(PowerSetpointAction(power_w=50_000.0), AMPS) == 16 * 690.0
    assert expected_power_w(PowerSetpointAction(power_w=50_000.0), PERCENT) == 3000.0


def test_a_request_below_the_minimum_draws_the_minimum() -> None:
    floor = AMPS.model_copy(
        update={
            "control": ContinuousControl(
                kind="continuous", role="power", unit="A", min=6, max=16, phases=3
            )
        }
    )
    assert expected_power_w(PowerSetpointAction(power_w=100.0), floor) == 6 * 690.0
    # observed at 6 A: asking for 100 W changes nothing, asking from below would raise
    assert not refused(
        bridged(floor, DeviceState(on=True, value=6.0), PowerSetpointAction(power_w=100.0))
    )
    assert refused(
        bridged(floor, DeviceState(on=False, value=0.0), PowerSetpointAction(power_w=100.0))
    )


FLOOR: Final = AMPS.model_copy(
    update={
        "control": ContinuousControl(
            kind="continuous", role="power", unit="A", min=6, max=16, voltage_v=230, phases=3
        )
    }
)
"""6 to 16 A: the number driver never writes less than 6 A (4140 W), whatever is asked."""


@pytest.mark.parametrize(
    ("observed", "target_w", "raises"),
    [
        (2.0, 0.0, True),  # the entity sits below the minimum: "0 W" writes 6 A
        (0.0, 0.0, True),
        (2.0, 100.0, True),
        (6.0, 0.0, False),
        (10.0, 0.0, False),  # 6900 W -> 4140 W
        (10.0, 100.0, False),
    ],
)
@pytest.mark.parametrize("estimate", ESTIMATES)
def test_zero_watts_on_a_number_is_its_minimum_not_off(
    observed: float, target_w: float, raises: bool, estimate: PowerEstimate | None
) -> None:
    """Confirmation pass of PR 8-A, N2: "0 W" counted as a switch-off, which is never a raise,
    although the driver writes the control's minimum."""
    state = DeviceState(on=observed > 0, value=observed)
    c = bridged(FLOOR, state, PowerSetpointAction(power_w=target_w), estimate)
    assert refused(c) is raises


@pytest.mark.parametrize(
    "state",
    [
        None,
        DeviceState(on=None, quality=Quality.UNAVAILABLE),
        DeviceState(on=True, value=10.0),
        DeviceState(on=False, value=0.0),
    ],
)
@pytest.mark.parametrize("device", [AMPS, PERCENT])
def test_zero_watts_on_a_number_that_reaches_zero_is_never_a_raise(
    device: DeviceConfig, state: DeviceState | None
) -> None:
    """With a minimum of zero the driver writes zero: off, whatever the state is or hides."""
    assert not refused(bridged(device, state, PowerSetpointAction(power_w=0.0)))


def test_the_gate_refuses_zero_watts_that_would_raise_a_number_to_its_minimum() -> None:
    kind, reasons, written = gate_verdict(
        FLOOR,
        DeviceState(on=True, value=2.0),
        PowerSetpointAction(power_w=1380.0),
        PowerSetpointAction(power_w=0.0),
        UNPRIMED,
    )
    assert (kind, reasons, written) == (DecisionKind.REJECTED, ["safety.sensor_grace"], 0)


@pytest.mark.parametrize("estimate", ESTIMATES)
@pytest.mark.parametrize(
    ("device", "observed", "target_w", "raises"),
    [
        (AMPS, 10.0, 4140.0, False),  # 6900 W -> 4140 W
        (AMPS, 10.0, 6900.0, False),
        (AMPS, 10.0, 8280.0, True),  # -> 12 A
        (AMPS, 6.0, 6900.0, True),
        (AMPS, 0.0, 4140.0, True),
        (PERCENT, 50.0, 900.0, False),  # 1500 W -> 900 W
        (PERCENT, 50.0, 1500.0, False),
        (PERCENT, 50.0, 2400.0, True),
        (PERCENT, 0.0, 300.0, True),
    ],
)
def test_a_number_in_amps_or_percent_is_compared_in_watts(
    device: DeviceConfig,
    observed: float,
    target_w: float,
    raises: bool,
    estimate: PowerEstimate | None,
) -> None:
    state = DeviceState(on=observed > 0, value=observed)
    c = bridged(device, state, PowerSetpointAction(power_w=target_w), estimate)
    assert refused(c) is raises
    if estimate is None:
        per_unit = 690.0 if device is AMPS else 30.0
        assert power_delta_w(c) == pytest.approx(target_w - observed * per_unit)


def test_the_gate_lowers_a_number_in_amps_while_bridged() -> None:
    """Through the real gate: 10 A (6900 W) down to 6 A (4140 W) with the sensor bridged was
    refused as an increase of megawatts."""
    kind, reasons, written = gate_verdict(
        AMPS,
        DeviceState(on=True, value=10.0),
        PowerSetpointAction(power_w=6900.0),
        PowerSetpointAction(power_w=4140.0),
        UNPRIMED,
    )
    assert kind is DecisionKind.ACCEPTED
    assert "safety.sensor_grace" not in reasons
    assert written == 1


# --- evcc loadpoints ------------------------------------------------------------------------------


def lp(mode: str, max_current_a: float | None = None) -> LoadpointAction:
    return LoadpointAction(mode=mode, max_current_a=max_current_a)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("observed", "action", "raises"),
    [
        (lp("off"), lp("smart"), True),
        (lp("smart"), lp("now"), True),
        (lp("smart", 10), lp("smart", 16), True),
        (None, lp("smart"), True),  # evcc silent: unknown counts as a raise
        (lp("now"), lp("smart"), False),
        (lp("smart"), lp("off"), False),
        (lp("smart", 16), lp("smart", 10), False),
        (lp("smart", 10), lp("smart", 10), False),
        (None, lp("off"), False),
    ],
)
def test_a_loadpoint_follows_its_mode_and_current(
    observed: LoadpointAction | None, action: LoadpointAction, raises: bool
) -> None:
    c = bridged(loadpoint_device(), DeviceState(on=None), action, loadpoint=observed)
    assert command_raises(c) is raises
    assert check_sensor_grace(c) == (GRACE if raises else None)


# --- the gate judges W1 before it takes a write slot ---------------------------------------------


def test_a_dropout_while_the_write_waits_for_the_device_blocks_it() -> None:
    """Review of PR 8-A, F4: a device already under control has no read-back before the write,
    so the check at the head of the write path is the only one between a dropout that begins
    while the write waits for the device lock and ``apply()``. No write slot is used either."""
    heater = steps_device()
    low = DeviceState(on=True, step=1)
    inputs = GateInputs(flows=flows(), surplus=surplus(9000.0, 100.0))
    h = make_harness(
        (heater,), settings=FAST, inputs=inputs, observed={heater.id: StepAction(step=0)}
    )
    h.states[heater.id] = DeviceState(on=False, step=0)
    spy = h.actuators[heater.id]

    async def scenario() -> tuple[object, object]:
        first = await h.gate.submit(
            make_intent(StepAction(step=1), asset_id=heater.id, intent_id="one", ts=h.clock.now)
        )
        assert first.kind is DecisionKind.ACCEPTED
        h.states[heater.id] = low
        h.clock.advance(10)
        lock = h.gate._lock(heater.id)
        await lock.acquire()
        up = asyncio.ensure_future(
            h.gate.submit(
                make_intent(StepAction(step=2), asset_id=heater.id, intent_id="up", ts=h.clock.now)
            )
        )
        for _ in range(20):
            await asyncio.sleep(0)  # the submit passes the invariants and waits for the lock
        assert not up.done()
        gone = {"sensor.heater_power": Sample(None, Unit.W, h.clock.now, Quality.UNAVAILABLE)}
        assert await h.gate.check_device(heater.id, gone, low) == ()
        slot = h.gate._limiter.last_write(heater.id)
        lock.release()
        decision = await up
        return decision, slot == h.gate._limiter.last_write(heater.id)

    decision, slot_untouched = asyncio.run(scenario())
    assert decision.kind is DecisionKind.REJECTED  # type: ignore[attr-defined]
    assert [r.key for r in decision.reasons] == ["safety.sensor_grace"]  # type: ignore[attr-defined]
    assert [i.action for i in spy.applied] == [StepAction(step=1)]
    assert slot_untouched


class DropoutDuringSave(MemoryRuntimeStore):
    """A store whose first save of a taken-over runtime lets another task run a device check."""

    def __init__(self) -> None:
        super().__init__()
        self.hook: object = None

    async def save_runtime(self, runtime: DeviceRuntime) -> None:
        if self.hook is not None and runtime.baseline is not None:
            hook, self.hook = self.hook, None
            await hook()  # type: ignore[operator]
        await super().save_runtime(runtime)


def test_a_dropout_while_the_baseline_is_saved_blocks_the_take_over() -> None:
    """Review of PR 8-A, R3-4: saving the baseline awaits too, after the re-check that follows
    the read-back. The write is refused, the write slot is returned and the take-over is taken
    back: the device is not under control and no baseline is left in the store."""
    store = DropoutDuringSave()
    h = make_harness((switch_device(),), settings=FAST, store=store)

    async def dropout() -> None:
        gone = {"sensor.pool_power": Sample(None, Unit.W, h.clock.now, Quality.UNAVAILABLE)}
        assert await h.gate.check_device("pool", gone, h.states["pool"]) == ()

    store.hook = dropout
    d = asyncio.run(
        h.gate.submit(
            make_intent(SwitchAction(on=True), asset_id="pool", intent_id="up", ts=h.clock.now)
        )
    )
    assert d.kind is DecisionKind.REJECTED
    assert [r.key for r in d.reasons] == ["safety.sensor_grace"]
    assert h.actuators["pool"].applied == []
    rt = h.gate.runtime_of("pool")
    assert rt is not None
    assert not rt.under_control
    stored = asyncio.run(store.all_runtimes())
    assert all(not r.under_control for r in stored)
    assert h.gate._limiter.last_write("pool") is None


def test_a_blocked_take_over_leaves_the_runtime_as_it_was() -> None:
    """The undo gives back everything the take-over wrote: baseline, its time, the device
    identity and the recorded base. Nothing of a write that never happened stays behind."""
    store = DropoutDuringSave()
    ac = climate_device()
    inputs = GateInputs(flows=flows(), surplus=surplus(9000.0, 100.0))
    h = make_harness((ac,), settings=FAST, inputs=inputs, store=store, observed={"ac": shift(24.0)})
    h.states["ac"] = DeviceState(on=True, mode="cool", setpoint_c=24.0)
    before = runtime("ac", last_off_ts=T0 - timedelta(hours=1))
    asyncio.run(store.save_runtime(before))

    async def dropout() -> None:
        gone = {"sensor.ac_power": Sample(None, Unit.W, h.clock.now, Quality.UNAVAILABLE)}
        assert await h.gate.check_device("ac", gone, h.states["ac"]) == ()

    store.hook = dropout
    d = asyncio.run(
        h.gate.submit(make_intent(shift(23.0), asset_id="ac", intent_id="up", ts=h.clock.now))
    )
    assert d.kind is DecisionKind.REJECTED
    assert [r.key for r in d.reasons] == ["safety.sensor_grace"]
    assert h.actuators["ac"].applied == []
    assert h.gate.runtime_of("ac") == before
    assert asyncio.run(store.load_runtime("ac")) == before


def test_an_emergency_stop_while_the_baseline_is_saved_blocks_the_take_over() -> None:
    """The check after the save is the whole re-check, not W1 alone: an emergency stop that
    arrives while the baseline is written must not be followed by a switch-on."""
    store = DropoutDuringSave()
    h = make_harness((switch_device(),), settings=FAST, store=store)
    stopping: list[asyncio.Future[None]] = []

    async def stop() -> None:
        stopping.append(asyncio.ensure_future(h.gate.emergency_stop()))
        for _ in range(5):
            await asyncio.sleep(0)  # the stop is set and waits for the device lock
        assert h.gate.emergency_stopped

    async def scenario() -> Decision:
        store.hook = stop
        intent = make_intent(SwitchAction(on=True), asset_id="pool", intent_id="up", ts=T0)
        decision = await h.gate.submit(intent)
        await stopping[0]
        return decision

    d = asyncio.run(scenario())
    assert d.kind is DecisionKind.REJECTED
    assert [r.key for r in d.reasons] == ["safety.emergency_stop"]
    assert h.actuators["pool"].applied == []
    assert h.actuators["pool"].released == []  # nothing was taken over, nothing to restore
    rt = h.gate.runtime_of("pool")
    assert rt is not None
    assert not rt.under_control
    assert h.gate._limiter.last_write("pool") is None

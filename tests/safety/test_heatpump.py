# SPDX-License-Identifier: Apache-2.0
"""Heat-pump invariants H1-H5 (PR 6-K, plan WP11): SG-Ready states, dwell, probe, lift, fail-safe.

Unit cases per rule, hypothesis properties over random actions and situations, and the gate path
of an SG-Ready device (judged since 6-K instead of rejected as not supported).
"""

from __future__ import annotations

import asyncio
from datetime import timedelta

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from pydantic import ValidationError

from suncore.core.control import DeviceState, GateInputs, PowerEstimate
from suncore.core.decisions import (
    Action,
    DecisionKind,
    ModeAction,
    ReleaseAction,
    SetpointAction,
    StepAction,
    SwitchAction,
)
from suncore.core.devices import (
    ComfortBand,
    DeviceConfig,
    DeviceKind,
    PowerModel,
    PowerModelKind,
    SetpointControl,
    SgContacts,
    SgReadyControl,
    behaviour_mode_capped,
)
from suncore.core.grid import GridState, Para14aStatus
from suncore.core.identity import identity_token, identity_token_before_allow_forced
from suncore.core.sgready import (
    FailsafeCause,
    contact_path,
    heat_pump_failsafe,
    sg_step_of,
)
from suncore.core.signals import Quality
from suncore.core.site import EntityRef
from suncore.safety.grid import GridSafety
from suncore.safety.invariants import InvariantContext, check_change, evaluate, expected_power_w
from suncore.safety.overrides import echoing, judge, release_unconfirmed, supersede
from suncore.safety.runtime import DeviceRuntime, SentAction
from tests.safety.helpers import SETTINGS, T0, SpyActuator, flows, make_intent, surplus
from tests.safety.test_gate import Harness, make_harness

NORMAL = SgContacts(a=False, b=False)
INTENSIFIED = SgContacts(a=False, b=True)
FORCED = SgContacts(a=True, b=True)
BLOCK = SgContacts(a=True, b=False)
MAX_C = 55.0


def sg_device(
    *,
    allow_forced: bool = False,
    probe: bool = True,
    para14a: bool = False,
    min_run_s: int = 0,
    max_switches_per_hour: int | None = None,
) -> DeviceConfig:
    entities = {
        "contact_a": EntityRef(entity_id="switch.hp_a"),
        "contact_b": EntityRef(entity_id="switch.hp_b"),
    }
    if probe:
        entities["temperature"] = EntityRef(entity_id="sensor.hp_tank")
    return DeviceConfig(
        id="hp",
        template_id="generic.heat_pump_sg_ready",
        name="Heat pump",
        kind=DeviceKind.HEAT_PUMP,
        entities=entities,
        power_model=PowerModel(kind=PowerModelKind.NOMINAL, nominal_w=2000),
        control=SgReadyControl(
            kind="sg_ready",
            contact_a="contact_a",
            contact_b="contact_b",
            normal=NORMAL,
            intensified=INTENSIFIED,
            forced=FORCED,
            allow_forced=allow_forced,
        ),
        comfort=ComfortBand(min_c=40.0, max_c=MAX_C),
        para14a=para14a,
        min_run_s=min_run_s,
        max_switches_per_hour=max_switches_per_hour,
        behaviour_confirmed=True,
    )


def lift_device(*, para14a: bool = False) -> DeviceConfig:
    return DeviceConfig(
        id="dhw",
        template_id="generic.heat_pump_dhw_setpoint",
        name="Hot water",
        kind=DeviceKind.HEAT_PUMP,
        entities={"water_heater": EntityRef(entity_id="water_heater.dhw")},
        power_model=PowerModel(kind=PowerModelKind.NOMINAL, nominal_w=1500),
        control=SetpointControl(kind="setpoint", role="water_heater", shift_max_c=8, step_c=1),
        comfort=ComfortBand(min_c=45.0, max_c=60.0),
        para14a=para14a,
    )


def ctx(
    action: Action,
    device: DeviceConfig,
    *,
    step: int | None = 0,
    temperature_c: float | None = 45.0,
    rt: DeviceRuntime | None = None,
    grid: GridSafety | None = None,
    surplus_w: float = 5000.0,
) -> InvariantContext:
    state = DeviceState(
        step=step, on=None if step is None else step > 0, temperature_c=temperature_c
    )
    if isinstance(device.control, SetpointControl):
        state = DeviceState(on=True, mode="heat", setpoint_c=50.0)
    return InvariantContext(
        action=action,
        device=device,
        state=state,
        runtime=rt or DeviceRuntime(device_id=device.id),
        now=T0,
        settings=SETTINGS,
        flows=flows(grid_w=-surplus_w),
        surplus=surplus(surplus_w),
        estimate=PowerEstimate(value_w=0.0, uncertainty_w=0.0, quality=Quality.OK),
        grid=grid or GridSafety(),
    )


def keys(reasons: tuple[object, ...]) -> list[str]:
    return [r.key for r in reasons]  # type: ignore[attr-defined]


# --- core rules ---------------------------------------------------------------------------------


def test_steps_map_to_states_and_state_1_has_none() -> None:
    control = sg_device(allow_forced=True).control
    assert isinstance(control, SgReadyControl)
    assert sg_step_of(control, NORMAL) == 0
    assert sg_step_of(control, INTENSIFIED) == 1
    assert sg_step_of(control, FORCED) == 2
    assert sg_step_of(control, BLOCK) is None
    no_forced = sg_device().control
    assert isinstance(no_forced, SgReadyControl)
    assert sg_step_of(no_forced, FORCED) is None  # state 4 is not writable without opt-in


@given(
    a=st.sampled_from([NORMAL, INTENSIFIED, FORCED, BLOCK]),
    b=st.sampled_from([NORMAL, INTENSIFIED, FORCED]),
    forced=st.booleans(),
)
def test_contact_paths_never_pass_the_block(a: SgContacts, b: SgContacts, forced: bool) -> None:
    control = sg_device(allow_forced=forced).control
    assert isinstance(control, SgReadyControl)
    path = contact_path(control, a, b)
    if path is None:
        return
    current = a
    for pair in path:
        assert (pair.a != current.a) + (pair.b != current.b) == 1  # one contact at a time
        current = pair
        if pair != b:
            assert pair in control.steps  # an intermediate pair is a writable state
        assert pair != BLOCK
    assert current == b or not path


def test_failsafe_causes() -> None:
    device = sg_device(para14a=True)
    ok = DeviceState(step=1, temperature_c=45.0)
    assert heat_pump_failsafe(device, ok, island=False, para14a_dimmed=False) is None
    assert (
        heat_pump_failsafe(device, DeviceState(step=1), island=False, para14a_dimmed=False)
        is FailsafeCause.TEMPERATURE_UNKNOWN
    )
    hot = DeviceState(step=1, temperature_c=MAX_C)
    assert heat_pump_failsafe(device, hot, island=False, para14a_dimmed=False) is (
        FailsafeCause.HEAT_LIMIT
    )
    assert heat_pump_failsafe(device, ok, island=False, para14a_dimmed=True) is (
        FailsafeCause.PARA14A
    )
    assert heat_pump_failsafe(device, ok, island=True, para14a_dimmed=False) is (
        FailsafeCause.ISLAND
    )
    unflagged = sg_device()
    assert heat_pump_failsafe(unflagged, ok, island=False, para14a_dimmed=True) is None
    assert heat_pump_failsafe(sg_device(probe=False), ok, island=False, para14a_dimmed=False) is (
        FailsafeCause.NO_PROBE
    )
    assert heat_pump_failsafe(lift_device(para14a=True), None, island=False, para14a_dimmed=True)
    assert heat_pump_failsafe(lift_device(), None, island=False, para14a_dimmed=False) is None


# --- H1 / H2 ------------------------------------------------------------------------------------


def test_h1_only_writable_states() -> None:
    device = sg_device()
    assert "safety.sg_action_invalid" in keys(evaluate(ctx(SwitchAction(on=True), device)))
    assert "safety.sg_action_invalid" in keys(evaluate(ctx(ModeAction(mode="sg:10"), device)))
    assert "safety.sg_state_invalid" in keys(evaluate(ctx(StepAction(step=3), device)))
    assert evaluate(ctx(StepAction(step=1), device)) == ()


def test_h2_state_4_only_with_allow_forced() -> None:
    assert "safety.sg_forced_not_allowed" in keys(evaluate(ctx(StepAction(step=2), sg_device())))
    assert evaluate(ctx(StepAction(step=2), sg_device(allow_forced=True))) == ()


# --- H3 -----------------------------------------------------------------------------------------


def test_h3_dwell_between_state_changes() -> None:
    device = sg_device(allow_forced=True)
    recent = DeviceRuntime(device_id="hp", last_write_ts=T0 - timedelta(seconds=300))
    reasons = evaluate(ctx(StepAction(step=2), device, step=1, rt=recent))
    assert keys(reasons) == ["safety.sg_dwell"]
    assert reasons[0].args == {"remaining_s": 300, "state": 4}
    old = DeviceRuntime(device_id="hp", last_write_ts=T0 - timedelta(seconds=600))
    assert evaluate(ctx(StepAction(step=2), device, step=1, rt=old)) == ()


# --- H4 -----------------------------------------------------------------------------------------


def test_h4_probe_needed_and_heat_limit() -> None:
    assert "safety.sg_needs_probe" in keys(
        evaluate(ctx(StepAction(step=1), sg_device(probe=False)))
    )
    assert "safety.heat_temperature_unknown" in keys(
        evaluate(ctx(StepAction(step=1), sg_device(), temperature_c=None))
    )
    assert "safety.heat_limit" in keys(
        evaluate(ctx(StepAction(step=1), sg_device(), temperature_c=MAX_C))
    )


def test_h4_lift_never_below_base_nor_outside_the_band() -> None:
    device = lift_device()
    below = SetpointAction(setpoint_c=48.0, base_c=50.0)
    assert "safety.lift_below_base" in keys(evaluate(ctx(below, device)))
    above = SetpointAction(setpoint_c=62.0, base_c=50.0)
    assert "safety.comfort_band" in keys(evaluate(ctx(above, device)))
    assert evaluate(ctx(SetpointAction(setpoint_c=55.0, base_c=50.0), device)) == ()


# --- H5 -----------------------------------------------------------------------------------------


DIMMED = GridSafety(para14a_status=Para14aStatus.ACTIVE, para14a_budget_w=10_000.0)
ISLAND = GridSafety(grid_state=GridState.ISLAND)


def test_h5_no_increase_while_dimmed_or_in_island() -> None:
    flagged = sg_device(para14a=True)
    reasons = evaluate(ctx(StepAction(step=1), flagged, grid=DIMMED))
    assert "safety.heat_pump_failsafe" in keys(reasons)
    assert "safety.heat_pump_failsafe" in keys(
        evaluate(ctx(StepAction(step=1), flagged, grid=ISLAND))
    )
    lift = SetpointAction(setpoint_c=55.0, base_c=50.0)
    assert "safety.heat_pump_failsafe" in keys(
        evaluate(ctx(lift, lift_device(para14a=True), grid=DIMMED))
    )


def test_h5_failsafe_return_ignores_dwell_min_run_and_switch_limit() -> None:
    device = sg_device(para14a=True, min_run_s=3600, max_switches_per_hour=1)
    busy = DeviceRuntime(
        device_id="hp",
        last_on_ts=T0 - timedelta(seconds=60),
        last_write_ts=T0 - timedelta(seconds=60),
        switch_times=(T0 - timedelta(seconds=60),),
    )
    down = StepAction(step=0)
    # Without a cause, the protections hold the heat pump in state 3.
    held = keys(evaluate(ctx(down, device, step=1, rt=busy)))
    assert "safety.sg_dwell" in held
    assert "safety.min_run" in held
    # Every fail-safe cause returns it to state 2 at once.
    for situation in (
        {"temperature_c": None},
        {"temperature_c": MAX_C + 1},
        {"grid": DIMMED},
        {"grid": ISLAND},
    ):
        assert evaluate(ctx(down, device, step=1, rt=busy, **situation)) == ()  # type: ignore[arg-type]


@settings(max_examples=400, deadline=None)
@given(
    step=st.integers(min_value=0, max_value=4),
    current=st.one_of(st.none(), st.integers(min_value=0, max_value=2)),
    forced=st.booleans(),
    probe=st.booleans(),
    temperature=st.one_of(st.none(), st.floats(min_value=0, max_value=90)),
    since_write=st.one_of(st.none(), st.integers(min_value=0, max_value=1200)),
    island=st.booleans(),
    dimmed=st.booleans(),
)
def test_property_h1_h5(  # noqa: PLR0917
    step: int,
    current: int | None,
    forced: bool,
    probe: bool,
    temperature: float | None,
    since_write: int | None,
    island: bool,
    dimmed: bool,
) -> None:
    device = sg_device(allow_forced=forced, probe=probe, para14a=True)
    rt = DeviceRuntime(
        device_id="hp",
        last_write_ts=None if since_write is None else T0 - timedelta(seconds=since_write),
    )
    grid = GridSafety(
        grid_state=GridState.ISLAND if island else GridState.CONNECTED,
        para14a_status=Para14aStatus.ACTIVE if dimmed else Para14aStatus.INACTIVE,
        para14a_budget_w=100_000.0,
    )
    reasons = evaluate(
        ctx(
            StepAction(step=step), device, step=current, temperature_c=temperature, rt=rt, grid=grid
        )
    )
    if not reasons:
        # H1/H2: only writable states pass, state 4 only with the opt-in.
        assert step in (0, 1) or (step == 2 and forced)
        if step > 0 and current != step:
            assert probe  # H4: a probe and a temperature below the maximum
            assert temperature is not None
            assert temperature < MAX_C
            assert not island
            assert not dimmed
            assert since_write is None or since_write >= 600 or current == step  # H3
    # A release is never judged here.
    assert evaluate(ctx(ReleaseAction(), device, step=current, rt=rt, grid=grid)) == ()


def test_expected_power_of_sg_steps() -> None:
    device = sg_device(allow_forced=True)
    assert expected_power_w(StepAction(step=0), device) == 0.0
    assert expected_power_w(StepAction(step=1), device) == 2000.0
    assert expected_power_w(StepAction(step=2), device) == 2000.0


# --- the gate -----------------------------------------------------------------------------------


def test_gate_writes_state_3_on_surplus_and_rejects_state_1() -> None:
    device = sg_device()
    h = make_harness(
        devices=(device,),
        observed={"hp": StepAction(step=0)},
        inputs=GateInputs(flows=flows(), surplus=surplus(5000.0), ts=T0),
    )
    h.states["hp"] = DeviceState(step=0, on=False, temperature_c=45.0)
    decision = asyncio.run(h.gate.submit(make_intent(StepAction(step=1), asset_id="hp")))
    assert decision.kind is DecisionKind.ACCEPTED, decision.reasons
    bad = asyncio.run(h.gate.submit(make_intent(StepAction(step=3), asset_id="hp")))
    assert bad.kind is DecisionKind.REJECTED


def test_gate_unconfirmed_sg_device_is_capped_at_assisted() -> None:
    device = sg_device().model_copy(update={"behaviour_confirmed": False})
    h = make_harness(devices=(device,), observed={"hp": StepAction(step=0)})
    h.states["hp"] = DeviceState(step=0, on=False, temperature_c=45.0)
    decision = asyncio.run(h.gate.submit(make_intent(StepAction(step=1), asset_id="hp")))
    assert decision.kind is DecisionKind.PROPOSED


def test_restart_hysteresis_after_the_comfort_maximum() -> None:
    from suncore.core.sgready import SG_RESTART_K, sg_restart_c  # noqa: PLC0415

    device = sg_device()
    assert device.comfort is not None
    restart = device.comfort.max_c - SG_RESTART_K
    assert sg_restart_c(device, DeviceState(step=0, temperature_c=restart + 0.5)) == restart
    assert sg_restart_c(device, DeviceState(step=0, temperature_c=restart)) is None
    assert sg_restart_c(device, DeviceState(step=0)) is None  # unknown: a fail-safe cause
    assert sg_restart_c(lift_device(), DeviceState(temperature_c=60.0)) is None


def test_gate_unconfirmed_lift_is_capped_at_assisted() -> None:
    """Review 6-K A2: the heat pump's set-point lift is a Phase 6 family as well."""
    device = lift_device()
    assert behaviour_mode_capped(device)
    assert not behaviour_mode_capped(device.model_copy(update={"behaviour_confirmed": True}))
    h = make_harness(
        devices=(device,),
        observed={"dhw": SetpointAction(setpoint_c=50.0, base_c=50.0)},
        inputs=GateInputs(flows=flows(), surplus=surplus(5000.0), ts=T0),
    )
    h.states["dhw"] = DeviceState(on=True, mode="heat", setpoint_c=50.0)
    lift = SetpointAction(setpoint_c=52.0, base_c=50.0)
    decision = asyncio.run(h.gate.submit(make_intent(lift, asset_id="dhw")))
    assert decision.kind is DecisionKind.PROPOSED


def test_h4_lift_base_is_the_users_baseline_not_the_controllers_base() -> None:
    """Review 6-K A3: a controller ``base_c`` below the user's set-point does not lower H4."""
    device = lift_device()
    rt = DeviceRuntime(
        device_id="dhw",
        baseline=SetpointAction(setpoint_c=50.0, base_c=50.0),
        base_setpoint_c=46.0,  # what the gate copied from the controller's last intent
    )
    sneaky = SetpointAction(setpoint_c=47.0, base_c=46.0)
    assert "safety.lift_below_base" in keys(evaluate(ctx(sneaky, device, rt=rt)))
    assert evaluate(ctx(SetpointAction(setpoint_c=52.0, base_c=46.0), device, rt=rt)) == ()
    # without a set-point baseline the runtime's base applies
    plain = DeviceRuntime(device_id="dhw", baseline=SwitchAction(on=True), base_setpoint_c=50.0)
    assert "safety.lift_below_base" in keys(evaluate(ctx(sneaky, device, rt=plain)))
    # ... but only while the device is under control: after a release nobody keeps the record
    # current, so one left from an earlier episode says nothing (review of Phase 8-A, B1). The
    # observed set-point (50 °C) is the user's then, not what the action claims.
    left_over = DeviceRuntime(device_id="dhw", base_setpoint_c=40.0)
    assert "safety.lift_below_base" in keys(evaluate(ctx(sneaky, device, rt=left_over)))


def test_a_lift_never_switches_the_heat_pump_on() -> None:
    """Review 6-K A5: ``allow_switch_on`` is a climate option; a lift device rejects it."""
    payload = {
        **lift_device().model_dump(mode="json"),
        "allow_switch_on": True,
        "switch_on_hvac_mode": "heat",
    }
    with pytest.raises(ValidationError, match="allow_switch_on"):
        DeviceConfig.model_validate(payload)


# --- slow read-back (safety review of the manufacturer templates, N1, N2, N4) ---------------------

BASE_50 = SetpointAction(setpoint_c=50.0, base_c=50.0)
LIFT_55 = SetpointAction(setpoint_c=55.0, base_c=50.0)


def test_taking_a_lift_back_does_not_wait_for_its_echo() -> None:
    """N2: Home Assistant still reports 50 after 55 was sent; writing 50 is a change."""
    device = lift_device()
    pending = DeviceRuntime(device_id="dhw", baseline=BASE_50, pending_action=LIFT_55)
    confirmed = DeviceRuntime(device_id="dhw", baseline=BASE_50, last_written=LIFT_55)
    same = DeviceRuntime(device_id="dhw", baseline=BASE_50, last_written=BASE_50)
    for rt, rejected in ((pending, False), (confirmed, False), (same, True)):
        verdict = check_change(ctx(BASE_50, device, rt=rt))
        assert (verdict is not None) is rejected
    # a device SunCore does not control: only the observed state counts
    assert check_change(ctx(BASE_50, device)) is not None


def test_the_late_echo_of_a_replaced_write_is_no_manual_change() -> None:
    rt = DeviceRuntime(
        device_id="dhw",
        baseline=BASE_50,
        last_written=BASE_50,
        superseded=(SentAction(action=LIFT_55, ts=T0),),
        last_write_ts=T0 + timedelta(seconds=60),
    )
    echo = SetpointAction(setpoint_c=55.0, base_c=55.0)
    user = SetpointAction(setpoint_c=52.0, base_c=52.0)
    soon, later = T0 + timedelta(seconds=240), T0 + timedelta(seconds=361)
    assert not judge(echo, rt, soon, settle_s=60).override
    assert judge(user, rt, soon, settle_s=60).override
    assert judge(echo, rt, later, settle_s=60).override
    # a newer write does not renew the window: the same value is then the user's (R3-1)
    renewed = rt.model_copy(update={"last_write_ts": later})
    assert judge(echo, renewed, later + timedelta(seconds=61), settle_s=60).override


def test_replaced_writes_are_remembered_each_for_its_own_window() -> None:
    a, b, c = (SetpointAction(setpoint_c=x, base_c=50.0) for x in (52.0, 53.0, 50.0))
    rt = DeviceRuntime(device_id="dhw", baseline=BASE_50, pending_action=a, pending_ts=T0)
    rt = supersede(rt, b, T0 + timedelta(seconds=100), 60)
    t1 = T0 + timedelta(seconds=100)
    rt = rt.model_copy(update={"pending_action": b, "pending_ts": t1})
    rt = supersede(rt, c, T0 + timedelta(seconds=200), 60)
    assert [s.action for s in rt.superseded] == [a, b]  # R3-2
    assert [s.action for s in echoing(rt, T0 + timedelta(seconds=400), 60)] == [b]
    # an expired pending write is not remembered at all
    stale = DeviceRuntime(device_id="dhw", baseline=BASE_50, pending_action=a, pending_ts=T0)
    assert supersede(stale, c, T0 + timedelta(hours=4), 60).superseded == ()


def test_gate_a_value_replaced_hours_ago_is_a_manual_change() -> None:
    """R3-1: 52 unconfirmed, replaced by 50; hours later the user sets 52 right after a write."""
    device = lift_device().model_copy(update={"behaviour_confirmed": True})
    h = make_harness(
        devices=(device,),
        observed={"dhw": BASE_50},
        inputs=GateInputs(flows=flows(), surplus=surplus(5000.0), ts=T0),
    )
    h.states["dhw"] = DeviceState(on=True, mode="heat", setpoint_c=50.0)
    spy = h.actuators["dhw"]

    async def send(setpoint_c: float) -> None:
        action = SetpointAction(setpoint_c=setpoint_c, base_c=50.0)
        await h.gate.submit(
            make_intent(action, asset_id="dhw", ts=h.clock(), intent_id=f"i{setpoint_c}")
        )

    async def go() -> bool:
        spy.follow = False
        await send(52.0)
        h.clock.advance(60)
        await send(50.0)
        runtime = h.gate.runtime_of("dhw")
        assert runtime is not None
        assert [s.action.setpoint_c for s in runtime.superseded] == [52.0]  # type: ignore[union-attr]
        h.clock.advance(4 * 3600)
        await send(53.0)
        assert len(spy.applied) == 3
        h.clock.advance(60)
        user = SetpointAction(setpoint_c=52.0, base_c=52.0)
        return (await h.gate.observe("dhw", user)).override

    assert asyncio.run(go())


@pytest.mark.parametrize(("wait_s", "taken_over"), [(60, False), (400, True)])
def test_gate_takeover_after_a_release_needs_the_released_value(
    wait_s: int, taken_over: bool
) -> None:
    device = lift_device().model_copy(update={"behaviour_confirmed": True, "settle_s": 60})
    stale = SetpointAction(setpoint_c=55.0, base_c=55.0)
    h = make_harness(
        devices=(device,),
        observed={"dhw": stale},
        inputs=GateInputs(flows=flows(), surplus=surplus(5000.0), ts=T0),
    )
    h.states["dhw"] = DeviceState(on=True, mode="heat", setpoint_c=55.0)

    async def go() -> DeviceRuntime | None:
        released = DeviceRuntime(
            device_id="dhw",
            released_action=BASE_50,
            released_ts=h.clock() - timedelta(seconds=wait_s),
        )
        await h.store.save_runtime(released)
        await h.gate.recover()
        up = SetpointAction(setpoint_c=56.0, base_c=55.0)
        await h.gate.submit(make_intent(up, asset_id="dhw"))
        return h.gate.runtime_of("dhw")

    after = asyncio.run(go())
    assert after is not None
    assert after.under_control is taken_over
    assert (after.released_action is None) is taken_over
    assert bool(h.actuators["dhw"].applied) is taken_over


def test_release_is_unconfirmed_until_its_value_is_reported_or_the_window_ends() -> None:
    rt = DeviceRuntime(device_id="dhw", released_action=BASE_50, released_ts=T0)
    soon, later = T0 + timedelta(seconds=240), T0 + timedelta(seconds=361)
    assert release_unconfirmed(rt, LIFT_55, soon, 60)
    assert not release_unconfirmed(rt, BASE_50, soon, 60)
    assert not release_unconfirmed(rt, LIFT_55, later, 60)
    assert not release_unconfirmed(DeviceRuntime(device_id="dhw"), LIFT_55, soon, 60)


def test_a_device_controlled_across_the_update_is_still_given_back() -> None:
    """N4: the stored token predates the ``allow_forced`` marker."""
    device = sg_device(allow_forced=True)
    old = identity_token_before_allow_forced(device)
    assert old != identity_token(device)
    h = make_harness(devices=(device,), observed={device.id: StepAction(step=1)})
    stored = DeviceRuntime(
        device_id=device.id,
        baseline=StepAction(step=0),
        last_written=StepAction(step=1),
        identity=old,
    )

    async def go() -> DeviceRuntime | None:
        await h.store.save_runtime(stored)
        await h.gate.recover()
        return h.gate.runtime_of(device.id)

    after = asyncio.run(go())
    assert after is not None
    assert not after.under_control
    assert h.actuators[device.id].released == [StepAction(step=0)]


def _lift_harness(observed: Action) -> tuple[Harness, SpyActuator]:
    device = lift_device().model_copy(update={"behaviour_confirmed": True, "settle_s": 60})
    h = make_harness(
        devices=(device,),
        observed={"dhw": observed},
        inputs=GateInputs(flows=flows(), surplus=surplus(5000.0), ts=T0),
    )
    h.states["dhw"] = DeviceState(on=True, mode="heat", setpoint_c=50.0)
    return h, h.actuators["dhw"]


def test_a_change_inside_the_echo_window_is_judged_again() -> None:
    """Round 4, N1: the app reports a value once; ``poll`` judges it when no echo explains it."""
    user = SetpointAction(setpoint_c=52.0, base_c=52.0)
    h, spy = _lift_harness(user)

    async def go() -> None:
        await h.store.save_runtime(
            DeviceRuntime(
                device_id="dhw",
                baseline=BASE_50,
                base_setpoint_c=50.0,
                last_written=BASE_50,
                last_write_ts=T0,
                superseded=(SentAction(action=user, ts=T0),),
            )
        )
        await h.gate._runtime("dhw")
        h.clock.advance(100)
        assert not (await h.gate.observe("dhw", user)).override
        await h.gate.poll()
        lift = make_intent(LIFT_55, asset_id="dhw", ts=h.clock())
        assert (await h.gate.submit(lift)).kind is DecisionKind.REJECTED  # not over the user's 52
        runtime = h.gate.runtime_of("dhw")
        assert runtime is not None
        assert not runtime.override
        h.clock.advance(300)
        await h.gate.poll()

    asyncio.run(go())
    runtime = h.gate.runtime_of("dhw")
    assert runtime is not None
    assert runtime.override
    assert runtime.baseline == user
    assert spy.applied == []


@pytest.mark.parametrize("baseline", [BASE_50, SwitchAction(on=False)])
def test_a_heat_pump_released_while_off_gets_the_users_value_when_it_is_on(
    baseline: Action,
) -> None:
    """N3: the driver never sends a set-point to an off heater, so the gate owes it."""
    h, spy = _lift_harness(SwitchAction(on=False))
    stored = DeviceRuntime(
        device_id="dhw", baseline=baseline, base_setpoint_c=50.0, last_written=LIFT_55
    )

    async def go() -> None:
        await h.store.save_runtime(stored)
        await h.gate.recover()
        released = len(spy.released)
        spy.observed = SwitchAction(on=False)
        await h.gate.poll()
        assert len(spy.released) == released  # still off: nothing is sent
        spy.observed = SetpointAction(setpoint_c=55.0, base_c=55.0)
        up = make_intent(LIFT_55, asset_id="dhw", ts=h.clock())
        assert (await h.gate.submit(up)).kind is DecisionKind.REJECTED
        await h.gate.poll()
        assert spy.released[released:] == [BASE_50]
        await h.gate.poll()
        assert len(spy.released) == released + 1  # once

    asyncio.run(go())


def test_an_owed_value_is_dropped_when_the_user_has_set_another() -> None:
    h, spy = _lift_harness(SetpointAction(setpoint_c=47.0, base_c=47.0))

    async def go() -> DeviceRuntime | None:
        await h.store.save_runtime(
            DeviceRuntime(device_id="dhw", owed_action=BASE_50, owed_from=LIFT_55)
        )
        await h.gate.recover()
        await h.gate.poll()
        return h.gate.runtime_of("dhw")

    after = asyncio.run(go())
    assert after is not None
    assert after.owed_action is None
    assert spy.released == []


def test_overlapping_writes_keep_the_newer_one_pending() -> None:
    """Round 4, N2: the older write's confirmation comes while the newer one is unread."""
    h, spy = _lift_harness(BASE_50)
    spy.follow = False
    older = SetpointAction(setpoint_c=53.0, base_c=50.0)
    inner = h.gate._sleep
    nested = False

    async def sleep(seconds: float) -> None:
        nonlocal nested
        if not nested:
            nested = True
            h.clock.advance(10)
            await h.gate.submit(
                make_intent(LIFT_55, asset_id="dhw", ts=h.clock(), intent_id="newer")
            )
        await inner(seconds)

    h.gate._sleep = sleep  # type: ignore[method-assign]
    asyncio.run(h.gate.submit(make_intent(older, asset_id="dhw")))
    runtime = h.gate.runtime_of("dhw")
    assert runtime is not None
    assert [i.action for i in spy.applied] == [older, LIFT_55]
    assert runtime.pending_action == LIFT_55
    assert [s.action for s in runtime.superseded] == [older]


def test_a_release_the_integration_dropped_is_sent_again_when_the_lift_shows_up() -> None:
    """``lg_thinq`` ignores a set-point equal to the one it still reports."""
    h, spy = _lift_harness(BASE_50)
    stored = DeviceRuntime(
        device_id="dhw", baseline=BASE_50, base_setpoint_c=50.0, pending_action=LIFT_55
    )

    async def go() -> None:
        await h.store.save_runtime(stored)
        await h.gate.recover()
        assert spy.released == [BASE_50]
        await h.gate.poll()
        assert spy.released == [BASE_50]  # still the value from before the lift: wait
        spy.observed = SetpointAction(setpoint_c=55.0, base_c=55.0)
        h.clock.advance(120)
        await h.gate.poll()
        await h.gate.poll()
        assert spy.released == [BASE_50, BASE_50]

    asyncio.run(go())


def test_nothing_stays_owed_after_the_echo_window() -> None:
    h, spy = _lift_harness(BASE_50)
    stored = DeviceRuntime(
        device_id="dhw", baseline=BASE_50, base_setpoint_c=50.0, pending_action=LIFT_55
    )

    async def go() -> DeviceRuntime | None:
        await h.store.save_runtime(stored)
        await h.gate.recover()
        h.clock.advance(361)
        await h.gate.poll()
        return h.gate.runtime_of("dhw")

    after = asyncio.run(go())
    assert after is not None
    assert after.owed_action is None
    assert spy.released == [BASE_50]


def test_a_failed_newer_write_replaces_nothing() -> None:
    """Round 5, F1: the older write reached the device; it is no manual change later."""
    h, spy = _lift_harness(BASE_50)
    older = SetpointAction(setpoint_c=53.0, base_c=50.0)
    inner = h.gate._sleep
    nested = False

    async def sleep(seconds: float) -> None:
        nonlocal nested
        if not nested:
            nested = True
            h.clock.advance(10)
            spy.fail_apply = RuntimeError("cloud")
            await h.gate.submit(
                make_intent(LIFT_55, asset_id="dhw", ts=h.clock(), intent_id="newer")
            )
        await inner(seconds)

    h.gate._sleep = sleep  # type: ignore[method-assign]

    async def go() -> None:
        first = await h.gate.submit(make_intent(older, asset_id="dhw"))
        assert first.kind is DecisionKind.ACCEPTED
        await h.gate.observe("dhw", older)
        h.clock.advance(400)
        await h.gate.poll()

    asyncio.run(go())
    runtime = h.gate.runtime_of("dhw")
    assert runtime is not None
    assert runtime.last_written == older
    assert not runtime.override
    assert runtime.baseline == BASE_50


def test_nothing_is_owed_after_the_user_changed_a_confirmed_lift() -> None:
    """Round 5, F2: the user's later choice of SunCore's old value is not written over."""
    user = SetpointAction(setpoint_c=52.0, base_c=52.0)
    h, spy = _lift_harness(user)

    async def go() -> None:
        await h.store.save_runtime(
            DeviceRuntime(
                device_id="dhw", baseline=BASE_50, base_setpoint_c=50.0, last_written=LIFT_55
            )
        )
        await h.gate.recover()
        assert spy.released == [user]
        spy.observed = SetpointAction(setpoint_c=55.0, base_c=55.0)
        h.clock.advance(30)
        await h.gate.poll()
        assert spy.released == [user]

    asyncio.run(go())


def test_a_give_back_is_logged_and_backs_off_when_it_fails() -> None:
    h, spy = _lift_harness(SetpointAction(setpoint_c=55.0, base_c=55.0))

    async def go() -> None:
        await h.store.save_runtime(
            DeviceRuntime(device_id="dhw", owed_action=BASE_50, owed_from=LIFT_55)
        )
        await h.gate.recover()
        spy.fail_release = RuntimeError("offline")
        await h.gate.poll()
        await h.gate.poll()  # inside the back-off
        assert h.kinds() == ["failed"]
        spy.fail_release = None
        h.clock.advance(3600)
        await h.gate.poll()
        assert h.kinds() == ["failed", "accepted"]
        assert spy.released == [BASE_50]

    asyncio.run(go())

# SPDX-License-Identifier: Apache-2.0
"""The grace periods at the gate (Phase 8, plan package 1; invariant W1).

While the watchdog bridges a missing input of a device, the gate releases nothing and refuses
every load increase for it; lowering, switching off and releasing stay possible. During the
start-up grace nothing is written at all.
"""

from __future__ import annotations

import asyncio
import dataclasses

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from suncore.core.control import ControlSettings, DeviceState, GateInputs, PowerEstimate
from suncore.core.decisions import (
    Action,
    DecisionKind,
    Origin,
    PowerSetpointAction,
    ReleaseAction,
    SetpointAction,
    StepAction,
    SwitchAction,
)
from suncore.core.devices import DeviceConfig
from suncore.core.signals import Quality, Sample
from suncore.core.units import Unit
from suncore.safety.invariants import (
    InvariantContext,
    check_sensor_grace,
    command_raises,
    evaluate,
    is_load_increase,
    power_delta_w,
)
from suncore.safety.watchdog import sensor_grace_reason
from tests.safety.helpers import (
    T0,
    climate_device,
    continuous_device,
    flows,
    make_intent,
    runtime,
    steps_device,
    surplus,
    switch_device,
)
from tests.safety.test_gate import ASSISTED, SHADOW, Harness, _take_over, make_harness
from tests.safety.test_invariants import SETTINGS as INVARIANT_SETTINGS
from tests.safety.test_invariants import contexts
from tests.safety.test_watchdog import samples as site_samples
from tests.safety.test_watchdog import site

GRACE = sensor_grace_reason("sensor.pool_power")
FAST = ControlSettings(min_write_interval_s=1.0, default_settle_s=0)
"""Default grace periods (60 s / 180 s), quick writes."""


def missing(h: Harness) -> dict[str, Sample]:
    return {"sensor.pool_power": Sample(None, Unit.W, h.clock.now, Quality.UNAVAILABLE)}


def check_pool(h: Harness, state: DeviceState | None = None) -> tuple[object, ...]:
    return asyncio.run(
        h.gate.check_device("pool", missing(h), state if state is not None else h.states["pool"])
    )


def submit(h: Harness, action: Action, intent_id: str, *, asset_id: str = "pool") -> object:
    return asyncio.run(
        h.gate.submit(make_intent(action, asset_id=asset_id, intent_id=intent_id, ts=h.clock.now))
    )


# --- the invariant ---------------------------------------------------------------------------


def ctx(action: Action, *, state: DeviceState, grace: bool = True) -> InvariantContext:
    device = switch_device() if isinstance(action, SwitchAction) else climate_device()
    return InvariantContext(
        action=action,
        device=device,
        state=state,
        runtime=runtime(device.id),
        now=T0,
        settings=INVARIANT_SETTINGS,
        sensor_grace=GRACE if grace else None,
    )


def test_w1_refuses_an_increase_and_allows_a_decrease() -> None:
    off, on = DeviceState(on=False), DeviceState(on=True)
    assert check_sensor_grace(ctx(SwitchAction(on=True), state=off)) == GRACE
    assert check_sensor_grace(ctx(SwitchAction(on=False), state=on)) is None
    assert check_sensor_grace(ctx(ReleaseAction(), state=on)) is None
    assert check_sensor_grace(ctx(SwitchAction(on=True), state=off, grace=False)) is None


def test_w1_counts_an_increase_of_unknown_size_as_an_increase() -> None:
    """A set-point shift away from the base on a unit whose state is unknown: no estimate, no
    known on/off - the added demand cannot be bounded, so it is refused."""
    unknown = DeviceState(quality=Quality.UNAVAILABLE)
    action = SetpointAction(setpoint_c=22.0, base_c=24.0)
    assert is_load_increase(ctx(action, state=unknown))
    assert check_sensor_grace(ctx(action, state=unknown)) == GRACE


@settings(max_examples=300, deadline=None)
@given(contexts)
def test_w1_property_no_increase_passes_while_an_input_is_bridged(c: InvariantContext) -> None:
    """For any context: with the grace set, whatever passes every invariant is not a command
    that raises; the grace never removes another violation; without it nothing changes. (What
    "raises" means physically: ``tests/safety/test_command_raises.py``.)"""
    bridged = dataclasses.replace(c, sensor_grace=GRACE)
    violations = evaluate(bridged)
    if command_raises(c):
        assert GRACE in violations
    else:
        assert GRACE not in violations
    assert [v for v in violations if v != GRACE] == list(evaluate(c))
    assert check_sensor_grace(c) is None


# --- W1 on devices with levels (control-safety review of 8-A, F1) ------------------------------
#
# While its power sensor is bridged a measured model's estimate is ``UNAVAILABLE``. The current
# power then comes from the level the device is observed at; taking the nominal power for a
# running device had called every step up "no increase".

BRIDGED = PowerEstimate(value_w=1000.0, uncertainty_w=30.0, quality=Quality.UNAVAILABLE)
"""What ``MeasuredPowerModel.estimate`` returns while its sensor is unavailable."""
ESTIMATES = [None, BRIDGED]
STEP_W = (0.0, 1000.0, 3000.0)
"""The table of ``steps_device``."""


def level_ctx(
    device: DeviceConfig,
    state: DeviceState,
    action: Action,
    estimate: PowerEstimate | None,
    *,
    importing: bool = False,
) -> InvariantContext:
    return InvariantContext(
        action=action,
        device=device,
        state=state,
        runtime=runtime(device.id),
        now=T0,
        settings=INVARIANT_SETTINGS,
        estimate=estimate,
        flows=flows(grid_w=200.0) if importing else flows(),
        surplus=surplus(0.0, 0.0) if importing else surplus(5000.0, 100.0),
        sensor_grace=GRACE,
    )


@pytest.mark.parametrize("estimate", ESTIMATES)
def test_w1_refuses_a_step_up_of_a_running_heater(estimate: PowerEstimate | None) -> None:
    heater = steps_device()
    running = DeviceState(on=True, step=1)  # 1000 W of 3000 W nominal
    up = level_ctx(heater, running, StepAction(step=2), estimate)
    assert power_delta_w(up) == 2000.0
    assert check_sensor_grace(up) == GRACE
    assert check_sensor_grace(level_ctx(heater, running, StepAction(step=1), estimate)) is None
    assert check_sensor_grace(level_ctx(heater, running, StepAction(step=0), estimate)) is None
    top = DeviceState(on=True, step=2)
    assert check_sensor_grace(level_ctx(heater, top, StepAction(step=1), estimate)) is None


@pytest.mark.parametrize("estimate", ESTIMATES)
def test_w1_refuses_a_higher_value_of_a_running_continuous_load(
    estimate: PowerEstimate | None,
) -> None:
    dimmer = continuous_device()
    running = DeviceState(on=True, value=500.0)
    up = level_ctx(dimmer, running, PowerSetpointAction(power_w=2500.0), estimate)
    assert power_delta_w(up) == 2000.0
    assert check_sensor_grace(up) == GRACE
    down = level_ctx(dimmer, running, PowerSetpointAction(power_w=200.0), estimate)
    assert check_sensor_grace(down) is None


@pytest.mark.parametrize("estimate", ESTIMATES)
def test_the_grid_rule_sees_the_same_step_up(estimate: PowerEstimate | None) -> None:
    """G1 shares the delta: without surplus and with the grid importing, the step up is refused
    for the grid as well, bridged or not (it passed as "no increase" before the fix)."""
    heater = steps_device()
    up = level_ctx(heater, DeviceState(on=True, step=1), StepAction(step=2), estimate)
    importing = dataclasses.replace(
        up, flows=flows(grid_w=200.0), surplus=surplus(0.0, 0.0), sensor_grace=None
    )
    assert "safety.grid_importing" in [r.key for r in evaluate(importing)]


@settings(max_examples=200, deadline=None)
@given(
    st.integers(0, 2),
    st.integers(0, 2),
    st.sampled_from(ESTIMATES),
    st.booleans(),
)
def test_w1_property_steps_follow_the_table_not_the_nominal_power(
    observed: int, target: int, estimate: PowerEstimate | None, importing: bool
) -> None:
    """The oracle is physical: the table power of the target step against the observed one."""
    state = DeviceState(on=observed > 0, step=observed)
    c = level_ctx(steps_device(), state, StepAction(step=target), estimate, importing=importing)
    raises = STEP_W[target] > STEP_W[observed]
    assert (check_sensor_grace(c) == GRACE) is raises
    assert (GRACE in evaluate(c)) is raises


@settings(max_examples=200, deadline=None)
@given(
    st.floats(0, 3000, allow_nan=False),
    st.floats(0, 3000, allow_nan=False),
    st.sampled_from(ESTIMATES),
)
def test_w1_property_a_continuous_load_follows_its_value(
    observed: float, target: float, estimate: PowerEstimate | None
) -> None:
    state = DeviceState(on=observed > 0, value=observed)
    c = level_ctx(continuous_device(), state, PowerSetpointAction(power_w=target), estimate)
    refused = check_sensor_grace(c) == GRACE
    if target > observed + 50.0:  # clearly above any tolerance
        assert refused
    if target <= observed:
        assert not refused


def test_w1_with_a_usable_estimate_judges_against_the_measurement() -> None:
    """Only the control entity is missing: the power sensor still measures, and lowering from
    the measured power is no increase."""
    estimate = PowerEstimate(value_w=900.0, uncertainty_w=50.0, quality=Quality.OK)
    on = DeviceState(on=True)
    lower = dataclasses.replace(ctx(SwitchAction(on=False), state=on), estimate=estimate)
    assert check_sensor_grace(lower) is None


def test_the_gate_refuses_a_step_up_while_the_power_sensor_is_bridged() -> None:
    """Through the real gate: a heater at 1000 W, its power sensor bridged, the grid importing.
    The step to 3000 W is rejected and nothing is written; the step down is written."""
    heater = steps_device()
    state = DeviceState(on=True, step=1)
    inputs = GateInputs(
        flows=flows(grid_w=200.0), surplus=surplus(0.0, 0.0), estimates={heater.id: BRIDGED}
    )
    h = make_harness(
        (heater,), settings=FAST, inputs=inputs, observed={heater.id: StepAction(step=1)}
    )
    h.states[heater.id] = state
    h.clock.advance(10)
    gone = {"sensor.heater_power": Sample(None, Unit.W, h.clock.now, Quality.UNAVAILABLE)}
    assert asyncio.run(h.gate.check_device(heater.id, gone, state)) == ()
    up = submit(h, StepAction(step=2), "up", asset_id=heater.id)
    assert up.kind is DecisionKind.REJECTED  # type: ignore[attr-defined]
    assert "safety.sensor_grace" in [r.key for r in up.reasons]  # type: ignore[attr-defined]
    assert h.actuators[heater.id].applied == []
    h.clock.advance(5)
    down = submit(h, StepAction(step=0), "down", asset_id=heater.id)
    assert down.kind is DecisionKind.ACCEPTED  # type: ignore[attr-defined]
    assert [i.action for i in h.actuators[heater.id].applied] == [StepAction(step=0)]


# --- the gate ----------------------------------------------------------------------------------


def test_a_bridged_dropout_releases_nothing() -> None:
    h = make_harness(settings=FAST)
    _take_over(h)
    for _ in range(11):  # 55 s of missing power sensor
        h.clock.advance(5)
        assert check_pool(h) == ()
    assert h.actuators["pool"].released == []
    assert not h.gate.watchdog.is_paused("pool", h.clock.now)
    rt = h.gate.runtime_of("pool")
    assert rt is not None
    assert rt.under_control
    assert not rt.release_pending
    assert [d.kind for d in h.emitted] == [DecisionKind.ACCEPTED]  # the takeover, nothing else


def test_a_dropout_longer_than_the_grace_period_releases_the_device() -> None:
    h = make_harness(settings=FAST)
    _take_over(h)
    h.clock.advance(5)
    assert check_pool(h) == ()
    h.clock.advance(60)
    faults = check_pool(h)
    assert [f.kind.value for f in faults] == ["unavailable"]  # type: ignore[attr-defined]
    assert h.actuators["pool"].released == [SwitchAction(on=False)]
    assert h.gate.watchdog.is_paused("pool", h.clock.now)
    assert not h.gate.watchdog.is_paused("ac", h.clock.now)


def test_no_increase_while_bridged_but_switching_off_works() -> None:
    h = make_harness(settings=FAST)
    assert check_pool(h) == ()  # the pump is off, its power sensor just went away
    d = submit(h, SwitchAction(on=True), "up")
    assert d.kind is DecisionKind.REJECTED  # type: ignore[attr-defined]
    assert "safety.sensor_grace" in [r.key for r in d.reasons]  # type: ignore[attr-defined]
    assert h.apply_calls == 0
    # another device is not affected
    other = submit(h, SwitchAction(on=True), "other", asset_id="ac")
    assert "safety.sensor_grace" not in [r.key for r in other.reasons]  # type: ignore[attr-defined]


def test_switching_off_is_accepted_while_bridged() -> None:
    h = make_harness(settings=FAST)
    _take_over(h)
    h.clock.advance(10)
    assert check_pool(h) == ()
    d = submit(h, SwitchAction(on=False), "down")
    assert d.kind is DecisionKind.ACCEPTED  # type: ignore[attr-defined]
    assert h.actuators["pool"].applied[-1].action == SwitchAction(on=False)


def test_a_release_is_accepted_while_bridged() -> None:
    h = make_harness(settings=FAST)
    _take_over(h)
    h.clock.advance(10)
    assert check_pool(h) == ()
    d = submit(h, ReleaseAction(), "rel")
    assert d.kind is DecisionKind.ACCEPTED  # type: ignore[attr-defined]
    assert h.actuators["pool"].released == [SwitchAction(on=False)]


def test_a_missing_control_entity_is_bridged_and_nothing_is_raised() -> None:
    h = make_harness(settings=FAST)
    gone = DeviceState(quality=Quality.UNAVAILABLE)
    h.states["pool"] = gone
    assert asyncio.run(h.gate.check_device("pool", {}, gone)) == ()
    d = submit(h, SwitchAction(on=True), "up")
    assert d.kind is DecisionKind.REJECTED  # type: ignore[attr-defined]
    assert "safety.sensor_grace" in [r.key for r in d.reasons]  # type: ignore[attr-defined]
    assert h.apply_calls == 0


def present(h: Harness) -> tuple[object, ...]:
    ok = {"sensor.pool_power": Sample(0.0, Unit.W, h.clock.now)}
    return asyncio.run(h.gate.check_device("pool", ok, h.states["pool"]))


def test_the_grace_ends_when_the_value_has_been_back_for_a_grace_period() -> None:
    """Review of PR 8-A, F2: a value that is back for a moment does not allow a raise yet."""
    h = make_harness(settings=FAST)
    assert check_pool(h) == ()
    h.clock.advance(10)
    assert present(h) == ()
    d = submit(h, SwitchAction(on=True), "early")
    assert d.kind is DecisionKind.REJECTED  # type: ignore[attr-defined]
    assert "safety.sensor_grace" in [r.key for r in d.reasons]  # type: ignore[attr-defined]
    h.clock.advance(FAST.device_grace_s - 1)
    assert present(h) == ()
    d = submit(h, SwitchAction(on=True), "still")
    assert d.kind is DecisionKind.REJECTED  # type: ignore[attr-defined]
    h.clock.advance(1)
    assert present(h) == ()
    d = submit(h, SwitchAction(on=True), "up")
    assert d.kind is DecisionKind.ACCEPTED  # type: ignore[attr-defined]


def test_a_flapping_input_never_gets_a_raise_through_and_trips_in_the_end() -> None:
    h = make_harness(settings=FAST)
    _take_over(h)
    submit(h, SwitchAction(on=False), "off")
    h.states["pool"] = DeviceState(on=False)
    applied = len(h.actuators["pool"].applied)
    faults: tuple[object, ...] = ()
    for n in range(13):  # 0..60 s: gone, back, gone, ...
        faults = check_pool(h) if n % 2 == 0 else present(h)
        d = submit(h, SwitchAction(on=True), f"up-{n}")
        assert d.kind is DecisionKind.REJECTED  # type: ignore[attr-defined]
        h.clock.advance(5)
    assert [f.kind.value for f in faults] == ["unavailable"]  # type: ignore[attr-defined]
    assert len(h.actuators["pool"].applied) == applied
    assert h.gate.watchdog.is_paused("pool", h.clock.now)


def test_a_dropout_that_begins_during_the_read_back_blocks_the_write() -> None:
    """Review of PR 8-A, F4: W1 is judged again right before ``apply()``."""
    h = make_harness(settings=FAST)
    spy = h.actuators["pool"]
    original = spy.read_back
    first = True

    async def read_back_then_dropout() -> Action | None:
        nonlocal first
        if first:
            first = False
            assert await h.gate.check_device("pool", missing(h), h.states["pool"]) == ()
        return await original()

    spy.read_back = read_back_then_dropout  # type: ignore[method-assign]
    d = submit(h, SwitchAction(on=True), "up")
    assert d.kind is DecisionKind.REJECTED  # type: ignore[attr-defined]
    assert [r.key for r in d.reasons] == ["safety.sensor_grace"]  # type: ignore[attr-defined]
    assert spy.applied == []
    rt = h.gate.runtime_of("pool")
    assert rt is None or not rt.under_control
    # refused before the baseline is saved: no take-over ever reaches the store, so a crash at
    # this point cannot leave the device "under control" on disk
    assert asyncio.run(h.store.all_runtimes()) == ()
    # lowering is not held back by the same re-check
    _ = submit(h, SwitchAction(on=False), "down")
    assert "safety.sensor_grace" not in [r.key for r in _.reasons]  # type: ignore[attr-defined]


def test_the_emergency_stop_releases_a_bridged_device() -> None:
    h = make_harness(settings=FAST)
    _take_over(h)
    h.clock.advance(10)
    assert check_pool(h) == ()
    asyncio.run(h.gate.emergency_stop())
    assert h.actuators["pool"].released == [SwitchAction(on=False)]
    d = submit(h, SwitchAction(on=True), "up")
    assert d.kind is DecisionKind.REJECTED  # type: ignore[attr-defined]
    assert "safety.emergency_stop" in [r.key for r in d.reasons]  # type: ignore[attr-defined]


def test_shadow_reports_the_refused_increase_honestly() -> None:
    h = make_harness(global_mode=SHADOW, settings=FAST)
    assert check_pool(h) == ()
    d = submit(h, SwitchAction(on=True), "up")
    assert d.kind is DecisionKind.SHADOW  # type: ignore[attr-defined]
    assert "safety.sensor_grace" in [r.key for r in d.reasons]  # type: ignore[attr-defined]


def test_a_proposal_cannot_be_confirmed_into_a_bridged_dropout() -> None:
    h = make_harness(global_mode=ASSISTED, settings=FAST)
    d = submit(h, SwitchAction(on=True), "p-1")
    assert d.kind is DecisionKind.PROPOSED  # type: ignore[attr-defined]
    h.clock.advance(5)
    assert check_pool(h) == ()
    confirmed = asyncio.run(h.gate.confirm("p-1"))
    assert confirmed is not None
    assert confirmed.kind is DecisionKind.REJECTED
    assert confirmed.intent.origin is Origin.USER
    assert "safety.sensor_grace" in [r.key for r in confirmed.reasons]
    assert h.apply_calls == 0


# --- start-up grace at the gate ---------------------------------------------------------------


def test_nothing_is_written_during_the_start_up_grace() -> None:
    h = make_harness(settings=FAST)
    h.gate.begin_startup()
    assert h.gate.startup_active()
    d = submit(h, SwitchAction(on=True), "a")
    assert d.kind is DecisionKind.REJECTED  # type: ignore[attr-defined]
    assert [r.key for r in d.reasons] == ["safety.ha_starting"]  # type: ignore[attr-defined]
    # unavailable entities are no fault and release nothing
    assert check_pool(h, DeviceState(quality=Quality.UNAVAILABLE)) == ()
    h.gate.ha_running()
    assert not h.gate.startup_active()
    # Review of PR 8-A, F3: the pump's inputs were away a moment ago, so it cools down first.
    h.clock.advance(1)
    assert present(h) == ()
    d = submit(h, SwitchAction(on=True), "b")
    assert [r.key for r in d.reasons] == ["safety.reconnect_cooldown"]  # type: ignore[attr-defined]
    other = submit(h, SwitchAction(on=True), "other", asset_id="ac")  # nothing was waived for it
    assert "safety.reconnect_cooldown" not in [r.key for r in other.reasons]  # type: ignore[attr-defined]
    assert not h.gate.watchdog.is_paused("ac", h.clock.now)
    h.clock.advance(FAST.safe_state_cooldown_s - 2)
    assert present(h) == ()
    d = submit(h, SwitchAction(on=True), "c")
    assert d.kind is DecisionKind.REJECTED  # type: ignore[attr-defined]
    h.clock.advance(1)
    assert present(h) == ()
    d = submit(h, SwitchAction(on=True), "d")
    assert d.kind is DecisionKind.ACCEPTED  # type: ignore[attr-defined]


def test_a_start_up_with_every_input_present_resumes_at_once() -> None:
    h = make_harness(settings=FAST)
    h.gate.begin_startup()
    assert present(h) == ()
    h.gate.ha_running()
    d = submit(h, SwitchAction(on=True), "a")
    assert d.kind is DecisionKind.ACCEPTED  # type: ignore[attr-defined]


def test_the_emergency_stop_releases_during_the_start_up_grace() -> None:
    h = make_harness(settings=FAST)
    _take_over(h)
    h.gate.begin_startup()
    assert check_pool(h, DeviceState(quality=Quality.UNAVAILABLE)) == ()
    asyncio.run(h.gate.emergency_stop())
    assert h.actuators["pool"].released == [SwitchAction(on=False)]
    h.gate.ha_running()
    h.clock.advance(FAST.safe_state_cooldown_s)
    d = submit(h, SwitchAction(on=True), "up")
    assert d.kind is DecisionKind.REJECTED  # type: ignore[attr-defined]
    assert "safety.emergency_stop" in [r.key for r in d.reasons]  # type: ignore[attr-defined]


def test_a_restart_pauses_until_running_plus_the_cool_down() -> None:
    h = make_harness(settings=FAST)
    _take_over(h)
    asyncio.run(h.gate.connection_lost())
    h.clock.advance(60)
    asyncio.run(h.gate.connection_restored())
    assert h.actuators["pool"].released == [SwitchAction(on=False)]  # as before Phase 8
    h.states["pool"] = DeviceState(on=False)
    h.clock.advance(5)
    d = submit(h, SwitchAction(on=True), "a")
    assert [r.key for r in d.reasons] == ["safety.ha_starting"]  # type: ignore[attr-defined]
    h.clock.advance(35)
    h.gate.ha_running()
    d = submit(h, SwitchAction(on=True), "b")
    assert [r.key for r in d.reasons] == ["safety.reconnect_cooldown"]  # type: ignore[attr-defined]
    h.clock.advance(FAST.safe_state_cooldown_s - 1)
    d = submit(h, SwitchAction(on=True), "c")
    assert d.kind is DecisionKind.REJECTED  # type: ignore[attr-defined]
    h.clock.advance(1)
    d = submit(h, SwitchAction(on=True), "d")
    assert d.kind is DecisionKind.ACCEPTED  # type: ignore[attr-defined]


def test_a_deferred_release_runs_during_the_start_up_grace() -> None:
    """A release that waits for the minimum run time is not held up by the start-up grace or
    by site sensors that are still unavailable: handing back is never paused."""
    dev = switch_device(min_run_s=120)
    h = make_harness(devices=(dev,), settings=FAST)
    _take_over(h)
    h.clock.advance(30)
    asyncio.run(h.gate.connection_lost())
    h.clock.advance(30)
    asyncio.run(h.gate.connection_restored())
    assert h.actuators["pool"].released == []  # 60 s of the 120 s minimum run time
    rt = h.gate.runtime_of("pool")
    assert rt is not None
    assert rt.release_pending
    h.clock.advance(60)
    assert h.gate.startup_active()
    now = h.clock.now
    gone = site_samples(now, grid=None, quality=Quality.UNAVAILABLE)
    assert asyncio.run(h.gate.check_site(site(), gone)) == ()
    asyncio.run(h.gate.poll())
    assert h.actuators["pool"].released == [SwitchAction(on=False)]
    rt = h.gate.runtime_of("pool")
    assert rt is not None
    assert not rt.under_control


def test_the_start_up_grace_ends_by_itself() -> None:
    h = make_harness(settings=FAST)
    h.gate.begin_startup()
    h.clock.advance(FAST.startup_grace_s - 1)
    assert h.gate.startup_active()
    h.clock.advance(1)
    assert not h.gate.startup_active()
    d = submit(h, SwitchAction(on=True), "a")
    assert d.kind is DecisionKind.ACCEPTED  # type: ignore[attr-defined]


@settings(max_examples=60, deadline=None)
@given(
    st.lists(st.sampled_from(["tick_missing", "tick_ok", "up", "down"]), min_size=1, max_size=25)
)
def test_property_no_accepted_increase_while_the_input_is_missing(ops: list[str]) -> None:
    """Whatever the order of ticks with and without the sensor and of intents: the gate never
    accepts a switch-on decided while the latest check saw the input missing, nor before the
    input has been back for ``device_grace_s`` without a gap."""
    h = make_harness(settings=FAST)
    is_missing = False
    back_since: float | None = None  # seconds; None = never missing or missing right now
    stable_for = FAST.device_grace_s
    seconds = 0.0
    for n, op in enumerate(ops):
        h.clock.advance(5)
        seconds += 5
        if op == "tick_missing":
            check_pool(h)
            is_missing = True
            back_since = None
            stable_for = 0.0
        elif op == "tick_ok":
            present(h)
            if is_missing:
                back_since = seconds
            is_missing = False
            if back_since is not None:
                stable_for = seconds - back_since
        else:
            on = op == "up"
            d = submit(h, SwitchAction(on=on), f"i-{n}")
            if d.kind is DecisionKind.ACCEPTED:  # type: ignore[attr-defined]
                assert not (on and is_missing)
                assert not on or stable_for >= FAST.device_grace_s
                h.states["pool"] = DeviceState(on=on)
                h.actuators["pool"].observed = SwitchAction(on=on)

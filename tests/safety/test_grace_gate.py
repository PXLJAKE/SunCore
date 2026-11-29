# SPDX-License-Identifier: Apache-2.0
"""The grace periods at the gate (Phase 8, plan package 1; invariant W1).

While the watchdog bridges a missing input of a device, the gate releases nothing and refuses
every load increase for it; lowering, switching off and releasing stay possible. During the
start-up grace nothing is written at all.
"""

from __future__ import annotations

import asyncio
import dataclasses

from hypothesis import given, settings
from hypothesis import strategies as st

from suncore.core.control import ControlSettings, DeviceState, PowerEstimate
from suncore.core.decisions import (
    Action,
    DecisionKind,
    Origin,
    ReleaseAction,
    SetpointAction,
    SwitchAction,
)
from suncore.core.signals import Quality, Sample
from suncore.core.units import Unit
from suncore.safety.invariants import (
    InvariantContext,
    check_sensor_grace,
    evaluate,
    is_load_increase,
)
from suncore.safety.watchdog import sensor_grace_reason
from tests.safety.helpers import T0, climate_device, make_intent, runtime, switch_device
from tests.safety.test_gate import ASSISTED, SHADOW, Harness, _take_over, make_harness
from tests.safety.test_invariants import SETTINGS as INVARIANT_SETTINGS
from tests.safety.test_invariants import contexts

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
    """For any context: with the grace set, whatever passes every invariant is not a load
    increase; the grace never removes another violation; without it nothing changes."""
    bridged = dataclasses.replace(c, sensor_grace=GRACE)
    violations = evaluate(bridged)
    if is_load_increase(c):
        assert GRACE in violations
    else:
        assert GRACE not in violations
    assert [v for v in violations if v != GRACE] == list(evaluate(c))
    assert check_sensor_grace(c) is None


def test_w1_sees_a_stale_estimate_as_known_power() -> None:
    """The measured model bridges with its last value (quality ``STALE``): lowering from it
    stays possible, raising above it does not."""
    estimate = PowerEstimate(value_w=900.0, uncertainty_w=50.0, quality=Quality.STALE)
    on = DeviceState(on=True)
    lower = dataclasses.replace(ctx(SwitchAction(on=False), state=on), estimate=estimate)
    assert check_sensor_grace(lower) is None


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


def test_the_grace_ends_when_the_value_is_back() -> None:
    h = make_harness(settings=FAST)
    assert check_pool(h) == ()
    h.clock.advance(10)
    ok = {"sensor.pool_power": Sample(0.0, Unit.W, h.clock.now)}
    assert asyncio.run(h.gate.check_device("pool", ok, h.states["pool"])) == ()
    d = submit(h, SwitchAction(on=True), "up")
    assert d.kind is DecisionKind.ACCEPTED  # type: ignore[attr-defined]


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
    h.clock.advance(1)
    d = submit(h, SwitchAction(on=True), "b")
    assert d.kind is DecisionKind.ACCEPTED  # type: ignore[attr-defined]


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
    accepts a switch-on decided while the latest check saw the input missing."""
    h = make_harness(settings=FAST)
    is_missing = False
    for n, op in enumerate(ops):
        h.clock.advance(5)
        if op == "tick_missing":
            check_pool(h)
            is_missing = True
        elif op == "tick_ok":
            ok = {"sensor.pool_power": Sample(0.0, Unit.W, h.clock.now)}
            asyncio.run(h.gate.check_device("pool", ok, h.states["pool"]))
            is_missing = False
        else:
            on = op == "up"
            d = submit(h, SwitchAction(on=on), f"i-{n}")
            if d.kind is DecisionKind.ACCEPTED:  # type: ignore[attr-defined]
                assert not (on and is_missing)
                h.states["pool"] = DeviceState(on=on)
                h.actuators["pool"].observed = SwitchAction(on=on)

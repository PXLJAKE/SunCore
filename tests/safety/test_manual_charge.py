# SPDX-License-Identifier: Apache-2.0
"""The user's manual charge in the battery invariants and the gate (ADR-0024): it replaces the
plan and price conditions of B3 and nothing else."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

from suncore.core.battery import (
    BatteryAction,
    BatteryCapability,
    BatteryModel,
    BatteryRanges,
    FieldRange,
    GridChargePolicy,
    ManualCharge,
    PhaseGuard,
    resolve_battery_action,
)
from suncore.core.control import BatteryBand
from suncore.core.decisions import DecisionKind, OperatingMode, Origin, Reason
from suncore.core.grid import Para14aStatus
from suncore.safety.battery import BatteryContext, BatteryLive, evaluate_battery, quantise
from suncore.safety.grid import GridSafety
from suncore.safety.runtime import MemoryRuntimeStore
from tests.safety.test_battery_gate import FakeBattery, keys, plan, rig

NOW = datetime(2026, 12, 24, 1, 0, tzinfo=UTC)
MODEL = BatteryModel(capacity_wh=29_600, max_charge_w=13_000, max_discharge_w=13_000)
MANUAL = ManualCharge(
    power_w=4000, target_soc_pct=60, until=NOW + timedelta(hours=4), requested_at=NOW
)
BASE = BatteryContext(
    requested=BatteryAction(grid_charge_w=4000),
    target=BatteryAction(grid_charge_w=4000),
    capabilities=frozenset(BatteryCapability),
    ranges=BatteryRanges(grid_charge_w=FieldRange(0, 13_000), max_soc_pct=FieldRange(5, 100, 1)),
    model=MODEL,
    reserve_pct=15,
    live=BatteryLive(soc_pct=20, grid_w=500, battery_w=0),
    band=None,
    plan_fresh=False,
    policy=GridChargePolicy(),
    import_price=None,
    tz=UTC,
    import_limit_w=20_000,
    reserve_w=100,
    now=NOW,
    manual=MANUAL,
)


def verdict(**changes: Any) -> list[str]:
    return [r.key for r in evaluate_battery(replace(BASE, **changes))]


def test_the_users_wish_stands_in_for_plan_and_price() -> None:
    assert verdict() == []
    assert verdict(manual=None) == ["safety.battery_grid_charge_unplanned"]


@pytest.mark.parametrize(
    ("changes", "key"),
    [
        ({"now": MANUAL.until}, "safety.battery_grid_charge_unplanned"),
        ({"live": BatteryLive(soc_pct=60, grid_w=0, battery_w=0)}, "safety.battery_full"),
        ({"live": BatteryLive(soc_pct=None, grid_w=0, battery_w=0)}, "safety.battery_soc_unknown"),
        ({"live": BatteryLive(soc_pct=20, grid_w=None)}, "safety.battery_grid_unknown"),
        ({"import_limit_w": None}, "safety.battery_import_limit_unknown"),
        ({"import_limit_w": 4000}, "safety.battery_grid_charge_bound"),
        ({"phases": PhaseGuard(35, None)}, "safety.battery_phase_unknown"),
        ({"phases": PhaseGuard(16, (12, 1, 1))}, "safety.battery_grid_charge_bound"),
    ],
)
def test_every_other_bound_still_holds(changes: dict[str, Any], key: str) -> None:
    assert key in verdict(**changes)


def test_never_more_than_the_user_asked_for() -> None:
    more = BatteryAction(grid_charge_w=4500)
    assert verdict(requested=more, target=more) == ["safety.battery_grid_charge_bound"]


@pytest.mark.parametrize("status", [Para14aStatus.ACTIVE, Para14aStatus.UNKNOWN])
def test_no_manual_charge_under_14a(status: Para14aStatus) -> None:
    grid = GridSafety(para14a_status=status, para14a_budget_w=0, para14a_others_w=0)
    assert verdict(grid=grid) != []


@given(
    currents=st.tuples(*[st.floats(0, 40)] * 3),
    limit=st.floats(6, 63),
    battery_w=st.floats(0, 13_000),
)
def test_the_phase_bound_keeps_every_phase_below_the_limit(
    currents: tuple[float, float, float], limit: float, battery_w: float
) -> None:
    bound = PhaseGuard(limit, currents).charge_bound_w(battery_w)
    assert bound is not None
    if bound > 0:
        for current in currents:
            house = max(0.0, current - battery_w / 690)
            assert house + bound / 690 <= limit + 1e-6


@given(value=st.floats(0, 100), own=st.one_of(st.none(), st.floats(5, 100)))
def test_a_target_is_rounded_up_but_never_above_the_users_own(
    value: float, own: float | None
) -> None:
    baseline = None if own is None else BatteryAction(max_soc_pct=own)
    got = quantise(BatteryAction(max_soc_pct=value), BASE.ranges, baseline).max_soc_pct
    assert got is not None
    assert got <= 100
    if own is None:
        assert value - 1e-6 <= got <= max(5.0, value + 1)
    else:
        assert got <= own


# --- the gate --------------------------------------------------------------------------------

CHARGE = BatteryAction(grid_charge_w=3000)


def with_manual(
    mode: OperatingMode = OperatingMode.AUTOMATIC,
    battery: FakeBattery | None = None,
    store: MemoryRuntimeStore | None = None,
    **config: Any,
) -> Any:
    r = rig(battery or FakeBattery(), mode=mode, store=store)
    r.plans["now"] = plan()
    manual = ManualCharge(
        power_w=3000,
        target_soc_pct=80,
        until=r.clock.now + timedelta(hours=1),
        requested_at=r.clock.now,
    )
    wish = {"now": manual}
    assert r.gate._battery is not None
    r.gate._battery = replace(r.gate._battery, manual=lambda _now: wish["now"], **config)
    return r, wish


async def test_assisted_mode_executes_what_the_user_started() -> None:
    r, _ = with_manual(OperatingMode.ASSISTED)
    decision = await r.submit(CHARGE, origin=Origin.USER)
    assert decision.kind is DecisionKind.ACCEPTED, keys(decision)
    r, _ = with_manual(OperatingMode.SHADOW)
    decision = await r.submit(CHARGE, origin=Origin.USER)
    assert decision.kind is not DecisionKind.ACCEPTED
    assert r.battery.applied == []


async def test_the_lease_ends_with_the_wish_and_holds_until_then() -> None:
    r, wish = with_manual()
    await r.submit(CHARGE, origin=Origin.USER)
    for _ in range(6):
        await r.tick()
    assert r.battery.released == []
    wish["now"] = None
    await r.tick()
    assert len(r.battery.released) == 1


@pytest.mark.parametrize("fallback", [False, True])
async def test_a_charge_that_someone_stopped_is_not_started_again(fallback: bool) -> None:
    """Without a hardware fallback the held power and target go back too (an own release)."""
    dead_man = frozenset() if fallback else {BatteryCapability.HARDWARE_FALLBACK}
    r, _ = with_manual(battery=FakeBattery(caps=frozenset(BatteryCapability) - dead_man))
    await r.submit(CHARGE, origin=Origin.USER)
    assert r.battery.state is not None
    r.battery.state = r.battery.state.model_copy(update={"grid_charge_w": 0.0})
    await r.tick(30)
    assert len(r.battery.applied) == 1
    assert len(r.battery.released) == (0 if fallback else 1)
    await r.tick(30)  # the release is proven by the next read-back
    again = await r.submit(CHARGE, origin=Origin.CONTROLLER)
    assert again.kind is DecisionKind.HELD


async def test_planned_charging_over_an_unmeasured_setpoint_is_only_proposed() -> None:
    r, _ = with_manual(setpoint_verified=False)
    r.gate._battery = replace(r.gate._battery, manual=lambda _now: None)
    r.plans["now"] = plan(grid_charge_max_w=3000)
    decision = await r.submit(CHARGE)
    assert decision.kind is DecisionKind.PROPOSED
    assert r.battery.applied == []


async def test_a_manual_charge_never_turns_into_an_unmeasured_planned_one() -> None:
    r, wish = with_manual(setpoint_verified=False)
    r.plans["now"] = plan(grid_charge_max_w=3000)
    assert (await r.submit(CHARGE, origin=Origin.USER)).kind is DecisionKind.ACCEPTED
    await r.tick()
    assert r.battery.released == []
    wish["now"] = None
    await r.tick()
    assert len(r.battery.released) == 1


async def test_an_intent_from_just_before_the_wish_ended_is_only_proposed() -> None:
    r, wish = with_manual(setpoint_verified=False)
    r.plans["now"] = plan(grid_charge_max_w=3000)
    wish["now"] = None
    assert (await r.submit(CHARGE, origin=Origin.USER)).kind is DecisionKind.PROPOSED
    assert r.battery.applied == []


async def test_a_confirmation_that_was_not_written_does_not_cover_the_manual_charge() -> None:
    r, wish = with_manual(setpoint_verified=False)
    r.plans["now"] = plan(grid_charge_max_w=3000)
    manual, wish["now"] = wish["now"], None
    proposal = await r.submit(BatteryAction(grid_charge_w=2000))
    wish["now"] = manual
    assert (await r.submit(CHARGE, origin=Origin.USER)).kind is DecisionKind.ACCEPTED
    r.battery.silent_fail = True
    confirmed = await r.gate.confirm(proposal.intent.id)
    assert confirmed is not None
    assert confirmed.kind is not DecisionKind.ACCEPTED
    wish["now"] = None
    await r.tick()
    assert len(r.battery.released) == 1


async def test_two_unproven_writes_do_not_hide_a_late_manual_charge() -> None:
    r, wish = with_manual(setpoint_verified=False)
    r.plans["now"] = plan(grid_charge_max_w=3000)
    manual, wish["now"] = wish["now"], None
    proposal = await r.submit(BatteryAction(grid_charge_w=2000))
    wish["now"] = manual
    r.battery.silent_fail = True
    await r.submit(CHARGE, origin=Origin.USER)
    await r.gate.confirm(proposal.intent.id)
    assert r.battery.state is not None
    r.battery.state = r.battery.state.model_copy(update={"grid_charge_w": 3000.0})
    wish["now"] = None
    await r.tick()
    assert len(r.battery.released) == 1


async def test_an_unproven_manual_write_over_a_confirmed_charge_ends_with_the_wish() -> None:
    r, wish = with_manual(setpoint_verified=False)
    r.plans["now"] = plan(grid_charge_max_w=3000)
    manual, wish["now"] = wish["now"], None
    planned = BatteryAction(grid_charge_w=2000)
    first = await r.submit(planned)
    second = await r.gate.submit(first.intent.model_copy(update={"id": "i-2"}))
    confirmed = await r.gate.confirm(first.intent.id)
    assert confirmed is not None
    assert confirmed.kind is DecisionKind.ACCEPTED
    await r.tick(60)
    assert r.battery.released == []
    wish["now"] = manual
    r.battery.silent_fail = True
    assert (await r.submit(CHARGE, origin=Origin.USER)).kind is DecisionKind.FAILED
    again = await r.gate.confirm(second.intent.id)
    assert again is not None
    assert keys(again) == ["safety.battery_write_no_change"]
    wish["now"] = None
    await r.tick()
    assert len(r.battery.released) == 1


@pytest.mark.parametrize("verified", [False, True])
async def test_a_late_manual_charge_over_a_lock_ends_with_the_wish(verified: bool) -> None:
    r, wish = with_manual(setpoint_verified=verified)
    r.plans["now"] = plan(discharge_lock=True)
    manual, wish["now"] = wish["now"], None
    lock = await r.submit(BatteryAction(max_discharge_w=0))
    assert lock.kind is DecisionKind.ACCEPTED, keys(lock)
    await r.tick(60)
    wish["now"] = manual
    r.battery.silent_fail = True
    assert (await r.submit(CHARGE, origin=Origin.USER)).kind is DecisionKind.FAILED
    await r.tick()
    assert r.battery.released == []  # the user still wants it
    assert r.battery.state is not None
    r.battery.state = r.battery.state.model_copy(update={"grid_charge_w": 3000.0})
    wish["now"] = None
    await r.tick()
    assert len(r.battery.released) == 1


async def test_a_late_manual_charge_over_a_lock_keeps_the_import_limit() -> None:
    r, _ = with_manual()
    r.plans["now"] = plan(discharge_lock=True)
    assert (await r.submit(BatteryAction(max_discharge_w=0))).kind is DecisionKind.ACCEPTED
    await r.tick(60)
    r.battery.silent_fail = True
    assert (await r.submit(CHARGE, origin=Origin.USER)).kind is DecisionKind.FAILED
    r.inputs["now"] = replace(r.inputs["now"], import_limit_w=1000.0)
    await r.tick()
    assert len(r.battery.released) == 1


async def test_confirming_what_the_manual_charge_already_does_keeps_it() -> None:
    r, wish = with_manual(setpoint_verified=False)
    r.plans["now"] = plan(grid_charge_max_w=3000)
    manual, wish["now"] = wish["now"], None
    proposal = await r.submit(CHARGE)
    wish["now"] = manual
    assert (await r.submit(CHARGE, origin=Origin.USER)).kind is DecisionKind.ACCEPTED
    await r.gate.confirm(proposal.intent.id)
    wish["now"] = None
    await r.tick()
    assert r.battery.released == []


async def test_a_confirmed_unmeasured_charge_goes_on_with_the_plan() -> None:
    r, wish = with_manual(setpoint_verified=False)
    wish["now"] = None
    r.plans["now"] = plan(grid_charge_max_w=3000)
    proposal = await r.submit(CHARGE)
    confirmed = await r.gate.confirm(proposal.intent.id)
    assert confirmed is not None
    assert confirmed.kind is DecisionKind.ACCEPTED, keys(confirmed)
    for _ in range(3):
        await r.tick()
    assert r.battery.released == []


async def _confirmed_plan(battery: FakeBattery | None = None) -> Any:
    r, wish = with_manual(setpoint_verified=False, battery=battery)
    wish["now"] = None
    r.plans["now"] = plan(grid_charge_max_w=3000)
    proposal = await r.submit(BatteryAction(grid_charge_w=2000))
    await r.gate.confirm(proposal.intent.id)
    return r, wish


async def test_a_changed_proposal_replaces_the_confirmed_charge_while_the_loop_runs() -> None:
    r, _ = await _confirmed_plan()
    await r.tick(60)
    changed = await r.submit(CHARGE)
    assert changed.kind is DecisionKind.PROPOSED

    async def settle(_seconds: float) -> None:
        await r.gate.poll()

    r.gate._sleep = settle
    decision = await r.gate.confirm(changed.intent.id)
    assert decision is not None
    assert decision.kind is DecisionKind.ACCEPTED, keys(decision)
    await r.tick()
    assert r.battery.released == []


@pytest.mark.parametrize("over_a_running_charge", [False, True])
async def test_a_confirmed_charge_that_reads_back_late_may_start(
    over_a_running_charge: bool,
) -> None:
    if over_a_running_charge:
        r, _ = await _confirmed_plan()
        await r.tick(60)
        r.battery.silent_fail = True
        proposal = await r.submit(CHARGE)
        decision = await r.gate.confirm(proposal.intent.id)
        assert decision is not None
        assert decision.kind is DecisionKind.FAILED
    else:
        r, _ = await _confirmed_plan(FakeBattery(silent_fail=True))
    await r.tick()
    assert r.battery.released == []
    r.plans["now"] = plan()  # the plan no longer wants it: a late start must not stay behind
    await r.tick()
    assert len(r.battery.released) == 1


async def test_a_manual_charge_during_the_settle_wait_ends_with_the_wish() -> None:
    """A manual write overtakes the read-back of a confirmed one and must not inherit its word."""
    r, wish = with_manual(setpoint_verified=False)
    r.plans["now"] = plan(grid_charge_max_w=3000)
    manual, wish["now"] = wish["now"], None
    proposal = await r.submit(BatteryAction(grid_charge_w=2000))

    async def settle(_seconds: float) -> None:
        if wish["now"] is None:
            wish["now"] = manual
            r.clock.advance(60)  # past the write limit
            r.inputs["now"] = replace(r.inputs["now"], ts=r.clock.now)
            await r.submit(CHARGE, origin=Origin.USER)

    r.gate._sleep = settle
    await r.gate.confirm(proposal.intent.id)
    assert len(r.battery.applied) == 2
    wish["now"] = None
    await r.tick()
    assert len(r.battery.released) == 1


async def test_a_failed_manual_charge_is_over_before_the_next_one_is_sent() -> None:
    r, wish = with_manual(setpoint_verified=False, battery=FakeBattery(silent_fail=True))
    r.plans["now"] = plan(grid_charge_max_w=3000)
    assert (await r.submit(CHARGE, origin=Origin.USER)).kind is DecisionKind.FAILED
    wish["now"] = None
    await r.tick()
    assert len(r.battery.released) == 1
    # As long as the first start may still arrive, nothing new is sent or proposed.
    await r.tick(30)
    r.plans["now"] = plan(grid_charge_max_w=3000, now=r.clock.now)
    early = await r.submit(BatteryAction(grid_charge_w=2000))
    assert early.kind is DecisionKind.REJECTED, keys(early)
    for _ in range(10):
        await r.tick(30)
    r.plans["now"] = plan(grid_charge_max_w=3000, now=r.clock.now)
    proposal = await r.submit(BatteryAction(grid_charge_w=2000))
    decision = await r.gate.confirm(proposal.intent.id)
    assert decision is not None
    assert decision.kind is DecisionKind.FAILED, keys(decision)
    await r.tick()
    assert len(r.battery.released) == 1


def test_the_band_does_not_widen_the_users_power() -> None:
    band = BatteryBand(grid_charge_max_w=9000)
    more = BatteryAction(grid_charge_w=6000)
    assert "safety.battery_grid_charge_bound" in verdict(
        band=band, plan_fresh=True, requested=more, target=more
    )


async def test_a_start_that_is_not_visible_yet_is_still_switched_off() -> None:
    """Cancelled at once: the entities show the baseline, the charge may run all the same."""
    caps = frozenset(BatteryCapability) - {BatteryCapability.HARDWARE_FALLBACK}
    r, _ = with_manual(battery=FakeBattery(caps=caps, silent_fail=True))
    await r.submit(CHARGE, origin=Origin.USER)
    await r.gate.release_device("battery", Reason(key="controller.battery.manual_cancelled"))
    assert len(r.battery.released) == 1
    await r.tick(30)
    assert len(r.battery.released) == 1  # proven by the read-back, not repeated
    assert (await r.gate._runtime("battery")).under_control  # but the start may still arrive
    for _ in range(4):
        await r.tick(30)
    assert len(r.battery.released) == 1
    assert not (await r.gate._runtime("battery")).under_control


async def test_a_start_that_arrives_after_the_release_is_switched_off_again() -> None:
    """Once the release was proven this charge used to pass for the user's own and went on."""
    caps = frozenset(BatteryCapability) - {BatteryCapability.HARDWARE_FALLBACK}
    r, _ = with_manual(battery=FakeBattery(caps=caps, silent_fail=True))
    await r.submit(CHARGE, origin=Origin.USER)
    await r.gate.release_device("battery", Reason(key="controller.battery.manual_cancelled"))
    await r.tick(30)
    base = r.battery.state
    r.battery.state = resolve_battery_action(CHARGE, base)  # the inverter was only slow
    for _ in range(6):
        await r.tick(30)
    assert len(r.battery.released) == 2
    assert r.battery.released[-1] == base
    assert r.battery.state == base
    assert not (await r.gate._runtime("battery")).under_control


async def test_a_confirmed_other_state_does_not_end_the_watch() -> None:
    """A lock that reads back says nothing about the start that is still on its way."""
    caps = frozenset(BatteryCapability) - {BatteryCapability.HARDWARE_FALLBACK}
    r, _ = with_manual(battery=FakeBattery(caps=caps, silent_fail=True))
    await r.submit(CHARGE, origin=Origin.USER)
    r.battery.silent_fail = False
    r.plans["now"] = plan(discharge_lock=True, now=r.clock.now)
    await r.tick()
    locked = await r.submit(BatteryAction(max_discharge_w=0))
    assert locked.kind is DecisionKind.ACCEPTED, keys(locked)
    await r.gate.release_device("battery", Reason(key="controller.battery.manual_cancelled"))
    await r.tick(30)
    assert (await r.gate._runtime("battery")).under_control


async def test_the_watch_survives_a_restart_in_the_settle_wait() -> None:
    caps = frozenset(BatteryCapability) - {BatteryCapability.HARDWARE_FALLBACK}
    store = MemoryRuntimeStore()
    battery = FakeBattery(caps=caps, silent_fail=True)
    r, _ = with_manual(battery=battery, store=store)
    seen = []

    async def dies(_: float) -> None:
        seen.append(await store.load_runtime("battery"))
        raise RuntimeError

    r.gate._sleep = dies
    with pytest.raises(RuntimeError):
        await r.submit(CHARGE, origin=Origin.USER)
    (saved,) = seen
    assert saved is not None
    assert saved.unseen_charge_ts is not None
    assert saved.pending_action is None  # nothing else tells of the charge


async def test_a_confirmed_charge_is_released_without_a_watch() -> None:
    caps = frozenset(BatteryCapability) - {BatteryCapability.HARDWARE_FALLBACK}
    r, _ = with_manual(battery=FakeBattery(caps=caps))
    assert (await r.submit(CHARGE, origin=Origin.USER)).kind is DecisionKind.ACCEPTED
    await r.gate.release_device("battery", Reason(key="controller.battery.manual_cancelled"))
    await r.tick(30)
    assert not (await r.gate._runtime("battery")).under_control


async def test_an_unconfirmed_start_that_reads_0_is_let_go_not_repeated() -> None:
    caps = frozenset(BatteryCapability) - {BatteryCapability.HARDWARE_FALLBACK}
    r, _ = with_manual(battery=FakeBattery(caps=caps, silent_fail=True))
    first = await r.submit(CHARGE, origin=Origin.USER)
    assert first.kind is DecisionKind.FAILED
    await r.tick(60)
    await r.submit(CHARGE, origin=Origin.USER)
    assert len(r.battery.applied) == 1
    assert len(r.battery.released) == 1

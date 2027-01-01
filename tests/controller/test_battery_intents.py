# SPDX-License-Identifier: Apache-2.0
"""The plan's battery band -> BatteryAction intents (WP10): mapping, hysteresis, rate, release."""

from __future__ import annotations

import itertools
from datetime import UTC, datetime, timedelta
from typing import Any

from hypothesis import given, settings
from hypothesis import strategies as st

from suncore.controller import Controller, ControllerInputs
from suncore.controller.battery import (
    BatteryControlInputs,
    BatteryControlSettings,
    BatteryIntents,
)
from suncore.controller.grid import GridInputs
from suncore.controller.surplus import SurplusTracker
from suncore.core.battery import (
    BATTERY_ASSET_ID,
    BatteryAction,
    BatteryCapability,
    BatteryModel,
    BatteryRanges,
    FieldRange,
    discharge_lock_held,
)
from suncore.core.config import GoalsConfig
from suncore.core.control import BatteryBand, Plan, PlanInterval
from suncore.core.decisions import Decision, DecisionKind, Intent, OperatingMode, ReleaseAction
from tests.safety.helpers import flows

T0 = datetime(2026, 10, 24, 2, 0, tzinfo=UTC)
MODEL = BatteryModel(capacity_wh=10_000, max_charge_w=5000, max_discharge_w=5000)
FULL = BatteryRanges(
    max_charge_w=FieldRange(0, 5000),
    max_discharge_w=FieldRange(0, 5000),
    min_soc_pct=FieldRange(5, 100, 5),
    grid_charge_w=FieldRange(0, 5000),
)
CAPS = frozenset(BatteryCapability) - {
    BatteryCapability.HARDWARE_FALLBACK,
    BatteryCapability.MAX_SOC,
}
REST_CAPS = frozenset({BatteryCapability.MIN_SOC})
REST_RANGES = BatteryRanges(min_soc_pct=FieldRange(5, 100, 5))


def plan(at: datetime = T0, *, created: datetime | None = None, **band: Any) -> Plan:
    start = at.replace(minute=(at.minute // 15) * 15, second=0, microsecond=0)
    return Plan(
        created_at=created if created is not None else start,
        intervals=(
            PlanInterval(
                start=start, end=start + timedelta(minutes=15), battery=BatteryBand(**band)
            ),
        ),
    )


def inputs(**kw: Any) -> BatteryControlInputs:
    base: dict[str, Any] = {
        "capabilities": CAPS,
        "ranges": FULL,
        "model": MODEL,
        "reserve_pct": 15.0,
    }
    base.update(kw)
    return BatteryControlInputs(**base)


def decide(intent: Intent, kind: DecisionKind) -> Decision:
    return Decision(intent=intent, kind=kind, ts=intent.ts, mode=OperatingMode.AUTOMATIC)


def keys(planner: BatteryIntents) -> list[str]:
    assert planner.view is not None
    return [r.key for r in planner.view.reasons]


def test_grid_charging_is_rounded_down_and_capped() -> None:
    p = BatteryIntents()
    intent = p.step(T0, plan(grid_charge_max_w=3456.7), inputs(), 30)
    assert intent is not None
    assert intent.asset_id == BATTERY_ASSET_ID
    assert intent.action == BatteryAction(grid_charge_w=3400)
    assert keys(p) == ["controller.battery.grid_charge"]
    big = BatteryIntents().step(T0, plan(grid_charge_max_w=9000), inputs(), 30)
    assert big is not None
    assert big.action == BatteryAction(grid_charge_w=5000)


def test_grid_charging_without_the_capability_is_shown_not_asked() -> None:
    p = BatteryIntents()
    assert p.step(T0, plan(grid_charge_max_w=3000), inputs(capabilities=REST_CAPS), 30) is None
    assert keys(p) == ["controller.battery.grid_charge_unsupported"]
    switch = inputs(ranges=BatteryRanges(grid_charge_w=FieldRange(5000, 5000)))
    assert BatteryIntents().step(T0, plan(grid_charge_max_w=3000), switch, 30) is None
    full = BatteryIntents().step(T0, plan(grid_charge_max_w=5000), switch, 30)
    assert full is not None
    assert full.action == BatteryAction(grid_charge_w=5000)


def test_discharge_lock_by_discharge_cap_or_by_min_soc() -> None:
    capped = BatteryIntents().step(T0, plan(discharge_lock=True), inputs(), 42)
    assert capped is not None
    assert capped.action == BatteryAction(max_discharge_w=0)
    floor = BatteryIntents().step(
        T0, plan(discharge_lock=True), inputs(capabilities=REST_CAPS, ranges=REST_RANGES), 42
    )
    assert floor is not None
    assert floor.action == BatteryAction(min_soc_pct=45)  # rounded up to the step
    low = BatteryIntents().step(
        T0, plan(discharge_lock=True), inputs(capabilities=REST_CAPS, ranges=REST_RANGES), 8
    )
    assert low is not None
    assert low.action == BatteryAction(min_soc_pct=15)  # never below the reserve
    p = BatteryIntents()
    assert p.step(T0, plan(discharge_lock=True), inputs(capabilities=frozenset()), 42) is None
    assert keys(p) == ["controller.battery.discharge_lock_unsupported"]


def test_a_planned_floor_above_the_charge_is_never_written() -> None:
    """ADR-0027: the plan may aim at the inverter's minimum or a seasonal reserve; the lock it
    carries is written at the live charge, so no inverter starts charging up to that floor."""
    rest = inputs(capabilities=REST_CAPS, ranges=REST_RANGES)
    intent = BatteryIntents().step(T0, plan(discharge_lock=True, min_soc_pct=50), rest, 30)
    assert intent is not None
    assert intent.action == BatteryAction(min_soc_pct=30)


def test_a_min_soc_lock_moves_once_the_soc_leaves_the_lock_tolerance() -> None:
    # review 6-I M1: the floor is kept exactly while the gate still counts it as a lock
    p = BatteryIntents(BatteryControlSettings(interval_s=0))
    rest = {"capabilities": REST_CAPS, "ranges": REST_RANGES}
    held = BatteryAction(min_soc_pct=45)
    for soc in (42.0, 44.0, 45.0, 45.4):
        assert p.wanted(T0, plan(discharge_lock=True), inputs(held=held, **rest), soc)[0] == held
    moved = p.wanted(T0, plan(discharge_lock=True), inputs(held=held, **rest), 45.6)[0]
    assert moved == BatteryAction(min_soc_pct=50)
    for soc in (47.0, 49.9, 50.4):
        again = p.wanted(T0, plan(discharge_lock=True), inputs(held=moved, **rest), soc)[0]
        assert again == moved
    up = p.wanted(T0, plan(discharge_lock=True), inputs(held=moved, **rest), 50.6)[0]
    assert up == BatteryAction(min_soc_pct=55)


@settings(max_examples=300, deadline=None)
@given(
    held=st.one_of(st.none(), st.sampled_from(range(5, 101, 5))),
    soc=st.floats(min_value=15.0, max_value=99.0, allow_nan=False),
)
def test_m1_the_written_lock_floor_is_always_a_lock_for_the_gate(
    held: int | None, soc: float
) -> None:
    """No flapping window (review 6-I M1): whatever floor the controller keeps or writes for a
    SoC in [reserve, range high) is a held lock by the gate's own test, so the EV side never
    sees the lock vanish while the battery controller considers it held."""
    p = BatteryIntents(BatteryControlSettings(interval_s=0))
    rest = {"capabilities": REST_CAPS, "ranges": REST_RANGES}
    current = None if held is None else BatteryAction(min_soc_pct=held)
    wanted = p.wanted(T0, plan(discharge_lock=True), inputs(held=current, **rest), soc)[0]
    assert isinstance(wanted, BatteryAction)
    assert discharge_lock_held(wanted, soc)
    if held is not None and held >= 15.0 and discharge_lock_held(current, soc):
        assert wanted == current  # a lock that still holds is not rewritten


def test_nothing_planned_releases_only_what_the_gate_holds() -> None:
    p = BatteryIntents()
    assert p.step(T0, plan(), inputs(), 40) is None
    released = p.step(
        T0, plan(), inputs(under_control=True, held=BatteryAction(max_discharge_w=0)), 40
    )
    assert released is not None
    assert isinstance(released.action, ReleaseAction)
    assert keys(p)[0] == "controller.battery.release"


def test_a_stale_or_default_plan_asks_for_nothing() -> None:
    stale = plan(discharge_lock=True, created=T0 - timedelta(hours=1))
    p = BatteryIntents()
    assert p.step(T0, stale, inputs(), 40) is None
    assert keys(p) == ["controller.battery.no_plan"]
    assert BatteryIntents().step(T0, Plan.default(), inputs(), 40) is None


def test_no_intent_while_blocked_or_while_the_gate_holds_it() -> None:
    from suncore.core.decisions import Reason  # noqa: PLC0415

    p = BatteryIntents()
    blocked = inputs(blocked=Reason(key="safety.emergency_stop"))
    assert p.step(T0, plan(discharge_lock=True), blocked, 40) is None
    held = inputs(under_control=True, held=BatteryAction(max_discharge_w=0))
    assert BatteryIntents().step(T0, plan(discharge_lock=True), held, 40) is None


def test_hysteresis_keeps_the_held_grid_power() -> None:
    p = BatteryIntents()
    held = inputs(under_control=True, held=BatteryAction(grid_charge_w=3000))
    for planned in (2800, 3100, 3250, 2900):
        assert p.wanted(T0, plan(grid_charge_max_w=planned), held, 30)[0] == BatteryAction(
            grid_charge_w=3000
        )
    assert p.wanted(T0, plan(grid_charge_max_w=3400), held, 30)[0] == BatteryAction(
        grid_charge_w=3400
    )


def test_one_intent_per_interval_and_repeats_only_after_repeat_s() -> None:
    p = BatteryIntents(BatteryControlSettings(interval_s=60, repeat_s=900))
    now = T0
    first = p.step(now, plan(now, discharge_lock=True), inputs(), 40)
    assert first is not None
    p.report(decide(first, DecisionKind.SHADOW))
    count = 1
    for _ in range(170):  # 14 min of 5 s ticks, same wish in shadow
        now += timedelta(seconds=5)
        if p.step(now, plan(now, discharge_lock=True), inputs(), 40) is not None:
            count += 1
    assert count == 1
    now += timedelta(seconds=70)
    again = p.step(now, plan(now, discharge_lock=True), inputs(), 40)
    assert again is not None  # after repeat_s the shadow "would have" is shown again


def test_a_pending_intent_blocks_new_ones_until_reported_or_timed_out() -> None:
    p = BatteryIntents(BatteryControlSettings(interval_s=0, pending_timeout_s=300))
    first = p.step(T0, plan(discharge_lock=True), inputs(), 40)
    assert first is not None
    later = T0 + timedelta(seconds=30)
    assert p.step(later, plan(later, grid_charge_max_w=2000), inputs(), 40) is None
    much_later = T0 + timedelta(seconds=301)
    assert p.step(much_later, plan(much_later, grid_charge_max_w=2000), inputs(), 40) is not None


@settings(max_examples=60, deadline=None)
@given(
    st.lists(
        st.tuples(
            st.sampled_from(["lock", "grid", "none"]),
            st.floats(500, 6000),
            st.floats(5, 100),
            st.sampled_from(list(DecisionKind)),
        ),
        min_size=20,
        max_size=400,
    )
)
def test_flapping_bands_never_oscillate_the_battery(
    ticks: list[tuple[str, float, float, DecisionKind]],
) -> None:
    """Whatever the plan and the gate do every 5 s: at most one battery intent per interval,
    every floor >= reserve, every grid power within the band and the battery's limit."""
    p = BatteryIntents(BatteryControlSettings(interval_s=60))
    now = T0
    last: datetime | None = None
    held: BatteryAction | None = None
    for kind, power, soc, verdict in ticks:
        now += timedelta(seconds=5)
        band = {"lock": {"discharge_lock": True}, "grid": {"grid_charge_max_w": power}}
        current = plan(now, **band.get(kind, {}))
        intent = p.step(now, current, inputs(held=held, under_control=held is not None), soc)
        if intent is None:
            continue
        if last is not None:
            assert now - last >= timedelta(seconds=60)
        last = now
        action = intent.action
        if isinstance(action, BatteryAction):
            if action.min_soc_pct is not None:
                assert action.min_soc_pct >= 15
            if action.grid_charge_w is not None:
                assert action.grid_charge_w <= min(power, 5000) + 1
        p.report(decide(intent, verdict))
        if verdict is DecisionKind.ACCEPTED:
            held = action if isinstance(action, BatteryAction) else None


def test_controller_submits_the_battery_intent_with_the_devices() -> None:
    controller = Controller([])
    result = controller.step(
        T0,
        ControllerInputs(
            flows=flows(grid_w=500, battery_w=0, soc_pct=40),
            plan=plan(discharge_lock=True),
            battery=inputs(),
        ),
    )
    assert [i.asset_id for i in result.intents] == [BATTERY_ASSET_ID]
    assert result.battery is not None
    assert result.battery.wanted == BatteryAction(max_discharge_w=0)
    assert controller.report(decide(result.intents[0], DecisionKind.ACCEPTED))
    no_battery = Controller([]).step(T0, ControllerInputs(plan=plan(discharge_lock=True)))
    assert no_battery.intents == ()
    assert no_battery.battery is None


def test_grid_charging_power_is_never_surplus_for_consumers() -> None:
    goals = GoalsConfig(climate_before_export=True)
    tracker = SurplusTracker(60)
    snapshot = flows(grid_w=3000, battery_w=3000, soc_pct=40)
    charging = tracker.update(T0, snapshot, goals, grid_charging=True)
    assert not charging.charging_available
    assert charging.latest_site_w == -3000  # the import, not the battery's charge
    plain = SurplusTracker(60).update(T0, snapshot, goals)
    assert plain.charging_available


def test_a_stale_soc_never_sets_a_floor() -> None:
    """Review 4-G minor 7: only an OK SoC reading counts."""
    from suncore.core.balance import Flow, FlowSnapshot  # noqa: PLC0415
    from suncore.core.signals import Quality  # noqa: PLC0415

    ok = Flow(500.0, Quality.OK)
    snapshot = FlowSnapshot(
        grid_w=ok,
        pv_w=Flow(0.0, Quality.OK),
        battery_w=Flow(0.0, Quality.OK),
        house_w=Flow(None, Quality.UNAVAILABLE),
        battery_soc_pct=Flow(42.0, Quality.STALE),
    )
    rest = inputs(capabilities=REST_CAPS, ranges=REST_RANGES)
    result = Controller([]).step(
        T0, ControllerInputs(flows=snapshot, plan=plan(discharge_lock=True), battery=rest)
    )
    assert result.intents == ()
    assert result.battery is not None
    assert [r.key for r in result.battery.reasons] == [
        "controller.battery.discharge_lock_unsupported"
    ]


def test_a_planned_charge_stops_at_its_target_also_without_a_handover() -> None:
    p = BatteryIntents()
    block = plan(grid_charge_max_w=3000, grid_charge_target_soc_pct=70)
    wanted, _ = p.wanted(T0, block, inputs(), 69.0)
    assert wanted == BatteryAction(grid_charge_w=3000)
    wanted, reasons = p.wanted(T0, block, inputs(), 70.0)
    assert wanted is None
    assert reasons[0].key == "controller.battery.target_reached"
    assert p.wanted(T0, block, inputs(), 68.0)[0] is None  # no new start for every percent
    more = plan(grid_charge_max_w=3000, grid_charge_target_soc_pct=80)
    assert p.wanted(T0, more, inputs(), 68.0)[0] == BatteryAction(grid_charge_w=3000)


def test_the_reached_target_is_forgotten_with_the_block_and_keeps_a_lock() -> None:
    p = BatteryIntents()
    block = plan(grid_charge_max_w=3000, grid_charge_target_soc_pct=70, discharge_lock=True)
    assert p.wanted(T0, block, inputs(), 71.0)[0] == BatteryAction(max_discharge_w=0.0)
    p.wanted(T0, plan(), inputs(), 69.0)
    assert p.wanted(T0, block, inputs(), 60.0)[0] == BatteryAction(grid_charge_w=3000)


def test_a_flickering_soc_at_the_target_starts_no_second_charge() -> None:
    p = BatteryIntents()
    block = plan(grid_charge_max_w=3000, grid_charge_target_soc_pct=70)
    socs = [69.0] * 5 + [70.0, 69.0] * 200
    on = [p.wanted(T0, block, inputs(), soc)[0] is not None for soc in socs]
    assert sum(now and not before for before, now in itertools.pairwise(on)) == 0


def test_a_reached_target_does_not_outlive_a_gap_without_a_plan() -> None:
    p = BatteryIntents()
    p.wanted(T0, plan(grid_charge_max_w=3000, grid_charge_target_soc_pct=70), inputs(), 70.0)
    later = T0 + timedelta(hours=24)
    block = plan(later, grid_charge_max_w=3000, grid_charge_target_soc_pct=70)
    assert p.wanted(later, block, inputs(), 30.0)[0] == BatteryAction(grid_charge_w=3000)


def _tick(
    p: BatteryIntents, at: datetime, held: BatteryAction | None, **band: Any
) -> BatteryAction | None:
    p.step(at, plan(at, **band), inputs(held=held, under_control=held is not None), 50)
    assert p.view is not None
    return p.view.wanted


def test_a_lock_the_plan_just_ended_does_not_come_back_at_once() -> None:
    """ADR-0025: on and off within a minute happened 46 times in the trial of December 2026."""
    p = BatteryIntents()
    lock = BatteryAction(max_discharge_w=0)
    assert _tick(p, T0, None, discharge_lock=True) == lock
    assert _tick(p, T0 + timedelta(minutes=1), lock) is None
    assert _tick(p, T0 + timedelta(minutes=2), None, discharge_lock=True) is None
    assert keys(p) == ["controller.battery.lock_waits"]
    assert p.view is not None
    assert p.view.reasons[0].args == {"remaining_s": 540}
    assert _tick(p, T0 + timedelta(minutes=11), None, discharge_lock=True) == lock
    # While it holds, nothing waits.
    assert _tick(p, T0 + timedelta(minutes=12), lock, discharge_lock=True) == lock


def test_the_wait_is_only_for_the_plans_own_flapping() -> None:
    lock = BatteryAction(max_discharge_w=0)
    later = T0 + timedelta(minutes=2)
    # A charging EV needs the lock at once (E6).
    p = BatteryIntents()
    _tick(p, T0, None, discharge_lock=True)
    _tick(p, T0 + timedelta(minutes=1), lock)
    p.step(later, plan(later), inputs(), 50, ev_lock=True)
    assert p.view is not None
    assert p.view.wanted == lock
    # Lock, grid charge, lock: the battery was never free in between.
    p = BatteryIntents()
    _tick(p, T0, None, discharge_lock=True)
    _tick(p, T0 + timedelta(minutes=1), lock, grid_charge_max_w=3000)
    assert _tick(p, later, None, discharge_lock=True) == lock


# --- room below the import limit ---------------------------------------------------------------


def _at_limit(
    p: BatteryIntents, at: datetime, deficit: float, held: BatteryAction | None, **band: Any
) -> Intent | None:
    return p.step(
        at,
        plan(at, **band),
        inputs(held=held, under_control=held is not None),
        30,
        grid=GridInputs.from_limit(3000),
        deficit_w=deficit,
        reserve_w=100,
    )


def test_a_planned_charge_makes_room_at_once_and_rises_after_a_calm_time() -> None:
    p = BatteryIntents(BatteryControlSettings(interval_s=0))
    first = _at_limit(p, T0, 700, None, grid_charge_max_w=4000)
    assert first is not None
    assert first.action == BatteryAction(grid_charge_w=1700)  # 3000 - 700 - 100 - 500
    assert keys(p) == ["controller.battery.grid_charge", "controller.battery.charge_limited"]
    p.report(decide(first, DecisionKind.ACCEPTED))
    held = BatteryAction(grid_charge_w=1700)
    less = _at_limit(p, T0 + timedelta(seconds=10), 1400, held, grid_charge_max_w=4000)
    assert less is not None
    assert less.action == BatteryAction(grid_charge_w=1000)
    p.report(decide(less, DecisionKind.ACCEPTED))
    held = BatteryAction(grid_charge_w=1000)
    early = T0 + timedelta(seconds=300)
    assert _at_limit(p, early, 700, held, grid_charge_max_w=4000) is None
    later = _at_limit(p, T0 + timedelta(seconds=620), 700, held, grid_charge_max_w=4000)
    assert later is not None
    assert later.action == BatteryAction(grid_charge_w=1700)


def test_a_planned_charge_without_room_waits_until_the_house_was_calm() -> None:
    p = BatteryIntents(BatteryControlSettings(interval_s=0))
    for seconds in range(0, 1200, 60):  # an oven that cycles: no room every other minute
        deficit = 4200 if seconds % 120 == 0 else 700
        at = T0 + timedelta(seconds=seconds)
        assert _at_limit(p, at, deficit, None, grid_charge_max_w=4000) is None
        assert keys(p) == ["controller.battery.charge_no_room"]
    start = _at_limit(p, T0 + timedelta(seconds=1740), 700, None, grid_charge_max_w=4000)
    assert start is not None
    assert start.action == BatteryAction(grid_charge_w=1700)


def test_an_on_off_charge_does_not_switch_with_small_load_changes() -> None:
    p = BatteryIntents()
    held: BatteryAction | None = None
    writes = 0
    for minute in range(30):
        at = T0 + timedelta(minutes=minute)
        intent = p.step(
            at,
            plan(at, grid_charge_max_w=4000),
            inputs(
                ranges=BatteryRanges(grid_charge_w=FieldRange(3000, 3000)),
                held=held,
                under_control=held is not None,
            ),
            30,
            grid=GridInputs.from_limit(6800),
            deficit_w=(3150, 3250)[minute % 2],  # the margin is there every other minute
            reserve_w=100,
        )
        if intent is not None:
            writes += 1
            p.report(decide(intent, DecisionKind.ACCEPTED))
            held = intent.action if isinstance(intent.action, BatteryAction) else None
    assert writes <= 1
    full = p.step(
        T0 + timedelta(minutes=31),
        plan(T0 + timedelta(minutes=31), grid_charge_max_w=4000),
        inputs(
            ranges=BatteryRanges(grid_charge_w=FieldRange(3000, 3000)),
            held=BatteryAction(grid_charge_w=3000),
            under_control=True,
        ),
        30,
        grid=GridInputs.from_limit(6800),
        deficit_w=3800,
        reserve_w=100,
    )
    assert full is not None
    assert full.action == ReleaseAction()
    assert keys(p) == ["controller.battery.release", "controller.battery.charge_no_room"]


def test_a_waiting_charge_keeps_the_lock_for_the_ev_and_the_plan() -> None:
    for band, ev_lock in (({}, True), ({"discharge_lock": True}, False)):
        p = BatteryIntents(BatteryControlSettings(interval_s=0))
        for seconds, deficit in ((0, 5600), (60, 700)):
            at = T0 + timedelta(seconds=seconds)
            intent = p.step(
                at,
                plan(at, grid_charge_max_w=4000, **band),
                inputs(),
                30,
                grid=GridInputs.from_limit(6000),
                deficit_w=deficit,
                reserve_w=100,
                ev_lock=ev_lock,
            )
            if seconds == 0:
                assert intent is not None
                p.report(decide(intent, DecisionKind.ACCEPTED))
            # Without room and while it waits for a calm time, the lock is what is wanted.
            assert p.view is not None
            assert p.view.wanted == BatteryAction(max_discharge_w=0)


def test_a_clock_set_back_ends_the_waits() -> None:
    p = BatteryIntents(BatteryControlSettings(interval_s=0))
    first = _at_limit(p, T0, 700, None, grid_charge_max_w=4000)
    assert first is not None
    p.report(decide(first, DecisionKind.ACCEPTED))
    assert _at_limit(p, T0, 4200, None, grid_charge_max_w=4000) is None
    back = _at_limit(p, T0 - timedelta(hours=2), 700, None, grid_charge_max_w=4000)
    assert back is not None
    assert back.action == BatteryAction(grid_charge_w=1700)


def test_a_charge_the_plan_lowers_rises_again_with_the_plan() -> None:
    p = BatteryIntents(BatteryControlSettings(interval_s=0))
    held = BatteryAction(grid_charge_w=2000)
    for seconds, power in ((0, 2000), (60, 4000)):
        at = T0 + timedelta(seconds=seconds)
        before = BatteryAction(grid_charge_w=4000) if seconds == 0 else held
        intent = p.step(
            at,
            plan(at, grid_charge_max_w=power),
            inputs(held=before, under_control=True),
            30,
            grid=GridInputs.from_limit(20_000),
            deficit_w=700,
            reserve_w=100,
        )
        assert intent is not None
        assert intent.action == BatteryAction(grid_charge_w=power)
        p.report(decide(intent, DecisionKind.ACCEPTED))


def test_an_ev_lock_holds_where_the_adapter_cannot_charge_from_the_grid() -> None:
    intent = BatteryIntents().step(
        T0,
        plan(grid_charge_max_w=3000),
        inputs(capabilities=REST_CAPS, ranges=REST_RANGES),
        42,
        ev_lock=True,
    )
    assert intent is not None
    assert intent.action == BatteryAction(min_soc_pct=45)


def test_a_plan_below_the_step_is_not_reported_as_a_lack_of_room() -> None:
    p = BatteryIntents()
    assert _at_limit(p, T0, 700, None, grid_charge_max_w=50) is None
    assert keys(p) == ["controller.battery.grid_charge_unsupported"]


def test_the_battery_keeps_helping_while_a_load_cycles() -> None:
    p = BatteryIntents(BatteryControlSettings(interval_s=0))
    lock = _at_limit(p, T0, 700, None, discharge_lock=True)
    assert lock is not None
    p.report(decide(lock, DecisionKind.ACCEPTED))
    held: BatteryAction | None = BatteryAction(max_discharge_w=0)
    actions = []
    for seconds in range(60, 1260, 60):
        deficit = 4200 if seconds % 120 == 0 else 700
        intent = _at_limit(p, T0 + timedelta(seconds=seconds), deficit, held, discharge_lock=True)
        if intent is not None:
            actions.append(intent.action)
            p.report(decide(intent, DecisionKind.ACCEPTED))
            held = None
    assert actions == [ReleaseAction()]  # once, not with every cycle
    again = _at_limit(p, T0 + timedelta(seconds=1810), 700, None, discharge_lock=True)
    assert again is not None
    assert again.action == BatteryAction(max_discharge_w=0)


def test_a_charge_lock_caps_charging_only_where_the_adapter_can() -> None:
    intent = BatteryIntents().step(T0, plan(charge_lock=True), inputs(), 42)
    assert intent is not None
    assert intent.action == BatteryAction(max_charge_w=0)
    p = BatteryIntents()
    rest = inputs(capabilities=REST_CAPS, ranges=REST_RANGES)
    assert p.step(T0, plan(charge_lock=True), rest, 42) is None
    assert keys(p) == ["controller.battery.charge_lock_unsupported"]
    for soc in (None, 14.9):  # unknown or below the reserve: the battery charges
        assert BatteryIntents().step(T0, plan(charge_lock=True), inputs(), soc) is None


def test_a_charge_lock_ends_with_its_plan_and_gives_way_to_the_discharge_lock() -> None:
    held = inputs(held=BatteryAction(max_charge_w=0), under_control=True)
    released = BatteryIntents().step(T0, plan(), held, 42)
    assert released is not None
    assert isinstance(released.action, ReleaseAction)
    both = BatteryIntents().step(T0, plan(charge_lock=True, discharge_lock=True), inputs(), 42)
    assert both is not None
    assert both.action == BatteryAction(max_discharge_w=0)


def test_a_charge_lock_lifted_for_the_export_limit_stays_off_until_the_plan_ends_it() -> None:
    p = BatteryIntents()
    held = inputs(held=BatteryAction(max_charge_w=0), under_control=True)
    lifted = p.step(T0, plan(charge_lock=True), held, 42, export_over_limit=True)
    assert lifted is not None
    assert isinstance(lifted.action, ReleaseAction)
    p.report(decide(lifted, DecisionKind.ACCEPTED))
    cap = BatteryAction(max_charge_w=0)
    for minute, lock, expected in (
        (2, True, None),
        (14, True, None),
        (16, False, None),
        (17, True, cap),
    ):
        at = T0 + timedelta(minutes=minute)
        intent = p.step(at, plan(at, charge_lock=lock), inputs(), 42)
        assert (None if intent is None else intent.action) == expected


def test_a_charge_lock_at_the_edge_of_the_reserve_does_not_flap() -> None:
    p = BatteryIntents()
    held: BatteryAction | None = None
    sent = 0
    for minute in range(30):
        at = T0 + timedelta(minutes=minute)
        now = inputs(held=held, under_control=held is not None)
        intent = p.step(at, plan(at, charge_lock=True), now, 15.0 - 0.1 * (minute % 2))
        if intent is None:
            continue
        sent += 1
        held = intent.action if isinstance(intent.action, BatteryAction) else None
        p.report(decide(intent, DecisionKind.ACCEPTED))
    assert sent <= 6  # a lock and its release per ten minutes at most


def test_a_plan_that_changes_its_mind_does_not_make_the_charge_lock_flap() -> None:
    p = BatteryIntents()
    held: BatteryAction | None = None
    locks = 0
    for minute in range(60):
        at = T0 + timedelta(minutes=minute)
        now = inputs(held=held, under_control=held is not None)
        intent = p.step(at, plan(at, charge_lock=minute % 4 < 2), now, 60)
        if intent is None:
            continue
        held = intent.action if isinstance(intent.action, BatteryAction) else None
        locks += held is not None
        p.report(decide(intent, DecisionKind.ACCEPTED))
    assert locks <= 6

# SPDX-License-Identifier: Apache-2.0
"""Calmer watchdog notifications (Phase 8, PR 8-B, plan 1.3).

No message for a pause under five minutes, one message for devices paused by the same kind of
fault, and nothing at all for what Home Assistant's own restart explains. The last test replays
the restarts of 2026-11-29, which had sent one message per device and restart.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from hypothesis import given, settings
from hypothesis import strategies as st

from suncore.app.notifications import watchdog_tripped
from suncore.core.decisions import Reason
from suncore.notify.model import Category, NotifyEvent
from suncore.notify.rules import PAUSE_HOLD_S, DeviceObs, Evaluation, Observation, RuleEngine

BERLIN = ZoneInfo("Europe/Berlin")
T0 = datetime(2026, 11, 29, 9, 0, tzinfo=BERLIN)
TICK = 5
HOLD = int(PAUSE_HOLD_S)

UNAVAILABLE = "safety.watchdog_unavailable"
STALE = "safety.watchdog_stale"
COOLDOWN = Reason(key="safety.watchdog_cooldown")
LOST = Reason(key="safety.connection_lost")
STARTING = Reason(key="safety.ha_starting")
RECONNECT = Reason(key="safety.reconnect_cooldown")
EMERGENCY = Reason(key="safety.emergency_stop")

NAMES = {"ac1": "Living room", "ac2": "Bedroom", "ac3": "Office", "pool": "Pool pump"}


def fault(key: str, entity_id: str) -> Reason:
    return Reason(key=key, args={"entity_id": entity_id})


def observe(now: datetime, paused: dict[str, Reason | None]) -> Observation:
    """What ``RuntimeObservationSource.observe`` builds from the devices' pause reasons."""
    return Observation(
        now=now,
        emergency_stop=False,
        global_mode="automatic",
        devices=[
            DeviceObs(did, NAMES[did], None, None, watchdog_tripped(reason), reason)
            for did, reason in paused.items()
        ],
    )


class Replay:
    """Feeds pause reasons tick by tick and collects what the rules would send."""

    def __init__(self, *device_ids: str) -> None:
        self.engine = RuleEngine()
        self.ids = device_ids
        self.now = T0
        self.events: list[tuple[int, NotifyEvent]] = []
        self.resolved: list[tuple[int, str]] = []
        self.step({})  # the baseline: nothing is paused

    def step(self, paused: dict[str, Reason | None]) -> Evaluation:
        state = dict.fromkeys(self.ids, None) | paused
        result = self.engine.evaluate(observe(self.now, state))
        offset = int((self.now - T0).total_seconds())
        self.events += [(offset, e) for e in result.events]
        self.resolved += [(offset, key) for key in result.resolved]
        self.now += timedelta(seconds=TICK)
        return result

    def run(self, seconds: int, paused: dict[str, Reason | None]) -> None:
        for _ in range(seconds // TICK):
            self.step(paused)

    @property
    def keys(self) -> list[str]:
        return [e.key for _, e in self.events]


# --- the mapping from pause reasons ---------------------------------------------------------


def test_only_watchdog_reasons_are_trips_and_a_restart_hides_them() -> None:
    assert watchdog_tripped(None) is False
    assert watchdog_tripped(EMERGENCY) is False
    assert watchdog_tripped(fault(UNAVAILABLE, "climate.ac1")) is True
    assert watchdog_tripped(COOLDOWN) is True
    for reason in (LOST, STARTING, RECONNECT):
        assert watchdog_tripped(reason) is None


# --- five minutes ---------------------------------------------------------------------------


def test_a_pause_under_five_minutes_sends_nothing() -> None:
    replay = Replay("ac1")
    replay.run(HOLD - 120 - TICK, {"ac1": fault(UNAVAILABLE, "climate.ac1")})
    replay.run(120, {"ac1": COOLDOWN})
    replay.run(600, {})
    assert replay.events == []
    assert replay.resolved == []


def test_a_pause_is_announced_once_when_it_has_lasted_five_minutes() -> None:
    replay = Replay("ac1")
    replay.run(1800, {"ac1": fault(UNAVAILABLE, "sensor.ac1_power")})
    assert replay.keys == ["paused:ac1"]
    offset, event = replay.events[0]
    assert offset == TICK + HOLD  # the pause began with the first step after the baseline
    assert event.category is Category.ERROR
    assert event.reason == Reason(
        key="notify.error.paused_by_input",
        args={
            "count": 1,
            "devices": "Living room",
            "kind": "unavailable",
            "minutes": 5,
            "entity_id": "sensor.ac1_power",
        },
    )


def test_the_cool_down_counts_as_part_of_the_pause() -> None:
    replay = Replay("ac1")
    replay.run(HOLD - 60, {"ac1": fault(STALE, "sensor.ac1_power")})
    replay.run(120, {"ac1": COOLDOWN})
    assert replay.keys == ["paused:ac1"]
    # the message still names the fault, not the cool-down
    assert replay.events[0][1].reason.args["kind"] == "stale"
    assert replay.events[0][1].reason.args["entity_id"] == "sensor.ac1_power"


def test_the_end_of_an_announced_pause_dismisses_its_message() -> None:
    replay = Replay("ac1")
    replay.run(HOLD + 60, {"ac1": fault(UNAVAILABLE, "climate.ac1")})
    assert replay.resolved == []
    replay.run(TICK, {})
    assert [key for _, key in replay.resolved] == ["paused:ac1"]
    # a pause that was never announced has nothing to dismiss
    replay.run(60, {"ac1": fault(UNAVAILABLE, "climate.ac1")})
    replay.run(60, {})
    assert [key for _, key in replay.resolved] == ["paused:ac1"]


def test_a_second_pause_starts_a_new_clock() -> None:
    replay = Replay("ac1")
    for _ in range(4):  # four minutes paused, one minute fine, again and again
        replay.run(240, {"ac1": fault(UNAVAILABLE, "climate.ac1")})
        replay.run(60, {})
    assert replay.events == []


def test_what_is_paused_at_the_first_observation_is_never_announced() -> None:
    engine = RuleEngine()
    now = T0
    seen: list[str] = []
    for _ in range(200):
        seen += [
            e.key for e in engine.evaluate(observe(now, {"ac1": fault(STALE, "sensor.x")})).events
        ]
        now += timedelta(seconds=TICK)
    assert seen == []
    assert engine.evaluate(observe(now, {"ac1": None})).resolved == ()


# --- one message per cause ------------------------------------------------------------------


def test_devices_paused_by_the_same_site_sensor_share_one_message() -> None:
    replay = Replay("ac1", "ac2", "ac3", "pool")
    grid = fault(STALE, "sensor.grid_power")
    replay.run(HOLD + 600, dict.fromkeys(replay.ids, grid))
    assert replay.keys == ["paused:ac1,ac2,ac3,pool"]
    reason = replay.events[0][1].reason
    assert reason.key == "notify.error.paused_by_input"
    assert reason.args == {
        "count": 4,
        "devices": "Living room, Bedroom, Office, Pool pump",
        "kind": "stale",
        "minutes": 5,
        "entity_id": "sensor.grid_power",
    }


def test_devices_with_the_same_kind_of_fault_on_their_own_inputs_share_one_message() -> None:
    """Three air conditioners of one cloud integration drop out within half a minute."""
    replay = Replay("ac1", "ac2", "ac3", "pool")
    state: dict[str, Reason | None] = {}
    for did in ("ac1", "ac2", "ac3"):
        state[did] = fault(UNAVAILABLE, f"climate.{did}")
        replay.run(15, state)
    replay.run(HOLD + 300, state)
    assert replay.keys == ["paused:ac1,ac2,ac3"]
    offset, event = replay.events[0]
    assert offset == TICK + HOLD  # five minutes after the first of them
    assert event.reason.key == "notify.error.paused"  # no single input to name
    assert event.reason.args == {
        "count": 3,
        "devices": "Living room, Bedroom, Office",
        "kind": "unavailable",
        "minutes": 5,
    }


def test_different_kinds_of_fault_are_different_messages() -> None:
    replay = Replay("ac1", "pool")
    replay.run(
        HOLD + 60,
        {"ac1": fault(UNAVAILABLE, "climate.ac1"), "pool": fault(STALE, "sensor.pool_power")},
    )
    assert sorted(replay.keys) == ["paused:ac1", "paused:pool"]


def test_a_group_message_is_dismissed_when_its_last_device_is_back() -> None:
    replay = Replay("ac1", "ac2")
    both = {"ac1": fault(UNAVAILABLE, "climate.ac1"), "ac2": fault(UNAVAILABLE, "climate.ac2")}
    replay.run(HOLD + 60, both)
    assert replay.keys == ["paused:ac1,ac2"]
    replay.run(60, {"ac2": both["ac2"]})
    assert replay.resolved == []
    replay.run(TICK, {})
    assert [key for _, key in replay.resolved] == ["paused:ac1,ac2"]


def test_a_device_that_joins_after_the_message_gets_its_own_after_five_minutes() -> None:
    replay = Replay("ac1", "ac2")
    first = {"ac1": fault(UNAVAILABLE, "climate.ac1")}
    replay.run(HOLD + 60, first)
    both = first | {"ac2": fault(UNAVAILABLE, "climate.ac2")}
    replay.run(HOLD - 60, both)
    assert replay.keys == ["paused:ac1"]
    replay.run(120, both)
    assert replay.keys == ["paused:ac1", "paused:ac2"]


def test_a_removed_device_ends_its_pause() -> None:
    replay = Replay("ac1")
    replay.run(HOLD + 60, {"ac1": fault(UNAVAILABLE, "climate.ac1")})
    result = replay.engine.evaluate(observe(replay.now, {}))
    assert result.resolved == ("paused:ac1",)


# --- Home Assistant restarts ----------------------------------------------------------------


def test_a_restart_is_never_announced_however_long_it_takes() -> None:
    replay = Replay("ac1", "pool")
    replay.run(3600, dict.fromkeys(replay.ids, LOST))
    replay.run(180, dict.fromkeys(replay.ids, STARTING))
    replay.run(120, dict.fromkeys(replay.ids, RECONNECT))
    replay.run(600, {})
    assert replay.events == []
    assert replay.resolved == []


def test_a_pause_keeps_its_clock_while_home_assistant_restarts() -> None:
    """The trip is hidden behind the restart's reasons, not over: it is announced when it shows
    again after five minutes in total, and its message is not dismissed in between."""
    replay = Replay("ac1")
    broken = fault(UNAVAILABLE, "sensor.ac1_power")
    replay.run(120, {"ac1": broken})
    replay.run(60, {"ac1": LOST})
    replay.run(40, {"ac1": STARTING})
    replay.run(60, {"ac1": broken})
    assert replay.events == []
    replay.run(60, {"ac1": broken})
    assert replay.keys == ["paused:ac1"]
    replay.run(60, {"ac1": LOST})
    assert replay.resolved == []
    replay.run(60, {"ac1": STARTING})
    replay.run(TICK, {})
    assert [key for _, key in replay.resolved] == ["paused:ac1"]


def test_a_trip_that_is_gone_after_the_restart_was_never_announced() -> None:
    replay = Replay("ac1")
    replay.run(60, {"ac1": fault(UNAVAILABLE, "climate.ac1")})
    replay.run(900, {"ac1": LOST})
    replay.run(600, {})
    assert replay.events == []


def test_the_restarts_of_2026_11_29_send_nothing() -> None:
    """About ten restarts in one day, four air conditioners whose integration loads late.

    Before Phase 8 every restart ended in a cool-down that read ``safety.watchdog_cooldown`` and
    the entities were ``unavailable`` for a while: one message per device and restart. Both
    sequences are replayed: the reasons as they were then, and as they are since PR 8-A.
    """
    ids = ("ac1", "ac2", "ac3", "pool")
    before = Replay(*ids)
    since = Replay(*ids)
    for _ in range(10):
        for replay, late, cooldown in (
            (before, {d: fault(UNAVAILABLE, f"climate.{d}") for d in ids}, COOLDOWN),
            (since, dict.fromkeys(ids, STARTING), RECONNECT),
        ):
            replay.run(60, dict.fromkeys(ids, LOST))
            replay.run(40, late)
            replay.run(120, dict.fromkeys(ids, cooldown))
            replay.run(1800, {})
    assert before.events == []
    assert since.events == []


# --- properties -----------------------------------------------------------------------------

_REASONS = st.sampled_from(
    [
        None,
        fault(UNAVAILABLE, "climate.x"),
        fault(STALE, "sensor.grid_power"),
        COOLDOWN,
        LOST,
        STARTING,
        RECONNECT,
        EMERGENCY,
    ]
)
_RUNS = st.lists(
    st.tuples(st.integers(1, 90), st.fixed_dictionaries({"ac1": _REASONS, "ac2": _REASONS})),
    min_size=1,
    max_size=12,
)


@settings(max_examples=200, deadline=None)
@given(_RUNS)
def test_no_message_without_five_minutes_of_pause_and_each_device_once(
    runs: list[tuple[int, dict[str, Reason | None]]],
) -> None:
    replay = Replay("ac1", "ac2")
    streak = dict.fromkeys(replay.ids, 0)  # ticks since the device was last seen not tripped
    announced: dict[str, bool] = dict.fromkeys(replay.ids, False)
    longest = 0
    for ticks, paused in runs:
        for _ in range(ticks):
            result = replay.step(paused)
            for did in replay.ids:
                tripped = watchdog_tripped(paused[did])
                if tripped is False:
                    streak[did] = 0
                    announced[did] = False
                else:
                    streak[did] += 1 if tripped or streak[did] else 0
            longest = max(streak.values())
            for event in result.events:
                members = event.key.removeprefix("paused:").split(",")
                # somebody has been paused for five minutes ...
                assert longest * TICK > HOLD - TICK
                for did in members:
                    # ... and nobody is told twice about the same pause
                    assert not announced[did]
                    assert streak[did] > 0
                    announced[did] = True

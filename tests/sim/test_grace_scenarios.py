# SPDX-License-Identifier: Apache-2.0
"""Closed loop for the grace periods of Phase 8 (plan package 1, PR 8-A).

``device_dropout``: a 10 s dropout of a controlled unit is bridged, a 120 s dropout trips it
after the grace period. ``device_flapping``: an input that comes and goes every few seconds
gets one grace period, not one per dropout. ``ha_restart``: a Home Assistant restart whose
entities come back 40 s after the connection causes no watchdog trip and no notification;
``ha_restart_late``: neither does a unit whose entities arrive 30 s after Home Assistant
reports that it is running. Each
scenario is also played with the grace periods switched off, to show that it bites without
them.

PR 8-B adds what the user gets to see of it: no notification for these pauses (all are shorter
than five minutes), and one log line per watchdog trip that names the entity.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

import pytest
from structlog.testing import capture_logs

from suncore.app.notifications import WATCHDOG_PREFIX, watchdog_tripped
from suncore.core.control import ControlSettings
from suncore.core.decisions import Decision, DecisionKind, OperatingMode, ReleaseAction
from suncore.notify import DeviceObs, NotifyEvent, Observation, RuleEngine
from suncore.sim.runner import RunResult, ScenarioRunner
from suncore.sim.scenario import load_scenario
from tests.sim.helpers import catalog

pytestmark = pytest.mark.simulator

SETTINGS = ControlSettings()
GRACE = SETTINGS.device_grace_s
COOLDOWN = SETTINGS.safe_state_cooldown_s
TICK = 5
NO_GRACE = {"device_grace_s": 0.0, "startup_grace_s": 0.0}
"""The behaviour before Phase 8."""


@dataclass
class Played:
    result: RunResult
    pauses: dict[str, list[str | None]] = field(default_factory=dict)
    """Device id -> the pause reason key the API would show, per scenario step."""
    bridged: dict[str, list[bool]] = field(default_factory=dict)
    events: list[tuple[int, NotifyEvent]] = field(default_factory=list)
    """What the notification rules would have sent, with the step offset in seconds."""
    logs: list[dict[str, Any]] = field(default_factory=list)
    """The ``control.watchdog_*`` log lines of the run."""

    def seconds(self, decision: Decision) -> float:
        return (decision.ts - self.result.scenario.start).total_seconds()

    def decisions(self, device_id: str, start_s: float, end_s: float) -> list[Decision]:
        return [
            d
            for d in self.result.decisions
            if d.intent.asset_id == device_id and start_s <= self.seconds(d) < end_s
        ]

    def writes(self, device_id: str, start_s: float, end_s: float = 1e12) -> list[Decision]:
        return [
            d
            for d in self.decisions(device_id, start_s, end_s)
            if d.kind is DecisionKind.ACCEPTED and not isinstance(d.intent.action, ReleaseAction)
        ]

    def releases(self, device_id: str, start_s: float, end_s: float) -> list[Decision]:
        return [
            d
            for d in self.decisions(device_id, start_s, end_s)
            if isinstance(d.intent.action, ReleaseAction)
        ]

    def pause_keys(self, device_id: str, start_s: float, end_s: float) -> list[str | None]:
        """The distinct pause reasons of a window, in the order they appeared."""
        step = self.result.step_s
        out: list[str | None] = []
        for key in self.pauses[device_id][int(start_s // step) : int(end_s // step)]:
            if not out or out[-1] != key:
                out.append(key)
        return out


async def _play(name: str, settings: dict[str, Any] | None) -> Played:
    scenario = load_scenario(name)
    runner = ScenarioRunner(
        scenario, catalog(), global_mode=OperatingMode.AUTOMATIC, settings=settings
    )
    engine = RuleEngine()
    played: Played | None = None
    pauses: dict[str, list[str | None]] = {}
    bridged: dict[str, list[bool]] = {}
    events: list[tuple[int, NotifyEvent]] = []
    with capture_logs() as logs:
        try:
            await runner.start()
            for index in range(scenario.steps):
                await runner.step(index)
                stack = runner.stack
                assert stack is not None
                now = stack.now()
                observed: list[DeviceObs] = []
                for device_id in runner.configs:
                    reason = stack.watchdog.pause_reason(device_id, now)
                    pauses.setdefault(device_id, []).append(None if reason is None else reason.key)
                    bridged.setdefault(device_id, []).append(
                        stack.watchdog.grace_reason(device_id) is not None
                    )
                    # the production mapping of ``RuntimeObservationSource.observe``
                    observed.append(
                        DeviceObs(
                            device_id, device_id, None, None, watchdog_tripped(reason), reason
                        )
                    )
                offset = index * scenario.step_s
                evaluation = engine.evaluate(
                    Observation(
                        now=scenario.start + timedelta(seconds=offset),
                        emergency_stop=False,
                        global_mode="automatic",
                        devices=observed,
                    )
                )
                events += [(offset, e) for e in evaluation.events if e.key.startswith("paused:")]
            played = Played(await runner.finish(), pauses, bridged, events)
        finally:
            await runner.close()
    played.logs = [dict(e) for e in logs if str(e.get("event", "")).startswith("control.watchdog_")]
    return played


_CACHE: dict[tuple[str, bool], Played] = {}


def play(name: str, *, grace: bool = True) -> Played:
    key = (name, grace)
    if key not in _CACHE:
        _CACHE[key] = asyncio.run(_play(name, None if grace else NO_GRACE))
    return _CACHE[key]


def setpoint(p: Played, at_s: float) -> float | None:
    return p.result.devices["ac"].setpoint_c[int(at_s // p.result.step_s)]


# --- device dropout: 10 s and 120 s ---------------------------------------------------------

SHORT = (1800, 1810)
LONG = (3000, 3120)


def test_the_unit_is_under_control_before_each_dropout() -> None:
    """The premise: SunCore has shifted the air conditioner away from the user's 24 °C."""
    p = play("device_dropout")
    assert setpoint(p, SHORT[0] - TICK) != 24.0
    assert setpoint(p, LONG[0] - TICK) != 24.0


def test_a_ten_second_dropout_is_bridged() -> None:
    p = play("device_dropout")
    start, end = SHORT
    # no trip, no pause, no release, no notification
    assert p.pause_keys("ac", start, end + COOLDOWN) == [None]
    assert p.releases("ac", start, end + COOLDOWN) == []
    assert [e for t, e in p.events if t < LONG[0]] == []
    # it was bridged while it lasted, and nothing was raised meanwhile
    window = p.bridged["ac"][start // TICK : end // TICK + 1]
    assert any(window)
    assert p.writes("ac", start, end + TICK) == []
    # no raise until the value has been back for a full grace period, then it is over
    assert all(p.bridged["ac"][(end + TICK) // TICK : int(end + GRACE - TICK) // TICK])
    assert not any(p.bridged["ac"][int(end + GRACE + 2 * TICK) // TICK : LONG[0] // TICK])
    # the unit keeps the level SunCore had set, and control simply goes on afterwards
    assert setpoint(p, end + 2 * TICK) == setpoint(p, start - TICK)
    assert setpoint(p, end + 60) != 24.0


def test_without_the_grace_period_the_same_dropout_trips_the_unit() -> None:
    p = play("device_dropout", grace=False)
    start, end = SHORT
    assert "safety.watchdog_unavailable" in p.pause_keys("ac", start, end + TICK)
    assert p.releases("ac", start, end + COOLDOWN) != []
    # the pause lasts 130 s: since PR 8-B that is not worth a message
    assert p.events == []


def test_a_two_minute_dropout_trips_after_the_grace_period() -> None:
    p = play("device_dropout")
    start, end = LONG
    # bridged for 60 s: no pause, no release attempt, no increase
    assert p.pause_keys("ac", start, start + GRACE - TICK) == [None]
    assert p.releases("ac", start, start + GRACE - TICK) == []
    assert p.writes("ac", start, end) == []
    # then the safe state: paused with the cause, and a release is attempted
    tripped = p.pauses["ac"].index("safety.watchdog_unavailable", start // TICK) * TICK
    assert start + GRACE - TICK <= tripped <= start + GRACE + 2 * TICK
    first = min(p.seconds(d) for d in p.releases("ac", start, end + COOLDOWN))
    assert start + GRACE - TICK <= first <= start + GRACE + 2 * TICK
    assert p.pause_keys("ac", tripped, end + COOLDOWN + 3 * TICK)[:2] == [
        "safety.watchdog_unavailable",
        "safety.watchdog_cooldown",
    ]
    # back at the user's set-point once the unit is reachable again
    assert setpoint(p, end + 60) == 24.0
    # control resumes only after the cool-down
    again = [p.seconds(d) for d in p.writes("ac", end)]
    assert again
    assert min(again) >= end + COOLDOWN - TICK
    # paused for three minutes (60 s of dropout after the grace period, 120 s of cool-down):
    # no notification, but the log names the entity
    assert p.events == []
    [trip] = [e for e in p.logs if e["event"] == "control.watchdog_tripped"]
    assert trip["scope"] == "ac"
    assert trip["kind"] == "unavailable"
    assert trip["reason"] == "safety.watchdog_unavailable"
    assert trip["log_level"] == "warning"
    assert isinstance(trip["entity_id"], str)
    assert trip["entity_id"]
    [resumed] = [e for e in p.logs if e["event"] == "control.watchdog_resumed"]
    assert resumed["scope"] == "ac"
    assert 180 - 2 * TICK <= resumed["paused_s"] <= 180 + 2 * TICK


def test_the_other_device_is_never_affected() -> None:
    p = play("device_dropout")
    assert p.pause_keys("pool", 0, 5400) == [None]
    assert p.releases("pool", 0, 5400) == []
    assert not any(p.bridged["pool"])


def test_no_load_is_raised_while_any_input_is_bridged() -> None:
    """W1 in the closed loop: no accepted write of a bridged unit that is not a release."""
    for name in ("device_dropout", "device_flapping", "ha_restart", "ha_restart_late"):
        p = play(name)
        for device_id, flags in p.bridged.items():
            for i, flag in enumerate(flags):
                if flag:
                    assert p.writes(device_id, i * TICK, (i + 1) * TICK) == []


# --- flapping input: gone for 5 s every 20 s, for three minutes -----------------------------

FLAPPING = (1800, 1965)
"""First dropout and the end of the last one."""


def test_a_flapping_input_is_bridged_once_and_then_trips() -> None:
    """Review of PR 8-A, F2. Counted on what was written, not on the watchdog's own flags."""
    p = play("device_flapping")
    start, end = FLAPPING
    assert setpoint(p, start - TICK) != 24.0  # under control when it begins
    # one grace period from the first dropout: no pause and no release during it ...
    assert p.pause_keys("ac", start, start + GRACE - TICK) == [None]
    assert p.releases("ac", start, start + GRACE - TICK) == []
    # ... and no write at all from the first dropout until control resumes: the unit is never
    # raised between two dropouts
    resume = end + COOLDOWN
    assert p.writes("ac", start, resume - TICK) == []
    # the trip comes one grace period after the first dropout, not after the last
    tripped = p.pauses["ac"].index("safety.watchdog_unavailable", start // TICK) * TICK
    assert start + GRACE - TICK <= tripped <= start + GRACE + 2 * TICK
    # from then on the unit is paused without a gap until the dropouts are over and cooled down
    paused = p.pauses["ac"][tripped // TICK : int(resume - 2 * TICK) // TICK]
    assert set(paused) == {"safety.watchdog_unavailable", "safety.watchdog_cooldown"}
    # it was handed back exactly once (the first attempt may fail while it is unreachable)
    released = [d for d in p.releases("ac", start, resume) if d.kind is DecisionKind.ACCEPTED]
    assert len(released) == 1
    assert setpoint(p, p.seconds(released[0]) + 2 * TICK) == 24.0
    assert setpoint(p, resume - 2 * TICK) == 24.0
    # control resumes after the cool-down
    again = [p.seconds(d) for d in p.writes("ac", end)]
    assert again
    assert min(again) >= resume - TICK
    # the other device never notices
    assert p.pause_keys("pool", 0, 5400) == [None]
    assert not any(p.bridged["pool"])
    # PR 8-B: the whole episode is one trip in the log and, at under five minutes, no message
    [trip] = [e for e in p.logs if e["event"] == "control.watchdog_tripped"]
    assert (trip["scope"], trip["kind"]) == ("ac", "unavailable")
    [resumed] = [e for e in p.logs if e["event"] == "control.watchdog_resumed"]
    assert resumed["scope"] == "ac"
    assert resumed["paused_s"] < 300
    assert p.events == []


def test_without_the_grace_period_the_flapping_input_trips_at_once() -> None:
    p = play("device_flapping", grace=False)
    start, _ = FLAPPING
    assert p.pause_keys("ac", start, start + TICK + 1)[-1] == "safety.watchdog_unavailable"


# --- Home Assistant restart: entities 40 s late ----------------------------------------------

DOWN = (1800, 1860)
STARTING = (1860, 1900)


def test_a_restart_causes_no_trip_and_no_notification() -> None:
    p = play("ha_restart")
    for device_id in ("pool", "ac"):
        keys = p.pause_keys(device_id, DOWN[0], STARTING[1] + COOLDOWN + 6 * TICK)
        assert keys == [
            "safety.connection_lost",
            "safety.ha_starting",
            "safety.reconnect_cooldown",
            None,
        ], device_id
        assert not any(
            key is not None and key.startswith(WATCHDOG_PREFIX) for key in p.pauses[device_id]
        )
    assert p.events == []
    assert p.logs == []


def test_a_restart_without_the_start_up_grace_trips_every_device() -> None:
    p = play("ha_restart", grace=False)
    for device_id in ("pool", "ac"):
        keys = p.pause_keys(device_id, DOWN[0], STARTING[1] + COOLDOWN + 6 * TICK)
        assert "safety.watchdog_unavailable" in keys
    tripped = {e["scope"] for e in p.logs if e["event"] == "control.watchdog_tripped"}
    assert {"ac", "pool", "site"} <= tripped
    # still no notification since PR 8-B: the pause is over within five minutes
    assert p.events == []


def test_nothing_is_written_until_home_assistant_is_up_and_the_cool_down_is_over() -> None:
    p = play("ha_restart")
    resume = STARTING[1] + COOLDOWN
    for device_id in ("pool", "ac"):
        assert p.writes(device_id, DOWN[0], resume - TICK) == []
        # the devices were handed back (as after every connection loss) ...
        assert p.releases(device_id, DOWN[1], resume) != []
    i = int((STARTING[1] + 60) // TICK)
    assert p.result.devices["pool"].on[i] is False
    assert p.result.devices["ac"].setpoint_c[i] == 24.0
    # ... and SunCore takes over again afterwards
    assert p.writes("ac", resume - TICK) != []


def test_the_start_up_ends_when_home_assistant_reports_running() -> None:
    """The cool-down starts when the start-up is over (1900 s), not at the reconnect (1860 s)
    and not at the grace period's time limit (1860 + 180 s)."""
    p = play("ha_restart")
    pauses = p.pauses["ac"]
    last_starting = max(i for i, key in enumerate(pauses) if key == "safety.ha_starting") * TICK
    assert STARTING[1] - 2 * TICK <= last_starting <= STARTING[1] + TICK
    last_paused = max(i for i, key in enumerate(pauses) if key is not None) * TICK
    assert STARTING[1] + COOLDOWN - 2 * TICK <= last_paused <= STARTING[1] + COOLDOWN + 2 * TICK


# --- Home Assistant restart: one integration delivers its entities after "running" ---------------

LATE = 1930
"""The air conditioner's entities arrive 30 s after Home Assistant reports that it is running."""


def last_paused(p: Played, device_id: str) -> int:
    return max(i for i, key in enumerate(p.pauses[device_id]) if key is not None) * TICK


def test_entities_that_arrive_after_running_cause_no_trip_and_no_notification() -> None:
    p = play("ha_restart_late")
    for device_id in ("pool", "ac"):
        keys = p.pause_keys(device_id, DOWN[0], LATE + COOLDOWN + 6 * TICK)
        assert keys == [
            "safety.connection_lost",
            "safety.ha_starting",
            "safety.reconnect_cooldown",
            None,
        ], device_id
        assert not any(
            key is not None and key.startswith(WATCHDOG_PREFIX) for key in p.pauses[device_id]
        )
    assert p.events == []


def test_the_late_unit_waits_one_cool_down_from_the_arrival_of_its_entities() -> None:
    p = play("ha_restart_late")
    resume = LATE + COOLDOWN
    assert resume - 2 * TICK <= last_paused(p, "ac") <= resume + 2 * TICK
    assert p.writes("ac", DOWN[0], resume - 2 * TICK) == []
    assert p.writes("ac", resume - 2 * TICK) != []
    # the pump was complete when Home Assistant was running and is not held back by the other
    on_time = STARTING[1] + COOLDOWN
    assert on_time - 2 * TICK <= last_paused(p, "pool") <= on_time + 2 * TICK

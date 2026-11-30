# SPDX-License-Identifier: Apache-2.0
"""Watchdog grace periods (Phase 8, plan package 1): the device grace and the start-up grace.

Both only delay a trip. What these tests pin down:

* the device grace bridges ``unavailable`` and nothing else, only from ``NORMAL``, never longer
  than ``device_grace_s`` after the first dropout (an input that comes and goes gets no new
  period until it has been back for ``device_grace_s``), and reports itself so the gate can
  refuse load increases;
* the start-up grace pauses everything, waives ``unavailable`` for the site and the devices,
  ends on "running" or its time limit, and when it ends restarts a running cool-down and starts
  one for every scope it waived a fault for;
* the cool-down after a connection loss alone is not reported as a watchdog trip.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from hypothesis import example, given, settings
from hypothesis import strategies as st

from suncore.core.control import ControlSettings, DeviceState
from suncore.core.signals import Quality, Sample
from suncore.core.units import Unit
from suncore.safety.watchdog import (
    REASON_CONNECTION_LOST,
    REASON_COOLDOWN,
    REASON_HA_STARTING,
    REASON_RECONNECT_COOLDOWN,
    SITE_SCOPE,
    ScopeState,
    Watchdog,
    sensor_grace_reason,
)
from tests.safety.helpers import T0
from tests.safety.test_watchdog import kinds, samples, site

GRACE = 60.0
COOLDOWN = 120.0
STARTUP = 180.0
SETTINGS = ControlSettings(
    safe_state_cooldown_s=COOLDOWN, device_grace_s=GRACE, startup_grace_s=STARTUP
)
POWER = "sensor.ac_power"
ON = DeviceState(on=True)
GONE = DeviceState(quality=Quality.UNAVAILABLE)


def at(seconds: float) -> datetime:
    return T0 + timedelta(seconds=seconds)


def power(t: datetime, *, ok: bool = True, quality: Quality | None = None) -> dict[str, Sample]:
    if quality is not None:
        return {POWER: Sample(400.0, Unit.W, t, quality)}
    return {
        POWER: Sample(400.0 if ok else None, Unit.W, t, Quality.OK if ok else Quality.UNAVAILABLE)
    }


def check(wd: Watchdog, seconds: float, *, ok: bool = True, state: DeviceState = ON) -> list[str]:
    t = at(seconds)
    return kinds(wd.check_device(t, "ac", power(t, ok=ok), state))


# --- device grace ---------------------------------------------------------------------------


def test_a_short_dropout_is_bridged_and_reported() -> None:
    wd = Watchdog(SETTINGS)
    assert check(wd, 0) == []
    assert wd.grace_reason("ac") is None
    for seconds in (5, 10, 30, 59):
        assert check(wd, seconds, ok=False) == []
        assert wd.state("ac", at(seconds)) is ScopeState.NORMAL
        assert not wd.is_paused("ac", at(seconds))
        assert wd.pause_reason("ac", at(seconds)) is None
        assert wd.grace_reason("ac") == sensor_grace_reason(POWER)
        assert wd.grace_since("ac") == at(5)
    # The value is back, but not for long enough yet: still bridged, no increase (W1).
    for seconds in (62, 90, 121):
        assert check(wd, seconds) == []
        assert wd.state("ac", at(seconds)) is ScopeState.NORMAL
        assert wd.grace_reason("ac") == sensor_grace_reason(POWER)
        assert wd.grace_since("ac") == at(5)
    assert check(wd, 62 + GRACE) == []  # back for 60 s without a gap: the clock is dropped
    assert wd.grace_reason("ac") is None
    assert wd.grace_since("ac") is None
    assert wd.state("ac", at(62 + GRACE)) is ScopeState.NORMAL


def test_a_dropout_that_outlasts_the_grace_period_trips() -> None:
    wd = Watchdog(SETTINGS)
    assert check(wd, 0, ok=False) == []
    assert check(wd, 55, ok=False) == []
    assert check(wd, 60, ok=False) == ["unavailable"]  # 60 s after the first missing check
    assert wd.state("ac", at(60)) is ScopeState.SAFE
    assert wd.is_paused("ac", at(60))
    reason = wd.pause_reason("ac", at(60))
    assert reason is not None
    assert reason.key == "safety.watchdog_unavailable"
    assert wd.grace_reason("ac") is None  # tripped, not bridged
    assert check(wd, 65, ok=False) == ["unavailable"]
    assert check(wd, 70) == []
    assert wd.state("ac", at(70)) is ScopeState.COOLDOWN
    assert wd.pause_reason("ac", at(70)) == REASON_COOLDOWN
    assert wd.state("ac", at(70 + COOLDOWN)) is ScopeState.NORMAL


def test_a_new_dropout_before_the_input_was_stable_runs_on_the_same_clock() -> None:
    """Review of PR 8-A, F2: a short return of the value does not buy a new grace period."""
    wd = Watchdog(SETTINGS)
    assert check(wd, 0, ok=False) == []
    assert check(wd, 50, ok=False) == []
    assert check(wd, 55) == []
    assert check(wd, 58, ok=False) == []  # still inside the 60 s that began at 0
    assert wd.grace_since("ac") == at(0)
    assert check(wd, 60, ok=False) == ["unavailable"]
    assert wd.state("ac", at(60)) is ScopeState.SAFE


def test_a_dropout_right_after_a_long_one_trips_at_once() -> None:
    wd = Watchdog(SETTINGS)
    assert check(wd, 0, ok=False) == []
    assert check(wd, 55, ok=False) == []
    assert check(wd, 58) == []
    assert check(wd, 100) == []  # back for 42 s: not stable yet
    assert check(wd, 105, ok=False) == ["unavailable"]  # 105 s after the first dropout


def test_a_dropout_after_a_stable_period_gets_a_new_grace_period() -> None:
    wd = Watchdog(SETTINGS)
    assert check(wd, 0, ok=False) == []
    assert check(wd, 10) == []
    assert check(wd, 40) == []
    assert check(wd, 10 + GRACE) == []  # back for 60 s: the clock is dropped
    assert wd.grace_since("ac") is None
    assert check(wd, 75, ok=False) == []
    assert wd.grace_since("ac") == at(75)
    assert check(wd, 75 + GRACE - 1, ok=False) == []
    assert check(wd, 75 + GRACE, ok=False) == ["unavailable"]


def test_a_flapping_input_trips_one_grace_period_after_its_first_dropout() -> None:
    """Gone for 5 s, back for 5 s, for ever: bridged for 60 s in total, not for ever."""
    wd = Watchdog(SETTINGS)
    seconds = 0
    while seconds < GRACE:
        missing = (seconds // 5) % 2 == 0
        assert check(wd, seconds, ok=not missing) == []
        assert wd.grace_reason("ac") is not None  # no increase at any time in between
        seconds += 5
    assert check(wd, GRACE, ok=False) == ["unavailable"]
    assert wd.state("ac", at(GRACE)) is ScopeState.SAFE


def test_a_missing_control_entity_is_bridged_and_names_the_device() -> None:
    wd = Watchdog(SETTINGS)
    for state in (None, GONE):
        wd.forget("ac")
        t = at(0)
        assert wd.check_device(t, "ac", power(t), state) == ()
        assert wd.grace_reason("ac") == sensor_grace_reason("ac")
        t = at(GRACE)
        assert kinds(wd.check_device(t, "ac", power(t), state)) == ["unavailable"]


def test_invalid_and_stale_inputs_trip_at_once() -> None:
    for quality in (Quality.INVALID, Quality.STALE):
        wd = Watchdog(SETTINGS)
        t = at(0)
        faults = wd.check_device(t, "ac", power(t, quality=quality), ON)
        assert kinds(faults) == [quality.value]
        assert wd.state("ac", t) is ScopeState.SAFE
        assert wd.grace_reason("ac") is None
    wd = Watchdog(SETTINGS)
    assert kinds(wd.check_device(at(0), "ac", {}, DeviceState(quality=Quality.INVALID))) == [
        "invalid"
    ]


def test_an_invalid_input_ends_a_running_grace_period() -> None:
    """``unavailable`` together with another fault kind is not bridged."""
    wd = Watchdog(SETTINGS)
    assert check(wd, 0, ok=False) == []
    t = at(5)
    faults = wd.check_device(t, "ac", power(t, ok=False), DeviceState(quality=Quality.INVALID))
    assert kinds(faults) == ["unavailable", "invalid"]
    assert wd.state("ac", t) is ScopeState.SAFE
    assert wd.grace_reason("ac") is None


def test_no_grace_period_during_the_cool_down() -> None:
    """A flapping sensor cannot shorten the cool-down: any fault during it is a trip."""
    wd = Watchdog(SETTINGS)
    check(wd, 0, ok=False)
    assert check(wd, 60, ok=False) == ["unavailable"]
    assert check(wd, 65) == []
    assert wd.state("ac", at(65)) is ScopeState.COOLDOWN
    assert check(wd, 70, ok=False) == ["unavailable"]  # at once
    assert wd.state("ac", at(70)) is ScopeState.SAFE
    assert check(wd, 75) == []
    assert wd.state("ac", at(75 + COOLDOWN - 1)) is ScopeState.COOLDOWN  # counted from 75
    assert wd.state("ac", at(75 + COOLDOWN)) is ScopeState.NORMAL


def test_a_grace_period_of_zero_trips_at_once() -> None:
    wd = Watchdog(SETTINGS.model_copy(update={"device_grace_s": 0.0}))
    assert check(wd, 0, ok=False) == ["unavailable"]
    assert wd.grace_reason("ac") is None


def test_forget_and_a_restored_connection_drop_the_clock() -> None:
    wd = Watchdog(SETTINGS)
    check(wd, 0, ok=False)
    wd.forget("ac")
    assert wd.grace_since("ac") is None
    check(wd, 5, ok=False)
    wd.connection_lost(at(10))
    wd.connection_restored(at(20))
    assert wd.grace_since("ac") is None


def test_the_grace_period_is_per_device() -> None:
    wd = Watchdog(SETTINGS)
    check(wd, 0, ok=False)
    t = at(0)
    assert wd.check_device(t, "pool", {"sensor.pool": Sample(700.0, Unit.W, t)}, ON) == ()
    assert wd.grace_reason("pool") is None
    assert wd.grace_reason("ac") is not None


def test_site_signals_have_no_grace_period() -> None:
    wd = Watchdog(SETTINGS)
    assert kinds(wd.check_site(T0, site(), samples(T0, grid=None))) == ["unavailable"]
    assert wd.state(SITE_SCOPE, T0) is ScopeState.SAFE
    assert wd.is_paused("ac", T0)


@settings(max_examples=200, deadline=None)
@given(
    st.lists(st.tuples(st.integers(1, 40), st.booleans()), min_size=1, max_size=40),
    st.sampled_from([0.0, 10.0, 60.0, 300.0]),
)
def test_grace_never_outlasts_its_limit_and_always_blocks_increases(
    steps: list[tuple[int, bool]], grace: float
) -> None:
    """For any sequence of checks: a device whose input is missing is either tripped or
    reported as bridged (so the gate refuses increases); the bridge is bounded however the
    input comes and goes - a missing check ``device_grace_s`` or longer after the first dropout
    of an episode trips, and an episode only ends once the input has been back for
    ``device_grace_s`` without a gap or the device has tripped; the device stays reported as
    bridged for the whole episode; and a device that was not ``NORMAL`` before a missing check
    is ``SAFE`` after it.
    """
    wd = Watchdog(SETTINGS.model_copy(update={"device_grace_s": grace}))
    seconds = 0
    episode: int | None = None  # the first dropout of the running episode
    back_since: int | None = None  # since when the input is back without a gap
    for dt, missing in steps:
        seconds += dt
        t = at(seconds)
        before = wd.state("ac", t)
        faults = wd.check_device(t, "ac", power(t, ok=not missing), ON)
        after = wd.state("ac", t)
        if not missing:
            assert faults == ()
            assert after is not ScopeState.SAFE
            if episode is not None:
                back_since = seconds if back_since is None else back_since
                if seconds - back_since >= grace:
                    episode = back_since = None
            assert (wd.grace_reason("ac") is not None) == (episode is not None)
            continue
        back_since = None
        if episode is None and before is ScopeState.NORMAL and grace > 0:
            episode = seconds
        if after is ScopeState.NORMAL:
            assert faults == ()
            assert wd.grace_reason("ac") is not None
            assert before is ScopeState.NORMAL
            assert episode is not None
            assert seconds - episode < grace
        else:
            assert after is ScopeState.SAFE
            assert kinds(faults) == ["unavailable"]
            assert wd.grace_reason("ac") is None
            assert episode is None or seconds - episode >= grace
            episode = None
        if before is not ScopeState.NORMAL:
            assert after is ScopeState.SAFE


# --- start-up grace -------------------------------------------------------------------------


def test_the_start_up_pauses_everything_and_waives_unavailable() -> None:
    wd = Watchdog(SETTINGS)
    wd.begin_startup(T0)
    assert wd.startup_active(T0)
    assert wd.is_paused("ac", T0)
    assert wd.site_paused(T0)
    assert wd.pause_reason("ac", T0) == REASON_HA_STARTING
    t = at(10)
    assert wd.check_site(t, site(), samples(t, grid=None, quality=Quality.UNAVAILABLE)) == ()
    assert wd.check_site(t, site(), {}) == ()  # no entity at all yet
    assert wd.state(SITE_SCOPE, t) is ScopeState.NORMAL
    assert wd.check_device(t, "ac", power(t, ok=False), GONE) == ()
    assert wd.state("ac", t) is ScopeState.NORMAL
    assert wd.grace_since("ac") is None  # the device grace does not run during the start-up
    assert wd.pause_reason("ac", t) == REASON_HA_STARTING


def test_other_fault_kinds_trip_during_the_start_up() -> None:
    wd = Watchdog(SETTINGS)
    wd.begin_startup(T0)
    faults = wd.check_site(T0, site(), samples(T0, pv_unit=Unit.KWH))
    assert kinds(faults) == ["invalid"]
    assert wd.state(SITE_SCOPE, T0) is ScopeState.SAFE
    reason = wd.pause_reason("ac", T0)
    assert reason is not None
    assert reason.key == "safety.watchdog_invalid"  # a real fault is named, not the start-up
    faults = wd.check_device(T0, "pool", power(T0, quality=Quality.INVALID), ON)
    assert kinds(faults) == ["invalid"]


def test_running_ends_the_start_up_without_a_cool_down_when_nothing_was_missing() -> None:
    """SunCore restarted beside a running Home Assistant: every input was there throughout."""
    wd = Watchdog(SETTINGS)
    wd.begin_startup(T0)
    assert wd.check_site(T0, site(), samples(T0)) == ()
    assert check(wd, 0) == []
    wd.end_startup(at(1))
    assert not wd.startup_active(at(1))
    assert not wd.is_paused("ac", at(1))
    assert wd.pause_reason("ac", at(1)) is None
    wd.end_startup(at(2))  # idempotent


def test_a_waived_site_fault_on_the_first_connect_gets_the_cool_down() -> None:
    """Review of PR 8-A, F3: site sensors that were unavailable until just before "running"
    have ``safe_state_cooldown_s`` of plausible data behind them before anything is written."""
    wd = Watchdog(SETTINGS)
    wd.begin_startup(T0)
    t = at(20)
    assert wd.check_site(t, site(), samples(t, grid=None)) == ()
    assert check(wd, 20) == []  # the device's own input is there
    t = at(29)
    assert wd.check_site(t, site(), samples(t)) == ()  # back just before "running"
    wd.end_startup(at(30))
    assert wd.state(SITE_SCOPE, at(30)) is ScopeState.COOLDOWN
    assert wd.pause_reason("ac", at(30)) == REASON_RECONNECT_COOLDOWN
    assert wd.is_paused("ac", at(30 + COOLDOWN - 1))
    assert not wd.is_paused("ac", at(30 + COOLDOWN))
    assert wd.pause_reason("ac", at(30 + COOLDOWN)) is None


def test_a_waived_device_fault_gets_the_cool_down_and_other_devices_do_not() -> None:
    wd = Watchdog(SETTINGS)
    wd.begin_startup(T0)
    assert check(wd, 10, ok=False) == []
    t = at(10)
    assert wd.check_device(t, "pool", {"sensor.pool": Sample(700.0, Unit.W, t)}, ON) == ()
    assert check(wd, 20) == []
    wd.end_startup(at(30))
    assert wd.state("ac", at(30)) is ScopeState.COOLDOWN
    assert wd.pause_reason("ac", at(30)) == REASON_RECONNECT_COOLDOWN
    assert not wd.is_paused("pool", at(30))
    assert wd.state("ac", at(30 + COOLDOWN)) is ScopeState.NORMAL


def test_a_new_start_up_forgets_what_the_last_one_waived() -> None:
    wd = Watchdog(SETTINGS)
    wd.begin_startup(T0)
    assert check(wd, 10, ok=False) == []
    wd.connection_lost(at(20))
    wd.connection_restored(at(30))
    assert check(wd, 40) == []
    wd.end_startup(at(50))
    assert wd.state("ac", at(50)) is ScopeState.NORMAL  # only the site cools down
    assert wd.pause_reason("ac", at(50)) == REASON_RECONNECT_COOLDOWN
    wd.forget(SITE_SCOPE)
    assert wd.pause_reason("ac", at(50)) is None


def test_the_start_up_ends_at_its_time_limit_and_the_checks_are_strict_again() -> None:
    wd = Watchdog(SETTINGS)
    wd.begin_startup(T0)
    t = at(STARTUP - 1)
    assert wd.check_site(t, site(), samples(t, grid=None)) == ()
    assert wd.is_paused("ac", t)
    t = at(STARTUP)
    assert not wd.startup_active(t)
    assert kinds(wd.check_site(t, site(), samples(t, grid=None))) == ["unavailable"]
    assert wd.state(SITE_SCOPE, t) is ScopeState.SAFE


def test_an_entity_that_arrives_after_the_start_up_is_bridged_in_its_cool_down() -> None:
    """A cloud integration delivers its entities a little after Home Assistant is running. The
    device was waived, so it is in the reconnect cool-down: the device grace bridges the rest
    of the wait there, the device stays paused and the cool-down counts from the last gap."""
    wd = Watchdog(SETTINGS)
    wd.begin_startup(T0)
    assert check(wd, 30, ok=False) == []
    wd.end_startup(at(40))
    assert wd.state("ac", at(40)) is ScopeState.COOLDOWN
    for seconds in (45, 50, 55, 60):
        assert check(wd, seconds, ok=False) == []
        assert wd.state("ac", at(seconds)) is ScopeState.COOLDOWN
        assert wd.is_paused("ac", at(seconds))
        assert wd.pause_reason("ac", at(seconds)) == REASON_RECONNECT_COOLDOWN
    assert wd.grace_since("ac") == at(45)
    assert check(wd, 65) == []
    # counted from the last missing value (60 s), not from the end of the start-up (40 s)
    assert wd.state("ac", at(40 + COOLDOWN)) is ScopeState.COOLDOWN
    assert wd.state("ac", at(60 + COOLDOWN - 1)) is ScopeState.COOLDOWN
    assert wd.pause_reason("ac", at(60 + COOLDOWN - 1)) == REASON_RECONNECT_COOLDOWN
    assert wd.state("ac", at(60 + COOLDOWN)) is ScopeState.NORMAL


def test_an_entity_that_stays_away_after_the_start_up_trips_after_the_grace_period() -> None:
    wd = Watchdog(SETTINGS)
    wd.begin_startup(T0)
    assert check(wd, 30, ok=False) == []
    wd.end_startup(at(40))
    assert check(wd, 45, ok=False) == []
    assert check(wd, 45 + GRACE - 1, ok=False) == []
    assert check(wd, 45 + GRACE, ok=False) == ["unavailable"]
    assert wd.grace_since("ac") is None
    reason = wd.pause_reason("ac", at(45 + GRACE))
    assert reason is not None
    assert reason.key == "safety.watchdog_unavailable"
    back = 45 + GRACE + 5
    assert check(wd, back) == []
    assert wd.pause_reason("ac", at(back)) == REASON_COOLDOWN
    # a plausibility cool-down is never bridged
    assert check(wd, back + 5, ok=False) == ["unavailable"]
    assert check(wd, back + 10) == []
    assert wd.state("ac", at(back + 10 + COOLDOWN - 1)) is ScopeState.COOLDOWN
    assert wd.state("ac", at(back + 10 + COOLDOWN)) is ScopeState.NORMAL


def test_a_late_entity_that_flaps_gets_one_grace_period_and_never_shortens_the_cool_down() -> None:
    wd = Watchdog(SETTINGS)
    wd.begin_startup(T0)
    assert check(wd, 30, ok=False) == []
    wd.end_startup(at(40))
    seconds = 45.0
    tripped_at = None
    while seconds < 200:
        ok = int(seconds) % 20 == 0  # back for one check in four
        if check(wd, seconds, ok=ok):
            tripped_at = seconds
            break
        assert wd.is_paused("ac", at(seconds))  # never NORMAL in between
        seconds += 5
    assert tripped_at == 45 + GRACE  # one period from the first gap after the start-up


def test_only_unavailable_is_bridged_in_the_start_up_cool_down() -> None:
    wd = Watchdog(SETTINGS)
    wd.begin_startup(T0)
    assert check(wd, 30, ok=False) == []
    wd.end_startup(at(40))
    t = at(45)
    assert kinds(wd.check_device(t, "ac", power(t, quality=Quality.INVALID), ON)) == ["invalid"]
    assert wd.state("ac", t) is ScopeState.SAFE


def test_a_cool_down_after_a_trip_before_the_restart_is_not_bridged() -> None:
    """The device tripped for real before Home Assistant restarted: the start-up restarts that
    cool-down but does not turn it into one that bridges."""
    wd = Watchdog(SETTINGS)
    check(wd, 0, ok=False)
    assert check(wd, 60, ok=False) == ["unavailable"]
    assert check(wd, 65) == []
    wd.connection_lost(at(70))
    wd.connection_restored(at(100))
    assert check(wd, 105, ok=False) == []  # waived
    wd.end_startup(at(120))
    assert check(wd, 125, ok=False) == ["unavailable"]


def test_a_device_that_drops_out_after_the_start_up_gets_its_grace_period() -> None:
    wd = Watchdog(SETTINGS)
    wd.begin_startup(T0)
    assert check(wd, 30) == []
    wd.end_startup(at(40))
    assert check(wd, 45, ok=False) == []
    assert wd.grace_since("ac") == at(45)
    assert check(wd, 45 + GRACE - 1, ok=False) == []
    assert check(wd, 45 + GRACE, ok=False) == ["unavailable"]


def test_the_time_limit_noticed_late_never_moves_a_cool_down_backwards() -> None:
    """Review of PR 8-A, F5: the start-up is ended lazily at its limit. A cool-down that began
    after the limit (a scope fed by ``report``, which does not look at the start-up) keeps its
    own, later start."""
    wd = Watchdog(SETTINGS)
    wd.begin_startup(T0)
    wd.trip("battery", REASON_COOLDOWN, at(100))
    late = at(STARTUP + 50)
    assert wd.report("battery", (), late) == ()  # faults clear 50 s after the limit
    assert not wd.startup_active(late)  # ...and only now is the start-up ended, at its limit
    assert wd.state("battery", at(STARTUP + 50 + COOLDOWN - 1)) is ScopeState.COOLDOWN
    assert wd.state("battery", at(STARTUP + 50 + COOLDOWN)) is ScopeState.NORMAL


def test_a_start_up_grace_of_zero_starts_none() -> None:
    wd = Watchdog(SETTINGS.model_copy(update={"startup_grace_s": 0.0}))
    wd.begin_startup(T0)
    assert not wd.startup_active(T0)
    assert not wd.is_paused("ac", T0)
    wd.connection_lost(T0)
    wd.connection_restored(at(60))
    assert not wd.startup_active(at(60))
    assert wd.pause_reason("ac", at(60)) == REASON_RECONNECT_COOLDOWN
    assert wd.is_paused("ac", at(60 + COOLDOWN - 1))
    assert not wd.is_paused("ac", at(60 + COOLDOWN))


# --- reconnect: start-up grace and cool-down together --------------------------------------


def test_a_restart_shows_connection_lost_then_starting_then_the_reconnect_cool_down() -> None:
    wd = Watchdog(SETTINGS)
    wd.check_site(T0, site(), samples(T0))
    wd.connection_lost(at(10))
    assert wd.pause_reason("ac", at(10)) == REASON_CONNECTION_LOST
    wd.connection_restored(at(70))
    assert wd.state(SITE_SCOPE, at(70)) is ScopeState.COOLDOWN
    assert wd.pause_reason("ac", at(70)) == REASON_HA_STARTING
    # entities are still unavailable while the integrations load: not a fault
    t = at(80)
    assert wd.check_site(t, site(), samples(t, quality=Quality.UNAVAILABLE)) == ()
    assert wd.check_device(t, "ac", power(t, ok=False), GONE) == ()
    assert wd.pause_reason("ac", t) == REASON_HA_STARTING
    wd.end_startup(at(110))
    t = at(111)
    assert wd.check_site(t, site(), samples(t)) == ()
    assert check(wd, 111) == []
    assert wd.pause_reason("ac", t) == REASON_RECONNECT_COOLDOWN
    assert wd.state("ac", t) is ScopeState.COOLDOWN  # its own inputs were away as well
    # the cool-down counts from the end of the start-up, not from the reconnect
    assert wd.is_paused("ac", at(110 + COOLDOWN - 1))
    assert not wd.is_paused("ac", at(110 + COOLDOWN))
    assert wd.pause_reason("ac", at(110 + COOLDOWN)) is None


def test_no_cool_down_completes_during_the_start_up() -> None:
    """The start-up limit (180 s) is longer than the cool-down (120 s): without the freeze the
    site would be ``NORMAL`` before Home Assistant is up."""
    wd = Watchdog(SETTINGS)
    wd.connection_lost(T0)
    wd.connection_restored(at(10))
    t = at(10 + COOLDOWN + 30)
    assert wd.startup_active(t)
    assert wd.state(SITE_SCOPE, t) is ScopeState.COOLDOWN
    # the time limit ends the start-up at 190 s; the cool-down runs from there
    end = 10 + STARTUP
    assert wd.pause_reason("ac", at(end)) == REASON_RECONNECT_COOLDOWN
    assert wd.is_paused("ac", at(end + COOLDOWN - 1))
    assert not wd.is_paused("ac", at(end + COOLDOWN))


def test_a_fault_after_the_reconnect_is_a_watchdog_cool_down_again() -> None:
    wd = Watchdog(SETTINGS)
    wd.connection_lost(T0)
    wd.connection_restored(at(10))
    wd.end_startup(at(11))
    t = at(20)
    assert kinds(wd.check_site(t, site(), samples(t, grid=None))) == ["unavailable"]
    reason = wd.pause_reason("ac", t)
    assert reason is not None
    assert reason.key == "safety.watchdog_unavailable"
    t = at(30)
    assert wd.check_site(t, site(), samples(t)) == ()
    assert wd.pause_reason("ac", t) == REASON_COOLDOWN


def test_a_device_cool_down_is_not_renamed_by_a_reconnect() -> None:
    """Only a cool-down whose cause was the connection alone gets the reconnect reason."""
    wd = Watchdog(SETTINGS.model_copy(update={"startup_grace_s": 0.0}))
    check(wd, 0, ok=False)
    assert check(wd, 60, ok=False) == ["unavailable"]
    assert check(wd, 65) == []
    wd.connection_lost(at(70))
    wd.connection_restored(at(80))
    # site: reconnect cool-down (named first); afterwards the device's own cool-down remains
    assert wd.pause_reason("ac", at(80)) == REASON_RECONNECT_COOLDOWN
    wd.forget(SITE_SCOPE)
    assert wd.pause_reason("ac", at(80)) == REASON_COOLDOWN


@settings(max_examples=200, deadline=None)
@given(
    st.lists(
        st.tuples(
            st.integers(1, 60), st.sampled_from(["ok", "missing", "lost", "restored", "run"])
        ),
        min_size=1,
        max_size=40,
    )
)
@example([(60, "ok")] * 16 + [(60, "missing")])  # 16 min of constant PV (review R3-1)
@example(  # a PV value that repeats after 16 min looked frozen as well (confirmation pass, N1)
    [(3, "missing")] + [(60, "lost")] * 15 + [(60, "restored"), (60, "run"), (2, "missing")]
)
def test_nothing_is_normal_while_disconnected_or_starting(steps: list[tuple[int, str]]) -> None:
    """For any order of losses, restores, "running" reports and checks: a device is paused
    whenever the connection is down or the start-up grace runs, the start-up never lasts longer
    than ``startup_grace_s``, and a site fault outside the start-up always means ``SAFE``."""
    wd = Watchdog(SETTINGS)
    seconds = 0
    connected = True
    started_at: int | None = None
    for dt, op in steps:
        seconds += dt
        t = at(seconds)
        if op == "lost":
            wd.connection_lost(t)
            connected, started_at = False, None
        elif op == "restored" and not connected:
            wd.connection_restored(t)
            connected, started_at = True, seconds
        elif op == "run":
            wd.end_startup(t)
            started_at = None
        elif connected and op in ("ok", "missing"):
            starting = wd.startup_active(t)
            # the PV value never repeats, or a long walk would trip the frozen-PV check instead
            faults = wd.check_site(
                t,
                site(),
                samples(t, grid=None if op == "missing" else -500.0, pv=3000.0 + seconds),
            )
            if op == "missing" and not starting:
                assert kinds(faults) == ["unavailable"]
                assert wd.state(SITE_SCOPE, t) is ScopeState.SAFE
        if started_at is not None and seconds - started_at >= STARTUP:
            started_at = None
        assert wd.startup_active(t) == (started_at is not None)
        if not connected or started_at is not None:
            assert wd.is_paused("ac", t)
            assert wd.site_paused(t)
            assert wd.pause_reason("ac", t) is not None

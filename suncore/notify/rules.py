# SPDX-License-Identifier: Apache-2.0
"""Which situations become notifications (plan WP5, category table).

The engine is pure: it gets an :class:`Observation` (a snapshot the application builds from the
control state, the planner status, the MQTT status, the grid state and the prices) and returns
the :class:`NotifyEvent` s that appeared since the last observation, plus the dedupe keys of
persistent notifications whose cause is gone. The first observation of a device, of the
emergency stop and of the grid flags only sets the baseline, so a restart does not announce what
was already true. Texts are catalogue keys; no free text here.

Watchdog pauses (Phase 8, PR 8-B): a pause is announced only after it has lasted
:data:`PAUSE_HOLD_S`, and devices paused for the same kind of fault share one message. A pause
that Home Assistant's own restart explains (connection lost, start-up, the cool-down after it)
is not a watchdog pause and is never announced; while it lasts a device's watchdog state cannot
be read, so a pause that was already running keeps its clock.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Final

from suncore.core.decisions import Reason
from suncore.notify.model import Category, NotifyEvent, ProposalRef
from suncore.notify.signals import CHEAP_WINDOW_END, SiteSignal

FAILED_WRITES: Final = 3
"""Failed writes in a row on one device before an error is announced (plan WP5)."""
PAUSE_HOLD_S: Final = 300.0
"""A watchdog pause must last this long before the user is told: a dropout that repairs itself
within minutes is visible in the panel and not worth a message."""
PAUSE_KIND_PREFIX: Final = "safety.watchdog_"
"""A watchdog pause reason is ``safety.watchdog_<kind>``; the kind selects the message text."""
PAUSE_KIND_COOLDOWN: Final = "cooldown"
"""The kind of the cool-down after a fault: it does not say what the fault was."""
PAUSE_KIND_OTHER: Final = "other"
PLANNER_FAILED_S: Final = 3600.0
PRICES_MISSING_S: Final = 6 * 3600.0
"""A dynamic tariff whose source was quiet for an hour or two usually recovers by itself."""
STOP_REMINDER_S: Final = 24 * 3600.0
"""An emergency stop that is still active after a day was probably forgotten (Phase 8, 1.5)."""
MQTT_LOST_S: Final = 900.0
SUMMARY_HOUR: Final = 20
FLAG_END_STABLE_S: Final = 120.0
"""An island or section 14a flag must stay off this long before the "ended" message: a flickering
signal then gives one start and one end instead of a message per edge."""
EV_RISK_HOLD_S: Final = 600.0
"""The planner must report a missed EV target for this long before the user is told (one
cloudy forecast revision is not a warning)."""
WINDOW_MIN_SLOTS: Final = 4
"""A cheap window lasts at least 1 h (four 15-minute slots)."""
WINDOW_HORIZON: Final = timedelta(hours=24)
SLOT: Final = timedelta(minutes=15)


@dataclass(frozen=True, slots=True)
class ProposalObs:
    intent_id: str
    device_name: str
    expires_at: datetime


@dataclass(frozen=True, slots=True)
class DeviceObs:
    device_id: str
    name: str
    last_kind: str | None
    """``DecisionKind`` value of the device's newest decision."""
    last_ts: datetime | None
    tripped: bool | None
    """The control is paused by a watchdog trip (reason ``safety.watchdog_*``). ``None`` = it
    cannot be told right now (Home Assistant is away or starting)."""
    cause: Reason | None = None
    """The pause reason while ``tripped``; its ``entity_id`` argument names the input."""


@dataclass(frozen=True, slots=True)
class EvTargetObs:
    """An EV charge target of a charger in mode ``target`` and what the planner says about it."""

    device_id: str
    name: str
    by: datetime
    """The target's deadline."""
    shortfall: bool
    """The newest plan (made after the target was set) cannot deliver the target by ``by``."""
    need_kwh: float | None = None
    planned_kwh: float | None = None


@dataclass(frozen=True, slots=True)
class Observation:
    now: datetime
    """Timezone-aware, in the site's local zone (the summary hour and window labels use it)."""
    emergency_stop: bool
    global_mode: str
    emergency_stop_s: float | None = None
    """How long the stop has been active (``None`` = not active, or unknown)."""
    devices: Sequence[DeviceObs] = ()
    proposals: Sequence[ProposalObs] = ()
    planner_failing_s: float | None = None
    """How long the planner has produced no plan (``None`` = it is fine or not running)."""
    prices_missing_s: float | None = None
    """How long the tariff has had no price for the present (``None`` = it has, or no tariff)."""
    mqtt_enabled: bool = False
    mqtt_connected: bool = False
    island: bool | None = None
    """``None`` = no source (the grid section of PR 6-F supplies it)."""
    para14a: bool | None = None
    prices: Sequence[tuple[datetime, float | None]] = ()
    """Import price per 15-minute slot start (``None`` = unknown)."""
    ev_targets: Sequence[EvTargetObs] = ()
    """Open EV targets (mode ``target``, deadline in the future)."""


@dataclass(frozen=True, slots=True)
class Evaluation:
    events: tuple[NotifyEvent, ...] = ()
    resolved: tuple[str, ...] = ()
    """Dedupe keys of persistent notifications that can be dismissed."""
    signals: tuple[SiteSignal, ...] = ()
    """Event types without a push message of their own (the end of a cheap window); the others
    are derived from ``events`` by :func:`~suncore.notify.signals.signal_for`."""


def _event(
    category: Category,
    key: str,
    text_key: str,
    now: datetime,
    *,
    persist: bool | None = None,
    **args: str | int | float,
) -> NotifyEvent:
    return NotifyEvent(category, key, Reason(key=text_key, args=args), now, persist=persist)


def cheap_window(
    prices: Sequence[tuple[datetime, float | None]], now: datetime
) -> tuple[datetime, datetime, float] | None:
    """The cheapest contiguous block of at least 1 h below the 25th percentile of the next 24 h.

    Returns ``(start, end, mean_price)`` or ``None``. Slots without a price break a block.
    """
    horizon = now + WINDOW_HORIZON
    slots = sorted(
        (start, price)
        for start, price in prices
        if price is not None and now - SLOT < start < horizon
    )
    if len(slots) < WINDOW_MIN_SLOTS:
        return None
    ordered = sorted(price for _, price in slots)
    threshold = ordered[int(0.25 * (len(ordered) - 1))]
    blocks: list[list[tuple[datetime, float]]] = []
    run: list[tuple[datetime, float]] = []
    for start, price in slots:
        if price >= threshold:  # strictly below the percentile
            run = []
            continue
        if not run or start - run[-1][0] != SLOT:
            run = []
            blocks.append(run)
        run.append((start, price))
    long_blocks = [b for b in blocks if len(b) >= WINDOW_MIN_SLOTS]
    if not long_blocks:
        return None
    best = min(long_blocks, key=lambda b: sum(p for _, p in b) / len(b))
    return best[0][0], best[-1][0] + SLOT, sum(p for _, p in best) / len(best)


def _fault_of(cause: Reason | None) -> tuple[str | None, str | None]:
    """``(fault kind, entity id)`` of a watchdog pause reason; ``(None, None)`` while the reason
    does not name a fault (the cool-down, or no reason at all)."""
    if cause is None or not cause.key.startswith(PAUSE_KIND_PREFIX):
        return None, None
    kind = cause.key.removeprefix(PAUSE_KIND_PREFIX)
    if kind == PAUSE_KIND_COOLDOWN:
        return None, None
    entity = cause.args.get("entity_id")
    return kind, entity if isinstance(entity, str) else None


@dataclass(slots=True)
class _Pause:
    """A running watchdog pause of one device."""

    name: str
    since: datetime
    kind: str | None = None
    """Fault kind of the first reason that named one (the cool-down names none)."""
    entity_id: str | None = None
    announced: bool = False
    key: str | None = None
    """Dedupe key of the message that announced it (``None`` = baseline, never announced)."""


@dataclass(slots=True)
class _Acc:
    events: list[NotifyEvent] = field(default_factory=list)
    resolved: list[str] = field(default_factory=list)
    signals: list[SiteSignal] = field(default_factory=list)


class RuleEngine:
    """Stateful transition detector; one instance per running service."""

    def __init__(self) -> None:
        self._seen_proposals: set[str] = set()
        self._failures: dict[str, int] = {}
        self._last_ts: dict[str, datetime | None] = {}
        self._pauses: dict[str, _Pause] | None = None
        """Running watchdog pauses by device id (``None`` until the first observation)."""
        self._emergency: bool | None = None
        self._flags: dict[str, bool | None] = {"island": None, "para14a": None}
        """Announced state per flag: ``True`` from the start message until the end message."""
        self._flag_counts: dict[str, int] = {"island": 0, "para14a": 0}
        self._flag_off_since: dict[str, datetime | None] = {"island": None, "para14a": None}
        self._ev_risk_since: dict[str, datetime] = {}
        self._ev_announced: set[str] = set()
        self._mqtt_lost_since: datetime | None = None
        self._active: set[str] = set()
        """Persistent error keys currently raised (planner, MQTT): only these get resolved."""
        self._announced_windows: set[str] = set()
        self._open_window: tuple[datetime, SiteSignal] | None = None
        """End and end signal of the cheap window announced last, until it is over."""
        self._summary_day: str | None = None
        self._switched: dict[str, int] = {}
        self._stops = 0

    def evaluate(self, obs: Observation) -> Evaluation:
        acc = _Acc()
        self._proposals(obs, acc)
        self._devices(obs, acc)
        self._safety(obs, acc)
        self._errors(obs, acc)
        self._ev_targets(obs, acc)
        self._cheap(obs, acc)
        self._summary(obs, acc)
        return Evaluation(tuple(acc.events), tuple(acc.resolved), tuple(acc.signals))

    # --- proposals --------------------------------------------------------------------

    def _proposals(self, obs: Observation, acc: _Acc) -> None:
        self._seen_proposals &= {p.intent_id for p in obs.proposals}
        for proposal in obs.proposals:
            if proposal.intent_id in self._seen_proposals:
                continue
            self._seen_proposals.add(proposal.intent_id)
            minutes = max(1, int((proposal.expires_at - obs.now).total_seconds() // 60))
            acc.events.append(
                NotifyEvent(
                    Category.PROPOSAL,
                    f"proposal:{proposal.intent_id}",
                    Reason(
                        key="notify.proposal.offer",
                        args={"device": proposal.device_name, "minutes": minutes},
                    ),
                    obs.now,
                    proposal=ProposalRef(proposal.intent_id, proposal.expires_at),
                )
            )

    # --- devices: failed writes, trips ------------------------------------------------------

    def _devices(self, obs: Observation, acc: _Acc) -> None:
        baseline = self._pauses is None
        pauses: dict[str, _Pause] = {} if self._pauses is None else self._pauses
        seen: set[str] = set()
        shown: set[str] = set()
        ended: list[_Pause] = []
        for device in obs.devices:
            did = device.device_id
            seen.add(did)
            known = did in self._last_ts
            previous = self._last_ts.get(did)
            self._last_ts[did] = device.last_ts
            if known and device.last_ts is not None and device.last_ts != previous:
                self._decision(device, obs, acc)
            if device.tripped is None:  # unknown: a running pause keeps its clock
                continue
            if not device.tripped:
                if did in pauses:
                    ended.append(pauses.pop(did))
                continue
            pause = pauses.get(did)
            if pause is None:
                # What is already paused at the first observation is the baseline.
                pause = pauses[did] = _Pause(device.name, obs.now, announced=baseline)
            pause.name = device.name
            shown.add(did)
            if pause.kind is None:
                pause.kind, pause.entity_id = _fault_of(device.cause)
        ended.extend(pauses.pop(did) for did in set(pauses) - seen)
        self._pauses = pauses
        live = {p.key for p in pauses.values()}
        for key in dict.fromkeys(p.key for p in ended):  # one entry per message, in order
            if key is not None and key not in live:
                acc.resolved.append(key)
        self._announce_pauses({did: pauses[did] for did in shown}, obs, acc)

    def _announce_pauses(self, shown: dict[str, _Pause], obs: Observation, acc: _Acc) -> None:
        """One message per fault kind once its oldest pause has lasted :data:`PAUSE_HOLD_S`; the
        younger pauses of the same kind join it (one cause, one message). ``shown`` are the
        pauses this observation confirms: one that Home Assistant's restart hides waits."""
        pending = {did: p for did, p in shown.items() if not p.announced}
        due = {
            p.kind for p in pending.values() if (obs.now - p.since).total_seconds() >= PAUSE_HOLD_S
        }
        for kind in sorted(due, key=lambda k: k or ""):
            members = sorted(
                ((did, p) for did, p in pending.items() if p.kind == kind),
                key=lambda m: (m[1].since, m[0]),
            )
            key = "paused:" + ",".join(sorted(did for did, _ in members))
            for _, pause in members:
                pause.announced = True
                pause.key = key
            oldest = members[0][1].since
            args: dict[str, str | int | float] = {
                "count": len(members),
                "devices": ", ".join(p.name for _, p in members),
                "kind": kind or PAUSE_KIND_OTHER,
                "minutes": int((obs.now - oldest).total_seconds() // 60),
            }
            entities = {p.entity_id for _, p in members}
            entity = next(iter(entities)) if len(entities) == 1 else None
            text = "notify.error.paused"
            if entity is not None:  # every device waits for the same input
                text = "notify.error.paused_by_input"
                args["entity_id"] = entity
            acc.events.append(
                NotifyEvent(Category.ERROR, key, Reason(key=text, args=args), obs.now)
            )

    def _decision(self, device: DeviceObs, obs: Observation, acc: _Acc) -> None:
        did = device.device_id
        count = self._failures.get(did, 0)
        if device.last_kind == "failed":
            count += 1
            if count >= FAILED_WRITES:
                acc.events.append(
                    _event(
                        Category.ERROR,
                        f"write_failed:{did}",
                        "notify.error.write_failed",
                        obs.now,
                        device=device.name,
                        count=count,
                    )
                )
        else:
            if count >= FAILED_WRITES:
                acc.resolved.append(f"write_failed:{did}")
            count = 0
            if device.last_kind == "accepted":
                day = obs.now.date().isoformat()
                self._switched = {day: self._switched.get(day, 0) + 1}
        self._failures[did] = count

    # --- safety: emergency stop, island, section 14a ----------------------------------------

    def _safety(self, obs: Observation, acc: _Acc) -> None:
        if self._emergency is not None and obs.emergency_stop != self._emergency:
            if obs.emergency_stop:
                self._stops += 1
                acc.events.append(
                    _event(
                        Category.SAFETY,
                        f"emergency_stop:{self._stops}",
                        "notify.safety.emergency_stop",
                        obs.now,
                    )
                )
            else:
                acc.resolved.append(f"emergency_stop:{self._stops}")
                acc.events.append(
                    _event(
                        Category.SAFETY,
                        f"emergency_stop_cleared:{self._stops}",
                        "notify.safety.emergency_stop_cleared",
                        obs.now,
                        persist=False,
                    )
                )
        self._emergency = obs.emergency_stop
        stopped = obs.emergency_stop_s if obs.emergency_stop else None
        if stopped is not None and stopped >= STOP_REMINDER_S:
            hours = int(stopped // 3600)
            key = "notify.safety.emergency_stop_reminder"
            acc.events.append(
                _event(Category.SAFETY, "emergency_stop_reminder", key, obs.now, hours=hours)
            )
            self._active.add("emergency_stop_reminder")
        elif not obs.emergency_stop and "emergency_stop_reminder" in self._active:
            self._active.discard("emergency_stop_reminder")
            acc.resolved.append("emergency_stop_reminder")
        self._flag(obs, acc, "island", obs.island)
        self._flag(obs, acc, "para14a", obs.para14a)

    def _flag(self, obs: Observation, acc: _Acc, name: str, value: bool | None) -> None:
        """Island and section 14a: the start at once, the end only after the flag stayed off for
        :data:`FLAG_END_STABLE_S` (flicker rejection); a start while the end is pending is the
        same event."""
        if value is None:
            return
        announced = self._flags[name]
        if announced is None:  # first observation: the baseline, nothing is announced
            self._flags[name] = value
            return
        if value:
            self._flag_off_since[name] = None
            if not announced:
                self._flags[name] = True
                self._flag_counts[name] += 1
                acc.events.append(
                    _event(
                        Category.SAFETY,
                        f"{name}:{self._flag_counts[name]}",
                        f"notify.safety.{name}_start",
                        obs.now,
                    )
                )
            return
        if not announced:
            return
        since = self._flag_off_since[name]
        if since is None:
            self._flag_off_since[name] = obs.now
            since = obs.now
        if (obs.now - since).total_seconds() < FLAG_END_STABLE_S:
            return
        self._flags[name] = False
        self._flag_off_since[name] = None
        count = self._flag_counts[name]
        acc.resolved.append(f"{name}:{count}")
        acc.events.append(
            _event(
                Category.SAFETY,
                f"{name}_end:{count}",
                f"notify.safety.{name}_end",
                obs.now,
                persist=False,
            )
        )

    # --- EV target at risk --------------------------------------------------------------------

    def _ev_targets(self, obs: Observation, acc: _Acc) -> None:
        """One message per target (device and deadline) once the planner has said for
        :data:`EV_RISK_HOLD_S` that it cannot be met; a new target is a new key."""
        live: set[str] = set()
        for target in obs.ev_targets:
            key = f"ev_target:{target.device_id}:{target.by.isoformat()}"
            if target.by <= obs.now or not target.shortfall:
                self._ev_risk_since.pop(key, None)
                continue
            live.add(key)
            since = self._ev_risk_since.setdefault(key, obs.now)
            if key in self._ev_announced or (obs.now - since).total_seconds() < EV_RISK_HOLD_S:
                continue
            if len(self._ev_announced) > 64:
                self._ev_announced.clear()
            self._ev_announced.add(key)
            zone = obs.now.tzinfo
            args: dict[str, str | int | float] = {
                "device": target.name,
                "time": target.by.astimezone(zone).strftime("%H:%M"),
            }
            if target.need_kwh is not None and target.planned_kwh is not None:
                args["need_kwh"] = target.need_kwh
                args["planned_kwh"] = target.planned_kwh
            text = "notify.ev_target.at_risk" if len(args) > 2 else "notify.ev_target.at_risk_short"
            acc.events.append(
                NotifyEvent(Category.EV_TARGET, key, Reason(key=text, args=args), obs.now)
            )
        for gone in set(self._ev_risk_since) - live:
            del self._ev_risk_since[gone]

    # --- errors: planner, MQTT ----------------------------------------------------------------

    def _errors(self, obs: Observation, acc: _Acc) -> None:
        failing = obs.planner_failing_s
        if failing is not None and failing >= PLANNER_FAILED_S:
            acc.events.append(
                _event(
                    Category.ERROR,
                    "planner_failed",
                    "notify.error.planner_failed",
                    obs.now,
                    hours=int(failing // 3600),
                )
            )
            self._active.add("planner_failed")
        elif failing is None and "planner_failed" in self._active:
            self._active.discard("planner_failed")
            acc.resolved.append("planner_failed")
        missing = obs.prices_missing_s
        if missing is not None and missing >= PRICES_MISSING_S:
            hours = int(missing // 3600)
            key = "notify.error.prices_missing"
            acc.events.append(_event(Category.ERROR, "prices_missing", key, obs.now, hours=hours))
            self._active.add("prices_missing")
        elif missing is None and "prices_missing" in self._active:
            self._active.discard("prices_missing")
            acc.resolved.append("prices_missing")
        if obs.mqtt_enabled and not obs.mqtt_connected:
            if self._mqtt_lost_since is None:
                self._mqtt_lost_since = obs.now
            lost = (obs.now - self._mqtt_lost_since).total_seconds()
            if lost >= MQTT_LOST_S:
                self._active.add("mqtt_lost")
                acc.events.append(
                    _event(
                        Category.ERROR,
                        "mqtt_lost",
                        "notify.error.mqtt_lost",
                        obs.now,
                        minutes=int(lost // 60),
                    )
                )
        else:
            self._mqtt_lost_since = None
            if "mqtt_lost" in self._active:
                self._active.discard("mqtt_lost")
                acc.resolved.append("mqtt_lost")

    # --- cheap windows, daily summary ---------------------------------------------------------

    def _cheap(self, obs: Observation, acc: _Acc) -> None:
        if self._open_window is not None and obs.now >= self._open_window[0]:
            acc.signals.append(self._open_window[1])
            self._open_window = None
        window = cheap_window(obs.prices, obs.now)
        if window is None:
            return
        start, end, mean = window
        key = f"cheap:{start.isoformat()}"
        if key in self._announced_windows:
            return
        if len(self._announced_windows) > 64:
            self._announced_windows.clear()
        self._announced_windows.add(key)
        zone = obs.now.tzinfo
        start_text = start.astimezone(zone).strftime("%H:%M")
        end_text = end.astimezone(zone).strftime("%H:%M")
        if self._open_window is None:  # a window that overlaps an open one is not closed twice
            self._open_window = (
                end,
                SiteSignal(CHEAP_WINDOW_END, {"start": start_text, "end": end_text}),
            )
        acc.events.append(
            _event(
                Category.CHEAP_WINDOW,
                key,
                "notify.cheap_window.start",
                obs.now,
                start=start_text,
                end=end_text,
                price=round(mean, 3),
            )
        )

    def _summary(self, obs: Observation, acc: _Acc) -> None:
        day = obs.now.date().isoformat()
        if obs.now.hour < SUMMARY_HOUR or self._summary_day == day:
            return
        self._summary_day = day
        acc.events.append(
            _event(
                Category.DAILY_SUMMARY,
                f"summary:{day}",
                "notify.daily_summary.text",
                obs.now,
                mode=obs.global_mode,
                switched=self._switched.get(day, 0),
            )
        )

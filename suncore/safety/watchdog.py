# SPDX-License-Identifier: Apache-2.0
"""Input plausibility watchdog and the safe-state machine per scope (architecture §5).

Scopes: the **site** (grid, PV, battery, house signals and the HA connection) and each
**device**. A site fault pauses every device, a device fault only that device. A scope
runs ``NORMAL -> SAFE`` on any fault, ``SAFE -> COOLDOWN`` when the faults clear and
``COOLDOWN -> NORMAL`` after ``safe_state_cooldown_s``; a new fault during the
cool-down goes back to ``SAFE``. While a scope is not ``NORMAL`` the gate rejects
intents for it (and releases devices under control when the site trips).

Checks per sample: unavailable, invalid (unit, non-numeric), stale, jumps
(``max_jump_w_per_s``), frozen PV in daylight (``frozen_pv_s``, inverter hang,
BRIEF §9) and the balance (measured house vs ``pv + grid - battery``).

Staleness and slow sensors: ``subscribe_entities`` carries no ``last_reported``
(research/ha-websocket-api.md), and many integrations do not even advance it for an
unchanged value, so a sensor whose value does not change is silent. The watchdog
therefore follows the cache's ``STALE`` flag, which the composition root restricts to
the grid meter (``EntityCache.set_heartbeats``): an unchanged state of charge or idle
power sensor is not a fault. A frozen integration is caught by ``unavailable``, by the
frozen-PV check (at least ``frozen_pv_min_w`` for ``frozen_pv_s``, so only in daylight),
by a silent grid meter and, with a measured house sensor, by the balance check. Not
caught directly: a battery, SoC or device reading that freezes while it stays available.
Its effect is bounded because the gate and the controller's deficit back-off judge the
real grid flow (import always counts as a deficit). For an entity with a known
**cadence** the flag must also be older than ``cadence * stale_cadence_factor``.
``UNVERIFIED``: whether a hung Plenticore turns its SunSpec entities ``unavailable`` or
keeps frozen registers.

Grace periods (Phase 8, ``docs/plans/phase-8.md`` package 1). Both only delay a trip, and
neither lets a load rise on missing data:

* **Device grace** (``device_grace_s``): a device check whose *only* faults are ``unavailable``
  (a watched sensor or the control state is missing or ``unavailable``) starts a clock. While it
  runs the scope stays ``NORMAL``, :meth:`Watchdog.check_device` returns no fault (so the gate
  releases nothing) and :meth:`Watchdog.grace_reason` names the bridged entity; the gate rejects
  every load increase for the device meanwhile (``invariants.check_sensor_grace``). A fault that
  outlasts the grace period trips the device as before. The clock is dropped only when the input
  has been back for ``device_grace_s`` without a gap; until then the device still counts as
  bridged and a new dropout runs on the same clock, so an input that comes and goes trips
  ``device_grace_s`` after its first dropout. ``invalid`` and ``stale`` faults trip at once, and
  so does *any* fault while the scope is ``SAFE`` or in the cool-down after a trip: a flapping
  sensor cannot shorten the cool-down. The one cool-down that is bridged is the one a device
  enters when the start-up grace ends (below): an entity that arrives late keeps the device
  paused, restarts that cool-down and trips after ``device_grace_s`` like any other dropout.
  Site signals have no grace period.
* **Start-up grace** (``startup_grace_s``): from :meth:`Watchdog.begin_startup` (the first
  connect, every restored connection) until :meth:`Watchdog.end_startup` (Home Assistant reports
  that it is running) or the time limit, every scope is paused with ``safety.ha_starting`` and
  ``unavailable`` faults of the site and of devices are not counted: Home Assistant restores its
  entities as ``unavailable`` until their integration has loaded. Other fault kinds trip as
  before. When the start-up ends, a cool-down that is running restarts and a scope whose
  ``unavailable`` fault was waived enters one, so control resumes ``safe_state_cooldown_s``
  after Home Assistant is up. A scope that was ``NORMAL`` with all inputs present throughout
  (SunCore restarted beside a running Home Assistant) is not delayed.

The cool-down that follows a connection loss alone reports ``safety.reconnect_cooldown``; it is
not a plausibility trip.
Time is injected; the watchdog never reads the wall clock.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum, unique
from typing import Final

from suncore.core.balance import compute_flows
from suncore.core.control import ControlSettings, DeviceState
from suncore.core.decisions import Reason
from suncore.core.signals import Quality, Sample
from suncore.core.site import SiteConfig
from suncore.core.units import Dimension

SITE_SCOPE: Final = "site"


@unique
class FaultKind(StrEnum):
    STALE = "stale"
    UNAVAILABLE = "unavailable"
    INVALID = "invalid"
    JUMP = "jump"
    FROZEN = "frozen"
    BALANCE = "balance"
    CONNECTION_LOST = "connection_lost"


@unique
class ScopeState(StrEnum):
    NORMAL = "normal"
    SAFE = "safe"
    COOLDOWN = "cooldown"


@dataclass(frozen=True, slots=True)
class Fault:
    kind: FaultKind
    scope: str
    reason: Reason
    entity_id: str | None = None


REASON_COOLDOWN: Final = Reason(key="safety.watchdog_cooldown")
REASON_CONNECTION_LOST: Final = Reason(key="safety.connection_lost")
REASON_RECONNECT_COOLDOWN: Final = Reason(key="safety.reconnect_cooldown")
"""The cool-down after a connection loss without any other fault (not a plausibility trip)."""
REASON_HA_STARTING: Final = Reason(key="safety.ha_starting")
"""The start-up grace: Home Assistant is still loading its integrations."""


def sensor_grace_reason(entity_id: str) -> Reason:
    """Why a load increase is refused while ``entity_id`` is bridged (device grace)."""
    return Reason(key="safety.sensor_grace", args={"entity_id": entity_id})


def _reason(kind: FaultKind, entity_id: str) -> Reason:  # noqa: PLR0911 - one per kind
    args: dict[str, str | int | float | bool] = {"entity_id": entity_id}
    match kind:
        case FaultKind.STALE:
            return Reason(key="safety.watchdog_stale", args=args)
        case FaultKind.UNAVAILABLE:
            return Reason(key="safety.watchdog_unavailable", args=args)
        case FaultKind.INVALID:
            return Reason(key="safety.watchdog_invalid", args=args)
        case FaultKind.JUMP:
            return Reason(key="safety.watchdog_jump", args=args)
        case FaultKind.FROZEN:
            return Reason(key="safety.watchdog_frozen", args=args)
        case FaultKind.BALANCE:
            return Reason(key="safety.watchdog_balance", args=args)
        case FaultKind.CONNECTION_LOST:
            return REASON_CONNECTION_LOST
    return REASON_CONNECTION_LOST  # pragma: no cover - exhaustive


@dataclass(slots=True)
class _Scope:
    state: ScopeState = ScopeState.NORMAL
    faults: tuple[Fault, ...] = ()
    cleared_at: datetime | None = None
    cooldown_reason: Reason = REASON_COOLDOWN
    """What a paused device shows during the cool-down (set when the faults clear)."""


@dataclass(slots=True)
class _Grace:
    """A running device grace: since when, and the first entity (or the device id) bridged."""

    since: datetime
    subject: str
    ok_since: datetime | None = None
    """Since when the input is back without a gap (``None`` = it is missing right now). The
    grace ends, and a later dropout gets a new clock, only after ``device_grace_s`` of that."""


class Watchdog:
    """Plausibility checks and the per-scope safe-state machine."""

    def __init__(
        self, settings: ControlSettings, *, cadence_s: Mapping[str, float] | None = None
    ) -> None:
        self._settings = settings
        self._cadence: dict[str, float] = dict(cadence_s or {})
        self._scopes: dict[str, _Scope] = {}
        self._last: dict[str, tuple[float, datetime]] = {}
        self._frozen_since: dict[str, tuple[float, datetime]] = {}
        self._connected = True
        self._grace: dict[str, _Grace] = {}
        """Device scope -> its running grace period (while the scope is ``NORMAL`` or in the
        cool-down after the start-up grace)."""
        self._startup_until: datetime | None = None
        """End of the start-up grace; ``None`` = none is running."""
        self._waived: set[str] = set()
        """Scopes for which the running start-up grace has waived an ``unavailable`` fault."""

    # --- configuration --------------------------------------------------------

    def set_cadence(self, entity_id: str, cadence_s: float | None) -> None:
        """Expected update period of a slow sensor (``None`` removes it)."""
        if cadence_s is None:
            self._cadence.pop(entity_id, None)
        elif cadence_s <= 0:
            msg = "cadence_s must be positive"
            raise ValueError(msg)
        else:
            self._cadence[entity_id] = cadence_s

    def cadence_s(self, entity_id: str) -> float | None:
        return self._cadence.get(entity_id)

    def forget(self, scope: str) -> None:
        """Drop a scope (device removed)."""
        self._scopes.pop(scope, None)
        self._grace.pop(scope, None)

    # --- connection -------------------------------------------------------------

    @property
    def connected(self) -> bool:
        return self._connected

    def connection_lost(self, now: datetime) -> None:
        self._connected = False
        self._startup_until = None  # a new start-up grace begins with the next connect
        self._waived.clear()
        self._update(
            SITE_SCOPE,
            (Fault(FaultKind.CONNECTION_LOST, SITE_SCOPE, REASON_CONNECTION_LOST),),
            now,
        )

    def connection_restored(self, now: datetime) -> None:
        """Back online: the site enters the cool-down (the next check may re-trip it) and the
        start-up grace begins (Home Assistant may still be loading its integrations)."""
        self._connected = True
        self._last.clear()  # the gap would look like a jump
        self._grace.clear()  # what was bridged before the outage is judged anew
        self._update(SITE_SCOPE, (), now)
        self.begin_startup(now)

    # --- start-up grace -------------------------------------------------------------

    def begin_startup(self, now: datetime) -> None:
        """Start the start-up grace (a connect); ``startup_grace_s == 0`` starts none."""
        grace = self._settings.startup_grace_s
        self._startup_until = now + timedelta(seconds=grace) if grace > 0 else None
        self._waived.clear()

    def end_startup(self, now: datetime) -> None:
        """Home Assistant reports that it is running: the strict checks apply from now on.

        Every scope the start-up touched has ``safe_state_cooldown_s`` of plausible data behind
        it before control resumes: a cool-down that is running restarts here (none completes
        while the start-up runs, ``_cooldown_over``), and a ``NORMAL`` scope for which an
        ``unavailable`` fault was waived enters one (the first connect: its inputs were missing
        a moment ago). A cool-down never moves backwards: ``now`` may be the time limit, noticed
        late. A ``NORMAL`` scope without a waived fault stays ``NORMAL``.
        """
        if self._startup_until is None:
            return
        self._startup_until = None
        waived, self._waived = self._waived, set()
        for scope, entry in self._scopes.items():
            if entry.state is ScopeState.COOLDOWN:
                if entry.cleared_at is None or entry.cleared_at < now:
                    entry.cleared_at = now
            elif entry.state is ScopeState.NORMAL and scope in waived:
                entry.state = ScopeState.COOLDOWN
                entry.cleared_at = now
                entry.cooldown_reason = REASON_RECONNECT_COOLDOWN

    def startup_active(self, now: datetime) -> bool:
        """Whether the start-up grace is running; ends it when its time limit has passed."""
        until = self._startup_until
        if until is None:
            return False
        if now >= until:
            self.end_startup(until)
            return False
        return True

    # --- checks -------------------------------------------------------------------

    def check_site(
        self, now: datetime, site: SiteConfig, samples: Mapping[str, Sample]
    ) -> tuple[Fault, ...]:
        """Check every site signal and the balance; update the site scope."""
        faults: list[Fault] = []
        if not self._connected:
            faults.append(Fault(FaultKind.CONNECTION_LOST, SITE_SCOPE, REASON_CONNECTION_LOST))
        grid = site.grid
        power_refs = [
            r for r in (grid.power, grid.import_power, grid.export_power) if r is not None
        ]
        power_refs.extend(site.pv_power_refs)
        if site.battery is not None:
            power_refs.extend(site.battery.power_refs)
        if site.house is not None:
            power_refs.append(site.house)
        pv_ids = {r.entity_id for r in site.pv_power_refs}
        for ref in power_refs:
            faults.extend(
                self._check_sample(
                    now,
                    SITE_SCOPE,
                    ref.entity_id,
                    samples.get(ref.entity_id),
                    dimension=Dimension.POWER,
                    frozen_check=ref.entity_id in pv_ids,
                )
            )
        if site.battery is not None:
            soc_id = site.battery.soc.entity_id
            faults.extend(
                self._check_sample(
                    now, SITE_SCOPE, soc_id, samples.get(soc_id), dimension=Dimension.RATIO
                )
            )
        if self.startup_active(now):
            faults = self._waive(SITE_SCOPE, faults)
        if not faults and site.house is not None:
            balance = self._check_balance(site, samples)
            if balance is not None:
                faults.append(balance)
        result = tuple(faults)
        self._update(SITE_SCOPE, result, now)
        return result

    def check_device(
        self,
        now: datetime,
        device_id: str,
        samples: Mapping[str, Sample],
        state: DeviceState | None,
    ) -> tuple[Fault, ...]:
        """Check a device's numeric sensors and its control state; update its scope.

        ``samples`` are the device's power/energy sensors by entity id (control entities
        are not numeric and arrive as ``state``).

        Returns the faults that *count*: none while the start-up grace waives ``unavailable``
        or while the device grace bridges it (module docstring, "Grace periods").
        """
        faults: list[Fault] = []
        for entity_id, sample in samples.items():
            faults.extend(self._check_sample(now, device_id, entity_id, sample, dimension=None))
        if state is None or state.quality is Quality.UNAVAILABLE:
            faults.append(
                Fault(FaultKind.UNAVAILABLE, device_id, _reason(FaultKind.UNAVAILABLE, device_id))
            )
        elif state.quality is Quality.INVALID:
            faults.append(
                Fault(FaultKind.INVALID, device_id, _reason(FaultKind.INVALID, device_id))
            )
        if self.startup_active(now):
            # Not counted and not timed: the device grace starts when the start-up is over.
            faults = self._waive(device_id, faults)
            self._grace.pop(device_id, None)
        elif self._bridged(now, device_id, faults):
            return ()
        result = tuple(faults)
        self._update(device_id, result, now)
        return result

    def _waive(self, scope: str, faults: list[Fault]) -> list[Fault]:
        """The start-up grace: drop the ``unavailable`` faults and remember that ``scope`` had
        some (:meth:`end_startup` gives it a cool-down)."""
        kept = [f for f in faults if f.kind is not FaultKind.UNAVAILABLE]
        if len(kept) != len(faults):
            self._waived.add(scope)
        return kept

    def _bridged(self, now: datetime, device_id: str, faults: list[Fault]) -> bool:
        """Whether the device grace covers ``faults`` (and keep its clock).

        Only for a scope that is ``NORMAL`` and only when every fault is ``unavailable``. The
        clock starts with the first such check and keeps running while the input comes and
        goes: the grace ends when the input has been back for ``device_grace_s`` without a gap,
        so a flapping input trips ``device_grace_s`` after its first dropout instead of getting
        a new grace period each time (control-safety review of PR 8-A, F2). Until then the
        device counts as bridged (:meth:`grace_reason`): no load increase.
        """
        limit = self._settings.device_grace_s
        grace = self._grace.get(device_id)
        if not faults:
            if grace is not None:
                if grace.ok_since is None:
                    grace.ok_since = now
                if (now - grace.ok_since).total_seconds() >= limit:
                    self._grace.pop(device_id, None)
            return False
        soft = all(f.kind is FaultKind.UNAVAILABLE for f in faults)
        state = self.state(device_id, now)
        settling = state is ScopeState.COOLDOWN and self._settling(device_id)
        if not soft or limit <= 0 or not (state is ScopeState.NORMAL or settling):
            self._grace.pop(device_id, None)
            return False
        if grace is None:
            grace = _Grace(now, faults[0].entity_id or device_id)
            self._grace[device_id] = grace
        grace.ok_since = None
        if (now - grace.since).total_seconds() < limit:
            if settling:
                # Still paused, and the cool-down counts from the last missing value.
                self._scopes[device_id].cleared_at = now
            return True
        self._grace.pop(device_id, None)
        return False

    def _settling(self, device_id: str) -> bool:
        """The device's cool-down is the one :meth:`end_startup` gave it for a waived fault.

        An integration may deliver its entities a little after Home Assistant reports that it
        is running (a cloud integration waits for its first answer). That is the same missing
        input the start-up grace waived, so the device grace bridges it here as well instead of
        reporting a trip for a device that never worked since the restart. The device stays
        paused throughout, and every bridged check restarts the cool-down. A plausibility
        cool-down (``safety.watchdog_cooldown``) is never bridged.
        """
        entry = self._scopes.get(device_id)
        return entry is not None and entry.cooldown_reason == REASON_RECONNECT_COOLDOWN

    def grace_reason(self, device_id: str) -> Reason | None:
        """Why load increases of ``device_id`` are refused right now (device grace: an input is
        missing, or was a moment ago and has not been back for ``device_grace_s`` yet), else
        ``None``. Reflects the latest :meth:`check_device`."""
        grace = self._grace.get(device_id)
        return None if grace is None else sensor_grace_reason(grace.subject)

    def grace_since(self, device_id: str) -> datetime | None:
        """Since when the device's missing input is bridged (``None`` = no grace running)."""
        grace = self._grace.get(device_id)
        return None if grace is None else grace.since

    def trip(self, scope: str, reason: Reason, now: datetime) -> None:
        """Force a scope into the safe state (e.g. repeated write failures)."""
        self._update(scope, (Fault(FaultKind.INVALID, scope, reason),), now)

    def report(self, scope: str, reasons: tuple[Reason, ...], now: datetime) -> tuple[Fault, ...]:
        """Feed the result of an external check of ``scope`` (the battery watch, WP10): faults
        put it into the safe state, an empty result starts the cool-down like a device check."""
        faults = tuple(Fault(FaultKind.FROZEN, scope, r) for r in reasons)
        self._update(scope, faults, now)
        return faults

    # --- state ----------------------------------------------------------------------

    def state(self, scope: str, now: datetime) -> ScopeState:
        entry = self._scopes.get(scope)
        if entry is None:
            return ScopeState.NORMAL
        if entry.state is ScopeState.COOLDOWN and self._cooldown_over(entry, now):
            entry.state = ScopeState.NORMAL
            entry.faults = ()
        return entry.state

    def faults(self, scope: str) -> tuple[Fault, ...]:
        entry = self._scopes.get(scope)
        return () if entry is None else entry.faults

    def is_paused(self, device_id: str, now: datetime) -> bool:
        """Whether writes to ``device_id`` are blocked (start-up, site or device not normal)."""
        return (
            not self._connected
            or self.startup_active(now)
            or self.state(SITE_SCOPE, now) is not ScopeState.NORMAL
            or self.state(device_id, now) is not ScopeState.NORMAL
        )

    def site_paused(self, now: datetime) -> bool:
        return (
            not self._connected
            or self.startup_active(now)
            or self.state(SITE_SCOPE, now) is not ScopeState.NORMAL
        )

    def pause_reason(self, device_id: str, now: datetime) -> Reason | None:
        """The first reason a device is paused, ``None`` if it is not.

        Site before device, as before Phase 8: a site cool-down (or, during the start-up
        grace, ``safety.ha_starting`` for a site that is not ``SAFE``) is shown before a
        device's own fault. During the start-up grace a scope in ``SAFE`` names its fault once
        its turn comes (a real one: ``unavailable`` is waived then); a cool-down and a
        ``NORMAL`` scope show ``safety.ha_starting``.
        """
        if not self._connected:
            return REASON_CONNECTION_LOST
        starting = self.startup_active(now)
        for scope in (SITE_SCOPE, device_id):
            state = self.state(scope, now)
            if state is ScopeState.SAFE:
                faults = self.faults(scope)
                return faults[0].reason if faults else REASON_COOLDOWN
            if state is ScopeState.COOLDOWN:
                if starting:
                    return REASON_HA_STARTING
                entry = self._scopes.get(scope)
                return REASON_COOLDOWN if entry is None else entry.cooldown_reason
        return REASON_HA_STARTING if starting else None

    # --- internals ----------------------------------------------------------------

    def _cooldown_over(self, entry: _Scope, now: datetime) -> bool:
        # No cool-down completes during the start-up grace; ``end_startup`` restarts it.
        if self.startup_active(now):
            return False
        if entry.cleared_at is None:
            return True
        return (now - entry.cleared_at).total_seconds() >= self._settings.safe_state_cooldown_s

    def _update(self, scope: str, faults: tuple[Fault, ...], now: datetime) -> None:
        entry = self._scopes.setdefault(scope, _Scope())
        if faults:
            entry.state = ScopeState.SAFE
            entry.faults = faults
            entry.cleared_at = None
            return
        if entry.state is ScopeState.SAFE:
            only_link = bool(entry.faults) and all(
                f.kind is FaultKind.CONNECTION_LOST for f in entry.faults
            )
            entry.cooldown_reason = REASON_RECONNECT_COOLDOWN if only_link else REASON_COOLDOWN
            entry.state = ScopeState.COOLDOWN
            entry.cleared_at = now
        if entry.state is ScopeState.COOLDOWN and self._cooldown_over(entry, now):
            entry.state = ScopeState.NORMAL
            entry.faults = ()

    def _check_sample(
        self,
        now: datetime,
        scope: str,
        entity_id: str,
        sample: Sample | None,
        *,
        dimension: Dimension | None,
        frozen_check: bool = False,
    ) -> list[Fault]:
        if sample is None or sample.quality is Quality.UNAVAILABLE or sample.value is None:
            self._last.pop(entity_id, None)
            self._frozen_since.pop(entity_id, None)
            return [self._fault(FaultKind.UNAVAILABLE, scope, entity_id)]
        if sample.quality is Quality.INVALID or (
            dimension is not None
            and (sample.unit is None or sample.unit.dimension is not dimension)
        ):
            return [self._fault(FaultKind.INVALID, scope, entity_id)]
        faults: list[Fault] = []
        if self._is_stale(entity_id, sample, now):
            faults.append(self._fault(FaultKind.STALE, scope, entity_id))
        value = sample.value
        if dimension is Dimension.POWER:
            previous = self._last.get(entity_id)
            if previous is not None:
                dt = (sample.ts - previous[1]).total_seconds()
                if dt > 0 and abs(value - previous[0]) / dt > self._settings.max_jump_w_per_s:
                    faults.append(self._fault(FaultKind.JUMP, scope, entity_id))
            self._last[entity_id] = (value, sample.ts)
        if frozen_check:
            since = self._frozen_since.get(entity_id)
            if since is None or since[0] != value:
                self._frozen_since[entity_id] = (value, now)
            elif (
                value >= self._settings.frozen_pv_min_w
                and (now - since[1]).total_seconds() >= self._settings.frozen_pv_s
            ):
                faults.append(self._fault(FaultKind.FROZEN, scope, entity_id))
        return faults

    def _is_stale(self, entity_id: str, sample: Sample, now: datetime) -> bool:
        # The cache decides which entities must keep reporting (its heartbeats, the grid
        # meter); a value it still marks OK is valid however old. A known cadence only
        # lengthens the allowance of a heartbeat that reports slowly.
        if sample.quality is not Quality.STALE:
            return False
        cadence = self._cadence.get(entity_id)
        if cadence is None:
            return True
        age = (now - sample.ts).total_seconds()
        return age > cadence * self._settings.stale_cadence_factor

    def _check_balance(self, site: SiteConfig, samples: Mapping[str, Sample]) -> Fault | None:
        assert site.house is not None
        flows = compute_flows(site, samples)
        measured = flows.house_w.value
        pv, grid, battery = flows.pv_w.value, flows.grid_w.value, flows.battery_w.value
        if measured is None or pv is None or grid is None or battery is None:
            return None
        computed = pv + grid - battery
        tolerance = max(
            self._settings.balance_tolerance_w,
            abs(computed) * self._settings.balance_tolerance_pct / 100.0,
        )
        if abs(measured - computed) > tolerance:
            return self._fault(FaultKind.BALANCE, SITE_SCOPE, site.house.entity_id)
        return None

    @staticmethod
    def _fault(kind: FaultKind, scope: str, entity_id: str) -> Fault:
        return Fault(kind, scope, _reason(kind, entity_id), entity_id)


__all__ = [
    "REASON_CONNECTION_LOST",
    "REASON_COOLDOWN",
    "REASON_HA_STARTING",
    "REASON_RECONNECT_COOLDOWN",
    "SITE_SCOPE",
    "Fault",
    "FaultKind",
    "ScopeState",
    "Watchdog",
    "sensor_grace_reason",
]

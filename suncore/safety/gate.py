# SPDX-License-Identifier: Apache-2.0
"""The safety gate: every intent passes here, nothing else touches hardware.

Phase 3 (``docs/plans/phase-3.md`` WP3). For every intent, in this order:

1. stale intent (older than ``intent_max_age_s``) -> ``rejected``;
2. global emergency stop -> ``rejected``;
3. effective mode ``min(global, device)`` from the injected :class:`ModeProvider`
   (default: everything shadow) is shadow -> ``shadow`` (invariants are still
   evaluated and reported, so "would have" entries are honest);
4. watchdog pause (site or device) -> ``rejected``;
5. manual override held -> ``held`` (intents with ``Origin.USER`` pass);
6. invariants (``invariants.evaluate``) -> ``rejected`` with every violation;
7. assisted mode and not a user intent -> ``proposed`` (valid ``proposal_ttl_s``;
   ``confirm`` re-submits with ``Origin.USER``);
8. automatic: rate limiter try-acquire -> takeover baseline (first write) ->
   ``apply`` -> settle -> read-back from the driver (entity cache) -> ``accepted`` or
   ``failed``.

Release ("back to normal", restores the takeover baseline) is triggered by the
emergency stop, ``shutdown`` (bounded by ``release_deadline_s``), a mode change to
shadow (``sync_modes``), a watchdog trip, a restored connection and the crash
recovery at start-up (``recover`` with the persisted runtime). Urgent triggers
(emergency stop, shutdown, crash recovery, site trip, repeated write failures) release
at once. Non-urgent triggers (mode change to shadow, device trip, restored connection)
stop writing at once but defer the release write until the device's minimum run or
pause time has elapsed; the deadline is persisted in the runtime and executed by
:meth:`SafetyGate.poll`, which the control loop calls every tick. A configuration change
(:meth:`SafetyGate.handover`) releases devices that stay the same non-urgently - the next
gate keeps the deferral (``recover(after_handover=True)``) - and changed devices at once.
Every release first judges the observed state like :meth:`SafetyGate.observe`: a manual
change that was not judged yet becomes the baseline (what the user left is given back).
A switch is recorded in the runtime when it is sent, not when the read-back confirms it.

Battery (Phase 4 WP10, ADR-0013): intents for the asset ``battery`` take the same order with
the battery invariants B1-B6/B9 (``safety.battery``) instead of the device invariants, judged
against the takeover baseline (``None`` = baseline), the live flows, the band of a fresh plan
interval, the live import price and the import limit; the adapter's precondition (Kostal 1080)
and capabilities; write only on change; an adapter with a hardware fallback gets it armed and
read back before the first limit, and the effective mode is capped at assisted until the
fallback is measured. An accepted state is a lease that :meth:`SafetyGate.poll` re-judges every
tick (heartbeat re-writes only while it holds, B7); a mode fall to shadow, a watchdog pause
(site or the battery scope of :meth:`SafetyGate.check_battery`, B8), stale inputs or any failed
invariant end it and restore the baseline. A change outside SunCore is an override (no write).
Every Phase 3 release path covers the battery. Without a battery adapter a ``BatteryAction`` is
rejected (``safety.battery_not_supported``), as before WP10.

Concurrency: a per-device ``asyncio.Lock`` serialises the write path, the release and
the runtime updates. The write path re-checks the emergency stop, the effective mode,
the watchdog and the hold right before ``apply()`` (after the baseline read-back, which
awaits) and reloads the runtime after the settle wait: a device released meanwhile is
not taken over again (``safety.superseded``). Only this module calls ``apply()`` and
``release()`` (``tests/safety/test_boundary.py``). Time is injected (``clock``), the
settle wait is injected (``sleep``); nothing reads the wall clock.
"""

from __future__ import annotations

import asyncio
import contextlib
import math
from collections.abc import Awaitable, Callable, Collection, Mapping, Sequence
from dataclasses import replace
from datetime import UTC, datetime, timedelta, tzinfo
from types import MappingProxyType
from typing import Final, Protocol, runtime_checkable

import structlog

from suncore.core.balance import FlowSnapshot
from suncore.core.battery import (
    BATTERY_ASSET_ID,
    BatteryCapability,
    ManualCharge,
    PhaseGuard,
    resolve_battery_action,
)
from suncore.core.control import (
    ControlSettings,
    DeviceBand,
    DeviceState,
    GateInputs,
    Plan,
    PowerEstimate,
    device_band_now,
)
from suncore.core.decisions import (
    NOT_YET_SUPPORTED_KINDS,
    Action,
    ActionKind,
    BatteryAction,
    ChargeAction,
    Decision,
    DecisionKind,
    Intent,
    InverterLimitAction,
    LoadpointAction,
    OperatingMode,
    Origin,
    Reason,
    ReleaseAction,
    SetpointAction,
    SwitchAction,
)
from suncore.core.devices import (
    ChargerControl,
    DeviceConfig,
    DeviceKind,
    LoadpointControl,
    OverridePolicy,
    SetpointControl,
    behaviour_mode_capped,
)
from suncore.core.flex import (
    EV_MODE_DEFAULT,
    EvMode,
    ProgramJob,
    latest_start,
    open_job,
)
from suncore.core.grid import (
    GridMemory,
    Para14aStatus,
    advance_grid_memory,
    island_hold_s,
    merge_grid_memory,
    para14a_hold_s,
)
from suncore.core.identity import identity_token, identity_token_before_allow_forced
from suncore.core.inverter import INVERTER_ASSET_ID, same_limit
from suncore.core.signals import Quality, Sample
from suncore.core.site import SiteConfig
from suncore.core.verification import VerificationWindow
from suncore.safety import overrides
from suncore.safety.actuator import Actuator
from suncore.safety.battery import (
    REASON_BATTERY_NO_CHANGE,
    BatteryActuator,
    BatteryContext,
    BatteryGateConfig,
    BatteryLive,
    BatteryWatch,
    added_import_w,
    evaluate_battery,
    grid_charge_w,
    is_discharge_lock,
    lease_violations,
    manual_grant,
    plan_band,
    quantise,
    readable_fields,
    restore_target,
    same_state,
    user_changed_fields,
)
from suncore.safety.evcc import LoadpointSafety, loadpoint_allowance_w
from suncore.safety.flex import (
    CURRENT_TOLERANCE_A,
    EvSafety,
    active_phases,
    ev_allowance_w,
    holds_discharge_lock,
)
from suncore.safety.grid import GridSafety
from suncore.safety.invariants import (
    InvariantContext,
    action_matches,
    action_turns_on,
    check_sensor_grace,
    evaluate,
    expected_power_w,
    is_switch_transition,
    power_delta_w,
)
from suncore.safety.inverter import (
    REASON_INVERTER_NO_CHANGE,
    REASON_INVERTER_NOT_SUPPORTED,
    InverterActuator,
    InverterContext,
    InverterGateConfig,
    InverterLive,
    as_limit,
    check_takeover_baseline,
    evaluate_inverter,
)
from suncore.safety.inverter import lease_violations as inverter_lease_violations
from suncore.safety.modes import AllShadow, ModeProvider, ModeView, view
from suncore.safety.programs import (
    REASON_PROGRAM_NOTIFY_ONLY,
    ProgramSafety,
    program_running,
)
from suncore.safety.ratelimit import WriteRateLimiter, is_stale_intent
from suncore.safety.runtime import DeviceRuntime, MemoryRuntimeStore, RuntimeStore, SentAction
from suncore.safety.watchdog import (
    REASON_CONNECTION_LOST,
    SITE_SCOPE,
    Fault,
    ScopeState,
    Watchdog,
)

log = structlog.get_logger(__name__)

Clock = Callable[[], datetime]
"""Returns the current time as a timezone-aware ``datetime``."""

DecisionSink = Callable[[Decision], Awaitable[None]]
"""Receives every decision the gate makes (the decision log, the live feed)."""

StateReader = Callable[[str], DeviceState | None]
"""Observed state of a device from the entity cache (never ``get_states``)."""

DeviceLookup = Callable[[str], DeviceConfig | None]
"""Configuration of a device by id (the app provides it; safety imports no config store)."""

Sleeper = Callable[[float], Awaitable[None]]
"""Waits the settle time; tests inject a fake that advances the clock."""

REASON_SHADOW_MODE: Final = Reason(key="safety.shadow_mode")
REASON_EMERGENCY_STOP: Final = Reason(key="safety.emergency_stop")
REASON_INTENT_STALE: Final = Reason(key="safety.intent_stale")
REASON_UNKNOWN_DEVICE: Final = Reason(key="safety.unknown_device")
REASON_NO_ACTUATOR: Final = Reason(key="safety.no_actuator")
REASON_STATE_UNKNOWN: Final = Reason(key="safety.state_unknown")
REASON_PROPOSED: Final = Reason(key="safety.proposed")
REASON_PROPOSAL_EXPIRED: Final = Reason(key="safety.proposal_expired")
REASON_CONFIRMED: Final = Reason(key="safety.confirmed")
REASON_PROPOSAL_MODE_CHANGED: Final = Reason(key="safety.proposal_mode_changed")
REASON_OVERRIDE_HELD: Final = Reason(key="safety.override_held")
REASON_WRITE_FAILED: Final = Reason(key="safety.write_failed")
REASON_READBACK_MISMATCH: Final = Reason(key="safety.readback_mismatch")
REASON_RELEASED: Final = Reason(key="safety.released")
REASON_RELEASE_FAILED: Final = Reason(key="safety.release_failed")
REASON_RELEASE_TIMEOUT: Final = Reason(key="safety.release_timeout")
REASON_NOT_UNDER_CONTROL: Final = Reason(key="safety.not_under_control")
REASON_SHUTDOWN: Final = Reason(key="safety.shutdown")
REASON_MODE_SHADOW: Final = Reason(key="safety.mode_shadow")
REASON_RECOVERY: Final = Reason(key="safety.crash_recovery")
REASON_WRITE_FAILURES: Final = Reason(key="safety.repeated_failures")
REASON_SUPERSEDED: Final = Reason(key="safety.superseded")
REASON_LATE_CONFIRMED: Final = Reason(key="safety.late_confirmed")
REASON_RELEASE_DEFERRED: Final = Reason(key="safety.release_deferred")
REASON_RELEASE_PENDING: Final = Reason(key="safety.release_pending")
REASON_MODE_CHANGED: Final = Reason(key="safety.mode_changed")
REASON_RECONFIGURED: Final = Reason(key="safety.reconfigured")
REASON_ORPHANED: Final = Reason(key="safety.orphaned")
"""The device SunCore controlled was removed or re-mapped and could not be released."""
REASON_ORPHAN_DROPPED: Final = Reason(key="safety.orphan_dropped")
"""An orphaned runtime without the old actuator: reported, then dropped (manual check needed)."""
REASON_BATTERY_NOT_SUPPORTED: Final = Reason(key="safety.battery_not_supported")
"""A battery action without a battery adapter (observe-only, no model, another asset id):
rejected, never written. Since WP10 a battery intent for the configured adapter is judged by the
ADR-0013 invariants instead (``control-safety`` sign-off of the ADR-0011 addendum)."""
REASON_BATTERY_FALLBACK_UNCONFIRMED: Final = Reason(key="safety.battery_fallback_unconfirmed")
"""The hardware fallback (Kostal 1284/1286/1288) did not read back: no limit is written."""
REASON_BATTERY_RELEASE_UNCONFIRMED: Final = Reason(key="safety.battery_release_unconfirmed")
"""After a release the battery does not show its baseline: retried with back-off, battery control
stays blocked (latched in the runtime) until it does or the user changes the limits."""
REASON_BATTERY_RELEASE_CHECK: Final = Reason(key="safety.battery_release_check")
REASON_BATTERY_HELD_RESTORED: Final = Reason(key="safety.battery_held_restored")
"""The deferred read-back of a battery release (an adapter without hardware fallback)."""
REASON_BATTERY_RELEASE_CONFIRMED: Final = Reason(key="safety.battery_release_confirmed")
"""The battery shows its own settings again: control of it has ended."""
REASON_NOT_SUPPORTED: Final[Mapping[ActionKind, Reason]] = MappingProxyType({})
"""ADR-0011 addendum, PR 6-B: the Phase 6 action kinds are in the contract but have no
invariants yet; the gate rejects each before mode handling (also in shadow and assisted), writes
nothing and creates no proposal. Every kind has its invariants now: 6-G inverter limit
(X1-X6, ``safety.inverter``; without an inverter adapter or for another asset id it is rejected
with ``safety.inverter_limit_not_supported`` from there), 6-I charge, 6-J loadpoint."""
REASON_CHARGE_NOT_CHARGER: Final = Reason(key="safety.charge_not_charger")
"""A ``charge`` action for a device that is not an EV charger (PR 6-I)."""
REASON_CHARGER_NEEDS_CHARGE: Final = Reason(key="safety.charger_needs_charge")
"""Any action but ``charge`` and a release for an EV charger (PR 6-I)."""
REASON_EV_RELEASE_STAGED: Final = Reason(key="safety.ev_release_staged")
"""A charger's release is staged (review 6-I A1/M3): paused now, the baseline (phases, a
higher current) restored once the phase pause has passed and §14a allows it."""
EV_RELEASE_RECHECK_S: Final = 60.0
"""A release staged for §14a is re-checked this often."""
REASON_LOADPOINT_NOT_LOADPOINT: Final = Reason(key="safety.loadpoint_not_loadpoint")
"""A ``loadpoint`` action for a device that is not an evcc loadpoint (PR 6-J)."""
REASON_LOADPOINT_NEEDS_LOADPOINT: Final = Reason(key="safety.loadpoint_needs_loadpoint")
"""Any action but ``loadpoint`` and a release for an evcc loadpoint (PR 6-J)."""
PROGRAM_BASELINE_ON: Final = SwitchAction(on=True)
"""P3 (PR 6-L): the takeover baseline of a plug-started program: a release or the crash
recovery switches the plug on, so laundry is never stranded."""
REASON_INVERTER_RELEASE_CHECK: Final = Reason(key="safety.inverter_release_check")
"""The deferred read-back of an inverter release: the limit must show the baseline again."""
REASON_INVERTER_RELEASE_UNCONFIRMED: Final = Reason(key="safety.inverter_release_unconfirmed")
REASON_INVERTER_RELEASE_CONFIRMED: Final = Reason(key="safety.inverter_release_confirmed")
REASON_INVERTER_OVERRIDE: Final = Reason(key="safety.inverter_override")
"""The inverter limit changed outside SunCore while it held one: given back to the user."""
REASON_INVERTER_READBACK_LOST: Final = Reason(key="safety.inverter_readback_lost")
"""The held limit cannot be read back (entity unavailable): the lease ends (X4, X5)."""
REASON_INVERTER_RESET: Final = Reason(key="safety.inverter_limit_reset")
"""A volatile limit register shows the inverter's default again (a reset): re-written."""
INVERTER_SCOPE: Final = INVERTER_ASSET_ID
# PR 7-J: the verification window (ADR-0018 addendum, the only waiver of X3).
REASON_VERIFY_WINDOW_CLOSED: Final = Reason(key="safety.verification_window_closed")
"""A limit written inside a verification window is held after the window closed or expired:
the gate gives the user's own limit back (the waiver never outlives its window)."""
REASON_VERIFY_NOT_ASSISTED: Final = Reason(key="safety.verification_not_assisted")
REASON_VERIFY_WINDOW_INVALID: Final = Reason(key="safety.verification_window_invalid")
REASON_VERIFY_WINDOW_BUSY: Final = Reason(key="safety.verification_window_busy")
BATTERY_RELEASE_BACKOFF_S: Final = 30.0
BATTERY_RELEASE_BACKOFF_MAX_S: Final = 600.0
REASON_BATTERY_OVERRIDE: Final = Reason(key="safety.battery_override")
"""The battery's limits changed outside SunCore while it held them: given back to the user."""
REASON_BATTERY_PLAN_ENDED: Final = Reason(key="safety.battery_plan_ended")
"""No fresh plan interval covers the held battery state any more: given back."""
REASON_BATTERY_INPUTS_STALE: Final = Reason(key="safety.battery_inputs_stale")
"""The controller's inputs are too old to renew the battery's lease."""
BATTERY_SCOPE: Final = BATTERY_ASSET_ID
"""The watchdog scope of the battery (its own faults; site faults pause it too)."""
_LATE_START: Final = timedelta(minutes=2)
"""A charge whose write was not read back may still start this long after it was sent."""
_LATE_START_CHECK: Final = timedelta(seconds=30)
"""How often a released battery is read while such a charge may still start."""
REASON_BATTERY_LATE_START: Final = Reason(key="safety.battery_late_start")
"""Released, but watched: the start of a charge was sent and never confirmed."""

MAX_CONSECUTIVE_FAILURES: Final = 3
"""After this many failed writes in a row the device scope trips (watchdog)."""


InputsProvider = Callable[[], GateInputs | None]

EvModeLookup = Callable[[str], EvMode]
"""The effective EV mode of a charger device (runtime state, or its ``ev.default_mode``)."""

PlanLookup = Callable[[datetime], Plan]
"""The plan the controller follows (``ControlStack.current_plan``)."""

JobLookup = Callable[[str], Sequence[ProgramJob]]
"""The open program jobs of a device (runtime ``flex_state``, PR 6-L)."""


@runtime_checkable
class LoadpointLimits(Protocol):
    """An evcc driver that reports evcc's own ``minCurrent`` (L1)."""

    def min_current_a(self) -> float | None: ...


@runtime_checkable
class ChargerLimits(Protocol):
    """A charger driver that reports the live range of its current entity (E1)."""

    def current_range_a(self) -> tuple[float | None, float | None]: ...


async def _asyncio_sleep(seconds: float) -> None:
    await asyncio.sleep(seconds)


class SafetyGate:
    """Single writer boundary between the control layers and the actuators.

    Holds the actuator references so that no other object can. Everything else is
    injected: modes, device configs, observed states, site inputs, the runtime store
    and the clock. Without a mode provider every asset is shadow.
    """

    def __init__(
        self,
        *,
        clock: Clock,
        sink: DecisionSink,
        actuators: Mapping[str, Actuator] | None = None,
        modes: ModeProvider | None = None,
        devices: DeviceLookup | None = None,
        states: StateReader | None = None,
        inputs: InputsProvider | None = None,
        store: RuntimeStore | None = None,
        settings: ControlSettings | None = None,
        watchdog: Watchdog | None = None,
        tz: tzinfo = UTC,
        sleep: Sleeper | None = None,
        predecessor: SafetyGate | None = None,
        battery: BatteryGateConfig | None = None,
        ev_modes: EvModeLookup | None = None,
        plan: PlanLookup | None = None,
        programs: JobLookup | None = None,
        inverter: InverterGateConfig | None = None,
    ) -> None:
        self._clock = clock
        self._programs = programs
        self._ev_modes = ev_modes
        self._plan = plan
        self._inverter = inverter
        self._inverter_beat: datetime | None = None
        # PR 7-J: the verification window lives only in this gate's memory (a restart, a new
        # gate after a configuration change and the emergency stop start without one).
        self._window: VerificationWindow | None = None
        self._window_held: str | None = None
        """Id of the window a held inverter limit was written under (released when it ends)."""
        # Actuators of assets a configuration change removed or re-mapped while their release
        # failed (``handover``): used only to release them, never to write (the identity of the
        # runtime selects them). Dropped once the release succeeded.
        self._release_only: dict[str, tuple[Actuator, str, DeviceConfig | None]] = (
            predecessor._leftovers() if predecessor is not None else {}
        )
        self._battery = battery
        self._battery_watch = (
            battery.watch if battery is not None and battery.watch is not None else BatteryWatch()
        )
        self._battery_beat: datetime | None = None
        self._sent_charges: tuple[tuple[BatteryAction, bool, datetime], ...] = ()
        """Unverified charges that may be running, oldest first: whether the user confirmed each as
        a proposal, and when it was sent. A read-back drops everything sent before the state it
        proves."""
        self._release_attempts: dict[str, int] = {}
        self._sink = sink
        self._actuators: Mapping[str, Actuator] = MappingProxyType(dict(actuators or {}))
        self._modes: ModeProvider = modes if modes is not None else AllShadow()
        self.battery_revision = 0
        """Counts emergency stops and changes to shadow: a manual charge granted before the last
        one is void (ADR-0024)."""
        self._devices: DeviceLookup = devices if devices is not None else _no_device
        self._states: StateReader = states if states is not None else _no_state
        self._inputs: InputsProvider = inputs if inputs is not None else _no_inputs
        self._store: RuntimeStore = store if store is not None else MemoryRuntimeStore()
        self._settings = settings if settings is not None else ControlSettings()
        self._watchdog = watchdog if watchdog is not None else Watchdog(self._settings)
        self._tz = tz
        self._sleep: Sleeper = sleep if sleep is not None else _asyncio_sleep
        self._limiter = WriteRateLimiter(self._settings.min_write_interval_s)
        self._emergency_stop = False
        self._runtimes: dict[str, DeviceRuntime] = {}
        self._proposals: dict[str, Decision] = {}
        self._failures: dict[str, int] = {}
        self._site_tripped = False
        self._locks: dict[str, asyncio.Lock] = {}
        # Actions sent and not yet read back (the settle wait): the §14a sum counts them.
        self._writing: dict[str, Action] = {}
        # Set-point devices whose reported value differs from what SunCore sent, seen while an
        # echo could still explain it: judged again by `poll` once it no longer can.
        self._undecided: set[str] = set()
        # When the last write that did not fail was sent (a failed one replaces nothing).
        self._sent_ts: dict[str, datetime] = {}
        # Load increases let through against one GateInputs snapshot (key: its ts).
        self._claims_ts: datetime | None = None
        self._claims: dict[str, tuple[str | None, float]] = {}
        # Island and §14a history for the cool-down (G6); kept across a configuration change.
        self._grid_memory: GridMemory = (
            predecessor._grid_memory if predecessor is not None else GridMemory()
        )
        # Since when each charger has been observed not charging (E2, review 6-I M2).
        self._ev_idle_since: dict[str, datetime] = (
            dict(predecessor._ev_idle_since) if predecessor is not None else {}
        )

    # --- read-only views ----------------------------------------------------------

    @property
    def mode(self) -> OperatingMode:
        """The global operating mode as the provider reports it."""
        return self._modes.global_mode()

    def modes_of(self, device_id: str) -> ModeView:
        if device_id == INVERTER_ASSET_ID:
            mode = self._modes.inverter_mode()
            if self.inverter_mode_capped and mode.rank > OperatingMode.ASSISTED.rank:
                mode = OperatingMode.ASSISTED  # X6: at most assisted until verified
            return ModeView(self._modes.global_mode(), mode)
        if device_id == BATTERY_ASSET_ID:
            mode = self._modes.battery_mode()
            if self.battery_mode_capped and mode.rank > OperatingMode.ASSISTED.rank:
                mode = OperatingMode.ASSISTED
            return ModeView(self._modes.global_mode(), mode)
        modes = view(self._modes, device_id)
        device = self._devices(device_id)
        if (
            device is not None
            and behaviour_mode_capped(device)
            and modes.device_mode.rank > OperatingMode.ASSISTED.rank
        ):
            # Plan §0 decision 17: unverified vendor behaviour, not confirmed -> at most assisted.
            return ModeView(modes.global_mode, OperatingMode.ASSISTED)
        return modes

    @property
    def battery_mode_capped(self) -> bool:
        """The battery adapter has a hardware fallback that is not measured yet: at most
        assisted (ADR-0013 decision 6, plan §6 question 3)."""
        actuator = self._battery_actuator()
        return (
            actuator is not None
            and self._battery is not None
            and not self._battery.fallback_verified
            and BatteryCapability.HARDWARE_FALLBACK in actuator.capabilities
        )

    @property
    def battery(self) -> BatteryGateConfig | None:
        return self._battery

    @property
    def inverter_mode_capped(self) -> bool:
        """X6: the inverter limit runs at most assisted until ``inverter.limit_verified``."""
        return self._inverter is None or not self._inverter.verified

    @property
    def inverter(self) -> InverterGateConfig | None:
        return self._inverter

    def _inverter_actuator(self) -> InverterActuator | None:
        actuator = self._actuators.get(INVERTER_ASSET_ID)
        if self._inverter is None or not isinstance(actuator, InverterActuator):
            return None
        return actuator

    def _battery_actuator(self) -> BatteryActuator | None:
        actuator = self._actuators.get(BATTERY_ASSET_ID)
        if self._battery is None or not isinstance(actuator, BatteryActuator):
            return None
        return actuator

    @property
    def emergency_stopped(self) -> bool:
        return self._emergency_stop

    @property
    def asset_ids(self) -> frozenset[str]:
        """Assets with a registered actuator (never the actuators themselves)."""
        return frozenset(self._actuators)

    @property
    def settings(self) -> ControlSettings:
        return self._settings

    @property
    def watchdog(self) -> Watchdog:
        return self._watchdog

    def runtime_of(self, device_id: str) -> DeviceRuntime | None:
        return self._runtimes.get(device_id)

    def proposals(self) -> tuple[Decision, ...]:
        """Open (unexpired) assisted-mode proposals, oldest first."""
        self._prune_proposals(self._now())
        return tuple(self._proposals.values())

    def _prune_proposals(self, now: datetime) -> None:
        expired = [
            k
            for k, d in self._proposals.items()
            if d.expires_at is not None and now >= d.expires_at
        ]
        for key in expired:
            del self._proposals[key]

    # --- lifecycle ---------------------------------------------------------------

    async def recover(self, *, after_handover: bool = False) -> None:
        """Start-up: load the persisted runtime; release devices a crash left under control.

        A release that fails because HA is not connected yet leaves the device under
        control in the runtime; :meth:`connection_restored` releases it once online.

        ``after_handover``: this gate replaces one that :meth:`handover` stopped (a
        configuration change in the same process). A release that gate deferred for the
        device's minimum run/pause time stays deferred (:meth:`poll` executes it); everything
        else under control is released at once, and so is everything under an emergency stop.
        """
        self._end_window("recover")
        self._emergency_stop = await self._store.load_emergency_stop()
        for stored in await self._store.all_runtimes():
            runtime = self._current_identity(stored)
            self._runtimes[runtime.device_id] = runtime
            self._limiter.prime(runtime.device_id, runtime.last_write_ts)
        only: list[str] | None = None
        if after_handover and not self._emergency_stop:
            now = self._now()
            only = [
                d
                for d, rt in self._runtimes.items()
                if rt.release_due_ts is None or rt.release_due_ts <= now
            ]
        await self._release_all(REASON_RECOVERY, origin=Origin.SAFETY, only=only, reschedule=True)

    async def shutdown(self) -> None:
        """Release every device under control within ``release_deadline_s``."""
        self._end_window("shutdown")
        await self._release_all(
            REASON_SHUTDOWN, origin=Origin.SAFETY, deadline_s=self._settings.release_deadline_s
        )

    async def handover(self, keep: Collection[str]) -> None:
        """A configuration change replaces this gate: release without breaking protections.

        Devices in ``keep`` stay the same device in the new configuration (identity and
        control unchanged): their release respects the minimum run/pause time like a mode
        change (deferred and persisted, executed by the next gate after
        ``recover(after_handover=True)``), so a harmless edit (a rename, another device, the
        site) cannot short-cycle a compressor. Every other device under control is released at
        once: its entities or control changed, and only this gate's actuator knows how to
        restore its baseline. Both within ``release_deadline_s``. A release that fails (Home
        Assistant down) is not lost: the successor gate is built with ``predecessor=self`` and
        keeps this gate's actuator for that release only (``recover``, ``connection_restored``).
        """
        self._end_window("handover")
        kept = frozenset(keep)
        others = [d for d, rt in self._runtimes.items() if rt.under_control and d not in kept]
        deadline = self._settings.release_deadline_s
        await asyncio.gather(
            self._release_all(
                REASON_RECONFIGURED, origin=Origin.SAFETY, deadline_s=deadline, only=others
            ),
            self._release_all(
                REASON_RECONFIGURED,
                origin=Origin.SAFETY,
                deadline_s=deadline,
                urgent=False,
                only=kept,
            ),
        )

    async def emergency_stop(self) -> None:
        """Global "back to normal": persisted, works from any state, idempotent.

        Every intent is rejected until :meth:`clear_emergency_stop`; devices under
        control are released (baseline restored) within ``release_deadline_s``.
        """
        self._emergency_stop = True
        self.battery_revision += 1
        self._end_window("emergency_stop")
        await self._store.save_emergency_stop(True)
        await self._release_all(
            REASON_EMERGENCY_STOP,
            origin=Origin.USER,
            deadline_s=self._settings.release_deadline_s,
            reschedule=True,
        )

    async def clear_emergency_stop(self) -> None:
        """Clear the emergency stop; idempotent. Modes are unchanged (shadow stays shadow)."""
        self._emergency_stop = False
        await self._store.save_emergency_stop(False)

    async def sync_modes(self) -> None:
        """Call after the operating modes changed: devices that fell to shadow are released
        (deferred until their minimum run/pause time has elapsed)."""
        if self.modes_of(BATTERY_ASSET_ID).effective is OperatingMode.SHADOW:
            self.battery_revision += 1
        for device_id in list(self._runtimes):
            runtime = self._runtimes[device_id]
            if runtime.under_control and self.modes_of(device_id).effective is OperatingMode.SHADOW:
                await self.release_device(
                    device_id, REASON_MODE_SHADOW, origin=Origin.USER, urgent=False
                )

    async def poll(self) -> tuple[Decision, ...]:
        """Execute deferred releases whose protection time has elapsed (call every tick); renew
        or end the battery's lease (its heartbeat) and check a battery release (WP10)."""
        now = self._now()
        self._observe_grid()
        self._track_chargers(now)
        decisions: list[Decision] = []
        for device_id in list(self._runtimes):
            runtime = self._runtimes[device_id]
            if runtime.release_due_ts is None or now < runtime.release_due_ts:
                continue
            reason = (
                Reason(key=runtime.release_due_reason)
                if runtime.release_due_reason is not None
                else REASON_RELEASED
            )
            decisions.append(
                await self.release_device(device_id, reason, origin=Origin.SAFETY, backoff=True)
            )
        await self._judge_undecided(now)
        await self._give_back_owed(now)
        window_end = await self._window_expiry(now)
        if window_end is not None:
            decisions.append(window_end)
        if not self._emergency_stop:
            lease = await self._battery_lease(now)
            if lease is not None:
                decisions.append(lease)
            inverter = await self._inverter_lease(now)
            if inverter is not None:
                decisions.append(inverter)
        return tuple(decisions)

    # --- watchdog feed -------------------------------------------------------------------

    async def check_site(
        self, site: SiteConfig, samples: Mapping[str, Sample]
    ) -> tuple[Fault, ...]:
        """Run the site plausibility checks; a trip releases every device under control."""
        now = self._now()
        faults = self._watchdog.check_site(now, site, samples)
        await self._after_site_check(now, faults)
        return faults

    async def check_device(
        self, device_id: str, samples: Mapping[str, Sample], state: DeviceState | None
    ) -> tuple[Fault, ...]:
        """Run a device's checks; a trip releases that device.

        A missing or unavailable input is bridged for ``device_grace_s`` first (Phase 8): no
        fault is returned and nothing is released, but :meth:`_context` hands the grace to the
        invariants, which reject every load increase meanwhile (W1).
        """
        now = self._now()
        bridged = self._watchdog.grace_since(device_id)
        faults = self._watchdog.check_device(now, device_id, samples, state)
        self._log_grace(device_id, bridged, now, tripped=bool(faults))
        if faults:
            runtime = self._runtimes.get(device_id)
            # A release already deferred by an earlier tick stays scheduled; re-deferring it
            # every tick would only flood the decision log.
            if runtime is not None and runtime.under_control and not runtime.release_pending:
                await self.release_device(
                    device_id, faults[0].reason, origin=Origin.SAFETY, urgent=False, backoff=True
                )
        return faults

    def _log_grace(
        self, device_id: str, before: datetime | None, now: datetime, *, tripped: bool
    ) -> None:
        after = self._watchdog.grace_since(device_id)
        if before is None and after is not None:
            reason = self._watchdog.grace_reason(device_id)
            log.info(
                "safety.sensor_grace_started",
                device_id=device_id,
                entity_id=None if reason is None else reason.args.get("entity_id"),
                grace_s=self._settings.device_grace_s,
            )
        elif before is not None and after is None:
            log.info(
                "safety.sensor_grace_ended",
                device_id=device_id,
                tripped=tripped,
                bridged_s=round((now - before).total_seconds(), 1),
            )

    def begin_startup(self) -> None:
        """A connect: Home Assistant may still be starting (``Watchdog.begin_startup``)."""
        self._watchdog.begin_startup(self._now())

    def ha_running(self) -> None:
        """Home Assistant reports that it is running: the start-up grace ends."""
        now = self._now()
        if self._watchdog.startup_active(now):
            log.info("safety.startup_grace_ended", reason="running")
        self._watchdog.end_startup(now)

    def startup_active(self) -> bool:
        """Whether the start-up grace is running (everything is paused meanwhile)."""
        return self._watchdog.startup_active(self._now())

    async def connection_lost(self) -> None:
        """HA connection gone: everything pauses; nothing can be written, so no release."""
        self._watchdog.connection_lost(self._now())
        # PR 7-J: the window ends; a held test limit is released by ``connection_restored``.
        self._window = None
        self._site_tripped = True

    async def connection_restored(self) -> None:
        """Back online: release what was under control (the user may have changed things)."""
        self._watchdog.connection_restored(self._now())
        await self._release_all(
            REASON_CONNECTION_LOST, origin=Origin.SAFETY, urgent=False, reschedule=True
        )
        self._site_tripped = self._watchdog.state(SITE_SCOPE, self._now()) is ScopeState.SAFE

    async def _after_site_check(self, now: datetime, faults: tuple[Fault, ...]) -> None:
        tripped = self._watchdog.state(SITE_SCOPE, now) is ScopeState.SAFE
        if tripped and not self._site_tripped and faults:
            await self._release_all(faults[0].reason, origin=Origin.SAFETY, reschedule=True)
        self._site_tripped = tripped

    # --- overrides -----------------------------------------------------------------

    async def observe(
        self, device_id: str, observed: Action, *, context_id: str | None = None
    ) -> overrides.OverrideVerdict:
        """Feed an observed device state (from the cache) for override detection.

        Only configured devices are judged. A value that matches a write whose
        read-back had failed is a late confirmation: the write becomes ``last_written``
        and is logged as ``accepted`` (``safety.late_confirmed``), never as an override.
        """
        device = self._devices(device_id)
        if device is None:
            return overrides.NO_OVERRIDE
        if isinstance(observed, ChargeAction):
            self._track_idle(device_id, observed, self._now())
        async with self._lock(device_id):
            now = self._now()
            runtime = await self._runtime(device_id)
            if self._is_orphan(device_id, runtime):
                return overrides.NO_OVERRIDE  # another device's runtime: nothing to judge
            settle = self._settle_s(device)
            if overrides.pending_expired(runtime, now, settle):
                runtime = overrides.clear_pending(runtime)
                await self._save(runtime)
            verdict = overrides.judge(
                observed, runtime, now, settle_s=settle, context_id=context_id
            )
            self._note_undecided(device, runtime, observed, verdict, context_id)
            if verdict.late_confirm:
                await self._late_confirm(device, runtime, observed, now)
            elif verdict.override:
                updated = self._apply_override(device, runtime, verdict, now)
                # What the user left is what a release gives back: restoring the takeover
                # state would overwrite the user's own change (their temperature, their "off").
                updated = updated.model_copy(update={"baseline": observed, "baseline_ts": now})
                await self._save(updated)
                log.info(
                    "safety.override_detected",
                    device_id=device_id,
                    until=updated.override_until,
                    reason=verdict.reason.key if verdict.reason else None,
                )
            return verdict

    def _note_undecided(
        self,
        device: DeviceConfig,
        runtime: DeviceRuntime,
        observed: Action,
        verdict: overrides.OverrideVerdict,
        context_id: str | None,
    ) -> None:
        """The app reports a value once. One that is no override only because an echo may explain
        it is remembered, so that a user's change is not lost (review round 4, N1)."""
        undecided = (
            isinstance(device.control, SetpointControl)
            and runtime.under_control
            and not verdict.override
            and not verdict.late_confirm
            and not overrides.is_ours(context_id, runtime)
            and runtime.last_written is not None
            and not action_matches(runtime.last_written, observed)
        )
        if undecided:
            self._undecided.add(device.id)
        else:
            self._undecided.discard(device.id)

    async def _judge_undecided(self, now: datetime) -> None:
        """Judge the current value again once no write of SunCore's can explain it any more."""
        for device_id in tuple(self._undecided):
            device, actuator = self._devices(device_id), self._actuators.get(device_id)
            runtime = self._runtimes.get(device_id)
            if device is None or actuator is None or runtime is None or not runtime.under_control:
                self._undecided.discard(device_id)
                continue
            settle = self._settle_s(device)
            open_write = runtime.pending_action is not None and not overrides.pending_expired(
                runtime, now, settle
            )
            if device_id in self._writing or open_write or overrides.echoing(runtime, now, settle):
                continue
            observed = await actuator.read_back()
            if observed is not None:
                await self.observe(device_id, observed)

    async def _give_back_owed(self, now: datetime) -> None:
        """Write a set-point a release owed because the device was off, once it is on again."""
        for device_id in [d for d, rt in self._runtimes.items() if rt.owed_action is not None]:
            actuator = self._actuators.get(device_id)
            async with self._lock(device_id):
                runtime = self._runtimes[device_id]
                owed, left = runtime.owed_action, runtime.owed_from
                settled: dict[str, object] = {"owed_action": None, "owed_from": None}
                if owed is None:
                    continue
                if actuator is None or runtime.under_control or self._is_orphan(device_id, runtime):
                    await self._save(runtime.model_copy(update=settled))
                    continue
                if runtime.owed_retry_ts is not None and now < runtime.owed_retry_ts:
                    continue
                observed = await actuator.read_back()
                device = self._devices(device_id)
                late = runtime.released_ts is None or now - runtime.released_ts > timedelta(
                    seconds=overrides.pending_window_s(self._settle_s(device))
                )
                if not isinstance(observed, SetpointAction):  # off, or not readable
                    if late and (device is None or device.kind is not DeviceKind.HEAT_PUMP):
                        await self._save(runtime.model_copy(update=settled))
                    continue
                if action_matches(owed, observed) and not late:
                    continue  # the value from before the lift, or it is back: the window decides
                if left is None or not action_matches(left, observed):
                    # The user has set something else meanwhile, or the value is back already.
                    await self._save(runtime.model_copy(update=settled))
                    continue
                try:
                    await actuator.release(owed)
                except Exception as exc:
                    log.warning("safety.owed_release_failed", device_id=device_id, error=str(exc))
                    attempt = self._release_attempts.get(device_id, 0) + 1
                    self._release_attempts[device_id] = attempt
                    retry = now + timedelta(seconds=self._release_backoff_s(attempt))
                    await self._save(runtime.model_copy(update={"owed_retry_ts": retry}))
                    await self._decide_owed(device_id, now, observed, failed=True)
                    continue
                self._release_attempts.pop(device_id, None)
                settled |= {
                    "owed_retry_ts": None,
                    "last_write_ts": now,
                    "released_action": owed,
                    "released_ts": now,
                }
                await self._save(runtime.model_copy(update=settled))
                await self._decide_owed(device_id, now, observed, failed=False)

    async def _decide_owed(
        self, device_id: str, now: datetime, observed: Action, *, failed: bool
    ) -> None:
        await self._decide(
            Intent(
                id=f"owed:{device_id}:{now.isoformat()}",
                ts=now,
                asset_id=device_id,
                action=ReleaseAction(),
                reasons=(REASON_RELEASED,),
                origin=Origin.SAFETY,
            ),
            DecisionKind.FAILED if failed else DecisionKind.ACCEPTED,
            now,
            (REASON_RELEASE_FAILED if failed else REASON_RELEASED,),
            self.modes_of(device_id).effective,
            observed=observed,
        )

    async def _late_confirm(
        self, device: DeviceConfig, runtime: DeviceRuntime, observed: Action, now: datetime
    ) -> None:
        pending = runtime.pending_action
        assert pending is not None
        # The switch (if it was one) was recorded when the write was sent (``_write``).
        confirmed = overrides.confirm_pending(runtime)
        await self._save(confirmed)
        count = self._failures.get(device.id, 0)
        if count <= 1:
            self._failures.pop(device.id, None)
        else:
            self._failures[device.id] = count - 1
        await self._decide(
            Intent(
                id=f"late:{device.id}:{now.isoformat()}",
                ts=now,
                asset_id=device.id,
                action=pending,
                reasons=(REASON_LATE_CONFIRMED,),
                origin=Origin.SAFETY,
            ),
            DecisionKind.ACCEPTED,
            now,
            (REASON_LATE_CONFIRMED,),
            self.modes_of(device.id).effective,
            observed=observed,
        )

    async def hold(self, device_id: str, until: datetime | None) -> DeviceRuntime:
        """Explicit user override (boost / pause until); ``None`` holds until ``resume``."""
        async with self._lock(device_id):
            runtime = await self._runtime(device_id)
            updated = overrides.hold_until(runtime, until)
            await self._save(updated)
            return updated

    async def resume(self, device_id: str) -> DeviceRuntime:
        """ "Resume now": SunCore may control the device again."""
        async with self._lock(device_id):
            runtime = await self._runtime(device_id)
            updated = overrides.resume(runtime)
            await self._save(updated)
            return updated

    # --- proposals -----------------------------------------------------------------------

    async def confirm(self, intent_id: str) -> Decision | None:
        """Confirm an assisted-mode proposal: re-submit it as the user's intent."""
        proposal = self._proposals.pop(intent_id, None)
        if proposal is None:
            return None
        now = self._now()
        if proposal.expires_at is not None and now >= proposal.expires_at:
            return await self._decide(
                proposal.intent,
                DecisionKind.REJECTED,
                now,
                (REASON_PROPOSAL_EXPIRED,),
                proposal.mode,
            )
        current = self.modes_of(proposal.intent.asset_id).effective
        automatic_ask = current is OperatingMode.AUTOMATIC and self._setpoint_unverified(
            proposal.intent.action
        )
        if current is not OperatingMode.ASSISTED and not automatic_ask:
            # The proposal was made in assisted mode; a confirmation never acts under another one.
            return await self._decide(
                proposal.intent,
                DecisionKind.REJECTED,
                now,
                (REASON_PROPOSAL_MODE_CHANGED,),
                current,
            )
        intent = proposal.intent.model_copy(
            update={
                "origin": Origin.USER,
                "ts": now,
                "reasons": (*proposal.intent.reasons, REASON_CONFIRMED),
            }
        )
        return await self.submit(intent)

    def dismiss(self, intent_id: str) -> bool:
        return self._proposals.pop(intent_id, None) is not None

    # --- the gate ------------------------------------------------------------------------

    async def submit(self, intent: Intent) -> Decision:  # noqa: PLR0911, PLR0912 - one return per verdict
        """Judge one intent, emit the decision to the sink and return it."""
        now = self._now()
        self._prune_proposals(now)
        device_id = intent.asset_id
        mode = self.modes_of(device_id).effective
        if is_stale_intent(intent.ts, now, self._settings.intent_max_age_s):
            return await self._decide(
                intent, DecisionKind.REJECTED, now, (REASON_INTENT_STALE,), mode
            )
        if self._emergency_stop:
            return await self._decide(
                intent, DecisionKind.REJECTED, now, (REASON_EMERGENCY_STOP,), mode
            )
        not_supported = self._not_supported(intent)
        if not_supported is not None:
            return await self._decide(intent, DecisionKind.REJECTED, now, (not_supported,), mode)
        if isinstance(intent.action, BatteryAction) or device_id == BATTERY_ASSET_ID:
            return await self._submit_battery(intent, now, mode)
        if device_id == INVERTER_ASSET_ID:
            return await self._submit_inverter(intent, now, mode)
        current = await self._runtime(device_id)
        runtime = overrides.expire(current, now)
        if runtime is not current:  # only the expiry is saved, never a stale copy
            await self._save(runtime)
        runtime = await self._own_runtime(device_id, runtime)
        device = self._devices(device_id)
        if mode is OperatingMode.SHADOW:
            reasons: tuple[Reason, ...] = (REASON_SHADOW_MODE,)
            if device is not None and not isinstance(intent.action, ReleaseAction):
                reasons += evaluate(self._context(intent, device, runtime, now))
            return await self._decide(intent, DecisionKind.SHADOW, now, reasons, mode)
        pause = self._watchdog.pause_reason(device_id, now)
        if pause is not None:
            return await self._decide(intent, DecisionKind.REJECTED, now, (pause,), mode)
        held_back = self._held_back(intent, runtime)
        if held_back is not None:
            return await self._decide(intent, DecisionKind.REJECTED, now, (held_back,), mode)
        if runtime.is_held(now) and intent.origin is not Origin.USER:
            return await self._decide(
                intent,
                DecisionKind.HELD,
                now,
                (REASON_OVERRIDE_HELD,),
                mode,
                held_until=runtime.override_until,
            )
        if device is None:
            return await self._decide(
                intent, DecisionKind.REJECTED, now, (REASON_UNKNOWN_DEVICE,), mode
            )
        if isinstance(intent.action, ReleaseAction):
            return await self.release_device(
                device_id, REASON_RELEASED, origin=intent.origin, intent=intent
            )
        ctx = self._context(intent, device, runtime, now)
        violations = evaluate(ctx)
        if violations:
            return await self._decide(intent, DecisionKind.REJECTED, now, violations, mode)
        if mode is OperatingMode.ASSISTED and intent.origin is not Origin.USER:
            expires = now + timedelta(seconds=self._settings.proposal_ttl_s)
            decision = await self._decide(
                intent, DecisionKind.PROPOSED, now, (REASON_PROPOSED,), mode, expires_at=expires
            )
            self._proposals[intent.id] = decision
            return decision
        return await self._claimed_write(intent, device, runtime, now, mode, ctx)

    def _not_supported(self, intent: Intent) -> Reason | None:  # noqa: PLR0911
        """The rejection of an action kind or device family without invariants (6-B), if any.

        Checked before mode handling. A release always passes (it restores a baseline, and a
        device of these families is never taken over, so there is nothing to restore).
        """
        action = intent.action
        if action.kind in NOT_YET_SUPPORTED_KINDS:
            return REASON_NOT_SUPPORTED[action.kind]
        if isinstance(action, InverterLimitAction):
            # PR 6-G: judged only for the configured inverter adapter (X1-X6).
            if intent.asset_id != INVERTER_ASSET_ID or self._inverter_actuator() is None:
                return REASON_INVERTER_NOT_SUPPORTED
            return None
        if isinstance(action, ReleaseAction):
            return None
        if intent.asset_id == INVERTER_ASSET_ID:
            return REASON_INVERTER_NOT_SUPPORTED
        device = self._devices(intent.asset_id)
        if device is None:
            return None
        control = device.control
        if isinstance(action, ChargeAction) != isinstance(control, ChargerControl):
            # 6-I: a charger takes only ``charge`` actions, and only a charger takes them.
            return (
                REASON_CHARGE_NOT_CHARGER
                if isinstance(action, ChargeAction)
                else REASON_CHARGER_NEEDS_CHARGE
            )
        if isinstance(action, LoadpointAction) != isinstance(control, LoadpointControl):
            # 6-J: an evcc loadpoint takes only ``loadpoint`` actions, and only it takes them.
            return (
                REASON_LOADPOINT_NOT_LOADPOINT
                if isinstance(action, LoadpointAction)
                else REASON_LOADPOINT_NEEDS_LOADPOINT
            )
        if device.program is not None and device.program.start_method == "notify":
            # PR 6-L: a notify-only program has nothing SunCore may write.
            return REASON_PROGRAM_NOTIFY_ONLY
        return None

    async def _claimed_write(  # noqa: PLR0917
        self,
        intent: Intent,
        device: DeviceConfig,
        runtime: DeviceRuntime,
        now: datetime,
        mode: OperatingMode,
        ctx: InvariantContext,
    ) -> Decision:
        """Claim the increase before the first await, then write (review 3-B, G1).

        A concurrent intent judged against the same snapshot must see the increase. The
        claim is kept when the write is accepted and returned otherwise; a new snapshot
        (new ``GateInputs.ts``) starts from zero. Must be called without an ``await``
        between ``evaluate(ctx)`` and here.
        """
        claim_ts = self._claim(intent.id, power_delta_w(ctx))
        try:
            decision = await self._write(intent, device, runtime, now, mode)
        except BaseException:
            self._unclaim(intent.id, claim_ts)
            raise
        if decision.kind is not DecisionKind.ACCEPTED:
            self._unclaim(intent.id, claim_ts)
        return decision

    # --- battery (Phase 4 WP10, ADR-0013) --------------------------------------------------

    async def _submit_battery(  # noqa: PLR0911, PLR0912 - one return per verdict
        self, intent: Intent, now: datetime, mode: OperatingMode
    ) -> Decision:
        """The battery's path through the gate (same order as a device's, ADR-0013 invariants).

        Without a battery adapter (observe-only, no model) or for another asset id every
        battery action is rejected with ``safety.battery_not_supported`` - nothing is written.
        """
        actuator = self._battery_actuator()
        if actuator is None or intent.asset_id != BATTERY_ASSET_ID:
            return await self._decide(
                intent, DecisionKind.REJECTED, now, (REASON_BATTERY_NOT_SUPPORTED,), mode
            )
        current = await self._runtime(BATTERY_ASSET_ID)
        runtime = overrides.expire(current, now)
        if runtime is not current:
            await self._save(runtime)
        runtime = await self._own_runtime(BATTERY_ASSET_ID, runtime)
        action = intent.action
        if mode is OperatingMode.SHADOW:
            reasons: tuple[Reason, ...] = (REASON_SHADOW_MODE,)
            if isinstance(action, BatteryAction):
                baseline = (
                    runtime.baseline
                    if runtime.under_control
                    else await actuator.takeover_baseline()
                )
                reasons += evaluate_battery(
                    self._battery_context(
                        action, actuator, baseline, now, claimed_w=self._battery_claims_w()
                    )
                )
            return await self._decide(intent, DecisionKind.SHADOW, now, reasons, mode)
        pause = self._watchdog.pause_reason(BATTERY_SCOPE, now)
        if pause is not None:
            return await self._decide(intent, DecisionKind.REJECTED, now, (pause,), mode)
        held_back = self._held_back(intent, runtime)
        if held_back is not None:
            return await self._decide(intent, DecisionKind.REJECTED, now, (held_back,), mode)
        if runtime.is_held(now) and intent.origin is not Origin.USER:
            return await self._decide(
                intent,
                DecisionKind.HELD,
                now,
                (REASON_OVERRIDE_HELD,),
                mode,
                held_until=runtime.override_until,
            )
        if not isinstance(action, BatteryAction):
            if isinstance(action, ReleaseAction):
                return await self.release_device(
                    BATTERY_ASSET_ID, REASON_RELEASED, origin=intent.origin, intent=intent
                )
            return await self._decide(
                intent, DecisionKind.REJECTED, now, (REASON_BATTERY_NOT_SUPPORTED,), mode
            )
        refusal = actuator.refusal()
        if refusal is not None:
            return await self._decide(intent, DecisionKind.REJECTED, now, (refusal,), mode)
        observed = await actuator.read_back()
        if observed is None:
            return await self._decide(
                intent, DecisionKind.REJECTED, now, (REASON_STATE_UNKNOWN,), mode
            )
        if (
            runtime.under_control
            and (action.grid_charge_w or 0.0) > 0
            and self._charge_stopped(actuator, runtime, observed, now)
        ):
            # Before any write, also while the start is still unconfirmed: a charge that someone
            # stopped is let go, never started again.
            return await self._battery_let_go(actuator, runtime, observed, now, charging=True)
        baseline = runtime.baseline if runtime.under_control else await actuator.takeover_baseline()
        ctx = self._battery_context(
            action, actuator, baseline, now, claimed_w=self._battery_claims_w()
        )
        violations = evaluate_battery(ctx)
        if violations:
            return await self._decide(intent, DecisionKind.REJECTED, now, violations, mode)
        unverified = self._setpoint_unverified(action)
        confirmed = intent.origin is Origin.USER and REASON_CONFIRMED in intent.reasons
        fields = readable_fields(actuator.capabilities)
        held = runtime.last_written if runtime.under_control else None
        # A §3.5-style limit is in force only while SunCore keeps writing it: registers that
        # merely *show* the value (left by an earlier controller) are no reason to skip the
        # takeover (review 4-G, minor 6).
        foreign = (
            not runtime.under_control
            and BatteryCapability.HARDWARE_FALLBACK in actuator.capabilities
        )
        if (
            same_state(ctx.target, observed, fields)
            and not foreign
            and (not runtime.under_control or held == action)
        ):
            # Write only on change (B7): the battery already holds this state.
            if intent.origin is Origin.USER:  # but whose charge it is may have changed
                self._sent_charges = tuple(
                    (sent, confirmed if sent == action else agreed, ts)
                    for sent, agreed, ts in self._sent_charges
                )
            return await self._decide(
                intent, DecisionKind.REJECTED, now, (REASON_BATTERY_NO_CHANGE,), mode
            )
        # The controller marks a manual charge as the user's; if the permission ended meanwhile,
        # an unverified charge needs the user's confirmation like any planned one.
        asked = intent.origin is Origin.USER and (
            not unverified or confirmed or manual_grant(ctx) is not None
        )
        if (mode is OperatingMode.ASSISTED or unverified) and not asked:
            expires = now + timedelta(seconds=self._settings.proposal_ttl_s)
            decision = await self._decide(
                intent, DecisionKind.PROPOSED, now, (REASON_PROPOSED,), mode, expires_at=expires
            )
            self._proposals[intent.id] = decision
            return decision
        return await self._claimed_battery_write(intent, action, actuator, now, mode, ctx)

    async def _claimed_battery_write(  # noqa: PLR0917
        self,
        intent: Intent,
        action: BatteryAction,
        actuator: BatteryActuator,
        now: datetime,
        mode: OperatingMode,
        ctx: BatteryContext,
    ) -> Decision:
        """Claimed like a device's increase (:meth:`_claimed_write`): one judged against the same
        snapshot must see the import this causes. The held state and its lease are judged on
        measurements alone."""
        claim_ts = self._claim(intent.id, added_import_w(ctx), owner=BATTERY_ASSET_ID)
        try:
            decision = await self._battery_write(intent, action, actuator, now, mode)
        except BaseException:
            self._unclaim(intent.id, claim_ts)
            raise
        if decision.kind is not DecisionKind.ACCEPTED:
            self._unclaim(intent.id, claim_ts)
        return decision

    def _battery_claims_w(self) -> float:
        return self._claimed_w(but=BATTERY_ASSET_ID)

    def _setpoint_unverified(self, action: Action) -> bool:
        """ADR-0024 decision 7: until the user saw a charge end without SunCore (inverter timeout
        or charge target), none is started on the plan's word alone, whatever the mode."""
        return (
            isinstance(action, BatteryAction)
            and (action.grid_charge_w or 0.0) > 0
            and self._battery is not None
            and not self._battery.setpoint_verified
        )

    def _note_sent_charge(self, intent: Intent, action: BatteryAction, now: datetime) -> None:
        """Remember an unverified charge right before its write. SunCore's own repeat of a held
        charge keeps the user's word on it."""
        if not self._setpoint_unverified(action):
            return
        agreed = (
            REASON_CONFIRMED in intent.reasons
            if intent.origin is Origin.USER
            else self._charge_agreed(action)
        )
        others = tuple(entry for entry in self._sent_charges if entry[0] != action)
        self._sent_charges = (*others, (action, agreed, now))

    def _note_proven(self, action: BatteryAction) -> None:
        """The read-back showed ``action``: charges sent before it are over, later ones are not."""
        if (action.grid_charge_w or 0.0) <= 0:
            self._sent_charges = ()
            return
        sent = [charge for charge, _, _ in self._sent_charges]
        if action in sent:
            self._sent_charges = self._sent_charges[sent.index(action) :]

    def _charge_agreed(self, action: BatteryAction) -> bool:
        """The user confirmed this unverified charge and every other one that may be running."""
        return any(sent == action for sent, _, _ in self._sent_charges) and all(
            agreed for _, agreed, _ in self._sent_charges
        )

    def _battery_live(self) -> BatteryLive:
        inputs = self._inputs()
        if inputs is None or inputs.ts is None:
            return BatteryLive()
        max_age = timedelta(seconds=self._settings.inputs_max_age_ticks * self._settings.tick_s)
        if self._now() - inputs.ts > max_age:
            return BatteryLive()  # stale inputs count as unknown
        return BatteryLive.of(inputs.flows)

    def _battery_context(
        self,
        requested: BatteryAction,
        actuator: BatteryActuator,
        baseline: Action | None,
        now: datetime,
        *,
        claimed_w: float = 0.0,
    ) -> BatteryContext:
        config = self._battery
        assert config is not None
        base = baseline if isinstance(baseline, BatteryAction) else None
        ranges = actuator.ranges()
        try:
            plan = config.plan(now)
        except Exception:
            log.exception("safety.battery_plan_failed")
            plan = None
        band, fresh = (None, False) if plan is None else plan_band(plan, now)
        try:
            price = config.import_price(now)
        except Exception:
            log.exception("safety.battery_price_failed")
            price = None
        inputs = self._inputs() or GateInputs()
        return BatteryContext(
            requested=requested,
            target=quantise(resolve_battery_action(requested, base), ranges, base),
            capabilities=actuator.capabilities,
            ranges=ranges,
            model=config.model,
            reserve_pct=config.reserve_pct,
            live=self._battery_live(),
            band=band,
            plan_fresh=fresh,
            policy=config.policy,
            import_price=price,
            tz=self._tz,
            import_limit_w=inputs.import_limit_w,
            reserve_w=self._settings.reserve_w,
            now=now,
            baseline=base,
            grid=self._grid_safety(inputs, now, None),
            ev_lock=self._ev_lock(now),
            manual=self._manual_charge(config, now),
            phases=self._phase_guard(config),
            claimed_w=claimed_w,
        )

    @staticmethod
    def _manual_charge(config: BatteryGateConfig, now: datetime) -> ManualCharge | None:
        try:
            return config.manual(now)
        except Exception:
            log.exception("safety.battery_manual_failed")
            return None

    @staticmethod
    def _phase_guard(config: BatteryGateConfig) -> PhaseGuard | None:
        try:
            return config.phases()
        except Exception:
            log.exception("safety.battery_phases_failed")
            return PhaseGuard(limit_a=0.0, currents_a=None)  # unknown: no grid charging

    async def _battery_write(  # noqa: PLR0911, PLR0912, PLR0915 - one return per verdict
        self,
        intent: Intent,
        requested: BatteryAction,
        actuator: BatteryActuator,
        now: datetime,
        mode: OperatingMode,
    ) -> Decision:
        """Takeover (hardware fallback first, then the baseline), judge again, write, read back.

        The settle wait after arming the hardware fallback runs **outside** the gate lock, so an
        emergency stop or release is never delayed by it; everything that may have changed in
        that wait (mode, emergency stop, watchdog, the invariants) is judged again under the
        lock right before ``apply()`` (review 4-G, minor 3).
        """
        config = self._battery
        assert config is not None
        failed: Reason | None = None
        context_id: str | None = None
        armed = False
        async with self._lock(BATTERY_ASSET_ID):
            runtime = self._runtimes.get(BATTERY_ASSET_ID) or DeviceRuntime(
                device_id=BATTERY_ASSET_ID
            )
            blocked = self._blocked(intent, runtime, now)
            if blocked is not None:
                return await self._decide(intent, DecisionKind.REJECTED, now, (blocked,), mode)
            previous_slot = self._limiter.last_write(BATTERY_ASSET_ID)
            if not self._limiter.try_acquire(BATTERY_ASSET_ID, now):
                return await self._decide(
                    intent,
                    DecisionKind.REJECTED,
                    now,
                    (self._rate_limited(BATTERY_ASSET_ID, now),),
                    mode,
                )
            if not runtime.under_control and not actuator.prepared():
                # Kostal §3.5: the fallback registers are written and read back before the
                # first limit; otherwise nothing else is written (ADR-0013 decision 5).
                armed = True
                try:
                    await actuator.arm_fallback()
                except Exception as exc:
                    log.warning("safety.battery_fallback_failed", error=str(exc)[:200])
                    failed = REASON_WRITE_FAILED
                await self._save(runtime.model_copy(update={"last_write_ts": now}))
        if failed is None and armed:
            await self._sleep(actuator.settle_s)
        async with self._lock(BATTERY_ASSET_ID):
            runtime = self._runtimes.get(BATTERY_ASSET_ID) or DeviceRuntime(
                device_id=BATTERY_ASSET_ID
            )
            took_over = False
            if failed is None:
                blocked = self._blocked(intent, runtime, now)
                if blocked is None:
                    blocked = actuator.refusal()
                if blocked is not None:
                    if not armed:
                        self._limiter.release_slot(BATTERY_ASSET_ID, previous_slot)
                    return await self._decide(intent, DecisionKind.REJECTED, now, (blocked,), mode)
            if failed is None and not runtime.under_control:
                if not actuator.prepared():
                    failed = REASON_BATTERY_FALLBACK_UNCONFIRMED
                else:
                    baseline = await actuator.takeover_baseline()
                    if baseline is None:
                        if not armed:
                            self._limiter.release_slot(BATTERY_ASSET_ID, previous_slot)
                        return await self._decide(
                            intent, DecisionKind.REJECTED, now, (REASON_STATE_UNKNOWN,), mode
                        )
                    runtime = runtime.model_copy(
                        update={
                            "baseline": baseline,
                            "baseline_ts": now,
                            "identity": config.identity,
                            "attempted": (),
                            "adapter_memory": actuator.memory(),
                        }
                    )
                    took_over = True
                    # A charge sent just before the last release may still start.
                    self._sent_charges = tuple(
                        entry for entry in self._sent_charges if now - entry[2] < _LATE_START
                    )
            if failed is None:
                ctx = self._battery_context(
                    requested,
                    actuator,
                    runtime.baseline,
                    now,
                    claimed_w=self._battery_claims_w(),
                )
                violations = evaluate_battery(ctx)
                if violations:
                    # Judged again right before the write: something changed meanwhile.
                    if not armed:
                        self._limiter.release_slot(BATTERY_ASSET_ID, previous_slot)
                    return await self._decide(intent, DecisionKind.REJECTED, now, violations, mode)
                # Every target SunCore sends is remembered (and saved) *before* the write: a
                # write that lands late or only in part is never taken for the user's own
                # state by a release (review 4-G re-check).
                if took_over or ctx.target not in runtime.attempted:
                    if ctx.target not in runtime.attempted:
                        runtime = runtime.model_copy(
                            update={"attempted": (*runtime.attempted, ctx.target)}
                        )
                    await self._save(runtime)
                self._note_sent_charge(intent, requested, now)
                if (requested.grid_charge_w or 0.0) > 0:
                    # Saved before the write, so a restart in the settle wait still knows it.
                    runtime = runtime.model_copy(update={"unseen_charge_ts": now})
                    await self._save(runtime)
                written = intent.model_copy(update={"action": ctx.target})
                try:
                    context_id = await actuator.apply(written)
                except Exception as exc:
                    log.warning("safety.battery_write_failed", error=str(exc)[:200])
                    failed = REASON_WRITE_FAILED
                # A failed write may have reached part of the entities: it is pending, so a
                # release never mistakes SunCore's partial state for the user's (review B1).
                update: dict[str, object] = {"last_write_ts": now}
                if failed is not None:
                    update.update({"pending_action": requested, "pending_ts": now})
                runtime = runtime.model_copy(update=update)
                await self._save(runtime)
        if failed is not None:
            await self._count_failure(BATTERY_ASSET_ID, now)
            return await self._decide(intent, DecisionKind.FAILED, now, (failed,), mode)
        await self._sleep(actuator.settle_s)
        observed = await actuator.read_back()
        return await self._battery_confirm(
            intent, requested, actuator, now, observed=observed, context_id=context_id, mode=mode
        )

    async def _battery_confirm(
        self,
        intent: Intent,
        requested: BatteryAction,
        actuator: BatteryActuator,
        now: datetime,
        *,
        observed: Action | None,
        context_id: str | None,
        mode: OperatingMode,
    ) -> Decision:
        """Read-back after the settle wait (mandatory: both Kostal paths fail silently)."""
        after = self._now()
        mismatch = False
        async with self._lock(BATTERY_ASSET_ID):
            runtime = self._runtimes.get(BATTERY_ASSET_ID)
            if runtime is None or not runtime.under_control:
                return await self._decide(
                    intent,
                    DecisionKind.FAILED,
                    after,
                    (REASON_SUPERSEDED,),
                    mode,
                    observed=observed,
                )
            base = runtime.baseline if isinstance(runtime.baseline, BatteryAction) else None
            target = quantise(resolve_battery_action(requested, base), actuator.ranges(), base)
            if not same_state(target, observed, readable_fields(actuator.capabilities)):
                mismatch = True
                runtime = runtime.model_copy(
                    update={
                        "last_write_context_id": context_id,
                        "pending_action": requested,
                        "pending_ts": now,
                    }
                )
            else:
                self._failures.pop(BATTERY_ASSET_ID, None)
                self._note_proven(requested)
                runtime = runtime.model_copy(
                    update={
                        "last_written": requested,
                        "last_write_context_id": context_id,
                        "pending_action": None,
                        "pending_ts": None,
                    }
                )
                if (requested.grid_charge_w or 0.0) > 0:
                    # Only seeing the charge itself proves that it started: another state that
                    # reads back says nothing about a start still on its way.
                    runtime = runtime.model_copy(update={"unseen_charge_ts": None})
                # The write itself was the first beat: the next one is due ``heartbeat_s`` after the
                # write, not after the read-back (the inverter's timer started at the write).
                self._battery_beat = now
            await self._save(runtime)
        if mismatch:
            await self._count_failure(BATTERY_ASSET_ID, after)
            return await self._decide(
                intent,
                DecisionKind.FAILED,
                after,
                (REASON_READBACK_MISMATCH,),
                mode,
                observed=observed,
            )
        return await self._decide(
            intent, DecisionKind.ACCEPTED, after, intent.reasons, mode, observed=observed
        )

    async def _battery_lease(self, now: datetime) -> Decision | None:  # noqa: PLR0912
        """Every tick while SunCore holds battery limits (ADR-0013 decision 5, B7).

        The lease ends - and the baseline is restored - when the mode fell to shadow, the
        watchdog paused the battery or the site, the controller's inputs are stale, or any
        battery invariant no longer holds for the held state (the plan interval ended or is no
        longer fresh, the price left the policy, the SoC reached the maximum, the import limit
        would break). A change of the limits outside SunCore is a manual override: SunCore lets
        go without writing and holds off per the default override policy. While the lease holds,
        an adapter with a heartbeat re-writes the held state every ``heartbeat_s``.
        """
        actuator = self._battery_actuator()
        runtime = self._runtimes.get(BATTERY_ASSET_ID)
        if (
            actuator is None
            or runtime is None
            or not runtime.under_control
            or runtime.release_pending
            or self._is_orphan(BATTERY_ASSET_ID, runtime)
        ):
            return None
        held = runtime.last_written or runtime.pending_action
        if not isinstance(held, BatteryAction):
            return None
        reason: Reason | None = None
        if self.modes_of(BATTERY_ASSET_ID).effective is OperatingMode.SHADOW:
            reason = REASON_MODE_SHADOW
        if reason is None:
            reason = self._watchdog.pause_reason(BATTERY_SCOPE, now)
        inputs = self._inputs()
        max_age = timedelta(seconds=self._settings.inputs_max_age_ticks * self._settings.tick_s)
        if reason is None and (inputs is None or inputs.ts is None or now - inputs.ts > max_age):
            reason = REASON_BATTERY_INPUTS_STALE
        if reason is None:
            # The adapter's precondition went away (Kostal 1080, register 5): no heartbeat into
            # a refusing inverter - the lease ends with that reason (review 4-G, minor 2).
            reason = actuator.refusal()
        if reason is None:
            ctx = self._battery_context(held, actuator, runtime.baseline, now)
            granted = manual_grant(ctx) is not None and grid_charge_w(ctx) > 0
            if self._setpoint_unverified(held) and not granted and not self._charge_agreed(held):
                # The manual charge ended: a plan that wants to go on charging has to ask first.
                # Behind an unproven write an earlier charge may still be running, so the user must
                # have confirmed every one of them.
                reason = REASON_BATTERY_PLAN_ENDED
            elif (
                (ctx.band is None or not ctx.plan_fresh)
                and not (ctx.ev_lock and is_discharge_lock(ctx))
                and not granted
            ):
                # ADR-0013 5B: every held state - also one that cannot cause import - is held
                # only while a fresh plan interval covers it (review 4-G, minor 8). PR 6-I: a
                # discharge lock is also held while an EV may draw grid power (E6).
                reason = REASON_BATTERY_PLAN_ENDED
            else:
                violations = lease_violations(ctx)
                reason = violations[0] if violations else None
        if reason is None:
            reason = self._pending_charge_ended(actuator, runtime, now)
        if reason is not None:
            return await self.release_device(BATTERY_ASSET_ID, reason, origin=Origin.SAFETY)
        if runtime.pending_action is None and runtime.last_written is not None:
            override = await self._battery_override(actuator, runtime, now)
            if override is not None:
                return override
        heartbeat = actuator.heartbeat_s
        if (
            heartbeat is not None
            and runtime.last_written is not None
            and (
                self._battery_beat is None
                or (now - self._battery_beat).total_seconds() >= heartbeat
            )
        ):
            self._battery_beat = now
            try:
                await actuator.keep_alive()
            except Exception as exc:
                log.warning("safety.battery_heartbeat_failed", error=str(exc)[:200])
                await self._count_failure(BATTERY_ASSET_ID, now)
        return None

    def _pending_charge_ended(
        self, actuator: BatteryActuator, runtime: DeviceRuntime, now: datetime
    ) -> Reason | None:
        """Why a charge whose write was never read back has to be released (``None`` = it may
        stay). It may still start late or have started in part, while the lease judges the older
        confirmed state, for example a discharge lock."""
        pending = runtime.pending_action
        if not isinstance(pending, BatteryAction) or runtime.last_written is None:
            return None  # without a confirmed state the lease has judged the pending one itself
        ctx = self._battery_context(pending, actuator, runtime.baseline, now)
        if grid_charge_w(ctx) <= 0:
            return None
        if manual_grant(ctx) is None and (
            (self._setpoint_unverified(pending) and not self._charge_agreed(pending))
            or ctx.band is None
            or not ctx.plan_fresh
        ):
            return REASON_BATTERY_PLAN_ENDED
        violations = lease_violations(ctx)
        return violations[0] if violations else None

    async def _battery_override(
        self, actuator: BatteryActuator, runtime: DeviceRuntime, now: datetime
    ) -> Decision | None:
        """The held limits changed after the settle time: the user's change lets go (no write);
        SunCore's own older state is replaced by the held one again (or released)."""
        last = runtime.last_write_ts
        if last is None or (now - last).total_seconds() < 2 * actuator.settle_s:
            return None
        held = runtime.last_written
        assert isinstance(held, BatteryAction)
        base = runtime.baseline if isinstance(runtime.baseline, BatteryAction) else None
        target = quantise(resolve_battery_action(held, base), actuator.ranges(), base)
        observed = await actuator.read_back()
        fields = readable_fields(actuator.capabilities)
        if observed is None or same_state(target, observed, fields):
            return None
        # A confirmed charge that reads 0 was stopped by the user or the integration. 0 is also
        # the baseline, but it is no late write of SunCore: never start the charge again.
        charging = (held.grid_charge_w or 0.0) > 0
        stopped = charging and isinstance(observed, BatteryAction) and observed.grid_charge_w == 0
        own = self._own_targets(runtime)
        if not stopped and not user_changed_fields(observed, runtime.baseline, own, fields):
            # Only SunCore's own earlier values (a late-landing write): no override. The battery
            # runs a state the lease does not judge, so the held state is written again through
            # the evaluated write path (B1-B9 on the current inputs, read-back); if that is not
            # accepted, the battery is released (review 4-G approval, minor 2).
            log.info("safety.battery_own_state_late", observed=observed.model_dump())
            return await self._restore_held(actuator, held, now)
        return await self._battery_let_go(actuator, runtime, observed, now, charging=charging)

    @staticmethod
    def _charge_stopped(
        actuator: BatteryActuator, runtime: DeviceRuntime, observed: Action, now: datetime
    ) -> bool:
        """A charge whose start went through completely reads 0 although its settle time is over
        (adapters that hold state in Home Assistant; polled registers may simply lag)."""
        last = runtime.last_write_ts
        return (
            BatteryCapability.HARDWARE_FALLBACK not in actuator.capabilities
            and actuator.charging()
            and isinstance(observed, BatteryAction)
            and observed.grid_charge_w == 0
            and last is not None
            and (now - last).total_seconds() >= 2 * actuator.settle_s
        )

    async def _battery_let_go(
        self,
        actuator: BatteryActuator,
        runtime: DeviceRuntime,
        observed: Action,
        now: datetime,
        *,
        charging: bool,
    ) -> Decision:
        """Someone else changed the battery: SunCore holds off and stops controlling it."""
        fields = readable_fields(actuator.capabilities)
        users = user_changed_fields(observed, runtime.baseline, self._own_targets(runtime), fields)
        wanted = restore_target(runtime.baseline, observed, users)
        leftover = charging or not same_state(wanted, observed, fields)
        if leftover and BatteryCapability.HARDWARE_FALLBACK not in actuator.capabilities:
            # ADR-0024: the entities keep what SunCore wrote (power, target SoC, a discharge
            # lock). It must not stay behind when only another field was changed, so this
            # override is a release; the fields the user changed are kept.
            async with self._lock(BATTERY_ASSET_ID):
                until = overrides.resume_at(_DEFAULT_POLICY, now, self._tz)
                await self._save(overrides.hold_until(runtime, until))
            log.info("safety.battery_override", until=until)
            return await self.release_device(BATTERY_ASSET_ID, REASON_BATTERY_OVERRIDE)
        async with self._lock(BATTERY_ASSET_ID):
            until = overrides.resume_at(_DEFAULT_POLICY, now, self._tz)
            released = overrides.hold_until(runtime, until).model_copy(
                update={
                    "baseline": None,
                    "baseline_ts": None,
                    "last_written": None,
                    "pending_action": None,
                    "pending_ts": None,
                    "attempted": (),
                }
            )
            await self._save(released)
            actuator.forget()
        self._battery_beat = None
        log.info("safety.battery_override", until=until)
        return await self._decide(
            Intent(
                id=f"override:{BATTERY_ASSET_ID}:{now.isoformat()}",
                ts=now,
                asset_id=BATTERY_ASSET_ID,
                action=observed,
                reasons=(REASON_BATTERY_OVERRIDE,),
                origin=Origin.SAFETY,
            ),
            DecisionKind.HELD,
            now,
            (REASON_BATTERY_OVERRIDE,),
            self.modes_of(BATTERY_ASSET_ID).effective,
            held_until=until,
            observed=observed,
        )

    async def check_battery(self, flows: FlowSnapshot | None) -> Reason | None:
        """B8: the battery watch on this tick's flows; a fault pauses battery control and
        releases the battery (the site watchdog covers missing and implausible values)."""
        config = self._battery
        if config is None or self._battery_actuator() is None:
            return None
        now = self._now()
        capacity = None if config.model is None else config.model.capacity_wh
        held = self._runtimes.get(BATTERY_ASSET_ID)
        action = None if held is None or not held.under_control else held.last_written
        commanded = action.grid_charge_w if isinstance(action, BatteryAction) else None
        reason = self._battery_watch.check(now, BatteryLive.of(flows), capacity, commanded)
        faults = self._watchdog.report(BATTERY_SCOPE, () if reason is None else (reason,), now)
        if faults:
            runtime = self._runtimes.get(BATTERY_ASSET_ID)
            if runtime is not None and runtime.under_control and not runtime.release_pending:
                await self.release_device(BATTERY_ASSET_ID, faults[0].reason, origin=Origin.SAFETY)
        return reason

    # --- inverter limit (PR 6-G, ADR-0018 decision 3) ---------------------------------------

    async def _submit_inverter(  # noqa: PLR0911 - one return per verdict
        self, intent: Intent, now: datetime, mode: OperatingMode
    ) -> Decision:
        """The inverter limit's path through the gate (same order as a device's, X1-X6).

        ``_not_supported`` already rejected every limit without an adapter and every other
        action kind for the asset; a release always passes (it restores the user's limit).
        """
        actuator = self._inverter_actuator()
        current = await self._runtime(INVERTER_ASSET_ID)
        runtime = overrides.expire(current, now)
        if runtime is not current:
            await self._save(runtime)
        runtime = await self._own_runtime(INVERTER_ASSET_ID, runtime)
        action = intent.action
        if mode is OperatingMode.SHADOW:
            reasons: tuple[Reason, ...] = (REASON_SHADOW_MODE,)
            if isinstance(action, InverterLimitAction) and actuator is not None:
                baseline = (
                    as_limit(runtime.baseline)
                    if runtime.under_control
                    else as_limit(await actuator.read_back())
                )
                reasons += evaluate_inverter(
                    self._inverter_context(action, actuator, baseline, now, intent)
                )
            return await self._decide(intent, DecisionKind.SHADOW, now, reasons, mode)
        pause = self._watchdog.pause_reason(INVERTER_SCOPE, now)
        if pause is not None:
            return await self._decide(intent, DecisionKind.REJECTED, now, (pause,), mode)
        held_back = self._held_back(intent, runtime)
        if held_back is not None:
            return await self._decide(intent, DecisionKind.REJECTED, now, (held_back,), mode)
        if runtime.is_held(now) and intent.origin is not Origin.USER:
            return await self._decide(
                intent,
                DecisionKind.HELD,
                now,
                (REASON_OVERRIDE_HELD,),
                mode,
                held_until=runtime.override_until,
            )
        if not isinstance(action, InverterLimitAction) or actuator is None:
            return await self.release_device(
                INVERTER_ASSET_ID, REASON_RELEASED, origin=intent.origin, intent=intent
            )
        refusal = actuator.refusal()
        if refusal is not None:
            return await self._decide(intent, DecisionKind.REJECTED, now, (refusal,), mode)
        observed = as_limit(await actuator.read_back())
        if observed is None:
            return await self._decide(
                intent, DecisionKind.REJECTED, now, (REASON_STATE_UNKNOWN,), mode
            )
        baseline = as_limit(runtime.baseline) if runtime.under_control else observed
        violations = evaluate_inverter(
            self._inverter_context(action, actuator, baseline, now, intent)
        )
        if violations:
            return await self._decide(intent, DecisionKind.REJECTED, now, violations, mode)
        held = as_limit(runtime.last_written) if runtime.under_control else None
        if same_limit(action, observed) and (not runtime.under_control or same_limit(held, action)):
            # Write only on change (X4): the inverter already shows this limit.
            return await self._decide(
                intent, DecisionKind.REJECTED, now, (REASON_INVERTER_NO_CHANGE,), mode
            )
        if mode is OperatingMode.ASSISTED and intent.origin is not Origin.USER:
            expires = now + timedelta(seconds=self._settings.proposal_ttl_s)
            decision = await self._decide(
                intent, DecisionKind.PROPOSED, now, (REASON_PROPOSED,), mode, expires_at=expires
            )
            self._proposals[intent.id] = decision
            return decision
        return await self._inverter_write(intent, action, actuator, now, mode)

    def _inverter_live(self, now: datetime) -> tuple[InverterLive, GateInputs]:
        inputs = self._inputs() or GateInputs()
        max_age = timedelta(seconds=self._settings.inputs_max_age_ticks * self._settings.tick_s)
        fresh = inputs.ts is not None and now - inputs.ts <= max_age
        # PR 7-J: the window is the gate's own; whatever a provider passes is replaced.
        inputs = replace(inputs, verification_window=self._active_window(now))
        return InverterLive.of(inputs.flows, fresh=fresh), inputs

    def _inverter_context(
        self,
        requested: InverterLimitAction,
        actuator: InverterActuator,
        baseline: InverterLimitAction | None,
        now: datetime,
        intent: Intent | None = None,
    ) -> InverterContext:
        """The context of one limit; ``intent`` only for a new write (the X3 waiver looks at
        its origin and id; a lease renewal has none and is never waived)."""
        config = self._inverter
        assert config is not None
        if config.verified and (self._window is not None or self._window_held is not None):
            # A verification re-test questions the stored semantics: X2 reads the limit as an
            # AC limit again, for the test write and for the lease of what it wrote (CS F1).
            config = replace(config, verified=False)
        live, inputs = self._inverter_live(now)
        return InverterContext(
            requested=requested,
            config=config,
            live=live,
            baseline=baseline,
            limit_range=actuator.limit_range(),
            headroom_w=inputs.export_headroom_w if live.fresh else None,
            grid_state=inputs.grid_state,
            origin=None if intent is None else intent.origin,
            intent_id=None if intent is None else intent.id,
            window=inputs.verification_window if intent is not None else None,
            now=now,
        )

    # --- verification window (PR 7-J, ADR-0018 addendum) -----------------------------------

    @property
    def verification_window(self) -> VerificationWindow | None:
        """The open verification window (``None`` = none, or it expired)."""
        return self._active_window(self._now())

    def _active_window(self, now: datetime) -> VerificationWindow | None:
        """The window the X3 waiver may use now: open, not expired, no emergency stop, an
        inverter adapter and the inverter asset effectively assisted."""
        window = self._window
        if (
            window is None
            or not window.active(now)
            or self._emergency_stop
            or self._inverter_actuator() is None
            or self.modes_of(INVERTER_ASSET_ID).effective is not OperatingMode.ASSISTED
        ):
            return None
        return window

    def open_verification_window(self, window: VerificationWindow) -> Reason | None:
        """Open the verification window (the verification procedure only; ``None`` = opened).

        Refused during an emergency stop, without an inverter adapter, unless the inverter asset
        is effectively assisted, for a window that is not open now, and while another window is
        open. Never persisted: a restart starts without a window.
        """
        now = self._now()
        if self._emergency_stop:
            return REASON_EMERGENCY_STOP
        if self._inverter_actuator() is None:
            return REASON_INVERTER_NOT_SUPPORTED
        if self.modes_of(INVERTER_ASSET_ID).effective is not OperatingMode.ASSISTED:
            return REASON_VERIFY_NOT_ASSISTED
        if not window.active(now):
            return REASON_VERIFY_WINDOW_INVALID
        current = self._window
        if current is not None and current.active(now):
            # Also the same id: re-opening would extend a window past its 600 s (CS F4).
            return REASON_VERIFY_WINDOW_BUSY
        self._window = window
        log.info(
            "safety.verification_window_opened",
            window=window.id,
            expires_at=window.expires_at.isoformat(),
            lowest=window.lowest.model_dump(exclude_none=True),
        )
        return None

    def close_verification_window(self, window_id: str) -> None:
        """Close the window (pass, fail, abort). A limit still held from it is released by the
        next :meth:`poll` (``safety.verification_window_closed``)."""
        if self._window is not None and self._window.id == window_id:
            self._window = None
            log.info("safety.verification_window_closed", window=window_id)

    def _end_window(self, why: str) -> None:
        if self._window is not None:
            log.info("safety.verification_window_closed", window=self._window.id, why=why)
        self._window = None
        self._window_held = None

    async def _window_expiry(self, now: datetime) -> Decision | None:
        """A limit written under a window that is closed or expired now is given back."""
        held = self._window_held
        if held is None:
            return None
        window = self._active_window(now)
        if window is not None and window.id == held:
            return None
        self._window_held = None
        if self._window is not None and self._window.id == held:
            self._window = None  # expired (or no longer assisted): over for good
        runtime = self._runtimes.get(INVERTER_ASSET_ID)
        if runtime is None or not runtime.under_control or runtime.release_pending:
            return None
        return await self.release_device(
            INVERTER_ASSET_ID, REASON_VERIFY_WINDOW_CLOSED, origin=Origin.SAFETY
        )

    async def _inverter_write(  # noqa: PLR0911, PLR0912, PLR0915 - one return per verdict
        self,
        intent: Intent,
        requested: InverterLimitAction,
        actuator: InverterActuator,
        now: datetime,
        mode: OperatingMode,
    ) -> Decision:
        """Takeover (the user's own limit is the baseline), judge again, write, read back."""
        config = self._inverter
        assert config is not None
        failed = False
        context_id: str | None = None
        async with self._lock(INVERTER_ASSET_ID):
            runtime = self._runtimes.get(INVERTER_ASSET_ID) or DeviceRuntime(
                device_id=INVERTER_ASSET_ID
            )
            blocked = self._blocked(intent, runtime, now) or actuator.refusal()
            if blocked is not None:
                return await self._decide(intent, DecisionKind.REJECTED, now, (blocked,), mode)
            previous_slot = self._limiter.last_write(INVERTER_ASSET_ID)
            if not self._limiter.try_acquire(INVERTER_ASSET_ID, now):
                return await self._decide(
                    intent,
                    DecisionKind.REJECTED,
                    now,
                    (self._rate_limited(INVERTER_ASSET_ID, now),),
                    mode,
                )
            if not runtime.under_control:
                baseline = as_limit(await actuator.read_back())
                if baseline is None:
                    self._limiter.release_slot(INVERTER_ASSET_ID, previous_slot)
                    return await self._decide(
                        intent, DecisionKind.REJECTED, now, (REASON_STATE_UNKNOWN,), mode
                    )
                refused = check_takeover_baseline(
                    baseline, default=actuator.default_limit, static_limit_w=config.static_limit_w
                )
                if refused is not None:
                    # Review A2: never take over from a value a release could not safely restore.
                    self._limiter.release_slot(INVERTER_ASSET_ID, previous_slot)
                    return await self._decide(intent, DecisionKind.REJECTED, now, (refused,), mode)
                runtime = runtime.model_copy(
                    update={
                        "baseline": baseline,
                        "baseline_ts": now,
                        "identity": config.identity,
                        "attempted": (),
                    }
                )
            ctx = self._inverter_context(
                requested, actuator, as_limit(runtime.baseline), now, intent
            )
            violations = evaluate_inverter(ctx)
            window = ctx.window if ctx.window is not None and ctx.window.owns(intent.id) else None
            if violations:
                # Judged again right before the write: something changed meanwhile.
                self._limiter.release_slot(INVERTER_ASSET_ID, previous_slot)
                return await self._decide(intent, DecisionKind.REJECTED, now, violations, mode)
            if requested not in runtime.attempted:
                # Remembered before the write: a late-landing value is never the user's.
                runtime = runtime.model_copy(update={"attempted": (*runtime.attempted, requested)})
            await self._save(runtime)
            try:
                context_id = await actuator.apply(intent)
            except Exception as exc:
                log.warning("safety.inverter_write_failed", error=str(exc)[:200])
                failed = True
            if window is not None:
                # Sent under the window: whatever lands is released when the window ends.
                self._window_held = window.id
            update: dict[str, object] = {"last_write_ts": now}
            if failed:
                update.update({"pending_action": requested, "pending_ts": now})
            runtime = runtime.model_copy(update=update)
            await self._save(runtime)
        if failed:
            await self._count_failure(INVERTER_ASSET_ID, now)
            return await self._decide(
                intent, DecisionKind.FAILED, now, (REASON_WRITE_FAILED,), mode
            )
        await self._sleep(actuator.settle_s)
        observed = as_limit(await actuator.read_back())
        after = self._now()
        async with self._lock(INVERTER_ASSET_ID):
            current = self._runtimes.get(INVERTER_ASSET_ID)
            if current is None or not current.under_control:
                return await self._decide(
                    intent,
                    DecisionKind.FAILED,
                    after,
                    (REASON_SUPERSEDED,),
                    mode,
                    observed=observed,
                )
            confirmed = same_limit(requested, observed)
            if confirmed:
                self._failures.pop(INVERTER_ASSET_ID, None)
                self._inverter_beat = now  # the write was the first beat
                update = {
                    "last_written": requested,
                    "last_write_context_id": context_id,
                    "pending_action": None,
                    "pending_ts": None,
                }
            else:
                update = {
                    "last_write_context_id": context_id,
                    "pending_action": requested,
                    "pending_ts": now,
                }
            await self._save(current.model_copy(update=update))
        if not confirmed:
            await self._count_failure(INVERTER_ASSET_ID, after)
            return await self._decide(
                intent,
                DecisionKind.FAILED,
                after,
                (REASON_READBACK_MISMATCH,),
                mode,
                observed=observed,
            )
        return await self._decide(
            intent, DecisionKind.ACCEPTED, after, intent.reasons, mode, observed=observed
        )

    async def _inverter_lease(self, now: datetime) -> Decision | None:
        """Every tick while SunCore holds an inverter limit (X4, X5).

        The lease ends - and the user's own limit is restored - when the mode fell to shadow,
        the watchdog paused the site or the inverter, the controller's inputs are stale or not
        ``OK``, the adapter refuses, the held limit breaks X1/X2 (the house load rose), the
        grid is in island or the limit cannot be read back any more. A limit changed outside
        SunCore is a manual override: SunCore lets go without writing. A volatile register
        that shows the inverter's default again (a reset) is re-written; while the lease
        holds, a volatile register is re-written every ``heartbeat_s``.
        """
        actuator = self._inverter_actuator()
        runtime = self._runtimes.get(INVERTER_ASSET_ID)
        if (
            actuator is None
            or runtime is None
            or not runtime.under_control
            or runtime.release_pending
            or self._is_orphan(INVERTER_ASSET_ID, runtime)
        ):
            return None
        held = as_limit(runtime.last_written) or as_limit(runtime.pending_action)
        if held is None:
            return None
        reason, observed = await self._inverter_lease_reason(runtime, actuator, now)
        if reason is not None:
            return await self.release_device(INVERTER_ASSET_ID, reason, origin=Origin.SAFETY)
        if observed is not None and runtime.pending_action is not None:
            runtime = await self._inverter_settle_pending(runtime, observed)
        confirmed = as_limit(runtime.last_written)
        if (
            observed is not None
            and confirmed is not None
            and runtime.pending_action is None
            and not same_limit(observed, confirmed)
        ):
            verdict = await self._inverter_drift(actuator, runtime, confirmed, observed, now)
            if verdict is not None:
                return verdict
        heartbeat = actuator.heartbeat_s
        if (
            heartbeat is not None
            and confirmed is not None
            and runtime.pending_action is None  # review A1: no beat while a write is open
            and (
                self._inverter_beat is None
                or (now - self._inverter_beat).total_seconds() >= heartbeat
            )
        ):
            await self._inverter_keep_alive(actuator, confirmed, now)
        return None

    async def _inverter_lease_reason(
        self, runtime: DeviceRuntime, actuator: InverterActuator, now: datetime
    ) -> tuple[Reason | None, InverterLimitAction | None]:
        """Why the inverter lease ends now (``None`` = it holds) and the settled read-back."""
        reason: Reason | None = None
        if self.modes_of(INVERTER_ASSET_ID).effective is OperatingMode.SHADOW:
            reason = REASON_MODE_SHADOW
        if reason is None:
            reason = self._watchdog.pause_reason(INVERTER_SCOPE, now)
        if reason is None:
            reason = actuator.refusal()
        observed: InverterLimitAction | None = None
        settled = (
            runtime.last_write_ts is not None
            and (now - runtime.last_write_ts).total_seconds() >= 2 * actuator.settle_s
        )
        if reason is None and settled:
            observed = as_limit(await actuator.read_back())
            if observed is None:
                reason = REASON_INVERTER_READBACK_LOST
        if reason is None:
            # Review A1: the lease holds only while *every* limit that may be in force passes:
            # the confirmed one, an unconfirmed attempt (it may land late) and SunCore's own
            # earlier value the inverter shows now. The strictest of them decides about import.
            baseline = as_limit(runtime.baseline)
            for candidate in self._inverter_in_force(runtime, observed):
                ctx = self._inverter_context(candidate, actuator, baseline, now)
                violations = inverter_lease_violations(ctx)
                if violations:
                    reason = violations[0]
                    break
        return reason, observed

    @staticmethod
    def _inverter_in_force(
        runtime: DeviceRuntime, observed: InverterLimitAction | None
    ) -> list[InverterLimitAction]:
        """Every limit of SunCore's that may be in force in the inverter now (review A1)."""
        limits: list[InverterLimitAction] = []
        for value in (runtime.last_written, runtime.pending_action):
            limit = as_limit(value)
            if limit is not None:
                limits.append(limit)
        if observed is not None and any(
            same_limit(observed, as_limit(a)) for a in runtime.attempted
        ):
            limits.append(observed)
        return limits

    async def _inverter_settle_pending(
        self, runtime: DeviceRuntime, observed: InverterLimitAction
    ) -> DeviceRuntime:
        """An unconfirmed write after its settle time: the inverter shows it now (confirmed
        late: it becomes the held limit) or still shows the confirmed limit (the write did not
        land: dropped; should it land later, the drift check re-writes the confirmed one)."""
        pending = as_limit(runtime.pending_action)
        update: dict[str, object]
        if same_limit(observed, pending):
            update = {"last_written": pending, "pending_action": None, "pending_ts": None}
        elif same_limit(observed, as_limit(runtime.last_written)):
            update = {"pending_action": None, "pending_ts": None}
        else:
            return runtime
        async with self._lock(INVERTER_ASSET_ID):
            current = self._runtimes.get(INVERTER_ASSET_ID)
            if current is None or current != runtime:
                return runtime
            settled = current.model_copy(update=update)
            await self._save(settled)
        return settled

    async def _inverter_keep_alive(
        self, actuator: InverterActuator, limit: InverterLimitAction, now: datetime
    ) -> None:
        self._inverter_beat = now
        try:
            await actuator.keep_alive(limit)
        except Exception as exc:
            log.warning("safety.inverter_heartbeat_failed", error=str(exc)[:200])
            await self._count_failure(INVERTER_ASSET_ID, now)

    async def _inverter_drift(
        self,
        actuator: InverterActuator,
        runtime: DeviceRuntime,
        held: InverterLimitAction,
        observed: InverterLimitAction,
        now: datetime,
    ) -> Decision | None:
        """The inverter shows another limit than the held one after the settle time.

        * SunCore's own earlier value (a late write) or, for a volatile register, the
          inverter's default again (a reset, ``safety.inverter_limit_reset``): re-written at
          once (the held limit passed the lease checks this tick);
        * anything else is the user's: SunCore lets go without writing, holds off per the
          default override policy, and that value is what the user keeps.
        """
        own = any(same_limit(observed, as_limit(a)) for a in runtime.attempted)
        reset = actuator.heartbeat_s is not None and same_limit(
            observed, as_limit(runtime.baseline)
        )
        if own or reset:
            log.info("safety.inverter_rewrite", reset=reset, observed=observed.model_dump())
            await self._inverter_keep_alive(actuator, held, now)
            if reset:
                await self._decide(
                    Intent(
                        id=f"reset:{INVERTER_ASSET_ID}:{now.isoformat()}",
                        ts=now,
                        asset_id=INVERTER_ASSET_ID,
                        action=observed,
                        reasons=(REASON_INVERTER_RESET,),
                        origin=Origin.SAFETY,
                    ),
                    DecisionKind.FAILED,
                    now,
                    (REASON_INVERTER_RESET,),
                    self.modes_of(INVERTER_ASSET_ID).effective,
                    observed=observed,
                )
            return None
        async with self._lock(INVERTER_ASSET_ID):
            until = overrides.resume_at(_DEFAULT_POLICY, now, self._tz)
            released = overrides.hold_until(runtime, until).model_copy(
                update={
                    "baseline": None,
                    "baseline_ts": None,
                    "last_written": None,
                    "pending_action": None,
                    "pending_ts": None,
                    "attempted": (),
                }
            )
            await self._save(released)
        self._inverter_beat = None
        log.info("safety.inverter_override", until=until)
        return await self._decide(
            Intent(
                id=f"override:{INVERTER_ASSET_ID}:{now.isoformat()}",
                ts=now,
                asset_id=INVERTER_ASSET_ID,
                action=observed,
                reasons=(REASON_INVERTER_OVERRIDE,),
                origin=Origin.SAFETY,
            ),
            DecisionKind.HELD,
            now,
            (REASON_INVERTER_OVERRIDE,),
            self.modes_of(INVERTER_ASSET_ID).effective,
            held_until=until,
            observed=observed,
        )

    async def _release_inverter(  # noqa: PLR0917
        self,
        intent: Intent,
        runtime: DeviceRuntime,
        actuator: Actuator,
        reason: Reason,
        now: datetime,
        mode: OperatingMode,
    ) -> Decision:
        """Restore the user's **original** limit (the takeover baseline) and prove it (lock held).

        Complete only when the inverter shows the baseline again, or a third value the user
        set (theirs is kept, nothing is written). Until then the runtime stays under control
        with a pending release: no write, no heartbeat, only the release is retried with
        back-off (``poll``), also during an emergency stop. A failed release write or an
        unreadable limit is never taken for the user's value.
        """
        self._inverter_beat = None
        baseline = as_limit(runtime.baseline)
        observed = as_limit(await actuator.read_back())
        checking = runtime.release_due_reason == REASON_INVERTER_RELEASE_CHECK.key
        if observed is not None and same_limit(observed, baseline):
            return await self._asset_released(
                INVERTER_ASSET_ID,
                intent,
                runtime,
                now,
                mode,
                (REASON_RELEASED, REASON_INVERTER_RELEASE_CONFIRMED if checking else reason),
            )
        own = observed is not None and any(
            same_limit(observed, as_limit(a)) for a in runtime.attempted
        )
        if (
            observed is not None
            and not own
            and not same_limit(observed, as_limit(runtime.last_written))
        ):
            # The user set a third value: theirs is what they keep (no write).
            until = overrides.resume_at(_DEFAULT_POLICY, now, self._tz)
            kept = overrides.hold_until(runtime, until)
            return await self._asset_released(
                INVERTER_ASSET_ID,
                intent,
                kept,
                now,
                mode,
                (REASON_RELEASED, REASON_INVERTER_OVERRIDE),
            )
        attempt = self._release_attempts.get(INVERTER_ASSET_ID, 0)
        try:
            await actuator.release(runtime.baseline)
        except Exception as exc:
            log.warning("safety.inverter_release_failed", error=str(exc)[:200])
            self._release_attempts[INVERTER_ASSET_ID] = attempt + 1
            due = now + timedelta(seconds=max(1.0, self._release_backoff_s(attempt + 1)))
            await self._save(
                runtime.model_copy(update={"release_due_ts": due, "release_due_reason": reason.key})
            )
            return await self._decide(
                intent, DecisionKind.FAILED, now, (REASON_RELEASE_FAILED, reason), mode
            )
        settle = actuator.settle_s if isinstance(actuator, InverterActuator) else 0.0
        due = now + timedelta(seconds=max(settle, self._release_backoff_s(attempt), 1.0))
        await self._save(
            runtime.model_copy(
                update={
                    "release_due_ts": due,
                    "release_due_reason": REASON_INVERTER_RELEASE_CHECK.key,
                    "last_write_ts": now,
                }
            )
        )
        self._release_attempts[INVERTER_ASSET_ID] = attempt + 1
        if checking:
            return await self._decide(
                intent,
                DecisionKind.FAILED,
                now,
                (REASON_INVERTER_RELEASE_UNCONFIRMED,),
                mode,
                observed=observed,
            )
        return await self._decide(
            intent,
            DecisionKind.ACCEPTED,
            now,
            (REASON_RELEASED,) if reason == REASON_RELEASED else (REASON_RELEASED, reason),
            mode,
            observed=observed,
        )

    async def _asset_released(  # noqa: PLR0917
        self,
        asset_id: str,
        intent: Intent,
        runtime: DeviceRuntime,
        now: datetime,
        mode: OperatingMode,
        reasons: tuple[Reason, ...],
    ) -> Decision:
        self._release_attempts.pop(asset_id, None)
        released = runtime.model_copy(
            update={
                "baseline": None,
                "baseline_ts": None,
                "last_written": None,
                "last_write_context_id": None,
                "last_write_ts": now,
                "pending_action": None,
                "pending_ts": None,
                "release_due_ts": None,
                "release_due_reason": None,
                "attempted": (),
            }
        )
        await self._save(released)
        self._proposals = {
            k: v for k, v in self._proposals.items() if v.intent.asset_id != asset_id
        }
        return await self._decide(intent, DecisionKind.ACCEPTED, now, reasons, mode)

    async def check_inverter(self, readable: bool) -> Reason | None:
        """X5: the inverter scope of the watchdog. While SunCore holds a limit its read-back
        entity must be readable; a fault pauses inverter control and releases the limit."""
        if self._inverter_actuator() is None:
            return None
        now = self._now()
        runtime = self._runtimes.get(INVERTER_ASSET_ID)
        under = runtime is not None and runtime.under_control
        reason = REASON_INVERTER_READBACK_LOST if under and not readable else None
        faults = self._watchdog.report(INVERTER_SCOPE, () if reason is None else (reason,), now)
        if faults and runtime is not None and runtime.under_control and not runtime.release_pending:
            await self.release_device(INVERTER_ASSET_ID, faults[0].reason, origin=Origin.SAFETY)
        return reason

    def _rate_limited(self, asset_id: str, now: datetime) -> Reason:
        allowed = self._limiter.next_allowed(asset_id)
        wait = 0.0 if allowed is None else (allowed - now).total_seconds()
        return Reason(key="safety.rate_limited", args={"remaining_s": max(1, math.ceil(wait))})

    # --- per-snapshot claims ---------------------------------------------------------------

    def _snapshot_ts(self) -> datetime | None:
        inputs = self._inputs()
        return None if inputs is None else inputs.ts

    def _claimed_w(self, *, but: str | None = None) -> float:
        """Increases already let through against the current snapshot (``but`` = without the
        claim of this owner: an asset is not in its own way)."""
        ts = self._snapshot_ts()
        if ts is None or ts != self._claims_ts:
            return 0.0
        return sum(w for owner, w in self._claims.values() if but is None or owner != but)

    def _claim(
        self, intent_id: str, delta: float | None, *, owner: str | None = None
    ) -> datetime | None:
        ts = self._snapshot_ts()
        if ts != self._claims_ts:
            self._claims_ts = ts
            self._claims = {}
        if ts is None or delta is None or delta <= 0:
            return None
        self._claims[intent_id] = (owner, delta)
        return ts

    def _unclaim(self, intent_id: str, ts: datetime | None) -> None:
        if ts is not None and ts == self._claims_ts:
            self._claims.pop(intent_id, None)

    async def _write(  # noqa: PLR0911, PLR0912, PLR0915 - one return per verdict
        self,
        intent: Intent,
        device: DeviceConfig,
        runtime: DeviceRuntime,
        now: datetime,
        mode: OperatingMode,
    ) -> Decision:
        device_id = device.id
        actuator = self._actuators.get(device_id)
        if actuator is None:
            return await self._decide(
                intent, DecisionKind.REJECTED, now, (REASON_NO_ACTUATOR,), mode
            )
        failed_write = False
        context_id: str | None = None
        async with self._lock(device_id):
            runtime = self._runtimes.get(device_id, runtime)
            blocked = self._blocked(intent, runtime, now) or self._grace_blocked(
                intent, device, runtime, now
            )
            if blocked is not None:
                return await self._decide(intent, DecisionKind.REJECTED, now, (blocked,), mode)
            previous_slot = self._limiter.last_write(device_id)
            if not self._limiter.try_acquire(device_id, now):
                return await self._decide(
                    intent, DecisionKind.REJECTED, now, (self._rate_limited(device_id, now),), mode
                )
            if not runtime.under_control:
                baseline = await actuator.read_back()
                if baseline is None:
                    self._limiter.release_slot(device_id, previous_slot)
                    return await self._decide(
                        intent, DecisionKind.REJECTED, now, (REASON_STATE_UNKNOWN,), mode
                    )
                if isinstance(device.control, SetpointControl) and overrides.release_unconfirmed(
                    runtime, baseline, now, self._settle_s(device)
                ):
                    self._limiter.release_slot(device_id, previous_slot)
                    return await self._decide(
                        intent, DecisionKind.REJECTED, now, (REASON_STATE_UNKNOWN,), mode
                    )
                # The read-back awaited: anything may have changed in between.
                current = self._runtimes.get(device_id, runtime)
                blocked = self._blocked(intent, current, now) or self._grace_blocked(
                    intent, device, current, now
                )
                if blocked is not None:
                    self._limiter.release_slot(device_id, previous_slot)
                    return await self._decide(intent, DecisionKind.REJECTED, now, (blocked,), mode)
                if device.program is not None and device.program.start_method == "plug":
                    baseline = PROGRAM_BASELINE_ON  # P3: the plug's baseline is on
                before = runtime
                runtime = runtime.model_copy(
                    update={
                        "baseline": baseline,
                        "baseline_ts": now,
                        "identity": identity_token(device),
                        # Never a record of an earlier control episode (B1).
                        "base_setpoint_c": baseline.setpoint_c
                        if isinstance(baseline, SetpointAction)
                        else None,
                        "superseded": (),
                        "released_action": None,
                        "released_ts": None,
                    }
                )
                await self._save(runtime)
                # Saving awaited as well: once more, with nothing between the check and
                # ``apply()``. A blocked take-over is taken back.
                blocked = await self._take_over_blocked(intent, device, before, now)
                if blocked is not None:
                    self._limiter.release_slot(device_id, previous_slot)
                    return await self._decide(intent, DecisionKind.REJECTED, now, (blocked,), mode)
            # Judged *before* the write: after the settle wait the cache already shows the new
            # state, and a transition would no longer look like one (min run/pause and the
            # switch counter would never engage with a real driver).
            switched = is_switch_transition(
                intent.action, device, self._states(device_id)
            ) or _was_transition(intent.action, device, runtime)
            self._writing[device_id] = intent.action
            try:
                context_id = await actuator.apply(intent)
                self._sent_ts[device_id] = now
            except Exception as exc:
                log.warning("safety.write_failed", device_id=device_id, error=str(exc)[:200])
                failed_write = True
            runtime = overrides.supersede(runtime, intent.action, now, self._settle_s(device))
            runtime = runtime.model_copy(update={"last_write_ts": now})
            target = action_turns_on(intent.action, device) if switched else None
            if _changes_phases(intent.action, self._states(device_id)):
                runtime = runtime.with_phase_switch(now)  # E2, recorded when sent (as below)
            if target is not None:
                # Recorded when the switch is *sent*, not when it is confirmed: a slow echo
                # (late confirmation), a release or a rebuild during the settle wait, or a
                # cancelled submission must not leave a switch without its protection time.
                # A write that did not take effect only over-protects (the safe direction).
                runtime = runtime.with_switch(now, on=target)
            await self._save(runtime)
        if failed_write:
            self._writing.pop(device_id, None)
            await self._count_failure(device_id, now)
            return await self._decide(
                intent, DecisionKind.FAILED, now, (REASON_WRITE_FAILED,), mode
            )
        try:
            await self._sleep(self._settle_s(device))
            observed = await actuator.read_back()
            return await self._confirm(
                intent, device, now, observed=observed, context_id=context_id, mode=mode
            )
        finally:
            self._writing.pop(device_id, None)

    async def _confirm(
        self,
        intent: Intent,
        device: DeviceConfig,
        now: datetime,
        *,
        observed: Action | None,
        context_id: str | None,
        mode: OperatingMode,
    ) -> Decision:
        """After the settle wait: compare the read-back, record the outcome."""
        device_id = device.id
        after = self._now()
        mismatch = False
        async with self._lock(device_id):
            runtime = self._runtimes.get(device_id)
            if runtime is None or not runtime.under_control:
                # Released (emergency stop, watchdog, mode change) during the settle wait:
                # the release restored the baseline; do not take the device over again.
                return await self._decide(
                    intent,
                    DecisionKind.FAILED,
                    after,
                    (REASON_SUPERSEDED,),
                    mode,
                    observed=observed,
                )
            if (
                isinstance(intent.action, SetpointAction)
                and self._sent_ts.get(device_id, now) > now
            ):
                # A newer write went out during the settle wait: this one is a replaced write,
                # its echo may still come, and the pending state belongs to the newer one.
                if not any(s.ts == now for s in runtime.superseded):
                    sent = SentAction(action=intent.action, ts=now)
                    await self._save(
                        runtime.model_copy(update={"superseded": (*runtime.superseded, sent)})
                    )
                return await self._decide(
                    intent,
                    DecisionKind.FAILED,
                    after,
                    (REASON_SUPERSEDED,),
                    mode,
                    observed=observed,
                )
            if not action_matches(intent.action, observed):
                mismatch = True
                runtime = runtime.model_copy(
                    update={
                        "last_write_context_id": context_id,
                        "pending_action": intent.action,
                        "pending_ts": now,
                    }
                )
            else:
                self._failures.pop(device_id, None)
                update: dict[str, object] = {
                    "last_written": intent.action,
                    "last_write_context_id": context_id,
                    "pending_action": None,
                    "pending_ts": None,
                }
                if isinstance(intent.action, SetpointAction):
                    update["base_setpoint_c"] = intent.action.base_c
                runtime = runtime.model_copy(update=update)
            await self._save(runtime)
        if mismatch:
            await self._count_failure(device_id, after)
            return await self._decide(
                intent,
                DecisionKind.FAILED,
                after,
                (REASON_READBACK_MISMATCH,),
                mode,
                observed=observed,
            )
        return await self._decide(
            intent, DecisionKind.ACCEPTED, after, intent.reasons, mode, observed=observed
        )

    def _blocked(  # noqa: PLR0911 - one return per verdict
        self, intent: Intent, runtime: DeviceRuntime, now: datetime
    ) -> Reason | None:
        """Re-check, right before ``apply()``, everything that may have changed meanwhile."""
        if self._emergency_stop:
            return REASON_EMERGENCY_STOP
        mode = self.modes_of(intent.asset_id).effective
        if mode is OperatingMode.SHADOW or (
            mode is OperatingMode.ASSISTED and intent.origin is not Origin.USER
        ):
            return REASON_MODE_CHANGED
        pause = self._watchdog.pause_reason(intent.asset_id, now)
        if pause is not None:
            return pause
        if runtime.release_pending or runtime.owed_action is not None:
            return REASON_RELEASE_PENDING
        if runtime.under_control and self._is_orphan(intent.asset_id, runtime):
            return REASON_ORPHANED
        if runtime.is_held(now) and intent.origin is not Origin.USER:
            return REASON_OVERRIDE_HELD
        return None

    async def _take_over_blocked(
        self, intent: Intent, device: DeviceConfig, before: DeviceRuntime, now: datetime
    ) -> Reason | None:
        """The last check of a take-over, after its baseline was saved (review of PR 8-A, R3-4).

        Saving awaits, so an input may have dropped out or the emergency stop may have come
        since the check that followed the read-back. If so the take-over is undone: the saved
        runtime gets back what it had before (``before``), so the device is not left "under
        control" for a write that never happened.
        """
        saved = self._runtimes.get(device.id, before)
        blocked = self._blocked(intent, saved, now) or self._grace_blocked(
            intent, device, before, now
        )
        if blocked is None:
            return None
        await self._save(
            saved.model_copy(
                update={
                    "baseline": before.baseline,
                    "baseline_ts": before.baseline_ts,
                    "identity": before.identity,
                    "base_setpoint_c": before.base_setpoint_c,
                    "released_action": before.released_action,
                    "released_ts": before.released_ts,
                }
            )
        )
        return blocked

    def _grace_blocked(
        self, intent: Intent, device: DeviceConfig, runtime: DeviceRuntime, now: datetime
    ) -> Reason | None:
        """W1 again, right before ``apply()``: an input of the device may have dropped out
        since the invariants ran (a check of another task while this one waited for the lock
        or for the read-back). Without a running grace nothing is judged twice."""
        if self._watchdog.grace_reason(device.id) is None:
            return None
        return check_sensor_grace(self._context(intent, device, runtime, now))

    # --- release -------------------------------------------------------------------------

    async def release_device(  # noqa: PLR0911, PLR0912, PLR0915 - one return per verdict
        self,
        device_id: str,
        reason: Reason,
        *,
        origin: Origin = Origin.SAFETY,
        intent: Intent | None = None,
        urgent: bool = True,
        backoff: bool = False,
    ) -> Decision:
        """Restore the device's takeover baseline and stop controlling it.

        Bypasses modes, the emergency stop, the watchdog and the invariants: releasing is
        the safe direction. ``urgent=False`` (mode change, device trip, reconnect) defers
        the release write until the minimum run/pause time has elapsed and answers
        ``held`` with ``held_until``; writing stops at once and :meth:`poll` executes
        the release later. The decision is otherwise ``accepted`` (released),
        ``rejected`` (not under control / no actuator) or ``failed``. ``backoff=True`` (device
        trip, :meth:`poll`): a failed release is rescheduled with back-off instead of being
        repeated every tick.
        """
        async with self._lock(device_id):
            now = self._now()
            mode = self.modes_of(device_id).effective
            runtime = await self._runtime(device_id)
            if intent is None:
                intent = Intent(
                    id=f"release:{device_id}:{now.isoformat()}",
                    ts=now,
                    asset_id=device_id,
                    action=ReleaseAction(),
                    reasons=(reason,),
                    origin=origin,
                )
            if not runtime.under_control:
                return await self._decide(
                    intent, DecisionKind.REJECTED, now, (REASON_NOT_UNDER_CONTROL,), mode
                )
            actuator, device = self._release_target(device_id, runtime)
            if actuator is None:
                if self._is_orphan(device_id, runtime):
                    return await self._drop_orphan(intent, runtime, now, mode)
                return await self._decide(
                    intent, DecisionKind.REJECTED, now, (REASON_NO_ACTUATOR,), mode
                )
            orphan = self._is_orphan(device_id, runtime)
            if device_id == BATTERY_ASSET_ID and not orphan:
                return await self._release_battery(intent, runtime, actuator, reason, now, mode)
            if device_id == INVERTER_ASSET_ID and not orphan:
                return await self._release_inverter(intent, runtime, actuator, reason, now, mode)
            observed = await actuator.read_back()
            runtime = await self._adopt_user_state(device, runtime, observed, now)
            if not orphan and device is not None:
                staged = await self._stage_ev_release(
                    intent, device, runtime, actuator, observed, reason, now, mode
                )
                if staged is not None:
                    return staged
            if not urgent and not orphan:
                due = _protection_due(device, runtime, now, observed)
                if due is not None:
                    deferred = runtime.model_copy(
                        update={"release_due_ts": due, "release_due_reason": reason.key}
                    )
                    await self._save(deferred)
                    return await self._decide(
                        intent,
                        DecisionKind.HELD,
                        now,
                        (REASON_RELEASE_DEFERRED, reason),
                        mode,
                        held_until=due,
                    )
            restored = self._release_baseline(device, runtime, now, orphan)
            try:
                await actuator.release(restored)
            except Exception as exc:
                log.warning("safety.release_failed", device_id=device_id, error=str(exc)[:200])
                reasons = (REASON_RELEASE_FAILED, reason)
                if orphan:
                    reasons = (REASON_RELEASE_FAILED, REASON_ORPHANED)
                elif backoff:
                    # Retry with back-off (B1/C1): the device stays under control, writing is
                    # blocked (release pending) and `poll` tries again when due - instead of one
                    # failed release per tick while the device is unreachable.
                    attempt = self._release_attempts.get(device_id, 0) + 1
                    self._release_attempts[device_id] = attempt
                    due = now + timedelta(seconds=self._release_backoff_s(attempt))
                    await self._save(
                        runtime.model_copy(
                            update={"release_due_ts": due, "release_due_reason": reason.key}
                        )
                    )
                return await self._decide(intent, DecisionKind.FAILED, now, reasons, mode)
            self._release_attempts.pop(device_id, None)
            if orphan:
                # The old device is back at its baseline; a device now using the id starts clean.
                self._release_only.pop(device_id, None)
                await self._save(DeviceRuntime(device_id=device_id))
                return await self._decide(
                    intent, DecisionKind.ACCEPTED, now, (REASON_RELEASED, REASON_ORPHANED), mode
                )
            released = runtime.model_copy(
                update={
                    "baseline": None,
                    "baseline_ts": None,
                    "last_written": None,
                    "last_write_context_id": None,
                    "last_write_ts": now,
                    "pending_action": None,
                    "pending_ts": None,
                    "release_due_ts": None,
                    "release_due_reason": None,
                    # The user's set-point is theirs again; the record would go stale (B1).
                    "base_setpoint_c": None,
                    "superseded": (),
                }
            )
            if device is not None and isinstance(device.control, SetpointControl):
                owed, left = _owed_setpoint(
                    device, runtime, observed, restored, self._writing.get(device_id)
                )
                released = released.model_copy(
                    update={
                        "released_action": restored,
                        "released_ts": now,
                        "owed_action": owed,
                        "owed_from": left,
                        "owed_retry_ts": None,
                    }
                )
            current = observed if observed is not None else runtime.last_written
            if device is not None and current is not None and runtime.baseline is not None:
                before = action_turns_on(current, device)
                target = action_turns_on(runtime.baseline, device)
                if before is not None and target is not None and before != target:
                    released = released.with_switch(now, on=target)
            await self._save(released)
            self._proposals = {
                k: v for k, v in self._proposals.items() if v.intent.asset_id != device_id
            }
            return await self._decide(
                intent, DecisionKind.ACCEPTED, now, (REASON_RELEASED, reason), mode
            )

    async def _release_battery(  # noqa: PLR0911, PLR0917
        self,
        intent: Intent,
        runtime: DeviceRuntime,
        actuator: Actuator,
        reason: Reason,
        now: datetime,
        mode: OperatingMode,
    ) -> Decision:
        """The battery's release: restore the **original** baseline and prove it (lock held).

        A release is complete only when the battery shows its baseline again (read-back), or
        the user changed the limits to a third value (then theirs is kept, nothing is written).
        Until then the runtime stays under control with the original baseline and a pending
        release: no takeover, no write, no heartbeat - only the release is retried, with
        back-off, also during an emergency stop (``poll`` executes it). A failed release
        write, an unavailable entity or a read-back that still shows SunCore's state are never
        taken for a baseline (review 4-G, B1). An adapter with a hardware fallback (Kostal §3.5)
        is complete once its heartbeat stopped and the write went through.
        """
        self._battery_beat = None
        baseline = runtime.baseline
        caps = actuator.capabilities if isinstance(actuator, BatteryActuator) else frozenset()
        fields = readable_fields(caps)
        fallback = BatteryCapability.HARDWARE_FALLBACK in caps
        observed = await actuator.read_back()
        checking = runtime.release_due_reason == REASON_BATTERY_RELEASE_CHECK.key
        # Polled registers may still show the baseline just after a write (ADR-0024): an adapter
        # with a hardware fallback that sent anything always gets its release written. So does a
        # charge from the grid on any adapter: a start that is not visible yet must be switched
        # off, and the integration's own charge power goes back. The check afterwards is a read.
        charged = any(
            isinstance(a, BatteryAction) and (a.grid_charge_w or 0.0) > 0
            for a in (runtime.last_written, runtime.pending_action, *runtime.attempted)
        )
        unsure = (fallback and bool(runtime.attempted)) or (charged and not checking)
        late = None if fallback else self._late_start_until(runtime, now)
        if observed is not None and not unsure and same_state(baseline, observed, fields):
            if late is not None:
                # A start that was never read back may still arrive: stay responsible for the
                # battery until it cannot, so the charge is switched off and not taken for the
                # user's own.
                due = min(late, now + _LATE_START_CHECK)
                await self._save(
                    runtime.model_copy(
                        update={
                            "release_due_ts": due,
                            "release_due_reason": REASON_BATTERY_RELEASE_CHECK.key,
                        }
                    )
                )
                return await self._decide(
                    intent,
                    DecisionKind.ACCEPTED,
                    now,
                    (REASON_RELEASED, REASON_BATTERY_LATE_START),
                    mode,
                    observed=observed,
                )
            return await self._battery_released(
                intent,
                runtime,
                now,
                mode,
                (REASON_RELEASED, REASON_BATTERY_RELEASE_CONFIRMED if checking else reason),
            )
        ends_charge = False
        if isinstance(actuator, BatteryActuator):
            held = (runtime.last_written, runtime.pending_action, *reversed(runtime.attempted))
            sent = [a for a in held if isinstance(a, BatteryAction)]
            charge = next((a for a in sent if (a.grid_charge_w or 0.0) > 0), None)
            actuator.recall(runtime.adapter_memory, charge or (sent[0] if sent else None))
            ends_charge = actuator.ends_own_charge()
        if observed is not None and not fallback:
            # A field is the user's only if it differs from the baseline *and* from every value
            # SunCore wrote or attempted for it; everything else goes back to the baseline and
            # is proven by read-back (review 4-G re-check: a late-landing or partly applied
            # write of SunCore's never passes for a user value).
            # The power of a charge this release switches off is no state to restore: it would
            # never read back. The adapter leaves the user's power number alone.
            theirs = tuple(f for f in fields if not (ends_charge and f == "grid_charge_w"))
            user = user_changed_fields(observed, baseline, self._own_targets(runtime), theirs)
            if user:
                baseline = restore_target(baseline, observed, user)
                if baseline != runtime.baseline:
                    until = overrides.resume_at(_DEFAULT_POLICY, now, self._tz)
                    runtime = overrides.hold_until(runtime, until).model_copy(
                        update={"baseline": baseline}
                    )
                    log.info("safety.battery_override", until=until, fields=user)
                if not unsure and same_state(baseline, observed, fields):
                    return await self._battery_released(
                        intent, runtime, now, mode, (REASON_RELEASED, REASON_BATTERY_OVERRIDE)
                    )
                await self._save(runtime)
        attempt = self._release_attempts.get(BATTERY_ASSET_ID, 0)
        try:
            await actuator.release(baseline)
        except Exception as exc:
            log.warning("safety.battery_release_failed", error=str(exc)[:200])
            await self._retry_battery_release(runtime, now, reason.key, attempt + 1)
            return await self._decide(
                intent, DecisionKind.FAILED, now, (REASON_RELEASE_FAILED, reason), mode
            )
        if fallback:
            return await self._battery_released(
                intent, runtime, now, mode, (REASON_RELEASED, reason)
            )
        settle = actuator.settle_s if isinstance(actuator, BatteryActuator) else 0.0
        due = now + timedelta(seconds=max(settle, self._release_backoff_s(attempt)))
        await self._save(
            runtime.model_copy(
                update={
                    "release_due_ts": due,
                    "release_due_reason": REASON_BATTERY_RELEASE_CHECK.key,
                    "last_write_ts": now,
                }
            )
        )
        self._release_attempts[BATTERY_ASSET_ID] = attempt + 1
        if checking:
            return await self._decide(
                intent,
                DecisionKind.FAILED,
                now,
                (REASON_BATTERY_RELEASE_UNCONFIRMED,),
                mode,
                observed=observed,
            )
        return await self._decide(
            intent, DecisionKind.ACCEPTED, now, (REASON_RELEASED, reason), mode, observed=observed
        )

    def _late_start_until(self, runtime: DeviceRuntime, now: datetime) -> datetime | None:
        """Until when a charge that was sent but never read back may still start; ``None`` = no
        such charge."""
        if runtime.unseen_charge_ts is None:
            return None
        until = runtime.unseen_charge_ts + _LATE_START
        return until if until > now else None

    @staticmethod
    def _release_backoff_s(attempt: int) -> float:
        if attempt <= 0:
            return 0.0
        return float(
            min(BATTERY_RELEASE_BACKOFF_MAX_S, BATTERY_RELEASE_BACKOFF_S * 2.0 ** (attempt - 1))
        )

    async def _retry_battery_release(
        self, runtime: DeviceRuntime, now: datetime, reason_key: str, attempt: int
    ) -> None:
        self._release_attempts[BATTERY_ASSET_ID] = attempt
        due = now + timedelta(seconds=self._release_backoff_s(attempt))
        await self._save(
            runtime.model_copy(update={"release_due_ts": due, "release_due_reason": reason_key})
        )

    async def _battery_released(
        self,
        intent: Intent,
        runtime: DeviceRuntime,
        now: datetime,
        mode: OperatingMode,
        reasons: tuple[Reason, ...],
    ) -> Decision:
        self._release_attempts.pop(BATTERY_ASSET_ID, None)
        actuator = self._battery_actuator()
        if actuator is not None:
            actuator.forget()  # what the entities show from now on is the user's
        released = runtime.model_copy(
            update={
                "baseline": None,
                "baseline_ts": None,
                "last_written": None,
                "last_write_context_id": None,
                "last_write_ts": now,
                "pending_action": None,
                "pending_ts": None,
                "release_due_ts": None,
                "release_due_reason": None,
                "attempted": (),
                "unseen_charge_ts": None,
            }
        )
        await self._save(released)
        self._proposals = {
            k: v for k, v in self._proposals.items() if v.intent.asset_id != BATTERY_ASSET_ID
        }
        return await self._decide(intent, DecisionKind.ACCEPTED, now, reasons, mode)

    async def _restore_held(
        self, actuator: BatteryActuator, held: BatteryAction, now: datetime
    ) -> Decision:
        """Write the held state again (normal evaluated path) or, if refused, release."""
        intent = Intent(
            id=f"restore:{BATTERY_ASSET_ID}:{now.isoformat()}",
            ts=now,
            asset_id=BATTERY_ASSET_ID,
            action=held,
            reasons=(REASON_BATTERY_HELD_RESTORED,),
            origin=Origin.SAFETY,
        )
        mode = self.modes_of(BATTERY_ASSET_ID).effective
        decision = await self._battery_write(intent, held, actuator, now, mode)
        if decision.kind is DecisionKind.ACCEPTED:
            return decision
        reason = decision.reasons[0] if decision.reasons else REASON_BATTERY_HELD_RESTORED
        return await self.release_device(BATTERY_ASSET_ID, reason, origin=Origin.SAFETY)

    def _own_targets(self, runtime: DeviceRuntime) -> tuple[Action, ...]:
        """Every battery state SunCore wrote or attempted while under control (resolved)."""
        own: list[Action] = list(runtime.attempted)
        actuator = self._battery_actuator()
        base = runtime.baseline if isinstance(runtime.baseline, BatteryAction) else None
        for held in (runtime.last_written, runtime.pending_action):
            if isinstance(held, BatteryAction):
                own.append(resolve_battery_action(held, base))
                if actuator is not None:
                    own.append(
                        quantise(resolve_battery_action(held, base), actuator.ranges(), base)
                    )
        return tuple(own)

    def _identity_of(self, asset_id: str) -> str | None:
        """The configured identity token of an asset (``None`` = not configured)."""
        if asset_id == BATTERY_ASSET_ID and self._battery is not None:
            return self._battery.identity
        if asset_id == INVERTER_ASSET_ID:
            return None if self._inverter is None else self._inverter.identity
        device = self._devices(asset_id)
        return None if device is None else identity_token(device)

    def _current_identity(self, runtime: DeviceRuntime) -> DeviceRuntime:
        """Start-up: a token from before ``allow_forced`` was part of it names the same device.

        Without this, a device with state 4 allowed that was under control across the update
        would count as orphaned, and its contacts would never be given back.
        """
        device = self._devices(runtime.device_id)
        if device is None or runtime.identity is None:
            return runtime
        if runtime.identity != identity_token_before_allow_forced(device):
            return runtime
        return runtime.model_copy(update={"identity": identity_token(device)})

    def _is_orphan(self, device_id: str, runtime: DeviceRuntime) -> bool:
        """The runtime belongs to an asset that is no longer configured as it was taken over."""
        if runtime.identity is None:
            return False
        return self._identity_of(device_id) != runtime.identity

    def _held_back(self, intent: Intent, runtime: DeviceRuntime) -> Reason | None:
        """Writing waits for a release: of another device's runtime, or a deferred one."""
        if runtime.under_control and self._is_orphan(intent.asset_id, runtime):
            return REASON_ORPHANED
        if isinstance(intent.action, ReleaseAction):
            return None
        if runtime.release_pending or runtime.owed_action is not None:
            return REASON_RELEASE_PENDING
        if (
            intent.asset_id in self._undecided
            and runtime.under_control
            and intent.origin is Origin.CONTROLLER
            and isinstance(intent.action, SetpointAction)
            and isinstance(runtime.baseline, SetpointAction)
            and not action_matches(runtime.baseline, intent.action)
        ):
            # Perhaps the user's change: no new lift over it until that is decided. Going back
            # to the user's own value stays possible.
            return REASON_STATE_UNKNOWN
        return None

    async def _own_runtime(self, device_id: str, runtime: DeviceRuntime) -> DeviceRuntime:
        """Released history of a removed/re-mapped device is not the configured device's: the
        device now using the id starts clean (protection times, holds)."""
        if runtime.under_control or not self._is_orphan(device_id, runtime):
            return runtime
        fresh = DeviceRuntime(device_id=device_id)
        await self._save(fresh)
        return fresh

    def _leftovers(self) -> dict[str, tuple[Actuator, str, DeviceConfig | None]]:
        """For the successor gate: what can still release an asset this gate left under control."""
        out = dict(self._release_only)
        for device_id, runtime in self._runtimes.items():
            actuator = self._actuators.get(device_id)
            identity = self._identity_of(device_id)
            if runtime.under_control and actuator is not None and identity is not None:
                out[device_id] = (actuator, identity, self._devices(device_id))
        return out

    def is_orphaned(self, device_id: str) -> bool:
        """A removed or re-mapped device is still under control (its release is pending)."""
        runtime = self._runtimes.get(device_id)
        return runtime is not None and runtime.under_control and self._is_orphan(device_id, runtime)

    def _release_target(
        self, device_id: str, runtime: DeviceRuntime
    ) -> tuple[Actuator | None, DeviceConfig | None]:
        """The actuator and configuration that can restore ``runtime``'s baseline."""
        if not self._is_orphan(device_id, runtime):
            return self._actuators.get(device_id), self._devices(device_id)
        entry = self._release_only.get(device_id)
        if entry is None or entry[1] != runtime.identity:
            return None, None
        return entry[0], entry[2]

    async def _drop_orphan(
        self, intent: Intent, runtime: DeviceRuntime, now: datetime, mode: OperatingMode
    ) -> Decision:
        """No actuator knows the old device any more (a restart since the change): report it.

        The runtime is dropped so that a device now using the id never inherits a foreign
        baseline (a release would write it to the *new* entities). The decision tells the user
        to check the old device by hand.
        """
        log.error(
            "safety.orphan_dropped",
            device_id=runtime.device_id,
            baseline=None if runtime.baseline is None else runtime.baseline.model_dump(),
        )
        await self._save(DeviceRuntime(device_id=runtime.device_id))
        return await self._decide(
            intent, DecisionKind.FAILED, now, (REASON_ORPHAN_DROPPED, REASON_ORPHANED), mode
        )

    async def _adopt_user_state(
        self,
        device: DeviceConfig | None,
        runtime: DeviceRuntime,
        observed: Action | None,
        now: datetime,
    ) -> DeviceRuntime:
        """Right before a release: a manual change not judged yet becomes the baseline.

        The override detection runs on the entity feed; a change can reach the release first
        (made while SunCore was down - observations are only judged after ``recover()`` - or
        during an outage, with the resync racing the release of ``connection_restored``).
        The same value rule as :meth:`observe` decides; a detected change is what the user
        left, so it is what the release gives back, and it is held per the override policy.
        """
        if device is None or observed is None:
            return runtime
        verdict = overrides.judge(observed, runtime, now, settle_s=self._settle_s(device))
        if not verdict.override:
            return runtime
        updated = self._apply_override(device, runtime, verdict, now)
        updated = updated.model_copy(update={"baseline": observed, "baseline_ts": now})
        await self._save(updated)
        log.info(
            "safety.override_detected_at_release",
            device_id=device.id,
            until=updated.override_until,
            reason=verdict.reason.key if verdict.reason else None,
        )
        return updated

    def _apply_override(
        self,
        device: DeviceConfig,
        runtime: DeviceRuntime,
        verdict: overrides.OverrideVerdict,
        now: datetime,
    ) -> DeviceRuntime:
        """Apply a detected manual change; a hold already running is never shortened.

        A "pause until resume" stays indefinite, a longer "pause until" stays as it is; a shorter
        hold (a boost) is extended to the override policy's resume time.
        """
        updated = overrides.apply_verdict(runtime, verdict, now, device.override_policy, self._tz)
        if runtime.is_held(now) and (
            runtime.override_until is None
            or (
                updated.override_until is not None
                and runtime.override_until > updated.override_until
            )
        ):
            updated = updated.model_copy(update={"override_until": runtime.override_until})
        return updated

    async def _release_all(
        self,
        reason: Reason,
        *,
        origin: Origin,
        deadline_s: float | None = None,
        urgent: bool = True,
        only: Collection[str] | None = None,
        reschedule: bool = False,
    ) -> None:
        """Release every device under control. The first attempt is immediate; with
        ``reschedule`` a failure is retried by :meth:`poll` with back-off (R2). Hand-over and
        shutdown keep the plain behaviour: their successor retries at once."""
        ids = [
            d
            for d, rt in self._runtimes.items()
            if rt.under_control and (only is None or d in only)
        ]
        if not ids:
            return
        tasks = {
            asyncio.ensure_future(
                self.release_device(d, reason, origin=origin, urgent=urgent, backoff=reschedule)
            ): d
            for d in ids
        }
        done, pending = await asyncio.wait(tasks, timeout=deadline_s)
        for task in pending:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
            device_id = tasks[task]
            log.error("safety.release_timeout", device_id=device_id)
            await self._decide(
                Intent(
                    id=f"release:{device_id}:timeout",
                    ts=self._now(),
                    asset_id=device_id,
                    action=ReleaseAction(),
                    reasons=(reason,),
                    origin=origin,
                ),
                DecisionKind.FAILED,
                self._now(),
                (REASON_RELEASE_TIMEOUT, reason),
                self.modes_of(device_id).effective,
            )
        for task in done:
            exc = task.exception()
            if exc is not None:
                log.error("safety.release_error", device_id=tasks[task], error=str(exc)[:200])

    # --- internals -----------------------------------------------------------------------

    def _context(
        self, intent: Intent, device: DeviceConfig, runtime: DeviceRuntime, now: datetime
    ) -> InvariantContext:
        inputs = self._inputs() or GateInputs()
        max_age = timedelta(seconds=self._settings.inputs_max_age_ticks * self._settings.tick_s)
        fresh = inputs.ts is not None and now - inputs.ts <= max_age
        return InvariantContext(
            action=intent.action,
            device=device,
            state=self._states(device.id),
            runtime=runtime,
            now=now,
            settings=self._settings,
            flows=inputs.flows,
            surplus=inputs.surplus if fresh else None,
            estimate=inputs.estimates.get(device.id),
            import_limit_w=inputs.import_limit_w,
            reserve_soc_pct=inputs.reserve_soc_pct,
            claimed_w=self._claimed_w() if inputs.ts is not None else 0.0,
            grid=self._grid_safety(inputs, now, device),
            ev=self._ev_safety(device, now, inputs),
            program=self._program_safety(device, runtime, now, inputs, fresh=fresh),
            lp=self._lp_safety(device),
            sensor_grace=self._watchdog.grace_reason(device.id),
        )

    # --- programs (PR 6-L, ``safety.programs``) ----------------------------------------------

    def program_job(self, device_id: str) -> ProgramJob | None:
        """The device's open job (the injected lookup); an unreadable state counts as none
        (no job: P1 never starts, P4 never switches off)."""
        if self._programs is None:
            return None
        try:
            return open_job(list(self._programs(device_id)))
        except Exception:
            log.exception("safety.program_jobs_failed", device_id=device_id)
            return None

    def _program_safety(
        self,
        device: DeviceConfig,
        runtime: DeviceRuntime,
        now: datetime,
        inputs: GateInputs,
        *,
        fresh: bool,
    ) -> ProgramSafety:
        """P1-P5 inputs: the open job, a fresh *measured* power, the deadline binding."""
        spec = device.program
        if spec is None:
            return ProgramSafety()
        job = self.program_job(device.id)
        estimate = inputs.estimates.get(device.id)
        power: float | None = None
        if (
            fresh
            and device.power_model.power_role is not None
            and estimate is not None
            and estimate.quality is Quality.OK
        ):
            power = estimate.value_w
        bound = False
        if job is not None:
            band = self._ev_band(device.id, now)
            bound = (band is not None and band.start) or now >= latest_start(job, spec.runtime_min)
        return ProgramSafety(job=job, power_w=power, start_bound=bound, last_on=runtime.last_on_ts)

    def _release_baseline(
        self, device: DeviceConfig | None, runtime: DeviceRuntime, now: datetime, orphan: bool
    ) -> Action | None:
        """What a release restores; P2: never a switch-off of a program that may be running
        (the write is skipped: the plug stays as it is)."""
        baseline = runtime.baseline
        if (
            orphan
            or device is None
            or device.program is None
            or not isinstance(baseline, SwitchAction)
            or baseline.on
        ):
            return baseline
        inputs = self._inputs() or GateInputs()
        max_age = timedelta(seconds=self._settings.inputs_max_age_ticks * self._settings.tick_s)
        fresh = inputs.ts is not None and now - inputs.ts <= max_age
        ps = self._program_safety(device, runtime, now, inputs, fresh=fresh)
        if program_running(device, ps, now) is False:
            return baseline
        log.info("safety.program_release_keeps_running", device_id=device.id)
        return None

    # --- EV (PR 6-I, ``safety.flex``) --------------------------------------------------------

    def ev_mode(self, device: DeviceConfig) -> EvMode:
        """The effective EV mode of a charger (the injected lookup, else its default)."""
        default = device.ev.default_mode if device.ev is not None else EV_MODE_DEFAULT
        if self._ev_modes is None:
            return default
        try:
            return self._ev_modes(device.id)
        except Exception:
            log.exception("safety.ev_mode_failed", device_id=device.id)
            return EvMode.OFF  # unknown runtime state: no increase at all (conservative)

    def _ev_band(self, device_id: str, now: datetime) -> DeviceBand | None:
        if self._plan is None:
            return None
        try:
            return device_band_now(self._plan(now), device_id, now)
        except Exception:
            log.exception("safety.ev_plan_failed")
            return None

    def _ev_safety(
        self, device: DeviceConfig, now: datetime, inputs: GateInputs | None = None
    ) -> EvSafety:
        """E1-E6 inputs of a charger: mode, allowance, connection, battery lock, read-back."""
        control = device.control
        if isinstance(control, LoadpointControl):
            return self._loadpoint_ev_safety(device, control, now, inputs)
        if not isinstance(control, ChargerControl):
            return EvSafety()
        inputs = inputs if inputs is not None else (self._inputs() or GateInputs())
        state = self._states(device.id)
        observed = _observed_charge(state)
        mode = self.ev_mode(device)
        connected = None if state is None else state.connected
        allowance = ev_allowance_w(
            mode,
            control,
            active_phases(control, None, observed),
            connected=connected,
            band=self._ev_band(device.id, now),
        )
        low: float | None = None
        high: float | None = None
        actuator = self._actuators.get(device.id)
        if isinstance(actuator, ChargerLimits):
            low, high = actuator.current_range_a()
        return EvSafety(
            mode=mode,
            allowance_w=allowance,
            connected=connected,
            battery_locked=self._battery_locked(inputs),
            observed=observed,
            entity_min_a=low,
            entity_max_a=high,
            idle_since=self._ev_idle_since.get(device.id),
        )

    def _loadpoint_ev_safety(
        self,
        device: DeviceConfig,
        control: LoadpointControl,
        now: datetime,
        inputs: GateInputs | None,
    ) -> EvSafety:
        """L2/E3/E6 inputs of an evcc loadpoint: the EV mode's allowance (the user's ``now`` or a
        planned grid interval of ``target``), the connection, the battery lock."""
        inputs = inputs if inputs is not None else (self._inputs() or GateInputs())
        state = self._states(device.id)
        connected = None if state is None else state.connected
        mode = self.ev_mode(device)
        return EvSafety(
            mode=mode,
            allowance_w=loadpoint_allowance_w(
                mode, control, connected=connected, band=self._ev_band(device.id, now)
            ),
            connected=connected,
            battery_locked=self._battery_locked(inputs),
        )

    def _lp_safety(self, device: DeviceConfig) -> LoadpointSafety:
        """evcc's observed state and its own ``minCurrent`` (L1, L2)."""
        if not isinstance(device.control, LoadpointControl):
            return LoadpointSafety()
        state = self._states(device.id)
        observed: LoadpointAction | None = None
        if (
            state is not None
            and state.known
            and state.mode in ("off", "smart", "now")
            and state.max_current_a is not None
        ):
            observed = LoadpointAction(
                mode=state.mode,
                max_current_a=state.max_current_a,
                limit_soc_pct=state.limit_soc_pct,
            )
        actuator = self._actuators.get(device.id)
        minimum = actuator.min_current_a() if isinstance(actuator, LoadpointLimits) else None
        return LoadpointSafety(observed=observed, min_current_a=minimum)

    def _battery_locked(self, inputs: GateInputs) -> bool:
        """E6: no home battery, or SunCore holds (and has confirmed) a discharge lock."""
        if not inputs.battery_present:
            return True
        runtime = self._runtimes.get(BATTERY_ASSET_ID)
        if runtime is None or not runtime.under_control or runtime.release_pending:
            return False
        held = runtime.last_written
        soc = self._battery_live().soc_pct
        return holds_discharge_lock(held if isinstance(held, BatteryAction) else None, soc)

    def _ev_lock(self, now: datetime) -> bool:
        """B4 with E6: a charger SunCore may drive (not shadow) may draw grid power now."""
        inputs = self._inputs() or GateInputs()
        for device_id in self._actuators:
            device = self._devices(device_id)
            if device is None or not isinstance(device.control, ChargerControl | LoadpointControl):
                continue
            if self.modes_of(device_id).effective is OperatingMode.SHADOW:
                continue
            if self._watchdog.pause_reason(device_id, now) is not None:
                continue
            ev = self._ev_safety(device, now, inputs)
            if isinstance(device.control, LoadpointControl):
                state = self._states(device_id)
                charging = state is not None and state.on is True
            else:
                charging = ev.observed is not None and ev.observed.effective_current_a > 0
            if ev.allowance_w > 0 and (ev.connected is True or charging):
                return True
        return False

    # --- EV idle tracking and staged release (review 6-I A1, M2, M3) -----------------------

    def _track_idle(self, device_id: str, observed: ChargeAction | None, now: datetime) -> None:
        """Remember since when a charger has been seen not charging (unknown = forget)."""
        if observed is None or observed.effective_current_a > CURRENT_TOLERANCE_A:
            self._ev_idle_since.pop(device_id, None)
            return
        self._ev_idle_since.setdefault(device_id, now)

    def _track_chargers(self, now: datetime) -> None:
        for device_id in self._actuators:
            device = self._devices(device_id)
            if device is None or not isinstance(device.control, ChargerControl):
                continue
            self._track_idle(device_id, _observed_charge(self._states(device_id)), now)

    def _ev_release_due(
        self, device: DeviceConfig, runtime: DeviceRuntime, observed: Action | None, now: datetime
    ) -> tuple[bool, datetime | None]:
        """``(pause now, due)`` of a charger's release; ``due`` ``None`` = release at once.

        A1: restoring other phases needs the car paused for ``phase_switch_pause_s`` (E2 also
        for a release); while it charges it is paused first. M3: while §14a dims or its
        cool-down runs, a baseline that charges is not restored on a flagged charger; the
        pause is the safe state until then.
        """
        control = device.control
        baseline = runtime.baseline
        if not isinstance(control, ChargerControl) or not isinstance(baseline, ChargeAction):
            return False, None
        current = observed if isinstance(observed, ChargeAction) else None
        charging = current is None or current.effective_current_a > CURRENT_TOLERANCE_A
        due: datetime | None = None
        pause_now = False
        if (
            baseline.phases is not None
            and control.phases_role is not None
            and (current is None or current.phases != baseline.phases)
        ):
            pause = timedelta(seconds=control.phase_switch_pause_s)
            if charging:
                pause_now, due = True, now + pause
            else:
                since = self._ev_idle_since.get(device.id)
                ready = (since if since is not None else now) + pause
                if ready > now:
                    due = ready
        if device.para14a and baseline.effective_current_a > CURRENT_TOLERANCE_A:
            inputs = self._inputs()
            active = inputs is None or inputs.para14a_status is not Para14aStatus.INACTIVE
            hold = para14a_hold_s(self._grid_memory, now, self._settings.safe_state_cooldown_s)
            if active or hold > 0:
                wait = EV_RELEASE_RECHECK_S if active else min(hold, EV_RELEASE_RECHECK_S)
                recheck = now + timedelta(seconds=max(1.0, wait))
                due = recheck if due is None else max(due, recheck)
                pause_now = pause_now or charging
        return pause_now, due

    async def _stage_ev_release(  # noqa: PLR0917
        self,
        intent: Intent,
        device: DeviceConfig,
        runtime: DeviceRuntime,
        actuator: Actuator,
        observed: Action | None,
        reason: Reason,
        now: datetime,
        mode: OperatingMode,
    ) -> Decision | None:
        """Pause a charger now and restore its baseline later (``poll``), or ``None``."""
        pause_now, due = self._ev_release_due(device, runtime, observed, now)
        if due is None:
            return None
        updated = runtime
        if pause_now:
            pause = ChargeAction(current_a=0.0)
            try:
                await actuator.apply(
                    Intent(
                        id=f"evpause:{device.id}:{now.isoformat()}",
                        ts=now,
                        asset_id=device.id,
                        action=pause,
                        reasons=(REASON_EV_RELEASE_STAGED, reason),
                        origin=Origin.SAFETY,
                    )
                )
            except Exception as exc:
                log.warning("safety.release_failed", device_id=device.id, error=str(exc)[:200])
                return await self._decide(
                    intent, DecisionKind.FAILED, now, (REASON_RELEASE_FAILED, reason), mode
                )
            updated = updated.model_copy(
                update={"last_written": pause, "last_write_ts": now}
            ).with_switch(now, on=False)
            self._ev_idle_since[device.id] = now
        updated = updated.model_copy(
            update={"release_due_ts": due, "release_due_reason": reason.key}
        )
        await self._save(updated)
        return await self._decide(
            intent,
            DecisionKind.HELD,
            now,
            (REASON_EV_RELEASE_STAGED, reason),
            mode,
            held_until=due,
        )

    # --- grid (PR 6-F, ``safety.grid``) ------------------------------------------------------

    @property
    def grid_memory(self) -> GridMemory:
        """The island and §14a history the cool-down (G6) is judged with."""
        return self._grid_memory

    def seed_grid_memory(self, memory: GridMemory) -> None:
        """Add a remembered island/§14a history (the app restores it from grid events after a
        restart); merged conservatively, so a seed never shortens a running hold."""
        self._grid_memory = merge_grid_memory(self._grid_memory, memory)

    def _observe_grid(self) -> None:
        """Advance the island/§14a memory with the newest snapshot (idempotent per snapshot)."""
        inputs = self._inputs()
        if inputs is None or inputs.ts is None:
            return
        self._grid_memory = advance_grid_memory(
            self._grid_memory, inputs.ts, inputs.grid_state, inputs.para14a_status
        )

    def _grid_safety(
        self, inputs: GateInputs, now: datetime, device: DeviceConfig | None
    ) -> GridSafety:
        """The grid situation an intent is judged with (G2-G6).

        The §14a sum of the *other* flagged devices takes the upper bound of each estimate,
        raised to the expected power of a write still in flight (a pending read-back, or a
        confirmed write within the device's settle time: the estimate may not show it yet), and,
        conservatively, every increase already let through against the same snapshot; an
        unknown estimate makes the sum unknown (no increase of a flagged device while dimmed).
        """
        self._observe_grid()
        max_age = timedelta(seconds=self._settings.inputs_max_age_ticks * self._settings.tick_s)
        fresh = inputs.ts is not None and now - inputs.ts <= max_age
        others: float | None = 0.0
        for device_id in inputs.para14a_devices:
            if device is not None and device_id == device.id:
                continue
            estimate = inputs.estimates.get(device_id)
            if estimate is None or estimate.quality not in (Quality.OK, Quality.STALE):
                others = None
                break
            assert others is not None
            others += self._para14a_power_w(device_id, estimate, inputs.ts)
        if others is not None and inputs.ts is not None:
            others += self._claimed_w()
        cooldown = self._settings.safe_state_cooldown_s
        return GridSafety(
            grid_state=inputs.grid_state,
            para14a_status=inputs.para14a_status,
            para14a_budget_w=inputs.para14a_budget_w,
            para14a_others_w=others,
            island_hold_s=island_hold_s(self._grid_memory, now, cooldown),
            para14a_hold_s=para14a_hold_s(self._grid_memory, now, cooldown),
            fuse_limit_w=inputs.fuse_limit_w,
            inputs_fresh=fresh,
        )

    def _para14a_power_w(
        self, device_id: str, estimate: PowerEstimate, snapshot_ts: datetime | None
    ) -> float:
        """Upper power of another §14a device, including a write the estimate may not show.

        A write is in flight while it is sent and not read back (the settle wait), while an
        unconfirmed read-back is pending, or while the snapshot behind the estimate was taken
        before the device settled (write + settle time + one tick).
        """
        power = estimate.upper_w
        runtime = self._runtimes.get(device_id)
        config = self._devices(device_id)
        if config is None:
            return power
        in_flight: list[Action] = []
        writing = self._writing.get(device_id)
        if writing is not None:
            in_flight.append(writing)
        if runtime is None:
            runtime = DeviceRuntime(device_id=device_id)
        if runtime.pending_action is not None:
            in_flight.append(runtime.pending_action)
        if (
            runtime.last_written is not None
            and runtime.last_write_ts is not None
            and (
                snapshot_ts is None
                or (snapshot_ts - runtime.last_write_ts).total_seconds()
                < self._settle_s(config) + self._settings.tick_s
            )
        ):
            in_flight.append(runtime.last_written)
        for action in in_flight:
            expected = expected_power_w(action, config)
            if expected is not None:
                power = max(power, expected)
        return power

    def _settle_s(self, device: DeviceConfig | None) -> float:
        if device is not None and device.settle_s is not None:
            return float(device.settle_s)
        return self._settings.default_settle_s

    async def _count_failure(self, device_id: str, now: datetime) -> None:
        count = self._failures.get(device_id, 0) + 1
        self._failures[device_id] = count
        if count >= MAX_CONSECUTIVE_FAILURES:
            self._failures.pop(device_id, None)
            self._watchdog.trip(device_id, REASON_WRITE_FAILURES, now)
            await self.release_device(device_id, REASON_WRITE_FAILURES, origin=Origin.SAFETY)

    def _lock(self, device_id: str) -> asyncio.Lock:
        lock = self._locks.get(device_id)
        if lock is None:
            lock = self._locks[device_id] = asyncio.Lock()
        return lock

    async def _runtime(self, device_id: str) -> DeviceRuntime:
        runtime = self._runtimes.get(device_id)
        if runtime is None:
            loaded = await self._store.load_runtime(device_id)
            # Saved while the store was read (a concurrent write path): that one is newer.
            runtime = self._runtimes.get(device_id)
            if runtime is None:
                runtime = loaded if loaded is not None else DeviceRuntime(device_id=device_id)
                self._runtimes[device_id] = runtime
        return runtime

    async def _save(self, runtime: DeviceRuntime) -> None:
        self._runtimes[runtime.device_id] = runtime
        await self._store.save_runtime(runtime)

    async def _decide(
        self,
        intent: Intent,
        kind: DecisionKind,
        now: datetime,
        reasons: tuple[Reason, ...],
        mode: OperatingMode,
        *,
        expires_at: datetime | None = None,
        held_until: datetime | None = None,
        observed: Action | None = None,
    ) -> Decision:
        decision = Decision(
            intent=intent,
            kind=kind,
            ts=now,
            reasons=reasons,
            mode=mode,
            expires_at=expires_at,
            held_until=held_until,
            observed=observed,
        )
        await self._sink(decision)
        return decision

    def _now(self) -> datetime:
        now = self._clock()
        if now.tzinfo is None or now.utcoffset() is None:
            msg = "SafetyGate clock must return a timezone-aware datetime"
            raise ValueError(msg)
        return now


def _protection_due(
    device: DeviceConfig | None,
    runtime: DeviceRuntime,
    now: datetime,
    observed: Action | None = None,
) -> datetime | None:
    """When a release may switch the device without breaking min run/pause (``None`` = now).

    Restoring the baseline is a switch only if the device's current state (observed, else
    the last written action) and the baseline differ in on/off; then the minimum run time
    (switching off) or pause time (switching on) counted from the last switch must have
    elapsed.
    """
    current = observed if observed is not None else runtime.last_written
    if device is None or current is None or runtime.baseline is None:
        return None
    before = action_turns_on(current, device)
    target = action_turns_on(runtime.baseline, device)
    if before is None or target is None or before == target:
        return None
    if target:
        since, limit = runtime.last_off_ts, device.min_pause_s
    else:
        since, limit = runtime.last_on_ts, device.min_run_s
    if since is None or limit <= 0:
        return None
    due = since + timedelta(seconds=limit)
    return due if due > now else None


def _owed_setpoint(
    device: DeviceConfig,
    runtime: DeviceRuntime,
    observed: Action | None,
    restored: Action | None,
    writing: Action | None,
) -> tuple[SetpointAction | None, SetpointAction | None]:
    """``(the user's set-point, SunCore's)`` when a release may not have reached the device.

    * A set-point SunCore sent is not reported yet: an integration may drop the release because
      it still believes the old value (``lg_thinq`` does), and the lift appears afterwards.
    * A heat pump is switched off: the driver sends nothing, so the lift would be what the user
      finds after switching it on again. Heat pumps only: an air conditioner is often off, its
      set-point belongs to a mode, and waiting for it would block a permitted switch-on.
    """
    unreported = writing or runtime.pending_action
    if isinstance(observed, SetpointAction):
        # A *confirmed* write that no longer shows is the user's change: nothing is owed then.
        left = unreported
        if (
            isinstance(left, SetpointAction)
            and isinstance(restored, SetpointAction)
            and not action_matches(left, observed)
            and not action_matches(left, restored)
        ):
            return restored, left
        return None, None
    left = unreported or runtime.last_written
    if (
        device.kind is not DeviceKind.HEAT_PUMP
        or observed != SwitchAction(on=False)
        or not isinstance(left, SetpointAction)
    ):
        return None, None
    if isinstance(restored, SetpointAction):
        user = restored
    elif runtime.base_setpoint_c is not None:  # switching off made "off" the baseline
        user = SetpointAction(setpoint_c=runtime.base_setpoint_c, base_c=runtime.base_setpoint_c)
    else:
        return None, None
    return (None, None) if action_matches(left, user) else (user, left)


def _was_transition(action: Action, device: DeviceConfig, runtime: DeviceRuntime) -> bool:
    """Fallback when no state reader exists: compare with what we last wrote."""
    if runtime.last_written is None:
        return False
    before = action_turns_on(runtime.last_written, device)
    after = action_turns_on(action, device)
    return before is not None and after is not None and before != after


def _observed_charge(state: DeviceState | None) -> ChargeAction | None:
    """The charger's observed state as a ``ChargeAction`` (``None`` = unknown)."""
    if state is None or not state.known or state.on is None:
        return None
    current = state.value if state.value is not None and state.value >= 0 else 0.0
    return ChargeAction(current_a=current if state.on else 0.0, phases=state.phases)


def _changes_phases(action: Action, state: DeviceState | None) -> bool:
    """A charge that sets phases other than the observed ones (E2 bookkeeping)."""
    return (
        isinstance(action, ChargeAction)
        and action.phases is not None
        and state is not None
        and state.phases is not None
        and state.phases != action.phases
    )


def _no_device(_: str) -> DeviceConfig | None:
    return None


def _no_state(_: str) -> DeviceState | None:
    return None


def _no_inputs() -> GateInputs | None:
    return None


_DEFAULT_POLICY: Final = OverridePolicy()


__all__ = [
    "MAX_CONSECUTIVE_FAILURES",
    "REASON_EMERGENCY_STOP",
    "REASON_ORPHANED",
    "REASON_OVERRIDE_HELD",
    "REASON_SHADOW_MODE",
    "Clock",
    "DecisionSink",
    "DeviceLookup",
    "GateInputs",
    "InputsProvider",
    "SafetyGate",
    "Sleeper",
    "StateReader",
]

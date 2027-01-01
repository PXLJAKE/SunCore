# SPDX-License-Identifier: Apache-2.0
"""The battery band of the plan -> ``BatteryAction`` intents (Phase 4 WP10, ADR-0013).

Deterministic, time injected, ``core`` only. Per tick the controller translates the band of the
plan interval covering ``now`` - only while the plan is fresh, like the gate - into the state it
wants the battery adapter to hold:

* ``grid_charge_max_w > 0`` -> ``grid_charge_w`` (rounded down to ``grid_step_w``, at most the
  battery's and the adapter's limit) - only if the adapter can force charging; otherwise no
  intent and the reason ``controller.battery.grid_charge_unsupported`` (the plan still shows
  the planned grid charging; Kostal REST has no charge set-point);
* ``discharge_lock`` -> ``max_discharge_w = 0`` where the adapter caps discharging, else (a
  ``min_soc`` adapter such as Kostal REST) ``min_soc_pct`` = the live SoC rounded **up** to
  the entity step, never below the effective reserve;
* ``charge_lock`` -> ``max_charge_w = 0`` where the adapter caps charging (ADR-0031), never below
  the reserve; off for the rest of the planned lock once the export reached its limit; after any
  end it returns after ``relock_s`` at the earliest;
* nothing planned -> ``None`` = the adapter's baseline: a ``ReleaseAction`` while the gate
  still holds something, otherwise no intent at all.

The reserve is the floor of every ``min_soc_pct`` SunCore writes; SunCore does not hold a
permanent reserve floor on the inverter (that would keep the battery under SunCore's control
around the clock and could lower the user's own floor - ``None`` = baseline). Grid charging
wins over a lock in the same interval (the planner never plans both).

Against oscillation: intents only on change of the wanted state; a power change smaller than
``hysteresis_w`` keeps the held value; a ``min_soc`` lock is moved only when the SoC rose a full
step above it; after the plan ended a lock the next one waits ``relock_s`` (ADR-0025; not the
lock for a charging EV); at most one new intent per ``interval_s``; the same intent is repeated
(after a shadow, proposed or rejected decision) at most every ``repeat_s``. The battery stays in
shadow by default - the gate decides what is written.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Final

from suncore.controller.export import lift_battery_charge_cap
from suncore.controller.grid import GridHolds, GridInputs
from suncore.controller.reasons import (
    BATTERY_BLOCKED,
    BATTERY_CHARGE_LIMITED,
    BATTERY_CHARGE_LOCK,
    BATTERY_CHARGE_LOCK_UNSUPPORTED,
    BATTERY_CHARGE_NO_ROOM,
    BATTERY_DISCHARGE_LOCK,
    BATTERY_DISCHARGE_LOCK_UNSUPPORTED,
    BATTERY_EV_LOCK,
    BATTERY_GRID_CHARGE,
    BATTERY_GRID_CHARGE_UNSUPPORTED,
    BATTERY_LOCK_WAITS,
    BATTERY_MANUAL_CHARGE,
    BATTERY_MANUAL_LIMITED,
    BATTERY_MANUAL_NO_ROOM,
    BATTERY_NO_PLAN,
    BATTERY_RELEASE,
    BATTERY_TARGET_REACHED,
    EXPORT_BATTERY_CAP_LIFTED,
    GRID_BATTERY_ISLAND,
    GRID_BATTERY_NO_GRID_CHARGE,
    GRID_BATTERY_SUPPORT,
)
from suncore.core.battery import (
    BATTERY_ASSET_ID,
    SOC_LOCK_TOLERANCE_PCT,
    BatteryAction,
    BatteryCapability,
    BatteryModel,
    BatteryRanges,
    ManualCharge,
    PhaseGuard,
    round_up_to_step,
)
from suncore.core.control import Plan, battery_band_now
from suncore.core.decisions import (
    Decision,
    DecisionKind,
    Intent,
    Origin,
    Reason,
    ReleaseAction,
)
from suncore.core.grid import GridState, Para14aStatus

_BLOCK_GAP: Final = timedelta(minutes=15)
"""Without a fresh plan for longer than this, a reached charge target is forgotten."""
_TARGET_TOLERANCE_PCT: Final = 0.05
"""A little more than the gate's, so the controller ends a charge before the gate refuses it."""


@dataclass(frozen=True, slots=True)
class BatteryControlSettings:
    interval_s: float = 60.0
    """At most one new battery intent per this many seconds."""
    repeat_s: float = 900.0
    """The same intent again (after shadow/proposed/rejected) at most this often."""
    hysteresis_w: float = 300.0
    """A grid-charge power change below this keeps the held power."""
    grid_step_w: float = 100.0
    """Grid-charge powers are multiples of this (rounded down)."""
    manual_margin_w: float = 500.0
    """A charge from the grid (manual or planned) stays this far below the import and phase
    headroom, so a small load change does not end it (more than ``hysteresis_w``)."""
    relock_s: float = 600.0
    """A discharge lock starts at the earliest this long after the plan, or the battery's help at
    the import limit, ended the last one. A planned charge that had to make room waits as long
    before it starts or rises again, so a load that cycles does not switch the battery along."""
    pending_timeout_s: float = 300.0
    """An intent without a reported decision is forgotten after this (a lost submission)."""


@dataclass(frozen=True, slots=True)
class BatteryControlInputs:
    """What the composition root tells the controller about the battery adapter each tick."""

    capabilities: frozenset[BatteryCapability]
    ranges: BatteryRanges
    model: BatteryModel
    reserve_pct: float
    held: BatteryAction | None = None
    """What the gate holds (``runtime.last_written``; ``None`` = baseline / not controlled)."""
    under_control: bool = False
    blocked: Reason | None = None
    """Emergency stop, watchdog pause, override hold, pending release: no intents."""
    release_pending: bool = False
    """The gate is releasing the battery: a held lock no longer counts (E6, review 6-I H1)."""
    manual: ManualCharge | None = None
    """The user's running manual charge (ADR-0024); it wins over the plan."""
    phases: PhaseGuard | None = None
    battery_w: float | None = None
    """The live battery power (+ = charging), for the per-phase headroom."""


@dataclass(frozen=True, slots=True)
class BatteryView:
    """The controller's battery decision of the tick (control state, "Why?")."""

    wanted: BatteryAction | None
    """The state the plan asks for (``None`` = baseline)."""
    reasons: tuple[Reason, ...]
    intent_id: str | None = None
    last_decision: DecisionKind | None = None


class BatteryIntents:
    """Stateful translation of the plan's battery band into gate intents (one battery)."""

    def __init__(self, settings: BatteryControlSettings | None = None) -> None:
        self._settings = settings if settings is not None else BatteryControlSettings()
        self._last_submit: datetime | None = None
        self._last_action: BatteryAction | ReleaseAction | None = None
        self._last_kind: DecisionKind | None = None
        self._pending: str | None = None
        self._seq = 0
        self._band_seen: datetime | None = None
        self._charged_to: float | None = None
        """The planned charge target reached in the running block of grid charging."""
        self._locked = False
        self._unlocked_at: datetime | None = None
        self._squeezed_at: datetime | None = None
        """When a planned charge last had to make room below the import limit."""
        self._capped = False
        self._needed_at_limit = False
        """The export reached its limit during this planned charge lock: it is off until it ends."""
        self._uncapped_at: datetime | None = None
        """When SunCore last let the battery charge again, for whatever reason."""
        self.view: BatteryView | None = None

    @property
    def settings(self) -> BatteryControlSettings:
        return self._settings

    # --- the wanted state --------------------------------------------------------------------

    def wanted(  # noqa: PLR0911 - one return per state
        self,
        now: datetime,
        plan: Plan,
        inputs: BatteryControlInputs,
        soc_pct: float | None,
        *,
        ev_lock: bool = False,
        room_w: float = math.inf,
    ) -> tuple[BatteryAction | None, tuple[Reason, ...]]:
        """The state the plan asks for now and why (pure apart from the held state
        and the remembered charge target, lock and squeeze).

        ``room_w`` is what the house connection has free for a charge (:meth:`_room_w`).

        ``ev_lock`` (PR 6-I, E6): an EV may draw grid power now; the house battery must not
        discharge into it, so a discharge lock is wanted (unless the plan charges from the
        grid), also without a fresh plan."""
        band, fresh = battery_band_now(plan, now)
        if band is None or not fresh:
            if ev_lock:
                return self._lock(inputs, soc_pct, ev=True)
            return None, (Reason(key=BATTERY_NO_PLAN),)
        grid_max = band.grid_charge_max_w or 0.0
        target = band.grid_charge_target_soc_pct  # ADR-0023: "charge until"
        stop = min(
            inputs.model.max_soc_pct, band.max_soc_pct or 100.0, 100.0 if target is None else target
        )
        self._note_target(now, grid_max, stop, soc_pct)
        self._needed_at_limit &= band.charge_lock
        if self._locked and not band.discharge_lock:
            self._locked = False
            # A lock that becomes a charge, or stays for the EV, did not free the battery.
            if grid_max <= 0 and not ev_lock:
                self._unlocked_at = now
        if grid_max > 0 and self._charged_to is None:
            action, reasons = self._planned_charge(now, grid_max, stop, inputs, room_w)
            if action is not None or not (ev_lock or band.discharge_lock):
                return action, reasons
            # No charge now, but the lock it stood in for still holds.
        if ev_lock:
            self._locked = self._locked or band.discharge_lock
            return self._lock(inputs, soc_pct, ev=not band.discharge_lock)
        if band.discharge_lock:
            wait = self._relock_wait_s(now)
            if wait > 0:
                return None, (
                    Reason(key=BATTERY_LOCK_WAITS, args={"remaining_s": math.ceil(wait)}),
                )
            self._locked = True
            return self._lock(inputs, soc_pct, ev=False)
        if grid_max > 0:
            return None, (Reason(key=BATTERY_TARGET_REACHED, args={"target_soc_pct": round(stop)}),)
        if band.charge_lock:
            return self._charge_lock(now, inputs, soc_pct)
        return None, ()

    def _charge_lock(
        self, now: datetime, inputs: BatteryControlInputs, soc_pct: float | None
    ) -> tuple[BatteryAction | None, tuple[Reason, ...]]:
        """The surplus goes to the grid, the battery does not charge (it may still discharge)."""
        allowed = inputs.ranges.max_charge_w
        if (
            BatteryCapability.CHARGE_LIMIT not in inputs.capabilities
            or allowed is None
            or not allowed.contains(0.0)
        ):
            return None, (Reason(key=BATTERY_CHARGE_LOCK_UNSUPPORTED),)
        if soc_pct is None or soc_pct < inputs.reserve_pct:
            return None, ()
        if self._needed_at_limit:
            return None, (Reason(key=EXPORT_BATTERY_CAP_LIFTED),)
        if self._within(now, self._uncapped_at):
            assert self._uncapped_at is not None
            wait = self._settings.relock_s - (now - self._uncapped_at).total_seconds()
            return None, (Reason(key=BATTERY_LOCK_WAITS, args={"remaining_s": math.ceil(wait)}),)
        return BatteryAction(max_charge_w=0.0), (Reason(key=BATTERY_CHARGE_LOCK),)

    def _relock_wait_s(self, now: datetime) -> float:
        """Seconds until the plan may hold the battery again (0 = now)."""
        if self._locked or self._unlocked_at is None:
            return 0.0
        if not self._within(now, self._unlocked_at):
            return 0.0
        return self._settings.relock_s - (now - self._unlocked_at).total_seconds()

    def _within(self, now: datetime, since: datetime | None) -> bool:
        """``now`` is less than ``relock_s`` after ``since`` (a clock set back ends the wait)."""
        return since is not None and (0 <= (now - since).total_seconds() < self._settings.relock_s)

    def _note_help(self, now: datetime, *, lifted: bool, near_limit: bool) -> None:
        """The battery helps at the import limit until the house was calm for ``relock_s``, not
        only until the oven pauses."""
        if (lifted and self._locked) or (near_limit and self._relock_wait_s(now) > 0):
            self._locked, self._unlocked_at = False, now

    def _note_cap(self, now: datetime, wanted: BatteryAction | None, *, lifted: bool) -> None:
        capped = wanted is not None and wanted.max_charge_w is not None
        if lifted or (self._capped and not capped):
            self._uncapped_at = now
        self._needed_at_limit |= lifted
        self._capped = capped

    def _note_target(
        self, now: datetime, grid_max: float, stop: float, soc_pct: float | None
    ) -> None:
        """Remember that the running block reached its target: the house may use the battery
        again without a new start for every percent."""
        seen, self._band_seen = self._band_seen, now
        if (
            grid_max <= 0
            or (seen is not None and now - seen > _BLOCK_GAP)  # no plan or blocked meanwhile
            or (self._charged_to is not None and stop > self._charged_to + 1.0)
        ):
            self._charged_to = None  # the block is over, or a new plan wants clearly more
        if grid_max > 0 and soc_pct is not None and soc_pct >= stop - _TARGET_TOLERANCE_PCT:
            self._charged_to = stop

    def _room_w(
        self,
        inputs: BatteryControlInputs,
        import_limit_w: float | None,
        deficit_w: float | None,
        reserve_w: float,
    ) -> float:
        """What the house connection has free for a charge. Unknown limits or
        values lower nothing here: the gate refuses on them."""
        room = math.inf
        if import_limit_w is not None and deficit_w is not None:
            room = import_limit_w - deficit_w - reserve_w
        if inputs.phases is not None:
            bound = inputs.phases.charge_bound_w(inputs.battery_w)
            room = min(room, math.inf if bound is None else bound)
        return room

    def _planned_charge(
        self,
        now: datetime,
        grid_max: float,
        stop: float,
        inputs: BatteryControlInputs,
        room_w: float,
    ) -> tuple[BatteryAction | None, tuple[Reason, ...]]:
        """The planned charge, lowered to ``room_w`` less the margin: down with the next
        intent, up or started again only after ``relock_s`` without having to make room."""
        held = (inputs.held.grid_charge_w if inputs.held is not None else None) or 0.0
        margin = self._settings.manual_margin_w
        allowed = inputs.ranges.grid_charge_w
        if allowed is not None and math.isclose(allowed.low, allowed.high):
            # All or nothing: it starts with the margin to spare and stays on without it.
            fits = (room_w if held > 0 else room_w - margin) >= allowed.high
            power = grid_max if fits else 0.0
        else:
            power = min(grid_max, room_w - margin)
        step = self._settings.grid_step_w
        no_room = power < step <= grid_max
        if no_room or power < min(grid_max, held) - self._settings.hysteresis_w:
            self._squeezed_at = now
        waits = self._within(now, self._squeezed_at)
        if no_room or (waits and held <= 0):
            return None, (Reason(key=BATTERY_CHARGE_NO_ROOM),)
        if waits:
            power = min(power, held)
        grid = self._grid_power(power, inputs)
        if grid is None:
            return None, (
                Reason(key=BATTERY_GRID_CHARGE_UNSUPPORTED, args={"power_w": round(grid_max)}),
            )
        reasons = [Reason(key=BATTERY_GRID_CHARGE, args={"power_w": round(grid)})]
        if grid < self._full_charge_w(grid_max, inputs) - self._settings.hysteresis_w:
            reasons.append(Reason(key=BATTERY_CHARGE_LIMITED, args={"planned_w": round(grid_max)}))
        return self._charge(grid, stop, inputs), tuple(reasons)

    @staticmethod
    def _full_charge_w(grid_max: float, inputs: BatteryControlInputs) -> float:
        """The planned power as far as battery and adapter can follow it."""
        allowed = inputs.ranges.grid_charge_w
        top = math.inf if allowed is None else allowed.high
        return min(grid_max, inputs.model.max_charge_w, top)

    def manual(
        self, inputs: BatteryControlInputs, room_w: float
    ) -> tuple[BatteryAction | None, tuple[Reason, ...]]:
        """The user's manual charge as a state: its power, lowered to what the house connection
        has free."""
        manual = inputs.manual
        assert manual is not None
        room_w -= self._settings.manual_margin_w
        if room_w < self._settings.grid_step_w:
            return None, (Reason(key=BATTERY_MANUAL_NO_ROOM),)
        power = self._grid_power(min(manual.power_w, room_w), inputs)
        if power is None:
            return None, (
                Reason(
                    key=BATTERY_GRID_CHARGE_UNSUPPORTED, args={"power_w": round(manual.power_w)}
                ),
            )
        reasons = [
            Reason(
                key=BATTERY_MANUAL_CHARGE,
                args={"power_w": round(power), "target_soc_pct": round(manual.target_soc_pct)},
            )
        ]
        if power < manual.power_w - self._settings.hysteresis_w:
            reasons.append(
                Reason(key=BATTERY_MANUAL_LIMITED, args={"wanted_w": round(manual.power_w)})
            )
        return self._charge(power, manual.target_soc_pct, inputs), tuple(reasons)

    @staticmethod
    def _charge(power_w: float, stop_pct: float, inputs: BatteryControlInputs) -> BatteryAction:
        """Forced charging, with the SoC to stop at handed over where the adapter takes one
        (ADR-0024: the integration then ends the charge also without SunCore)."""
        if BatteryCapability.MAX_SOC not in inputs.capabilities:
            return BatteryAction(grid_charge_w=power_w)
        stop = min(stop_pct, inputs.model.max_soc_pct)
        return BatteryAction(grid_charge_w=power_w, max_soc_pct=stop)

    def _lock(
        self, inputs: BatteryControlInputs, soc_pct: float | None, *, ev: bool
    ) -> tuple[BatteryAction | None, tuple[Reason, ...]]:
        """A discharge lock in the adapter's terms (``max_discharge_w`` 0, else ``min_soc``)."""
        caps = inputs.capabilities
        key = BATTERY_EV_LOCK if ev else BATTERY_DISCHARGE_LOCK
        if BatteryCapability.DISCHARGE_LIMIT in caps and inputs.ranges.max_discharge_w is not None:
            return BatteryAction(max_discharge_w=0.0), (Reason(key=key),)
        if (
            BatteryCapability.MIN_SOC in caps
            and inputs.ranges.min_soc_pct is not None
            and soc_pct is not None
        ):
            floor = self._lock_floor(soc_pct, inputs)
            return BatteryAction(min_soc_pct=floor), (
                Reason(key=key, args={"min_soc_pct": round(floor)}),
            )
        return None, (Reason(key=BATTERY_DISCHARGE_LOCK_UNSUPPORTED),)

    @staticmethod
    def grid_override(  # noqa: PLR0917
        wanted: BatteryAction | None,
        reasons: tuple[Reason, ...],
        grid: GridInputs | None,
        holds: GridHolds,
        deficit_w: float | None,
        reserve_w: float,
    ) -> tuple[BatteryAction | None, tuple[Reason, ...], bool]:
        """The grid's say on the wanted state (PR 6-F); the flag marks an urgent release.

        * island: SunCore keeps nothing on the battery (no grid to charge from, a lock would
          leave the house without supply) - the inverter's own management carries the house;
        * §14a active or unknown, or a cool-down after island/§14a: no grid charging (G3/G6);
        * battery support (ADR-0018 decision 2): a discharge lock is lifted while the house
          deficit without the battery comes within ``reserve_w`` of the import limit, or is
          unknown.
        """
        if wanted is None or grid is None:
            return wanted, reasons, False
        if grid.grid_state is GridState.ISLAND:
            return None, (Reason(key=GRID_BATTERY_ISLAND),), True
        if (wanted.grid_charge_w or 0.0) > 0 and (
            grid.para14a.status is not Para14aStatus.INACTIVE
            or holds.island_s > 0
            or holds.para14a_s > 0
        ):
            return None, (Reason(key=GRID_BATTERY_NO_GRID_CHARGE), *reasons), True
        limit = grid.import_limit_w
        lock = (wanted.grid_charge_w or 0.0) <= 0 and (
            wanted.max_discharge_w is not None or wanted.min_soc_pct is not None
        )
        if lock and limit is not None and (deficit_w is None or deficit_w >= limit - reserve_w):
            return None, (Reason(key=GRID_BATTERY_SUPPORT, args={"limit_w": round(limit)}),), True
        return wanted, reasons, False

    def _grid_power(self, planned_w: float, inputs: BatteryControlInputs) -> float | None:
        allowed = inputs.ranges.grid_charge_w
        if BatteryCapability.GRID_CHARGE not in inputs.capabilities or allowed is None:
            return None
        if math.isclose(allowed.low, allowed.high):
            # A switch or a mode option: all or nothing - only if the plan allows the full power.
            return allowed.high if planned_w + 1.0 >= allowed.high else None
        step = self._settings.grid_step_w
        power = min(planned_w, inputs.model.max_charge_w, allowed.high)
        power = math.floor(power / step) * step if step > 0 else power
        if power <= 0:
            return None
        held = inputs.held.grid_charge_w if inputs.held is not None else None
        if held is not None and held > 0 and abs(held - power) < self._settings.hysteresis_w:
            return held
        return power

    def _lock_floor(self, soc_pct: float, inputs: BatteryControlInputs) -> float:
        soc_range = inputs.ranges.min_soc_pct
        assert soc_range is not None
        step = soc_range.step
        held = inputs.held.min_soc_pct if inputs.held is not None else None
        if (
            held is not None
            and held >= inputs.reserve_pct
            and soc_pct <= held + SOC_LOCK_TOLERANCE_PCT  # the same bound as discharge_lock_held
        ):
            # Still a lock by the same tolerance the gate and the EV logic use (review 6-I M1):
            # the floor is rounded up to the step, so a rising SoC rewrites it once per step.
            return held
        floor = max(inputs.reserve_pct, soc_pct)
        return min(soc_range.high, round_up_to_step(floor, step, soc_range.low))

    # --- the intent --------------------------------------------------------------------------

    def step(
        self,
        now: datetime,
        plan: Plan,
        inputs: BatteryControlInputs | None,
        soc_pct: float | None,
        *,
        grid: GridInputs | None = None,
        holds: GridHolds | None = None,
        deficit_w: float | None = None,
        reserve_w: float = 0.0,
        ev_lock: bool = False,
        export_over_limit: bool = False,
    ) -> Intent | None:
        """The battery intent of this tick (``None`` = nothing to submit).

        ``export_over_limit`` (PR 6-G, export chain step 2): the site's export has reached the
        effective export limit - SunCore's own charge cap is lifted so the battery absorbs
        before the inverter is curtailed (``controller.export.lift_battery_charge_cap``).
        """
        if inputs is None:
            self.view = None
            return None
        if inputs.blocked is not None:
            self.view = BatteryView(None, (Reason(key=BATTERY_BLOCKED), inputs.blocked))
            return None
        if (
            self._pending is not None
            and self._last_submit is not None
            and now - self._last_submit > timedelta(seconds=self._settings.pending_timeout_s)
        ):
            self._pending = None
        manual = inputs.manual
        limit = None if grid is None else grid.import_limit_w
        room = self._room_w(inputs, limit, deficit_w, reserve_w)
        if manual is not None:
            wanted, reasons = self.manual(inputs, room)
        else:
            wanted, reasons = self.wanted(now, plan, inputs, soc_pct, ev_lock=ev_lock, room_w=room)
        wanted, reasons, urgent = self.grid_override(
            wanted, reasons, grid, holds or GridHolds(), deficit_w, reserve_w
        )
        self._note_help(
            now,
            lifted=urgent and reasons[0].key == GRID_BATTERY_SUPPORT,
            near_limit=limit is not None
            and deficit_w is not None
            and deficit_w >= limit - reserve_w,
        )
        wanted, lifted = lift_battery_charge_cap(wanted, over_limit=export_over_limit)
        if lifted:
            reasons = (Reason(key=EXPORT_BATTERY_CAP_LIFTED), *reasons)
        self._note_cap(now, wanted, lifted=lifted)
        action: BatteryAction | ReleaseAction | None = wanted
        if wanted is None:
            action = ReleaseAction() if inputs.under_control else None
            if action is not None:
                reasons = (Reason(key=BATTERY_RELEASE), *reasons)
        elif inputs.under_control and inputs.held == wanted:
            action = None  # the gate holds exactly this
        elif (
            BatteryCapability.HARDWARE_FALLBACK in inputs.capabilities
            and inputs.held is not None
            and (inputs.held.grid_charge_w or 0.0) > 0
            and (wanted.grid_charge_w or 0.0) <= 0
        ):
            # A charge set-point has to run out before limits are written again (ADR-0024).
            action = ReleaseAction()
            reasons = (Reason(key=BATTERY_RELEASE), *reasons)
        self.view = BatteryView(wanted, reasons, last_decision=self._last_kind)
        if action is None or self._pending is not None:
            return None
        # A grid release (island, §14a, battery support) goes out at once - once: a repeat
        # follows the normal spacing, so a refused release does not flood the log.
        first_urgent = urgent and isinstance(action, ReleaseAction) and action != self._last_action
        first_manual = (
            manual is not None
            and isinstance(action, BatteryAction)
            and (self._last_submit is None or manual.requested_at > self._last_submit)
        )
        if not first_urgent and not first_manual and not self._due(now, action):
            return None
        self._seq += 1
        intent = Intent(
            id=f"battery:{now.isoformat()}:{self._seq}",
            ts=now,
            asset_id=BATTERY_ASSET_ID,
            action=action,
            reasons=reasons,
            origin=Origin.USER
            if manual is not None and isinstance(action, BatteryAction)
            else Origin.CONTROLLER,
        )
        self._last_submit = now
        self._last_action = action
        self._last_kind = None
        self._pending = intent.id
        self.view = BatteryView(wanted, reasons, intent_id=intent.id)
        return intent

    def _due(self, now: datetime, action: BatteryAction | ReleaseAction) -> bool:
        last = self._last_submit
        if last is None:
            return True
        elapsed = now - last
        if elapsed < timedelta(0):
            return True  # the clock was set back
        if action != self._last_action:
            return elapsed >= timedelta(seconds=self._settings.interval_s)
        if self._last_kind in (DecisionKind.FAILED, None):
            return elapsed >= timedelta(seconds=self._settings.interval_s)
        return elapsed >= timedelta(seconds=self._settings.repeat_s)

    def report(self, decision: Decision) -> bool:
        """The gate's decision on our intent; ``True`` if it was ours and pending."""
        if decision.intent.asset_id != BATTERY_ASSET_ID or decision.intent.id != self._pending:
            return False
        self._pending = None
        self._last_kind = decision.kind
        if self.view is not None:
            self.view = BatteryView(
                self.view.wanted,
                self.view.reasons,
                intent_id=decision.intent.id,
                last_decision=decision.kind,
            )
        return True

    def reset_pending(self) -> None:
        """A submission was lost (transport error): the next tick may submit again."""
        self._pending = None


__all__ = [
    "BatteryControlInputs",
    "BatteryControlSettings",
    "BatteryIntents",
    "BatteryView",
]

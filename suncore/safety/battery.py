# SPDX-License-Identifier: Apache-2.0
"""Battery invariants B1-B10 (ADR-0013, ADR-0031) as pure functions, and the actuator protocol.

The battery is the first asset SunCore writes to that can **cause grid import on purpose**
(planned grid charging, a discharge lock) and that guards energy the user relies on (the
reserve). ADR-0013 replaces the Phase 3 rule "no SunCore-caused import" for the battery - and
only for the battery - by a bounded exception: a battery action that can cause import is
accepted only when a *fresh* plan interval covering ``now`` explicitly allows it and every
live bound holds at execution time. ADR-0024 adds one more permission for grid charging: the
user's own **manual charge** (power, target SoC, end time), which replaces the plan and price
conditions and nothing else. Devices keep the Phase 3 rule unchanged.

Everything here is pure: the gate builds a :class:`BatteryContext` from the intent, the
adapter's capabilities and live ranges, the takeover baseline, the live flows, the plan band
covering ``now``, the live import price and the battery configuration, and
:func:`evaluate_battery` returns every violation (empty = may be written). :func:`lease_violations`
is the subset the gate re-checks every tick while it holds an accepted battery state (the
lease, ADR-0013 decision 5): when the plan interval ends, the price leaves the policy, the SoC
reaches the maximum or the import limit would break, the lease ends and the gate restores the
baseline. Property tests: ``tests/safety/test_battery_invariants.py``.

Signs and units per ``core/units.py``: grid + = import, battery + = charging, W and %.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta, tzinfo
from typing import Final, Protocol, runtime_checkable

from suncore.core.balance import FlowSnapshot
from suncore.core.battery import (
    BATTERY_ACTION_FIELDS,
    FIELD_CAPABILITY,
    SOC_FIELDS,
    BatteryAction,
    BatteryCapability,
    BatteryModel,
    BatteryRanges,
    GridChargePolicy,
    ManualCharge,
    PhaseGuard,
    action_fields,
    round_up_to_step,
)
from suncore.core.control import PLAN_FRESH_INTERVALS, BatteryBand, Plan, battery_band_now
from suncore.core.decisions import Action, Reason
from suncore.core.grid import GridState
from suncore.core.signals import Quality
from suncore.safety.actuator import Actuator
from suncore.safety.grid import (
    NO_GRID_SAFETY,
    REASON_ISLAND_BATTERY,
    GridSafety,
    check_battery_grid,
)

POWER_TOLERANCE_W: Final = 1.0
"""Read-back and bound tolerance for battery powers (the adapters write whole watts)."""
SOC_TOLERANCE_PCT: Final = 0.01

REASON_BATTERY_MODEL_MISSING: Final = Reason(key="safety.battery_model_missing")
REASON_BATTERY_NO_CHANGE: Final = Reason(key="safety.battery_write_no_change")


# --- the battery actuator --------------------------------------------------------------------


@runtime_checkable
class BatteryActuator(Actuator, Protocol):
    """An :class:`Actuator` for the battery asset (``suncore.devices.battery``).

    ``apply`` receives an intent whose ``BatteryAction`` the gate already resolved (``None`` =
    baseline) and quantised; ``read_back`` reports the adapter's readable limits as a
    ``BatteryAction`` (fields it cannot read are ``None``). Only the gate calls ``apply``,
    ``release``, ``arm_fallback`` and ``keep_alive`` (``tests/safety/test_boundary.py``).
    """

    @property
    def capabilities(self) -> frozenset[BatteryCapability]:
        """What the adapter can execute (ADR-0013 decision 1)."""
        ...

    @property
    def settle_s(self) -> float:
        """Delay before the read-back (Kostal REST: one poll interval of 30 s plus margin)."""
        ...

    @property
    def heartbeat_s(self) -> float | None:
        """Re-write period of an accepted state while the lease holds (``None`` = none)."""
        ...

    def charging(self) -> bool:
        """SunCore started a grid charge and every write of it went through."""
        ...

    def ends_own_charge(self) -> bool:
        """The next release switches off a charge SunCore started, whatever its power reads."""
        ...

    def memory(self) -> dict[str, float]:
        """User settings at takeover that a ``BatteryAction`` cannot express (persisted)."""
        ...

    def recall(self, memory: Mapping[str, float], held: BatteryAction | None) -> None:
        """Before a release: what :meth:`memory` returned and the state SunCore held, for an
        adapter that was restarted since."""
        ...

    def forget(self) -> None:
        """SunCore let go without writing: whatever the entities show now is not SunCore's."""
        ...

    def ranges(self) -> BatteryRanges:
        """The live ranges of the writable limits (from the entities' attributes)."""
        ...

    def refusal(self) -> Reason | None:
        """A precondition that forbids every write right now (e.g. Kostal register 1080 is not
        ``0x02``: external battery management is off); ``None`` = may write."""
        ...

    def prepared(self) -> bool:
        """The hardware fallback is in place and confirmed by a read-back (``True`` for
        adapters without one)."""
        ...

    async def arm_fallback(self) -> None:
        """Write the hardware fallback (Kostal §3.5: 1284/1286 = own limits, 1288 = timeout)
        before the first limit; the gate reads back with :meth:`prepared`."""
        ...

    async def keep_alive(self) -> None:
        """Re-write the last applied state (idempotent; called only while the lease holds)."""
        ...

    async def takeover_baseline(self) -> Action | None:
        """The values a ``None`` field means and a release restores, read at takeover.

        Usually :meth:`read_back`; the Kostal §3.5 adapter answers the battery's own limits
        (1076/1078), because its limit registers may hold a stale value (review 4-G, M1).
        """
        ...


# --- configuration -----------------------------------------------------------------------------


PlanSource = Callable[[datetime], Plan]
"""``now -> Plan``: the plan the controller uses this tick (``ControlStack.current_plan``)."""
PriceSource = Callable[[datetime], float | None]
"""``now -> live import price`` (currency/kWh, ``None`` = unknown)."""


def _no_price(_: datetime) -> float | None:
    return None


def _no_manual(_: datetime) -> ManualCharge | None:
    return None


def _no_phases() -> PhaseGuard | None:
    return None


def _default_plan(_: datetime) -> Plan:
    return Plan.default()


@dataclass(frozen=True, slots=True)
class BatteryGateConfig:
    """What the gate needs to judge battery intents (built by the composition root).

    ``identity`` is ``core.identity.battery_identity_token`` of the configured battery: a runtime
    taken over under another identity belongs to another battery (released, never written).
    ``reserve_pct`` is ``core.battery.effective_reserve_pct``; ``policy`` the effective grid-charge
    policy; ``fallback_verified`` the user's ``battery.fallback_measured`` (until it is set the
    gate caps an adapter with a hardware fallback at assisted, ADR-0013 decision 6).
    """

    identity: str
    model: BatteryModel | None
    reserve_pct: float | None
    policy: GridChargePolicy = field(default_factory=GridChargePolicy)
    fallback_verified: bool = False
    plan: PlanSource = _default_plan
    import_price: PriceSource = _no_price
    watch: BatteryWatch | None = None
    manual: Callable[[datetime], ManualCharge | None] = _no_manual
    """The user's running manual charge (ADR-0024), if any."""
    phases: Callable[[], PhaseGuard | None] = _no_phases
    """``battery.phase_limit_a`` with the live phase currents (``None`` = not configured)."""
    setpoint_verified: bool = False
    """``battery.setpoint_measured``: until it is set, *planned* grid charging is at most proposed
    on every adapter (ADR-0024 decision 7)."""


# --- context ---------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class BatteryLive:
    """The live site values the battery invariants use (``None`` = unknown or not ``OK``)."""

    soc_pct: float | None = None
    grid_w: float | None = None
    battery_w: float | None = None

    @classmethod
    def of(cls, flows: FlowSnapshot | None) -> BatteryLive:
        if flows is None:
            return cls()

        def ok(value: float | None, quality: Quality) -> float | None:
            return value if quality is Quality.OK else None

        return cls(
            soc_pct=ok(flows.battery_soc_pct.value, flows.battery_soc_pct.quality),
            grid_w=ok(flows.grid_w.value, flows.grid_w.quality),
            battery_w=ok(flows.battery_w.value, flows.battery_w.quality),
        )

    @property
    def house_net_w(self) -> float | None:
        """House minus PV (``grid - battery``): what the grid supplies without the battery."""
        if self.grid_w is None or self.battery_w is None:
            return None
        return self.grid_w - self.battery_w

    @property
    def deficit_w(self) -> float | None:
        """The power the battery would cover now (``max(0, house - pv)``)."""
        net = self.house_net_w
        return None if net is None else max(0.0, net)


@dataclass(frozen=True, slots=True)
class BatteryContext:
    """Everything the battery invariants look at for one action (or one lease renewal)."""

    requested: BatteryAction
    """The intent's action as the controller sent it (``None`` fields = baseline)."""
    target: BatteryAction
    """``requested`` resolved against the baseline and quantised: what would be written."""
    capabilities: frozenset[BatteryCapability]
    ranges: BatteryRanges
    model: BatteryModel | None
    reserve_pct: float | None
    """``core.battery.effective_reserve_pct`` (``None`` without a model)."""
    live: BatteryLive
    band: BatteryBand | None
    """The battery band of the plan interval covering ``now`` (``None`` = no interval)."""
    plan_fresh: bool
    policy: GridChargePolicy
    """The effective grid-charge policy (the battery policy with the goals schedule, computed
    by the composition root)."""
    import_price: float | None
    """The **live** import price now (currency/kWh; ``None`` = unknown)."""
    tz: tzinfo
    import_limit_w: float | None
    reserve_w: float
    """``ControlSettings.reserve_w``: kept free below the import limit."""
    now: datetime
    baseline: BatteryAction | None = None
    grid: GridSafety = NO_GRID_SAFETY
    """Island, §14a and the cool-down after them (PR 6-F, ``safety.grid``)."""
    ev_lock: bool = False
    """PR 6-I (E6): an EV charger under SunCore's control may draw grid power now (mode
    ``now``/``min_pv``, or a fresh ``target`` band with grid power); the house battery must
    not discharge into it, so a discharge lock is allowed (B4) while this holds."""
    manual: ManualCharge | None = None
    """The user's manual charge (ADR-0024): replaces the plan and price conditions of B3."""
    phases: PhaseGuard | None = None
    """The per-phase limit of the house connection (``None`` = not configured)."""
    claimed_w: float = 0.0
    """Increases of other assets the gate already let through against the same snapshot: not yet
    in ``live``, so they take their share of the import limit (as for a device, G1)."""


def plan_band(plan: Plan, now: datetime) -> tuple[BatteryBand | None, bool]:
    """The band of the interval covering ``now`` and whether the plan is fresh
    (``core.control.battery_band_now``)."""
    return battery_band_now(plan, now)


def quantise(
    action: BatteryAction, ranges: BatteryRanges, baseline: BatteryAction | None = None
) -> BatteryAction:
    """Snap ``min_soc_pct`` and ``max_soc_pct`` **up** to the entity step.

    ADR-0013: a floor is never lowered by rounding (Kostal step 5). ADR-0024: a charge target
    rounded up never stops the battery short of what SunCore itself ends the charge at; it is
    then lowered to the user's own limit (``baseline``). Powers are not snapped here: the
    adapters write whole watts and the gate compares with :data:`POWER_TOLERANCE_W`.
    """
    changed: dict[str, float] = {}
    for name in ("min_soc_pct", "max_soc_pct"):
        value: float | None = getattr(action, name)
        if value is None:
            continue
        allowed = ranges.of(name)
        rounded = value
        if allowed is not None and allowed.step is not None:
            rounded = min(100.0, round_up_to_step(value, allowed.step, allowed.low))
        own = None if baseline is None else baseline.max_soc_pct
        if name == "max_soc_pct" and own is not None:
            rounded = min(rounded, own)
        if not math.isclose(rounded, value, abs_tol=1e-9):
            changed[name] = rounded
    return action.model_copy(update=changed) if changed else action


# --- derived facts ---------------------------------------------------------------------------


def grid_charge_w(ctx: BatteryContext) -> float:
    """The forced grid-charge power the target asks for (0 = none)."""
    return ctx.target.grid_charge_w or 0.0


def is_discharge_lock(ctx: BatteryContext) -> bool:
    """The state that would be **written** keeps the battery from covering the house
    (ADR-0013 decision 4).

    Judged on ``ctx.target`` - the resolved full state that is written and re-sent by the
    heartbeat - not on the request: a discharge cap or floor inherited from the baseline (for
    example a stale ``max_discharge_w = 0``) is written too and counts (review 4-G, M1).
    ``max_discharge_w`` below the current house deficit, or ``min_soc_pct`` at or above the
    live SoC. While the target forces grid charging the battery charges anyway, so it is no
    lock (its import is bounded by B2/B5). Unknown live values count as a lock (the conservative
    direction).
    """
    target = ctx.target
    if (target.grid_charge_w or 0.0) > 0:
        return False
    if target.max_discharge_w is not None:
        deficit = claimed_deficit_w(ctx)
        if deficit is None or target.max_discharge_w + POWER_TOLERANCE_W < deficit:
            return True
    if target.min_soc_pct is not None:
        soc = ctx.live.soc_pct
        if soc is None or target.min_soc_pct >= soc - SOC_TOLERANCE_PCT:
            return True
    return False


def can_cause_import(ctx: BatteryContext) -> bool:
    """Grid charging or a discharge lock: the action may make the house import."""
    return grid_charge_w(ctx) > 0 or is_discharge_lock(ctx)


def projected_import_w(ctx: BatteryContext) -> float | None:
    """Import under the action, assuming the battery covers nothing (conservative).

    ``max(0, house - pv + claimed) + grid_charge_w``; ``None`` when grid or battery power is
    unknown.
    """
    deficit = claimed_deficit_w(ctx)
    return None if deficit is None else deficit + grid_charge_w(ctx)


def claimed_deficit_w(ctx: BatteryContext) -> float | None:
    """The house deficit once the increases already let through show up."""
    net = ctx.live.house_net_w
    return None if net is None else max(0.0, net + max(0.0, ctx.claimed_w))


def added_import_w(ctx: BatteryContext) -> float:
    """What the action adds to the grid import at most, for the gate's claim: the charge power
    beyond the present one, or the discharge a lock ends (unknown battery power counts as 0)."""
    battery = ctx.live.battery_w or 0.0
    charge = grid_charge_w(ctx)
    if charge > 0:
        return max(0.0, charge - battery)
    return max(0.0, -battery) if is_discharge_lock(ctx) else 0.0


def manual_grant(ctx: BatteryContext) -> ManualCharge | None:
    """The manual charge while it permits charging now (before its end)."""
    manual = ctx.manual
    return manual if manual is not None and ctx.now < manual.until else None


def granted_charge_w(ctx: BatteryContext) -> float | None:
    """The power the permission allows: the user's manual charge, else the plan's band."""
    manual = manual_grant(ctx)
    if manual is not None:
        return manual.power_w
    return None if ctx.band is None else ctx.band.grid_charge_max_w


def grid_charge_bound_w(ctx: BatteryContext) -> float | None:
    """B2: ``min(model max charge, adapter limit, granted power, import and phase headroom)``.

    ``None`` when any bound is unknown (then no grid charging at all). Import headroom =
    ``import_limit_w - max(0, house - pv + claimed) - reserve_w`` (the current import without the
    battery, so a battery already charging from the grid does not count twice).
    """
    model, limit = ctx.model, ctx.import_limit_w
    allowed = granted_charge_w(ctx)
    adapter = ctx.ranges.grid_charge_w
    deficit = claimed_deficit_w(ctx)
    if model is None or allowed is None or adapter is None or limit is None or deficit is None:
        return None
    headroom = limit - deficit - ctx.reserve_w
    if ctx.phases is not None:
        phase_bound = ctx.phases.charge_bound_w(ctx.live.battery_w)
        if phase_bound is None:
            return None
        headroom = min(headroom, phase_bound)
    return max(0.0, min(model.max_charge_w, adapter.high, allowed, headroom))


# --- invariants ------------------------------------------------------------------------------


def check_capabilities(ctx: BatteryContext) -> Reason | None:
    """B9: no field the adapter cannot execute."""
    for name, value in action_fields(ctx.requested).items():
        if value is not None and FIELD_CAPABILITY[name] not in ctx.capabilities:
            return Reason(key="safety.battery_capability_missing", args={"field": name})
    return None


def check_model(ctx: BatteryContext) -> Reason | None:
    """Without a battery model (and so without a reserve) the battery is observe-only."""
    if ctx.model is None or ctx.reserve_pct is None:
        return REASON_BATTERY_MODEL_MISSING
    return None


def check_min_soc(ctx: BatteryContext) -> Reason | None:
    """B1: a requested floor (after rounding up) is never below the reserve nor the baseline.

    Below the reserve SunCore would allow a discharge into the user's backup energy; below the
    baseline it would allow more discharge than the user's own inverter setting (SunCore's
    limits only ever restrict). Together with B6 (no cap above the baseline) this is "the
    battery is never discharged below the reserve by SunCore" (BRIEF §5).
    """
    value = ctx.target.min_soc_pct if ctx.requested.min_soc_pct is not None else None
    if value is None or ctx.reserve_pct is None:
        return None
    if value < ctx.reserve_pct - SOC_TOLERANCE_PCT:
        return Reason(
            key="safety.battery_min_soc_below_reserve",
            args={"min_soc_pct": round(value, 1), "reserve_pct": round(ctx.reserve_pct, 1)},
        )
    base = None if ctx.baseline is None else ctx.baseline.min_soc_pct
    if base is not None and value < base - SOC_TOLERANCE_PCT:
        return Reason(
            key="safety.battery_min_soc_below_baseline",
            args={"min_soc_pct": round(value, 1), "baseline_pct": round(base, 1)},
        )
    return None


def check_ranges(ctx: BatteryContext) -> Reason | None:
    """B6: every requested value inside the adapter's live range and the battery's limits;
    a power cap never above the baseline (SunCore never widens the user's own limits)."""
    model = ctx.model
    for name in BATTERY_ACTION_FIELDS:
        if getattr(ctx.requested, name) is None:
            continue
        value = getattr(ctx.target, name)
        assert value is not None
        allowed = ctx.ranges.of(name)
        if allowed is None:
            return Reason(key="safety.battery_range_unknown", args={"field": name})
        tolerance = SOC_TOLERANCE_PCT if name in SOC_FIELDS else POWER_TOLERANCE_W
        if not allowed.contains(value, tolerance):
            return Reason(
                key="safety.battery_out_of_range",
                args={
                    "field": name,
                    "value": round(value, 1),
                    "low": round(allowed.low, 1),
                    "high": round(allowed.high, 1),
                },
            )
        if model is not None and name not in SOC_FIELDS:
            cap = model.max_discharge_w if name == "max_discharge_w" else model.max_charge_w
            if value > cap + POWER_TOLERANCE_W:
                return Reason(
                    key="safety.battery_out_of_range",
                    args={"field": name, "value": round(value, 1), "low": 0, "high": round(cap)},
                )
        base = None if ctx.baseline is None else getattr(ctx.baseline, name)
        if (
            name in ("max_charge_w", "max_discharge_w")
            and base is not None
            and value > base + POWER_TOLERANCE_W
        ):
            return Reason(
                key="safety.battery_above_baseline",
                args={"field": name, "value": round(value), "baseline": round(base)},
            )
    return None


def _charge_permission(ctx: BatteryContext) -> Reason | None:
    """B3: the user's manual charge, or a fresh plan interval inside the price policy."""
    if manual_grant(ctx) is not None:
        return None
    band = ctx.band
    if band is None or band.grid_charge_max_w is None or band.grid_charge_max_w <= 0:
        return Reason(key="safety.battery_grid_charge_unplanned")
    if not ctx.plan_fresh:
        return Reason(key="safety.battery_plan_stale")
    if not ctx.policy.allows(ctx.now, ctx.import_price, ctx.tz):
        price = ctx.import_price
        return Reason(
            key="safety.battery_grid_charge_policy",
            args={"price": "unknown" if price is None else f"{price:.4f}"},
        )
    return None


def _charge_ceiling_pct(ctx: BatteryContext, model: BatteryModel) -> float:
    manual = manual_grant(ctx)
    if manual is not None:
        return min(manual.target_soc_pct, model.max_soc_pct)
    band = ctx.band
    planned = () if band is None else (band.max_soc_pct, band.grid_charge_target_soc_pct)
    return min(model.max_soc_pct, *(pct for pct in planned if pct is not None), 100.0)


def check_grid_charge(ctx: BatteryContext) -> Reason | None:  # noqa: PLR0911 - one return per rule
    """B2 + B3: forced grid charging only with a permission (:func:`_charge_permission`), below
    the maximum SoC and within every bound."""
    power = grid_charge_w(ctx)
    if power <= 0:
        return None
    denied = _charge_permission(ctx)
    if denied is not None:
        return denied
    soc = ctx.live.soc_pct
    if soc is None:
        return Reason(key="safety.battery_soc_unknown")
    model = ctx.model
    if model is None:
        return REASON_BATTERY_MODEL_MISSING
    ceiling = _charge_ceiling_pct(ctx, model)
    if soc >= ceiling - SOC_TOLERANCE_PCT:
        return Reason(
            key="safety.battery_full", args={"soc_pct": round(soc, 1), "max_soc_pct": ceiling}
        )
    if ctx.import_limit_w is None:
        return Reason(key="safety.battery_import_limit_unknown")
    if ctx.phases is not None and ctx.phases.currents_a is None:
        return Reason(key="safety.battery_phase_unknown")
    bound = grid_charge_bound_w(ctx)
    if bound is None:
        return Reason(key="safety.battery_grid_unknown")
    if bound <= 0 or power > bound + POWER_TOLERANCE_W:
        return Reason(
            key="safety.battery_grid_charge_bound",
            args={"grid_charge_w": round(power), "bound_w": round(bound)},
        )
    return None


def check_discharge_lock(ctx: BatteryContext) -> Reason | None:
    """B4: a discharge lock only while a fresh plan interval carries ``discharge_lock`` - or,
    since PR 6-I, while an EV may draw grid power (``ev_lock``, invariant E6: the house battery
    is not discharged into the car)."""
    if not is_discharge_lock(ctx):
        return None
    if ctx.ev_lock:
        return None
    band = ctx.band
    if band is None or not band.discharge_lock:
        return Reason(key="safety.battery_unplanned_import")
    if not ctx.plan_fresh:
        return Reason(key="safety.battery_plan_stale")
    return None


def check_charge_lock(ctx: BatteryContext) -> Reason | None:
    """B10 (ADR-0031): SunCore caps charging only while a fresh plan interval carries
    ``charge_lock``, never below the reserve or with an unknown SoC, and not in island operation
    (the sun then has nowhere else to go). A forced grid charge brings its own power."""
    if ctx.requested.max_charge_w is None or (ctx.requested.grid_charge_w or 0.0) > 0:
        return None
    if ctx.grid.grid_state is GridState.ISLAND:
        return REASON_ISLAND_BATTERY
    if ctx.band is None or not ctx.band.charge_lock:
        return Reason(key="safety.battery_unplanned_charge_lock")
    if not ctx.plan_fresh:
        return Reason(key="safety.battery_plan_stale")
    soc, reserve = ctx.live.soc_pct, ctx.reserve_pct
    if soc is None or reserve is None or soc < reserve - SOC_TOLERANCE_PCT:
        return Reason(key="safety.battery_charge_lock_reserve")
    return None


def check_import_limit(ctx: BatteryContext) -> Reason | None:
    """B5: the site import limit holds for every battery action that can cause import."""
    if not can_cause_import(ctx) or ctx.import_limit_w is None:
        return None
    projected = projected_import_w(ctx)
    if projected is None:
        return Reason(key="safety.battery_grid_unknown")
    if projected > ctx.import_limit_w + POWER_TOLERANCE_W:
        return Reason(
            key="safety.battery_import_limit",
            args={"projected_w": round(projected), "limit_w": round(ctx.import_limit_w)},
        )
    return None


def check_grid_situation(ctx: BatteryContext) -> Reason | None:
    """G3/G4/G6: no grid charging under §14a or in a cool-down; in island nothing that can cause
    import (``safety.grid.check_battery_grid``)."""
    return check_battery_grid(
        grid_charge=grid_charge_w(ctx) > 0, can_cause_import=can_cause_import(ctx), grid=ctx.grid
    )


STATE_CHECKS: Final = (
    check_grid_situation,
    check_capabilities,
    check_model,
    check_min_soc,
    check_ranges,
    check_grid_charge,
    check_discharge_lock,
    check_charge_lock,
    check_import_limit,
)
"""B1-B6, B9 and B10: judged for every intent and re-judged for the lease every tick."""


def evaluate_battery(ctx: BatteryContext) -> tuple[Reason, ...]:
    """Every violated battery invariant (B1-B6, B9, B10), in check order; empty = may be written.

    The write rate, write-on-change (B7) and the watchdog (B8) are judged by the gate, which
    owns the runtime and the observed state.
    """
    return tuple(r for r in (check(ctx) for check in STATE_CHECKS) if r is not None)


def lease_violations(ctx: BatteryContext) -> tuple[Reason, ...]:
    """What ends the lease of an accepted state (re-checked every tick; ADR-0013 decision 5)."""
    return evaluate_battery(ctx)


def same_state(a: Action | None, b: Action | None, fields: Sequence[str]) -> bool:
    """Read-back comparison on ``fields`` (powers within 1 W, SoC within 0.01 %).

    A field the expected action sets must be read back with the same value; an unreadable
    (``None``) observed value is a mismatch.
    """
    if not isinstance(a, BatteryAction) or not isinstance(b, BatteryAction):
        return False
    for name in fields:
        want, got = getattr(a, name), getattr(b, name)
        if want is None:
            continue
        if got is None:
            return False
        tolerance = SOC_TOLERANCE_PCT if name in SOC_FIELDS else POWER_TOLERANCE_W
        if abs(want - got) > tolerance:
            return False
    return True


def _field_equal(name: str, a: float | None, b: float | None) -> bool:
    if a is None or b is None:
        return False
    tolerance = SOC_TOLERANCE_PCT if name in SOC_FIELDS else POWER_TOLERANCE_W
    return abs(a - b) <= tolerance


def user_changed_fields(
    observed: Action | None,
    baseline: Action | None,
    own: Sequence[Action],
    fields: Sequence[str],
) -> tuple[str, ...]:
    """The fields of ``observed`` that only the user can have set (review 4-G re-check).

    A field counts as changed by the user only if its read-back value differs from the
    ``baseline`` **and** from every value SunCore wrote or attempted for it (``own``: the
    resolved targets of all writes while under control). A late-landing or partly applied
    SunCore write therefore never passes for the user's choice. An unreadable field is
    never the user's (unknown is restored, not kept).
    """
    if not isinstance(observed, BatteryAction):
        return ()
    base = baseline if isinstance(baseline, BatteryAction) else None
    changed: list[str] = []
    for name in fields:
        got = getattr(observed, name)
        if got is None:
            continue
        if base is not None and _field_equal(name, getattr(base, name), got):
            continue
        if any(
            isinstance(action, BatteryAction) and _field_equal(name, getattr(action, name), got)
            for action in own
        ):
            continue
        changed.append(name)
    return tuple(changed)


def restore_target(
    baseline: Action | None, observed: Action | None, user_fields: Sequence[str]
) -> Action | None:
    """What a release restores: the baseline, with the user's own fields kept.

    Falls back to the plain baseline when the mix is not a valid ``BatteryAction`` (the
    known-good takeover state wins over a combination nobody chose).
    """
    if (
        not user_fields
        or not isinstance(baseline, BatteryAction)
        or not isinstance(observed, BatteryAction)
    ):
        return baseline
    values = baseline.model_dump()
    values.update({name: getattr(observed, name) for name in user_fields})
    try:
        return BatteryAction.model_validate(values)
    except ValueError:
        return baseline


def readable_fields(capabilities: frozenset[BatteryCapability]) -> tuple[str, ...]:
    """The action fields an adapter with ``capabilities`` writes and reads back."""
    return tuple(name for name in BATTERY_ACTION_FIELDS if FIELD_CAPABILITY[name] in capabilities)


# --- watchdog (B8) ---------------------------------------------------------------------------


@dataclass(slots=True)
class BatteryWatch:
    """Hung-battery detection the site watchdog does not cover (B8).

    The site watchdog already pauses everything on an unavailable or invalid SoC/battery power
    and on frozen PV in daylight. This adds, for the battery scope only:

    * **frozen battery power**: the battery power keeps one value of at least ``min_w`` for
      ``frozen_s`` while the grid meter moves by more than ``grid_move_w`` (an inverter whose
      battery reading hangs while the house changes);
    * **frozen SoC**: the SoC keeps one value while the battery moved more than
      ``soc_energy_pct`` of the capacity (a BMS/integration that stopped reporting).

    A fault pauses battery control and releases the battery; it clears when the values move.
    """

    frozen_s: float = 600.0
    min_w: float = 50.0
    grid_move_w: float = 500.0
    soc_energy_pct: float = 3.0
    _power_since: tuple[float, datetime] | None = None
    _grid: list[tuple[datetime, float]] = field(default_factory=list)
    _soc_since: tuple[float, datetime] | None = None
    _energy_wh: float = 0.0
    _last: tuple[datetime, float] | None = None

    def reset(self) -> None:
        self._power_since = None
        self._grid = []
        self._soc_since = None
        self._energy_wh = 0.0
        self._last = None

    def check(
        self,
        now: datetime,
        live: BatteryLive,
        capacity_wh: float | None,
        commanded_w: float | None = None,
    ) -> Reason | None:
        """Feed one tick; the fault reason (``None`` = fine). ``commanded_w`` is the charge
        power SunCore holds: a battery that keeps to it is steady, not frozen."""
        power, grid, soc = live.battery_w, live.grid_w, live.soc_pct
        if power is None or grid is None:
            self.reset()  # the site watchdog judges missing values
            return None
        self._grid.append((now, grid))
        start = now - timedelta(seconds=self.frozen_s)
        self._grid = [(t, g) for t, g in self._grid if t >= start]
        if self._power_since is None or self._power_since[0] != power:
            self._power_since = (power, now)
        frozen_power = (
            abs(power) >= self.min_w
            and (now - self._power_since[1]).total_seconds() >= self.frozen_s
        )
        if commanded_w and abs(power - commanded_w) <= max(self.min_w, 0.1 * commanded_w):
            frozen_power = False
        values = [g for t, g in self._grid if t >= self._power_since[1]]
        if frozen_power and values and max(values) - min(values) > self.grid_move_w:
            return Reason(key="safety.battery_frozen", args={"battery_w": round(power)})
        if self._last is not None:
            dt_h = (now - self._last[0]).total_seconds() / 3600
            self._energy_wh += abs(self._last[1]) * max(0.0, dt_h)
        self._last = (now, power)
        if soc is None:
            self._soc_since = None
            self._energy_wh = 0.0
            return None
        if self._soc_since is None or self._soc_since[0] != soc:
            self._soc_since = (soc, now)
            self._energy_wh = 0.0
            return None
        if capacity_wh is not None and capacity_wh > 0:
            moved_pct = 100 * self._energy_wh / capacity_wh
            if moved_pct >= self.soc_energy_pct:
                return Reason(
                    key="safety.battery_soc_frozen",
                    args={"soc_pct": round(soc, 1), "moved_pct": round(moved_pct, 1)},
                )
        return None


__all__ = [
    "PLAN_FRESH_INTERVALS",
    "POWER_TOLERANCE_W",
    "REASON_BATTERY_MODEL_MISSING",
    "REASON_BATTERY_NO_CHANGE",
    "STATE_CHECKS",
    "BatteryActuator",
    "BatteryContext",
    "BatteryGateConfig",
    "BatteryLive",
    "BatteryWatch",
    "added_import_w",
    "can_cause_import",
    "check_capabilities",
    "check_charge_lock",
    "check_discharge_lock",
    "check_grid_charge",
    "check_grid_situation",
    "check_import_limit",
    "check_min_soc",
    "check_model",
    "check_ranges",
    "claimed_deficit_w",
    "evaluate_battery",
    "granted_charge_w",
    "grid_charge_bound_w",
    "grid_charge_w",
    "is_discharge_lock",
    "lease_violations",
    "manual_grant",
    "plan_band",
    "projected_import_w",
    "quantise",
    "readable_fields",
    "restore_target",
    "same_state",
    "user_changed_fields",
]

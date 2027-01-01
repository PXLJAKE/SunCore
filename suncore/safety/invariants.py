# SPDX-License-Identifier: Apache-2.0
"""Hard invariants (BRIEF §5) as pure functions; each returns ``None`` or a ``Reason``.

Inputs are the intent's action, the device configuration, the device state as the
driver observed it, the device's safety runtime, the site flows with the controller's
surplus estimate, the control settings and the injected ``now``. No I/O, no clock.
``evaluate`` runs every invariant and returns all violations; the gate rejects on the
first non-empty result. Property-based tests live in ``tests/safety/test_invariants.py``.

Conservative defaults: an unknown device state or an unknown surplus never permits
adding load; reducing load or restoring the baseline (``ReleaseAction``) never trips
the grid, battery or comfort invariants.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Final

from suncore.core.balance import FlowSnapshot
from suncore.core.control import ControlSettings, DeviceState, PowerEstimate, heat_capped
from suncore.core.conversion import power_to_value, value_to_power_w
from suncore.core.decisions import (
    Action,
    BatteryAction,
    ChargeAction,
    InverterLimitAction,
    LoadpointAction,
    ModeAction,
    PowerSetpointAction,
    Reason,
    ReleaseAction,
    SetpointAction,
    StepAction,
    SwitchAction,
)
from suncore.core.devices import (
    ChargerControl,
    ContinuousControl,
    DeviceConfig,
    DeviceKind,
    LoadpointControl,
    ModeControl,
    RelaysControl,
    SgReadyControl,
    StepsControl,
    program_peak_w,
    step_power_w,
)
from suncore.core.sgready import SG_NORMAL
from suncore.core.signals import Quality
from suncore.safety.evcc import (
    IEC_MIN_CURRENT_A,
    NO_LOADPOINT_SAFETY,
    LoadpointSafety,
    check_raise,
    check_values,
    loadpoint_raises,
    potential_power_w,
)
from suncore.safety.flex import (
    CURRENT_TOLERANCE_A,
    NO_EV_SAFETY,
    EvSafety,
    active_phases,
    charge_matches,
    charge_power_w,
    check_charge_grid,
    check_current_range,
    check_ev_mode,
    check_phases,
    ev_unlocked_shed_waiver,
)
from suncore.safety.grid import (
    NO_GRID_SAFETY,
    GridSafety,
    device_grid_violation,
    fuse_shed_waiver,
)
from suncore.safety.heatpump import (
    check_heat_pump_failsafe,
    check_lift_base,
    check_sg_action,
    check_sg_dwell,
    check_sg_probe,
    failsafe_reduction,
)
from suncore.safety.programs import (
    NO_PROGRAM_SAFETY,
    ProgramSafety,
    check_program_grid,
    program_allowance_w,
    program_running,
)
from suncore.safety.programs import check_program as _check_program
from suncore.safety.runtime import DeviceRuntime

HVAC_OFF: Final = "off"
SETPOINT_TOLERANCE_C: Final = 0.05
POWER_TOLERANCE_W: Final = 1.0


@dataclass(frozen=True, slots=True)
class InvariantContext:
    """Everything the invariants look at for one intent."""

    action: Action
    device: DeviceConfig
    state: DeviceState | None
    runtime: DeviceRuntime
    now: datetime
    settings: ControlSettings
    flows: FlowSnapshot | None = None
    surplus: PowerEstimate | None = None
    """**Free** surplus in W: power available on top of everything that runs now, i.e.
    export minus reserve, *excluding* the judged device's own current draw. The grid
    check compares it with the action's *added* demand (``power_delta_w``), so a device
    already drawing 1000 W at zero export must not be raised to 1500 W. The controller
    computes it per tick; the gate sets it to ``None`` (unknown) when its inputs are
    older than ``ControlSettings.inputs_max_age_ticks`` ticks."""
    estimate: PowerEstimate | None = None
    """Current power of this device."""
    import_limit_w: float | None = None
    reserve_soc_pct: float | None = None
    claimed_w: float = 0.0
    """Load increases the gate already let through against the same ``GateInputs``
    snapshot (other intents of the same tick, a confirmed proposal): not yet visible in
    ``surplus`` or ``flows``, so the grid check subtracts them (review 3-B, G1)."""
    grid: GridSafety = NO_GRID_SAFETY
    """Island, §14a, cool-down and the fuse limit (PR 6-F, ``safety.grid``)."""
    ev: EvSafety = NO_EV_SAFETY
    """EV mode, allowance, connection, battery lock and the read-back (PR 6-I, E1-E9)."""
    program: ProgramSafety = NO_PROGRAM_SAFETY
    """The program's open job, fresh power and deadline binding (PR 6-L, P1-P6)."""
    lp: LoadpointSafety = NO_LOADPOINT_SAFETY
    """An evcc loadpoint's observed state and evcc's own ``minCurrent`` (PR 6-J, L1-L5)."""
    sensor_grace: Reason | None = None
    """Phase 8 (W1): set while the watchdog bridges a missing or unavailable input of this
    device (``Watchdog.grace_reason``); no load increase is allowed meanwhile."""


# --- helpers ------------------------------------------------------------------


def device_is_on(state: DeviceState | None) -> bool | None:
    """Observed on/off; ``None`` when unknown."""
    if state is None or not state.known:
        return None
    if state.on is not None:
        return state.on
    if state.mode is not None:
        return state.mode != HVAC_OFF
    if state.step is not None:
        return state.step > 0
    if state.value is not None:
        return state.value > 0
    return None


def action_turns_on(action: Action, device: DeviceConfig) -> bool | None:  # noqa: PLR0911
    """Whether the action leaves the device on (``None``: unknown, e.g. a release)."""
    match action:
        case SwitchAction(on=on):
            return on
        case ModeAction(mode=mode):
            return mode != HVAC_OFF
        case StepAction(step=step):
            stepped = step_power_w(device.control, step)
            return stepped > 0 if stepped is not None else step > 0
        case PowerSetpointAction(power_w=power):
            # "0 W" on a number whose minimum is above zero is a level, not a switch-off
            return power > 0 or _held_at_minimum(action, device)
        case SetpointAction():
            return True
        case ChargeAction():
            return action.effective_current_a > 0
        case ReleaseAction() | BatteryAction():  # battery: judged by safety.battery (WP10)
            return None
        case LoadpointAction():
            # off <-> on/smart/now is a switch of the loadpoint (R1: counted, min run/pause);
            # whether the car draws is evcc's decision (L2/L3), so this follows the mode only
            return action.mode != "off"
        case InverterLimitAction():
            return None  # rejected by the gate before the invariants (6-B, not supported)
    return None  # pragma: no cover - exhaustive


def is_switch_transition(action: Action, device: DeviceConfig, state: DeviceState | None) -> bool:
    """``True`` when the action changes on/off (unknown state = assume a transition)."""
    target = action_turns_on(action, device)
    if target is None:
        return False
    if isinstance(action, LoadpointAction):
        if state is None or not state.known or state.mode is None:
            return True
        return (state.mode != "off") != target
    current = device_is_on(state)
    return current is None or current != target


def expected_power_w(  # noqa: PLR0911, PLR0912 - one branch per action kind
    action: Action,
    device: DeviceConfig,
    observed: ChargeAction | None = None,
    ctx_observed: LoadpointAction | None = None,
) -> float | None:
    """Power the device is expected to draw after the action (``None`` = unknown).

    Without a nominal power an on/off, set-point or SG-ready load is unknown, whatever its meter
    shows now: the draw in a pause or at part load says nothing about the draw after a raise.

    A ``ChargeAction`` without ``phases`` runs on the ``observed`` phases, else on the wired
    ones (the upper bound). A ``LoadpointAction`` is the **potential** power (``maxCurrent`` on
    the wired phases, 0 for ``off``); ``ctx_observed`` is evcc's state for an unset current."""
    nominal = device.power_model.nominal_w
    match action:
        case SwitchAction(on=on):
            if not on:
                return 0.0
            if device.program is not None:
                return program_peak_w(device)  # P5: a start draws up to the profile's peak
            return nominal
        case StepAction(step=step):
            if isinstance(device.control, SgReadyControl):
                # SG state 2 is the heat pump's own operation (nothing SunCore adds, like a
                # climate base set-point); states 3/4 may run it flat out (H4, PR 6-K).
                if step == SG_NORMAL:
                    return 0.0
                return nominal
            return step_power_w(device.control, step)
        case ModeAction(mode=mode):
            if mode == HVAC_OFF:
                return 0.0
            control = device.control
            if isinstance(control, ModeControl):
                for entry in control.modes:
                    if entry.value == mode:
                        return entry.power_w
            return nominal
        case PowerSetpointAction(power_w=power):
            control = device.control
            if isinstance(control, ContinuousControl):
                return _commanded_power_w(power, control, nominal)
            return max(0.0, power)
        case SetpointAction():
            return nominal
        case ChargeAction():
            control = device.control
            if not isinstance(control, ChargerControl):
                return None  # a charge on another control is rejected by the gate
            phases = active_phases(control, action, observed)
            return charge_power_w(action.effective_current_a, phases, control.voltage_v)
        case ReleaseAction() | BatteryAction():  # battery: judged by safety.battery (WP10)
            return None
        case LoadpointAction():
            control = device.control
            if not isinstance(control, LoadpointControl):
                return None  # a loadpoint action on another control is rejected by the gate
            return potential_power_w(action, control, ctx_observed)
        case InverterLimitAction():
            return None  # rejected by the gate before the invariants (6-B, not supported)
    return None  # pragma: no cover - exhaustive


def _continuous_power_w(value: float, control: ContinuousControl, nominal: float | None) -> float:
    """Power of a control ``value`` (in the control's unit: W, A or %) in W."""
    return value_to_power_w(value, control, nominal)


def _commanded_power_w(power_w: float, control: ContinuousControl, nominal: float | None) -> float:
    """Power a ``PowerSetpointAction`` of ``power_w`` really sets, in W.

    The action carries W; the driver converts it to the control's unit and clamps it to
    ``min``..``max`` (``NumberDriver._quantise``), so a request below the minimum draws the
    minimum. Reading ``power_w`` as a control value (control-safety review of PR 8-A, R3-2)
    made 4140 W on a 3-phase control in A look like 2.9 MW: every such command, a lowering
    included, counted as an increase.
    """
    value = power_to_value(power_w, control, nominal)
    return value_to_power_w(min(max(value, control.min), control.max), control, nominal)


def power_delta_w(ctx: InvariantContext) -> float | None:  # noqa: PLR0911
    """Added demand of the action in W (negative = reduces load); ``None`` = unknown.

    A set-point shift back toward the user's base never adds load. A shift away from
    the base on a running unit adds an unknown amount up to the nominal power, so the
    delta is ``nominal - estimate.lower`` (the full nominal without an estimate).

    The direction is the command's, never the estimate's: a command that lowers the level of
    the control adds nothing, whatever the device draws, and one that raises it is counted from
    the lower of the observed level and the estimate. A device observed off starts from 0 W.
    """
    if isinstance(ctx.action, SetpointAction) and _toward_base(ctx):
        return _toward_base_delta_w(ctx)
    level = observed_level_w(ctx)
    # Not for an SG-ready heat pump: at a full store every intensified state counts as load (H4).
    lowers = (
        level is not None
        and not isinstance(ctx.device.control, SgReadyControl)
        and not command_raises(ctx)
    )
    expected = expected_power_w(ctx.action, ctx.device, ctx.ev.observed, ctx.lp.observed)
    if expected is None:
        return None
    drawn = ctx.estimate.lower_w if ctx.estimate is not None and ctx.estimate.usable else None
    if isinstance(ctx.action, SetpointAction):
        # A unit that is off is switched on by a set-point write (lg_thinq): from 0 W.
        return expected if device_is_on(ctx.state) is False else expected - (drawn or 0.0)
    if level is not None:
        current = level if drawn is None else min(level, drawn)
        return min(0.0, expected - current) if lowers else expected - current
    on = device_is_on(ctx.state)
    if on is False:
        return expected  # the meter may still show the power from before the switch-off
    if drawn is not None:
        return expected - drawn
    nominal = ctx.device.power_model.nominal_w
    # unknown state: assume nothing is running (conservative)
    return expected - (nominal if on is True and nominal is not None else 0.0)


def _toward_base_delta_w(ctx: InvariantContext) -> float:
    nominal = ctx.device.power_model.nominal_w
    if nominal is None or ctx.estimate is None or not ctx.estimate.usable:
        return 0.0
    return min(0.0, nominal - ctx.estimate.lower_w)


def observed_level_w(ctx: InvariantContext) -> float | None:  # noqa: PLR0911 - one per control
    """Power of the level the device is observed at, read from its control; ``None`` for a
    control without levels (on/off, set-point, loadpoint) or an unknown state.

    The stand-in for the current power when there is no usable estimate. A stepped, continuous
    or mode-controlled load, an SG-ready heat pump and a charger say what they are set to;
    taking the nominal power for a running one would call every step up "no increase"
    (control-safety review of PR 8-A, F1: reachable while the power sensor is bridged). An
    unreadable level counts as 0 W, the conservative direction for an increase.
    """
    control = ctx.device.control
    nominal = ctx.device.power_model.nominal_w
    if isinstance(control, ChargerControl):
        observed = ctx.ev.observed
        if observed is None:
            return 0.0
        phases = active_phases(control, None, observed)
        return charge_power_w(observed.effective_current_a, phases, control.voltage_v)
    state = ctx.state
    if state is None or not state.known:
        return None
    if isinstance(control, SgReadyControl):
        raised = state.step is not None and state.step > SG_NORMAL
        return nominal if raised and nominal is not None else 0.0
    if isinstance(control, StepsControl | RelaysControl):
        stepped = None if state.step is None else step_power_w(control, state.step)
        return 0.0 if stepped is None else stepped
    if isinstance(control, ContinuousControl):
        return 0.0 if state.value is None else value_to_power_w(state.value, control, nominal)
    if isinstance(control, ModeControl):
        if state.mode is None or state.mode == HVAC_OFF:
            return 0.0
        return next((e.power_w for e in control.modes if e.value == state.mode), 0.0)
    return None


def _recorded_base_c(runtime: DeviceRuntime) -> float | None:
    """The user's set-point as the gate recorded it, valid only while SunCore controls the
    device. After a release nobody keeps the record current: the user may have moved the
    set-point since, and a rule judging against the old value would call a step away from
    today's set-point a step back to the base (review of Phase 8-A, B1)."""
    return runtime.base_setpoint_c if runtime.under_control else None


def _known_state(ctx: InvariantContext) -> DeviceState | None:
    return ctx.state if ctx.state is not None and ctx.state.known else None


def _toward_base(ctx: InvariantContext) -> bool:
    """Set-point moves toward (or onto) the user's base: demand does not increase. The base is
    the recorded or the observed one, never what the action claims (review R3-3)."""
    assert isinstance(ctx.action, SetpointAction)
    return not _setpoint_raises(ctx.action, ctx.runtime, _known_state(ctx))


# --- invariants -----------------------------------------------------------------


REASON_POWER_UNKNOWN: Final = Reason(key="safety.power_unknown")


def check_grid(ctx: InvariantContext) -> Reason | None:  # noqa: PLR0911 - one per rule
    """No grid import caused by SunCore and never above the import limit (plan WP7).

    Adding ``delta`` W needs a known surplus with ``surplus - uncertainty - claimed >=
    delta``, no current import and ``grid + claimed + delta <= import_limit_w`` where
    configured (``claimed`` = increases already accepted against the same snapshot).
    A load increase of unknown size (no nominal power, no estimate) is rejected: it could
    exceed any of these bounds (G1, the conservative direction).
    """
    if isinstance(ctx.action, LoadpointAction) and ctx.action.mode != "now":
        return _check_smart_import(ctx, ctx.action)
    delta = power_delta_w(ctx)
    if delta is None:
        return REASON_POWER_UNKNOWN if is_load_increase(ctx) else None
    if delta <= 0:
        return None
    if _charge_with_allowance(ctx):
        return _check_charge_grid(ctx, delta)
    if _program_with_allowance(ctx):
        return _check_program_grid(ctx, delta)
    if ctx.surplus is None or ctx.surplus.quality is not Quality.OK:
        return Reason(key="safety.surplus_unknown")
    grid = None if ctx.flows is None else ctx.flows.grid_w
    if grid is not None and grid.value is not None and grid.value > 0:
        return Reason(key="safety.grid_importing", args={"grid_w": round(grid.value)})
    claimed = max(0.0, ctx.claimed_w)
    available = ctx.surplus.lower_w - claimed
    if available < delta:
        return Reason(
            key="safety.grid_import_caused",
            args={"need_w": round(delta), "surplus_w": round(max(0.0, available))},
        )
    if ctx.import_limit_w is not None:
        if grid is None or grid.value is None:
            return Reason(key="safety.grid_unknown")
        if grid.value + claimed + delta > ctx.import_limit_w:
            return Reason(
                key="safety.grid_import_limit",
                args={"limit_w": round(ctx.import_limit_w), "grid_w": round(grid.value)},
            )
    return None


def _check_smart_import(ctx: InvariantContext, action: LoadpointAction) -> Reason | None:
    """L3 for a raise to ``smart``: evcc follows the surplus by design but may import by its own
    rules (vehicle plan, smart-cost limit, ``alwaysCharge``), so a raise is judged against the
    import limit (fuse or peak, whichever is lower) with the worst case ``minCurrent x phases x
    V`` on top of the current import. ``off`` and a lowering draw nothing more."""
    control = ctx.device.control
    if (
        action.mode == "off"
        or not isinstance(control, LoadpointControl)
        or ctx.import_limit_w is None
        or not loadpoint_raises(action, ctx.lp.observed)
    ):
        return None
    grid = None if ctx.flows is None else ctx.flows.grid_w.value
    if grid is None:
        return Reason(key="safety.grid_unknown")
    floor_a = min(max(IEC_MIN_CURRENT_A, ctx.lp.min_current_a or 0.0), control.max_current_a)
    worst = charge_power_w(floor_a, control.phases, control.voltage_v)
    if grid + max(0.0, ctx.claimed_w) + worst > ctx.import_limit_w:
        return Reason(
            key="safety.grid_import_limit",
            args={"limit_w": round(ctx.import_limit_w), "grid_w": round(grid)},
        )
    return None


def _charge_with_allowance(ctx: InvariantContext) -> bool:
    """A charge (or an evcc ``now``) that may use the bounded import exception (E3/L2): judged
    by ``safety.flex``."""
    return (
        isinstance(ctx.action, ChargeAction | LoadpointAction)
        and ctx.ev.allowance_w > POWER_TOLERANCE_W
    )


def _check_charge_grid(ctx: InvariantContext, delta: float) -> Reason | None:
    surplus = ctx.surplus
    lower = None if surplus is None or surplus.quality is not Quality.OK else surplus.lower_w
    grid = None if ctx.flows is None else ctx.flows.grid_w.value
    after = expected_power_w(ctx.action, ctx.device, ctx.ev.observed, ctx.lp.observed)
    assert after is not None  # a known delta has a known expected power
    return check_charge_grid(
        after_w=after,
        current_lower_w=after - delta,
        surplus_lower_w=lower,
        claimed_w=ctx.claimed_w,
        grid_w=grid,
        import_limit_w=ctx.import_limit_w,
        ev=ctx.ev,
    )


def _program_with_allowance(ctx: InvariantContext) -> bool:
    """A deadline-bound program start (P5): judged by ``safety.programs``."""
    return (
        isinstance(ctx.action, SwitchAction)
        and ctx.action.on
        and program_allowance_w(ctx.device, ctx.program) > POWER_TOLERANCE_W
    )


def _check_program_grid(ctx: InvariantContext, delta: float) -> Reason | None:
    surplus = ctx.surplus
    lower = None if surplus is None or surplus.quality is not Quality.OK else surplus.lower_w
    grid = None if ctx.flows is None else ctx.flows.grid_w.value
    after = expected_power_w(ctx.action, ctx.device)
    assert after is not None  # a known delta has a known expected power
    return check_program_grid(
        after_w=after,
        current_lower_w=after - delta,
        surplus_lower_w=lower,
        claimed_w=ctx.claimed_w,
        grid_w=grid,
        import_limit_w=ctx.import_limit_w,
        allowance_w=program_allowance_w(ctx.device, ctx.program),
    )


def check_program(ctx: InvariantContext) -> Reason | None:
    """P1, P2, P4 (``safety.programs``) for an action on a job-driven program device."""
    return _check_program(ctx.action, ctx.device, ctx.program, ctx.now)


def check_ev(ctx: InvariantContext) -> Reason | None:
    """E1, E2, E5 and mode ``off`` for a ``ChargeAction`` (``safety.flex``); E3/E6 live in
    :func:`check_grid`, E4 in :func:`check_grid_situation`."""
    action = ctx.action
    if not isinstance(action, ChargeAction):
        return None
    control = ctx.device.control
    if not isinstance(control, ChargerControl):
        return Reason(key="safety.charge_not_charger")
    for reason in (
        check_current_range(action, control, ctx.ev),
        check_ev_mode(is_load_increase(ctx), ctx.ev),
        check_phases(
            action,
            control,
            ctx.ev,
            now=ctx.now,
            paused_since=ctx.ev.idle_since,
            last_phase_switch=ctx.runtime.last_phase_switch_ts,
            phase_switches_last_hour=ctx.runtime.phase_switches_in_window(ctx.now),
        ),
    ):
        if reason is not None:
            return reason
    return None


def check_loadpoint(ctx: InvariantContext) -> Reason | None:
    """L1 and L2 for a ``LoadpointAction`` (``safety.evcc``); L3 lives in :func:`check_grid`
    and :func:`check_grid_situation`, L4 in the unchanged write path, L5 in the driver."""
    action = ctx.action
    if not isinstance(action, LoadpointAction):
        return None
    control = ctx.device.control
    if not isinstance(control, LoadpointControl):
        return Reason(key="safety.loadpoint_not_loadpoint")
    return check_values(action, control, ctx.lp) or check_raise(action, ctx.ev, ctx.lp)


def check_comfort(ctx: InvariantContext) -> Reason | None:
    """A set-point never leaves the comfort band."""
    if not isinstance(ctx.action, SetpointAction):
        return None
    band = ctx.device.comfort
    if band is None:
        return Reason(key="safety.comfort_band_missing")
    if not band.min_c <= ctx.action.setpoint_c <= band.max_c:
        return Reason(
            key="safety.comfort_band",
            args={"setpoint_c": ctx.action.setpoint_c, "min_c": band.min_c, "max_c": band.max_c},
        )
    return None


def check_min_run_pause(ctx: InvariantContext) -> Reason | None:  # noqa: PLR0911
    """Minimum run time before a switch-off, minimum pause before a switch-on."""
    if isinstance(ctx.action, ReleaseAction):
        return None
    if not is_switch_transition(ctx.action, ctx.device, ctx.state):
        return None
    target = action_turns_on(ctx.action, ctx.device)
    if target is False and _fuse_shed(ctx):
        return None  # G2: shedding above the fuse limit (non-thermal kinds)
    if target is False and isinstance(ctx.action, LoadpointAction):
        return None  # off is the safe direction for a loadpoint (counted, never blocked)
    if _failsafe(ctx):
        return None  # H5: back to SG state 2 for a fail-safe cause
    if target is True:
        since, limit = ctx.runtime.last_off_ts, ctx.device.min_pause_s
    else:
        since, limit = ctx.runtime.last_on_ts, ctx.device.min_run_s
    if limit <= 0 or since is None:
        return None
    elapsed = (ctx.now - since).total_seconds()
    if elapsed >= limit:
        return None
    args: dict[str, str | int | float | bool] = {"remaining_s": math.ceil(limit - elapsed)}
    if target is True:
        return Reason(key="safety.min_pause", args=args)
    return Reason(key="safety.min_run", args=args)


def check_switch_rate(ctx: InvariantContext) -> Reason | None:
    """At most ``max_switches_per_hour`` switch transitions in the sliding hour."""
    if isinstance(ctx.action, ReleaseAction):
        return None
    if not is_switch_transition(ctx.action, ctx.device, ctx.state):
        return None
    if action_turns_on(ctx.action, ctx.device) is False and (
        _fuse_shed(ctx) or isinstance(ctx.action, LoadpointAction)
    ):
        return None  # G2 shedding; a loadpoint's off is counted but never blocked (R1)
    if _failsafe(ctx):
        return None  # H5: back to SG state 2 for a fail-safe cause
    limit = ctx.device.max_switches_per_hour
    if limit is None:
        limit = ctx.settings.default_max_switches_per_hour
    count = ctx.runtime.switches_in_window(ctx.now)
    if count >= limit:
        return Reason(key="safety.max_switches", args={"limit": limit, "count": count})
    return None


def check_write_rate(ctx: InvariantContext) -> Reason | None:
    """At most one write per ``min_write_interval_s`` per device."""
    if isinstance(ctx.action, ReleaseAction):
        return None
    last = ctx.runtime.last_write_ts
    if last is None:
        return None
    wait = timedelta(seconds=ctx.settings.min_write_interval_s)
    if ctx.now - last < wait:
        remaining = (last + wait - ctx.now).total_seconds()
        return Reason(key="safety.rate_limited", args={"remaining_s": math.ceil(remaining)})
    return None


def check_change(ctx: InvariantContext) -> Reason | None:
    """Write only on change: the observed state must differ from the target.

    A set-point SunCore sent last that differs from the target counts as a change too: a slow
    integration may still report the value from before that write, and taking a lift back must
    not wait for its echo.
    """
    if isinstance(ctx.action, ReleaseAction):
        return None
    if isinstance(ctx.action, SetpointAction) and ctx.runtime.under_control:
        sent = ctx.runtime.pending_action or ctx.runtime.last_written
        if isinstance(sent, SetpointAction) and not action_matches(ctx.action, sent):
            return None
    if ctx.state is not None and action_matches_state(ctx.action, ctx.state, ctx.device):
        return Reason(key="safety.write_no_change")
    return None


def check_battery_reserve(ctx: InvariantContext) -> Reason | None:
    """Never add load while the battery discharges at or below the reserve (guard)."""
    delta = power_delta_w(ctx)
    if delta is None or delta <= 0 or ctx.flows is None or ctx.reserve_soc_pct is None:
        return None
    if _charge_with_allowance(ctx) and ctx.ev.battery_locked:
        return None  # E6: SunCore holds the battery's energy; the charge is grid-fed (E3)
    soc = ctx.flows.battery_soc_pct.value
    battery = ctx.flows.battery_w.value
    if soc is None or battery is None:
        return None
    if battery < 0 and soc <= ctx.reserve_soc_pct:
        return Reason(
            key="safety.battery_reserve",
            args={"soc_pct": round(soc, 1), "reserve_pct": ctx.reserve_soc_pct},
        )
    return None


def check_climate_switch_on(ctx: InvariantContext) -> Reason | None:
    """A climate unit that is off is only switched on with ``allow_switch_on``, and
    only through the configured ``switch_on_hvac_mode``.

    ``lg_thinq`` turns the unit on for a ``set_temperature`` while off
    (research/device-integrations.md), so a set-point write counts as switching on.
    A ``ModeAction`` with any other mode (``dry``, ``fan_only``, ...) while off is
    rejected even with the opt-in. An unknown state is treated as off.
    """
    if ctx.device.kind is not DeviceKind.CLIMATE:
        return None
    target = action_turns_on(ctx.action, ctx.device)
    if target is not True:
        return None
    if device_is_on(ctx.state) is True:
        return None
    if not ctx.device.allow_switch_on or ctx.device.switch_on_hvac_mode is None:
        return Reason(key="safety.climate_off")
    if isinstance(ctx.action, ModeAction) and ctx.action.mode != ctx.device.switch_on_hvac_mode:
        return Reason(
            key="safety.climate_switch_on_mode",
            args={"mode": ctx.action.mode, "allowed": ctx.device.switch_on_hvac_mode},
        )
    return None


def check_heat_limit(ctx: InvariantContext) -> Reason | None:
    """No load increase for a thermal device at its ``comfort.max_c`` (water heater tank).

    Applies to a device with a ``temperature`` probe and a comfort band (not climate set-point
    control); a probe that is unknown, stale or not in °C counts as a full tank. Lowering and
    switching off stay allowed; an increase is any action with a positive (or unknown)
    added demand that is not a switch-off.
    """
    if isinstance(ctx.action, ReleaseAction) or not heat_capped(ctx.device, ctx.state):
        return None
    if action_turns_on(ctx.action, ctx.device) is False:
        return None
    delta = power_delta_w(ctx)
    if delta is not None and delta <= 0:
        return None
    assert ctx.device.comfort is not None
    temperature = None if ctx.state is None else ctx.state.temperature_c
    if temperature is None:
        return Reason(key="safety.heat_temperature_unknown")
    return Reason(
        key="safety.heat_limit",
        args={"temperature_c": round(temperature, 1), "max_c": ctx.device.comfort.max_c},
    )


def _fuse_shed(ctx: InvariantContext) -> bool:
    if ctx.device.program is not None and program_running(ctx.device, ctx.program, ctx.now) in (
        True,
        None,
    ):
        return False  # review 6-F H3: the G2 waiver never interrupts a running program
    return fuse_shed_waiver(ctx.device.kind, True, ctx.flows, ctx.grid) or ev_unlocked_shed_waiver(
        ctx.device.control, ctx.ev, True, ctx.flows
    )


def _user_base_c(runtime: DeviceRuntime, state: DeviceState | None) -> float | None:
    """The user's own set-point for H4 (review 6-K, A3): the takeover baseline the gate read
    back (renewed after a detected override), never the controller's ``base_c`` that the gate
    copies into ``base_setpoint_c`` on every write. Before the take-over it is the observed
    set-point, which is then still the user's own."""
    if not runtime.under_control and state is not None and state.setpoint_c is not None:
        return state.setpoint_c
    baseline = runtime.baseline
    if isinstance(baseline, SetpointAction):
        return baseline.setpoint_c
    return _recorded_base_c(runtime)


def _failsafe(ctx: InvariantContext) -> bool:
    return failsafe_reduction(
        ctx.action, ctx.device, ctx.state, ctx.grid.grid_state, ctx.grid.para14a_status
    )


def check_heat_pump(ctx: InvariantContext) -> Reason | None:
    """H1-H5 of a heat pump (``safety.heatpump``): writable SG states only, state 4 only with
    ``allow_forced``, a probe for intensifying, the SG dwell, a lift never below the base, no
    increase while §14a dims a flagged heat pump or in island."""
    action, device = ctx.action, ctx.device
    if isinstance(action, ReleaseAction):
        return None
    for reason in (
        check_sg_action(action, device),
        check_sg_probe(action, device),
        check_sg_dwell(
            action,
            device,
            ctx.state,
            ctx.runtime.last_write_ts,
            ctx.now,
            waived=_failsafe(ctx),
        ),
        check_lift_base(action, device, _user_base_c(ctx.runtime, _known_state(ctx))),
        check_heat_pump_failsafe(
            is_load_increase(ctx),
            device,
            ctx.state,
            ctx.grid.grid_state,
            ctx.grid.para14a_status,
        ),
    ):
        if reason is not None:
            return reason
    return None


def is_load_increase(ctx: InvariantContext) -> bool:
    """The action may add load: not a release, not a switch-off, and either a command that asks
    for more (:func:`command_raises`) or a positive or unknown added demand (an unknown one
    counts as an increase - the conservative direction)."""
    if isinstance(ctx.action, ReleaseAction | BatteryAction):
        return False
    if isinstance(ctx.action, LoadpointAction):
        return loadpoint_raises(ctx.action, ctx.lp.observed)
    if action_turns_on(ctx.action, ctx.device) is False:
        return False
    if command_raises(ctx):
        return True
    delta = power_delta_w(ctx)
    return delta is None or delta > POWER_TOLERANCE_W


def command_raises(ctx: InvariantContext) -> bool:  # noqa: PLR0911 - one per control
    """Whether the command itself asks for more than the device is observed at.

    Judged from the control alone, never from a power estimate: an estimate is exactly what is
    missing or out of date while an input is bridged (control-safety review of PR 8-A, round 2:
    a measured model that has not seen a sample yet expects 0 W from a switch-on, and a learned
    model's lower bound can sit above the level a load is set to). So:

    * a release, a switch-off and a set-point moved toward the user's base never raise;
    * a set-point moved away from the base always does. The base is the one recorded at the
      take-over; before that it is the observed set-point, never what the action claims
      (review R3-3), and without either the move counts as a raise;
    * a stepped, continuous or mode-controlled load and a charger raise when the commanded
      level is above the observed one (an unreadable level counts as 0 W, an unknown commanded
      power as a raise), an SG-ready heat pump when the state goes above normal and above the
      observed state;
    * everything else (on/off, a mode without a power table) raises unless the device is
      observed on already, and a change to another running mode counts as a raise.
    """
    action = ctx.action
    if isinstance(action, ReleaseAction | BatteryAction):
        return False
    if isinstance(action, LoadpointAction):
        return loadpoint_raises(action, ctx.lp.observed)
    if action_turns_on(action, ctx.device) is False:
        return False
    state = _known_state(ctx)
    if isinstance(action, SetpointAction):
        return _setpoint_raises(action, ctx.runtime, state)
    if isinstance(ctx.device.control, SgReadyControl) and isinstance(action, StepAction):
        if action.step <= SG_NORMAL:
            return False
        return state is None or state.step is None or action.step > state.step
    level = observed_level_w(ctx)
    if level is None:
        if device_is_on(state) is not True:
            return True
        return isinstance(action, ModeAction) and (state is None or state.mode != action.mode)
    commanded = expected_power_w(action, ctx.device, ctx.ev.observed, ctx.lp.observed)
    return commanded is None or commanded > level + POWER_TOLERANCE_W


def _held_at_minimum(action: Action, device: DeviceConfig) -> bool:
    """ "0 W" for a number whose minimum is above zero: the driver never writes less than the
    minimum, so the command is a level like any other and not a switch-off."""
    if not isinstance(action, PowerSetpointAction):
        return False
    written = expected_power_w(action, device)  # clamped to the control's range
    return written is None or written > 0


def _setpoint_raises(
    action: SetpointAction, runtime: DeviceRuntime, state: DeviceState | None
) -> bool:
    """A set-point outside the span between the user's base and the observed set-point
    (``state`` is readable or ``None``): farther from the base, or past it on the other side,
    where heating and cooling cannot be told apart. An unreadable set-point counts as the
    base: only a move onto it is no raise. Before a take-over the base is the observed
    set-point, never an older record."""
    if device_is_on(state) is False:
        return True  # the write itself may switch the unit on
    observed = None if state is None else state.setpoint_c
    recorded = _recorded_base_c(runtime)
    base = recorded if recorded is not None else observed
    if base is None:
        return True
    current = observed if observed is not None else base
    low, high = min(base, current), max(base, current)
    return not low - SETPOINT_TOLERANCE_C <= action.setpoint_c <= high + SETPOINT_TOLERANCE_C


def check_sensor_grace(ctx: InvariantContext) -> Reason | None:
    """W1 (Phase 8): no load increase while an input of the device is bridged.

    The watchdog's device grace keeps a device at its level for a short dropout instead of
    releasing it. The price is that SunCore knows less than usual, so it may lower the load or
    switch off, never raise it. What counts as raising is read from the command and the
    observed control state (:func:`command_raises`), not from the power the models expect.
    """
    if ctx.sensor_grace is None or not command_raises(ctx):
        return None
    return ctx.sensor_grace


def check_grid_situation(ctx: InvariantContext) -> Reason | None:
    """G3-G6 (``safety.grid``): island, §14a budget, cool-down and unknown grid inputs."""
    increase = is_load_increase(ctx)
    if not increase:
        return None
    return device_grid_violation(
        kind=ctx.device.kind,
        flagged=ctx.device.para14a,
        increase=increase,
        after_w=expected_power_w(ctx.action, ctx.device, ctx.ev.observed, ctx.lp.observed),
        flows=ctx.flows,
        grid=ctx.grid,
    )


ALL_CHECKS: Final = (
    check_sensor_grace,
    check_program,
    check_ev,
    check_loadpoint,
    check_heat_pump,
    check_climate_switch_on,
    check_comfort,
    check_heat_limit,
    check_change,
    check_min_run_pause,
    check_switch_rate,
    check_write_rate,
    check_grid,
    check_grid_situation,
    check_battery_reserve,
)


def evaluate(ctx: InvariantContext) -> tuple[Reason, ...]:
    """All violated invariants, in check order; empty = the intent may be written."""
    return tuple(r for r in (check(ctx) for check in ALL_CHECKS) if r is not None)


# --- comparison -----------------------------------------------------------------


def action_matches_state(  # noqa: PLR0911
    action: Action, state: DeviceState, device: DeviceConfig | None = None
) -> bool:
    """Whether the observed state already equals the action's target.

    ``DeviceState.value`` is in the control's unit (W, A or %); with ``device`` it is
    converted to W before the comparison with a ``PowerSetpointAction``.
    """
    if not state.known:
        return False
    match action:
        case SwitchAction(on=on):
            return device_is_on(state) == on
        case SetpointAction(setpoint_c=target):
            return (
                device_is_on(state) is not False
                and state.setpoint_c is not None
                and abs(state.setpoint_c - target) <= SETPOINT_TOLERANCE_C
            )
        case StepAction(step=step):
            return state.step == step
        case ModeAction(mode=mode):
            return state.mode == mode
        case PowerSetpointAction(power_w=power):
            if state.value is None:
                return False
            current = state.value
            if device is not None and isinstance(device.control, ContinuousControl):
                current = _continuous_power_w(current, device.control, device.power_model.nominal_w)
            return abs(current - power) <= POWER_TOLERANCE_W
        case ChargeAction():
            return _charge_matches_state(action, state)
        case ReleaseAction() | BatteryAction():  # battery: judged by safety.battery (WP10)
            return False
        case LoadpointAction():
            return _loadpoint_matches_state(action, state)
        case InverterLimitAction():
            return False  # rejected by the gate before the invariants (6-B, not supported)
    return False  # pragma: no cover - exhaustive


def _loadpoint_matches_state(action: LoadpointAction, state: DeviceState) -> bool:
    """evcc already shows the action's mode and the values it sets (nothing to write)."""
    if state.mode != action.mode:
        return False
    if action.max_current_a is not None and (
        state.max_current_a is None
        or abs(state.max_current_a - action.max_current_a) > CURRENT_TOLERANCE_A
    ):
        return False
    return action.limit_soc_pct is None or (
        state.limit_soc_pct is not None
        and round(state.limit_soc_pct) == round(action.limit_soc_pct)
    )


def _charge_matches_state(action: ChargeAction, state: DeviceState) -> bool:
    """The charger shows the action's effective current (0 = not charging) and phases."""
    if action.phases is not None and state.phases is not None and state.phases != action.phases:
        return False
    current = action.effective_current_a
    if current <= 0:
        return state.on is False
    return (
        state.on is True
        and state.value is not None
        and abs(state.value - current) <= CURRENT_TOLERANCE_A
    )


def action_matches(expected: Action, observed: Action | None) -> bool:
    """Read-back comparison: the observed action equals the written one (with tolerance)."""
    if observed is None or expected.kind is not observed.kind:
        return False
    match expected, observed:
        case SetpointAction(setpoint_c=a), SetpointAction(setpoint_c=b):
            return abs(a - b) <= SETPOINT_TOLERANCE_C
        case PowerSetpointAction(power_w=a), PowerSetpointAction(power_w=b):
            return abs(a - b) <= POWER_TOLERANCE_W
        case ChargeAction(), ChargeAction():
            return charge_matches(expected, observed)
        case LoadpointAction(), LoadpointAction():
            return expected.matches(observed)
        case _:
            return expected == observed


__all__ = [
    "ALL_CHECKS",
    "InvariantContext",
    "action_matches",
    "action_matches_state",
    "action_turns_on",
    "check_battery_reserve",
    "check_change",
    "check_climate_switch_on",
    "check_comfort",
    "check_ev",
    "check_grid",
    "check_grid_situation",
    "check_heat_pump",
    "check_loadpoint",
    "check_min_run_pause",
    "check_program",
    "check_sensor_grace",
    "check_switch_rate",
    "check_write_rate",
    "command_raises",
    "device_is_on",
    "evaluate",
    "expected_power_w",
    "is_load_increase",
    "is_switch_transition",
    "power_delta_w",
]

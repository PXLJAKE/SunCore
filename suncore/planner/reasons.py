# SPDX-License-Identifier: Apache-2.0
"""Catalogue keys of the planner's explanations (``planner.*``).

Every key here exists in ``frontend/src/lib/i18n/locales/{en,de}.json``
(``scripts/check_reasons.py`` reads this module like the controller's). The risk model's two
keys (``planner.battery.morning_buffer``, ``planner.battery.evening_target``) are built by
``suncore.forecast.risk`` and reach the planner as finished :class:`Reason` objects.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Final, Literal

# --- plan level: who made the plan and on what ------------------------------------------
SOLVER_OPTIMAL: Final = "planner.solver.optimal"
SOLVER_INCUMBENT: Final = "planner.solver.incumbent"
HEURISTIC_RULES: Final = "planner.heuristic.rules"
FALLBACK_TIMEOUT: Final = "planner.fallback.timeout"
FALLBACK_INFEASIBLE: Final = "planner.fallback.infeasible"
FALLBACK_ERROR: Final = "planner.fallback.error"
FALLBACK_SOLVER_UNAVAILABLE: Final = "planner.fallback.solver_unavailable"
FALLBACK_INVALID_SOLUTION: Final = "planner.fallback.invalid_solution"
FALLBACK_HEURISTIC_BETTER: Final = "planner.fallback.heuristic_better"
FALLBACK_NO_PRICES: Final = "planner.fallback.no_prices"
FALLBACK_SPOT_WITHOUT_FORMULA: Final = "planner.fallback.spot_without_formula"
INPUT_PRICES_PARTIAL: Final = "planner.input.prices_partial"
INPUT_PRICES_FORECAST: Final = "planner.input.prices_forecast"
INPUT_PRICE_FORECAST_UNUSABLE: Final = "planner.input.price_forecast_unusable"
INPUT_NO_PV_FORECAST: Final = "planner.input.no_pv_forecast"
INPUT_NO_LOAD_FORECAST: Final = "planner.input.no_load_forecast"
INPUT_NO_BATTERY_SOC: Final = "planner.input.no_battery_soc"
INPUT_DEVICE_POWER_UNKNOWN: Final = "planner.input.device_power_unknown"

# --- runtime level: why the planner runtime has no (fresh) plan (WP9) ---------------------
STATUS_WAITING: Final = "planner.status.waiting_for_inputs"
STATUS_WAITING_SOC: Final = "planner.status.waiting_for_soc"
STATUS_NO_INPUTS: Final = "planner.status.no_inputs"
STATUS_RUN_FAILED: Final = "planner.status.run_failed"
STATUS_RUN_TIMEOUT: Final = "planner.status.run_timeout"
STATUS_RUN_STUCK: Final = "planner.status.run_stuck"
STATUS_STALE: Final = "planner.status.stale"
STATUS_EXPIRED: Final = "planner.status.expired"
STATUS_NO_PLAN: Final = "planner.status.no_plan"

# --- interval level -------------------------------------------------------------------
GRID_CHARGE: Final = "planner.battery.grid_charge"
CHARGE_SURPLUS: Final = "planner.battery.charge_surplus"
DISCHARGE_HOUSE: Final = "planner.battery.discharge_house"
HOLD_FOR_EVENING: Final = "planner.battery.hold_for_evening"
HOLD_FOR_PRICE: Final = "planner.battery.hold_for_price"
HOLD_FOR_EXPECTED_PRICE: Final = "planner.battery.hold_for_expected_price"
HOLD_FOR_NEXT_DAYS: Final = "planner.battery.hold_for_next_days"
FEED_IN_PRICE: Final = "planner.battery.feed_in_price"
FEED_IN_LIMIT: Final = "planner.battery.feed_in_limit"
FEED_IN_VALUE: Final = "planner.battery.feed_in_value"
AT_RESERVE: Final = "planner.battery.at_reserve"
BATTERY_FULL: Final = "planner.battery.full"
PREFER_FULL: Final = "planner.battery.prefer_full"
USER_TARGET: Final = "planner.battery.user_target"
ONE_OFF_TARGET: Final = "planner.battery.one_off_target"
ONE_OFF_HOLD: Final = "planner.battery.one_off_hold"
"""A one-off goal: the charge at its time, and the time it is kept until (ADR-0029)."""
TARGET_SHORTFALL: Final = "planner.battery.target_shortfall"
"""Only for a target the user set; a derived one that is out of reach says so in
:data:`EVENING_LIMITED` and is no warning (Phase 8, 4.4)."""
SHORTFALL_CAUSE: Final = "planner.battery.shortfall_cause"
"""Why the user's target is out of reach, next to :data:`TARGET_SHORTFALL`."""
EVENING_LIMITED: Final = "planner.battery.evening_limited"
DEVICE_SURPLUS: Final = "planner.device.surplus"
DEVICE_THROTTLED: Final = "planner.device.throttled"
EXPORT_NEGATIVE_PRICE_AVOIDED: Final = "planner.export.negative_price_avoided"
EXPORT_LIMIT: Final = "planner.export.limit"
EXPORT_SURPLUS: Final = "planner.export.surplus"
GRID_IMPORT: Final = "planner.grid.import"
BALANCED: Final = "planner.interval.balanced"

# --- flexible loads and grid (Phase 6 WP8) ----------------------------------------------
EV_SURPLUS: Final = "planner.ev.surplus"
EV_GRID_FOR_TARGET: Final = "planner.ev.grid_for_target"
EV_FLOOR: Final = "planner.ev.floor"
EV_TARGET_SHORTFALL: Final = "planner.ev.target_shortfall"
EV_NOT_CONNECTED: Final = "planner.ev.not_connected"
EV_NEED_UNKNOWN: Final = "planner.ev.need_unknown"
JOB_START: Final = "planner.job.start"
JOB_RUNNING: Final = "planner.job.running"
JOB_DEADLINE_INFEASIBLE: Final = "planner.job.deadline_infeasible"
JOB_IGNORED: Final = "planner.job.ignored"
THERMAL_PREHEAT_SURPLUS: Final = "planner.thermal.preheat_surplus"
THERMAL_PREHEAT_GRID: Final = "planner.thermal.preheat_grid"
THERMAL_COMFORT_SHORTFALL: Final = "planner.thermal.comfort_shortfall"
THERMAL_ENERGY_ONLY: Final = "planner.thermal.energy_only"
GRID_PEAK: Final = "planner.grid.peak"
GRID_IMPORT_LIMIT_EXCEEDED: Final = "planner.grid.import_limit_exceeded"
GRID_PARA14A: Final = "planner.grid.para14a"
GRID_PARA14A_UNKNOWN: Final = "planner.grid.para14a_unknown"

# Built by the risk model (WP7); listed so the planner names them in one place.
MORNING_BUFFER: Final = "planner.battery.morning_buffer"
EVENING_TARGET: Final = "planner.battery.evening_target"

# --- state or action (Phase 8, PR 8-C) --------------------------------------------------
ReasonKind = Literal["action", "state"]
ACTION: Final = "action"
"""SunCore intervenes: it charges from the grid, holds the battery back, runs, starts or holds
back a device, limits the export, or works towards a target the user set."""
STATE: Final = "state"
"""What happens anyway or what the plan knows: where the energy flows, a level that is reached,
a target SunCore derived by itself, a warning, who made the plan."""

ACTION_KEYS: Final = frozenset(
    {
        GRID_CHARGE,
        HOLD_FOR_EVENING,
        HOLD_FOR_PRICE,
        HOLD_FOR_EXPECTED_PRICE,
        HOLD_FOR_NEXT_DAYS,
        FEED_IN_PRICE,
        FEED_IN_LIMIT,
        FEED_IN_VALUE,
        USER_TARGET,
        ONE_OFF_TARGET,
        ONE_OFF_HOLD,
        DEVICE_SURPLUS,
        DEVICE_THROTTLED,
        EXPORT_NEGATIVE_PRICE_AVOIDED,
        EXPORT_LIMIT,
        EV_SURPLUS,
        EV_GRID_FOR_TARGET,
        EV_FLOOR,
        JOB_START,
        THERMAL_PREHEAT_SURPLUS,
        THERMAL_PREHEAT_GRID,
        GRID_PARA14A,
    }
)
"""The reasons a "next action" may show."""

STATE_KEYS: Final = frozenset(
    {
        AT_RESERVE,
        CHARGE_SURPLUS,
        DISCHARGE_HOUSE,
        EVENING_LIMITED,
        EVENING_TARGET,
        BATTERY_FULL,
        MORNING_BUFFER,
        PREFER_FULL,
        SHORTFALL_CAUSE,
        TARGET_SHORTFALL,
        EV_NEED_UNKNOWN,
        EV_NOT_CONNECTED,
        EV_TARGET_SHORTFALL,
        EXPORT_SURPLUS,
        FALLBACK_ERROR,
        FALLBACK_HEURISTIC_BETTER,
        FALLBACK_INFEASIBLE,
        FALLBACK_INVALID_SOLUTION,
        FALLBACK_NO_PRICES,
        FALLBACK_SOLVER_UNAVAILABLE,
        FALLBACK_SPOT_WITHOUT_FORMULA,
        FALLBACK_TIMEOUT,
        GRID_IMPORT,
        GRID_IMPORT_LIMIT_EXCEEDED,
        GRID_PARA14A_UNKNOWN,
        GRID_PEAK,
        HEURISTIC_RULES,
        INPUT_DEVICE_POWER_UNKNOWN,
        INPUT_NO_BATTERY_SOC,
        INPUT_NO_LOAD_FORECAST,
        INPUT_NO_PV_FORECAST,
        INPUT_PRICES_PARTIAL,
        INPUT_PRICES_FORECAST,
        INPUT_PRICE_FORECAST_UNUSABLE,
        BALANCED,
        JOB_DEADLINE_INFEASIBLE,
        JOB_IGNORED,
        JOB_RUNNING,
        SOLVER_INCUMBENT,
        SOLVER_OPTIMAL,
        STATUS_EXPIRED,
        STATUS_NO_INPUTS,
        STATUS_NO_PLAN,
        STATUS_RUN_FAILED,
        STATUS_RUN_STUCK,
        STATUS_RUN_TIMEOUT,
        STATUS_STALE,
        STATUS_WAITING,
        STATUS_WAITING_SOC,
        THERMAL_COMFORT_SHORTFALL,
        THERMAL_ENERGY_ONLY,
    }
)
"""The reasons that only describe: flows, levels, derived targets, warnings, who made the plan.
Every key of this module is in exactly one of the two sets; ``scripts/gen_reason_kinds.py
--check`` and the tests fail for a key in neither, so a new reason gets its kind on purpose."""


def _all_keys() -> frozenset[str]:
    return frozenset(
        value
        for name, value in globals().items()
        if name.isupper() and isinstance(value, str) and value.startswith("planner.")
    )


UNCLASSIFIED_KEYS: Final = _all_keys() - ACTION_KEYS - STATE_KEYS
"""Keys without a kind. Empty in a correct tree (enforced by the generator check)."""

REASON_KINDS: Final[Mapping[str, ReasonKind]] = {
    **dict.fromkeys(sorted(STATE_KEYS), STATE),
    **dict.fromkeys(sorted(ACTION_KEYS), ACTION),
}
"""Every key of this module with its kind (the frontend gets it as a generated file,
``scripts/gen_reason_kinds.py``)."""


def reason_kind(key: str) -> ReasonKind:
    """The kind of a plan reason. A key without one counts as a state: nothing is announced as
    an action by accident."""
    return REASON_KINDS.get(key, STATE)

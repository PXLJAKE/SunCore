# SPDX-License-Identifier: Apache-2.0
"""What the planner plans with (Phase 4 WP8): one immutable snapshot, built by a pure function.

:func:`build_inputs` turns the services' outputs into :class:`PlannerInputs` on the 15-minute
planning grid from the quarter hour containing ``now`` to ``now + 48 h``. It does no I/O; the
runtime (WP9) collects the arguments:

* ``prices``: :meth:`suncore.tariff.TariffService.prices` (end prices, export already 0 where
  the region's negative-price rule applies). A ``spot_only`` series (no price formula
  configured) is **refused**: the planner then plans without price optimisation
  (:attr:`PriceMode.FLAT`) and says why (``planner.fallback.spot_without_formula``) - a bare
  spot price is not what the user pays and would plan grid charging on the wrong numbers.
* ``pv``: the blended PV :class:`~suncore.core.series.QuantileSeries`; ``load``: the base-load
  forecast (house minus controlled devices).
* ``morning_buffer`` / ``evening_target``: the risk model's results (WP7; anything with
  ``soc_pct`` and ``reason``, e.g. ``SocTarget`` or ``RiskTargetView``) and ``evening_at``
  (``RiskView.evening_at``). Caution enters **only** through these targets (plan §0: no P10
  constraints; the device budget before each target, ``model.Economics.device_budget``, is
  computed on P50, review D4). An evening target at max SoC is placed at the start of the
  evening's deficit, so the plan never holds a full battery while the house imports (review
  m2).
* ``goals.battery_target``: a timed soft target at every occurrence of its local time in the
  horizon (maintainer 2026-10-22: its time belongs to the planner).

Prices missing at the end of the horizon (tomorrow's prices before ~13:00) are estimated from the
price history (import, :mod:`suncore.planner.outlook`) or filled with the median of the known
prices (export) and counted (``prices_filled_slots``); grid charging is never planned in a slot
without a known price. ``storage_value`` carries what energy left at the end of the horizon is
worth in the days after it (same module).

The derived evening target only orders the surplus (battery before devices): it is capped at the
SoC self-consumption reaches (:func:`self_consumption_wh`), so it neither buys energy nor holds it
back. When to do that is a matter of price (ADR-0023); on a fixed price holding gains nothing
(ADR-0025). The user's own target and the strategy ``prefer_full`` are never capped.

Times are UTC, powers W (mean over the slot), energies Wh, prices currency/kWh; battery
+ = charging (``core/units.py``). Energy in slot ``t`` is ``power * hours[t]``: the first slot
counts only the time left after ``now`` (:mod:`suncore.planner.slots`, late-car gap, WP9).
"""

from __future__ import annotations

import math
import statistics
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, tzinfo
from enum import StrEnum, unique
from typing import Final, Literal, Protocol

from suncore.core.battery import (
    BatteryModel,
    BatterySettings,
    BatteryStrategy,
    GridChargePolicy,
    effective_reserve_pct,
)
from suncore.core.config import GoalsConfig, OneOffGoal, effective_grid_charge_policy
from suncore.core.control import Plan
from suncore.core.decisions import Reason
from suncore.core.devices import (
    ContinuousControl,
    DeviceConfig,
    ModeControl,
    RelaysControl,
    StepsControl,
    TimeWindow,
)
from suncore.core.series import (
    PLANNING_STEP,
    Grid,
    PriceSeries,
    QuantileSeries,
    TimeSeries,
    planning_grid,
    resample_prices,
    resample_quantiles,
)
from suncore.core.site import BatteryConfig
from suncore.core.tariff import PriceForecast
from suncore.planner import reasons as rk
from suncore.planner.flex import (
    FlexLoad,
    FlexRequest,
    GridRequest,
    PlannerEv,
    PlannerGrid,
    PlannerJob,
    PlannerThermal,
    build_flex,
    build_grid,
    cap_para14a_floors,
)
from suncore.planner.outlook import (
    ESTIMATE_DISCOUNT,
    PriceEstimate,
    price_estimate,
    storage_value,
    tail_hours,
)
from suncore.planner.slots import slot_hours

PLANNER_HORIZON: Final = timedelta(hours=48)
DEFAULT_BUDGET_S: Final = 8.0
"""ADR-0003: solver time budget."""
DEFAULT_MIP_GAP: Final = 0.01
DEFAULT_BASE_LOAD_W: Final = 500.0
"""Base load assumed without a load forecast (review m4): a little above a typical
household's night load, so the battery is not planned as if the house used nothing."""
MIN_BASE_LOAD_W: Final = 100.0
FLAT_IMPORT_PRICE: Final = 1.0
"""Nominal import price of :attr:`PriceMode.FLAT` (no price optimisation): every imported kWh
counts the same, so the plan maximises self-sufficiency; the objective is then not money."""
DEVICE_VALUE_MARGIN: Final = 0.01
"""Automatic device value above the export price (currency/kWh): consumption beats export."""
STORE_BEFORE_EXPORT_PER_KWH: Final = 0.005
"""How much more a stored kWh is worth at least than its export (after losses and wear)."""
DAYLIGHT_SHARE: Final = 0.02
EVENING_GAP_PCT: Final = 5.0
"""From this gap on the plan says that the sun does not reach the derived evening target."""
EVENING_NONE_PCT: Final = 2.0
"""When the sun adds no more than this to the battery by the evening: "no target today"."""
FALLBACK_SUNSET: Final = time(19, 0)

ScalarArg = str | int | float | bool


@unique
class PriceMode(StrEnum):
    """Whether the plan optimises cost on real prices or only self-sufficiency."""

    MARKET = "market"
    FLAT = "flat"


GoalKind = Literal["morning_buffer", "evening_target", "user_target", "one_off", "prefer_full"]


class TargetLike(Protocol):
    """A computed SoC with its reason (``forecast.risk.SocTarget``, ``RiskTargetView``)."""

    @property
    def soc_pct(self) -> float: ...

    @property
    def reason(self) -> Reason: ...


@dataclass(frozen=True, slots=True)
class SocGoal:
    """A soft lower bound on the SoC at the end of the slot that contains ``at``."""

    kind: GoalKind
    soc_pct: float
    at: datetime
    reason: Reason
    orders_only: bool = False
    """The goal only puts the battery before the devices; it never holds energy back or buys it
    (derived evening target, except with ``prefer_full``; ADR-0023, ADR-0025)."""
    hold_from: datetime | None = None
    """The bound holds in every slot from the one that contains this time until ``at``, not only
    at its end (a one-off goal that keeps the energy, ADR-0029)."""


@dataclass(frozen=True, slots=True)
class PlannerDevice:
    """A controllable consumer as flexible energy (Phase 4: no thermal model, no binaries).

    ``min_w`` is informational: the LP plans ``[0, max_w]`` (a semi-continuous minimum
    needs a binary; Phase 6). ``allowed[t]`` = the device's time windows admit slot ``t``.
    """

    device_id: str
    max_w: float
    allowed: tuple[bool, ...]
    value_per_kwh: float | None = None
    """Configured utility; ``None`` = automatic (just above the export price)."""
    min_w: float = 0.0
    priority: int = 0


@dataclass(frozen=True, slots=True)
class PlannerBattery:
    """The battery as the plan sees it (effective limits, live SoC)."""

    model: BatteryModel
    soc_pct: float
    reserve_pct: float
    """``core.battery.effective_reserve_pct`` (ADR-0013 decision 3), below ``max_soc_pct``."""
    max_soc_pct: float
    max_charge_w: float
    max_discharge_w: float
    strategy: BatteryStrategy = BatteryStrategy.SELF_CONSUMPTION

    @property
    def capacity_wh(self) -> float:
        return self.model.capacity_wh

    @property
    def soc_wh(self) -> float:
        return self.model.soc_to_wh(self.soc_pct)

    @property
    def reserve_wh(self) -> float:
        return self.model.soc_to_wh(self.reserve_pct)

    @property
    def max_wh(self) -> float:
        return self.model.soc_to_wh(self.max_soc_pct)


@dataclass(frozen=True, slots=True)
class PlannerWeights:
    """Expert weights of the objective (BRIEF §4.12); ``None`` = derived from the prices.

    Defaults (module ``model`` documents the derivation): self-sufficiency 0.01/kWh (plan
    §0), curtailment 0.0001/kWh (a tie-breaker: export at price 0 beats curtailment),
    morning buffer ``2 * max|price| + 0.5``, evening and user targets ``10 * max|price| + 1``,
    reserve ``100 * max|price| + 10`` (all per kWh of shortfall), terminal value
    ``median(import) * discharge efficiency - degradation / 2``.
    """

    autarky_per_kwh: float = 0.01
    curtail_per_kwh: float = 1e-4
    buffer_penalty_per_kwh: float | None = None
    target_penalty_per_kwh: float | None = None
    reserve_penalty_per_kwh: float | None = None
    terminal_value_per_kwh: float | None = None
    comfort_penalty_per_kh: float | None = None
    """Phase 6: per K and hour outside a thermal device's comfort band (``None`` = derived,
    ``flexmodel.flex_economics``)."""


@dataclass(frozen=True, slots=True)
class PlannerInputs:
    """Everything one planner run needs, on one grid (all tuples have ``len(starts)`` items)."""

    now: datetime
    starts: tuple[datetime, ...]
    step: timedelta
    tz: tzinfo
    import_price: tuple[float, ...]
    """Price used by the objective (filled; :data:`FLAT_IMPORT_PRICE` in flat mode)."""
    export_price: tuple[float, ...]
    import_known: tuple[float | None, ...]
    """The source's import price (``None`` = unknown); grid charging needs a known one."""
    price_mode: PriceMode
    pv_p10: tuple[float, ...]
    pv_p50: tuple[float, ...]
    pv_p90: tuple[float, ...]
    load_p10: tuple[float, ...]
    load_p50: tuple[float, ...]
    load_p90: tuple[float, ...]
    battery: PlannerBattery | None = None
    grid_charge_w: tuple[float, ...] = ()
    """Most the battery may charge from the grid per slot (0 = policy or spread rule says no)."""
    grid_charge_policy: GridChargePolicy = field(default_factory=GridChargePolicy)
    goals: tuple[SocGoal, ...] = ()
    morning_buffer_pct: float | None = None
    """"Battery first until X %" for the coming daytime (``priority_until_soc_pct``)."""
    storage_value: tuple[tuple[float, float], ...] = ()
    """Worth of the energy left at the end of the horizon, ``(Wh, currency/kWh)`` segments of
    falling value (:func:`suncore.planner.outlook.storage_value`); empty = the terminal value of
    :class:`PlannerWeights`."""
    estimate_discount: float = 0.0
    """See :data:`suncore.planner.outlook.ESTIMATE_DISCOUNT`; 0 on a tariff that never varies."""
    export_discouraged: tuple[bool, ...] = ()
    """Slots where the region's negative-price rule zeroed the export price (proxy: export
    price <= 0 while the known import price is negative): exporting there costs a small
    penalty above curtailment (review D3; curtailment is informational until Phase 6)."""
    import_limit_w: float | None = None
    export_limit_w: float | None = None
    devices: tuple[PlannerDevice, ...] = ()
    previous: Plan | None = None
    weights: PlannerWeights = field(default_factory=PlannerWeights)
    reasons: tuple[Reason, ...] = ()
    """Plan-level reasons about the inputs (no prices, missing forecasts)."""
    assumptions: Mapping[str, ScalarArg] = field(default_factory=dict)
    # Phase 6 WP8 (module ``flex``): flexible loads and grid limits, each only when present.
    evs: tuple[PlannerEv, ...] = ()
    jobs: tuple[PlannerJob, ...] = ()
    thermals: tuple[PlannerThermal, ...] = ()
    grid: PlannerGrid | None = None
    import_limits_w: tuple[float | None, ...] = ()
    """Effective import limit per slot (``core.grid``); empty = ``import_limit_w`` everywhere."""
    export_limits_w: tuple[float | None, ...] = ()
    """Effective export limit per slot; empty = ``export_limit_w`` everywhere."""
    hours: tuple[float, ...] = field(init=False, repr=False, compare=False)
    """Usable hours per slot, derived from ``now`` (:func:`~suncore.planner.slots.slot_hours`):
    the first slot only counts the time left. Every energy and cost is ``power * hours[t]``."""

    def __post_init__(self) -> None:
        n = len(self.starts)
        if n == 0:
            msg = "planner inputs: empty grid"
            raise ValueError(msg)
        object.__setattr__(self, "hours", slot_hours(self.now, self.starts, self.step))
        series = (
            self.import_price,
            self.export_price,
            self.import_known,
            self.pv_p10,
            self.pv_p50,
            self.pv_p90,
            self.load_p10,
            self.load_p50,
            self.load_p90,
        )
        if any(len(s) != n for s in series):
            msg = "planner inputs: every series needs one value per slot"
            raise ValueError(msg)
        if self.export_discouraged and len(self.export_discouraged) != n:
            msg = "planner inputs: export_discouraged needs one value per slot"
            raise ValueError(msg)
        if self.grid_charge_w and len(self.grid_charge_w) != n:
            msg = "planner inputs: grid_charge_w needs one value per slot"
            raise ValueError(msg)
        if any(len(d.allowed) != n for d in self.devices):
            msg = "planner inputs: device windows need one value per slot"
            raise ValueError(msg)
        for limits in (self.import_limits_w, self.export_limits_w):
            if limits and len(limits) != n:
                msg = "planner inputs: per-slot limits need one value per slot"
                raise ValueError(msg)
        if any(len(f.max_w) != n or len(f.grid_max_w) != n for f in self.flex_loads):
            msg = "planner inputs: flexible loads need one value per slot"
            raise ValueError(msg)
        ids = [f.device_id for f in self.flex_loads] + [d.device_id for d in self.devices]
        if len(set(ids)) != len(ids):
            msg = "planner inputs: a device is planned twice"
            raise ValueError(msg)
        floats = (*series[:2], *series[3:])
        if any(not math.isfinite(v) for s in floats for v in s):
            msg = "planner inputs: values must be finite"
            raise ValueError(msg)

    @property
    def n(self) -> int:
        return len(self.starts)

    @property
    def dt_h(self) -> float:
        """The nominal slot length (h); energies use :attr:`hours` (the first slot is shorter)."""
        return self.step / timedelta(hours=1)

    @property
    def end(self) -> datetime:
        return self.starts[-1] + self.step

    def discouraged(self, t: int) -> bool:
        return bool(self.export_discouraged) and self.export_discouraged[t]

    def price_estimated(self, t: int) -> bool:
        """The import price of slot ``t`` is a stand-in (median fill or flat mode)."""
        return self.import_known[t] is None

    def guess_cost_at(self, t: int) -> float:
        """What a kWh discharged in ``t`` is worth less because its price is only estimated."""
        if not self.price_estimated(t):
            return 0.0
        return max(0.0, self.import_price[t]) * self.estimate_discount

    def grid_charge_at(self, t: int) -> float:
        return self.grid_charge_w[t] if self.grid_charge_w else 0.0

    @property
    def flex_loads(self) -> tuple[FlexLoad, ...]:
        """EVs, then program jobs, then thermal loads (the LP's column order)."""
        return (*self.evs, *self.jobs, *self.thermals)

    def import_limit_at(self, t: int) -> float | None:
        return self.import_limits_w[t] if self.import_limits_w else self.import_limit_w

    def export_limit_at(self, t: int) -> float | None:
        return self.export_limits_w[t] if self.export_limits_w else self.export_limit_w

    def para14a_at(self, t: int) -> float | None:
        return None if self.grid is None else self.grid.para14a_at(t)

    def peak_price(self) -> float:
        return self.grid.peak_price_per_kw if self.grid is not None and self.grid.peak else 0.0

    def month_of(self, t: int) -> int:
        return self.grid.month_of_slot[t] if self.grid is not None and self.grid.peak else 0

    def month_floors_w(self) -> tuple[float, ...]:
        return self.grid.month_floor_w if self.grid is not None and self.grid.peak else ()

    def slot_of(self, at: datetime) -> int | None:
        """Index of the slot whose *end* is the first at or after ``at`` (``None`` = outside)."""
        if at <= self.starts[0] or at > self.end:
            return None
        index = math.ceil((at - self.starts[0]) / self.step) - 1
        return max(0, min(self.n - 1, index))


# --- builder ------------------------------------------------------------------------------


def _inside(window: TimeWindow, local: datetime) -> bool:
    """Same rule as the controller's window check (``controller.allocation``)."""
    day = local.weekday()
    t = local.time().replace(tzinfo=None)
    if window.start < window.end:
        return day in window.days and window.start <= t < window.end
    previous = (day - 1) % 7
    return (day in window.days and t >= window.start) or (
        previous in window.days and t < window.end
    )


def window_allows(windows: Sequence[TimeWindow], local: datetime) -> bool:
    allows = [w for w in windows if w.mode == "allow"]
    if any(_inside(w, local) for w in windows if w.mode == "block"):
        return False
    return not allows or any(_inside(w, local) for w in allows)


def device_max_power_w(device: DeviceConfig) -> float | None:
    """The power a device draws when fully on (mirrors the controller's nominal power)."""
    nominal = device.power_model.nominal_w
    if nominal is not None:
        return nominal
    control = device.control
    if isinstance(control, StepsControl | RelaysControl):
        return control.steps[-1].power_w
    if isinstance(control, ModeControl):
        return max(m.power_w for m in control.modes)
    if isinstance(control, ContinuousControl):
        if control.unit == "W":
            return control.max
        if control.unit == "A":
            return control.max * control.voltage_v * control.phases
    return None


def _device_min_w(device: DeviceConfig) -> float:
    control = device.control
    if isinstance(control, ContinuousControl) and control.unit == "W":
        return control.min
    return 0.0


def _quantiles(
    series: QuantileSeries | None, grid: Grid, fill: float | None
) -> tuple[list[float], list[float], list[float], int]:
    """P10/P50/P90 on ``grid`` (W, never negative); a missing P50 becomes ``fill`` (``None`` =
    the mean of the known values), a missing outer quantile the P50."""
    if series is None:
        zero = [0.0 if fill is None else fill] * grid.count
        return zero, list(zero), list(zero), grid.count
    q = resample_quantiles(series, grid)
    known = [v for v in q.p50.values if v is not None]
    default = fill if fill is not None else (statistics.fmean(known) if known else 0.0)
    p10: list[float] = []
    p50: list[float] = []
    p90: list[float] = []
    for lo, mid, hi in zip(q.p10.values, q.p50.values, q.p90.values, strict=True):
        m = default if mid is None else max(0.0, mid)
        p50.append(m)
        p10.append(m if lo is None else min(m, max(0.0, lo)))
        p90.append(m if hi is None else max(m, hi))
    return p10, p50, p90, grid.count - len(known)


def _median(values: Sequence[float]) -> float:
    return statistics.median(values) if values else 0.0


@dataclass(frozen=True, slots=True)
class _Prices:
    mode: PriceMode
    import_price: list[float]
    export_price: list[float]
    known: list[float | None]
    filled: int
    reasons: list[Reason]
    estimate: PriceEstimate | None = None
    """The assumed price where none is published (market mode only)."""

    @property
    def varies(self) -> bool:
        """The published import prices are not all the same (a dynamic or time-of-use tariff)."""
        return len({round(v, 6) for v in self.known if v is not None}) > 1

    @property
    def estimate_discount(self) -> float:
        """A fixed price is no guess, and without prices there is nothing to compare with."""
        return ESTIMATE_DISCOUNT if self.estimate is not None and self.varies else 0.0


def _prices(
    prices: PriceSeries | None,
    grid: Grid,
    tz: tzinfo,
    history: Sequence[PriceSeries] = (),
    forecast: PriceForecast | None = None,
) -> _Prices:
    if prices is None:
        return _Prices(
            PriceMode.FLAT,
            [FLAT_IMPORT_PRICE] * grid.count,
            [0.0] * grid.count,
            [None] * grid.count,
            0,
            [Reason(key=rk.FALLBACK_NO_PRICES)],
        )
    on_grid = resample_prices(prices, grid)
    raw_import = list(on_grid.import_price.values)
    raw_export: list[float | None] = (
        [None] * grid.count if on_grid.export_price is None else list(on_grid.export_price.values)
    )
    known_export = [v for v in raw_export if v is not None]
    export_fill = _median(known_export)
    export = [export_fill if v is None else v for v in raw_export]
    known_import = [v for v in raw_import if v is not None]
    if on_grid.price_includes == "spot_only":
        return _Prices(
            PriceMode.FLAT,
            [FLAT_IMPORT_PRICE] * grid.count,
            export,
            [None] * grid.count,
            0,
            [Reason(key=rk.FALLBACK_SPOT_WITHOUT_FORMULA, args={"source": prices.source_id})],
        )
    if not known_import:
        return _Prices(
            PriceMode.FLAT,
            [FLAT_IMPORT_PRICE] * grid.count,
            export,
            [None] * grid.count,
            0,
            [Reason(key=rk.FALLBACK_NO_PRICES)],
        )
    starts = list(grid.starts())
    estimate = price_estimate(starts, raw_import, history, tz, forecast)
    empty = [s for s, v in zip(starts, raw_import, strict=True) if v is None]
    filled = len(empty)
    used = estimate.forecast
    forecast_slots = 0 if used is None else sum(1 for s in empty if used.at(s) is not None)
    found: list[Reason] = []
    if used is not None and forecast_slots:
        found.append(
            Reason(
                key=rk.INPUT_PRICES_FORECAST,
                args={
                    "slots": forecast_slots,
                    "factor": round(used.factor, 2),
                    "surcharge": round(used.surcharge, 3),
                },
            )
        )
    elif used is not None and filled:
        found.append(Reason(key=rk.INPUT_PRICE_FORECAST_UNUSABLE))
    if filled > forecast_slots:
        last = max(i for i, v in enumerate(raw_import) if v is not None)
        found.append(
            Reason(
                key=rk.INPUT_PRICES_PARTIAL,
                args={
                    "known_until": (grid.start + grid.step * (last + 1))
                    .astimezone(tz)
                    .strftime("%Y-%m-%d %H:%M"),
                    "filled_slots": filled - forecast_slots,
                },
            )
        )
    return _Prices(
        PriceMode.MARKET,
        [estimate.at(s) if v is None else v for s, v in zip(starts, raw_import, strict=True)],
        export,
        raw_import,
        filled,
        found,
        estimate,
    )


def grid_charge_allowance(
    starts: Sequence[datetime],
    known: Sequence[float | None],
    *,
    load_w: Sequence[float],
    battery: PlannerBattery | None,
    policy: GridChargePolicy,
    tz: tzinfo,
    import_limit_w: float | None,
) -> list[float]:
    """Most grid-charging power per slot (W); 0 where it is not allowed.

    Allowed only where :meth:`GridChargePolicy.allows` admits the slot start with the slot's
    **known** import price (an unknown price never satisfies a price level) and, on a
    tariff whose price varies, the spread rule pays against the best known later price
    (:meth:`BatteryModel.grid_charge_pays`). The power is bounded by the battery's charge
    limit, the policy's ``max_power_w`` and the import headroom ``import_limit - base load``
    (ADR-0013: the site import limit always holds). An ``economic`` policy needs a price that
    varies: on a flat tariff buying ahead only loses energy. A slot without a known price (flat
    mode, unpublished prices) never allows grid charging, even under a schedule-only policy.

    While a one-off goal grants it (:meth:`GridChargePolicy.granted`, ADR-0029) a slot is allowed
    whatever its price, known or not.
    """
    n = len(starts)
    if battery is None or not (policy.enabled or any(policy.granted(s) for s in starts)):
        return [0.0] * n
    distinct = {round(v, 6) for v in known if v is not None}
    dynamic = len(distinct) > 1
    best_later: list[float | None] = [None] * n
    running: float | None = None
    for t in range(n - 1, -1, -1):
        best_later[t] = running
        value = known[t]
        if value is not None:
            running = value if running is None else max(running, value)
    out: list[float] = []
    for t in range(n):
        price = known[t]
        if policy.granted(starts[t]):
            out.append(_grid_charge_cap(battery, policy, import_limit_w, load_w[t]))
            continue
        if price is None or not policy.allows(starts[t], price, tz):
            # No grid charging without a known price, whatever the policy (review D2).
            out.append(0.0)
            continue
        if dynamic:
            later = best_later[t]
            if price is None or later is None or not battery.model.grid_charge_pays(price, later):
                out.append(0.0)
                continue
        elif policy.economic:
            out.append(0.0)
            continue
        out.append(_grid_charge_cap(battery, policy, import_limit_w, load_w[t]))
    return out


def _grid_charge_cap(
    battery: PlannerBattery, policy: GridChargePolicy, import_limit_w: float | None, load_w: float
) -> float:
    cap = battery.max_charge_w
    if policy.max_power_w is not None:
        cap = min(cap, policy.max_power_w)
    if import_limit_w is not None:
        cap = min(cap, import_limit_w - load_w)
    return max(0.0, cap)


def _local_occurrences(at: time, start: datetime, end: datetime, tz: tzinfo) -> list[datetime]:
    """Every instant in ``(start, end]`` whose local wall time is ``at``."""
    found: list[datetime] = []
    day = start.astimezone(tz).date() - timedelta(days=1)
    last = end.astimezone(tz).date()
    while day <= last:
        moment = datetime.combine(day, at, tzinfo=tz)
        if start < moment <= end:
            found.append(moment)
        day += timedelta(days=1)
    return found


def sunsets(
    starts: Sequence[datetime], step: timedelta, pv: Sequence[float], tz: tzinfo
) -> list[datetime]:
    """Per local day of the grid: the end of its last slot above 2 % of the day's PV peak
    (:data:`FALLBACK_SUNSET` local time on a day without PV in the forecast)."""
    days: dict[date, list[tuple[int, float]]] = {}
    for i, (begin, value) in enumerate(zip(starts, pv, strict=True)):
        days.setdefault(begin.astimezone(tz).date(), []).append((i, value))
    out: list[datetime] = []
    for day, slots in sorted(days.items()):
        peak = max(v for _, v in slots)
        lit = [i for i, v in slots if peak > 0 and v > DAYLIGHT_SHARE * peak]
        out.append(
            starts[lit[-1]] + step if lit else datetime.combine(day, FALLBACK_SUNSET, tzinfo=tz)
        )
    return out


def buffer_goal(
    battery: PlannerBattery,
    target_pct: float,
    *,
    starts: Sequence[datetime],
    step: timedelta,
    pv: Sequence[float],
    load: Sequence[float],
    until: datetime,
    now: datetime | None = None,
) -> tuple[datetime, float] | None:
    """Where the morning buffer becomes a soft SoC target: ``(time, SoC %)`` or ``None``.

    Self-consumption simulation on P50 from the live SoC, battery first (all PV surplus to
    the battery, the battery covers the house deficit down to the reserve, no grid
    charging), until ``until`` (the coming sunset). The goal is the end of the first slot at
    or above ``target_pct``; when PV cannot get there, the highest SoC the simulation reaches
    (at the first slot it reaches it). So the buffer only orders the surplus (battery before
    devices) and never makes the plan hold energy or buy it from the grid by itself.
    ``None`` = the live SoC is already there, or PV adds nothing. ``now``: the first slot
    counts only the time left (:mod:`suncore.planner.slots`; ``None`` = whole slots).
    """
    model = battery.model
    target = model.soc_to_wh(target_pct)
    energy = battery.soc_wh
    if energy >= target - 1e-6:
        return None
    hours_of = slot_hours(now if now is not None else starts[0], starts, step)
    best: tuple[datetime, float] | None = None
    for t, begin in enumerate(starts):
        hours = hours_of[t]
        end = begin + step
        if end > until:
            break
        net = pv[t] - load[t]
        if net > 0:
            gain = min(net, battery.max_charge_w) * hours * model.charge_efficiency
            energy = min(battery.max_wh, energy + gain)
        else:
            loss = min(-net, battery.max_discharge_w) * hours / model.discharge_efficiency
            energy = max(min(energy, battery.reserve_wh), energy - loss)
        if energy >= target - 1e-6:
            return end, target_pct
        if net > 0 and energy > battery.soc_wh + 1e-6 and (best is None or energy > best[1] + 1e-6):
            best = (end, energy)
    if best is None:
        return None
    return best[0], round(model.wh_to_soc(best[1]), 3)


def self_consumption_wh(
    battery: PlannerBattery,
    *,
    starts: Sequence[datetime],
    step: timedelta,
    pv: Sequence[float],
    load: Sequence[float],
    until: datetime,
    now: datetime,
) -> float:
    """Stored energy at ``until`` when the battery just takes all PV surplus and covers every
    deficit on P50 (no holding, no grid charging)."""
    model = battery.model
    energy = battery.soc_wh
    ceiling, floor = max(battery.max_wh, energy), min(battery.reserve_wh, energy)
    for t, (begin, hours) in enumerate(zip(starts, slot_hours(now, starts, step), strict=True)):
        if begin >= until:
            break
        net = pv[t] - load[t]
        if net > 0:
            energy += min(net, battery.max_charge_w) * hours * model.charge_efficiency
        else:
            energy -= min(-net, battery.max_discharge_w) * hours / model.discharge_efficiency
        energy = min(ceiling, max(floor, energy))
    return energy


def _battery(
    settings: BatterySettings, soc_pct: float | None, site_battery: BatteryConfig | None
) -> PlannerBattery | None:
    model = settings.model
    if model is None or soc_pct is None or not math.isfinite(soc_pct):
        return None
    max_soc = model.max_soc_pct
    max_charge, max_discharge = model.max_charge_w, model.max_discharge_w
    if site_battery is not None:
        if site_battery.max_soc_pct is not None:
            max_soc = min(max_soc, site_battery.max_soc_pct)
        if site_battery.max_charge_w is not None:
            max_charge = min(max_charge, site_battery.max_charge_w)
        if site_battery.max_discharge_w is not None:
            max_discharge = min(max_discharge, site_battery.max_discharge_w)
    reserve = min(effective_reserve_pct(site_battery, model), max_soc)
    return PlannerBattery(
        model=model,
        soc_pct=min(100.0, max(0.0, soc_pct)),
        reserve_pct=reserve,
        max_soc_pct=max_soc,
        max_charge_w=max_charge,
        max_discharge_w=max_discharge,
        strategy=settings.strategy,
    )


def _evening_reason(battery: PlannerBattery, reason: Reason, soc: float, kept: float) -> Reason:
    """The derived evening target in words, when self-consumption reaches ``kept`` instead of
    ``soc``: one honest sentence, not a target and a warning that it is missed (Phase 8, 4.4)."""
    if kept >= soc - 0.05:
        return reason
    if kept >= soc - EVENING_GAP_PCT:
        return Reason(key=reason.key, args={**reason.args, "soc_pct": round(kept, 1)})
    start = max(battery.reserve_pct, battery.model.wh_to_soc(battery.soc_wh))
    return Reason(
        key=rk.EVENING_LIMITED,
        args={
            "wanted_pct": round(soc, 1),
            "soc_pct": round(kept, 1),
            "level": "none" if kept <= start + EVENING_NONE_PCT else "part",
        },
    )


def _soc_goals(
    battery: PlannerBattery | None,
    *,
    now: datetime,
    starts: Sequence[datetime],
    step: timedelta,
    tz: tzinfo,
    pv: Sequence[float],
    load: Sequence[float],
    goals: GoalsConfig,
    morning_buffer: TargetLike | None,
    evening_target: TargetLike | None,
    evening_at: datetime | None,
) -> tuple[list[SocGoal], float | None]:
    if battery is None:
        return [], None
    begin, end = starts[0], starts[-1] + step
    out: list[SocGoal] = []
    cap = battery.max_soc_pct
    coming = [at for at in sunsets(starts, step, pv, tz) if at > begin + step]
    evening = evening_at if evening_at is not None else (coming[0] if coming else end)
    if evening_target is not None and begin + step < evening <= end:
        soc = min(cap, evening_target.soc_pct)
        at = evening
        if soc >= cap - 1e-6:
            at = _deficit_start(starts, step, pv, load, evening)
        reason = evening_target.reason
        orders_only = battery.strategy is not BatteryStrategy.PREFER_FULL
        if orders_only:
            kept = battery.model.wh_to_soc(
                self_consumption_wh(
                    battery, starts=starts, step=step, pv=pv, load=load, until=at, now=now
                )
            )
            reason = _evening_reason(battery, reason, soc, kept)
            soc = min(soc, round(kept, 3))
        out.append(SocGoal("evening_target", soc, at, reason, orders_only=orders_only))
    buffer_pct: float | None = None
    buffer_reason: Reason | None = None
    if morning_buffer is not None:
        buffer_pct, buffer_reason = min(cap, morning_buffer.soc_pct), morning_buffer.reason
    elif battery.strategy is BatteryStrategy.PREFER_FULL:
        buffer_pct = cap
        buffer_reason = Reason(key=rk.PREFER_FULL, args={"soc_pct": round(cap, 1)})
    if buffer_pct is not None and buffer_reason is not None:
        # The buffer is for the coming daytime: due at the latest by its sunset.
        until = evening if begin + step < evening <= end else (coming[0] if coming else end)
        until = min(until, end)
        reach = buffer_goal(
            battery, buffer_pct, starts=starts, step=step, pv=pv, load=load, until=until, now=now
        )
        if reach is not None:
            kind: GoalKind = "morning_buffer" if morning_buffer is not None else "prefer_full"
            if reach[1] < buffer_pct - 0.05:
                # PV cannot get there today: the reason names what the plan aims at (m3).
                args = dict(buffer_reason.args)
                args["soc_pct"] = round(reach[1], 1)
                buffer_reason = Reason(key=buffer_reason.key, args=args)
            out.append(SocGoal(kind, reach[1], reach[0], buffer_reason))
    out.extend(_daily_goals(battery, goals, now=now, begin=begin + step, end=end, tz=tz))
    out.extend(_one_off_goals(battery, goals.one_off, now=now, begin=begin, end=end, tz=tz))
    out.sort(key=lambda g: g.at)
    return out, buffer_pct


def _daily_goals(
    battery: PlannerBattery,
    goals: GoalsConfig,
    *,
    now: datetime,
    begin: datetime,
    end: datetime,
    tz: tzinfo,
) -> list[SocGoal]:
    """The daily target at every occurrence of its time; a one-off goal stands in for it on its
    day (ADR-0029)."""
    target, one_off = goals.battery_target, goals.one_off
    if target is None:
        return []
    skipped = (
        None if one_off is None or not one_off.active(now) else one_off.at.astimezone(tz).date()
    )
    hh, mm = (int(x) for x in target.time.split(":"))
    soc = min(battery.max_soc_pct, max(battery.reserve_pct, target.soc_pct))
    reason = Reason(key=rk.USER_TARGET, args={"soc_pct": round(soc, 1), "time": target.time})
    return [
        SocGoal("user_target", soc, moment, reason)
        for moment in _local_occurrences(time(hh, mm), begin, end, tz)
        if moment.astimezone(tz).date() != skipped
    ]


def _one_off_goals(
    battery: PlannerBattery,
    goal: OneOffGoal | None,
    *,
    now: datetime,
    begin: datetime,
    end: datetime,
    tz: tzinfo,
) -> list[SocGoal]:
    """The one-off goal (ADR-0029): the charge at its time, and with ``hold_until`` a second goal
    at the end of the hold that binds in every slot between."""
    if goal is None or not goal.active(now):
        return []
    soc = min(battery.max_soc_pct, max(battery.reserve_pct, goal.soc_pct))

    def local(at: datetime) -> str:
        return at.astimezone(tz).strftime("%H:%M")

    out: list[SocGoal] = []
    if begin < goal.at <= end:
        reason = Reason(
            key=rk.ONE_OFF_TARGET, args={"soc_pct": round(soc, 1), "time": local(goal.at)}
        )
        out.append(SocGoal("one_off", soc, goal.at, reason))
    if goal.hold_until is not None and goal.at < end:
        reason = Reason(
            key=rk.ONE_OFF_HOLD, args={"soc_pct": round(soc, 1), "time": local(goal.hold_until)}
        )
        out.append(
            SocGoal(
                "one_off",
                soc,
                min(goal.hold_until, end),
                reason,
                hold_from=max(goal.at, begin),
            )
        )
    return out


def _storage_value(
    battery: PlannerBattery | None,
    prices: _Prices,
    *,
    end: datetime,
    tz: tzinfo,
    pv: Sequence[float],
    load: Sequence[float],
    pv_outlook: TimeSeries | None,
    policy: GridChargePolicy,
    import_limit_w: float | None,
    weights: PlannerWeights,
) -> tuple[tuple[float, float], ...]:
    """:func:`~suncore.planner.outlook.storage_value` for these inputs (empty without a battery,
    without real prices or with a configured terminal value)."""
    estimate = prices.estimate
    if battery is None or estimate is None or weights.terminal_value_per_kwh is not None:
        return ()
    model = battery.model

    def allowance(at: datetime, price: float, load_w: float) -> float:
        if not prices.varies or not policy.allows(at, price, tz):
            return 0.0
        return _grid_charge_cap(battery, policy, import_limit_w, load_w)

    def outlook(at: datetime) -> float | None:
        assert pv_outlook is not None
        index = (at - pv_outlook.start) // pv_outlook.step
        return pv_outlook.values[index] if 0 <= index < len(pv_outlook) else None

    hours = tail_hours(
        end,
        pv_w=pv,
        load_w=load,
        export_price=prices.export_price,
        price_at=lambda at: estimate.at(at) * (1.0 - prices.estimate_discount),
        grid_charge_at=allowance,
        pv_outlook=None if pv_outlook is None else outlook,
    )
    wear = model.degradation_cost_per_kwh / 2
    final = max(0.0, estimate.default * model.discharge_efficiency - wear)
    # Storing surplus stays better than exporting it, however sunny the next days are: the
    # inverter charges anyway, and a plan that exports past a half-full battery would not happen.
    export = statistics.median(prices.export_price)
    keep = (max(0.0, export) + wear) / model.charge_efficiency + STORE_BEFORE_EXPORT_PER_KWH
    return storage_value(
        model,
        hours,
        floor_wh=battery.reserve_wh,
        max_wh=battery.max_wh,
        max_charge_w=battery.max_charge_w,
        max_discharge_w=battery.max_discharge_w,
        autarky_per_kwh=weights.autarky_per_kwh,
        final_value_per_kwh=final,
        least_value_per_kwh=min(final, keep),
    )


def _deficit_start(
    starts: Sequence[datetime],
    step: timedelta,
    pv: Sequence[float],
    load: Sequence[float],
    evening: datetime,
) -> datetime:
    """Start of the deficit run (load above PV) that ends at ``evening``; ``evening`` if the
    slot before it has surplus. A full battery is due there, not later (review m2)."""
    last = None
    for t, begin in enumerate(starts):
        if begin + step >= evening:
            last = t
            break
    if last is None:
        return evening
    first = last
    while first > 0 and load[first - 1] >= pv[first - 1]:
        first -= 1
    if first == last and load[last] < pv[last]:
        return evening
    return starts[first] if first > 0 else evening


def build_inputs(  # noqa: PLR0912, PLR0915 - one step per input family
    now: datetime,
    *,
    tz: tzinfo,
    load: QuantileSeries | None,
    pv: QuantileSeries | None,
    prices: PriceSeries | None,
    battery: BatterySettings,
    soc_pct: float | None,
    goals: GoalsConfig | None = None,
    site_battery: BatteryConfig | None = None,
    morning_buffer: TargetLike | None = None,
    evening_target: TargetLike | None = None,
    evening_at: datetime | None = None,
    devices: Sequence[DeviceConfig] = (),
    device_max_w: Mapping[str, float] | None = None,
    import_limit_w: float | None = None,
    export_limit_w: float | None = None,
    previous: Plan | None = None,
    weights: PlannerWeights | None = None,
    horizon: timedelta = PLANNER_HORIZON,
    load_fallback_w: float | None = None,
    load_reasons: Sequence[Reason] = (),
    flex: FlexRequest | None = None,
    grid_limits: GridRequest | None = None,
    price_history: Sequence[PriceSeries] = (),
    price_forecast: PriceForecast | None = None,
    pv_outlook: TimeSeries | None = None,
) -> PlannerInputs:
    """The planner's snapshot (module doc); pure.

    ``price_history`` (the stored end prices of the last days) and ``pv_outlook`` (P50 beyond the
    horizon, as far as the sources reach) only shape what energy is worth later (ADR-0023), and
    so does ``price_forecast`` (expected end prices, ADR-0028): a published price always wins and
    grid charging still needs one.

    ``load_reasons``: plan-level reasons about the load forecast from its producer (which load
    model it is, WP12); passed through unchanged, after the planner's own input reasons.

    Phase 6 (module ``flex``): chargers with an ``ev`` spec, program devices and thermal
    devices with a usable model are planned as flexible loads from ``flex`` (runtime state and
    live values; ``None`` = defaults: EV in its default mode, no jobs, no temperatures). With
    ``grid_limits`` the import and export limits are resolved per slot through ``core.grid``
    (they replace ``import_limit_w``/``export_limit_w``), with the peak variable and §14a.
    """
    goals = goals or GoalsConfig()
    grid = planning_grid(now, horizon, PLANNING_STEP)
    starts = tuple(grid.starts())
    found: list[Reason] = []
    pv10, pv50, pv90, pv_missing = _quantiles(pv, grid, 0.0)
    if pv is None:
        found.append(Reason(key=rk.INPUT_NO_PV_FORECAST))
    l10, l50, l90, load_missing = _quantiles(load, grid, None)
    no_load = load is None or load_missing == grid.count
    if no_load:
        # Never plan on 0 W base load (review m4): a flat, conservative profile - the recent
        # mean the runtime passes, else DEFAULT_BASE_LOAD_W - and no device planning.
        flat = load_fallback_w if load_fallback_w is not None else DEFAULT_BASE_LOAD_W
        flat = max(flat, MIN_BASE_LOAD_W)
        l10, l50, l90 = [flat * 0.5] * grid.count, [flat] * grid.count, [flat * 2] * grid.count
        found.append(Reason(key=rk.INPUT_NO_LOAD_FORECAST, args={"load_w": round(flat)}))
    elif load_reasons:
        found.extend(load_reasons)
    price_data = _prices(prices, grid, tz, price_history, price_forecast)
    found = price_data.reasons + found
    import_limits: tuple[float | None, ...] = ()
    export_limits: tuple[float | None, ...] = ()
    planner_grid: PlannerGrid | None = None
    if grid_limits is not None:
        resolved = build_grid(
            grid_limits, now=now, grid=grid, tz=tz, export_price=price_data.export_price
        )
        import_limits, export_limits = resolved.import_limits_w, resolved.export_limits_w
        planner_grid = resolved.grid
        import_limit_w, export_limit_w = import_limits[0], export_limits[0]
        found.extend(resolved.reasons)
    planner_battery = _battery(battery, soc_pct, site_battery)
    if battery.model is not None and planner_battery is None:
        found.append(Reason(key=rk.INPUT_NO_BATTERY_SOC))
    policy = effective_grid_charge_policy(goals, battery)
    allowance = grid_charge_allowance(
        starts,
        price_data.known if price_data.mode is PriceMode.MARKET else [None] * grid.count,
        load_w=l50,
        battery=planner_battery,
        policy=policy,
        tz=tz,
        import_limit_w=import_limit_w,
    )
    if import_limits or planner_grid is not None:
        for t in range(grid.count):
            limit = import_limits[t] if import_limits else import_limit_w
            if limit is not None:
                allowance[t] = min(allowance[t], max(0.0, limit - l50[t]))
            if planner_grid is not None and planner_grid.para14a_at(t) is not None:
                allowance[t] = 0.0  # §14a: no grid charging while dimmed (ADR-0018 d. 5)
    soc_goals, buffer_pct = _soc_goals(
        planner_battery,
        now=now,
        starts=starts,
        step=grid.step,
        tz=tz,
        pv=pv50,
        load=l50,
        goals=goals,
        morning_buffer=morning_buffer,
        evening_target=evening_target,
        evening_at=evening_at,
    )
    weights = weights or PlannerWeights(autarky_per_kwh=battery.autarky_weight_per_kwh)
    left_over = _storage_value(
        planner_battery,
        price_data,
        end=starts[-1] + grid.step,
        tz=tz,
        pv=pv50,
        load=l50,
        pv_outlook=pv_outlook,
        policy=policy,
        import_limit_w=import_limits[-1] if import_limits else import_limit_w,
        weights=weights,
    )
    planned: list[PlannerDevice] = []
    candidates = [] if no_load else list(devices)
    max_power: dict[str, float | None] = {}
    for device in candidates:
        override = None if device_max_w is None else device_max_w.get(device.id)
        max_power[device.id] = override if override is not None else device_max_power_w(device)
    flex_build = build_flex(candidates, flex, now=now, grid=grid, tz=tz, max_power=max_power)
    found.extend(flex_build.reasons)
    evs, thermals = flex_build.evs, flex_build.thermals
    if planner_grid is not None:
        evs, thermals = cap_para14a_floors(evs, thermals, planner_grid)
    for device in candidates:
        if device.id in flex_build.claimed:
            continue
        max_w = max_power[device.id]
        if max_w is None or max_w <= 0:
            found.append(Reason(key=rk.INPUT_DEVICE_POWER_UNKNOWN, args={"device": device.id}))
            continue
        allowed = tuple(window_allows(device.windows, s.astimezone(tz)) for s in starts)
        planned.append(
            PlannerDevice(
                device_id=device.id,
                max_w=max_w,
                allowed=allowed,
                value_per_kwh=device.planner_value_per_kwh,
                min_w=_device_min_w(device),
                priority=device.priority,
            )
        )
    assumptions: dict[str, ScalarArg] = {
        "price_mode": price_data.mode.value,
        "horizon_slots": grid.count,
        "prices_filled_slots": price_data.filled,
        "pv_missing_slots": pv_missing,
        "load_missing_slots": load_missing,
        "devices": len(planned),
        "flex_loads": len(evs) + len(flex_build.jobs) + len(thermals),
        "risk": battery.risk.value,
        "strategy": battery.strategy.value,
    }
    if prices is not None:
        assumptions["price_source"] = prices.source_id
    return PlannerInputs(
        now=now,
        starts=starts,
        step=grid.step,
        tz=tz,
        import_price=tuple(price_data.import_price),
        export_price=tuple(price_data.export_price),
        import_known=tuple(price_data.known),
        price_mode=price_data.mode,
        pv_p10=tuple(pv10),
        pv_p50=tuple(pv50),
        pv_p90=tuple(pv90),
        load_p10=tuple(l10),
        load_p50=tuple(l50),
        load_p90=tuple(l90),
        battery=planner_battery,
        grid_charge_w=tuple(allowance),
        grid_charge_policy=policy,
        goals=tuple(soc_goals),
        morning_buffer_pct=buffer_pct,
        estimate_discount=price_data.estimate_discount,
        export_discouraged=tuple(
            e <= 0 and (e < 0 or (k is not None and k < 0))
            for e, k in zip(price_data.export_price, price_data.known, strict=True)
        ),
        import_limit_w=import_limit_w,
        export_limit_w=export_limit_w,
        devices=tuple(planned),
        previous=previous,
        weights=weights,
        storage_value=left_over,
        reasons=tuple(found),
        assumptions=assumptions,
        evs=evs,
        jobs=flex_build.jobs,
        thermals=thermals,
        grid=planner_grid,
        import_limits_w=import_limits,
        export_limits_w=export_limits,
    )


__all__ = [
    "DEFAULT_BASE_LOAD_W",
    "DEFAULT_BUDGET_S",
    "DEFAULT_MIP_GAP",
    "DEVICE_VALUE_MARGIN",
    "FLAT_IMPORT_PRICE",
    "PLANNER_HORIZON",
    "GoalKind",
    "PlannerBattery",
    "PlannerDevice",
    "PlannerInputs",
    "PlannerWeights",
    "PriceMode",
    "SocGoal",
    "TargetLike",
    "buffer_goal",
    "build_inputs",
    "device_max_power_w",
    "grid_charge_allowance",
    "self_consumption_wh",
    "window_allows",
]

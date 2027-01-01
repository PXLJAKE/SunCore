# SPDX-License-Identifier: Apache-2.0
"""What the plan assumes beyond the published prices and beyond its horizon (ADR-0023).

**Price estimate** (:class:`PriceEstimate`). Day-ahead prices end tomorrow at midnight at the
latest. A slot without a published price takes the configured price forecast where it reaches
(ADR-0028), else the median price of the same local quarter hour
over the last days (:data:`HISTORY_DAYS`, from the price history) and the published prices, once
at least :data:`MIN_PROFILE_DAYS` days are known; before that the median of the published prices.
A tariff whose published prices do not vary is assumed to stay as it is, whatever the history
says (a new fixed contract). Estimates only decide what stored energy is worth later, and
count :data:`ESTIMATE_DISCOUNT` less for that; grid charging is never planned *in* an estimated
slot.

**Value of the stored energy** (:func:`storage_value`). A plan of 48 h must not empty the battery
just because it ends, nor keep energy that the sun replaces the next morning. A backward dynamic
program over the :data:`TAIL_HOURS` hours after the horizon (hourly, the battery's own limits,
losses, wear and, if the policy allows it, grid charging on the estimated prices) gives the
money the energy left at the end of the plan still saves, as segments of falling value: the first
kWh replaces the dearest import, the last one perhaps only an export. PV beyond the horizon comes
from the forecast sources as far as they reach, else the last forecast day is repeated; the base
load repeats the last planned day.
"""

from __future__ import annotations

import statistics
from collections import defaultdict
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta, tzinfo
from typing import Final

import numpy as np
import numpy.typing as npt

from suncore.core.battery import BatteryModel
from suncore.core.series import PriceSeries
from suncore.core.tariff import PriceForecast

FloatArray = npt.NDArray[np.float64]

HISTORY_DAYS: Final = 7
MIN_PROFILE_DAYS: Final = 3
TAIL_HOURS: Final = 72
LEVELS: Final = 49
SEGMENTS: Final = 8
LATER_DISCOUNT_PER_KWH: Final = 0.005
"""A saving after the horizon is only expected, one within it is planned: energy is kept beyond
the plan's end only for a gain above this. It also keeps a fixed price free of holding."""
ESTIMATE_DISCOUNT: Final = 0.1
"""Share by which stored energy is worth less against an estimated price than against a published
one: the battery waits for a guess only if the gain is clear. Chosen by replaying December 2026 on
the maintainer's data (docs/STATUS.md): 10 % was best in both periods."""
KW: Final = 1000.0
SHARES: Final = (0.25, 0.5, 0.75, 1.0)
QUARTER_S: Final = 900


def _quarter(at: datetime, tz: tzinfo) -> tuple[date, int]:
    local = at.astimezone(tz)
    return local.date(), (local.hour * 60 + local.minute) // 15


@dataclass(frozen=True, slots=True)
class PriceEstimate:
    """The import price assumed where none is published."""

    default: float
    by_quarter: dict[int, float]
    """Local quarter hour of the day (0..95) -> price; empty = always ``default``."""
    tz: tzinfo
    forecast: PriceForecast | None = None
    """Expected end prices; they go before the profile where they reach (ADR-0028)."""

    def at(self, moment: datetime) -> float:
        expected = None if self.forecast is None else self.forecast.at(moment)
        if expected is not None:
            return expected
        return self.by_quarter.get(_quarter(moment, self.tz)[1], self.default)


def price_estimate(
    starts: Sequence[datetime],
    known: Sequence[float | None],
    history: Sequence[PriceSeries],
    tz: tzinfo,
    forecast: PriceForecast | None = None,
) -> PriceEstimate:
    """The estimate of the module doc; ``known`` needs at least one price."""
    published = [v for v in known if v is not None]
    default = statistics.median(published)
    if len({round(v, 6) for v in published}) == 1:
        return PriceEstimate(default, {}, tz)
    days: dict[int, dict[date, float]] = defaultdict(dict)
    since = starts[0] - timedelta(days=HISTORY_DAYS)
    for segment in history:
        if segment.price_includes != "all_in":
            continue
        quarters = max(1, int(segment.step.total_seconds()) // QUARTER_S)
        for i, value in enumerate(segment.import_price.values):
            begin = segment.import_price.slot_start(i)
            if value is None or not since <= begin < starts[0]:
                continue
            for q in range(quarters):
                day, quarter = _quarter(begin + timedelta(seconds=q * QUARTER_S), tz)
                days[quarter][day] = value
    for begin, value in zip(starts, known, strict=True):
        if value is not None:
            day, quarter = _quarter(begin, tz)
            days[quarter][day] = value
    profile = {
        quarter: statistics.median(by_day.values())
        for quarter, by_day in days.items()
        if len(by_day) >= MIN_PROFILE_DAYS
    }
    return PriceEstimate(default, profile, tz, forecast)


@dataclass(frozen=True, slots=True)
class TailHour:
    """One hour after the plan's horizon (mean powers in W, prices per kWh)."""

    pv_w: float
    load_w: float
    import_price: float
    export_price: float
    grid_charge_w: float
    """Most grid charging the policy would allow here (0 = none)."""


def tail_hours(
    end: datetime,
    *,
    pv_w: Sequence[float],
    load_w: Sequence[float],
    export_price: Sequence[float],
    price_at: Callable[[datetime], float],
    grid_charge_at: Callable[[datetime, float, float], float],
    pv_outlook: Callable[[datetime], float | None] | None = None,
) -> list[TailHour]:
    """The hours after ``end``; the series are the plan's 15-minute values (its last 96 repeat).

    ``grid_charge_at(start, price, load_w)`` is the policy's allowance in W.
    """
    day = min(96, len(pv_w))
    first = len(pv_w) - day
    out: list[TailHour] = []
    for hour in range(TAIL_HOURS):
        pv = load = imp = exp = 0.0
        begin = end + timedelta(hours=hour)
        for q in range(4):
            at = begin + timedelta(minutes=15 * q)
            index = first + (hour * 4 + q) % day
            seen = None if pv_outlook is None else pv_outlook(at)
            pv += (pv_w[index] if seen is None else max(0.0, seen)) / 4
            load += load_w[index] / 4
            imp += price_at(at) / 4
            exp += export_price[index] / 4
        out.append(TailHour(pv, load, imp, exp, grid_charge_at(begin, imp, load)))
    return out


def storage_value(
    model: BatteryModel,
    hours: Sequence[TailHour],
    *,
    floor_wh: float,
    max_wh: float,
    max_charge_w: float,
    max_discharge_w: float,
    autarky_per_kwh: float,
    final_value_per_kwh: float,
    least_value_per_kwh: float = 0.0,
) -> tuple[tuple[float, float], ...]:
    """What energy left at the end of the plan is worth: ``(Wh, currency/kWh)`` segments.

    The segments cover the battery from empty to ``max_wh`` with falling values; the energy below
    ``floor_wh`` belongs to the first one (it is never planned to be used, so its value is a
    constant). ``final_value_per_kwh`` values what is left after the last tail hour;
    no segment is worth less than ``least_value_per_kwh``.
    """
    low, high = floor_wh / KW, max_wh / KW
    if high - low <= 0:
        return ()
    eta_c, eta_d = model.charge_efficiency, model.discharge_efficiency
    wear = model.degradation_cost_per_kwh / 2
    max_c, max_d = max_charge_w / KW, max_discharge_w / KW
    level: FloatArray = np.linspace(low, high, LEVELS, dtype=np.float64)
    room = (high - level) / eta_c
    stored = (level - low) * eta_d
    value: FloatArray = (level - low) * final_value_per_kwh
    for hour in reversed(hours):
        surplus = max(0.0, hour.pv_w - hour.load_w) / KW
        deficit = max(0.0, hour.load_w - hour.pv_w) / KW
        price = hour.import_price + autarky_per_kwh
        export = max(0.0, hour.export_price)
        best = value + surplus * export
        for share in SHARES:
            if deficit > 0:
                out = np.minimum(share * min(deficit, max_d), stored)
                later = np.interp(level - out / eta_d, level, value)
                best = np.maximum(best, later + out * (price - wear))
            if surplus > 0:
                into = np.minimum(share * min(surplus, max_c), room)
                later = np.interp(level + into * eta_c, level, value)
                best = np.maximum(best, later - into * wear + (surplus - into) * export)
            if hour.grid_charge_w > 0:
                into = np.minimum(share * min(hour.grid_charge_w / KW, max_c), room)
                later = np.interp(level + into * eta_c, level, value)
                paid = price + wear + model.grid_charge_margin_per_kwh
                best = np.maximum(best, later - into * paid + surplus * export)
        value = best
    edges = np.linspace(0, LEVELS - 1, SEGMENTS + 1).astype(int)
    slopes = np.diff(value[edges]) / np.diff(level[edges])
    slopes = np.minimum.accumulate(slopes) - LATER_DISCOUNT_PER_KWH
    slopes = np.maximum(max(0.0, least_value_per_kwh), slopes)
    widths = np.diff(level[edges]) * KW
    widths[0] += floor_wh
    return tuple((float(w), float(v)) for w, v in zip(widths, slopes, strict=True))


__all__ = [
    "HISTORY_DAYS",
    "PriceEstimate",
    "TailHour",
    "price_estimate",
    "storage_value",
    "tail_hours",
]

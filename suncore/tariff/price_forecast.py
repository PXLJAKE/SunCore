# SPDX-License-Identifier: Apache-2.0
"""End prices expected beyond the published ones, from an exchange price forecast (ADR-0028).

The forecast sensor (``tariff.import.forecast_entity``) carries *exchange* prices; the plan needs
what the user pays. :class:`EndPriceLearner` derives the difference from the slots where both are
published::

    end = factor * exchange + surcharge(local quarter hour)

* ``factor`` (VAT and percentage surcharges) is the weighted median of the price steps between
  neighbouring slots: a surcharge cancels out there, so a time-variable grid fee does not disturb
  it. The learner refuses to answer when the steps do not fit together (another market area,
  another product); the plan then uses its own estimate (ADR-0023).
* ``surcharge`` is the median of the last :data:`MEMORY_DAYS` days for each local quarter hour,
  and the median of all of them where a quarter hour was not seen yet.

It does not matter whether the sensor already contains VAT or a surcharge. The memory is not
stored: the prices published at the moment are enough to start again after a restart.
"""

from __future__ import annotations

import itertools
import statistics
from collections import defaultdict
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, tzinfo
from typing import Any, Final

import structlog

from suncore.core.series import (
    PLANNING_STEP,
    Grid,
    PriceSeries,
    SeriesUnit,
    TimeSeries,
    resample_prices,
)
from suncore.core.tariff import PriceForecast
from suncore.tariff.engine import EntityReader
from suncore.tariff.errors import MalformedPayloadError
from suncore.tariff.parse import (
    build_segments,
    normalise,
    parse_timestamp,
    slots_from_records,
)
from suncore.tariff.units import currency_of, divisor_to_kwh, energy_scale, normalise_price_unit
from suncore.templates.models import SeriesFields

log = structlog.get_logger(__name__)

FORECAST_HORIZON: Final = timedelta(hours=121)
"""The plan (48 h, rounded up) and the 72 h after it that value the stored energy."""
MEMORY_DAYS: Final = 3
"""Short on purpose: a new grid fee or levy (1 January) counts after two days at the latest."""
MIN_STEPS: Final = 4
MIN_STEP_PRICE: Final = 0.002
"""Exchange price steps below this (currency/kWh) say nothing about the factor."""
STEP_TOLERANCE: Final = 0.005
MIN_AGREEMENT: Final = 0.6
"""Share of the price movement that has to follow the factor within :data:`STEP_TOLERANCE`."""
FACTOR_RANGE: Final = (0.8, 1.6)

_PRICE_FIELDS: Final = (("startsAt", "total"), ("start", "price"))
"""Known point shapes of the attribute ``prices``: EPEX Predictor (``sensor.py`` of the custom
integration, github.com/b3nn0/EpexPredictor, read 2026-12-27) and SunCore's own convention
(``templates/tariff/generic.price_list.yaml``)."""


@dataclass(frozen=True, slots=True)
class ExchangeForecast:
    """What the forecast sensor says now."""

    segments: tuple[PriceSeries, ...]
    known_until: datetime | None = None
    """End of the published prices inside ``segments``; ``None`` = the source does not say."""

    def on(self, grid: Grid) -> list[float | None]:
        return list(resample_prices(list(self.segments), grid).import_price.values)


ForecastReader = Callable[[], ExchangeForecast | None]


def parse_forecast(unit: object, attributes: Any, currency: str) -> ExchangeForecast:
    """The forecast in an entity's attributes; :class:`MalformedPayloadError` if it has none."""
    text = normalise_price_unit(unit) if isinstance(unit, str) else ""
    if currency_of(text) != currency or energy_scale(text) is None:
        msg = f"unit {unit!r} is not {currency}/kWh or {currency}/MWh"
        raise MalformedPayloadError(msg)
    records = attributes.get("prices")
    if not isinstance(records, list) or not records or not isinstance(records[0], dict):
        msg = "no attribute `prices` with a list of price points"
        raise MalformedPayloadError(msg)
    for stamp, value in _PRICE_FIELDS:
        if stamp in records[0] and value in records[0]:
            fields = SeriesFields(timestamp_field=stamp, value_field=value, value_unit=text)
            break
    else:
        msg = f"unknown fields of a price point: {sorted(map(str, records[0]))}"
        raise MalformedPayloadError(msg)
    slots, bad = slots_from_records(records, fields)
    ordered, _ = normalise(slots, unreadable=bad)
    series = build_segments(ordered, divisor=divisor_to_kwh(text), resolution=None)
    known = attributes.get("knownUntil")
    return ExchangeForecast(
        segments=tuple(
            PriceSeries(source_id="price_forecast", price_includes="spot_only", import_price=s)
            for s in series
        ),
        known_until=None if known is None else parse_timestamp(known),
    )


def entity_forecast(entity_id: str, read: EntityReader, currency: str) -> ForecastReader:
    """Reads the sensor from the entity cache; a problem is logged once and reads as ``None``."""
    last_problem: str | None = None

    def forecast() -> ExchangeForecast | None:
        nonlocal last_problem
        found = None
        problem: str | None = None
        reading = read(entity_id)
        if reading is None:
            problem = "unavailable"
        else:
            try:
                found = parse_forecast(
                    reading.attributes.get("unit_of_measurement"), reading.attributes, currency
                )
            except (MalformedPayloadError, ValueError) as exc:
                problem = str(exc)
        if problem is not None and problem != last_problem:
            log.warning("tariff.price_forecast_unusable", entity_id=entity_id, problem=problem)
        last_problem = problem
        return found

    return forecast


def _weighted_median(pairs: Sequence[tuple[float, float]]) -> float:
    ordered = sorted(pairs)
    half = sum(w for _, w in ordered) / 2
    total = 0.0
    for value, weight in ordered:
        total += weight
        if total >= half:
            return value
    return ordered[-1][0]


class EndPriceLearner:
    """Learns ``end = factor * exchange + surcharge`` from published prices (module doc)."""

    def __init__(self, tz: tzinfo) -> None:
        self._tz = tz
        self._step = PLANNING_STEP
        self._seen: dict[datetime, tuple[float, float]] = {}
        """Slot start -> (exchange price, end price), both published."""

    def forecast(
        self, source: ExchangeForecast | None, published: PriceSeries, *, step: timedelta
    ) -> PriceForecast:
        """The expected end prices from ``published.start`` on; ``series=None`` = none usable.

        ``published`` are the end prices on the planning grid, ``step`` is the resolution the
        tariff is billed in: for hourly prices the exchange prices are averaged per hour first.
        """
        if source is None or not source.segments or published.price_includes != "all_in":
            return PriceForecast()
        start = published.start
        if step != self._step:
            self._seen.clear()
            self._step = step
        grid = Grid(start=start, step=PLANNING_STEP, count=FORECAST_HORIZON // PLANNING_STEP)
        exchange = self._billed(source.on(grid), grid)
        ends = published.import_price.values
        for i, (spot, end) in enumerate(zip(exchange, ends, strict=False)):
            at = grid.start + grid.step * i
            published_spot = source.known_until is None or at < source.known_until
            if spot is not None and end is not None and published_spot:
                self._seen[at] = (spot, end)
        oldest = start - timedelta(days=MEMORY_DAYS)
        self._seen = {at: pair for at, pair in self._seen.items() if at >= oldest}
        factor = self._factor()
        if factor is None:
            return PriceForecast()
        by_quarter: dict[int, list[float]] = defaultdict(list)
        for at, (spot, end) in self._seen.items():
            by_quarter[self._quarter(at)].append(end - factor * spot)
        surcharge = statistics.median(v for values in by_quarter.values() for v in values)
        profile = {q: statistics.median(values) for q, values in by_quarter.items()}
        values = tuple(
            None
            if spot is None
            else factor * spot + profile.get(self._quarter(grid.start + grid.step * i), surcharge)
            for i, spot in enumerate(exchange)
        )
        series = TimeSeries(start=grid.start, step=grid.step, values=values, unit=SeriesUnit.PRICE)
        return PriceForecast(series=series, factor=factor, surcharge=surcharge)

    def _quarter(self, at: datetime) -> int:
        local = at.astimezone(self._tz)
        return (local.hour * 60 + local.minute) // 15

    def _billed(self, values: list[float | None], grid: Grid) -> list[float | None]:
        """Quarter-hour exchange prices averaged over the tariff's billing step."""
        if self._step <= PLANNING_STEP:
            return values
        length = self._step.total_seconds()
        groups: dict[int, list[float]] = defaultdict(list)
        keys = [int((grid.start + grid.step * i).timestamp() // length) for i in range(grid.count)]
        for key, value in zip(keys, values, strict=True):
            if value is not None:
                groups[key].append(value)
        whole = self._step // PLANNING_STEP
        return [
            statistics.fmean(groups[key]) if len(groups[key]) == whole else value
            for key, value in zip(keys, values, strict=True)
        ]

    def _factor(self) -> float | None:
        steps: list[tuple[float, float]] = []
        for before, after in itertools.pairwise(sorted(self._seen)):
            if after - before != PLANNING_STEP:
                continue
            spot = self._seen[after][0] - self._seen[before][0]
            if abs(spot) >= MIN_STEP_PRICE:
                steps.append((spot, self._seen[after][1] - self._seen[before][1]))
        if len(steps) < MIN_STEPS:
            return None
        factor = _weighted_median([(end / spot, abs(spot)) for spot, end in steps])
        movement = sum(abs(spot) for spot, _ in steps)
        agrees = sum(abs(spot) for spot, end in steps if abs(end - factor * spot) <= STEP_TOLERANCE)
        low, high = FACTOR_RANGE
        if not low <= factor <= high or agrees < MIN_AGREEMENT * movement:
            return None
        return factor


__all__ = [
    "EndPriceLearner",
    "ExchangeForecast",
    "ForecastReader",
    "entity_forecast",
    "parse_forecast",
]

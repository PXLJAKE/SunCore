# SPDX-License-Identifier: Apache-2.0
"""The exchange price forecast (ADR-0028): reading the sensor, learning the end price."""

from __future__ import annotations

import random
from datetime import datetime, timedelta
from typing import Any

import pytest

from suncore.core.series import PriceSeries, SeriesUnit, TimeSeries
from suncore.tariff import EntityReading
from suncore.tariff.errors import MalformedPayloadError
from suncore.tariff.price_forecast import (
    EndPriceLearner,
    ExchangeForecast,
    entity_forecast,
    parse_forecast,
)
from tests.tariff.helpers import BERLIN, reader_of

NOW = datetime(2026, 12, 23, 14, 0, tzinfo=BERLIN)
Q = timedelta(minutes=15)
HOUR = timedelta(hours=1)
KNOWN = 4 * 34
"""Published until tomorrow at midnight."""


def exchange(count: int, seed: int = 1) -> list[float]:
    """Quarter-hour exchange prices between -2 and 25 ct."""
    rng = random.Random(seed)
    return [round(rng.uniform(-0.02, 0.25), 5) for _ in range(count)]


def attributes(values: list[float], *, known: int = KNOWN, start: datetime = NOW) -> dict[str, Any]:
    """The attributes of EPEX Predictor's "Price prediction" (``sensor.py``, read 2027-01-01)."""
    return {
        "unit_of_measurement": "EUR/kWh",
        "prices": [
            {"startsAt": (start + Q * i).isoformat(), "total": v} for i, v in enumerate(values)
        ],
        "knownUntil": (start + Q * known).isoformat(),
    }


def published(ends: list[float], *, start: datetime = NOW) -> PriceSeries:
    padded: list[float | None] = [*ends, *[None] * (192 - len(ends))]
    return PriceSeries(
        source_id="t",
        price_includes="all_in",
        import_price=TimeSeries(start=start, step=Q, values=tuple(padded), unit=SeriesUnit.PRICE),
    )


def read(values: list[float], **kw: Any) -> ExchangeForecast:
    return parse_forecast("EUR/kWh", attributes(values, **kw), "EUR")


def test_the_sensor_of_epex_predictor_is_read() -> None:
    values = exchange(480)
    found = read(values)
    assert found.known_until == NOW + Q * KNOWN
    assert sum(len(s.import_price.values) for s in found.segments) == 480
    assert found.segments[0].price_includes == "spot_only"
    assert found.segments[0].import_price.values[3] == pytest.approx(values[3])


@pytest.mark.parametrize(
    ("unit", "attrs"),
    [
        ("EUR/kWh", {}),
        ("EUR/kWh", {"prices": []}),
        ("EUR/kWh", {"prices": [{"when": "x", "value": 1}]}),
        ("SEK/kWh", attributes([0.1] * 8)),
        (None, attributes([0.1] * 8)),
    ],
)
def test_an_unknown_shape_or_currency_is_refused(unit: str | None, attrs: dict[str, Any]) -> None:
    with pytest.raises(MalformedPayloadError):
        parse_forecast(unit, attrs, "EUR")


def test_an_unavailable_sensor_reads_as_nothing() -> None:
    entity = "sensor.forecast"
    assert entity_forecast(entity, reader_of({entity: None}), "EUR")() is None
    bad = EntityReading("0.1", {"unit_of_measurement": "EUR/kWh"})
    assert entity_forecast(entity, reader_of({entity: bad}), "EUR")() is None
    good = EntityReading("0.1", attributes(exchange(8)))
    assert entity_forecast(entity, reader_of({entity: good}), "EUR")() is not None


def test_vat_and_surcharge_are_learned_from_published_prices() -> None:
    spot = exchange(480)
    ends = [1.19 * v + 0.1833 for v in spot[:KNOWN]]
    got = EndPriceLearner(BERLIN).forecast(read(spot), published(ends), step=Q)
    assert got.factor == pytest.approx(1.19, abs=0.001)
    assert got.surcharge == pytest.approx(0.1833, abs=0.001)
    later = 300
    assert got.at(NOW + Q * later) == pytest.approx(1.19 * spot[later] + 0.1833, abs=0.002)
    assert got.at(NOW + Q * 480) is None  # the sensor does not reach further


def test_a_surcharge_already_set_in_the_integration_does_not_matter() -> None:
    spot = exchange(480)
    ends = [1.19 * v + 0.18 for v in spot[:KNOWN]]
    inclusive = [1.19 * v + 0.18 for v in spot]
    got = EndPriceLearner(BERLIN).forecast(read(inclusive), published(ends), step=Q)
    assert got.factor == pytest.approx(1.0, abs=0.001)
    assert got.surcharge == pytest.approx(0.0, abs=0.001)


def test_a_grid_fee_by_time_of_day_is_learned_per_quarter_hour() -> None:
    spot = exchange(480)

    def fee(i: int) -> float:
        return 0.25 if 17 <= (NOW + Q * i).hour < 21 else 0.15

    ends = [1.19 * v + fee(i) for i, v in enumerate(spot[:KNOWN])]
    got = EndPriceLearner(BERLIN).forecast(read(spot), published(ends), step=Q)
    for i in (4 * 52, 4 * 63):  # two days on at 18:00, and early in the morning
        assert got.at(NOW + Q * i) == pytest.approx(1.19 * spot[i] + fee(i), abs=0.002)


def test_hourly_tariffs_get_the_mean_of_the_hour() -> None:
    spot = exchange(480)
    hourly = [sum(spot[i - i % 4 : i - i % 4 + 4]) / 4 for i in range(480)]
    ends = [1.19 * v + 0.18 for v in hourly[:KNOWN]]
    got = EndPriceLearner(BERLIN).forecast(read(spot), published(ends), step=HOUR)
    assert got.factor == pytest.approx(1.19, abs=0.001)
    assert got.at(NOW + Q * 301) == pytest.approx(1.19 * hourly[301] + 0.18, abs=0.002)


def test_prices_of_another_market_are_refused() -> None:
    other = [1.19 * v + 0.18 for v in exchange(KNOWN, seed=2)]
    got = EndPriceLearner(BERLIN).forecast(read(exchange(480)), published(other), step=Q)
    assert got.series is None


def test_predicted_slots_never_teach_the_surcharge() -> None:
    """Beyond ``knownUntil`` the sensor guesses; comparing a guess with a real price misleads."""
    spot = exchange(480)
    ends = [1.19 * v + 0.18 for v in spot[:KNOWN]]
    guessed = [*spot[:40], *(v + 0.1 for v in spot[40:])]
    got = EndPriceLearner(BERLIN).forecast(read(guessed, known=40), published(ends), step=Q)
    assert got.surcharge == pytest.approx(0.18, abs=0.001)


def test_what_was_learned_survives_the_hours_before_new_prices() -> None:
    learner = EndPriceLearner(BERLIN)
    spot = exchange(480)
    ends = [1.19 * v + 0.18 for v in spot[:KNOWN]]
    learner.forecast(read(spot), published(ends), step=Q)
    late = NOW + Q * (KNOWN - 2)
    rest = spot[KNOWN - 2 :]
    got = learner.forecast(
        read(rest, start=late, known=2), published(ends[-2:], start=late), step=Q
    )
    assert got.factor == pytest.approx(1.19, abs=0.001)
    # Without that memory two published slots are not enough to learn from.
    fresh = EndPriceLearner(BERLIN).forecast(
        read(rest, start=late, known=2), published(ends[-2:], start=late), step=Q
    )
    assert fresh.series is None


def test_nothing_to_read_or_bare_spot_prices_give_no_forecast() -> None:
    spot = exchange(480)
    ends = [1.19 * v + 0.18 for v in spot[:KNOWN]]
    assert EndPriceLearner(BERLIN).forecast(None, published(ends), step=Q).series is None
    bare = published(ends).model_copy(update={"price_includes": "spot_only"})
    assert EndPriceLearner(BERLIN).forecast(read(spot), bare, step=Q).series is None

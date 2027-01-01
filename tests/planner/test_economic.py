# SPDX-License-Identifier: Apache-2.0
"""Grid charging and holding by price (ADR-0023): when it pays, how much, and across days."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import datetime, timedelta

import pytest

from suncore.core.battery import BatteryModel, BatteryStrategy, GridChargePolicy
from suncore.core.config import BatteryTarget, GoalsConfig, effective_grid_charge_policy
from suncore.core.series import PriceSeries, SeriesUnit, TimeSeries
from suncore.core.tariff import PriceForecast
from suncore.planner import reasons as rk
from suncore.planner.blocks import charge_blocks
from suncore.planner.inputs import PlannerInputs, build_inputs
from suncore.planner.model import violations
from suncore.planner.outlook import ESTIMATE_DISCOUNT, TailHour, price_estimate, storage_value
from suncore.planner.run import PlannerRun, run
from suncore.sim.planner_scenarios import (
    TZ,
    WINTER,
    Situation,
    battery_settings,
    forecasts,
    prices,
    situation_inputs,
)

AUTO = GridChargePolicy(enabled=True, economic=True)
EPS = 1.0


def _hour(at: datetime) -> float:
    local = at.astimezone(TZ)
    return local.hour + local.minute / 60


def cheap_night(at: datetime) -> float:
    """Like 2026-12-24 at the maintainer's: 19 ct at night, 29 ct by day, 35 ct in the evening,
    with the cent-level jitter of quarter-hour prices."""
    hour = _hour(at)
    jitter = 0.004 if at.minute in (15, 45) else 0.0
    if hour < 7:
        return 0.19 + jitter
    return (0.35 if 16 <= hour < 23 else 0.29) + jitter


def winter(price: Callable[[datetime], float | None], **changes: object) -> Situation:
    base = Situation(
        now=datetime(WINTER.year, WINTER.month, WINTER.day, 20, tzinfo=TZ),
        summer=False,
        day_factors=(0.1, 0.1, 0.1),
        load_base_w=600.0,
        capacity_wh=20_000.0,
        max_power_w=8_000.0,
        soc_pct=20.0,
        import_price=price,
        grid_charge=AUTO,
    )
    return replace(base, **changes)  # type: ignore[arg-type]


def _charged_wh(inputs: PlannerInputs, result: PlannerRun) -> float:
    return sum(w * h for w, h in zip(result.schedule.grid_charge_w, inputs.hours, strict=True))


def test_the_automatic_mode_charges_the_cheap_night_and_uses_it_when_dear() -> None:
    inputs = situation_inputs(winter(cheap_night))
    result = run(inputs)
    charged = [t for t, w in enumerate(result.schedule.grid_charge_w) if w > EPS]
    assert charged
    assert all(inputs.import_price[t] < 0.2 for t in charged)
    evening = [
        t
        for t in range(inputs.n)
        if inputs.import_price[t] >= 0.35 and inputs.starts[t] > inputs.starts[charged[0]]
    ]
    served = sum(result.schedule.battery_load_w[t] for t in evening)
    assert served >= 0.99 * sum(inputs.load_p50[t] - inputs.pv_p50[t] for t in evening)
    assert violations(inputs, result.schedule) == []


def test_a_spread_that_only_covers_the_losses_is_no_reason_to_charge() -> None:
    # 0.19 / 0.9025 + wear and margin needs more than 0.288 later.
    inputs = situation_inputs(winter(lambda at: 0.19 if _hour(at) < 7 else 0.28))
    assert not any(run(inputs).schedule.grid_charge_w)


def test_only_as_much_as_the_paying_hours_need() -> None:
    """One dear hour pays; the rest of the day does not, so the battery is not filled."""

    def price(at: datetime) -> float:
        hour = _hour(at)
        return 0.19 if hour < 7 else 0.45 if 18 <= hour < 19 else 0.22

    # At the reserve at midnight, so everything used in the dear hours has to be bought.
    midnight = datetime(WINTER.year, WINTER.month, WINTER.day, 0, tzinfo=TZ)
    inputs = situation_inputs(winter(price, soc_pct=15.0, now=midnight))
    result = run(inputs)
    dear = [t for t in range(inputs.n) if inputs.import_price[t] > 0.4]
    need = sum((inputs.load_p50[t] - inputs.pv_p50[t]) * inputs.hours[t] for t in dear)
    assert need > 0
    assert need / 0.95**2 * 0.95 <= _charged_wh(inputs, result) <= need / 0.95**2 * 1.8


@pytest.mark.parametrize("level", [0.19, 0.3441])
def test_a_fixed_price_never_charges_in_automatic_mode(level: float) -> None:
    inputs = situation_inputs(winter(lambda _at: level))
    assert not any(inputs.grid_charge_w)
    result = run(inputs)
    assert not any(result.schedule.grid_charge_w)
    # Nor does it hold anything back: every hour costs the same (trial, 2027-01-01).
    full = run(situation_inputs(winter(lambda _at: level, soc_pct=80.0)))
    assert not any(i.battery.discharge_lock for i in full.plan.intervals)


def test_no_discharge_at_the_price_the_energy_was_bought_for() -> None:
    """The maintainer's case: a cheap day after the cheap night, the dear hours the day after."""
    start = datetime(WINTER.year, WINTER.month, WINTER.day, tzinfo=TZ) + timedelta(days=1)

    def price(at: datetime) -> float:
        return 0.40 if at >= start + timedelta(hours=30) else 0.20

    inputs = situation_inputs(winter(price, soc_pct=50.0, grid_charge=GridChargePolicy()))
    result = run(inputs)
    cheap = [t for t in range(inputs.n) if inputs.import_price[t] < 0.3]
    need = sum(inputs.load_p50[t] * inputs.hours[t] for t in range(inputs.n) if t not in cheap)
    assert need > 0
    assert sum(result.schedule.battery_load_w[t] for t in cheap) == pytest.approx(0.0, abs=EPS)
    locks = [t for t in cheap if result.plan.intervals[t].battery.discharge_lock]
    assert len(locks) == len(cheap)
    assert all(
        rk.HOLD_FOR_PRICE in {r.key for r in result.plan.intervals[t].reasons} for t in locks
    )


def test_the_evening_target_neither_buys_nor_holds() -> None:
    # 17:00 is the dearest hour: a poor next day must not lock the battery through it.
    now = datetime(WINTER.year, WINTER.month, WINTER.day, 16, tzinfo=TZ)
    s = winter(cheap_night, now=now, soc_pct=60.0, grid_charge=GridChargePolicy())
    inputs = situation_inputs(s)
    evening = next(g for g in inputs.goals if g.kind == "evening_target")
    assert evening.orders_only
    assert evening.soc_pct <= 60.0
    result = run(inputs)
    assert not result.plan.intervals[0].battery.discharge_lock
    flat = situation_inputs(replace(s, import_price=lambda _at: 0.3))
    assert next(g for g in flat.goals if g.kind == "evening_target").orders_only
    # Who asked for a full battery still gets it held, on any tariff.
    full = situation_inputs(
        replace(s, import_price=lambda _at: 0.3, strategy=BatteryStrategy.PREFER_FULL)
    )
    assert not next(g for g in full.goals if g.kind == "evening_target").orders_only


def test_the_users_own_target_and_prefer_full_still_bind() -> None:
    s = winter(cheap_night, soc_pct=20.0)
    own = situation_inputs(
        replace(s, goals=GoalsConfig(battery_target=BatteryTarget(soc_pct=90, time="06:00")))
    )
    result = run(own)
    slot = own.slot_of(next(g.at for g in own.goals if g.kind == "user_target"))
    assert slot is not None
    assert result.schedule.soc_wh[slot] >= 0.9 * 20_000 - 50
    full = situation_inputs(replace(s, strategy=BatteryStrategy.PREFER_FULL))
    assert not any(g.orders_only for g in full.goals)


def test_charging_comes_in_one_block_with_its_target() -> None:
    inputs = situation_inputs(winter(cheap_night))
    result = run(inputs)
    first_night = [b for b in charge_blocks(result.schedule) if b[1] < 60]
    assert len(first_night) == 1
    begin, end = first_night[0]
    bands = [result.plan.intervals[t].battery for t in range(begin, end + 1)]
    targets = {b.grid_charge_target_soc_pct for b in bands}
    assert len(targets) == 1
    assert targets.pop() == pytest.approx(result.schedule.soc_wh[end] / 200, abs=0.1)
    outside = result.plan.intervals[end + 1].battery
    assert outside.grid_charge_max_w is None
    assert outside.grid_charge_target_soc_pct is None


def test_the_charging_power_setting_caps_the_plan() -> None:
    capped = AUTO.model_copy(update={"max_power_w": 2_000.0})
    inputs = situation_inputs(winter(cheap_night, grid_charge=capped))
    result = run(inputs)
    assert max(inputs.grid_charge_w) == pytest.approx(2_000)
    assert max(result.schedule.grid_charge_w) == pytest.approx(2_000, abs=EPS)


def test_the_migrated_night_window_does_not_narrow_the_automatic_mode() -> None:
    goals = GoalsConfig.model_validate(
        {"grid_charge_schedule": {"windows": [{"days": [0], "start": "22:00", "end": "06:00"}]}}
    )
    settings = battery_settings(winter(cheap_night))
    assert effective_grid_charge_policy(goals, settings).schedule is None


def _history(days: int, value: Callable[[int], float], now: datetime) -> list[PriceSeries]:
    start = now - timedelta(days=days)
    return [
        PriceSeries(
            source_id="t",
            price_includes="all_in",
            import_price=TimeSeries(
                start=start,
                step=timedelta(hours=1),
                values=tuple(
                    value((start + timedelta(hours=h)).astimezone(TZ).hour)
                    for h in range(24 * days)
                ),
                unit=SeriesUnit.PRICE,
            ),
        )
    ]


def test_unpublished_prices_follow_the_last_days() -> None:
    now = datetime(2026, 12, 23, 11, tzinfo=TZ)
    starts = [now + timedelta(minutes=15 * i) for i in range(96)]
    known: list[float | None] = [0.3 + i / 1000 for i in range(20)] + [None] * 76
    history = _history(6, lambda h: 0.2 if h < 6 else 0.4, now)
    estimate = price_estimate(starts, known, history, TZ)
    night = datetime(2026, 12, 25, 3, tzinfo=TZ)
    assert estimate.at(night) == pytest.approx(0.2)
    assert estimate.at(night + timedelta(hours=15)) == pytest.approx(0.4)
    # Too little history: the median of the published prices, as before.
    short = price_estimate(starts, known, _history(2, lambda _h: 0.9, now), TZ)
    assert short.at(night) == short.default == pytest.approx(0.3095)
    # A new fixed contract: the old dynamic days say nothing about it.
    fixed = price_estimate(starts, [0.3441] * 96, history, TZ)
    assert fixed.at(night) == pytest.approx(0.3441)


def _inputs(s: Situation, known_h: int, **extra: object) -> PlannerInputs:
    starts, pv, load = forecasts(s)
    limit = s.now + timedelta(hours=known_h)
    imports = [s.import_price(at) if at < limit else None for at in starts]
    return build_inputs(
        s.now,
        tz=TZ,
        load=load,
        pv=pv,
        prices=prices(starts, imports, [0.08] * len(starts)),
        battery=battery_settings(s),
        soc_pct=s.soc_pct,
        **extra,  # type: ignore[arg-type]
    )


def test_energy_is_held_for_dear_hours_that_are_not_published_yet() -> None:
    s = winter(lambda at: 0.21 if at.minute else 0.20, soc_pct=40.0, grid_charge=GridChargePolicy())
    history = _history(6, lambda h: 0.45 if 16 <= h < 21 else 0.2, s.now)
    inputs = _inputs(s, 24, price_history=history)
    result = run(inputs)
    first = result.plan.intervals[0]
    assert first.battery is not None
    assert first.battery.discharge_lock
    assert rk.HOLD_FOR_EXPECTED_PRICE in {r.key for r in first.reasons}
    # Never bought on an estimate.
    auto = _inputs(replace(s, grid_charge=AUTO), 24, price_history=history)
    assert not any(auto.grid_charge_w[96:])


@pytest.mark.parametrize(("expected", "held"), [(0.31, False), (0.36, True)])
def test_the_battery_waits_for_an_estimated_price_only_if_the_gain_is_clear(
    expected: float, held: bool
) -> None:
    """3 % more on a guess is no reason to import now, 20 % more is."""
    s = winter(
        lambda at: 0.301 if at.minute else 0.30, soc_pct=25.0, grid_charge=GridChargePolicy()
    )
    inputs = _inputs(s, 24, price_history=_history(6, lambda _h: expected, s.now))
    assert inputs.guess_cost_at(0) == 0.0
    last = len(inputs.starts) - 1
    assert inputs.guess_cost_at(last) == pytest.approx(expected * ESTIMATE_DISCOUNT)
    schedule = run(inputs).schedule
    early = sum(w * h for w, h in zip(schedule.battery_load_w[:96], inputs.hours[:96], strict=True))
    assert (early < EPS) is held


def test_a_fixed_price_is_never_discounted() -> None:
    inputs = _inputs(winter(lambda _at: 0.3441), 24)
    assert {inputs.guess_cost_at(t) for t in range(len(inputs.starts))} == {0.0}


def _forecast(s: Situation, price: Callable[[datetime], float]) -> PriceForecast:
    step = timedelta(minutes=15)
    values = tuple(price(s.now + step * i) for i in range(4 * 120))
    series = TimeSeries(start=s.now, step=step, values=values, unit=SeriesUnit.PRICE)
    return PriceForecast(series=series, factor=1.19, surcharge=0.18)


def test_a_price_forecast_goes_before_the_last_days_and_never_before_a_published_price() -> None:
    s = winter(lambda at: 0.21 if at.minute else 0.20, soc_pct=40.0, grid_charge=AUTO)
    history = _history(6, lambda _h: 0.2, s.now)
    forecast = _forecast(s, lambda at: 0.5 if 16 <= at.hour < 21 else 0.1)
    inputs = _inputs(s, 24, price_history=history, price_forecast=forecast)
    plain = _inputs(s, 24, price_history=history)
    assert inputs.import_price[:96] == plain.import_price[:96]
    assert set(inputs.import_price[100:180]) == {0.1, 0.5}
    assert rk.INPUT_PRICES_FORECAST in {r.key for r in inputs.reasons}
    assert rk.INPUT_PRICES_PARTIAL not in {r.key for r in inputs.reasons}
    # 0.10 is the cheapest price in sight, but only expected: nothing is bought on it.
    assert not any(inputs.grid_charge_w[96:])
    first = run(inputs).plan.intervals[0]
    assert first.battery is not None
    assert first.battery.discharge_lock
    assert rk.HOLD_FOR_EXPECTED_PRICE in {r.key for r in first.reasons}
    without = run(plain).plan.intervals[0]
    assert rk.HOLD_FOR_EXPECTED_PRICE not in {r.key for r in without.reasons}


def test_an_unusable_forecast_is_named_and_the_last_days_are_used() -> None:
    s = winter(lambda at: 0.21 if at.minute else 0.20, soc_pct=40.0, grid_charge=AUTO)
    history = _history(6, lambda h: 0.45 if 16 <= h < 21 else 0.2, s.now)
    inputs = _inputs(s, 24, price_history=history, price_forecast=PriceForecast())
    plain = _inputs(s, 24, price_history=history)
    assert inputs.import_price == plain.import_price
    keys = {r.key for r in inputs.reasons}
    assert {rk.INPUT_PRICE_FORECAST_UNUSABLE, rk.INPUT_PRICES_PARTIAL} <= keys


def test_a_fixed_price_ignores_the_forecast() -> None:
    s = winter(lambda _at: 0.3441, soc_pct=40.0, grid_charge=AUTO)
    forecast = _forecast(s, lambda _at: 0.9)
    assert _inputs(s, 24, price_forecast=forecast).import_price[-1] == pytest.approx(0.3441)


def test_sun_after_the_horizon_frees_the_battery_and_its_absence_holds_it() -> None:
    """The next days decide what the energy left at the end is worth."""
    s = winter(lambda at: 0.31 if at.minute else 0.30, soc_pct=80.0, grid_charge=GridChargePolicy())
    end = s.now + timedelta(hours=48)

    def outlook(watts: float) -> TimeSeries:
        return TimeSeries(
            start=end,
            step=timedelta(minutes=15),
            values=(watts,) * 288,
            unit=SeriesUnit.W,
        )

    dark = _inputs(s, 48, pv_outlook=outlook(0.0))
    sunny = _inputs(s, 48, pv_outlook=outlook(6_000.0))
    assert dark.storage_value[0][1] > 0.25
    assert max(v for _, v in sunny.storage_value) < 0.15
    assert max(v for _, v in sunny.storage_value) > 0.08 / 0.95  # still better than its export
    assert run(sunny).schedule.soc_wh[-1] <= run(dark).schedule.soc_wh[-1]


def test_storage_value_falls_and_is_capped_by_the_next_cheap_night() -> None:
    model = BatteryModel(capacity_wh=10_000, max_charge_w=5_000, max_discharge_w=5_000)

    def value(allowed_w: float) -> tuple[tuple[float, float], ...]:
        hours = [
            TailHour(0.0, 500.0, 0.1 if h % 24 < 5 else 0.4, 0.08, allowed_w if h % 24 < 5 else 0)
            for h in range(72)
        ]
        return storage_value(
            model,
            hours,
            floor_wh=1_500,
            max_wh=10_000,
            max_charge_w=5_000,
            max_discharge_w=5_000,
            autarky_per_kwh=0.0,
            final_value_per_kwh=0.1,
        )

    without, with_grid = value(0.0), value(5_000.0)
    for segments in (without, with_grid):
        assert sum(w for w, _ in segments) == pytest.approx(10_000)
        values = [v for _, v in segments]
        assert values == sorted(values, reverse=True)
        assert min(values) >= 0
    # 0.4 * 0.95 less half the wear is the most a stored kWh can save.
    assert without[0][1] == pytest.approx(0.4 * 0.95 - 0.02 * 0.95, abs=0.01)
    # What can be bought again at 0.10 is worth no more than that purchase.
    assert with_grid[0][1] <= (0.1 + 0.02 + 0.03) / 0.95 + 0.01

# SPDX-License-Identifier: Apache-2.0
"""The power advice sensor ("Strom-Ampel"): steps, price logic, calmness, and the HA values."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from itertools import pairwise
from typing import get_args

import pytest

from suncore.app.ha_entities import RuntimeEntitySource
from suncore.app.power_advice import LEVEL, Advice, PowerAdvice, advise, free_power_w
from suncore.app.runtime import Runtime
from suncore.core.control import IntervalFlows, IntervalPrices, Plan, PlanInterval
from suncore.core.controlstate import SiteControlState
from suncore.core.signals import Quality
from suncore.ha.mqtt.catalogue import SITE_ENTITIES

NOW = datetime(2027, 1, 1, 12, 0, tzinfo=UTC)
Q = timedelta(minutes=15)


def site(
    grid_w: float | None,
    battery_w: float | None = 0.0,
    *,
    soc: float | None = 50.0,
    quality: Quality = Quality.OK,
) -> SiteControlState:
    return SiteControlState(
        available_w=None,
        total_w=None,
        free_w=None,
        allocated_draw_w=0.0,
        deficit_w=0.0,
        uncertainty_w=0.0,
        quality=quality,
        grid_w=grid_w,
        battery_w=battery_w,
        soc_pct=soc,
    )


def plan(
    prices: list[float] | None = None,
    *,
    hours: int = 24,
    pv: dict[int, float] | None = None,
    estimated: tuple[int, ...] = (),
) -> Plan:
    """One price and one PV power per hour from ``NOW`` on; the house draws 500 W."""
    out = []
    for h in range(hours):
        for q in range(4):
            start = NOW + timedelta(hours=h) + q * Q
            out.append(
                PlanInterval(
                    start=start,
                    end=start + Q,
                    expected=IntervalFlows(
                        pv_p50_w=(pv or {}).get(h, 0.0), load_w=500, import_w=0, export_w=0
                    ),
                    prices=None
                    if prices is None
                    else IntervalPrices(
                        import_price=prices[h % len(prices)],
                        export_price=0.08,
                        estimated=h in estimated,
                    ),
                )
            )
    return Plan(intervals=tuple(out))


FIXED = plan([0.34])


def advice(free_w: float, p: Plan | None = FIXED, **kw: object) -> Advice:
    return advise(free_w=free_w, grid_w=max(0.0, -free_w), plan=p, now=NOW, **kw)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("free_w", "expected"),
    [(3000, "use_now"), (1500, "one_device"), (500, "small_devices"), (-800, "save")],
)
def test_the_steps_follow_the_free_solar_power(free_w: float, expected: str) -> None:
    assert advice(free_w) == expected


def test_a_full_battery_alone_frees_nothing() -> None:
    """The finding of 24 December: full from the night, no sun, and the button was green."""
    idle = free_power_w(site(grid_w=900, battery_w=0, soc=100))
    assert idle == -900
    assert advice(idle) == "save"
    discharging = free_power_w(site(grid_w=0, battery_w=-900, soc=100))
    assert discharging == -900
    shown = advise(free_w=discharging, grid_w=0, plan=FIXED, now=NOW)
    assert shown == "normal"
    assert LEVEL[shown] < 2


def test_charging_counts_only_when_the_sun_does_it() -> None:
    assert free_power_w(site(grid_w=0, battery_w=3000)) == 3000
    assert free_power_w(site(grid_w=4700, battery_w=4200)) == -500


def test_unknown_values_give_no_power() -> None:
    assert free_power_w(None) is None
    assert free_power_w(site(None)) is None
    assert free_power_w(site(-2000, None)) is None  # battery present, its power unknown
    assert free_power_w(site(-2000, None, soc=None)) == 2000  # no battery
    assert free_power_w(site(-2000, quality=Quality.STALE)) is None


DYNAMIC = [0.30, 0.20, 0.25, 0.40]


def test_varying_prices_give_cheap_normal_and_save() -> None:
    def at(now_price: float, later: float) -> str:
        # The other extreme lies beyond the look-ahead, so "wait" stays out of it.
        return advice(-800, plan([now_price] * 7 + [later] + [now_price] * 16))

    assert at(0.20, 0.40) == "cheap"
    assert at(0.40, 0.20) == "save"
    assert advice(-800, plan([0.30] * 7 + [0.20, 0.40] + [0.30] * 15)) == "normal"


def test_a_cheap_hour_or_sun_within_six_hours_says_wait() -> None:
    assert advice(-800, plan(DYNAMIC)) == "wait"
    assert advice(-800, plan([0.34], pv={3: 2500.0})) == "wait"
    assert advice(-800, plan([0.34], pv={7: 2500.0})) == "save"


def test_guessed_prices_and_small_differences_are_no_reason() -> None:
    assert advice(-800, plan([0.20] + [0.40] * 23, estimated=(0,))) == "save"
    assert advice(-800, plan([0.40] + [0.20] * 23, estimated=tuple(range(1, 24)))) == "save"
    assert advice(-800, plan([0.34, 0.35])) == "save"


def test_a_price_of_zero_or_less_says_use_now() -> None:
    assert advice(-800, plan([-0.01])) == "use_now"


def test_a_restricted_grid_ignores_the_price_but_not_the_sun() -> None:
    assert advice(-800, plan([-0.01]), grid_restricted=True) == "save"
    assert advice(3000, FIXED, grid_restricted=True) == "use_now"


def test_without_a_plan_the_measurement_decides() -> None:
    assert advice(3000, None) == "use_now"
    assert advice(-800, None) == "save"


def test_a_step_is_kept_slightly_below_its_threshold() -> None:
    assert advice(2200) == "one_device"
    assert advice(2200, current="use_now") == "use_now"
    assert advice(900, current="use_now") == "one_device"
    assert advice(900, current="small_devices") == "small_devices"


def run(light: PowerAdvice, grid_w: float, start: datetime, seconds: int) -> list[str | None]:
    return [
        light.update(site(grid_w), FIXED, start + timedelta(seconds=s))
        for s in range(0, seconds, 5)
    ]


def test_a_kettle_does_not_change_the_advice_but_a_lasting_change_does() -> None:
    light = PowerAdvice()
    assert set(run(light, -3000, NOW, 300)) == {"use_now"}
    assert set(run(light, 200, NOW + timedelta(minutes=5), 90)) == {"use_now"}
    assert set(run(light, -3000, NOW + timedelta(minutes=6, seconds=30), 300)) == {"use_now"}
    later = run(light, 800, NOW + timedelta(minutes=12), 420)
    assert later[0] == "use_now"
    assert later[-1] == "save"
    assert len([1 for a, b in pairwise(later) if a != b]) == 1


def test_missing_measurements_end_in_unknown() -> None:
    light = PowerAdvice()
    run(light, -3000, NOW, 60)
    assert light.update(site(None), FIXED, NOW + timedelta(minutes=2)) == "use_now"
    assert light.update(site(None), FIXED, NOW + timedelta(minutes=5)) is None


def test_a_clock_set_back_does_not_freeze_the_advice() -> None:
    light = PowerAdvice()
    run(light, -3000, NOW, 60)
    back = NOW - timedelta(hours=1)
    assert run(light, 800, back, 200)[-1] == "save"


def test_every_advice_has_a_level_and_is_announced() -> None:
    spec = next(s for s in SITE_ENTITIES if s.key == "power_advice")
    assert set(spec.enum_values or ()) == set(get_args(Advice)) == set(LEVEL)


async def test_the_source_reports_advice_and_level(
    demo_runtime: Runtime, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = RuntimeEntitySource(demo_runtime)
    values = source.values()
    assert "power_advice" in values  # an explicit None means "unknown" in HA
    monkeypatch.setattr(source._advice, "update", lambda *_a, **_k: "one_device")
    values = source.values()
    assert values["power_advice"] == "one_device"
    assert values["power_advice_level"] == 2

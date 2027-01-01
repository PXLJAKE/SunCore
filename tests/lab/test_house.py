# SPDX-License-Identifier: Apache-2.0
"""The lab's house: measured PV and load, a simulated battery (ADR-0030)."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

import pytest

from suncore.lab.house import LabHouseConnection, LiveReading, lab_scenario, load_id
from suncore.lab.models import LabLoad, LabSettings
from suncore.sim.fake_ha import BATTERY_ID, GRID_ID, HOUSE_ID, PV_ID, SOC_ID

START = datetime(2027, 1, 1, 12, tzinfo=UTC)


class Live:
    """A clock and the two measured values."""

    def __init__(self) -> None:
        self.now = START
        self.reading: LiveReading | None = LiveReading(pv_w=3000.0, house_w=1000.0)

    async def connect(
        self, settings: LabSettings, soc_pct: float | None = None
    ) -> LabHouseConnection:
        house = LabHouseConnection(
            lab_scenario(settings, self.now, soc_pct),
            lambda: self.reading,
            clock=lambda: self.now,
            sleep=asyncio.sleep,
        )
        house._autorun = False
        await house.connect()
        return house

    def step(self, house: LabHouseConnection, seconds: float) -> dict[str, float]:
        self.now += timedelta(seconds=seconds)
        house.advance()
        return {
            e: float(s.state)
            for e, s in house.published().items()
            if e in {GRID_ID, PV_ID, BATTERY_ID, SOC_ID, HOUSE_ID} and s.state != "unavailable"
        }


async def test_the_battery_takes_the_measured_surplus_and_the_balance_closes() -> None:
    live = Live()
    house = await live.connect(LabSettings())
    values = live.step(house, 5)
    assert values[BATTERY_ID] == pytest.approx(2000.0)
    assert values[GRID_ID] == pytest.approx(0.0, abs=0.1)
    live.reading = LiveReading(pv_w=0.0, house_w=7000.0)
    values = live.step(house, 5)
    assert values[BATTERY_ID] == pytest.approx(-5000.0)
    assert values[GRID_ID] == pytest.approx(2000.0)


async def test_the_level_follows_real_time_but_not_a_long_pause() -> None:
    live = Live()
    house = await live.connect(LabSettings(start_soc_pct=50.0))
    before = house.soc_pct
    assert before is not None
    for _ in range(360):  # an hour in steps of 10 s: 2 kWh less losses into 10 kWh
        live.step(house, 10)
    assert house.soc_pct == pytest.approx(50.0 + 20.0 * 0.96, abs=0.3)
    level = house.soc_pct
    live.step(house, 8 * 3600)  # the computer slept
    assert house.soc_pct == pytest.approx(level, abs=0.5)


async def test_missing_values_stop_the_battery_and_make_the_sensors_unavailable() -> None:
    live = Live()
    house = await live.connect(LabSettings())
    level = house.soc_pct
    live.reading = None
    live.now += timedelta(seconds=5)
    house.advance()  # sees the gap
    for _ in range(3):
        assert live.step(house, 60) == {}
    assert house.soc_pct == level
    assert not house.live
    live.reading = LiveReading(pv_w=0.0, house_w=500.0)
    live.step(house, 5)
    assert live.step(house, 5)[HOUSE_ID] == pytest.approx(500.0)


async def test_a_lab_load_adds_to_the_measured_house() -> None:
    live = Live()
    house = await live.connect(LabSettings(loads=(LabLoad(name="Pumpe", power_w=800.0),)))
    switch = f"switch.sim_{load_id(0)}"
    await house.service_caller().call_service("switch", "turn_on", target={"entity_id": switch})
    live.step(house, 5)
    assert live.step(house, 5)[HOUSE_ID] == pytest.approx(1800.0)


async def test_a_kept_level_wins_over_the_start_level() -> None:
    live = Live()
    house = await live.connect(LabSettings(start_soc_pct=50.0), soc_pct=8.0)
    assert house.soc_pct == pytest.approx(8.0, abs=0.1)


async def test_it_does_not_grow_over_weeks() -> None:
    live = Live()
    house = await live.connect(LabSettings())
    for _ in range(2000):
        live.step(house, 5)
    inverter = house._house.inverter if house._house is not None else None
    assert inverter is not None
    assert len(inverter.log.fallback_active) <= 1
    assert len(house.call_log) <= 50
    assert house._events == []

# SPDX-License-Identifier: Apache-2.0
"""Learning the battery's capacity and efficiency (ADR-0027)."""

from __future__ import annotations

import math
from dataclasses import dataclass, field

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from suncore.analysis.battery_learn import LearnedBattery, learn_battery, with_learned
from suncore.core.battery import BatteryModel

HOURS = 0.25


@dataclass
class House:
    """A battery with known values, recorded as quarter-hour means like the real one."""

    capacity_wh: float = 30_800.0
    inner: float = 0.99
    """Each way, inside the battery."""
    converter: float = 0.96
    house_w: float = 700.0
    soc: float = 20.0
    battery: list[float | None] = field(default_factory=list)
    socs: list[float | None] = field(default_factory=list)
    grid: list[float | None] = field(default_factory=list)

    def run(self, power_w: float, slots: int) -> None:
        for _ in range(slots):
            stored = power_w * (self.inner if power_w > 0 else 1 / self.inner) * HOURS
            before, self.soc = self.soc, self.soc + 100 * stored / self.capacity_wh
            self.battery.append(power_w)
            self.socs.append((before + self.soc) / 2)
            ac = power_w / self.converter if power_w > 0 else power_w * self.converter
            self.grid.append(self.house_w + ac)

    def jump(self, soc: float) -> None:
        self.soc = soc

    def cycles(self, count: int) -> None:
        for _ in range(count):
            self.run(4000, 20)
            self.run(0, 4)
            self.run(-1500, 52)
            self.run(0, 4)

    def learn(
        self, *, configured: float = 29_600.0, measured: bool = True
    ) -> LearnedBattery | None:
        n = len(self.battery)
        return learn_battery(
            battery_w=self.battery,
            soc_pct=self.socs,
            grid_w=self.grid,
            pv_w=[0.0] * n,
            house_w=[self.house_w] * n if measured else None,
            hours=HOURS,
            capacity_wh=configured,
        )


def test_capacity_and_efficiency_are_found() -> None:
    house = House()
    house.cycles(5)
    got = house.learn()
    assert got is not None
    assert got.capacity_wh == pytest.approx(30_800, rel=0.01)
    assert got.charge_efficiency == pytest.approx(0.99 * 0.96, abs=0.005)
    assert got.discharge_efficiency == pytest.approx(0.99 * 0.96, abs=0.005)
    assert got.charge_runs == got.discharge_runs == 5


def test_a_recalibration_jump_does_not_distort_the_capacity() -> None:
    """26 Dec 2026, 18:00: the reading fell from 17 % to 6 % within minutes; here also in the
    middle of the range, in the middle of a discharge."""
    house = House()
    house.cycles(4)
    house.run(4000, 20)
    house.run(-1500, 24)
    house.jump(house.soc - 11)
    house.run(-1500, 12)
    house.jump(6)
    house.run(3000, 8)
    got = house.learn()
    assert got is not None
    assert got.capacity_wh == pytest.approx(30_800, rel=0.01)


def test_too_little_data_teaches_nothing() -> None:
    house = House()
    house.cycles(2)
    assert house.learn() is None
    assert House().learn() is None


def test_gaps_end_a_run_and_are_not_filled() -> None:
    house = House()
    house.cycles(6)
    for i in range(0, len(house.socs), 17):
        house.socs[i] = None
    got = house.learn()
    assert got is not None
    assert got.capacity_wh == pytest.approx(30_800, rel=0.01)


def test_an_implausible_capacity_is_refused() -> None:
    house = House()
    house.cycles(5)
    assert house.learn(configured=10_000) is None  # setting or sensor is wrong: not guessed


def test_without_a_measured_house_only_the_capacity_is_learned() -> None:
    house = House()
    house.cycles(5)
    got = house.learn(measured=False)
    assert got is not None
    assert got.charge_efficiency is None
    assert got.discharge_efficiency is None


def test_a_derived_house_load_does_not_pretend_a_lossless_inverter() -> None:
    house = House(converter=1.0)  # grid - house = battery: what a derived house load looks like
    house.cycles(5)
    got = house.learn()
    assert got is not None
    assert got.charge_efficiency is None


def learned(**kw: object) -> LearnedBattery:
    values: dict[str, object] = {
        "capacity_wh": 30_800.0,
        "charge_efficiency": 0.97,
        "discharge_efficiency": 0.96,
        "charge_runs": 5,
        "discharge_runs": 5,
        "configured_capacity_wh": 29_600.0,
    }
    return LearnedBattery(**(values | kw))  # type: ignore[arg-type]


MODEL = BatteryModel(capacity_wh=29_600, max_charge_w=5000, max_discharge_w=5000, reserve_pct=12)


def test_the_learned_values_replace_only_what_was_learned() -> None:
    got = with_learned(MODEL, learned())
    assert (got.capacity_wh, got.charge_efficiency, got.discharge_efficiency) == (
        30_800,
        0.97,
        0.96,
    )
    assert got.reserve_pct == 12
    partly = with_learned(MODEL, learned(charge_efficiency=None))
    assert partly.capacity_wh == 30_800
    assert partly.charge_efficiency == MODEL.charge_efficiency


def test_another_capacity_setting_voids_the_result() -> None:
    other = MODEL.model_copy(update={"capacity_wh": 20_000})
    assert with_learned(other, learned()) is other
    assert with_learned(MODEL, None) is MODEL


def test_the_payload_round_trips_and_garbage_is_ignored() -> None:
    assert LearnedBattery.from_payload(learned().payload()) == learned()
    assert LearnedBattery.from_payload({}) is None
    assert LearnedBattery.from_payload({**learned().payload(), "capacity_wh": "x"}) is None
    assert LearnedBattery.from_payload({**learned().payload(), "capacity_wh": math.inf}) is None


number = st.one_of(st.none(), st.floats(-20_000, 20_000))


@settings(max_examples=100, deadline=None)
@given(
    rows=st.lists(st.tuples(number, st.one_of(st.none(), st.floats(0, 100)), number), max_size=200)
)
def test_any_recording_gives_a_plausible_result_or_none(
    rows: list[tuple[float | None, float | None, float | None]],
) -> None:
    battery, soc, grid = ([r[i] for r in rows] for i in range(3))
    got = learn_battery(
        battery_w=battery,
        soc_pct=soc,
        grid_w=grid,
        pv_w=[0.0] * len(rows),
        house_w=[500.0] * len(rows),
        hours=HOURS,
        capacity_wh=10_000,
    )
    if got is not None:
        assert 6_000 <= got.capacity_wh <= 12_000
        for eta in (got.charge_efficiency, got.discharge_efficiency):
            assert eta is None or 0 < eta < 1

# SPDX-License-Identifier: Apache-2.0
"""Learned battery values and the live state-of-charge floors in the runtime (ADR-0027)."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from suncore.analysis.battery_learn import LearnedBattery
from suncore.app.battery_model import (
    BatteryModelLearner,
    read_inverter_min_soc,
    suggest_inverter_min_soc,
)
from suncore.app.runtime import Runtime
from suncore.core.battery import BatteryModel, BatterySettings, SeasonalReserve
from suncore.core.site import EntityRef
from suncore.ha.cache import EntityCache
from suncore.ha.connection import EntityState
from tests.app.test_battery_runtime import generic_battery

NOW = datetime(2026, 7, 1, 12, tzinfo=UTC)
LIMIT = "number.plenticore_battery_minimum_soc_limit"


def state(entity_id: str, value: str, **attributes: object) -> EntityState:
    return EntityState(
        entity_id=entity_id,
        state=value,
        attributes={"unit_of_measurement": "%", **attributes},
        last_changed=NOW,
        last_updated=NOW,
        last_reported=NOW,
    )


def cache(*states: EntityState) -> EntityCache:
    c = EntityCache(clock=lambda: NOW)
    c.ingest_states(states)
    return c


@pytest.mark.parametrize(
    ("value", "attributes", "expected"),
    [
        ("10", {"inverter_min_soc": 15}, 15.0),  # Kostal: the attribute, not the held limit
        ("10", {"inverter_min_soc": None}, None),  # not read yet: never the held limit instead
        ("20", {}, 20.0),
        ("unavailable", {}, None),
        ("250", {}, None),
    ],
)
def test_reading_the_inverters_minimum(
    value: str, attributes: dict[str, object], expected: float | None
) -> None:
    assert read_inverter_min_soc(cache(state(LIMIT, value, **attributes)), LIMIT) == expected
    assert read_inverter_min_soc(cache(), LIMIT) is None


def test_one_reporting_entity_is_suggested_two_are_not() -> None:
    one = state(LIMIT, "10", inverter_min_soc=15)
    two = state("number.second_limit", "10", inverter_min_soc=15)
    assert suggest_inverter_min_soc(cache(one, state("number.other", "5"))) == LIMIT
    assert suggest_inverter_min_soc(cache(one, two)) is None


async def put_battery(runtime: Runtime, **changes: object) -> BatterySettings:
    data = generic_battery().model_dump() | changes
    settings = BatterySettings.model_validate(data)
    await runtime.put_section("battery", settings)
    return settings


async def test_the_inverters_minimum_raises_the_one_floor_everywhere(
    demo_runtime: Runtime,
) -> None:
    now = demo_runtime.clock()
    await put_battery(demo_runtime, inverter_min_soc={"entity_id": LIMIT})
    configured = demo_runtime._reserve_soc_pct()
    assert configured is not None
    assert demo_runtime._live_reserve_soc_pct(now) == configured  # nothing read yet
    demo_runtime.cache.ingest_states([state(LIMIT, "10", inverter_min_soc=40)])
    assert demo_runtime._live_reserve_soc_pct(now) == 40
    site_battery = demo_runtime._planning_site_battery(now)
    assert site_battery is not None
    assert site_battery.min_soc_pct == 40
    stack = demo_runtime.stack
    assert stack is not None
    stack._refresh_reserve(now)
    assert stack._reserve_soc_pct == 40
    # What SunCore writes never follows the entity: battery commands keep the configured reserve.
    gate, wiring = stack.gate._battery, stack.battery_wiring
    assert gate is not None
    assert wiring is not None
    assert gate.reserve_pct == wiring.reserve_pct == configured
    view = await demo_runtime.battery_model()
    assert (view.floor_pct, view.floor_source, view.inverter_min_soc_pct) == (40, "inverter", 40)
    # A gap in the connection keeps the value, a lower setting in the inverter lowers it again ...
    demo_runtime.cache.ingest_states([])
    assert demo_runtime._live_reserve_soc_pct(now) == 40
    # A glitch or a wrong entity (100 %) is not a minimum ...
    demo_runtime.cache.ingest_states([state(LIMIT, "10", inverter_min_soc=100)])
    assert demo_runtime._live_reserve_soc_pct(now) == 40
    # ... and it never goes below SunCore's own reserve.
    demo_runtime.cache.ingest_states([state(LIMIT, "10", inverter_min_soc=1)])
    stack._refresh_reserve(now)
    assert stack._reserve_soc_pct == configured


async def test_a_failing_reading_keeps_the_last_floor(demo_runtime: Runtime) -> None:
    stack = demo_runtime.stack
    assert stack is not None
    now = demo_runtime.clock()
    stack._live_reserve = lambda _now: 90.0
    stack._refresh_reserve(now)

    def broken(_now: datetime) -> float:
        raise RuntimeError

    stack._live_reserve = broken
    stack._refresh_reserve(now)
    assert stack._reserve_soc_pct == 90


async def test_the_seasonal_reserve_counts_only_in_its_months(demo_runtime: Runtime) -> None:
    season = SeasonalReserve(reserve_pct=50, first_month=3, last_month=10)
    settings = await put_battery(demo_runtime, seasonal_reserve=season.model_dump())
    assert settings.model is not None
    expected = 50 + settings.model.bms_drift_margin_pct
    assert demo_runtime._live_reserve_soc_pct(datetime(2026, 7, 1, tzinfo=UTC)) == expected
    winter = datetime(2026, 12, 15, tzinfo=UTC)
    assert demo_runtime._live_reserve_soc_pct(winter) == demo_runtime._reserve_soc_pct()


async def test_only_the_planner_gets_the_learned_values(demo_runtime: Runtime) -> None:
    await put_battery(demo_runtime)
    learner = demo_runtime.battery_learner
    assert learner is not None
    learner.learned = LearnedBattery(10_800, 0.97, 0.96, 5, 5, 10_000)
    learner.learned_at = NOW
    planned = (await demo_runtime._planning_battery()).model
    assert planned is not None
    assert planned.capacity_wh == 10_800
    stack = demo_runtime.stack
    assert stack is not None
    assert stack.gate._battery is not None
    assert stack.gate._battery.model is not None
    assert stack.gate._battery.model.capacity_wh == 10_000
    view = await demo_runtime.battery_model()
    assert view.learned is not None
    assert view.learned.in_use
    await put_battery(demo_runtime, learn_model=False)
    off = (await demo_runtime._planning_battery()).model
    assert off is not None
    assert off.capacity_wh == 10_000


async def test_the_result_survives_a_restart_and_a_poor_night(demo_runtime: Runtime) -> None:
    params, series = demo_runtime.learned, demo_runtime.timeseries
    assert params is not None
    await params.put(
        "battery_model", "site", LearnedBattery(10_800, None, None, 5, 5, 10_000).payload()
    )
    learner = BatteryModelLearner(series, params, demo_runtime.clock)
    await learner.load()
    assert learner.learned is not None
    await learner.nightly(generic_battery(), house_measured=True)  # no history: nothing learned
    assert learner.learned.capacity_wh == 10_800
    model = learner.planned(generic_battery()).model
    assert isinstance(model, BatteryModel)
    assert model.charge_efficiency == 0.95


async def test_the_entity_is_only_read(demo_runtime: Runtime) -> None:
    await put_battery(demo_runtime, inverter_min_soc={"entity_id": LIMIT})
    config = demo_runtime.battery_config
    assert config is not None
    assert EntityRef(entity_id=LIMIT) in config.entity_refs()
    assert LIMIT not in {r.entity_id for r in config.entities.values()}

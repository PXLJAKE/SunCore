# SPDX-License-Identifier: Apache-2.0
"""Labs: the second runtime, its isolation and its life cycle (ADR-0030)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
from dataclasses import fields
from datetime import UTC, datetime, time, timedelta
from pathlib import Path
from typing import Any

import pytest

from suncore.api import create_app
from suncore.app.lab import LabService
from suncore.app.main import build_runtime
from suncore.app.runtime import Runtime
from suncore.core.battery import BatterySettings, GridChargePolicy
from suncore.core.config import (
    DevicesConfig,
    ExportTariff,
    ImportTariff,
    OperationConfig,
    TariffConfig,
)
from suncore.core.decisions import OperatingMode
from suncore.ha.connection import ConnectionState, NotifyNotAllowedError
from suncore.lab.connection import LabConnection, ReadOnlyHome
from suncore.lab.models import LabError, LabLoad, LabSettings
from suncore.sim.demo_devices import PRICE_ID
from suncore.sim.fake_ha import SOC_ID, FakeHAConnection
from suncore.storage.summaries import DaySummaryRow
from tests.api.conftest import client_for
from tests.app.conftest import demo_settings

SETTINGS = LabSettings(capacity_wh=20_000.0, loads=(LabLoad(name="Pumpe", power_w=800.0),))


async def until(check: Callable[[], bool], seconds: float = 10.0) -> None:
    async with asyncio.timeout(seconds):
        while not check():  # noqa: ASYNC110 - the lab has no event to wait for
            await asyncio.sleep(0.02)


@pytest.fixture
async def main(tmp_path: Path) -> AsyncIterator[Runtime]:
    """The demo with its own fake Home Assistant, like a user starts it."""
    runtime = await build_runtime(demo_settings(tmp_path, demo_speed=600.0), env={})
    await runtime.start()
    try:
        await until(lambda: runtime.flows() is not None and runtime.site is not None)
        yield runtime
    finally:
        await runtime.stop()


def lab_of(runtime: Runtime) -> LabService:
    assert runtime.lab is not None
    return runtime.lab


async def test_it_runs_on_the_real_values_with_its_own_battery(main: Runtime) -> None:
    service = lab_of(main)
    assert not (await service.status()).running
    await service.start(SETTINGS)
    lab = service.runtime
    assert lab is not None
    assert lab is not main
    await until(lambda: lab.connection.state is ConnectionState.CONNECTED)
    await until(lambda: service._house is not None and service._house.live)
    status = await service.status()
    assert status.running
    assert status.live
    assert status.since is not None
    assert lab.site is not None
    assert lab.battery_config is not None
    assert lab.battery_config.model is not None
    assert lab.battery_config.model.capacity_wh == 20_000.0
    assert lab.modes.global_mode() is OperatingMode.AUTOMATIC
    assert lab.stack is not None
    assert lab.stack.battery_wiring is not None
    await until(lambda: (f := lab.flows()) is not None and f.house_w.value is not None)
    assert lab.cache.get(PRICE_ID) is not None  # the real price sensor
    # The real one is as it was: shadow mode, its own battery.
    assert main.modes.global_mode() is OperatingMode.SHADOW
    assert main.battery_config is not None
    assert main.battery_config.adapter_template_id is None


async def test_no_call_of_the_lab_reaches_home_assistant(main: Runtime) -> None:
    service = lab_of(main)
    homes: list[FakeHAConnection] = []
    make = service.connect_home

    def record() -> Any:
        home = make()
        assert isinstance(home, FakeHAConnection)
        homes.append(home)
        return home

    service.connect_home = record
    await service.start(SETTINGS)
    lab = service.runtime
    assert lab is not None
    await until(lambda: lab.connection.state is ConnectionState.CONNECTED)
    assert isinstance(lab.connection, LabConnection)
    caller = lab.connection.service_caller()
    for real in ("switch.sim_pool_pump", "climate.sim_living_room_ac"):
        await caller.call_service("switch", "turn_on", target={"entity_id": real})
    with pytest.raises(NotifyNotAllowedError):
        await lab.connection.notify("notify", "persistent_notification", {"message": "x"})
    assert lab.ha_entities is None
    assert lab.notifications is None
    assert lab.evcc_link is None
    assert lab.lab is None
    [home] = homes
    assert home.call_log == []
    assert home.notify_log == []


def test_the_reading_side_has_no_way_to_write() -> None:
    names = set(ReadOnlyHome.__slots__)
    assert not names & {"service_caller", "notify", "call_service", "set_notify_services"}
    assert not any("caller" in n or "notify" in n for n in names)


async def test_level_and_switch_survive_a_restart(main: Runtime) -> None:
    service = lab_of(main)
    await service.start(SETTINGS)
    await until(lambda: service._house is not None and service._house.live)
    await service.shutdown()
    level = service._state.soc_pct
    assert level is not None
    again = LabService(main, service.data_dir, service.connect_home, service.build, service.step_s)
    await again.resume()
    try:
        status = await again.status()
        assert status.running
        assert status.settings == SETTINGS
        assert status.soc_pct == pytest.approx(level, abs=3.0)
    finally:
        await again.stop()
    assert not LabService(
        main, service.data_dir, service.connect_home, service.build
    )._state.enabled


async def test_new_settings_change_the_running_lab(main: Runtime) -> None:
    service = lab_of(main)
    await service.start(SETTINGS)
    await service.start(LabSettings(capacity_wh=5_000.0))
    lab = service.runtime
    assert lab is not None
    assert lab.battery_config is not None
    assert lab.battery_config.model is not None
    assert lab.battery_config.model.capacity_wh == 5_000.0
    assert lab.devices is not None
    assert lab.devices.devices == []
    assert lab.modes.global_mode() is OperatingMode.AUTOMATIC


async def test_what_was_set_in_the_lab_survives_new_settings(main: Runtime) -> None:
    service = lab_of(main)
    pump, heater = LabLoad(name="Pumpe", power_w=800.0), LabLoad(name="Stab", power_w=2_000.0)
    await service.start(LabSettings(loads=(pump, heater)))
    lab = service.runtime
    assert lab is not None
    assert lab.devices is not None
    first, second = lab.devices.devices
    await lab.config.put(
        "devices",
        DevicesConfig(
            devices=[
                first.model_copy(update={"priority": 20}),
                second.model_copy(update={"priority": 10}),
            ]
        ),
    )
    stored = await lab.config.get("battery")
    assert isinstance(stored, BatterySettings)
    assert stored.model is not None
    await lab.config.put(
        "battery",
        stored.model_copy(
            update={
                "grid_charge": GridChargePolicy(enabled=True, max_price=0.2),
                "model": stored.model.model_copy(update={"max_soc_pct": 60.0}),
            }
        ),
    )
    await lab.config.put(
        "operation",
        OperationConfig(
            mode=OperatingMode.AUTOMATIC,
            battery_mode=OperatingMode.AUTOMATIC,
            device_modes={first.id: OperatingMode.SHADOW, second.id: OperatingMode.AUTOMATIC},
        ),
    )
    # The pump goes up one place and a new load joins: ids follow the place, settings the name.
    fan = LabLoad(name="Lüfter", power_w=100.0)
    await service.start(
        LabSettings(
            capacity_wh=5_000.0, min_soc_pct=70.0, start_soc_pct=70.0, loads=(heater, fan, pump)
        )
    )
    lab = service.runtime
    assert lab is not None
    assert lab.devices is not None
    assert [d.name for d in lab.devices.by_priority()] == ["Stab", "Pumpe", "Lüfter"]
    modes = {d.name: lab.modes.device_mode(d.id) for d in lab.devices.devices}
    assert modes == {
        "Stab": OperatingMode.AUTOMATIC,
        "Lüfter": OperatingMode.AUTOMATIC,
        "Pumpe": OperatingMode.SHADOW,
    }
    battery = lab.battery_config
    assert battery is not None
    assert battery.grid_charge.max_price == 0.2
    assert battery.model is not None
    assert (battery.model.capacity_wh, battery.model.max_soc_pct) == (5_000.0, 100.0)


async def test_reset_deletes_what_it_recorded(main: Runtime) -> None:
    service = lab_of(main)
    await service.start(SETTINGS)
    assert (service.data_dir / "timeseries.db").exists()
    await service.reset()
    assert sorted(p.name for p in service.data_dir.iterdir()) == ["lab.json"]
    assert service.settings == SETTINGS


async def test_without_a_plant_there_is_nothing_to_simulate(main: Runtime) -> None:
    service = lab_of(main)
    main.site = None
    with pytest.raises(LabError, match=r"lab\.error\.no_site"):
        await service.start(SETTINGS)


async def test_a_failed_start_leaves_the_real_one_alone(main: Runtime) -> None:
    service = lab_of(main)

    async def broken(*_: object) -> Runtime:
        raise OSError("disk full")

    service.build = broken  # type: ignore[assignment]
    with pytest.raises(LabError, match=r"lab\.error\.start_failed"):
        await service.start(SETTINGS)
    assert not (await service.status()).running
    assert main.connection.state is ConnectionState.CONNECTED


async def test_arrays_whose_sum_is_too_big_for_one_do_not_stop_it(main: Runtime) -> None:
    service = lab_of(main)
    assert main.site is not None
    array = main.site.pv[0]
    main.site = main.site.model_copy(
        update={"pv": [array.model_copy(update={"kwp": kwp}) for kwp in (10_000.0, 7_000.0)]}
    )
    await service.start(SETTINGS)
    assert service.runtime is not None
    assert service.runtime.site is not None
    assert [a.kwp for a in service.runtime.site.pv] == [None]


async def test_it_starts_after_a_start_that_failed_half_way(main: Runtime) -> None:
    service = lab_of(main)
    build = service.build

    async def broken(data_dir: Path, *args: Any) -> Runtime:
        await (await build(data_dir, *args)).stop()
        (data_dir / "suncore.db").write_bytes(b"left over")
        raise OSError("disk full")

    service.build = broken  # type: ignore[assignment]
    with pytest.raises(LabError, match=r"lab\.error\.start_failed"):
        await service.start(SETTINGS)
    service.build = build
    await service.start(SETTINGS)
    assert (await service.status()).running
    assert service.settings == SETTINGS


async def test_days_are_compared_once_both_are_complete(main: Runtime) -> None:
    service = lab_of(main)
    await service.start(SETTINGS)
    lab = service.runtime
    assert lab is not None
    assert lab.timeseries is not None
    assert main.timeseries is not None
    assert (await service.status()).comparison.days == 0
    since = service._state.since
    assert since is not None
    day = since.astimezone(main.timezone()).date() + timedelta(days=1)
    row = summary(day)
    await main.timeseries.day_summaries.put(row(2.0))
    await lab.timeseries.day_summaries.put(row(0.5))
    offset = timedelta(days=3)
    clock = main.clock
    main.clock = lambda: clock() + offset
    found = (await service.status()).comparison
    assert found.days == 1
    assert found.real_cost == pytest.approx(2.0)
    assert found.lab_cost == pytest.approx(0.5)
    assert found.lab_no_battery_cost == pytest.approx(0.0)

    # Another tariff in the lab is another trial: that day no longer counts.
    now = clock() + offset
    lab.config._clock = lambda: now
    await lab.config.put(
        "tariff",
        TariffConfig(
            import_=ImportTariff(kind="fixed", fixed_price=0.2), export=ExportTariff(kind="none")
        ),
    )
    assert (await service.status()).comparison.days == 0


async def test_another_battery_size_starts_the_comparison_again(main: Runtime) -> None:
    service = lab_of(main)
    await service.start(SETTINGS)
    changed = service._state.changed
    await service.start(SETTINGS)
    assert service._state.changed == changed
    await service.start(SETTINGS.model_copy(update={"capacity_wh": 9_000.0}))
    assert service._state.changed is not None
    assert service._state.changed != changed


async def test_the_reserve_set_in_the_lab_survives_another_load(main: Runtime) -> None:
    service = lab_of(main)
    await service.start(SETTINGS)
    lab = service.runtime
    assert lab is not None
    stored = lab.battery_config
    assert stored is not None
    assert stored.model is not None
    await lab.config.put(
        "battery",
        stored.model_copy(update={"model": stored.model.model_copy(update={"reserve_pct": 30.0})}),
    )
    await service.start(SETTINGS.model_copy(update={"loads": ()}))
    assert service.runtime is not None
    kept = service.runtime.battery_config
    assert kept is not None
    assert kept.model is not None
    assert kept.model.reserve_pct == 30.0


def summary(day: Any) -> Callable[[float], Any]:

    start = datetime.combine(day, time(), UTC)

    def row(cost: float) -> DaySummaryRow:
        given: dict[str, Any] = {
            f.name: 0.0 for f in fields(DaySummaryRow) if f.name not in ("stored_wh",)
        }
        given.update(
            day=day,
            start=start,
            end=start + timedelta(days=1),
            tz="UTC",
            slots=96,
            derived_slots=0,
            priced_slots=96,
            coverage=1.0,
            complete=True,
            cost_net=cost,
            currency="EUR",
            tariff_fingerprint="x",
            computed_at=start,
        )
        return DaySummaryRow(**given)

    return row


async def test_the_info_says_that_a_lab_runs(main: Runtime) -> None:
    async with client_for(create_app(main)) as client:

        async def info(path: str = "") -> tuple[bool, bool]:
            body = (await client.get(f"{path}/api/v1/info")).json()
            return body["lab"], body["lab_running"]

        assert await info() == (False, False)
        await lab_of(main).start(SETTINGS)
        assert await info() == (False, True)
        assert await info("/lab") == (True, False)


async def test_the_api_serves_the_lab_under_its_own_path(main: Runtime) -> None:
    async with client_for(create_app(main)) as client:
        assert (await client.get("/api/v1/info")).json()["lab"] is False
        assert (await client.get("/lab/api/v1/info")).status_code == 503
        page = await client.get("/lab/", follow_redirects=False)
        assert page.status_code == 307
        started = await client.put("/api/v1/lab", json=SETTINGS.model_dump(mode="json"))
        assert started.status_code == 200, started.text
        assert started.json()["running"] is True
        assert (await client.get("/lab/api/v1/info")).json()["lab"] is True
        assert (await client.get("/lab/api/v1/info")).json()["mode"] == "automatic"
        assert (await client.get("/lab/api/v1/lab")).json()["available"] is False
        site = (await client.get("/lab/api/v1/config/site")).json()
        assert site["battery"]["soc"]["entity_id"] == SOC_ID
        assert (await client.put("/api/v1/lab", json={"capacity_wh": 1})).status_code == 422
        assert (await client.post("/api/v1/lab/stop")).json()["running"] is False
        assert (await client.post("/api/v1/lab/reset")).status_code == 200


async def test_a_stuck_lab_never_delays_the_release_of_real_devices(tmp_path: Path) -> None:
    main = await build_runtime(demo_settings(tmp_path), env={})
    order: list[str] = []

    class Stuck:
        async def resume(self) -> None:
            try:
                await asyncio.Event().wait()
            finally:
                await asyncio.sleep(0.05)
                order.append("lab start ended")

        async def shutdown(self) -> None:
            order.append("lab stopped")
            raise OSError("disk full")

    main.lab = Stuck()  # type: ignore[assignment]
    await main.start()
    await asyncio.sleep(0.05)
    assert main.stack is not None
    release = main.stack.shutdown

    async def shutdown() -> None:
        await release()
        order.append("released")

    main.stack.shutdown = shutdown  # type: ignore[method-assign]
    await main.stop()
    assert order == ["released", "lab start ended", "lab stopped"]
    assert main.connection.state is ConnectionState.CLOSED  # the rest was closed all the same

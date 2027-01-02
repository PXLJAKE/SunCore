# SPDX-License-Identifier: Apache-2.0
"""The lab's life cycle: a second runtime with its own data and no way to write (ADR-0030)."""

from __future__ import annotations

import asyncio
import contextlib
import shutil
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final, Protocol

import structlog
from pydantic import ValidationError

from suncore.core.battery import BatteryModel, BatterySettings
from suncore.core.config import (
    DevicesConfig,
    OperationConfig,
    WizardState,
)
from suncore.core.decisions import OperatingMode
from suncore.core.devices import DeviceConfig
from suncore.core.measurements import SITE_BATTERY_W, SITE_GRID_W, SITE_HOUSE_W, SITE_PV_W
from suncore.core.series import TimeRange, TimeSeries
from suncore.core.signals import Quality
from suncore.core.site import (
    MAX_KWP,
    BatteryConfig,
    EntityRef,
    GridConfig,
    PvArray,
    SiteConfig,
)
from suncore.ha.connection import HAConnection
from suncore.lab.connection import LabConnection
from suncore.lab.house import LAB_STEP_S, LabHouseConnection, LiveReading, lab_scenario, load_id
from suncore.lab.models import LabComparison, LabError, LabSettings, LabState, LabStatus
from suncore.sim.fake_ha import BATTERY_ID, GRID_ID, HOUSE_ID, PV_ID, SOC_ID
from suncore.sim.inverter import GRID_CHARGE_ID, MAX_CHARGE_ID, MAX_DISCHARGE_ID, MIN_SOC_ID
from suncore.storage.config_store import ConfigStore
from suncore.storage.timeseries import TimeseriesStore
from suncore.templates import DeviceTemplate, TemplateCatalog

if TYPE_CHECKING:
    from suncore.app.runtime import Runtime

log = structlog.get_logger(__name__)

LAB_DIR: Final = "lab"
STATE_FILE: Final = "lab.json"
SAVE_INTERVAL_S: Final = 300.0
DEFAULT_IMPORT_LIMIT_W: Final = 17_000.0
"""Without a limit of the real connection (three phases of 25 A): no limit, no grid charging."""
HISTORY_DAYS: Final = 28
"""House load and PV copied at the start, so the load forecast works from the first day."""
COPIED_SECTIONS: Final = ("region", "tariff", "forecast", "goals", "expert")


def _plant(settings: LabSettings) -> dict[str, Any]:
    """Battery and loads without the level of the first start."""
    return settings.model_dump(exclude={"start_soc_pct"})


@dataclass(frozen=True, slots=True)
class LabStores:
    """What the seeding of a lab writes to, before its runtime exists."""

    config: ConfigStore
    timeseries: TimeseriesStore | None
    templates: TemplateCatalog


class BuildLab(Protocol):
    def __call__(
        self,
        data_dir: Path,
        connection: HAConnection,
        seed: Callable[[LabStores], Awaitable[None]],
        /,
    ) -> Awaitable[Runtime]: ...


@dataclass(slots=True)
class LabService:
    """Starts, stops and resets the lab of ``main``."""

    main: Runtime
    data_dir: Path
    connect_home: Callable[[], HAConnection]
    """A connection of its own to the real Home Assistant (wrapped read-only)."""
    build: BuildLab
    step_s: int = LAB_STEP_S
    runtime: Runtime | None = None
    _house: LabHouseConnection | None = None
    _state: LabState = field(default_factory=LabState)
    _save_task: asyncio.Task[None] | None = None
    _lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    _listeners: list[Callable[[Runtime | None], None]] = field(default_factory=list)

    def __post_init__(self) -> None:
        self._state = self._load()

    # --- what the API asks -------------------------------------------------------------------

    @property
    def settings(self) -> LabSettings:
        return self._state.settings

    @property
    def services(self) -> Runtime | None:
        return self.runtime

    async def status(self) -> LabStatus:
        house = self._house
        level = None if house is None else house.soc_pct  # None: not connected yet
        return LabStatus(
            settings=self._state.settings,
            running=self.runtime is not None,
            since=self._state.since,
            soc_pct=self._state.soc_pct if level is None else level,
            live=house is not None and house.live,
            comparison=await self._compare(),
        )

    async def start(self, settings: LabSettings) -> None:
        """Start with ``settings``, or apply them to the running lab (its level is kept)."""
        async with self._lock:
            if self.main.site is None:
                raise LabError("lab.error.no_site")
            before = self._state.settings
            await self._halt()
            self._save(settings=settings, enabled=True)
            if _plant(settings) != _plant(before):
                self._save(changed=self.main.clock())
            try:
                await self._run(before=before if settings != before else None)
            except Exception as exc:
                log.exception("lab.start_failed")
                await self._halt()
                self._save(enabled=False)
                raise LabError("lab.error.start_failed") from exc

    async def stop(self) -> None:
        async with self._lock:
            await self._halt()
            self._save(enabled=False)

    async def reset(self) -> None:
        """Stop and forget everything the lab recorded; the battery settings stay."""
        async with self._lock:
            await self._halt()
            await asyncio.to_thread(shutil.rmtree, self.data_dir, ignore_errors=True)
            self._state = LabState(settings=self._state.settings)
            self._write()

    # --- with the application ---------------------------------------------------------------

    async def resume(self) -> None:
        """Start again what ran before the restart. Never raises: the lab is a side show."""
        async with self._lock:
            if not self._state.enabled or self.main.site is None:
                return
            try:
                await self._run()
            except Exception:
                log.exception("lab.resume_failed")
                await self._halt()

    async def shutdown(self) -> None:
        """The application ends; the lab runs again after the next start."""
        async with self._lock:
            await self._halt()

    def on_change(self, listener: Callable[[Runtime | None], None]) -> None:
        """Call ``listener`` with the new runtime whenever the lab started or stopped."""
        self._listeners.append(listener)

    # --- internals ----------------------------------------------------------------------------

    def _reading(self) -> LiveReading | None:
        """House load and PV of the real plant, or ``None`` while one of them is unknown."""
        flows, site = self.main.flows(), self.main.site
        if flows is None or site is None:
            return None
        house = flows.house_w
        if house.value is None or house.quality is not Quality.OK:
            return None
        if not site.pv:
            return LiveReading(0.0, house.value)
        pv = flows.pv_w
        if pv.value is None or pv.quality is not Quality.OK:
            return None
        return LiveReading(pv.value, house.value)

    async def _run(self, *, before: LabSettings | None = None) -> None:
        """``before``: the settings the lab ran with, when they have changed."""
        state, main = self._state, self.main
        scenario = lab_scenario(state.settings, main.clock(), state.soc_pct)
        scenario = scenario.model_copy(update={"step_s": self.step_s, "duration_s": self.step_s})
        house = LabHouseConnection(
            scenario, self._reading, clock=main.clock, sleep=main.control_sleep
        )
        if state.since is None:
            # Never ran: whatever is here was left by a start that failed half way.
            await asyncio.to_thread(shutil.rmtree, self.data_dir, ignore_errors=True)
            self._write()
        self.data_dir.mkdir(parents=True, exist_ok=True)
        connection = LabConnection(self.connect_home(), house)
        fresh = False

        async def seed(stores: LabStores) -> None:
            nonlocal fresh
            fresh = await stores.config.get("site") is None
            if fresh:
                await self._copy_settings(stores.config)
                await self._copy_history(stores.timeseries)
            if fresh or before is not None:
                await self._configure_plant(stores.config, stores.templates, before)

        runtime = await self.build(self.data_dir, connection, seed)
        try:
            await runtime.start()
        except BaseException:
            await runtime.stop()
            raise
        self.runtime, self._house = runtime, house
        if fresh:
            self._save(since=main.clock())
        self._save_task = asyncio.create_task(self._save_loop(), name="suncore-lab-save")
        for listener in self._listeners:
            listener(runtime)
        log.info("lab.started", capacity_wh=state.settings.capacity_wh, fresh=fresh)

    async def _halt(self) -> None:
        runtime, self.runtime = self.runtime, None
        task, self._save_task = self._save_task, None
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        if runtime is None:
            return
        for listener in self._listeners:
            listener(None)
        self._save_level()
        self._house = None
        await runtime.stop()
        log.info("lab.stopped")

    async def _copy_settings(self, config: ConfigStore) -> None:
        for name in COPIED_SECTIONS:
            stored = await self.main.config.get(name)
            if stored is not None:
                await config.put(name, stored)
        wizard = await self.main.config.get("wizard")
        if isinstance(wizard, WizardState):
            await config.put("wizard", wizard)

    async def _copy_history(self, target: TimeseriesStore | None) -> None:
        source = self.main.timeseries
        if source is None or target is None:
            return
        now = self.main.clock()
        window = TimeRange(start=now - timedelta(days=HISTORY_DAYS), end=now)
        house = await source.read_series(SITE_HOUSE_W, window)
        pv = await source.read_series(SITE_PV_W, window)

        def like(values: Iterable[float | None]) -> TimeSeries:
            return house.model_copy(update={"values": tuple(values)})

        known = [
            (None, None) if h is None else (h, p or 0.0)
            for h, p in zip(house.values, pv.values, strict=True)
        ]
        for key, series in (
            (SITE_HOUSE_W, house),
            (SITE_PV_W, like(p for _, p in known)),
            (SITE_GRID_W, like(None if h is None or p is None else h - p for h, p in known)),
            (SITE_BATTERY_W, like(None if h is None else 0.0 for h, _ in known)),
        ):
            await target.store_quarter_hours(key, series, derived=True)

    async def _configure_plant(
        self, config: ConfigStore, templates: TemplateCatalog, previous: LabSettings | None
    ) -> None:
        """The simulated plant as the lab's site, battery and devices, all in automatic mode."""
        settings = self._state.settings
        real = self.main.site
        assert real is not None
        pv = [PvArray(name="PV", power=EntityRef(entity_id=PV_ID))]
        if real.pv:
            # One sensor for all arrays; the largest one's tilt and direction are close enough.
            largest = max(real.pv, key=lambda a: a.kwp or 0.0)
            kwp: float | None = sum(a.kwp or 0.0 for a in real.pv)
            if not 0 < (kwp or 0.0) <= MAX_KWP:
                kwp = None  # the sum can exceed what one array may have (Wp typed as kWp)
            pv = [largest.model_copy(update={"power": EntityRef(entity_id=PV_ID), "kwp": kwp})]
        await config.put_site(
            SiteConfig(
                grid=GridConfig(
                    power=EntityRef(entity_id=GRID_ID),
                    import_limit_w=real.grid.import_limit_w or DEFAULT_IMPORT_LIMIT_W,
                ),
                pv=pv,
                battery=BatteryConfig(
                    power=EntityRef(entity_id=BATTERY_ID), soc=EntityRef(entity_id=SOC_ID)
                ),
                house=EntityRef(entity_id=HOUSE_ID),
            )
        )
        size: dict[str, float] = {
            "capacity_wh": settings.capacity_wh,
            "max_charge_w": settings.max_charge_w,
            "max_discharge_w": settings.max_discharge_w,
            "reserve_pct": settings.min_soc_pct,
        }
        before = await config.get("battery")
        if isinstance(before, BatterySettings) and before.model is not None:
            # A running lab: only the size changes, the rest was set by the user in the lab.
            kept = before.model.model_dump()
            if previous is not None and previous.min_soc_pct == settings.min_soc_pct:
                # The reserve set on the lab's own goals page is not touched by another size.
                size["reserve_pct"] = before.model.reserve_pct
            if before.model.max_soc_pct <= size["reserve_pct"]:
                kept["max_soc_pct"] = 100.0
            body = before.model_dump() | {"model": kept | size}
            await config.put("battery", BatterySettings.model_validate(body))
        else:
            await config.put("battery", self._new_battery(size))
        before_devices = await config.get("devices")
        devices = self._devices(
            templates, before_devices.devices if isinstance(before_devices, DevicesConfig) else []
        )
        modes = await config.get("operation")
        # What the user set by hand in the lab stays; everything new starts in automatic mode.
        old = modes.device_modes if isinstance(modes, OperationConfig) else {}
        old_ids = (
            {d.name: d.id for d in before_devices.devices}
            if isinstance(before_devices, DevicesConfig)
            else {}
        )
        await config.put("devices", devices)
        # Last: a new battery or device falls back to shadow when it is stored.
        await config.put(
            "operation",
            OperationConfig(
                mode=modes.mode if isinstance(modes, OperationConfig) else OperatingMode.AUTOMATIC,
                battery_mode=(
                    modes.battery_mode
                    if isinstance(modes, OperationConfig)
                    else OperatingMode.AUTOMATIC
                ),
                device_modes={
                    d.id: old.get(old_ids.get(d.name, ""), OperatingMode.AUTOMATIC)
                    for d in devices.devices
                },
            ),
        )

    def _new_battery(self, size: dict[str, float]) -> BatterySettings:
        """The simulated battery with the strategy of the real one."""
        before = self.main.battery_config or BatterySettings()
        return BatterySettings(
            adapter_template_id="generic.battery",
            entities={
                "min_soc_number": EntityRef(entity_id=MIN_SOC_ID),
                "max_charge_number": EntityRef(entity_id=MAX_CHARGE_ID),
                "max_discharge_number": EntityRef(entity_id=MAX_DISCHARGE_ID),
                "grid_charge_number": EntityRef(entity_id=GRID_CHARGE_ID),
            },
            model=BatteryModel.model_validate(size | {"bms_drift_margin_pct": 0.0}),
            strategy=before.strategy,
            grid_charge=before.grid_charge,
            risk=before.risk,
            setpoint_measured=True,
        )

    def _devices(self, templates: TemplateCatalog, before: Iterable[DeviceConfig]) -> DevicesConfig:
        """One device per load; a load that was there before keeps its priority."""
        from suncore.sim.demo_config import instantiate_device  # noqa: PLC0415

        template = templates.get("generic.switch")
        assert isinstance(template, DeviceTemplate)
        rank = {d.name: d.priority for d in before}
        return DevicesConfig(
            devices=[
                instantiate_device(
                    template,
                    device_id=load_id(i),
                    name=load.name,
                    entities={
                        "switch": f"switch.sim_{load_id(i)}",
                        "power": f"sensor.sim_{load_id(i)}_power",
                    },
                    priority=rank.get(load.name, 10 * (len(rank) + i + 1)),
                    power_kind="measured",
                    nominal_w=load.power_w,
                )
                for i, load in enumerate(self._state.settings.loads)
            ]
        )

    async def _compare(self) -> LabComparison:
        """The days complete in both, since the lab last got another battery, load or tariff.

        Older days were another trial: adding them up would say nothing about the present one.
        """
        runtime, since = self.runtime, self._state.since
        if (
            runtime is None
            or since is None
            or runtime.timeseries is None
            or self.main.timeseries is None
        ):
            return LabComparison(0)
        tz = self.main.timezone()
        if self._state.changed is not None:
            since = max(since, self._state.changed)
        tariffs = await runtime.config.history("tariff")
        if tariffs:
            since = max(since, datetime.fromisoformat(tariffs[0].replaced_at))
        first = since.astimezone(tz).date() + timedelta(days=1)
        last = self.main.clock().astimezone(tz).date()
        lab = {
            r.day: r
            for r in await runtime.timeseries.day_summaries.between(first, last)
            if r.complete and r.cost_net is not None
        }
        pairs = [
            (r, lab[r.day])
            for r in await self.main.timeseries.day_summaries.between(first, last)
            if r.complete and r.cost_net is not None and r.day in lab
        ]
        if not pairs:
            return LabComparison(0)

        def cost(row: Any) -> float:
            return float(row.cost_net) - float(row.stored_value)

        return LabComparison(
            days=len(pairs),
            first=pairs[0][0].day,
            last=pairs[-1][0].day,
            real_cost=sum(cost(r) for r, _ in pairs),
            lab_cost=sum(cost(s) for _, s in pairs),
            lab_no_battery_cost=(
                sum(s.baseline_pv_only_cost or 0.0 for _, s in pairs)
                if all(s.baseline_pv_only_cost is not None for _, s in pairs)
                else None
            ),
            lab_charge_wh=sum(s.charge_wh for _, s in pairs),
            lab_discharge_wh=sum(s.discharge_wh for _, s in pairs),
            currency=pairs[-1][0].currency,
        )

    # --- lab.json -----------------------------------------------------------------------------

    def _load(self) -> LabState:
        path = self.data_dir / STATE_FILE
        try:
            return LabState.model_validate_json(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return LabState()
        except (OSError, ValidationError):
            log.warning("lab.state_unreadable", path=str(path))
            return LabState()

    def _save(self, **changes: object) -> None:
        self._state = self._state.model_copy(update=changes)
        self._write()

    def _save_level(self) -> None:
        if self._house is not None and self._house.soc_pct is not None:
            self._save(soc_pct=self._house.soc_pct)

    def _write(self) -> None:
        try:
            self.data_dir.mkdir(parents=True, exist_ok=True)
            part = self.data_dir / f"{STATE_FILE}.part"
            part.write_text(self._state.model_dump_json(), encoding="utf-8")
            part.replace(self.data_dir / STATE_FILE)
        except OSError:
            log.exception("lab.state_not_saved")

    async def _save_loop(self) -> None:
        while True:
            await asyncio.sleep(SAVE_INTERVAL_S)
            self._save_level()


__all__ = ["LAB_DIR", "LabService", "LabStores"]

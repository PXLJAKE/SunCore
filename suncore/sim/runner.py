# SPDX-License-Identifier: Apache-2.0
"""The closed-loop scenario runner: the full stack in simulated time (Phase 3 WP8).

:class:`ScenarioRunner` plays a scenario file against

* a :class:`~suncore.sim.fake_ha.FakeHAConnection` (house, devices with physics, faults, manual
  user events, the verified write services, delayed pushes with contexts),
* a :class:`~suncore.sim.stack.ControlStack` (entity cache, real drivers, real power models, the
  real controller and the real safety gate, ``StaticModes`` with the devices in automatic),
* a :class:`VirtualTime` that owns the clock: every ``sleep`` (the gate's settle wait, the 2 s
  of the LG integration, the service flood floor) waits on *simulated* time, so a run takes
  milliseconds of CPU and nothing ever sleeps or touches the network.

Per scenario step (``scenario.step_s`` = the controller tick): advance virtual time to the step
(firing delayed pushes, manual events and woken sleepers in time order), step the house, let the
listeners (cache, override observation) run, then start a tick as a task - a tick may block on
simulated time (a release waits for the device), so it overlaps the following time advance like the
real loop does; a step whose previous tick is still running is skipped.

Evidence (:class:`RunResult`) is taken from the *physical* devices and Home Assistant's entity log,
not from the gate's own opinion: switch counts and hold times from the devices' on/off state,
import from the house balance, the gate's decisions for the "why".

Reuse for the demo (WP9): :func:`build_device_configs` turns a scenario's device list into
``DeviceConfig`` objects through the real templates; :class:`~suncore.sim.stack.ControlStack` is the
composition; :class:`VirtualTime` is only needed for tests.
"""

from __future__ import annotations

import asyncio
import contextlib
import itertools
import math
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Final

from suncore.app.control import BatteryWiring, InverterWiring, PlanProvider
from suncore.app.programs import ProgramJobBook
from suncore.core.battery import (
    BATTERY_ASSET_ID,
    BatteryModel,
    BatterySettings,
    ModbusLink,
    effective_reserve_pct,
)
from suncore.core.config import GoalsConfig, InverterConfig, InverterModbusLink
from suncore.core.control import ControlSettings
from suncore.core.decisions import (
    Action,
    Decision,
    DecisionKind,
    OperatingMode,
    PowerSetpointAction,
    ReleaseAction,
    StepAction,
    SwitchAction,
)
from suncore.core.devices import DeviceConfig, step_power_w
from suncore.core.flex import EvState
from suncore.core.identity import battery_identity_token
from suncore.core.inverter import INVERTER_ASSET_ID
from suncore.core.site import EntityRef, SiteConfig
from suncore.ha.connection import RateLimiter
from suncore.safety.modes import StaticModes
from suncore.safety.runtime import MemoryRuntimeStore, RuntimeStore
from suncore.sim.demo_devices import sim_price
from suncore.sim.devices import SimClimate, SimDevice, SimHeatPump, SimLoadpoint, SimWaterHeater
from suncore.sim.fake_evcc import FakeEvccBus
from suncore.sim.fake_ha import (
    BACKUP_ID,
    PARA14A_BINARY_ID,
    PARA14A_POWER_ID,
    FakeHAConnection,
    demo_site_config,
)
from suncore.sim.inverter import MODBUS_HUB, MODBUS_SLAVE, SimInverter
from suncore.sim.limiter import SimExportLimiter
from suncore.sim.scenario import Scenario, SimDeviceSpec
from suncore.sim.stack import ControlStack
from suncore.templates import BatteryTemplate, DeviceTemplate, InverterTemplate, TemplateCatalog

SETTLE_ROUNDS: Final = 6
"""Event-loop rounds that let woken tasks run until they block again."""


# --- virtual time ------------------------------------------------------------------------


class VirtualTime:
    """The simulated clock and every sleeper waiting on it."""

    def __init__(self, start: datetime) -> None:
        if start.tzinfo is None:
            msg = "start must be timezone-aware"
            raise ValueError(msg)
        self.start = start
        self.now = start
        self._waiters: list[tuple[datetime, int, asyncio.Future[None]]] = []
        self._seq = 0

    def clock(self) -> datetime:
        return self.now

    def monotonic(self) -> float:
        return (self.now - self.start).total_seconds()

    async def sleep(self, seconds: float) -> None:
        """Wait ``seconds`` of simulated time (returns at once for ``<= 0``)."""
        if seconds <= 0:
            await asyncio.sleep(0)
            return
        future: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        self._seq += 1
        self._waiters.append((self.now + timedelta(seconds=seconds), self._seq, future))
        self._waiters.sort(key=lambda w: (w[0], w[1]))
        await future

    @staticmethod
    async def settle() -> None:
        """Let every ready task run until it blocks (on simulated time or on nothing)."""
        for _ in range(SETTLE_ROUNDS):
            await asyncio.sleep(0)

    def next_wake(self) -> datetime | None:
        self._waiters = [w for w in self._waiters if not w[2].done()]
        return self._waiters[0][0] if self._waiters else None

    async def advance_to(
        self,
        target: datetime,
        *,
        events: Callable[[], datetime | None] | None = None,
        run_events: Callable[[datetime], None] | None = None,
    ) -> None:
        """Move to ``target``, firing sleepers and ``run_events`` (device events) in time order."""
        while True:
            candidates = [t for t in (self.next_wake(), events() if events else None) if t]
            nxt = min(candidates, default=None)
            if nxt is None or nxt > target:
                break
            self.now = max(self.now, nxt)
            if run_events is not None:
                run_events(self.now)
            while self._waiters and self._waiters[0][0] <= self.now:
                _, _, future = self._waiters.pop(0)
                if not future.done():
                    future.set_result(None)
            await self.settle()
        self.now = max(self.now, target)
        await self.settle()


# --- device configs from a scenario ------------------------------------------------------


def _merge(base: dict[str, Any], override: Mapping[str, Any]) -> dict[str, Any]:
    """Overrides on top of the template defaults; ``power_model`` is replaced as a whole."""
    out = dict(base)
    for key, value in override.items():
        if key == "power_model":
            out[key] = dict(value)
        elif isinstance(value, Mapping) and isinstance(out.get(key), dict):
            out[key] = _merge(out[key], value)
        else:
            out[key] = value
    return out


def build_device_config(
    template: DeviceTemplate, spec: SimDeviceSpec, device: SimDevice
) -> DeviceConfig:
    """A ``DeviceConfig`` from the template defaults, the simulated device's entities and the
    scenario's ``control`` overrides (what the wizard would store)."""
    d = template.defaults
    base: dict[str, Any] = {
        "id": spec.id,
        "template_id": template.id,
        "name": spec.name or spec.id.replace("_", " ").title(),
        "kind": template.device_kind.value,
        "entities": {role: {"entity_id": e} for role, e in device.roles().items()},
        "power_model": d.power_model.model_dump(mode="json", exclude_none=True),
        "control": d.control.model_dump(mode="json", exclude_none=True),
        "priority": 0,
        "min_run_s": d.min_run_s,
        "min_pause_s": d.min_pause_s,
        "max_switches_per_hour": d.max_switches_per_hour,
        "hysteresis_w": d.hysteresis_w,
        "hysteresis_delay_s": d.hysteresis_delay_s,
        "settle_s": d.settle_s,
        "comfort": d.comfort.model_dump(mode="json") if d.comfort else None,
    }
    if d.ev is not None:
        base["ev"] = d.ev.model_dump(mode="json", exclude_none=True)
    if d.program is not None:
        base["program"] = d.program.model_dump(mode="json", exclude_none=True)
    if d.thermal is not None:  # PR 6-K: heat pumps carry their thermal options
        base["thermal"] = d.thermal.model_dump(mode="json", exclude_none=True)
    return DeviceConfig.model_validate(_merge(base, spec.control))


def build_device_configs(
    scenario: Scenario, catalog: TemplateCatalog, devices: Mapping[str, SimDevice]
) -> list[DeviceConfig]:
    """The controlled devices of ``scenario`` (those with a ``template``)."""
    configs: list[DeviceConfig] = []
    for spec in scenario.devices:
        if spec.template is None:
            continue
        template = catalog.get(spec.template)
        if not isinstance(template, DeviceTemplate):
            msg = f"scenario {scenario.name!r}: {spec.template!r} is not a device template"
            raise TypeError(msg)
        configs.append(build_device_config(template, spec, devices[spec.id]))
    return configs


# --- evidence ----------------------------------------------------------------------------


def turns_on(action: Action, device: DeviceConfig) -> bool | None:
    """Whether an accepted action switches the device on (``True``) or off (``False``)."""
    match action:
        case SwitchAction(on=on):
            return on
        case StepAction(step=step):
            return (step_power_w(device.control, step) or 0.0) > 0
        case PowerSetpointAction(power_w=power):
            return power > 0
    return None


@dataclass(slots=True)
class StepLog:
    """The house and device state of one scenario step."""

    t: datetime
    grid_w: float
    pv_w: float
    battery_w: float
    soc_pct: float
    devices_w: float
    true_soc_pct: float | None = None
    """The battery's true SoC (BMS drift; ``None`` without the inverter model)."""
    island: bool = False
    unserved_w: float = 0.0
    curtailed_w: float = 0.0
    """PV the inverter's limit curtailed (PR 6-G)."""


@dataclass(slots=True)
class DeviceLog:
    """One device over the run (sampled at every scenario step)."""

    power_w: list[float] = field(default_factory=list)
    on: list[bool] = field(default_factory=list)
    setpoint_c: list[float | None] = field(default_factory=list)
    temp_c: list[float | None] = field(default_factory=list)
    estimate_w: list[float | None] = field(default_factory=list)
    """The controller's power estimate (``None`` before its first tick / not controlled)."""
    estimate_uncertainty_w: list[float | None] = field(default_factory=list)
    held_until: list[datetime | None] = field(default_factory=list)
    """When the gate holds the device (a manual override is respected until), else ``None``."""


@dataclass(slots=True)
class RunResult:
    """What a run produced; the helpers answer the questions the scenario tests ask."""

    scenario: Scenario
    steps: list[StepLog]
    devices: dict[str, DeviceLog]
    configs: dict[str, DeviceConfig]
    decisions: list[Decision]
    skipped_ticks: int = 0

    @property
    def step_s(self) -> int:
        return self.scenario.step_s

    # --- energy ------------------------------------------------------------------------------

    def import_wh(self, start_s: float = 0.0, end_s: float | None = None) -> float:
        """Grid import in Wh between two offsets from the scenario start."""
        dt = self.step_s / 3600.0
        total = 0.0
        for i, log in enumerate(self.steps):
            t = i * self.step_s
            if t >= start_s and (end_s is None or t < end_s):
                total += max(0.0, log.grid_w) * dt
        return total

    def device_wh(self, device_id: str) -> float:
        return sum(self.devices[device_id].power_w) * self.step_s / 3600.0

    # --- switching ---------------------------------------------------------------------------

    def transitions(self, device_id: str) -> list[tuple[int, bool]]:
        """``(step index, on)`` for every physical on/off change after the first step."""
        series = self.devices[device_id].on
        return [(i, series[i]) for i in range(1, len(series)) if series[i] != series[i - 1]]

    def switches_in_window(self, device_id: str, window_s: float = 3600.0) -> int:
        """The largest number of physical switches in any sliding window."""
        times = [i * self.step_s for i, _ in self.transitions(device_id)]
        best = 0
        for index, start in enumerate(times):
            best = max(best, sum(1 for t in times[index:] if t < start + window_s))
        return best

    def release_times(self, device_id: str) -> list[datetime]:
        """When the gate released the device (emergency stop, watchdog, shutdown ...)."""
        return [
            d.ts for d in self.accepted(device_id) if isinstance(d.intent.action, ReleaseAction)
        ]

    def hold_violations(
        self,
        device_id: str,
        *,
        min_run_s: float,
        min_pause_s: float,
        tol_s: float,
        exempt: Sequence[datetime] = (),
    ) -> list[str]:
        """Physical on periods shorter than ``min_run_s`` / off periods shorter than
        ``min_pause_s`` (less ``tol_s``: the gate counts from the write, the device switches a
        few seconds later). A period that ends within ``tol_s`` of an ``exempt`` instant is
        not a violation: a *release* (emergency stop, watchdog trip, shutdown) is the safe
        direction and bypasses the protection times by design."""
        out: list[str] = []
        moves = self.transitions(device_id)
        for (i, on), (j, _) in itertools.pairwise(moves):
            held = (j - i) * self.step_s
            limit = min_run_s if on else min_pause_s
            ends = self.scenario.start + timedelta(seconds=j * self.step_s)
            if any(abs((ends - e).total_seconds()) <= tol_s for e in exempt):
                continue
            if held + tol_s < limit:
                out.append(f"{'on' if on else 'off'} for {held} s at step {i} (< {limit} s)")
        return out

    def accepted(self, device_id: str | None = None) -> list[Decision]:
        return [
            d
            for d in self.decisions
            if d.kind is DecisionKind.ACCEPTED
            and (device_id is None or d.intent.asset_id == device_id)
        ]

    def of_kind(self, kind: DecisionKind, device_id: str | None = None) -> list[Decision]:
        return [
            d
            for d in self.decisions
            if d.kind is kind and (device_id is None or d.intent.asset_id == device_id)
        ]

    def accepted_switches(self, device_id: str) -> int:
        """Accepted on/off transitions the gate recorded for ``device_id``."""
        config = self.configs[device_id]
        on = False
        count = 0
        for d in self.accepted(device_id):
            target = turns_on(d.intent.action, config)
            if target is not None and target != on:
                count += 1
                on = target
        return count


# --- the runner --------------------------------------------------------------------------


Action_ = Callable[["ScenarioRunner"], Awaitable[None]]


class ScenarioRunner:
    """Plays one scenario closed-loop; see the module docstring.

    Args:
        scenario: the scenario.
        catalog: the template catalogue (``load_templates(Path("templates"))``).
        global_mode: the global operating mode (devices carry their own).
        device_modes: per-device mode overrides (default: the scenario spec's ``mode``).
        settings: ``ControlSettings`` overrides on top of the scenario's.
        store: the runtime store (pass one to survive a simulated crash).
        configs: device configurations to control instead of the scenario's own ``devices``
            (the demo: ``suncore.sim.demo_config.demo_devices(catalog).devices`` on the default
            demo devices); their modes come from ``device_modes`` (default: shadow).
        plan_provider: ``now -> Plan`` the stack's controller reads once per tick (Phase 4 WP9;
            default: no plan, ``Plan.default()``).
    """

    def __init__(
        self,
        scenario: Scenario,
        catalog: TemplateCatalog,
        *,
        global_mode: OperatingMode = OperatingMode.AUTOMATIC,
        device_modes: Mapping[str, OperatingMode] | None = None,
        settings: Mapping[str, float | int] | None = None,
        store: RuntimeStore | None = None,
        configs: Sequence[DeviceConfig] | None = None,
        plan_provider: PlanProvider | None = None,
        import_price: Callable[[datetime], float | None] | None = None,
        export_price: Callable[[datetime], float | None] | None = None,
    ) -> None:
        self.scenario = scenario
        self.catalog = catalog
        self.plan_provider = plan_provider
        profile = scenario.prices.profile
        self.import_price: Callable[[datetime], float | None] = import_price or (
            lambda now: sim_price(now, profile)
        )
        # The sim's export price is the spot price (direct marketing: negative when it is).
        self.export_price: Callable[[datetime], float | None] = export_price or (
            lambda now: sim_price(now, profile)
        )
        self.vt = VirtualTime(scenario.start)
        self.evcc = FakeEvccBus(self.vt.clock)
        """PR 6-J: the fake evcc the simulated loadpoints publish to (no broker)."""
        self.limiter = RateLimiter(clock=self.vt.monotonic, sleep=self.vt.sleep)
        self.conn = FakeHAConnection(
            scenario,
            clock=self.vt.clock,
            sleep=self.vt.sleep,
            sim_clock=self.vt.clock,
            autorun=False,
            write_limiter=self.limiter,
        )
        self.settings = ControlSettings(
            tick_s=float(scenario.step_s), **{**scenario.control.settings, **dict(settings or {})}
        )
        self.store: RuntimeStore = store if store is not None else MemoryRuntimeStore()
        self._explicit_configs = list(configs) if configs is not None else None
        if self._explicit_configs is not None:
            device_mode_map = {
                c.id: (device_modes or {}).get(c.id, OperatingMode.SHADOW)
                for c in self._explicit_configs
            }
        else:
            device_mode_map = {
                spec.id: (device_modes or {}).get(spec.id, spec.mode)
                for spec in scenario.devices
                if spec.template is not None
            }
        battery_mode = (
            scenario.battery.mode if scenario.battery is not None else OperatingMode.SHADOW
        )
        inverter_mode = (
            scenario.inverter.mode if scenario.inverter is not None else OperatingMode.SHADOW
        )
        self.modes = StaticModes(
            global_mode, device_mode_map, battery=battery_mode, inverter=inverter_mode
        )
        self.decisions: list[Decision] = []
        self.stack: ControlStack | None = None
        self.configs: dict[str, DeviceConfig] = {}
        self._actions: list[tuple[int, Action_]] = []
        self._action_tasks: list[asyncio.Task[None]] = []
        self._tick_task: asyncio.Task[object] | None = None
        self._skipped = 0
        self._steps: list[StepLog] = []
        self._device_logs: dict[str, DeviceLog] = {}
        self._connected = False
        self.ev_states: dict[str, EvState] = {
            spec.id: EvState(
                device_id=spec.id,
                mode=spec.ev_mode,
                target=spec.ev_target,
                updated_at=scenario.start,
            )
            for spec in scenario.devices
            if spec.ev_mode is not None
        }
        """PR 6-I: the chargers' runtime EV state (``flex_state``); a test may change it."""
        self.programs = ProgramJobBook()
        """PR 6-L: the open program jobs (in memory; kept across a simulated restart)."""
        self.program_events: list[object] = []
        """PR 6-L: every program event of the run (``controller.programs.ProgramEvent``)."""

    # --- composition -------------------------------------------------------------------------

    @property
    def sim_devices(self) -> Mapping[str, SimDevice]:
        return self.conn.demo.devices.devices

    def loadpoints(self) -> dict[str, SimLoadpoint]:
        """The simulated evcc loadpoints of the scenario."""
        return {k: d for k, d in self.sim_devices.items() if isinstance(d, SimLoadpoint)}

    def new_stack(self) -> ControlStack:
        """A control stack on the running connection (also used for a simulated restart)."""
        sc = self.scenario
        cadences = self.conn.demo.devices.heartbeats()
        tz = sc.start.tzinfo
        assert tz is not None
        return ControlStack(
            self.conn,
            site=self.site_config(),
            devices=list(self.configs.values()),
            clock=self.vt.clock,
            sleep=self.vt.sleep,
            settings=self.settings,
            modes=self.modes,
            store=self.store,
            tz=tz,
            goals=GoalsConfig(climate_before_export=sc.control.climate_before_export),
            import_limit_w=sc.control.import_limit_w,
            reserve_soc_pct=sc.control.reserve_soc_pct,
            cadences=cadences,
            decisions=self.decisions,
            plan_provider=self.plan_provider,
            battery=self.battery_wiring(),
            ev_states=self.ev_states.get,
            programs=self.programs,
            on_program_event=self.program_events.append,
            evcc=self.evcc if self.loadpoints() else None,
            inverter=self.inverter_wiring(),
        )

    def site_config(self) -> SiteConfig:
        """The simulator's site with the scenario's grid connection (PR 6-F)."""
        site = demo_site_config()
        if not self.scenario.control.site_battery:
            site = site.model_copy(update={"battery": None})
        grid = self.scenario.grid
        if grid is None:
            return site
        body = site.grid.model_dump(mode="json", exclude_none=True)
        body["import_limit_w"] = self.scenario.control.import_limit_w
        body["peak_shaving"] = grid.peak_shaving.model_dump(mode="json")
        if grid.para14a:
            signal = PARA14A_BINARY_ID if grid.para14a_signal_kind == "binary" else PARA14A_POWER_ID
            body.update(
                para14a=True,
                para14a_signal={"entity_id": signal},
                para14a_signal_kind=grid.para14a_signal_kind,
                para14a_limit_w=grid.para14a_limit_w,
            )
        if grid.export_limit_w is not None:
            body["export_limit_w"] = grid.export_limit_w
        body["zero_export"] = grid.zero_export
        body["export_dynamic"] = grid.export_dynamic
        if grid.backup:
            body["backup"] = {
                "entity_id": BACKUP_ID,
                "island_states": ["island"],
                "keep_devices": list(grid.keep_devices),
            }
        return site.model_copy(update={"grid": type(site.grid).model_validate(body)})

    @property
    def inverter(self) -> SimInverter | None:
        house = self.conn._house
        return None if house is None else house.inverter

    def battery_settings(self) -> BatterySettings | None:
        """What the wizard would store for the scenario's battery (``None`` = observe only)."""
        control, inverter = self.scenario.battery, self.scenario.house.inverter
        if control is None or inverter is None:
            return None
        b = self.scenario.house.battery
        template_id = {
            "generic": "generic.battery",
            "kostal_plenticore": "kostal.plenticore",
            "kostal_modbus": "kostal.plenticore_g3_modbus",
            "battery_control": "kostal.plenticore_battery_control",
        }[inverter.adapter]
        sim = self.inverter
        assert sim is not None
        return BatterySettings.model_validate(
            {
                "adapter_template_id": template_id,
                "entities": {r: {"entity_id": e} for r, e in sim.roles().items()},
                "model": BatteryModel(
                    capacity_wh=b.capacity_wh,
                    max_charge_w=b.max_charge_w,
                    max_discharge_w=b.max_discharge_w,
                    reserve_pct=control.reserve_pct,
                    bms_drift_margin_pct=control.bms_drift_margin_pct,
                    max_soc_pct=control.max_soc_pct,
                ),
                "grid_charge": control.grid_charge,
                "fallback_measured": control.fallback_measured,
                "setpoint_measured": control.setpoint_measured,
                "modbus": ModbusLink(
                    hub=MODBUS_HUB,
                    slave=MODBUS_SLAVE,
                    byte_order=inverter.byte_order,
                    heartbeat_s=control.heartbeat_s,
                    fallback_timeout_s=control.fallback_timeout_s,
                    setpoint_timeout_s=control.setpoint_timeout_s,
                )
                if inverter.adapter == "kostal_modbus"
                else None,
            }
        )

    def battery_wiring(self) -> BatteryWiring | None:
        settings = self.battery_settings()
        if settings is None or settings.model is None:
            return None
        assert settings.adapter_template_id is not None
        template = self.catalog.get(settings.adapter_template_id)
        assert isinstance(template, BatteryTemplate)
        site = demo_site_config()
        identity = battery_identity_token(settings, site)
        assert identity is not None
        return BatteryWiring(
            settings=settings,
            spec=template.adapter_spec(),
            identity=identity,
            reserve_pct=effective_reserve_pct(site.battery, settings.model),
            policy=settings.grid_charge,
            import_price=self.import_price,
        )

    @property
    def export_limiter(self) -> SimExportLimiter | None:
        house = self.conn._house
        return None if house is None else house.limiter

    def inverter_config(self) -> InverterConfig | None:
        """What the wizard would store for the scenario's inverter limit (``None`` = none)."""
        control, params = self.scenario.inverter, self.scenario.house.export_limiter
        if control is None or params is None:
            return None
        limiter = self.export_limiter
        assert limiter is not None
        config = InverterConfig(
            adapter=params.adapter,
            capability=limiter.capability,
            limit_entity=EntityRef(entity_id=limiter.limit_entity),
            nominal_ac_w=params.nominal_ac_w,
            enforce_static=control.enforce_static,
            modbus=InverterModbusLink(
                hub=MODBUS_HUB, slave=MODBUS_SLAVE, heartbeat_s=control.heartbeat_s
            )
            if params.adapter == "kostal_modbus"
            else None,
        )
        if not control.verified:
            return config
        # PR 7-J: a verified limit is bound to the identity the test ran against.
        return config.model_copy(
            update={"limit_verified": True, "verified_identity": config.identity_token()}
        )

    def inverter_wiring(self) -> InverterWiring | None:
        config = self.inverter_config()
        if config is None:
            return None
        template_id = {
            "generic_number": "generic.inverter_limit",
            "kostal_rest": "kostal.plenticore_power_limit",
            "kostal_modbus": "kostal.plenticore_g3_modbus_limit",
        }[config.adapter]
        template = self.catalog.get(template_id)
        assert isinstance(template, InverterTemplate)
        identity = config.identity_token()
        assert identity is not None
        return InverterWiring(
            config=config,
            spec=template.adapter_spec(),
            identity=identity,
            export_price=self.export_price,
        )

    def inverter_decisions(self) -> list[Decision]:
        return [d for d in self.decisions if d.intent.asset_id == INVERTER_ASSET_ID]

    def battery_decisions(self) -> list[Decision]:
        return [d for d in self.decisions if d.intent.asset_id == BATTERY_ASSET_ID]

    async def start(self) -> None:
        if self._connected:
            return
        await self.conn.connect()
        self._connected = True
        for loadpoint in self.loadpoints().values():
            loadpoint.attach(self.evcc, self._grid_w)
        configs = (
            self._explicit_configs
            if self._explicit_configs is not None
            else build_device_configs(self.scenario, self.catalog, self.sim_devices)
        )
        self.configs = {c.id: c for c in configs}
        self._device_logs = {k: DeviceLog() for k in self.sim_devices}
        self.stack = self.new_stack()
        for spec in self.scenario.devices:
            for job in spec.jobs:
                self.at(job.arm_at_s, self._arm(spec.id, job.deadline_s))
        await self.stack.start()
        await self.vt.settle()

    def _arm(self, device_id: str, deadline_s: int) -> Action_:
        async def arm(runner: ScenarioRunner) -> None:
            deadline = runner.scenario.start + timedelta(seconds=deadline_s)
            await runner.programs.arm(runner.configs[device_id], deadline, now=runner.vt.clock())

        return arm

    def _grid_w(self) -> float:
        """The site's grid power of the previous step (what evcc's meter shows), + = import."""
        house = self.conn._house_state
        return 0.0 if house is None else house.grid_w

    # --- scheduling --------------------------------------------------------------------------

    def at(self, at_s: float, action: Action_) -> None:
        """Run ``await action(runner)`` at the first step at or after ``at_s`` (as a task:
        it may wait on simulated time)."""
        self._actions.append((math.ceil(at_s / self.scenario.step_s), action))
        self._actions.sort(key=lambda a: a[0])

    async def restart(self) -> ControlStack:
        """Replace the stack by a fresh one on the same store and connection (after a crash)."""
        stack = self.new_stack()
        await stack.start()  # recover() releases what the crash left under control
        self.stack = stack  # only now does the loop tick the new stack
        return stack

    # --- running -----------------------------------------------------------------------------

    def _record(self, state_time: datetime) -> None:
        house = self.conn._house_state
        assert house is not None
        self._steps.append(
            StepLog(
                state_time,
                house.grid_w,
                house.pv_w,
                house.battery_w,
                house.soc_pct,
                house.devices_w,
                house.true_soc_pct,
                house.island,
                house.unserved_w,
                house.curtailed_w,
            )
        )
        for device_id, device in self.sim_devices.items():
            log = self._device_logs[device_id]
            log.power_w.append(device.power_w())
            log.on.append(device.is_on())
            setpoint = device.setpoint_c if isinstance(device, SimClimate) else None
            if isinstance(device, SimClimate):
                temp: float | None = device.temp_c
            elif isinstance(device, SimWaterHeater | SimHeatPump):
                temp = device.temp_c
            else:
                temp = None
            if isinstance(device, SimClimate) and not device.is_on():
                setpoint = None
            log.setpoint_c.append(setpoint)
            log.temp_c.append(temp)
            estimate = self.stack.estimates.get(device_id) if self.stack is not None else None
            runtime = self.stack.gate.runtime_of(device_id) if self.stack is not None else None
            held = runtime is not None and runtime.is_held(state_time)
            log.held_until.append(runtime.override_until if held and runtime else None)
            log.estimate_w.append(None if estimate is None else estimate.value_w)
            log.estimate_uncertainty_w.append(None if estimate is None else estimate.uncertainty_w)

    async def _advance_to(self, when: datetime) -> None:
        await self.vt.advance_to(
            when, events=self.conn.next_event_time, run_events=self.conn.run_events_until
        )

    async def step(self, index: int) -> None:
        """Run scenario step ``index`` (0 is the connect state)."""
        when = self.scenario.start + timedelta(seconds=index * self.scenario.step_s)
        await self._advance_to(when)
        if index > 0 and not self.conn.advance():
            msg = "the scenario ended"
            raise RuntimeError(msg)
        await self.vt.settle()
        self._record(when)
        while self._actions and self._actions[0][0] <= index:
            _, action = self._actions.pop(0)
            self._action_tasks.append(asyncio.ensure_future(action(self)))
        stack = self.stack
        if stack is not None and not stack.stopped:
            if self._tick_task is None or self._tick_task.done():
                self._tick_task = asyncio.ensure_future(stack.tick())
            else:
                self._skipped += 1
        await self.vt.settle()

    async def run(self, duration_s: float | None = None) -> RunResult:
        """Play the scenario (or its first ``duration_s``) and return the evidence."""
        await self.start()
        steps = self.scenario.steps
        if duration_s is not None:
            steps = min(steps, int(duration_s // self.scenario.step_s))
        for index in range(steps):
            await self.step(index)
        return await self.finish()

    async def finish(self) -> RunResult:
        """Let the work in flight complete (simulated time keeps moving), then collect."""
        end = self.vt.now
        for _ in range(60):
            pending = [t for t in (self._tick_task, *self._action_tasks) if t and not t.done()]
            if not pending and self.vt.next_wake() is None and self.conn.next_event_time() is None:
                break
            end += timedelta(seconds=1)
            await self._advance_to(end)
        for task in (self._tick_task, *self._action_tasks):
            if task is not None and not task.done():
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await task
        for task in (self._tick_task, *self._action_tasks):
            if task is not None and task.done() and not task.cancelled() and task.exception():
                raise task.exception()  # type: ignore[misc]
        return self.result()

    def result(self) -> RunResult:
        return RunResult(
            scenario=self.scenario,
            steps=self._steps,
            devices=self._device_logs,
            configs=self.configs,
            decisions=self.decisions,
            skipped_ticks=self._skipped,
        )

    async def close(self) -> None:
        stack = self.stack
        if stack is not None and not stack.stopped:
            await stack.crash()
        await self.conn.close()


__all__ = [
    "DeviceLog",
    "RunResult",
    "ScenarioRunner",
    "StepLog",
    "VirtualTime",
    "build_device_config",
    "build_device_configs",
    "turns_on",
]

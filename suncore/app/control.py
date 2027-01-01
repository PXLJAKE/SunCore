# SPDX-License-Identifier: Apache-2.0
"""The control stack: cache, drivers, power models, controller, gate and watchdog on one connection.

This is the composition both the production runtime (``suncore.app.runtime``) and the closed-loop
simulator (``suncore.sim.stack``, the demo and the scenario runner) use (Phase 3 WP9; the
simulator's ``ControlStack`` of WP8 was generalised here instead of being duplicated). It wires

* an :class:`~suncore.ha.cache.EntityCache` (the runtime's own, or a private one) with per-entity
  maximum ages for slow sensors, whose update feed also drives ``gate.observe`` for the devices'
  control entities with the state's context id (override detection);
* one real driver per device (``create_driver(write=<the connection's write capability>,
  states=<entity cache>)``, built through :func:`suncore.safety.wiring.build_actuators` so this
  module never names the write capability, boundary rule 3) and one real power model
  (``create_power_model``), restored from and saved to the ``PowerModelStateStore`` when given;
* the real :class:`~suncore.controller.Controller` / ``ControllerLoop`` and the real
  :class:`~suncore.safety.gate.SafetyGate` with its watchdog, the injected mode provider and
  runtime store;
* the connection life cycle: ``gate.recover()`` after the first successful connect (never before),
  ``connection_lost`` / ``connection_restored`` from the state listener, ``loop.close()`` before
  ``gate.shutdown()`` on stop.

:meth:`ControlStack.tick` is one controller tick in the order documented in
``suncore.controller.loop``. While the connection is lost it does nothing: no device check, no
release, no controller step (a release cannot succeed without Home Assistant, and trying it every
tick logged a failed decision per device per tick for the whole outage; the watchdog is already in
its safe state through ``gate.connection_lost()``). :meth:`run` is the periodic driver; time is
injected twice (``clock`` = the now, ``sleep`` = the gate's settle wait and the tick period), so the
simulator runs it in virtual time and the demo in accelerated time. A tick may *block* on time (a
release waits for the device's service call), so :meth:`run` starts the next tick only when the
previous one has finished.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections import deque
from collections.abc import Awaitable, Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, tzinfo
from typing import Final, cast

import structlog

from suncore.app.grid import GridMonitor
from suncore.app.programs import ProgramJobBook
from suncore.app.verification import REASON_RUNNING as REASON_VERIFY_RUNNING
from suncore.app.verification import InverterVerification
from suncore.controller import (
    CallableQuantiser,
    Controller,
    ControllerInputs,
    ControllerLoop,
    DeviationEvent,
)
from suncore.controller.battery import BatteryControlInputs
from suncore.controller.export import ExportControlInputs
from suncore.controller.grid import GridInputs, resolve_grid_inputs
from suncore.controller.loop import TickResult
from suncore.controller.programs import ProgramEvent
from suncore.controller.reasons import (
    BATTERY_MANUAL_CANCELLED,
    BATTERY_MANUAL_DONE,
    BATTERY_MANUAL_OVERRIDDEN,
    BATTERY_MANUAL_STOPPED,
    BATTERY_MANUAL_TIME,
    BATTERY_MANUAL_UNSUPPORTED,
)
from suncore.core.balance import FlowSnapshot, compute_flows
from suncore.core.battery import (
    BATTERY_ASSET_ID,
    BatteryAction,
    BatteryCapability,
    BatterySettings,
    GridChargePolicy,
    ManualCharge,
    ManualChargeRequest,
    PhaseGuard,
)
from suncore.core.battery_adapter import PHASE_CURRENT_ROLES, BatteryAdapterSpec
from suncore.core.config import GoalsConfig, InverterConfig
from suncore.core.control import (
    TEMPERATURE_ROLE,
    ControlSettings,
    DeviceState,
    Plan,
    PowerEstimate,
    has_heat_limit,
)
from suncore.core.controlstate import (
    BatteryControlState,
    ControlState,
    DeviceControlState,
    InverterControlState,
    ManualChargeRefusedError,
    SiteControlState,
)
from suncore.core.decisions import (
    Action,
    Decision,
    InverterLimitAction,
    OperatingMode,
    Origin,
    Reason,
)
from suncore.core.devices import ChargerControl, DeviceConfig, LoadpointControl, control_roles
from suncore.core.flex import EV_MODE_DEFAULT, EvMode, EvState, EvTarget
from suncore.core.grid import GridState, static_export_limit_w
from suncore.core.identity import identity_token
from suncore.core.inverter import INVERTER_ASSET_ID, InverterAdapterSpec
from suncore.core.measurements import (
    SITE_BATTERY_W,
    SITE_GRID_W,
    SITE_HOUSE_W,
    SITE_PV_W,
    SITE_SOC_PCT,
    device_on_key,
    device_power_key,
    device_temperature_key,
)
from suncore.core.signals import Quality, Sample
from suncore.core.site import SiteConfig
from suncore.devices.battery import BatteryDriver, create_battery_driver
from suncore.devices.battery.generic import REASON_FOREIGN_CONTROL
from suncore.devices.battery.kostal_modbus import REASON_SETPOINT_SETTLING
from suncore.devices.drivers import (
    ClimateDriver,
    NumberDriver,
    NumberSetpointDriver,
    WaterHeaterDriver,
    create_driver,
)
from suncore.devices.drivers.charger import ChargerDriver
from suncore.devices.evcc import EvccBus, EvccEvents
from suncore.devices.inverter import InverterDriver, create_inverter_driver
from suncore.devices.power import create_power_model, restore_power_model
from suncore.devices.power.common import PowerEstimator
from suncore.ha.cache import EntityCache
from suncore.ha.connection import (
    ConnectionState,
    EntityState,
    EntityUpdate,
    HAConnection,
    Unsubscribe,
)
from suncore.safety.battery import BatteryGateConfig, BatteryWatch
from suncore.safety.gate import (
    REASON_EMERGENCY_STOP,
    REASON_ORPHANED,
    REASON_OVERRIDE_HELD,
    REASON_RELEASE_PENDING,
    REASON_SHADOW_MODE,
    DecisionSink,
    SafetyGate,
)
from suncore.safety.inverter import InverterGateConfig
from suncore.safety.modes import ModeProvider
from suncore.safety.runtime import MemoryRuntimeStore, RuntimeStore
from suncore.safety.watchdog import SITE_SCOPE, Fault, ScopeState, Watchdog
from suncore.safety.wiring import StatefulActuator, WriterFn, build_actuator, build_actuators
from suncore.storage import PowerModelStateStore

log = structlog.get_logger(__name__)

DEFAULT_POWER_SAVE_INTERVAL_S: Final = 300.0
"""The learned power models are saved this often (and on shutdown)."""
DEVIATION_HISTORY: Final = 100
HA_STATE_RUNNING: Final = "RUNNING"
"""``get_config`` ``state`` of a Home Assistant that has finished starting (``CoreState.running``;
the other values are ``NOT_RUNNING``, ``STARTING``, ``STOPPING``, ``FINAL_WRITE``, ``STOPPED``)."""
STARTUP_POLL_TIMEOUT_S: Final = 2.0
"""Longest wait for the answer to the start-up poll (never longer than a tick): the poll runs
inside the tick, ahead of the plausibility checks, and must not hold them up for the command
timeout of the connection (30 s)."""
BATTERY_FLOW_SEEN_W: Final = 1.0
"""A battery flow above this counts as a measured battery (E6, review 6-I H3)."""
CELSIUS: Final = "°C"
"""The only probe unit judged (HA ``UnitOfTemperature.CELSIUS``); °F counts as unknown."""

DeviceActuator = StatefulActuator
"""What ``create_driver`` returns, structurally: the gate's actuator plus ``device_state``."""

StateChangeListener = Callable[[], None]
PlanProvider = Callable[[datetime], Plan]
"""``now -> plan`` for the tick (the planner runtime's ``active_plan``)."""
MeasurementSink = Callable[[datetime, Mapping[str, float | None]], None]
"""Receives ``(tick time, {measurement key: value or None})`` after every tick."""


def probe_temperature_c(cache: EntityCache, device: DeviceConfig) -> float | None:
    """The reading of a thermal device's ``temperature`` probe for ``core.control.heat_capped``.

    Only a fresh, numeric reading in °C counts; anything else is ``None`` (= a full tank for the
    controller and the gate). The drivers do not read the probe: it is not part of the control,
    and only the cache knows its age.
    """
    ref = device.entities.get(TEMPERATURE_ROLE)
    if ref is None:
        return None
    entry = cache.get(ref.entity_id)
    sample = cache.sample(ref.entity_id)
    if entry is None or sample is None or sample.quality is not Quality.OK:
        return None
    if entry.state.attributes.get("unit_of_measurement") != CELSIUS:
        return None
    return sample.value


ReserveProvider = Callable[[datetime], float | None]
"""``now -> battery reserve`` (%) with the live floors (ADR-0027), ``None`` = no reserve."""

PriceProvider = Callable[[datetime], float | None]
"""``now -> live import price`` (currency/kWh) for the battery's grid-charge policy."""


def _no_price(_: datetime) -> float | None:
    return None


@dataclass(frozen=True, slots=True)
class BatteryWiring:
    """The battery as a controlled asset (Phase 4 WP10): what the runtime hands the stack.

    ``identity`` is ``core.identity.battery_identity_token``, ``reserve_pct``
    ``core.battery.effective_reserve_pct`` and ``policy`` ``core.config.
    effective_grid_charge_policy`` - all computed by the runtime from the configuration.
    """

    settings: BatterySettings
    spec: BatteryAdapterSpec
    identity: str
    reserve_pct: float | None
    policy: GridChargePolicy = field(default_factory=GridChargePolicy)
    import_price: PriceProvider = _no_price


@dataclass(frozen=True, slots=True)
class InverterWiring:
    """The inverter limit as a controlled asset (PR 6-G): what the runtime hands the stack.

    ``identity`` is ``InverterConfig.identity_token()``; ``export_price`` the live export price
    (currency/kWh) for the dynamic 0 W limit at negative prices (ADR-0018 decision 4).
    """

    config: InverterConfig
    spec: InverterAdapterSpec
    identity: str
    export_price: PriceProvider = _no_price


def grid_heartbeats(site: SiteConfig | None) -> tuple[tuple[str, ...], ...]:
    """The grid meter as one heartbeat group: the signals that must keep reporting.

    One signed sensor, or an import/export pair (alive while either side reports).
    """
    if site is None:
        return ()
    grid = site.grid
    ids = tuple(r.entity_id for r in (grid.power, grid.import_power, grid.export_power) if r)
    return (ids,) if ids else ()


class ControlStack:
    """Cache, drivers, power models, controller, gate and watchdog on one connection.

    Args:
        connection: the Home Assistant connection (real, or the simulator's fake). Its write
            capability, if any, goes to the drivers through ``safety.wiring``.
        site: the site configuration (grid, PV, battery, house entities); ``None`` while none is
            stored (nothing to balance: the stack only keeps the gate, e.g. for the emergency stop).
        devices: the controlled devices.
        clock: the injected now (timezone-aware).
        sleep: the gate's settle wait and the tick period (virtual or accelerated time).
        settings: controller and safety settings.
        modes: the operating-mode provider.
        store: the runtime store (kept across a simulated crash; default in memory).
        tz: the site time zone (override resume time is local time).
        goals: the user's goals.
        import_limit_w: ``grid.import_limit_w`` of the site, if any.
        reserve_soc_pct: the battery reserve guard (``battery.min_soc_pct``), if any.
        cadences: entity id -> expected update period in seconds of the power-model sensors
            (``suncore.app.cadence``); sets the entity cache's maximum age and the watchdog's
            staleness judgement.
        decisions: if given, every decision of the gate is appended to it (simulator evidence);
            without ``decisions`` and ``sink`` the stack keeps its own list.
        sink: receives every decision of the gate (the decision log).
        cache: the entity cache to read (the runtime's); ``None`` = a private one that this
            stack feeds itself.
        power_store: persists the learned power-model state; ``None`` = not persisted.
        power_save_interval_s: how often the power models are saved.
        attach: subscribe to the connection in :meth:`start`; the runtime passes ``False`` and
            forwards the events (:meth:`on_update`, :meth:`on_state`) after it fed the cache.
        after_handover: this stack replaces one stopped by :meth:`handover` (a configuration
            change): releases that stack deferred for a protection time stay deferred
            (``gate.recover(after_handover=True)``).
        predecessor: the gate of the replaced stack: devices it could not release (removed or
            re-mapped while Home Assistant was down) are released with its actuators.
        on_measurements: called after every tick with the tick time and the site and device
            measurements of that tick (``suncore.core.measurements`` keys; ``None`` = no valid
            value). Synchronous and cheap by contract; an exception is logged and swallowed -
            recording can never disturb the control loop.
        plan_provider: ``now -> Plan`` read once per tick (``PlanningService.active_plan``); without
            it the plan given to :meth:`set_plan` (default ``Plan.default()``) is used.
        evcc: the MQTT side of the evcc loadpoints (PR 6-J, ``suncore.app.evcc_link``); ``None`` =
            no broker link (a loadpoint then reports its state unavailable and is never written).
        ev_states: ``device id -> EvState | None`` - the runtime EV mode and target of a charger
            (``flex_state``, PR 6-I); ``None`` or a missing state = the device's default mode.
        programs: the open program jobs (PR 6-L; the runtime's book persists to
            ``flex_state``); ``None`` = a private in-memory book.
        on_program_event: receives the controller's program events (start now, done, missed)
            after the tick; an exception is logged and swallowed.
        defer_recover: wait for :meth:`allow_recover` before ``gate.recover()`` (the runtime
            first learns Home Assistant's time zone, whose change would rebuild the stack in
            the middle of the recovery).
    """

    def __init__(  # noqa: PLR0915 - the composition root of the control layer
        self,
        connection: HAConnection,
        *,
        site: SiteConfig | None,
        devices: Sequence[DeviceConfig],
        clock: Callable[[], datetime],
        sleep: Callable[[float], Awaitable[None]],
        settings: ControlSettings,
        modes: ModeProvider,
        store: RuntimeStore | None = None,
        tz: tzinfo,
        goals: GoalsConfig | None = None,
        import_limit_w: float | None = None,
        reserve_soc_pct: float | None = None,
        live_reserve: ReserveProvider | None = None,
        cadences: Mapping[str, float] | None = None,
        decisions: list[Decision] | None = None,
        sink: DecisionSink | None = None,
        cache: EntityCache | None = None,
        power_store: PowerModelStateStore | None = None,
        power_save_interval_s: float = DEFAULT_POWER_SAVE_INTERVAL_S,
        attach: bool = True,
        after_handover: bool = False,
        predecessor: SafetyGate | None = None,
        defer_recover: bool = False,
        plan_provider: PlanProvider | None = None,
        on_measurements: MeasurementSink | None = None,
        battery: BatteryWiring | None = None,
        grid_monitor: GridMonitor | None = None,
        ev_states: Callable[[str], EvState | None] | None = None,
        programs: ProgramJobBook | None = None,
        on_program_event: Callable[[ProgramEvent], None] | None = None,
        evcc: EvccBus | None = None,
        inverter: InverterWiring | None = None,
    ) -> None:
        self._connection = connection
        self.programs = programs if programs is not None else ProgramJobBook()
        """The open program jobs (PR 6-L) the controller and the gate read."""
        self._on_program_event = on_program_event
        self._ev_states = ev_states
        self._evcc = evcc
        self.grid_monitor = grid_monitor if grid_monitor is not None else GridMonitor(tz)
        """Monthly peak and grid events (PR 6-F); in memory unless the runtime gives a store."""
        self.grid: GridInputs | None = None
        """The grid situation of the latest tick (island, §14a, effective import limit)."""
        self._plan_provider = plan_provider
        self._plan = Plan.default()
        self._on_measurements = on_measurements
        self._recover_allowed = not defer_recover
        self._after_handover = after_handover
        self._site = site
        self._devices = {d.id: d for d in devices}
        self._clock = clock
        self._sleep = sleep
        self._settings = settings
        self._goals = goals if goals is not None else GoalsConfig(climate_before_export=True)
        self._modes = modes
        self._import_limit_w = import_limit_w
        self._configured_reserve_pct = reserve_soc_pct
        self._live_reserve = live_reserve
        self._reserve_soc_pct = reserve_soc_pct
        """The devices' reserve guard of this tick: the configured reserve, raised by the live
        floors. Battery commands keep the configured one (``BatteryWiring.reserve_pct``): a value
        read from an entity must never become a floor SunCore writes (ADR-0027)."""
        self._cadences = dict(cadences or {})
        self._extra_sink = sink
        self._power_store = power_store
        self._power_save_interval_s = power_save_interval_s
        self._attach = attach
        self.decisions: list[Decision] | None = (
            decisions if decisions is not None else ([] if sink is None else None)
        )
        self.store: RuntimeStore = store if store is not None else MemoryRuntimeStore()
        self.last_decisions: dict[str, Decision] = {}
        """The newest decision of the gate per device (the "Why?" view)."""

        ages = {
            entity: period * settings.stale_cadence_factor
            for entity, period in self._cadences.items()
        }
        self._owns_cache = cache is None
        if cache is None:
            self.cache = EntityCache(clock=clock, max_age_overrides=ages)
        else:
            self.cache = cache
            self.cache.set_max_age_overrides(ages)
        # Only the grid meter has to keep reporting; values that change rarely (state of
        # charge, idle power sensors) stay valid while available (see ``ha/cache.py``).
        self.cache.set_heartbeats(grid_heartbeats(site))
        self.drivers: dict[str, DeviceActuator] = build_actuators(
            connection, devices, self._make_driver
        )
        self.battery_wiring = battery
        self.battery_driver: BatteryDriver | None = self._make_battery(connection, battery)
        self.battery_limits: BatteryAction | None = None
        """What the battery adapter's entities showed at the latest tick."""
        self._manual_charge: ManualCharge | None = None
        self._manual_revision = 0
        """The user's running manual charge (ADR-0024); in memory only: a restart ends it."""
        self.manual_charge_ended: Reason | None = None
        self._battery_seen = False
        """A battery flow was measured this session (E6, review 6-I H3)."""
        self.inverter_wiring = inverter
        self.inverter_driver: InverterDriver | None = self._make_inverter(connection, inverter)
        self.inverter_limit: InverterLimitAction | None = None
        """What the inverter adapter's entity showed at the latest tick."""
        self.verification: InverterVerification | None = None
        """The inverter limit verification running on this stack (PR 7-J; set by the runtime):
        ticked after every controller tick, the export chain pauses while it is active."""
        actuators: dict[str, StatefulActuator | BatteryDriver | InverterDriver] = dict(self.drivers)
        gate_inverter: InverterGateConfig | None = None
        if inverter is not None and self.inverter_driver is not None:
            actuators[INVERTER_ASSET_ID] = self.inverter_driver
            gate_inverter = InverterGateConfig(
                identity=inverter.identity,
                capability=self.inverter_driver.capability,
                verified=inverter.config.verified,
                nominal_ac_w=inverter.config.nominal_ac_w,
                static_limit_w=self._static_export_limit_w(),
                pv_kwp=self._site.total_kwp if self._site is not None else None,
            )
        gate_battery: BatteryGateConfig | None = None
        if battery is not None and self.battery_driver is not None:
            actuators[BATTERY_ASSET_ID] = self.battery_driver
            gate_battery = BatteryGateConfig(
                identity=battery.identity,
                model=battery.settings.model,
                reserve_pct=battery.reserve_pct,
                policy=battery.policy,
                fallback_verified=battery.settings.fallback_measured,
                plan=self.current_plan,
                import_price=battery.import_price,
                watch=BatteryWatch(),
                manual=lambda _now: self.manual_charge,
                phases=self._phase_guard,
                setpoint_verified=(
                    battery.settings.setpoint_measured
                    and not self.battery_driver.charge_power_assumed()
                ),
            )
        self.models: dict[str, PowerEstimator] = {
            d.id: create_power_model(d, power_cadence_s=self._power_cadence(d)) for d in devices
        }
        self.watchdog = Watchdog(settings, cadence_s=self._cadences)
        quantiser = CallableQuantiser(
            setpoint_steps={
                k: v.effective_step_c
                for k, v in self.drivers.items()
                if isinstance(v, ClimateDriver | WaterHeaterDriver | NumberSetpointDriver)
            },
            power_snaps={
                k: v.snap_power_w for k, v in self.drivers.items() if isinstance(v, NumberDriver)
            },
            current_snaps={
                k: v.snap_current_a for k, v in self.drivers.items() if isinstance(v, ChargerDriver)
            },
        )
        self.controller = Controller(devices, settings=settings, tz=tz, quantiser=quantiser)
        self.gate = SafetyGate(
            clock=clock,
            sink=self._sink,
            actuators=actuators,
            modes=modes,
            devices=self._devices.get,
            states=self._device_state,
            inputs=lambda: self.loop.gate_inputs,
            store=self.store,
            settings=settings,
            watchdog=self.watchdog,
            tz=tz,
            sleep=sleep,
            predecessor=predecessor,
            battery=gate_battery,
            ev_modes=self.ev_mode,
            plan=self.current_plan,
            programs=self.programs.jobs_of,
            inverter=gate_inverter,
        )
        self.deviations: deque[DeviationEvent] = deque(maxlen=DEVIATION_HISTORY)
        self.loop = ControllerLoop(
            self.controller,
            submit=self.gate.submit,
            poll=self.gate.poll,
            on_deviation=self.deviations.append,
        )
        self._loadpoint_roots: dict[str, str] = {
            device.id: f"{device.control.topic_prefix}/loadpoints/{device.control.loadpoint_id}/"
            for device in devices
            if isinstance(device.control, LoadpointControl)
        }
        """Loadpoint device id -> the topic root its messages arrive under (override feed)."""
        self._owner: dict[str, str] = {
            device.entities[role].entity_id: device.id
            for device in devices
            for role in control_roles(device.control)
        }
        self._last_observed: dict[str, Action] = {}
        self._tasks: set[asyncio.Task[None]] = set()
        self._unsubscribe: list[Unsubscribe] = []
        self._listeners: list[StateChangeListener] = []
        self._lifecycle = asyncio.Lock()
        self._runner: asyncio.Task[None] | None = None
        self._tick_task: asyncio.Task[TickResult | None] | None = None
        self._last_save: datetime | None = None
        self._lost = False
        self._tripped: dict[str, datetime] = {}
        """Watchdog scopes with a trip that was logged and has not ended, with its start."""
        self.recovered = False
        """``gate.recover()`` has run (after the first successful connect)."""
        self.stopped = False
        self.last: TickResult | None = None
        self.estimates: dict[str, PowerEstimate] = {}
        """The power estimates of the latest tick."""
        self.states: dict[str, DeviceState] = {}
        """The observed device states of the latest tick."""

    # --- wiring helpers ----------------------------------------------------------------------

    def now(self) -> datetime:
        """The injected clock's now."""
        return self._clock()

    def _make_driver(self, device: DeviceConfig, write: WriterFn) -> DeviceActuator:
        return cast(
            "DeviceActuator",
            create_driver(device, write=write, states=self._lookup, evcc=self._evcc),
        )

    def _make_battery(
        self, connection: HAConnection, battery: BatteryWiring | None
    ) -> BatteryDriver | None:
        """The battery adapter, or ``None`` (observe-only) when it cannot be built."""
        if battery is None:
            return None
        if BATTERY_ASSET_ID in self._devices:
            log.error("control.battery_id_conflict", device_id=BATTERY_ASSET_ID)
            return None
        spec, settings = battery.spec, battery.settings

        def make(write: WriterFn) -> BatteryDriver:
            return create_battery_driver(
                spec, settings, write=write, states=self._lookup, clock=self._clock
            )

        try:
            return build_actuator(connection, make)
        except ValueError as exc:
            log.warning("control.battery_adapter_unusable", error=str(exc)[:200])
            return None

    def ev_mode(self, device_id: str) -> EvMode:
        """The runtime EV mode of a charger, else its configured default (PR 6-I).

        An unreadable runtime state counts as ``off`` (no increase) rather than a guess.
        """
        device = self._devices.get(device_id)
        default = (
            device.ev.default_mode
            if device is not None and device.ev is not None
            else EV_MODE_DEFAULT
        )
        if self._ev_states is None:
            return default
        try:
            state = self._ev_states(device_id)
        except Exception:
            log.exception("control.ev_state_failed", device_id=device_id)
            return EvMode.OFF
        return default if state is None else state.mode

    def ev_target(self, device_id: str) -> EvTarget | None:
        """The runtime EV target of a charger or loadpoint (``None`` = none or unreadable)."""
        if self._ev_states is None:
            return None
        try:
            state = self._ev_states(device_id)
        except Exception:
            log.exception("control.ev_state_failed", device_id=device_id)
            return None
        return None if state is None else state.target

    def _make_inverter(
        self, connection: HAConnection, inverter: InverterWiring | None
    ) -> InverterDriver | None:
        """The inverter limit adapter, or ``None`` (no inverter control) when it cannot be
        built (no read-back entity, no modbus link, a device named ``inverter``)."""
        if inverter is None:
            return None
        if INVERTER_ASSET_ID in self._devices:
            log.error("control.inverter_id_conflict", device_id=INVERTER_ASSET_ID)
            return None
        spec, config = inverter.spec, inverter.config

        def make(write: WriterFn) -> InverterDriver:
            return create_inverter_driver(spec, config, write=write, states=self._lookup)

        try:
            return build_actuator(connection, make)
        except ValueError as exc:
            log.warning("control.inverter_adapter_unusable", error=str(exc)[:200])
            return None

    def _static_export_limit_w(self) -> float | None:
        site = self._site
        if site is None:
            return None
        grid = site.grid
        return static_export_limit_w(grid.export_limit_w, grid.export_limit_pct_kwp, site.total_kwp)

    def _lookup(self, entity_id: str) -> EntityState | None:
        entry = self.cache.get(entity_id)
        return None if entry is None else entry.state

    def device_state(self, device_id: str) -> DeviceState | None:
        """The driver's view of one device now (``None`` = unknown device or unreadable)."""
        if device_id not in self.drivers:
            return None
        try:
            return self._device_state(device_id)
        except Exception:
            log.exception("control.device_state_failed", device_id=device_id)
            return None

    def _device_state(self, device_id: str) -> DeviceState | None:
        return self._with_temperature(
            self._devices[device_id], self.drivers[device_id].device_state()
        )

    def _with_temperature(self, device: DeviceConfig, state: DeviceState) -> DeviceState:
        if not has_heat_limit(device):
            return state
        return state.model_copy(update={"temperature_c": probe_temperature_c(self.cache, device)})

    def _power_cadence(self, device: DeviceConfig) -> float | None:
        role = device.power_model.power_role
        if role is None or role not in device.entities:
            return None
        return self._cadences.get(device.entities[role].entity_id)

    async def _sink(self, decision: Decision) -> None:
        self.last_decisions[decision.intent.asset_id] = decision
        if self.decisions is not None:
            self.decisions.append(decision)
        try:
            if self._extra_sink is not None:
                await self._extra_sink(decision)
        finally:
            self._notify()

    @property
    def entity_ids(self) -> list[str]:
        """Every entity the stack subscribes to."""
        ids: dict[str, None] = {}
        if self._site is not None:
            ids.update(dict.fromkeys(r.entity_id for r in self._site.entity_refs()))
        for device in self._devices.values():
            ids.update(dict.fromkeys(r.entity_id for r in device.entity_refs()))
        if self.battery_wiring is not None:
            ids.update(
                dict.fromkeys(r.entity_id for r in self.battery_wiring.settings.entity_refs())
            )
        if self.inverter_wiring is not None and self.inverter_wiring.config.limit_entity:
            ids[self.inverter_wiring.config.limit_entity.entity_id] = None
        return list(ids)

    @property
    def device_configs(self) -> Mapping[str, DeviceConfig]:
        return self._devices

    @property
    def settings(self) -> ControlSettings:
        return self._settings

    @property
    def lost(self) -> bool:
        """The connection is gone (reconnecting or disconnected); ticks are skipped."""
        return self._lost

    @property
    def ready(self) -> bool:
        """Devices recovered, connection up: the stack may tick and write."""
        return (
            self.recovered
            and not self._lost
            and not self.stopped
            and self._connection.state is ConnectionState.CONNECTED
        )

    def set_goals(self, goals: GoalsConfig) -> None:
        self._goals = goals

    def set_plan(self, plan: Plan) -> None:
        """Hand a plan to the controller (one reference assignment, read once per tick).

        Ignored while a ``plan_provider`` is installed (the provider decides then).
        """
        self._plan = plan

    def current_plan(self, now: datetime) -> Plan:
        """The plan for this tick: the provider's, else the one set; ``Plan.default()`` if the
        provider fails (the Phase 3 behaviour is the safe fallback)."""
        provider = self._plan_provider
        if provider is None:
            return self._plan
        try:
            return provider(now)
        except Exception:
            log.exception("control.plan_provider_failed")
            return Plan.default()

    def add_listener(self, listener: StateChangeListener) -> Unsubscribe:
        """Call ``listener`` whenever the control state may have changed (tick, decision)."""
        self._listeners.append(listener)

        def remove() -> None:
            with contextlib.suppress(ValueError):
                self._listeners.remove(listener)

        return remove

    def _notify(self) -> None:
        for listener in list(self._listeners):
            try:
                listener()
            except Exception:
                log.exception("control.listener_failed")

    # --- lifecycle ---------------------------------------------------------------------------

    async def start(self) -> None:
        """Attach to the connection (if asked to), subscribe and, when connected, recover.

        ``gate.recover()`` (release what a crash left under control, load the emergency-stop
        flag) runs only once the connection is up: before that no release could succeed. With
        ``attach=False`` the owner subscribes and forwards the events itself.
        """
        if self._attach:
            self._unsubscribe.append(self._connection.add_entity_listener(self.on_update))
            self._unsubscribe.append(self._connection.add_state_listener(self.on_state))
            await self._connection.subscribe_entities(self.entity_ids)
        if self._loadpoint_roots and isinstance(self._evcc, EvccEvents):
            self._unsubscribe.append(self._evcc.add_listener(self._on_evcc_topic))
        now = self._clock()
        await self.grid_monitor.load(now)
        memory = await self.grid_monitor.load_memory(now)
        self.gate.seed_grid_memory(memory)
        self.controller.seed_grid_memory(memory)
        if self._connection.state is ConnectionState.CONNECTED:
            await self.recover()

    def allow_recover(self) -> None:
        """End ``defer_recover``: recover now if the link is up (else on the first connect)."""
        if self._recover_allowed:
            return
        self._recover_allowed = True
        if self._connection.state is ConnectionState.CONNECTED and not self.stopped:
            self._spawn(self._connected())

    async def recover(self) -> None:
        """Restore the learned power models, then ``gate.recover()``; idempotent."""
        async with self._lifecycle:
            if self.recovered or self.stopped or not self._recover_allowed:
                return
            await self._restore_models()
            await self.gate.recover(after_handover=self._after_handover)
            # Home Assistant may still be loading its integrations (a host reboot starts both):
            # ask it now, so a running server costs no pause; a starting one is asked again by
            # every tick until it runs or the grace period is over.
            self.gate.begin_startup()
            self.recovered = True
        await self._poll_startup()
        self._notify()

    def start_ticking(self) -> None:
        """Start the periodic tick (:meth:`run`) as a task owned by the stack."""
        if self._runner is None:
            self._runner = asyncio.create_task(self.run(), name="suncore-control")

    async def run(self) -> None:
        """Tick every ``settings.tick_s`` while :attr:`ready`; recover when the link comes up."""
        while not self.stopped:
            if (
                self._connection.state is ConnectionState.CONNECTED
                and self._recover_allowed
                and (not self.recovered or self._lost)
            ):
                # Retries a failed recover and ends an outage whose restore it had cut short.
                try:
                    await self._connected()
                except Exception:
                    log.exception("control.restore_failed")
            if self.ready and (self._tick_task is None or self._tick_task.done()):
                self._tick_task = asyncio.ensure_future(self._tick_logged())
            await self._sleep(self._settings.tick_s)

    async def _tick_logged(self) -> TickResult | None:
        try:
            return await self.tick()
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("control.tick_failed")
            return None

    def _spawn(self, coro: Awaitable[None]) -> None:
        task = asyncio.ensure_future(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _stop_tasks(self) -> None:
        for task in (self._runner, self._tick_task):
            if task is not None:
                task.cancel()
        for task in (self._runner, self._tick_task):
            if task is not None:
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await task
        self._runner = self._tick_task = None

    async def shutdown(self) -> None:
        """Graceful stop: stop ticking, release every device (baseline restored), save models."""
        self.stopped = True
        if self.verification is not None:
            self.verification.stopped(Reason(key="verify.stopped"))
        await self._stop_tasks()
        await self.loop.close()
        await self.gate.shutdown()
        await self.save_models()
        self._detach()
        await self._cancel_observers()

    async def handover(self, keep: Collection[str]) -> None:
        """Stop for a configuration change; the successor stack takes over the devices.

        Like :meth:`shutdown`, but the devices in ``keep`` (the same device in the new
        configuration) are released without breaking their minimum run/pause time
        (``gate.handover``): a harmless edit must not short-cycle a compressor.
        """
        self.stopped = True
        if self.verification is not None:
            self.verification.stopped(Reason(key="verify.stopped"))
        await self._stop_tasks()
        await self.loop.close()
        await self.gate.handover(keep)
        await self.save_models()
        self._detach()
        await self._cancel_observers()

    async def crash(self) -> None:
        """Simulate a process kill: everything stops at once, nothing is released.

        The runtime store (and Home Assistant) survive; a new stack on the same store calls
        ``gate.recover()`` in :meth:`start`.
        """
        self.stopped = True
        self._detach()
        await self._stop_tasks()
        await self._cancel_observers()
        await self.loop.close()

    async def _cancel_observers(self) -> None:
        for task in list(self._tasks):
            task.cancel()
        for task in list(self._tasks):
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task

    def _detach(self) -> None:
        for unsubscribe in self._unsubscribe:
            unsubscribe()
        self._unsubscribe = []

    # --- power model persistence ----------------------------------------------------------------

    async def _restore_models(self) -> None:
        if self._power_store is None:
            return
        for device_id, model in self.models.items():
            try:
                restore_power_model(model, await self._power_store.get(device_id))
            except Exception:
                log.exception("control.power_model_restore_failed", device_id=device_id)

    async def save_models(self) -> None:
        """Persist every model that has something to keep; failures are logged, never raised."""
        if self._power_store is None:
            return
        self._last_save = self._clock()
        for device_id, model in self.models.items():
            try:
                state = model.dump_state()
                if state:
                    await self._power_store.put(device_id, state)
            except Exception:
                log.exception("control.power_model_save_failed", device_id=device_id)

    def _maybe_save_models(self, now: datetime) -> None:
        if self._power_store is None:
            return
        due = self._last_save is None or (
            (now - self._last_save).total_seconds() >= self._power_save_interval_s
        )
        if due:
            self._last_save = now
            self._spawn(self.save_models())

    # --- connection events -------------------------------------------------------------------

    def on_state(self, state: ConnectionState) -> None:
        """Connection state listener: first connect -> recover, loss/restore -> the gate."""
        if state is ConnectionState.CONNECTED:
            self._spawn(self._connected())
        elif (
            state in (ConnectionState.RECONNECTING, ConnectionState.DISCONNECTED) and not self._lost
        ):
            self._lost = True
            self._spawn(self._disconnected())

    async def _connected(self) -> None:
        # Recover first (a start-up with a crash left devices under control), then the restore.
        # Both under the lifecycle order the lock gives; a failure is retried by `run`.
        try:
            await self.recover()
        except Exception:
            log.exception("control.recover_failed")
            return
        # A handler of an earlier CONNECTED may run late (``recover`` awaited) after the link
        # dropped again: only a link that is up now ends the outage.
        if self._lost and self._connection.state is ConnectionState.CONNECTED:
            self._lost = False
            await self.gate.connection_restored()
            await self._poll_startup()
        self._notify()

    def _log_trip(self, scope: str, faults: tuple[Fault, ...], now: datetime) -> None:
        """Log a watchdog trip of ``scope`` with the input that caused it, and its end.

        A trip of a device SunCore does not control (shadow mode) releases nothing and so leaves
        no decision behind; this line is its only trace. One trip lasts until the scope is back
        to normal, so an input that flaps during the cool-down is one entry, not one per tick.
        Warning level on purpose: the diagnostics export keeps warnings and above.
        """
        since = self._tripped.get(scope)
        if since is None:
            if faults:
                self._tripped[scope] = now
                first = faults[0]
                log.warning(
                    "control.watchdog_tripped",
                    scope=scope,
                    kind=first.kind.value,
                    entity_id=first.entity_id,
                    reason=first.reason.key,
                    faults=len(faults),
                )
        elif not faults and self.watchdog.state(scope, now) is ScopeState.NORMAL:
            del self._tripped[scope]
            log.info(
                "control.watchdog_resumed",
                scope=scope,
                paused_s=round((now - since).total_seconds()),
            )

    async def _poll_startup(self) -> None:
        """While the start-up grace runs, ask Home Assistant whether it has finished starting.

        ``get_config`` carries ``state`` (``CoreState``: ``RUNNING`` once every integration had
        its chance to load; verified in research/ha-websocket-api.md). A server that does not
        send the field gives no information: the grace ends and the strict checks apply, as
        before Phase 8. A failed or slow call (``STARTUP_POLL_TIMEOUT_S``) leaves the grace
        running until its time limit; the next tick asks again.
        """
        if not self.gate.startup_active():
            return
        timeout = min(STARTUP_POLL_TIMEOUT_S, self._settings.tick_s)
        try:
            config = await asyncio.wait_for(self._connection.get_config(), timeout)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.debug("control.startup_poll_failed", error=type(exc).__name__)
            return
        state = config.get("state")
        if state is None or state == HA_STATE_RUNNING:
            self.gate.ha_running()
            self._notify()

    async def _disconnected(self) -> None:
        await self.gate.connection_lost()
        if self.verification is not None:
            self.verification.connection_lost()
        self._notify()

    # --- entity feed -------------------------------------------------------------------------

    def on_update(self, update: EntityUpdate) -> None:
        """Entity listener: feed the cache (if it is ours) and the override detection.

        Observations reach the gate only after :meth:`recover`: before it the gate would judge a
        persisted runtime against a state it has not reconciled yet (and miss the persisted
        emergency stop). The next change or resync (60 s) is observed normally.
        """
        if self._owns_cache:
            self.cache.ingest(update)
        if not self.recovered:
            return
        for entity_id, state in update.changed.items():
            device_id = self._owner.get(entity_id)
            if device_id is not None:
                context = state.context.id if state.context is not None else None
                self._spawn(self._observe(device_id, context))

    def _on_evcc_topic(self, topic: str) -> None:
        """evcc published a value: feed the loadpoint's observed state to the override
        detection (an evcc mode changed in evcc's own app shows up here; PR 6-J)."""
        if not self.recovered:
            return
        for device_id, root in self._loadpoint_roots.items():
            if topic.startswith(root):
                self._spawn(self._observe(device_id, None))

    async def _observe(self, device_id: str, context_id: str | None) -> None:
        """Feed the device's observed state to the gate's override detection."""
        observed = await self.drivers[device_id].read_back()
        if observed is None or observed == self._last_observed.get(device_id):
            return
        self._last_observed[device_id] = observed
        await self.gate.observe(device_id, observed, context_id=context_id)

    # --- one tick ----------------------------------------------------------------------------

    def _device_samples(self, device: DeviceConfig, model: PowerEstimator) -> dict[str, Sample]:
        out: dict[str, Sample] = {}
        for key in model.inputs:
            ref = device.entities.get(key)
            sample = self.cache.sample(ref.entity_id) if ref is not None else None
            if sample is not None:
                out[key] = sample
        return out

    def _watched(self, device: DeviceConfig, model: PowerEstimator) -> list[str]:
        """The entities the watchdog judges: what the power model reads, never a control entity.

        An informational sensor (a daily ``energy_yesterday``, a tank temperature nobody uses)
        must not be able to put the device into its safe state by being quiet.
        """
        return [
            device.entities[key].entity_id
            for key in model.inputs
            if key in device.entities and device.entities[key].entity_id not in self._owner
        ]

    def _blocked(self, now: datetime) -> dict[str, Reason]:
        blocked: dict[str, Reason] = {}
        for device_id in self._devices:
            runtime = self.gate.runtime_of(device_id)
            if self.gate.emergency_stopped:
                blocked[device_id] = REASON_EMERGENCY_STOP
            elif (pause := self.watchdog.pause_reason(device_id, now)) is not None:
                blocked[device_id] = pause
            elif self.gate.is_orphaned(device_id):
                blocked[device_id] = REASON_ORPHANED
            elif runtime is not None and runtime.release_pending:
                blocked[device_id] = REASON_RELEASE_PENDING
            elif runtime is not None and runtime.is_held(now):
                blocked[device_id] = REASON_OVERRIDE_HELD
        return blocked

    async def tick(self) -> TickResult | None:
        """One controller tick (``suncore.controller.loop`` documents the order).

        ``None`` while the connection is lost: nothing can be written or released then, and the
        watchdog already holds the site in its safe state (``gate.connection_lost``).
        """
        if self._lost:
            return None
        await self._poll_startup()
        now = self._clock()
        self._refresh_reserve(now)
        samples = self.cache.samples(self.entity_ids)
        flows = None
        if self._site is not None:
            self._log_trip(SITE_SCOPE, await self.gate.check_site(self._site, samples), now)
            flows = compute_flows(self._site, samples)
            await self.gate.check_battery(flows)
        if self.inverter_driver is not None:
            await self.gate.check_inverter(self.inverter_driver.readable())
        states: dict[str, DeviceState] = {}
        estimates: dict[str, PowerEstimate] = {}
        for device_id, device in self._devices.items():
            model = self.models[device_id]
            state = self._device_state(device_id)
            assert state is not None
            dev_samples = self._device_samples(device, model)
            faults = await self.gate.check_device(
                device_id,
                {e: s for e in self._watched(device, model) if (s := samples.get(e)) is not None},
                state,
            )
            self._log_trip(device_id, faults, now)
            model.observe(now, state, dev_samples)
            states[device_id] = state
            estimates[device_id] = model.estimate(now, state, dev_samples)
        grid = self._grid_inputs(now)
        self.grid = grid
        # Island: the planner's plan assumes a grid; the controller runs on the island caps and
        # the Phase 3 rules alone (ADR-0018 decision 6, "planner paused").
        self._expire_manual_charge(now, flows)
        plan = Plan.default() if grid.grid_state is GridState.ISLAND else self.current_plan(now)
        inputs = ControllerInputs(
            flows=flows,
            states=states,
            estimates=estimates,
            blocked=self._blocked(now),
            import_limit_w=grid.import_limit_w,
            reserve_soc_pct=self._reserve_soc_pct,
            goals=self._goals,
            plan=plan,
            battery=await self._battery_inputs(now, flows),
            grid=grid,
            ev_modes={
                d.id: self.ev_mode(d.id)
                for d in self._devices.values()
                if isinstance(d.control, ChargerControl | LoadpointControl)
            },
            ev_targets={
                d.id: target
                for d in self._devices.values()
                if isinstance(d.control, LoadpointControl)
                and (target := self.ev_target(d.id)) is not None
            },
            # review 6-I H3: a measured battery flow is a battery, configured or not
            battery_present=self._battery_present(flows),
            jobs=self.programs.open_jobs(),
            inverter=await self._inverter_inputs(now),
        )
        self.estimates = estimates
        self.states = states
        self._record_measurements(now, flows, estimates, states)
        self.last = await self.loop.tick(now, inputs)
        if self.verification is not None:
            try:
                await self.verification.tick(now)
            except Exception:
                log.exception("control.verification_tick_failed")
                await self.verification.abort(Reason(key="verify.internal_error"))
        self._program_outcome(self.last)
        self._observe_grid(now, flows, grid)
        self._maybe_save_models(now)
        self._notify()
        return self.last

    def _program_outcome(self, result: TickResult) -> None:
        """Persist the tick's job changes and announce its program events (PR 6-L)."""
        if self.programs.update_jobs(result.program_jobs):
            self._spawn(self.programs.flush())
        for event in result.program_events:
            log.info(
                "control.program_event",
                kind=event.kind,
                device_id=event.device_id,
                job=event.job.id,
            )
            if self._on_program_event is None:
                continue
            try:
                self._on_program_event(event)
            except Exception:
                log.exception("control.program_event_failed")

    def _battery_present(self, flows: FlowSnapshot | None) -> bool:
        """E6: a home battery exists - configured, wired as an adapter, or ever measured.

        Review 6-I H3: a battery flow that was measured once keeps the battery present for the
        session, so a sensor that drops out never makes the EV side think there is none.
        """
        # Without a battery in the site config the flow is a synthetic 0 W (core.balance): only
        # a non-zero value is a measurement.
        value = None if flows is None else flows.battery_w.value
        if value is not None and abs(value) > BATTERY_FLOW_SEEN_W:
            self._battery_seen = True
        return (
            self._site is None
            or self._site.battery is not None
            or self.battery_driver is not None
            or self._battery_seen
        )

    def _state_text(self, entity_id: str | None) -> str | None:
        if entity_id is None:
            return None
        state = self._lookup(entity_id)
        return None if state is None else state.state

    def _grid_inputs(self, now: datetime) -> GridInputs:
        """The tick's grid situation through ``core.grid`` (one resolver for every layer)."""
        site = self._site
        if site is None:
            return GridInputs.from_limit(self._import_limit_w)
        config = site.grid
        if config.import_limit_w != self._import_limit_w:
            config = config.model_copy(update={"import_limit_w": self._import_limit_w})
        inverter = self.inverter_wiring if self.inverter_driver is not None else None
        try:
            return resolve_grid_inputs(
                config,
                export_price=None if inverter is None else inverter.export_price(now),
                export_adapter_verified=inverter is not None and inverter.config.verified,
                month_peak_w=self.grid_monitor.month_peak_w(now),
                para14a_state=self._state_text(
                    None if config.para14a_signal is None else config.para14a_signal.entity_id
                ),
                backup_state=self._state_text(
                    None if config.backup is None else config.backup.entity_id
                ),
                total_kwp=site.total_kwp,
            )
        except Exception:
            # Never without a limit: the fuse limit alone, the gate rejects what it cannot judge.
            log.exception("control.grid_inputs_failed")
            return GridInputs.from_limit(self._import_limit_w)

    def _observe_grid(self, now: datetime, flows: FlowSnapshot | None, grid: GridInputs) -> None:
        try:
            self.grid_monitor.observe(now, flows, grid)
        except Exception:
            log.exception("control.grid_monitor_failed")
            return
        if self.grid_monitor.pending or self.grid_monitor.pending_peaks:
            self._spawn(self.grid_monitor.flush())

    def _battery_blocked(self, now: datetime) -> Reason | None:  # noqa: PLR0911 - one per rule
        runtime = self.gate.runtime_of(BATTERY_ASSET_ID)
        if self.gate.emergency_stopped:
            return REASON_EMERGENCY_STOP
        if (pause := self.watchdog.pause_reason(BATTERY_ASSET_ID, now)) is not None:
            return pause
        if self.gate.is_orphaned(BATTERY_ASSET_ID):
            return REASON_ORPHANED
        if runtime is not None and runtime.release_pending:
            return REASON_RELEASE_PENDING
        if runtime is not None and runtime.is_held(now):
            return REASON_OVERRIDE_HELD
        settling = None if self.battery_driver is None else self.battery_driver.refusal()
        if settling is not None and settling.key == REASON_SETPOINT_SETTLING:
            return settling  # nothing may be written yet: no intents that can only fail
        return None

    def _inverter_blocked(self, now: datetime) -> Reason | None:  # noqa: PLR0911
        runtime = self.gate.runtime_of(INVERTER_ASSET_ID)
        if self.gate.emergency_stopped:
            return REASON_EMERGENCY_STOP
        if self.verification is not None and self.verification.holds_inverter:
            return REASON_VERIFY_RUNNING
        if (pause := self.watchdog.pause_reason(INVERTER_ASSET_ID, now)) is not None:
            return pause
        if self.gate.is_orphaned(INVERTER_ASSET_ID):
            return REASON_ORPHANED
        if runtime is not None and runtime.release_pending:
            return REASON_RELEASE_PENDING
        if runtime is not None and runtime.is_held(now):
            return REASON_OVERRIDE_HELD
        return None

    async def _inverter_inputs(self, now: datetime) -> ExportControlInputs | None:
        """The inverter adapter as the export chain sees it this tick (reads the cache only)."""
        driver, wiring = self.inverter_driver, self.inverter_wiring
        if driver is None or wiring is None:
            return None
        observed = await driver.read_back()
        self.inverter_limit = observed if isinstance(observed, InverterLimitAction) else None
        runtime = self.gate.runtime_of(INVERTER_ASSET_ID)
        under = runtime is not None and runtime.under_control
        held = runtime.last_written if under and runtime is not None else None
        return ExportControlInputs(
            capability=driver.capability,
            nominal_ac_w=wiring.config.nominal_ac_w,
            static_limit_w=self._static_export_limit_w(),
            enforce_static=wiring.config.enforce_static,
            verified=wiring.config.verified,
            held=held if isinstance(held, InverterLimitAction) else None,
            under_control=under,
            blocked=self._inverter_blocked(now),
        )

    # --- manual charge (ADR-0024) ------------------------------------------------------------

    def _phase_guard(self) -> PhaseGuard | None:
        """``battery.phase_limit_a`` with the live phase currents (``None`` = not configured)."""
        wiring = self.battery_wiring
        if wiring is None or wiring.settings.phase_limit_a is None:
            return None
        refs = [wiring.settings.entities.get(role) for role in PHASE_CURRENT_ROLES]
        ids = [ref.entity_id for ref in refs if ref is not None]
        samples = self.cache.samples(ids)
        values = [
            s.value
            for i in ids
            if (s := samples.get(i)) is not None and s.quality is Quality.OK and s.value is not None
        ]
        currents = (values[0], values[1], values[2]) if len(values) == len(refs) else None
        return PhaseGuard(limit_a=wiring.settings.phase_limit_a, currents_a=currents)

    def _live_soc(self, flows: FlowSnapshot | None) -> float | None:
        if flows is None or flows.battery_soc_pct.quality is not Quality.OK:
            return None
        return flows.battery_soc_pct.value

    @property
    def manual_charge(self) -> ManualCharge | None:
        """The user's permission. An emergency stop or shadow mode ends it for good, also when
        both are over again before the next tick or while Home Assistant is away."""
        if self._manual_charge is not None and self._manual_revision != self.gate.battery_revision:
            self._end_manual_charge(Reason(key=BATTERY_MANUAL_STOPPED))
        return self._manual_charge

    def manual_charge_refusal(self) -> Reason | None:  # noqa: PLR0911 - one return per rule
        """Why a manual charge cannot start now (``None`` = it can). The gate still judges
        every write; this only tells the user before pressing the button."""
        driver, now = self.battery_driver, self._clock()
        if driver is None or BatteryCapability.GRID_CHARGE not in driver.capabilities:
            return Reason(key=BATTERY_MANUAL_UNSUPPORTED)
        if self.gate.emergency_stopped:
            return REASON_EMERGENCY_STOP
        if self.gate.modes_of(BATTERY_ASSET_ID).effective is OperatingMode.SHADOW:
            return REASON_SHADOW_MODE
        if (pause := self.watchdog.pause_reason(BATTERY_ASSET_ID, now)) is not None:
            return pause
        refusal = driver.refusal()
        if refusal is not None and refusal.key != REASON_SETPOINT_SETTLING:
            return refusal
        if self.grid is None or self.grid.import_limit_w is None:
            return Reason(key="safety.battery_import_limit_unknown")
        guard = self._phase_guard()
        if guard is not None and guard.currents_a is None:
            return Reason(key="safety.battery_phase_unknown")
        return None

    async def start_manual_charge(self, request: ManualChargeRequest) -> None:
        """Start (or replace) the manual charge; raises :class:`ManualChargeRefusedError`."""
        refusal = self.manual_charge_refusal()
        if refusal is not None:
            raise ManualChargeRefusedError(refusal)
        now = self._clock()
        charge = ManualCharge(**request.model_dump(), requested_at=now)
        soc = None if self.last is None else self.last.site.soc_pct
        if not charge.active(now, soc):
            raise ManualChargeRefusedError(Reason(key=BATTERY_MANUAL_DONE))
        revision = self.gate.battery_revision  # a stop during the next line voids the wish
        await self.gate.resume(BATTERY_ASSET_ID)  # the user's new wish ends an older hold
        self._manual_charge, self.manual_charge_ended = charge, None
        self._manual_revision = revision
        log.info("control.manual_charge_started", power_w=charge.power_w, until=charge.until)

    async def cancel_manual_charge(self) -> None:
        """End the manual charge and give the battery back at once (idempotent)."""
        if self.manual_charge is None:
            return
        self._end_manual_charge(Reason(key=BATTERY_MANUAL_CANCELLED))
        runtime = self.gate.runtime_of(BATTERY_ASSET_ID)
        held = None if runtime is None else (runtime.last_written or runtime.pending_action)
        if (
            runtime is not None
            and runtime.under_control
            and isinstance(held, BatteryAction)
            and (held.grid_charge_w or 0.0) > 0
        ):
            await self.gate.release_device(
                BATTERY_ASSET_ID, Reason(key=BATTERY_MANUAL_CANCELLED), origin=Origin.USER
            )

    def _end_manual_charge(self, reason: Reason) -> None:
        self._manual_charge, self.manual_charge_ended = None, reason
        log.info("control.manual_charge_ended", reason=reason.key)

    def _foreign_battery_control(self) -> bool:
        """Someone else controls the battery through the adapter's integration."""
        refusal = None if self.battery_driver is None else self.battery_driver.refusal()
        return refusal is not None and refusal.key == REASON_FOREIGN_CONTROL.key

    def _expire_manual_charge(self, now: datetime, flows: FlowSnapshot | None) -> None:
        """End the manual charge at its target or end time, on an emergency stop, in shadow mode
        and when the user (or another system) changed the battery meanwhile."""
        charge = self.manual_charge
        if charge is None:
            return
        runtime = self.gate.runtime_of(BATTERY_ASSET_ID)
        key: str | None = None
        if (
            self.gate.emergency_stopped
            or self.gate.modes_of(BATTERY_ASSET_ID).effective is OperatingMode.SHADOW
        ):
            key = BATTERY_MANUAL_STOPPED
        elif (runtime is not None and runtime.is_held(now)) or self._foreign_battery_control():
            key = BATTERY_MANUAL_OVERRIDDEN
        elif now >= charge.until:
            key = BATTERY_MANUAL_TIME
        elif not charge.active(now, self._live_soc(flows)):
            key = BATTERY_MANUAL_DONE
        if key is not None:
            self._end_manual_charge(Reason(key=key))

    def _refresh_reserve(self, now: datetime) -> None:
        """Take the live floors for this tick. They only raise the configured reserve; when
        they cannot be read the last value stays."""
        if self._live_reserve is None:
            return
        try:
            live = self._live_reserve(now)
        except Exception:
            log.exception("control.live_reserve_failed")
            return
        known = [v for v in (self._configured_reserve_pct, live) if v is not None]
        self._reserve_soc_pct = max(known) if known else None

    async def _battery_inputs(
        self, now: datetime, flows: FlowSnapshot | None
    ) -> BatteryControlInputs | None:
        """The battery adapter as the controller sees it this tick (reads the cache only)."""
        driver, wiring = self.battery_driver, self.battery_wiring
        if driver is None or wiring is None or wiring.settings.model is None:
            return None
        observed = await driver.read_back()
        self.battery_limits = observed if isinstance(observed, BatteryAction) else None
        runtime = self.gate.runtime_of(BATTERY_ASSET_ID)
        under = runtime is not None and runtime.under_control
        held = runtime.last_written if under and runtime is not None else None
        return BatteryControlInputs(
            capabilities=driver.capabilities,
            ranges=driver.ranges(),
            model=wiring.settings.model,
            reserve_pct=wiring.reserve_pct if wiring.reserve_pct is not None else 100.0,
            held=held if isinstance(held, BatteryAction) else None,
            under_control=under,
            blocked=self._battery_blocked(now),
            release_pending=runtime is not None and runtime.release_pending,
            manual=self.manual_charge,
            phases=self._phase_guard(),
            battery_w=flows.battery_w.value
            if flows is not None and flows.battery_w.quality is Quality.OK
            else None,
        )

    def _record_measurements(
        self,
        now: datetime,
        flows: FlowSnapshot | None,
        estimates: Mapping[str, PowerEstimate],
        states: Mapping[str, DeviceState] | None = None,
    ) -> None:
        """Hand this tick's values to the recorder; only ``OK`` data counts (a gap otherwise).

        Per controlled device: the estimated power (``device.<id>.power_w``) and, when the
        driver reports it, the on/off state (``device.<id>.on``, 1.0 / 0.0; the history view's
        run times and the plan chart's actual Gantt overlay read it); for a thermal device with
        a probe its temperature (``device.<id>.temperature_c``, the thermal learner reads it).
        """
        if self._on_measurements is None:
            return
        try:
            values: dict[str, float | None] = {}
            if flows is not None:
                for key, flow in (
                    (SITE_GRID_W, flows.grid_w),
                    (SITE_PV_W, flows.pv_w),
                    (SITE_BATTERY_W, flows.battery_w),
                    (SITE_SOC_PCT, flows.battery_soc_pct),
                    (SITE_HOUSE_W, flows.house_w),
                ):
                    values[key] = flow.value if flow.quality is Quality.OK else None
            for device_id, estimate in estimates.items():
                values[device_power_key(device_id)] = (
                    estimate.value_w if estimate.quality is Quality.OK else None
                )
            for device_id, state in (states or {}).items():
                values[device_on_key(device_id)] = (
                    None if state.on is None or state.quality is not Quality.OK else float(state.on)
                )
            for device in self._devices.values():
                # PR 6-K: the probe of a thermal device, for the learned RC model.
                if device.thermal is not None and TEMPERATURE_ROLE in device.entities:
                    values[device_temperature_key(device.id)] = probe_temperature_c(
                        self.cache, device
                    )
            self._on_measurements(now, values)
        except Exception:
            log.exception("control.measurement_sink_failed")

    async def drain(self) -> None:
        """Wait for the submissions and observations in flight (they wait on simulated time)."""
        await self.loop.drain()
        while self._tasks:
            await asyncio.gather(*list(self._tasks), return_exceptions=True)

    # --- the control state for the API -----------------------------------------------------------

    def control_state(self) -> ControlState:
        """The per-device and site state as of now (latest tick + live gate and mode data)."""
        now = self._clock()
        last = self.last
        devices = [self._device_control_state(device, now) for device in self._devices.values()]
        site = None
        if last is not None:
            surplus = last.site
            site = SiteControlState(
                available_w=surplus.available_w,
                total_w=last.total_w,
                free_w=last.free_w,
                allocated_draw_w=last.allocated_draw_w,
                deficit_w=last.attributable_deficit_w,
                uncertainty_w=surplus.uncertainty_w,
                quality=surplus.quality,
                grid_w=surplus.grid_w,
                battery_w=surplus.battery_w,
                soc_pct=surplus.soc_pct,
            )
        return ControlState(
            ts=None if last is None else last.ts,
            active=self.ready,
            emergency_stop=self.gate.emergency_stopped,
            global_mode=self.gate.mode,
            site=site,
            devices=devices,
            proposals=list(self.gate.proposals()),
            battery=self._battery_control_state(now),
            inverter=self._inverter_control_state(now),
        )

    def _inverter_control_state(self, now: datetime) -> InverterControlState | None:
        driver, wiring = self.inverter_driver, self.inverter_wiring
        if driver is None or wiring is None:
            return None
        modes = self.gate.modes_of(INVERTER_ASSET_ID)
        runtime = self.gate.runtime_of(INVERTER_ASSET_ID)
        under = runtime is not None and runtime.under_control
        view = None if self.last is None else self.last.export
        held = runtime.last_written if under and runtime is not None else None
        baseline = runtime.baseline if under and runtime is not None else None
        return InverterControlState(
            identity=wiring.identity,
            adapter=wiring.config.adapter,
            adapter_template_id=wiring.spec.template_id,
            capability=driver.capability,
            verified=wiring.config.verified,
            global_mode=modes.global_mode,
            inverter_mode=self._modes.inverter_mode(),
            effective_mode=modes.effective,
            mode_capped=self.gate.inverter_mode_capped,
            limit=self.inverter_limit,
            held=held if isinstance(held, InverterLimitAction) else None,
            baseline=baseline if isinstance(baseline, InverterLimitAction) else None,
            under_control=under,
            wanted=None if view is None else view.wanted,
            reasons=[] if view is None else list(view.reasons),
            paused=self._inverter_blocked(now),
            last_decision=self.last_decisions.get(INVERTER_ASSET_ID),
        )

    def _battery_control_state(self, now: datetime) -> BatteryControlState | None:
        driver, wiring = self.battery_driver, self.battery_wiring
        if driver is None or wiring is None:
            return None
        modes = self.gate.modes_of(BATTERY_ASSET_ID)
        runtime = self.gate.runtime_of(BATTERY_ASSET_ID)
        under = runtime is not None and runtime.under_control
        view = None if self.last is None else self.last.battery
        held = runtime.last_written if under and runtime is not None else None
        baseline = runtime.baseline if under and runtime is not None else None
        return BatteryControlState(
            identity=wiring.identity,
            adapter_template_id=wiring.spec.template_id,
            capabilities=sorted(c.value for c in driver.capabilities),
            global_mode=modes.global_mode,
            battery_mode=self._modes.battery_mode(),
            effective_mode=modes.effective,
            mode_capped=self.gate.battery_mode_capped,
            limits=self.battery_limits,
            held=held if isinstance(held, BatteryAction) else None,
            baseline=baseline if isinstance(baseline, BatteryAction) else None,
            under_control=under,
            wanted=None if view is None else view.wanted,
            reasons=[] if view is None else list(view.reasons),
            paused=self._battery_blocked(now),
            last_decision=self.last_decisions.get(BATTERY_ASSET_ID),
            manual_charge=self.manual_charge,
            manual_charge_refusal=self.manual_charge_refusal(),
            manual_charge_ended=self.manual_charge_ended,
        )

    def _device_control_state(self, device: DeviceConfig, now: datetime) -> DeviceControlState:
        modes = self.gate.modes_of(device.id)
        runtime = self.gate.runtime_of(device.id)
        view = self.loop.views.get(device.id)
        held = runtime is not None and runtime.is_held(now)
        paused: Reason | None = None
        if self.gate.emergency_stopped:
            paused = REASON_EMERGENCY_STOP
        else:
            paused = self.watchdog.pause_reason(device.id, now)
        return DeviceControlState(
            device_id=device.id,
            name=device.name,
            kind=device.kind,
            identity=identity_token(device),
            global_mode=modes.global_mode,
            device_mode=modes.device_mode,
            effective_mode=modes.effective,
            state=self._device_state(device.id),
            estimate=self.estimates.get(device.id),
            phase=None if view is None else view.phase.value,
            level=None if view is None else view.level,
            top=None if view is None else view.top,
            expected_power_w=None if view is None else view.power_w,
            committed_w=None if view is None else view.committed_w,
            base_setpoint_c=None if view is None else view.base_setpoint_c,
            under_control=runtime is not None and runtime.under_control,
            held=held,
            held_until=runtime.override_until if held and runtime is not None else None,
            release_pending=runtime is not None and runtime.release_pending,
            release_due=None if runtime is None else runtime.release_due_ts,
            paused=paused,
            reasons=[] if view is None else list(view.reasons),
            since=None if view is None else view.since,
            last_decision=self.last_decisions.get(device.id),
        )


__all__ = [
    "DEFAULT_POWER_SAVE_INTERVAL_S",
    "BatteryWiring",
    "ControlStack",
    "DeviceActuator",
    "InverterWiring",
    "probe_temperature_c",
]

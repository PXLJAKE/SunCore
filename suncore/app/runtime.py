# SPDX-License-Identifier: Apache-2.0
"""The running application: owns the services and implements ``api.Services``."""

from __future__ import annotations

import asyncio
import contextlib
import tempfile
from collections.abc import (
    Awaitable,
    Callable,
    Collection,
    Coroutine,
    Iterable,
    Mapping,
    Sequence,
)
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, time, timedelta, tzinfo
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import structlog
from pydantic import BaseModel

from suncore import __version__
from suncore.api.diagnostics_models import DiagnosticsOut
from suncore.api.flex_types import (
    EvTargetError,
    FlexStoreError,
    GridEventRow,
    GridEvents,
    GridStatus,
    MonthPeakRow,
    NotAnEvError,
)
from suncore.api.services import (
    EnergyPrefsFailedError,
    EntityQuery,
    HAUnavailableError,
    HealthReport,
    HistoryContext,
    HistorySources,
    PeerPolicy,
    TariffNotConfiguredError,
    UnknownRoleError,
    UnknownTemplateError,
)
from suncore.app.adapters import (
    build_load_forecast_service,
    build_pv_forecast_service,
    build_tariff_service,
)
from suncore.app.backtests import BacktestJobs
from suncore.app.battery_model import (
    BatteryModelLearner,
    read_inverter_min_soc,
    suggest_inverter_min_soc,
)
from suncore.app.cadence import device_cadences, merge_cadences
from suncore.app.control import BatteryWiring, ControlStack, InverterWiring, probe_temperature_c
from suncore.app.diagnostics_collect import collect_diagnostics
from suncore.app.evcc_link import EvccLink
from suncore.app.grid import GridMonitor
from suncore.app.ha_entities import SiteEventBuffer, build_ha_entities
from suncore.app.history import backfill_history, rebuild_history
from suncore.app.lab import LabService
from suncore.app.modes import ConfigModes
from suncore.app.notifications import build_notifications
from suncore.app.planning import (
    LiveReading,
    PlanningService,
    PlanningSettings,
    PlanningSnapshot,
)
from suncore.app.programs import ProgramJobBook, program_notice
from suncore.app.recorder import FLUSH_INTERVAL_S, MeasurementRecorder
from suncore.app.settings import SUPERVISOR_INGRESS_PEER, Settings
from suncore.app.summaries import (
    AccuracySource,
    DaySummaryJob,
    SummaryContext,
    battery_model_of,
    export_fallback_of,
    record_accuracy_days,
    tariff_fingerprint,
)
from suncore.app.thermal_live import heat_pump_live, outdoor_now
from suncore.app.verification import InverterVerification
from suncore.controller.programs import ProgramEvent
from suncore.core.balance import FlowSnapshot, compute_flows
from suncore.core.battery import (
    MANUAL_CHARGE_MAX_H,
    BatterySettings,
    ManualChargeRequest,
    effective_reserve_pct,
    raise_floor,
)
from suncore.core.battery_view import BatteryModelView, FloorSource
from suncore.core.config import (
    DevicesConfig,
    ForecastConfig,
    GoalsConfig,
    InverterConfig,
    InverterVerificationRecord,
    MqttConfig,
    OperationConfig,
    RegionConfig,
    TariffConfig,
    effective_grid_charge_policy,
)
from suncore.core.control import ControlSettings, Plan
from suncore.core.controlstate import (
    STOP_SOURCE_API,
    BatteryControlState,
    BatteryNotControllableError,
    ControlState,
    DeviceControlState,
    DeviceIdentityChangedError,
    InverterNotControllableError,
    ManualChargeWindowError,
    ModeRaiseRejectedError,
    OverrideCommand,
    OverrideUntilPastError,
    UnknownDeviceError,
    UnknownProposalError,
)
from suncore.core.decisions import Decision, DecisionKind, OperatingMode, Origin, Reason
from suncore.core.detection import (
    BatteryAdapterSuggestion,
    DetectedEntity,
    EnergySuggestions,
)
from suncore.core.devices import ChargerControl, DeviceConfig, LoadpointControl
from suncore.core.expert import ExpertConfig
from suncore.core.flex import MAX_HORIZON, EvMode, EvState, EvTarget, ProgramJob
from suncore.core.grid import GridState, Para14aStatus, month_key, peak_limit_w
from suncore.core.haentities import BrokerState, HaEntitiesStatus
from suncore.core.identity import battery_identity_token, identity_token
from suncore.core.params import apply_controller, overrides_for
from suncore.core.series import PriceSeries, QuantileSeries, TimeRange
from suncore.core.signals import Quality, Sample
from suncore.core.site import BatteryConfig, SiteConfig
from suncore.core.verification_view import (
    VerificationPhase,
    VerificationRefusedError,
    VerificationView,
)
from suncore.core.wizard import (
    CheckItem,
    PreviewItem,
    check_tariff,
    collect_refs,
    preview,
    run_system_check,
)
from suncore.forecast.accuracy import accuracy_view, load_accuracy
from suncore.forecast.load_service import LoadForecastService
from suncore.forecast.pv.calibration import load_bias
from suncore.forecast.pv.clearsky import plant_geometry
from suncore.forecast.pv.clipping import clip_filter, export_limit_w
from suncore.forecast.pv.learning import BLENDED_SOURCE_ID, LearningContext, run_nightly
from suncore.forecast.pv.service import BlendContext, PvForecastService
from suncore.forecast.risk import ErrorModel
from suncore.forecast.risk_learning import learn_net_errors, load_error_model, risk_view
from suncore.forecast.thermal import ThermalLearner, learnable, with_learned
from suncore.forecast.views import (
    ForecastAccuracyView,
    LoadForecastView,
    PvForecastView,
    RiskView,
)
from suncore.ha import (
    SITE_ROLES,
    CommandError,
    ConnectionState,
    EntityCache,
    EntityCatalogue,
    EntityUpdate,
    HAConnection,
    HAError,
    describe,
    detect_site_role,
    detect_template_role,
    legacy_entities,
    suggest_from_prefs,
)
from suncore.ha.battery_suggest import suggest_battery_adapters
from suncore.ha.cache import UNAVAILABLE_STATES
from suncore.ha.mqtt import HaEntityService, SiteEvent, supervisor_services_from_env
from suncore.ha.mqtt.check import check_ha_entities
from suncore.ha.systems import add_system_suggestions
from suncore.notify import (
    ActionsState,
    Category,
    NotificationService,
    NotifyEvent,
    NotifyStatus,
    SiteSignal,
    TestResult,
)
from suncore.planner import build_inputs
from suncore.planner import reasons as planner_reasons
from suncore.planner.flex import EvLive, FlexRequest
from suncore.planner.inputs import DEFAULT_MIP_GAP
from suncore.planner.outlook import HISTORY_DAYS
from suncore.planner.views import PlanStatusView, PlanSummary, PlanView, ReplanAck, Trigger
from suncore.safety.gate import REASON_OVERRIDE_HELD, Clock, SafetyGate
from suncore.sim.backtest import BACKTEST_BUDGET_S, BacktestSite
from suncore.storage import (
    ConfigStore,
    Database,
    DecisionLog,
    HistoryEntry,
    LearnedParamStore,
    PlanSnapshotStore,
    PowerModelStateStore,
    SqliteRuntimeStore,
    TimeseriesStore,
)
from suncore.storage.backtests import BacktestRunStore
from suncore.storage.flex import FlexStateStore
from suncore.storage.grid import GridStore
from suncore.storage.summaries import AccuracyDayRow, DaySummaryRow
from suncore.storage.timeseries import META_HISTORY_BACKFILLED, META_HISTORY_REBUILT
from suncore.tariff import ExportConfigError, TariffService
from suncore.tariff.report import PriceReport
from suncore.templates import BatteryTemplate, InverterTemplate, TariffTemplate, TemplateCatalog

PLANNING_SECTIONS = frozenset(
    {"site", "region", "tariff", "forecast", "battery", "goals", "devices", "expert"}
)
"""Configuration sections whose change asks for a new plan."""
RESUBSCRIBE_SECTIONS = frozenset({"site", "devices", "forecast", "tariff", "battery", "inverter"})
"""Sections that name entities."""
LIVE_SECTIONS = PLANNING_SECTIONS | {"operation", "inverter"}
"""Sections the running process works on: a restored one is applied like a saved one."""
DEFAULT_INVERTER_TEMPLATES: dict[str, str] = {
    "generic_number": "generic.inverter_limit",
    "kostal_rest": "kostal.plenticore_power_limit",
    "kostal_modbus": "kostal.plenticore_g3_modbus_limit",
}
"""The built-in ``inverter`` template of each adapter when ``inverter.template_id`` is unset."""
LOOPBACK_PEERS: tuple[str, ...] = ("127.0.0.1", "::1")

log = structlog.get_logger(__name__)

DB_FILENAME = "suncore.db"
PRUNE_INTERVAL_S = 3600.0
"""Decision-log and plan-snapshot retention run hourly."""
REBUILD_BACKOFF_S = (60.0, 300.0, 900.0, 3600.0)
"""Retry delays of the statistics rebuild after a timeout or Home Assistant error."""
MAINTENANCE_WAKE_S = 3600.0
"""The nightly loop wakes at most this often to re-check the time (zone changes, clock jumps)."""
MAINTENANCE_TIME = time(3, 30)
"""Local time of the nightly time-series job (downsample, retention, vacuum if worth it)."""


def utc_now() -> datetime:
    return datetime.now(UTC)


@dataclass(slots=True)
class Runtime:
    """All long-lived objects of one SunCore process (the composition root's result).

    The control layer is one :class:`~suncore.app.control.ControlStack` (``stack``): it is rebuilt
    when the ``devices``, ``site`` or ``region`` section changes (the old one releases its devices
    first - the safe direction) and keeps running on the entity cache this runtime owns.
    """

    settings: Settings
    db: Database
    config: ConfigStore
    decision_log: DecisionLog
    runtime_store: SqliteRuntimeStore
    power_store: PowerModelStateStore
    connection: HAConnection
    cache: EntityCache
    catalogue: EntityCatalogue
    template_catalog: TemplateCatalog
    clock: Clock
    demo: bool
    supervised: bool
    modes: ConfigModes = field(default_factory=ConfigModes)
    site: SiteConfig | None = None
    devices: DevicesConfig | None = None
    region: RegionConfig | None = None
    goals: GoalsConfig | None = None
    forecast: ForecastConfig | None = None
    pv_service: PvForecastService | None = None
    """Refreshes the configured PV forecast sources (``None`` = none configured)."""
    load_service: LoadForecastService | None = None
    """The base load forecast (``None`` without ``timeseries.db``)."""
    _clipped: frozenset[datetime] = frozenset()
    """Quarter hours the last PV nightly job flagged as clipped (risk learning skips them)."""
    risk_model: ErrorModel = field(default_factory=ErrorModel)
    """The learnt net energy errors (WP7), loaded at start and after the nightly job."""
    tariff_config: TariffConfig | None = None
    battery_config: BatterySettings | None = None
    """The ``battery`` section (adapter, model, policy); ``None`` = never stored."""
    battery_learner: BatteryModelLearner | None = None
    """The learned capacity and efficiency (ADR-0027), loaded at start, renewed every night."""
    _inverter_min_soc: tuple[str, float] | None = None
    """``(entity, %)`` as last read: a setting does not vanish with a gap in the connection."""
    inverter_config: InverterConfig | None = None
    """The ``inverter`` section (limit adapter, PR 6-G); ``None`` = never stored."""
    expert: ExpertConfig | None = None
    """The ``expert`` section (parameter overrides); ``None`` = never stored = all defaults."""
    tariff: TariffService | None = None
    """Keeps the prices fresh (``None``: no tariff, no region or an unusable template)."""
    timeseries_db: Database | None = None
    """``timeseries.db``; ``None`` = unavailable (too new, unopenable): control is unaffected."""
    timeseries: TimeseriesStore | None = None
    plans: PlanSnapshotStore | None = None
    learned: LearnedParamStore | None = None
    thermal: ThermalLearner | None = None
    """The RC models of the heat pumps (PR 6-K; ``None`` without ``timeseries.db``)."""
    recorder: MeasurementRecorder = field(default_factory=lambda: MeasurementRecorder(None))
    """Batched writer of the controller's measurements (disabled without ``timeseries``)."""
    flush_interval_s: float = FLUSH_INTERVAL_S
    maintenance_time: time = MAINTENANCE_TIME
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep
    prune_interval_s: float = PRUNE_INTERVAL_S
    real_clock: Clock = utc_now
    """Wall clock for liveness (health age); ``clock`` is simulated time in the demo."""
    control_settings: ControlSettings | None = None
    """Controller and safety settings; default: tick from ``Settings.controller_interval_s``."""
    control_sleep: Callable[[float], Awaitable[None]] = asyncio.sleep
    """The gate's settle wait and the tick period (accelerated in the demo)."""
    extra_cadences: Mapping[str, float] = field(default_factory=dict)
    """Cadences known better than the configuration (the simulator's slow sensors)."""
    stack: ControlStack | None = None
    _listeners: list[Callable[[], None]] = field(default_factory=list)
    _health_listeners: list[Callable[[], None]] = field(default_factory=list)
    _control_listeners: list[Callable[[], None]] = field(default_factory=list)
    _last_update: datetime | None = None
    _connect_task: asyncio.Task[None] | None = None
    _tz_task: asyncio.Future[None] | None = None
    _unsubscribers: list[Callable[[], None]] = field(default_factory=list)
    _tempdir: tempfile.TemporaryDirectory[str] | None = None
    _prune_task: asyncio.Task[None] | None = None
    demo_user: Callable[[Runtime], Coroutine[Any, Any, None]] | None = None
    """Demo only: a coroutine that plays the user (arms jobs); set by the demo seeding."""
    _demo_user_task: asyncio.Task[None] | None = None
    _flush_task: asyncio.Task[None] | None = None
    _maintenance_task: asyncio.Task[None] | None = None
    _history_task: asyncio.Task[None] | None = None
    _pv_task: asyncio.Task[None] | None = None
    _load_task: asyncio.Task[None] | None = None
    _accuracy_task: asyncio.Future[None] | None = None
    _tariff_task: asyncio.Task[None] | None = None
    flex_store: FlexStateStore | None = None
    """``flex_state`` (EV modes/targets, PR 6-B); ``None`` = every charger in its default mode."""
    _ev_states: dict[str, EvState] = field(default_factory=dict)
    """The EV states as last loaded (the control stack reads them synchronously, PR 6-I)."""
    _programs: ProgramJobBook | None = None
    """The open program jobs (PR 6-L), persisted to ``flex_state``; built in :meth:`prepare`."""
    planning: PlanningService | None = None
    """The planner runtime (built in :meth:`prepare`; the control stack reads its plan)."""
    _planning_task: asyncio.Task[None] | None = None
    backtest_jobs: BacktestJobs | None = None
    """Backtest runs (Phase 5 WP6); ``None`` without ``timeseries.db``."""
    _plan_unsubscribers: list[Callable[[], None]] = field(default_factory=list)
    _history_done: bool = False
    """The statistics rebuild ran (or was not needed) in this process."""
    _stack_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    _operation_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    _started: bool = False
    _ha_timezone: str | None = None
    _tz_learnt: bool = False
    """Home Assistant's time zone was asked for (or a region makes it irrelevant)."""
    _tz_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    _ha_location: tuple[float, float] | None = None
    """Home Assistant's ``latitude``/``longitude`` (``get_config``), for the PV clear-sky model."""
    ha_core_version: str | None = None
    """Home Assistant's core version (``get_config`` key ``version``); diagnostics only."""
    ha_language: str | None = None
    """Home Assistant's UI language (``get_config``, key ``language``: ``UNVERIFIED``), used for
    the entity names while ``region.language`` is ``auto``."""
    ha_entities: HaEntityService | None = None
    notifications: NotificationService | None = None
    site_events: SiteEventBuffer | None = None
    """Events for the MQTT ``events`` entity (the notification rules fill it)."""
    """The MQTT entity surface (``None`` in demo mode); never needed by anything else."""
    lab: LabService | None = None
    """Labs (ADR-0030); ``None`` in tests without it and in the lab itself."""
    _lab_task: asyncio.Task[None] | None = None
    is_lab: bool = False
    """This runtime *is* the lab: nothing of it may leave the process (MQTT, evcc, notify)."""
    evcc_link: EvccLink | None = None
    """The MQTT link to evcc (PR 6-J); built with the first stack when a loadpoint exists."""
    _verification: InverterVerification | None = None
    """The latest inverter limit verification (PR 7-J; memory only, a restart forgets it)."""
    _verification_tasks: set[asyncio.Task[None]] = field(default_factory=set)

    @property
    def gate(self) -> SafetyGate:
        """The current safety gate (it changes when the stack is rebuilt)."""
        if self.stack is None:
            msg = "the control stack is not built yet"
            raise RuntimeError(msg)
        return self.stack.gate

    @property
    def ha_location(self) -> tuple[float, float] | None:
        """Home Assistant's latitude and longitude; only the diagnostics export masks them."""
        return self._ha_location

    # --- lifecycle ------------------------------------------------------------

    async def prepare(self) -> None:
        """Load the live sections and build the control stack (no listeners, no connection).

        Called by ``build_runtime`` so that the gate exists before :meth:`start`.
        """
        await self._load_live_sections()
        await self.reload_ev_states()
        await self.program_jobs.load()
        self.planning = self._new_planning()
        self.stack = self._new_stack()
        self.pv_service = self._new_pv_service()
        await self._load_pv_learning()
        self.load_service = self._new_load_service()
        await self._load_risk_model()
        self.battery_learner = BatteryModelLearner(self.timeseries, self.learned, self.clock)
        await self.battery_learner.load()
        self._build_tariff()
        if self.timeseries is not None:
            self.thermal = ThermalLearner(self.timeseries, self.learned, clock=self.clock)
        await self._prepare_backtests()

    async def start(self) -> None:
        """Wire the control stack and the connection and start connecting in the background.

        The API must come up even if Home Assistant is unreachable (``/health`` reports
        503), so ``connect()`` runs as a task; its failure is logged, and the state is
        visible through the connection. ``gate.recover()`` runs after the first successful
        connect, not here: a release needs Home Assistant (``ControlStack.on_state``).
        """
        if self.stack is None:
            await self.prepare()
        self._started = True
        self._unsubscribers.append(self.connection.add_entity_listener(self._on_entities))
        self._unsubscribers.append(self.connection.add_state_listener(self._on_state))
        await self._resubscribe()
        await self.catalogue.start()
        assert self.stack is not None
        await self.stack.start()
        self.stack.start_ticking()
        self._connect_task = asyncio.create_task(self._connect(), name="suncore-ha-connect")
        self._prune_task = asyncio.create_task(self._prune_loop(), name="suncore-prune")
        if self.demo_user is not None:
            self._demo_user_task = asyncio.create_task(
                self.demo_user(self), name="suncore-demo-user"
            )
        self._start_pv_task()
        self._start_load_task()
        self._start_tariff()
        self._start_planning()
        await self._start_ha_entities()
        await self._start_notifications()
        if self.evcc_link is not None:
            await self.evcc_link.start()
        if self.timeseries is not None:
            self._flush_task = asyncio.create_task(self._flush_loop(), name="suncore-ts-flush")
            self._maintenance_task = asyncio.create_task(
                self._maintenance_loop(), name="suncore-ts-maintenance"
            )
        if self.lab is not None:
            self._lab_task = asyncio.create_task(self.lab.resume(), name="suncore-lab-resume")

    async def _start_ha_entities(self) -> None:
        """The MQTT entity surface runs beside the control layer and never blocks it."""
        events = SiteEventBuffer(self.clock)
        service = build_ha_entities(self, self._on_mqtt_refusal, events)
        if service is None:
            return
        self.site_events = events
        self.ha_entities = service
        self._unsubscribers.append(self.add_change_listener(service.refresh))
        self._unsubscribers.append(self.add_control_listener(service.refresh))
        await service.start()

    async def _start_notifications(self) -> None:
        """Notifications run beside the control layer; a failure never stops the application."""
        service = build_notifications(self)
        if service is None:
            return
        self.notifications = service
        service.add_signal_listener(self._on_site_signal)
        await service.start()

    def _on_site_signal(self, signal: SiteSignal) -> None:
        """An island, section 14a, program, cheap window or EV target event of the notification
        rules becomes an entry of the MQTT ``events`` entity (whatever the push says)."""
        if self.site_events is None:
            return
        self.site_events.offer(SiteEvent(signal.type, dict(signal.attrs)))
        if self.ha_entities is not None:
            self.ha_entities.refresh()

    def _on_mqtt_refusal(self, object_id: str, reason: Reason) -> None:  # noqa: ARG002
        """A raise from Home Assistant was refused: tell the user once an hour per entity."""
        service = self.notifications
        if service is None:
            return
        now = self.clock()
        service.post(
            NotifyEvent(
                Category.SAFETY,
                f"mqtt_raise_refused:{object_id}:{now:%Y%m%d%H}",
                Reason(key="notify.safety.mqtt_raise_refused", args={"entity": object_id}),
                now,
            )
        )

    def ha_entities_status(self) -> HaEntitiesStatus:
        if self.ha_entities is None:
            return HaEntitiesStatus(BrokerState.DISABLED, None, 0, "mqtt.reason.not_enabled")
        return self.ha_entities.status

    async def ha_entities_republish(self) -> bool:
        return self.ha_entities is not None and await self.ha_entities.republish()

    def notifications_status(self) -> NotifyStatus:
        if self.notifications is None:
            return NotifyStatus(ActionsState.PENDING, "notify.reason.no_targets", 0, 0, 0, 0)
        return self.notifications.status

    def notify_entity_targets(self) -> list[str]:
        return [m.entity_id for m in self.catalogue.metas() if m.domain == "notify"]

    async def notifications_test(self) -> TestResult:
        if self.notifications is None:
            return TestResult(0, 0, "notify.reason.no_targets")
        return await self.notifications.send_test()

    async def _load_live_sections(self) -> None:
        self.site = await self.config.get_site()
        devices = await self.config.get("devices")
        assert devices is None or isinstance(devices, DevicesConfig)
        self.devices = devices
        region = await self.config.get("region")
        assert region is None or isinstance(region, RegionConfig)
        self.region = region
        goals = await self.config.get("goals")
        assert goals is None or isinstance(goals, GoalsConfig)
        self.goals = goals
        forecast = await self.config.get("forecast")
        assert forecast is None or isinstance(forecast, ForecastConfig)
        self.forecast = forecast
        tariff = await self.config.get("tariff")
        assert tariff is None or isinstance(tariff, TariffConfig)
        self.tariff_config = tariff
        battery = await self.config.get("battery")
        assert battery is None or isinstance(battery, BatterySettings)
        self.battery_config = battery
        inverter = await self.config.get("inverter")
        assert inverter is None or isinstance(inverter, InverterConfig)
        self.inverter_config = inverter
        expert = await self.config.get("expert")
        assert expert is None or isinstance(expert, ExpertConfig)
        self.expert = expert
        await self._load_modes()

    async def _load_modes(self) -> None:
        operation = await self.config.get("operation")
        assert operation is None or isinstance(operation, OperationConfig)
        self.modes.update(operation)

    def timezone(self) -> tzinfo:
        """The site's time zone (the notification service reads it)."""
        return self._timezone()

    def _timezone(self) -> tzinfo:
        """The site time zone: the region's, else Home Assistant's, else UTC (a warning)."""
        name = self.region.timezone if self.region is not None else self._ha_timezone
        if name is not None:
            try:
                return ZoneInfo(name)
            except (ZoneInfoNotFoundError, ValueError, OSError):
                log.warning("control.unknown_timezone", timezone=name)
        else:
            log.warning("control.timezone_unknown_using_utc")
        return UTC

    # --- planner runtime (Phase 4 WP9) ---------------------------------------------------------

    def _new_planning(self) -> PlanningService:
        return PlanningService(
            self._collect_planning,
            self._live_reading,
            clock=self.clock,
            sleep=self.control_sleep,
            settings=self._planning_settings(),
            store=self.plans,
        )

    def _planning_settings(self) -> PlanningSettings:
        """The app options, then the expert overrides on top (``planner.*`` parameters)."""
        base = PlanningSettings(
            budget_s=self.settings.planner_budget_s, mip_gap=self.settings.planner_mip_gap
        )
        changes = overrides_for(self.expert, "planner")
        return replace(base, **changes) if changes else base

    def _start_planning(self) -> None:
        if self.planning is not None and self._started and self._planning_task is None:
            self._planning_task = asyncio.create_task(self.planning.run(), name="suncore-planner")

    def _planning_event(self, trigger: Trigger) -> None:
        if self.planning is not None:
            self.planning.request(trigger)

    def _live_reading(self) -> LiveReading:
        flows = self.flows()
        if flows is None:
            return LiveReading()
        soc, grid = flows.battery_soc_pct, flows.grid_w
        return LiveReading(
            soc_pct=soc.value if soc.quality is Quality.OK else None,
            grid_w=grid.value if grid.quality is Quality.OK else None,
        )

    async def _collect_planning(self, now: datetime, previous: Plan | None) -> PlanningSnapshot:
        """The planner's inputs from the services as they are now (``build_inputs``)."""
        site = self.site
        if site is None or self.connection.state is not ConnectionState.CONNECTED:
            return PlanningSnapshot(None, reason=Reason(key=planner_reasons.STATUS_NO_INPUTS))
        battery = await self._planning_battery()
        soc = self._live_reading().soc_pct
        if battery.model is not None and soc is None:
            return PlanningSnapshot(None, reason=Reason(key=planner_reasons.STATUS_WAITING_SOC))
        prices = None if self.tariff is None else self.tariff.prices(48.0, now)
        blended = None if self.pv_service is None else self.pv_service.blended(now)
        pv = None if blended is None else blended.series
        load: QuantileSeries | None = None
        load_reasons: tuple[Reason, ...] = ()
        if self.load_service is not None:
            load, choice = self.load_service.selected(now)
            load_reasons = self.load_service.planning_reasons(choice)
        risk = self._risk(now, battery, pv, load)
        devices = [] if self.devices is None else list(self.devices.devices)
        devices, thermal = await self._thermal_inputs(now, devices)
        await self.reload_ev_states()
        flex = FlexRequest(
            ev_states=dict(self._ev_states),
            ev_live=self._ev_live(),
            jobs=tuple(self.program_jobs.all_open()),
            temperatures_c={} if thermal is None else thermal.temperatures_c,
            outdoor_c=None if thermal is None else thermal.outdoor_c,
        )
        price_history = await self._price_history(now, prices)
        inputs = build_inputs(
            now,
            tz=self._blend_tz(),
            load=load,
            pv=pv,
            prices=prices,
            battery=battery,
            soc_pct=soc,
            goals=self.goals,
            site_battery=self._planning_site_battery(now),
            morning_buffer=risk.morning_buffer,
            evening_target=risk.evening_target,
            evening_at=risk.evening_at,
            devices=devices,
            import_limit_w=site.grid.import_limit_w,
            export_limit_w=export_limit_w(site),
            previous=previous,
            load_reasons=load_reasons,
            flex=flex,
            price_history=price_history,
            price_forecast=None if self.tariff is None else self.tariff.price_forecast(now),
            pv_outlook=None if self.pv_service is None else self.pv_service.outlook(now),
        )
        complete = (
            (prices is None or any(v is not None for v in prices.import_price.values))
            and (self.pv_service is None or pv is not None)
            and (self.load_service is None or load is not None)
        )
        return PlanningSnapshot(inputs, complete=complete)

    async def _price_history(
        self, now: datetime, prices: PriceSeries | None
    ) -> Sequence[PriceSeries]:
        """The stored end prices of the last days (ADR-0023); a read error only costs the
        estimate, never the plan."""
        if self.timeseries is None or prices is None:
            return ()
        window = TimeRange(start=now - timedelta(days=HISTORY_DAYS), end=now)
        try:
            return await self.timeseries.read_prices(prices.source_id, window)
        except Exception:
            log.exception("planning.price_history_failed")
            return ()

    async def _thermal_inputs(
        self, now: datetime, devices: list[DeviceConfig]
    ) -> tuple[list[DeviceConfig], FlexRequest | None]:
        """The heat pumps' learned models, probe temperatures and the outdoor forecast for the
        6-H thermal planner (PR 6-K). Without a thermal device the planner sees ``None``."""
        thermal = [d for d in devices if d.thermal is not None]
        if not thermal:
            return devices, None
        if self.thermal is not None:
            if self.thermal.due(now):
                try:
                    await self.thermal.refit([d for d in thermal if learnable(d)])
                except Exception:
                    log.exception("planning.thermal_refit_failed")
            devices = with_learned(devices, self.thermal.models)
        temperatures: dict[str, float] = {}
        for device in thermal:
            value = probe_temperature_c(self.cache, device)
            if value is not None:
                temperatures[device.id] = value
        outdoor = None if self.load_service is None else self.load_service.outdoor_forecast(now)
        return devices, FlexRequest(temperatures_c=temperatures, outdoor_c=outdoor)

    async def plan_view(self, hours: int) -> PlanView:
        if self.planning is None:
            msg = "the planner runtime is not built"
            raise RuntimeError(msg)
        return self.planning.view(hours)

    async def plan_status(self) -> PlanStatusView:
        if self.planning is None:
            msg = "the planner runtime is not built"
            raise RuntimeError(msg)
        return self.planning.status()

    async def replan(self) -> ReplanAck:
        if self.planning is None:
            msg = "the planner runtime is not built"
            raise RuntimeError(msg)
        return self.planning.request("manual")

    def plan_summary(self) -> PlanSummary:
        assert self.planning is not None
        return self.planning.summary()

    def add_plan_listener(self, listener: Callable[[], None]) -> Callable[[], None]:
        assert self.planning is not None
        return self.planning.add_listener(listener)

    # --- backtests (Phase 5 WP6) ---------------------------------------------------------

    async def _prepare_backtests(self) -> None:
        if self.timeseries is None or self.backtest_jobs is not None:
            return
        timeseries = self.timeseries
        self.backtest_jobs = BacktestJobs(
            BacktestRunStore(self.db, clock=self.clock),
            history=lambda: timeseries,
            site=self._backtest_site,
            today=lambda: self.clock().astimezone(self._blend_tz()).date(),
            busy=lambda: self.planning is not None and self.planning.busy,
        )
        await self.backtest_jobs.recover()

    def backtests(self) -> BacktestJobs | None:
        return self.backtest_jobs

    async def _backtest_site(self) -> BacktestSite | None:
        """The configuration of the moment as a plain value for a backtest (never written)."""
        site = self.site
        if site is None or not self._time_zone_settled():
            return None
        context = self._summary_context()
        pv_sources: tuple[str, ...] = ()
        if self.pv_service is not None:
            pv_sources = (BLENDED_SOURCE_ID, *self.pv_service.source_ids)
        load_sources = (
            ("load_profile",) if self.load_service is None else self.load_service.source_ids
        )
        planning = None if self.planning is None else self.planning.settings
        return BacktestSite(
            tz=context.tz,
            tz_name=context.tz_name,
            battery=await self._planning_battery(),
            site_battery=self._planning_site_battery(self.clock()),
            goals=self.goals,
            import_limit_w=site.grid.import_limit_w,
            export_limit_w=export_limit_w(site),
            price_source_id=context.price_source_id,
            export_fallback=context.export_fallback,
            currency=context.currency,
            pv_source_ids=pv_sources,
            load_source_ids=load_sources,
            budget_s=BACKTEST_BUDGET_S,
            mip_gap=DEFAULT_MIP_GAP if planning is None else planning.mip_gap,
        )

    # --- tariff (prices) --------------------------------------------------------

    def _build_tariff(self) -> None:
        """(Re)build the price service from the stored tariff, region and site.

        Without a tariff or a region there is nothing to build; an unusable tariff (missing
        template, tiered export without the plant size) is logged and leaves the service off.
        """
        self.tariff = None
        tariff, region = self.tariff_config, self.region
        if tariff is None or region is None:
            return
        try:
            self.tariff = build_tariff_service(
                tariff,
                region,
                self.site,
                self._timezone(),
                self.template_catalog,
                connection=self.connection,
                cache=self.cache,
                clock=self.clock,
                store=self.timeseries,
                refresh_interval_s=float(self.settings.tariff_refresh_interval_s),
                tomorrow_after=self.settings.tariff_tomorrow_after,
                tomorrow_poll_s=float(self.settings.tariff_tomorrow_poll_s),
            )
        except ExportConfigError as exc:
            log.warning("tariff.export_unusable", error=exc.key, detail=exc.detail)
        if self.tariff is not None:
            self.tariff.add_listener(lambda: self._planning_event("prices"))
        if self.tariff is None:
            log.warning("tariff.service_not_built")

    def _start_tariff(self) -> None:
        if self.tariff is not None and self._started and self._tariff_task is None:
            self._tariff_task = asyncio.create_task(
                self.tariff.run(self.control_sleep), name="suncore-tariff"
            )

    async def _stop_tariff(self) -> None:
        task, self._tariff_task = self._tariff_task, None
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task

    async def _rebuild_tariff(self) -> None:
        """Replace the price service after a ``tariff``, ``region`` or ``site`` change."""
        await self._stop_tariff()
        self._build_tariff()
        self._start_tariff()
        self._notify()

    async def prices(self, hours: int) -> PriceReport:
        if self.tariff is None:
            raise TariffNotConfiguredError
        return self.tariff.report(hours=float(hours))

    def _new_stack(
        self, *, after_handover: bool = False, predecessor: SafetyGate | None = None
    ) -> ControlStack:
        devices = list(self.devices.devices) if self.devices is not None else []
        site = self.site
        settings = apply_controller(
            self.control_settings
            or ControlSettings(tick_s=float(self.settings.controller_interval_s)),
            self.expert,
        )
        stack = ControlStack(
            self.connection,
            site=site,
            devices=devices,
            clock=self.clock,
            sleep=self.control_sleep,
            settings=settings,
            modes=self.modes,
            store=self.runtime_store,
            tz=self._timezone(),
            goals=self.goals,
            import_limit_w=None if site is None else site.grid.import_limit_w,
            reserve_soc_pct=self._reserve_soc_pct(),
            live_reserve=self._live_reserve_soc_pct,
            cadences=merge_cadences(device_cadences(devices), self.extra_cadences),
            sink=self._record_decision,
            on_measurements=self.recorder.record,
            cache=self.cache,
            power_store=self.power_store,
            attach=False,
            after_handover=after_handover,
            predecessor=predecessor,
            defer_recover=not self._time_zone_settled(),
            plan_provider=None if self.planning is None else self.planning.active_plan,
            battery=self._battery_wiring(),
            grid_monitor=self._grid_monitor(),
            ev_states=self._ev_states.get,
            programs=self.program_jobs,
            on_program_event=self._program_event,
            evcc=self._evcc_bus(devices),
            inverter=self._inverter_wiring(),
        )
        stack.add_listener(self._notify_control)
        return stack

    @property
    def program_jobs(self) -> ProgramJobBook:
        """The open program jobs (PR 6-L); one book for the life of the process, so a rebuilt
        control stack keeps them."""
        if self._programs is None:
            self._programs = ProgramJobBook(self.flex_store)
        return self._programs

    def _program_event(self, event: ProgramEvent) -> None:
        """A program event (start now, done, missed) as a notification (6-E)."""
        service = self.notifications
        if service is None:
            return
        notice = program_notice(event, self._program_name, self._timezone())
        if notice is not None:
            service.post(notice)

    def _program_name(self, device_id: str) -> str:
        if self.devices is not None:
            for device in self.devices.devices:
                if device.id == device_id:
                    return device.name
        return device_id

    def _evcc_bus(self, devices: list[DeviceConfig]) -> EvccLink | None:
        """The MQTT link to evcc for the loadpoints of ``devices`` (PR 6-J), built on first need.

        The link outlives a rebuilt stack; its subscriptions follow the configured loadpoints.
        No loadpoint, demo mode or no learned store: no link (a loadpoint driver then reports
        its state unavailable and is never written).
        """
        if self.demo or self.is_lab:
            return None
        if self.evcc_link is None:
            if not any(isinstance(d.control, LoadpointControl) for d in devices):
                return None

            async def load_config() -> MqttConfig | None:
                stored = await self.config.get("mqtt")
                return stored if isinstance(stored, MqttConfig) else None

            self.evcc_link = EvccLink(
                load_config=load_config,
                services=supervisor_services_from_env(),
                clock=self.clock,
            )
        self.evcc_link.configure(devices)
        if self._started:
            self.evcc_link.ensure_started()  # first loadpoint added after start-up (B2)
        return self.evcc_link

    async def reload_ev_states(self) -> None:
        """Re-read ``flex_state`` (at start and every planning round, PR 6-I).

        A failed read keeps the last known states.
        """
        if self.flex_store is None:
            return
        try:
            states = await self.flex_store.all_ev()
        except Exception:
            log.exception("runtime.ev_states_failed")
            return
        self._ev_states.clear()
        self._ev_states.update({s.device_id: s for s in states})

    def _ev_live(self) -> dict[str, EvLive]:
        """Live vehicle data of every charger (``connected``, SoC) for the planner (PR 6-I)."""
        if self.stack is None or self.devices is None:
            return {}
        out: dict[str, EvLive] = {}
        for device in self.devices.devices:
            if not isinstance(device.control, ChargerControl | LoadpointControl):
                continue
            state = self.stack.device_state(device.id)
            if state is None:
                continue
            out[device.id] = EvLive(soc_pct=state.soc_pct, connected=state.connected)
        return out

    def _grid_monitor(self) -> GridMonitor:
        """Monthly peak and grid events (PR 6-F): persisted in ``timeseries.db`` when it is open;
        a rebuilt stack keeps the month's peak of the one it replaces."""
        tz = self._timezone()
        store = None if self.timeseries_db is None else GridStore(self.timeseries_db)
        monitor = GridMonitor(tz, store=store)
        previous = self.stack
        if previous is not None:
            now = self.clock()
            peak = previous.grid_monitor.month_peak_w(now)
            if peak is not None:
                monitor.seed(month_key(now, tz), peak)
        return monitor

    def _battery_policy_changed(self) -> bool:
        """A goals change moved the battery's effective grid-charge policy (the gate's copy)."""
        stack, wiring = self.stack, self._battery_wiring()
        held = None if stack is None else stack.battery_wiring
        if wiring is None or held is None:
            return (wiring is None) != (held is None)
        return wiring.policy != held.policy

    def _reserve_soc_pct(self) -> float | None:
        """The devices' battery reserve guard: ``core.battery.effective_reserve_pct`` (ADR-0013
        decision 3) with a battery model, else the site's minimum SoC as before."""
        site_battery = None if self.site is None else self.site.battery
        model = None if self.battery_config is None else self.battery_config.model
        if model is not None:
            return effective_reserve_pct(site_battery, model)
        return None if site_battery is None else site_battery.min_soc_pct

    def _live_reserve_soc_pct(self, now: datetime) -> float | None:
        """:meth:`_reserve_soc_pct` raised by the inverter's own minimum and the seasonal
        reserve; read once per tick by the control stack."""
        configured = self._reserve_soc_pct()
        if configured is None or self.battery_config is None or self.battery_config.model is None:
            return configured
        live = (self._inverter_min_soc_pct(), self._seasonal_reserve_pct(now))
        return max([configured, *(v for v in live if v is not None)])

    def _live_import_price(self, now: datetime) -> float | None:
        """The current quarter hour's import price from the tariff service (``None`` = unknown)."""
        tariff = self.tariff
        if tariff is None:
            return None
        try:
            values = tariff.prices(0.25, now).import_price.values
        except Exception:
            log.exception("battery.price_failed")
            return None
        return values[0] if values else None

    def _battery_wiring(self) -> BatteryWiring | None:
        """The battery as a controlled asset, or ``None`` (observe-only / unusable template)."""
        settings = self.battery_config
        if settings is None or settings.adapter_template_id is None or settings.model is None:
            return None
        identity = battery_identity_token(settings, self.site)
        template = self.template_catalog.get(settings.adapter_template_id)
        if identity is None or not isinstance(template, BatteryTemplate):
            log.warning("battery.adapter_template_missing", template=settings.adapter_template_id)
            return None
        goals = self.goals if self.goals is not None else GoalsConfig()
        return BatteryWiring(
            settings=settings,
            spec=template.adapter_spec(),
            identity=identity,
            reserve_pct=self._reserve_soc_pct(),
            policy=effective_grid_charge_policy(goals, settings),
            import_price=self._live_import_price,
        )

    def _live_export_price(self, now: datetime) -> float | None:
        """The current quarter hour's export price (``None`` = unknown: no dynamic 0 W)."""
        tariff = self.tariff
        if tariff is None:
            return None
        try:
            series = tariff.prices(0.25, now).export_price
        except Exception:
            log.exception("inverter.price_failed")
            return None
        values = None if series is None else series.values
        return values[0] if values else None

    def _inverter_wiring(self) -> InverterWiring | None:
        """The inverter limit as a controlled asset, or ``None`` (none or an unusable template).

        Without ``template_id`` the adapter's built-in template is used
        (:data:`DEFAULT_INVERTER_TEMPLATES`)."""
        config = self.inverter_config
        if config is None or config.adapter == "none":
            return None
        identity = config.identity_token()
        template_id = config.template_id or DEFAULT_INVERTER_TEMPLATES.get(config.adapter)
        template = None if template_id is None else self.template_catalog.get(template_id)
        if identity is None or not isinstance(template, InverterTemplate):
            log.warning("inverter.adapter_template_missing", template=template_id)
            return None
        return InverterWiring(
            config=config,
            spec=template.adapter_spec(),
            identity=identity,
            export_price=self._live_export_price,
        )

    async def _rebuild_stack(self) -> None:
        """Replace the control stack after a ``devices``/``site``/``region`` change.

        The old stack stops ticking and releases every device it controls (baseline restored)
        before the new one recovers from the persisted runtime; the emergency-stop flag and the
        device runtime survive in the store. A device that stays the same (identity and control
        unchanged) is released without breaking its minimum run/pause time - the new stack
        executes a deferred release - so a rename or an edit elsewhere cannot short-cycle it.
        """
        async with self._stack_lock:
            old, self.stack = self.stack, None
            if old is not None:
                await old.handover(self._unchanged_devices(old.device_configs))
            # Only a recovered stack can have taken anything over: before that the store holds
            # crash leftovers, which the new stack's recover releases at once.
            handed = old is not None and old.recovered
            new = self._new_stack(
                after_handover=handed, predecessor=old.gate if old is not None and handed else None
            )
            self.stack = new
            if self._started:
                await new.start()
                new.start_ticking()
        self._notify_control()
        self._start_history_rebuild()  # a site configured after the first connect

    def _unchanged_devices(self, previous: Mapping[str, DeviceConfig]) -> frozenset[str]:
        """Ids of the devices that are the same device, controlled the same way, after a change."""
        current = {d.id: d for d in (self.devices.devices if self.devices is not None else [])}
        return frozenset(
            device_id
            for device_id, before in previous.items()
            if (after := current.get(device_id)) is not None
            and identity_token(after) == identity_token(before)
            and after.control == before.control
        )

    async def _record_decision(self, decision: Decision) -> None:
        await self.decision_log.append(decision)

    async def prune_decisions(self) -> int:
        """One retention pass over the decision log; failures are logged, never raised."""
        try:
            return await self.decision_log.prune(self.clock())
        except Exception:
            log.exception("decision_log.prune_failed")
            return 0

    async def prune_plans(self) -> int:
        """One retention pass over the plan snapshots; failures are logged, never raised."""
        if self.plans is None:
            return 0
        try:
            return await self.plans.prune(self.clock())
        except Exception:
            log.exception("plan_snapshot.prune_failed")
            return 0

    async def _prune_loop(self) -> None:
        while True:
            await self.prune_decisions()
            await self.prune_plans()
            await self.sleep(self.prune_interval_s)

    # --- time series (timeseries.db) ---------------------------------------------

    async def _flush_loop(self) -> None:
        while True:
            await self.sleep(self.flush_interval_s)
            await self.recorder.flush()  # logs its own errors

    async def maintain_timeseries(self) -> bool:
        """The nightly job once: flush, downsample, retention, vacuum if worth it.

        Failures are logged, never raised; returns whether the job ran through.
        """
        if self.timeseries is None:
            return False
        try:
            await self.recorder.flush()  # the newest samples are aggregated too
            await self.timeseries.maintain(self.clock())
        except Exception:
            log.exception("timeseries.maintenance_failed")
            return False
        await self.update_day_summaries()
        self._schedule_forecast_accuracy()
        return True

    def _summary_context(self) -> SummaryContext:
        """What the day summaries are computed with, read anew on every use."""
        tz = self._blend_context().tz
        source = None if self.tariff is None else self.tariff.plan.source.source_id
        return SummaryContext(
            tz=tz,
            tz_name=self.region.timezone if self.region is not None else str(tz),
            has_battery=self.site is not None and self.site.battery is not None,
            battery=battery_model_of(
                self.site, None if self.battery_config is None else self.battery_config.model
            ),
            price_source_id=source,
            export_fallback=export_fallback_of(self.tariff_config),
            tariff_fingerprint=tariff_fingerprint(self.tariff_config),
            currency=None if self.region is None else self.region.currency,
        )

    async def update_day_summaries(self, *, catch_up: bool = False) -> None:
        """The frozen daily summaries (never raises): yesterday and a repair of the last week,
        or - after a statistics rebuild or backfill, and on the first run - the whole stored
        history. Skipped while the time zone is not known (a day cut at the wrong midnight
        would be frozen)."""
        if self.timeseries is None or not self._time_zone_settled():
            return
        job = DaySummaryJob(self.timeseries, self.clock)
        try:
            context = self._summary_context()
            if catch_up:
                await job.catch_up(context)
            else:
                await job.nightly(context)
        except Exception:
            log.exception("day_summary.failed")

    def _schedule_forecast_accuracy(self) -> None:
        """Run the accuracy statistics in the background (nightly timing unchanged)."""
        if (
            not self._started
            or (self.pv_service is None and self.load_service is None)
            or (self._accuracy_task is not None and not self._accuracy_task.done())
        ):
            return
        self._accuracy_task = asyncio.ensure_future(self.update_forecast_accuracy())

    async def update_forecast_accuracy(self) -> None:
        """The nightly forecast learning (never raises): PV (clipping, accuracy of the sources
        and of the blend, bias tables; the results go straight to the service), then the load
        forecast (accuracy, refit)."""
        await self._update_pv_learning()
        await self._update_load_learning()
        await self._record_accuracy_days()
        await self._update_battery_model()

    async def _update_battery_model(self) -> None:
        if self.battery_learner is not None:
            await self.battery_learner.nightly(
                await self._battery_settings(),
                house_measured=self.site is not None and self.site.house is not None,
            )

    async def _record_accuracy_days(self) -> None:
        """``accuracy_day``: yesterday's error per source (never raises)."""
        if self.timeseries is None or not self._time_zone_settled():
            return
        sources: list[AccuracySource] = []
        if self.pv_service is not None:
            sources.extend(
                AccuracySource(source_id, "pv")
                for source_id in (*self.pv_service.source_ids, BLENDED_SOURCE_ID)
            )
        if self.load_service is not None:
            sources.extend(
                AccuracySource(source_id, "load", self.load_service.base_load_series)
                for source_id in self.load_service.source_ids
            )
        if not sources:
            return
        try:
            await record_accuracy_days(
                self.timeseries,
                sources,
                now=self.clock(),
                tz=self._blend_context().tz,
                is_clipped=clip_filter(self._clipped),
            )
        except Exception:
            log.exception("accuracy_day.failed")

    async def _update_load_learning(self) -> None:
        service = self.load_service
        if service is None:
            return
        try:
            await service.nightly(self.clock())
        except Exception:
            log.exception("forecast.load.nightly_failed")
            return
        if self.timeseries is None or self.learned is None:
            return
        context = self._blend_context()
        try:
            self.risk_model = await learn_net_errors(
                self.timeseries,
                self.learned,
                self.clock(),
                tz=context.tz,
                plant=context.plant,
                base_reader=service.base_load_series,
                is_clipped=clip_filter(self._clipped),
            )
        except Exception:
            log.exception("forecast.risk.nightly_failed")

    async def _load_risk_model(self) -> None:
        if self.learned is None:
            return
        try:
            self.risk_model = (await load_error_model(self.learned)).model
        except Exception:
            log.exception("forecast.risk.load_failed")

    async def _battery_settings(self) -> BatterySettings:
        """The settings as stored."""
        stored = await self.config.get("battery")
        return stored if isinstance(stored, BatterySettings) else BatterySettings()

    async def _planning_battery(self) -> BatterySettings:
        """The settings with the learned capacity and efficiency: for plans and forecasts only,
        never for the gate (ADR-0027)."""
        settings = await self._battery_settings()
        return settings if self.battery_learner is None else self.battery_learner.planned(settings)

    def _inverter_min_soc_pct(self) -> float | None:
        """The minimum SoC set in the inverter, the last known value during a gap."""
        settings = self.battery_config
        ref = None if settings is None else settings.inverter_min_soc
        if settings is None or ref is None:
            return None
        value = read_inverter_min_soc(self.cache, ref.entity_id)
        top = 100.0 if settings.model is None else settings.model.max_soc_pct
        # At or above the upper end nobody sets a minimum: a wrong entity or a glitch.
        if value is not None and value < top:
            self._inverter_min_soc = (ref.entity_id, value)
        held = self._inverter_min_soc
        return held[1] if held is not None and held[0] == ref.entity_id else None

    def _seasonal_reserve_pct(self, now: datetime) -> float | None:
        settings = self.battery_config
        if settings is None or settings.seasonal_reserve is None:
            return None
        return settings.seasonal_floor_pct(now.astimezone(self._blend_tz()).month)

    def _planning_site_battery(self, now: datetime) -> BatteryConfig | None:
        """The site battery with the live floors in its minimum SoC (``core.raise_floor``)."""
        return raise_floor(
            None if self.site is None else self.site.battery,
            self._inverter_min_soc_pct(),
            self._seasonal_reserve_pct(now),
        )

    async def battery_model(self) -> BatteryModelView:
        """What SunCore learned about the battery and the floor in force, with its source."""
        now = self.clock()
        settings = await self._battery_settings()
        floor = self._live_reserve_soc_pct(now) if settings.model is not None else None
        inverter = self._inverter_min_soc_pct()
        source: FloorSource = "settings"
        if floor is not None and floor > (self._reserve_soc_pct() or 0.0):
            source = "inverter" if inverter is not None and inverter >= floor else "season"
        return BatteryModelView(
            learned=None if self.battery_learner is None else self.battery_learner.out(settings),
            floor_pct=floor,
            floor_source=source,
            inverter_min_soc_pct=inverter,
            inverter_min_soc_suggestion=(
                suggest_inverter_min_soc(self.catalogue.browse)
                if settings.inverter_min_soc is None
                else None
            ),
        )

    def _risk(
        self,
        now: datetime,
        settings: BatterySettings,
        pv: QuantileSeries | None,
        load: QuantileSeries | None,
    ) -> RiskView:
        target = None if self.goals is None else self.goals.battery_target
        context = self._blend_context()
        return risk_view(
            now,
            pv=pv,
            load=load,
            settings=settings,
            user_target_pct=None if target is None else target.soc_pct,
            site_battery=self._planning_site_battery(now),
            model=self.risk_model,
            min_history_days=(
                30 if self.forecast is None else self.forecast.learning.min_history_days
            ),
            tz=context.tz,
            plant=context.plant,
        )

    async def forecast_risk(self) -> RiskView:
        """Morning buffer, evening target and their windows as the planner would get them."""
        now = self.clock()
        blended = None if self.pv_service is None else self.pv_service.blended(now)
        return self._risk(
            now,
            await self._planning_battery(),
            None if blended is None else blended.series,
            None if self.load_service is None else self.load_service.forecast(now),
        )

    async def _update_pv_learning(self) -> None:
        if self.timeseries is None or self.learned is None or self.pv_service is None:
            return
        if self._ha_location is None:
            await self._learn_ha_location()
        service = self.pv_service
        context = self._blend_context()
        try:
            result = await run_nightly(
                self.timeseries,
                self.learned,
                service.source_ids,
                self.clock(),
                LearningContext(
                    tz=context.tz, plant=context.plant, export_limit_w=export_limit_w(self.site)
                ),
            )
        except Exception:
            log.exception("forecast.accuracy_failed")
            return
        self._clipped = result.clipped
        if self.pv_service is service:
            await self._load_pv_learning()

    # --- PV forecast (Phase 4 WP5) ---------------------------------------------------

    def _new_pv_service(self) -> PvForecastService | None:
        service = self._build_pv_service()
        if service is not None:
            service.add_listener(lambda: self._planning_event("forecast"))
        return service

    def _build_pv_service(self) -> PvForecastService | None:
        return build_pv_forecast_service(
            self.forecast,
            catalog=self.template_catalog,
            connection=self.connection,
            cache=self.cache,
            clock=self.clock,
            sleep=self.control_sleep,
            store=self.timeseries,
            context=self._blend_context,
        )

    def _blend_context(self) -> BlendContext:
        """Time zone and plant geometry for the blend (read anew on every use: the site, the
        region and Home Assistant's location may change while the service runs)."""
        name = self.region.timezone if self.region is not None else self._ha_timezone
        tz: tzinfo = UTC
        if name is not None:
            with contextlib.suppress(ZoneInfoNotFoundError, ValueError, OSError):
                tz = ZoneInfo(name)
        lat, lon = self._ha_location or (None, None)
        arrays = [] if self.site is None else self.site.pv
        return BlendContext(tz=tz, plant=plant_geometry(lat, lon, arrays))

    def _remember_ha_version(self, config: Mapping[str, Any]) -> None:
        """``version`` of ``get_config`` (``Config.as_dict``, see ``ha-websocket-api.md``); the
        connection's ``auth_ok`` ``ha_version`` is the fallback."""
        version = config.get("version")
        if isinstance(version, str) and version:
            self.ha_core_version = version
            return
        fallback = getattr(self.connection, "ha_version", None)
        if self.ha_core_version is None and isinstance(fallback, str) and fallback:
            self.ha_core_version = fallback

    async def _learn_ha_location(self) -> None:
        """Home Assistant's ``latitude``/``longitude`` from ``get_config`` (verified in
        ``homeassistant/core_config.py`` ``Config.as_dict``); a failure keeps the fallback."""
        try:
            config = await self.connection.get_config()
        except (HAError, TimeoutError) as exc:
            log.warning("ha.get_config_failed", error=str(exc))
            return
        self._remember_ha_version(config)
        language = config.get("language")
        if isinstance(language, str) and language:
            self.ha_language = language
            if self.ha_entities is not None:
                self.ha_entities.refresh()
        lat, lon = config.get("latitude"), config.get("longitude")
        if (
            isinstance(lat, int | float)
            and isinstance(lon, int | float)
            and not isinstance(lat, bool)
            and not isinstance(lon, bool)
        ):
            self._ha_location = (float(lat), float(lon))

    async def _load_pv_learning(self) -> None:
        """Hand the stored accuracy records and bias tables to the PV service."""
        service = self.pv_service
        if service is None or self.learned is None:
            return
        try:
            accuracy = await load_accuracy(self.learned, service.source_ids)
            bias = await load_bias(self.learned)
        except Exception:
            log.exception("forecast.learning_load_failed")
            return
        service.set_learning(
            {k: v.records for k, v in accuracy.items()},
            {k: v for k, v in bias.items() if k in service.source_ids},
        )

    # --- load forecast (Phase 4 WP6) ------------------------------------------------

    def _new_load_service(self) -> LoadForecastService | None:
        service = self._build_load_service()
        if service is not None:
            service.add_listener(lambda: self._planning_event("forecast"))
        return service

    def _build_load_service(self) -> LoadForecastService | None:
        device_ids = () if self.devices is None else tuple(d.id for d in self.devices.devices)
        return build_load_forecast_service(
            self.forecast,
            device_ids,
            data=self.timeseries,
            learned=self.learned,
            connection=self.connection,
            cache=self.cache,
            clock=self.clock,
            sleep=self.control_sleep,
            tz=self._blend_tz,
        )

    def _blend_tz(self) -> tzinfo:
        return self._blend_context().tz

    def _start_load_task(self) -> None:
        if self.load_service is not None and (self._load_task is None or self._load_task.done()):
            self._load_task = asyncio.create_task(
                self.load_service.run(), name="suncore-load-forecast"
            )

    async def _rebuild_load_service(self) -> None:
        """Replace the load forecast after a ``forecast`` or ``devices`` change."""
        task, self._load_task = self._load_task, None
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        previous, self.load_service = self.load_service, self._new_load_service()
        if previous is not None and self.load_service is not None:
            self.load_service.adopt_weather(previous)
        if self._started:
            self._start_load_task()

    async def load_forecast(self, hours: int) -> LoadForecastView:
        if self.load_service is None:
            return LoadForecastService(None, None, clock=self.clock).view(hours)
        return self.load_service.view(hours)

    def _start_pv_task(self) -> None:
        if self.pv_service is not None and (self._pv_task is None or self._pv_task.done()):
            self._pv_task = asyncio.create_task(self.pv_service.run(), name="suncore-pv-forecast")

    async def _rebuild_pv_service(self) -> None:
        """Replace the PV forecast service after a ``forecast`` section change."""
        task, self._pv_task = self._pv_task, None
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        self.pv_service = self._new_pv_service()
        await self._load_pv_learning()
        if self._started:
            self._start_pv_task()

    async def pv_forecast(self, hours: int) -> PvForecastView:
        if self.pv_service is None:
            return PvForecastView(generated_at=self.clock(), hours=hours, sources=[], blended=None)
        return self.pv_service.view(hours)

    async def forecast_accuracy(self) -> ForecastAccuracyView:
        ids = [] if self.pv_service is None else [*self.pv_service.source_ids, BLENDED_SOURCE_ID]
        if self.load_service is not None:
            ids.extend(self.load_service.source_ids)
        stored = {} if self.learned is None else await load_accuracy(self.learned, ids)
        view = accuracy_view(ids, stored)
        if self.load_service is None:
            return view
        return view.model_copy(update={"load_model": self.load_service.model_view()})

    def next_maintenance_after(self, moment: datetime) -> datetime:
        """The first ``maintenance_time`` (site time zone, DST safe) strictly after ``moment``."""
        tz = self._timezone()
        local = moment.astimezone(tz)
        target = datetime.combine(local.date(), self.maintenance_time, tzinfo=tz)
        if target.astimezone(UTC) <= moment.astimezone(UTC):
            target = datetime.combine(
                local.date() + timedelta(days=1), self.maintenance_time, tzinfo=tz
            )
        return target.astimezone(UTC)

    def seconds_until_maintenance(self) -> float:
        """Seconds to the next ``maintenance_time`` in the site's time zone."""
        now = self.clock()
        return (self.next_maintenance_after(now) - now.astimezone(UTC)).total_seconds()

    async def _maintenance_loop(self) -> None:
        """Run at start, then at every ``maintenance_time``; wakes at most hourly.

        The target is always "the first 03:30 after the last run" in the *current* time zone, so
        a zone that becomes known later (Home Assistant's, after the first connect) moves the
        target instead of leaving a stale sleep, and one run can never happen twice.
        """
        await self.maintain_timeseries()
        last_run = self.clock()
        while True:
            remaining = (self.next_maintenance_after(last_run) - self.clock()).total_seconds()
            if remaining <= 0:
                await self.maintain_timeseries()
                last_run = self.clock()
                continue
            await self.sleep(min(remaining, MAINTENANCE_WAKE_S))

    def _start_history_rebuild(self) -> None:
        """Rebuild the 15-minute history from HA's statistics, once, in the background."""
        if (
            self._history_done
            or not self._started
            or self.timeseries is None
            or self.site is None
            or self.connection.state is not ConnectionState.CONNECTED
            or (self._history_task is not None and not self._history_task.done())
        ):
            return
        self._history_task = asyncio.create_task(self._rebuild_history(), name="suncore-history")

    async def _rebuild_history(self) -> None:
        """Rebuild until it succeeded once (marker in ``timeseries.db``), with back-off.

        A timeout or Home Assistant error is retried after 1, 5, 15 and then every 60 minutes;
        ``unknown_command`` (the recorder commands are not available, e.g. a proxy that does not
        forward them - UNVERIFIED) is final for this process and retried at the next start.
        """
        attempt = 0
        while True:
            store, site = self.timeseries, self.site
            if store is None or site is None:
                return
            try:
                if await store.get_meta(META_HISTORY_REBUILT) is None:
                    devices = () if self.devices is None else self.devices.devices
                    await rebuild_history(
                        self.connection, store, site, self.clock(), devices=devices
                    )
                    await store.set_meta(META_HISTORY_REBUILT, self.clock().isoformat())
                    if self.load_service is not None:
                        self.load_service.request_refit()  # the profiles can use it now
                if await store.get_meta(META_HISTORY_BACKFILLED) is None:
                    devices = () if self.devices is None else self.devices.devices
                    await backfill_history(
                        self.connection, store, site, self.clock(), devices=devices
                    )
                    await store.set_meta(META_HISTORY_BACKFILLED, self.clock().isoformat())
                    await self.update_day_summaries(catch_up=True)
            except asyncio.CancelledError:
                raise
            except CommandError as exc:
                log.warning("history.rebuild_failed", reason=exc.code, error=str(exc))
                if exc.code == "unknown_command":
                    break
            except (HAError, TimeoutError) as exc:
                log.warning("history.rebuild_failed", reason=type(exc).__name__, error=str(exc))
            except Exception:
                log.exception("history.rebuild_crashed")
                break
            else:
                break
            delay = REBUILD_BACKOFF_S[min(attempt, len(REBUILD_BACKOFF_S) - 1)]
            attempt += 1
            await self.sleep(delay)
        self._history_done = True

    async def _connect(self) -> None:
        try:
            await self.connection.connect()
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # AuthError and friends: reported via state, not fatal
            log.error("ha.connect_failed", error_type=type(exc).__name__, error=str(exc))
            return
        await self._prepare_control()
        await self._learn_ha_location()
        self._start_history_rebuild()

    def _time_zone_settled(self) -> bool:
        return self.region is not None or self._tz_learnt

    async def _prepare_control(self) -> None:
        """Learn Home Assistant's time zone, then let the stack recover (once per process).

        A time zone learnt *after* the first ``recover()`` rebuilt the stack in the middle of
        it (final review 3-B, N7); the stack therefore waits (``defer_recover``) until the zone
        is known or asking for it failed.
        """
        async with self._tz_lock:
            if not self._tz_learnt:
                try:
                    await self._learn_ha_timezone()
                finally:
                    self._tz_learnt = True
        if self.stack is not None:
            self.stack.allow_recover()

    async def _learn_ha_timezone(self) -> None:
        """Without a region the override resume time is local to Home Assistant's zone."""
        if self.region is not None:
            return
        try:
            config = await self.connection.get_config()
        except (HAError, TimeoutError) as exc:
            log.warning("ha.get_config_failed", error=str(exc))
            return
        self._remember_ha_version(config)
        name = config.get("time_zone")
        if isinstance(name, str) and name and name != self._ha_timezone:
            self._ha_timezone = name
            if self.region is None and self._started:
                await self._rebuild_stack()

    async def _stop_ha_surface(self) -> None:
        if self.notifications is not None:
            await self.notifications.stop()
            self.notifications = None
        if self.ha_entities is not None:
            await self.ha_entities.stop()
            self.ha_entities = None
        if self.evcc_link is not None:
            await self.evcc_link.stop()

    async def _stop_lab(self) -> None:
        """After the real devices are released; whatever the lab does, the rest is closed too."""
        task, self._lab_task = self._lab_task, None
        if task is not None:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        if self.lab is not None:
            try:
                await self.lab.shutdown()
            except Exception:
                log.exception("lab.shutdown_failed")

    async def stop(self) -> None:  # noqa: PLR0912 - one branch per owned object
        """Close in reverse order: release hardware control, connection, then database.

        ``ControlStack.shutdown()`` stops the tick loop, restores the takeover baselines within
        the gate's deadline while the HA connection is still open (fail-safe path, plan WP3) and
        saves the learned power models.
        """
        self._started = False
        if self._lab_task is not None:
            self._lab_task.cancel()  # awaited in ``_stop_lab``, after the hardware release
        for unsubscribe in self._unsubscribers:
            unsubscribe()
        self._unsubscribers.clear()
        control_tasks = (self._connect_task, self._tz_task)
        storage_tasks = (
            self._prune_task,
            self._flush_task,
            self._maintenance_task,
            self._history_task,
            self._pv_task,
            self._load_task,
            self._accuracy_task,
            self._tariff_task,
            self._planning_task,
            self._demo_user_task,
        )
        for task in (*control_tasks, *storage_tasks):
            if task is not None:
                task.cancel()
        for task in control_tasks:
            if task is not None:
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await task
        self._connect_task = self._prune_task = self._tz_task = None
        self._flush_task = self._maintenance_task = self._history_task = None
        self._pv_task = self._load_task = None
        self._tariff_task = None
        self._planning_task = None
        self._demo_user_task = None
        # Hardware release comes first: a running downsample or retention statement keeps the
        # (shielded) rollback of its cancelled task waiting, and a Pi can need seconds for it.
        # The storage tasks are awaited only after the devices are released.
        async with self._stack_lock:
            if self.stack is not None:
                await self.stack.shutdown()
        await self._stop_lab()
        if self.backtest_jobs is not None:
            await self.backtest_jobs.shutdown()
        for task in storage_tasks:
            if task is not None:
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await task
        late, self._accuracy_task = self._accuracy_task, None  # maybe scheduled while stopping
        if late is not None:
            late.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await late
        await self._stop_ha_surface()
        await self.catalogue.stop()
        await self.connection.close()
        await self.recorder.flush()
        if self.timeseries_db is not None:
            await self.timeseries_db.close()
        await self.db.close()
        if self._tempdir is not None:
            self._tempdir.cleanup()
            self._tempdir = None

    # --- entity feed ----------------------------------------------------------

    def _notify(self) -> None:
        for listener in list(self._listeners):
            try:
                listener()
            except Exception:
                log.exception("change listener failed")

    def _notify_control(self) -> None:
        for listener in list(self._control_listeners):
            try:
                listener()
            except Exception:
                log.exception("control listener failed")

    def _on_entities(self, update: EntityUpdate) -> None:
        self.cache.ingest(update)  # the cache first: the stack reads it
        self._last_update = self.real_clock()
        if self.pv_service is not None:
            self.pv_service.on_entities(update.changed)
        if self.stack is not None:
            self.stack.on_update(update)
        if self.tariff is not None and not self.tariff.watched_entities_isdisjoint(update.changed):
            self.tariff.notify_changed()
        self._notify()

    def _on_state(self, state: ConnectionState) -> None:
        if self.stack is not None:
            self.stack.on_state(state)
        if state is ConnectionState.CONNECTED and self.tariff is not None:
            self.tariff.reset_backoff()  # the failures were the missing connection
        if (
            state is ConnectionState.CONNECTED
            and self._started
            and not self._time_zone_settled()
            and self._tz_task is None
        ):
            self._tz_task = asyncio.ensure_future(self._prepare_control())
        if state is ConnectionState.CONNECTED and self.pv_service is not None:
            self.pv_service.wake()  # (re)connected: refresh the forecasts now, not in 30 min
        self._notify()
        for listener in list(self._health_listeners):
            try:
                listener()
            except Exception:
                log.exception("health listener failed")

    async def _resubscribe(self) -> None:
        refs = list(self.site.entity_refs()) if self.site else []
        if self.devices is not None:
            refs.extend(self.devices.entity_refs())
        if self.forecast is not None:
            refs.extend(self.forecast.entity_refs())
        if self.tariff_config is not None:
            refs.extend(self.tariff_config.entity_refs())
        if self.battery_config is not None:
            refs.extend(self.battery_config.entity_refs())
        if self.inverter_config is not None and self.inverter_config.limit_entity is not None:
            refs.append(self.inverter_config.limit_entity)
        ids = list(dict.fromkeys(r.entity_id for r in refs))
        try:
            await self.connection.subscribe_entities(ids)
        except (HAError, TimeoutError) as exc:
            log.warning("ha.subscribe_failed", error=str(exc), reason=type(exc).__name__)

    # --- api.Services -----------------------------------------------------------

    @property
    def version(self) -> str:
        return __version__

    @property
    def mode(self) -> str:
        return self.modes.global_mode().value

    @property
    def max_import_bytes(self) -> int:
        return self.settings.max_import_bytes

    @property
    def peer_policy(self) -> PeerPolicy:
        # Under Supervisor only the ingress gateway may connect. Without
        # Supervisor (demo, devcontainer, direct mode) the API is loopback-only
        # unless SUNCORE_ALLOW_ANY_PEER=1 is set explicitly (plan WP5).
        if self.settings.allow_any_peer:
            return PeerPolicy(enforce=False)
        if self.supervised:
            return PeerPolicy(enforce=True, allowed_peers=(SUPERVISOR_INGRESS_PEER,))
        return PeerPolicy(enforce=True, allowed_peers=LOOPBACK_PEERS)

    @property
    def static_dir(self) -> Path | None:
        return self.settings.static_dir

    async def health(self) -> HealthReport:
        try:
            db_ok = await self.db.check()
        except Exception:
            db_ok = False
        age = (
            None
            if self._last_update is None
            else (self.real_clock() - self._last_update).total_seconds()
        )
        return HealthReport(
            ha_state=self.connection.state.value,
            ha_last_update_age_s=age,
            db_ok=db_ok,
            version=__version__,
        )

    async def get_site(self) -> SiteConfig | None:
        return self.site

    async def put_site(self, site: SiteConfig) -> None:
        await self.put_section("site", site)

    async def get_section(self, name: str) -> BaseModel | None:
        """Stored section (``None`` if never stored); raises ``UnknownSectionError``."""
        return await self.config.get(name)

    async def put_section(self, name: str, model: BaseModel) -> BaseModel:
        """Store any config section and apply it to the running control layer.

        Returns what was stored.

        * ``site``, ``devices``: resubscribe the entities; a change rebuilds the control stack
          (the old one releases its devices first). Putting ``devices`` also drops the stored
          non-shadow mode of devices whose identity changed from ``operation`` (they start in
          shadow);
        * ``region`` (time zone) rebuilds the stack, ``goals`` apply at the next tick;
        * ``operation``: the full document may keep or *lower* modes only. Raising a mode goes
          through :meth:`set_global_mode` / :meth:`set_device_mode`, the latter with the device's
          identity token, so a stale document cannot grant a mode to a device that was re-mapped
          meanwhile (``ModeRaiseRejectedError``). Lowered devices are released.
        """
        if name in ("operation", "devices", "battery", "site", "inverter"):
            # Serialised with the mode changes: the raise check and the identity rule of a
            # devices put judge the modes that are stored when they run.
            async with self._operation_lock:
                stored = await self._put_section(name, model)
        else:
            stored = await self._put_section(name, model)
        if name in PLANNING_SECTIONS:
            self._planning_event("config")
        if name == "mqtt" and self.ha_entities is not None:
            self.ha_entities.reconfigure()
        if name == "notifications" and self.notifications is not None:
            self.notifications.reconfigure()
        if name == "mqtt" and self.evcc_link is not None:
            self.evcc_link.reconfigure()
        self._notify()
        return stored

    async def _put_section(self, name: str, model: BaseModel) -> BaseModel:
        if name == "operation":
            assert isinstance(model, OperationConfig)
            self._reject_raise(model)
        before = (self.site, self.devices, self.region)
        stored = await self.config.put(name, model)
        if name == "operation":
            assert isinstance(stored, OperationConfig)
            await self._apply_operation(stored)
        else:
            await self._apply_stored(name, stored, before)
        return stored

    def _store_planning_input(self, name: str, stored: BaseModel) -> None:
        if name == "forecast":
            assert isinstance(stored, ForecastConfig)
            self.forecast = stored
        elif name == "tariff":
            assert isinstance(stored, TariffConfig)
            self.tariff_config = stored

    async def _apply_stored(  # noqa: PLR0912 - one branch per section
        self,
        name: str,
        stored: BaseModel,
        before: tuple[SiteConfig | None, DevicesConfig | None, RegionConfig | None],
    ) -> None:
        if name == "site":
            assert isinstance(stored, SiteConfig)
            self.site = stored
        elif name == "devices":
            assert isinstance(stored, DevicesConfig)
            self.devices = stored
            await self._load_modes()  # the identity rule may have dropped modes
        elif name == "region":
            assert isinstance(stored, RegionConfig)
            self.region = stored
        elif name == "goals":
            assert isinstance(stored, GoalsConfig)
            self.goals = stored
            if self.stack is not None:
                self.stack.set_goals(stored)
        elif name == "battery":
            assert isinstance(stored, BatterySettings)
            self.battery_config = stored
            await self._load_modes()  # the identity rule may have dropped the battery mode
        elif name == "inverter":
            assert isinstance(stored, InverterConfig)
            self.inverter_config = stored
            await self._load_modes()  # a changed adapter dropped the inverter mode
        elif name == "expert":
            assert isinstance(stored, ExpertConfig)
            await self._apply_expert(stored)
        else:
            self._store_planning_input(name, stored)
        if name == "site":
            await self._load_modes()  # the site's battery entities are battery identity
        if name in RESUBSCRIBE_SECTIONS:
            await self._resubscribe()
        if name in ("battery", "inverter") or (name == "goals" and self._battery_policy_changed()):
            await self._rebuild_stack()  # adapter, reserve or grid-charge policy changed
        if name == "tariff" or (self.site, self.region) != before[::2]:
            await self._rebuild_tariff()
        if (self.site, self.devices, self.region) != before:
            await self._rebuild_stack()
        if name == "forecast":
            await self._rebuild_pv_service()
        if name in ("forecast", "devices"):
            await self._rebuild_load_service()
        if name == "devices":
            await self._sync_modes()

    async def _apply_expert(self, stored: ExpertConfig) -> None:
        """Hot-apply the expert overrides (Phase 5 WP5): the planner settings are swapped in
        place, a changed controller or safety value rebuilds the control stack - the same
        hand-over every device edit goes through (the old gate releases, the new one recovers),
        so a new write interval or switch limit never applies half-way."""
        before = overrides_for(self.expert, "controller")
        self.expert = stored
        if self.planning is not None:
            self.planning.update_settings(self._planning_settings())
        if overrides_for(stored, "controller") != before:
            await self._rebuild_stack()

    # --- operating modes ----------------------------------------------------------

    def _reject_raise(self, new: OperationConfig) -> None:
        current = self.modes.operation
        if new.mode.rank > current.mode.rank:
            raise ModeRaiseRejectedError("global")
        for device_id, mode in new.device_modes.items():
            if mode.rank > current.device_modes.get(device_id, OperatingMode.SHADOW).rank:
                raise ModeRaiseRejectedError(device_id)
        if new.battery_mode.rank > current.battery_mode.rank:
            raise ModeRaiseRejectedError("battery")
        if new.inverter_mode.rank > current.inverter_mode.rank:
            raise ModeRaiseRejectedError("inverter")

    async def _sync_modes(self) -> None:
        if self.stack is not None:
            await self.stack.gate.sync_modes()
        self._notify_control()

    async def _apply_operation(self, operation: OperationConfig) -> None:
        self.modes.update(operation)
        await self._sync_modes()

    async def set_global_mode(self, mode: OperatingMode) -> OperationConfig:
        async with self._operation_lock:
            current = self.modes.operation
            stored = await self.config.put("operation", current.model_copy(update={"mode": mode}))
            assert isinstance(stored, OperationConfig)
            await self._apply_operation(stored)
        self._notify()
        return stored

    async def set_device_mode(
        self, device_id: str, mode: OperatingMode, identity: str | None
    ) -> OperationConfig:
        # The identity is checked under the lock that also serialises ``devices`` puts: a
        # re-mapping cannot slip in between the check and the stored mode.
        async with self._operation_lock:
            device = next(
                (d for d in (self.devices.devices if self.devices else []) if d.id == device_id),
                None,
            )
            if device is None:
                raise UnknownDeviceError(device_id)
            if mode is not OperatingMode.SHADOW and identity != identity_token(device):
                raise DeviceIdentityChangedError(device_id)
            current = self.modes.operation
            modes = dict(current.device_modes)
            if mode is OperatingMode.SHADOW:
                modes.pop(device_id, None)  # missing = shadow
            else:
                modes[device_id] = mode
            stored = await self.config.put(
                "operation", current.model_copy(update={"device_modes": modes})
            )
            assert isinstance(stored, OperationConfig)
            await self._apply_operation(stored)
        self._notify()
        return stored

    async def set_battery_mode(self, mode: OperatingMode, identity: str | None) -> OperationConfig:
        """The battery's mode (ADR-0013 decision 6): raising it needs its identity token."""
        async with self._operation_lock:
            token = battery_identity_token(self.battery_config, self.site)
            if mode is not OperatingMode.SHADOW:
                if token is None:
                    raise BatteryNotControllableError("battery")
                if identity != token:
                    raise DeviceIdentityChangedError("battery")
            current = self.modes.operation
            stored = await self.config.put(
                "operation", current.model_copy(update={"battery_mode": mode})
            )
            assert isinstance(stored, OperationConfig)
            await self._apply_operation(stored)
        self._notify()
        return stored

    async def set_inverter_mode(self, mode: OperatingMode, identity: str | None) -> OperationConfig:
        """The inverter limit's mode (PR 6-G): raising it needs the adapter's identity token;
        until ``inverter.limit_verified`` the gate runs it at most assisted (X6)."""
        async with self._operation_lock:
            config = self.inverter_config
            token = None if config is None else config.identity_token()
            if mode is not OperatingMode.SHADOW:
                if token is None:
                    raise InverterNotControllableError("inverter")
                if identity != token:
                    raise DeviceIdentityChangedError("inverter")
            current = self.modes.operation
            stored = await self.config.put(
                "operation", current.model_copy(update={"inverter_mode": mode})
            )
            assert isinstance(stored, OperationConfig)
            await self._apply_operation(stored)
        self._notify()
        return stored

    # --- inverter limit verification (PR 7-J, plan phase 7 WP8) ---------------------------

    def inverter_verification(self) -> VerificationView:
        """The procedure's view, with the adapter facts of the *current* configuration."""
        procedure = self._verification
        view = procedure.view() if procedure is not None else VerificationView()
        stack, config = self.stack, self.inverter_config
        driver = None if stack is None else stack.inverter_driver
        return view.model_copy(
            update={
                "adapter": driver is not None,
                "capability": None if driver is None else driver.capability,
                "verified": config is not None and config.verified,
                "last": None if config is None else config.last_verification,
            }
        )

    async def start_inverter_verification(self) -> VerificationView:
        stack = self.stack
        if stack is None or stack.inverter_driver is None:
            raise VerificationRefusedError((Reason(key="verify.no_adapter"),))
        current = self._verification
        if current is not None and current.active:
            raise VerificationRefusedError((Reason(key="verify.already_running"),))
        procedure = InverterVerification(stack, on_finished=self._verification_finished)
        reasons = procedure.start()
        if reasons:
            raise VerificationRefusedError(reasons)
        self._verification = procedure
        stack.verification = procedure
        self._notify_control()
        return self.inverter_verification()

    async def confirm_inverter_verification(self) -> VerificationView:
        procedure = self._verification
        if procedure is None or procedure.phase is not VerificationPhase.READY:
            raise VerificationRefusedError((Reason(key="verify.nothing_to_confirm"),))
        await procedure.confirm()
        self._notify_control()
        return self.inverter_verification()

    async def abort_inverter_verification(self) -> VerificationView:
        procedure = self._verification
        if procedure is not None:
            await procedure.abort()
        self._notify_control()
        return self.inverter_verification()

    def _verification_finished(
        self, record: InverterVerificationRecord, verified: bool | None
    ) -> None:
        """Store the outcome in a task of its own: the call comes from inside the stack's tick,
        and storing the ``inverter`` section rebuilds the stack."""
        task = asyncio.ensure_future(self._store_verification(record, verified))
        self._verification_tasks.add(task)
        task.add_done_callback(self._verification_tasks.discard)

    async def _store_verification(
        self, record: InverterVerificationRecord, verified: bool | None
    ) -> None:
        try:
            async with self._operation_lock:
                before = (self.site, self.devices, self.region)
                stored = await self.config.record_inverter_verification(record, verified=verified)
                if stored is not None:
                    await self._apply_stored("inverter", stored, before)
        except Exception:
            log.exception("runtime.verification_store_failed")
        self._notify_control()

    # --- EV, programs, grid (PR 6-M) ----------------------------------------------------

    def _device_config(self, device_id: str) -> DeviceConfig:
        device = next(
            (d for d in (self.devices.devices if self.devices else []) if d.id == device_id), None
        )
        if device is None:
            raise UnknownDeviceError(device_id)
        return device

    def ev_state_snapshot(self) -> dict[str, EvState]:
        """The runtime EV mode and target of every charger (a copy; read only)."""
        return dict(self._ev_states)

    async def flex_view(self, device_id: str) -> tuple[EvState | None, ProgramJob | None]:
        self._device_config(device_id)
        return self._ev_states.get(device_id), self.program_jobs.current(device_id)

    async def set_ev_state(self, device_id: str, mode: EvMode, target: EvTarget | None) -> EvState:
        """The runtime EV mode and target (``flex_state``); the controller reads it next tick."""
        device = self._device_config(device_id)
        if not isinstance(device.control, ChargerControl | LoadpointControl):
            raise NotAnEvError(device_id)
        now = self.clock()
        if mode is EvMode.TARGET and target is not None:
            if target.by <= now:
                raise EvTargetError("api.error.ev_target_past")
            if target.by > now + MAX_HORIZON:
                raise EvTargetError("api.error.ev_target_far")
        state = EvState(
            device_id=device_id,
            mode=mode,
            target=target if mode is EvMode.TARGET else None,
            updated_at=self.clock(),
        )
        if self.flex_store is not None:
            try:
                await self.flex_store.put_ev(state)
            except Exception as exc:
                log.exception("runtime.ev_persist_failed", device_id=device_id)
                raise FlexStoreError(device_id) from exc
        self._ev_states[device_id] = state
        self._planning_event("manual")
        self._notify_control()
        return state

    async def arm_program(self, device_id: str, deadline: datetime) -> ProgramJob:
        device = self._device_config(device_id)
        job = await self.program_jobs.arm(device, deadline, now=self.clock())
        self._planning_event("manual")
        self._notify_control()
        return job

    async def cancel_program(self, device_id: str) -> ProgramJob:
        self._device_config(device_id)
        job = await self.program_jobs.cancel(device_id, now=self.clock())
        self._planning_event("manual")
        self._notify_control()
        return job

    async def grid_status(self) -> GridStatus:
        now = self.clock()
        tz = self._timezone()
        monitor = None if self.stack is None else self.stack.grid_monitor
        peak = None if monitor is None else monitor.month_peak_w(now)
        shaving = None if self.site is None else self.site.grid.peak_shaving
        state = None if monitor is None else monitor.grid_state
        para = None if monitor is None else monitor.para14a_status
        # Not configured: nothing to show. Configured but no reading yet: unknown.
        configured = self.site is not None and self.site.grid.para14a
        para14a = "not_configured" if not configured else (para or Para14aStatus.UNKNOWN).value
        return GridStatus(
            state=(state or GridState.UNKNOWN).value,
            para14a=para14a,
            month=month_key(now, tz),
            month_peak_w=peak,
            peak_limit_w=None if shaving is None else peak_limit_w(shaving, peak),
        )

    async def grid_events(self, days: int) -> GridEvents:
        if self.timeseries_db is None:
            return GridEvents((), ())
        store = GridStore(self.timeseries_db)
        now = self.clock()
        try:
            events = await store.events(
                TimeRange(start=now - timedelta(days=days), end=now + timedelta(seconds=1))
            )
            peaks = await store.peaks()
        except Exception:
            log.exception("runtime.grid_events_failed")
            return GridEvents((), ())
        return GridEvents(
            tuple(GridEventRow(e.ts, e.kind, e.value_w) for e in events),
            tuple(MonthPeakRow(p.month, p.peak_w, p.slot) for p in peaks),
        )

    # --- control ----------------------------------------------------------------------

    def control_state(self) -> ControlState:
        if self.stack is None:
            return ControlState(
                ts=None,
                active=False,
                emergency_stop=False,
                global_mode=self.modes.global_mode(),
                site=None,
                devices=[],
                proposals=[],
            )
        state = self._with_heat_pumps(self.stack.control_state())
        if not state.emergency_stop:
            return state
        return state.model_copy(
            update={"emergency_stop_since": self.runtime_store.emergency_stop_since}
        )

    def _with_heat_pumps(self, state: ControlState) -> ControlState:
        """Add the live COP and thermal-model quality to the devices with a ``thermal`` section
        (PR 7-I). Read only: the stack's own state is not touched."""
        thermal = [d for d in (self.devices.devices if self.devices else []) if d.thermal]
        if not thermal:
            return state
        by_id = {d.id: d for d in thermal}
        now = self.clock()
        outdoor = None
        if self.load_service is not None:
            outdoor = outdoor_now(self.load_service.outdoor_forecast(now), now)
        learned = {} if self.thermal is None else self.thermal.models
        devices = []
        for entry in state.devices:
            config = by_id.get(entry.device_id)
            live = None if config is None else heat_pump_live(config, learned, outdoor)
            devices.append(entry if live is None else entry.model_copy(update={"heat_pump": live}))
        return state.model_copy(update={"devices": devices})

    def add_control_listener(self, listener: Callable[[], None]) -> Callable[[], None]:
        self._control_listeners.append(listener)

        def remove() -> None:
            with contextlib.suppress(ValueError):
                self._control_listeners.remove(listener)

        return remove

    def emergency_stop_active(self) -> bool:
        """The gate's stop flag now (synchronous); ``False`` while the stack is being rebuilt."""
        return self.stack is not None and self.stack.gate.emergency_stopped

    async def emergency_stop(self, *, source: str = STOP_SOURCE_API) -> None:
        """``source`` says who asked (:data:`STOP_SOURCE_API`, :data:`STOP_SOURCE_HA_ENTITY`);
        it is logged, because a stop that releases nothing leaves no decision behind."""
        was_active = self.emergency_stop_active()
        if self.stack is not None:
            await self.stack.gate.emergency_stop()
        else:  # being rebuilt: the next stack loads the persisted flag in `recover()`
            await self.runtime_store.save_emergency_stop(True)
        # Warning level on purpose: the diagnostics export keeps warnings and above.
        log.warning("control.emergency_stop", source=source, was_active=was_active)
        self._notify_control()

    async def clear_emergency_stop(self, *, source: str = STOP_SOURCE_API) -> None:
        was_active = self.emergency_stop_active()
        if self.stack is not None:
            await self.stack.gate.clear_emergency_stop()
        else:
            await self.runtime_store.save_emergency_stop(False)
        log.warning("control.emergency_stop_cleared", source=source, was_active=was_active)
        self._notify_control()

    async def override_device(self, device_id: str, command: OverrideCommand) -> DeviceControlState:
        stack = self.stack
        if stack is None or device_id not in stack.device_configs:
            raise UnknownDeviceError(device_id)
        if command.action == "boost":
            assert command.minutes is not None
            until: datetime | None = self.clock() + timedelta(minutes=command.minutes)
            await stack.gate.hold(device_id, until)
        elif command.action == "pause":
            if command.until is not None and command.until <= self.clock():
                raise OverrideUntilPastError(device_id)
            # "Hands off" gives the device back: a unit SunCore switched on must not keep
            # running on SunCore's behalf for the whole pause (no SunCore-caused import). The
            # release respects the minimum run/pause time (deferred, executed by ``poll``).
            runtime = await stack.gate.hold(device_id, command.until)
            if runtime.under_control and not runtime.release_pending:
                await stack.gate.release_device(
                    device_id, REASON_OVERRIDE_HELD, origin=Origin.USER, urgent=False
                )
        else:
            await stack.gate.resume(device_id)
        self._planning_event("override")
        self._notify_control()
        state = stack.control_state()
        return next(d for d in state.devices if d.device_id == device_id)

    def _battery_state(self) -> BatteryControlState:
        state = None if self.stack is None else self.stack.control_state().battery
        if state is None:
            raise BatteryNotControllableError("battery")
        return state

    async def start_battery_charge(self, request: ManualChargeRequest) -> BatteryControlState:
        self._battery_state()
        now = self.clock()
        if not now < request.until <= now + timedelta(hours=MANUAL_CHARGE_MAX_H):
            raise ManualChargeWindowError
        assert self.stack is not None
        await self.stack.start_manual_charge(request)
        self._notify_control()
        return self._battery_state()

    async def cancel_battery_charge(self) -> BatteryControlState:
        self._battery_state()
        assert self.stack is not None
        await self.stack.cancel_manual_charge()
        self._notify_control()
        return self._battery_state()

    def proposals(self) -> list[Decision]:
        return [] if self.stack is None else list(self.stack.gate.proposals())

    async def confirm_proposal(self, intent_id: str) -> Decision:
        decision = None if self.stack is None else await self.stack.gate.confirm(intent_id)
        if decision is None:
            raise UnknownProposalError(intent_id)
        self._notify_control()
        return decision

    async def dismiss_proposal(self, intent_id: str) -> None:
        if self.stack is None or not self.stack.gate.dismiss(intent_id):
            raise UnknownProposalError(intent_id)
        self._notify_control()

    async def entities(self, query: EntityQuery) -> Sequence[DetectedEntity]:
        """Ranked entities from the catalogue (registry snapshot + state cache, ≤ 30 s old)."""
        await self.catalogue.ensure_fresh()
        if not self.catalogue.has_states:
            raise HAUnavailableError("no entity data yet")
        metas = self.catalogue.metas()
        if query.template_id is not None:
            template = self.template_catalog.get(query.template_id)
            if template is None:
                raise UnknownTemplateError(query.template_id)
            roles = getattr(template, "roles", {})
            spec = roles.get(query.role) if query.role is not None else None
            if spec is None:
                raise UnknownRoleError(str(query.role))
            matches = detect_template_role(
                spec,
                metas,
                same_device_id=query.device_id,
                include_hidden=query.include_hidden,
                name_hint=query.device_name,
                device_name_of=self._device_name,
            )
            return describe(matches, live=self.cache, catalogue=self.catalogue)
        if query.role is None:
            return legacy_entities(
                metas,
                live=self.cache,
                catalogue=self.catalogue,
                include_hidden=query.include_hidden,
            )
        if query.role not in SITE_ROLES:
            raise UnknownRoleError(query.role)
        site_matches = detect_site_role(
            query.role,
            metas,
            include_hidden=query.include_hidden,
            systems=self.template_catalog.systems(),
        )
        return describe(site_matches, live=self.cache, catalogue=self.catalogue)

    def _unit_of_entity(self, entity_id: str) -> tuple[str, str, str] | None:
        """Registry ``(device id, device name, platform)`` of an entity, if all are known."""
        entity = self.catalogue.snapshot.entities.get(entity_id)
        device = self.catalogue.device(entity.device_id if entity is not None else None)
        if entity is None or device is None or device.name is None or entity.platform is None:
            return None
        return device.device_id, device.name, entity.platform

    def _device_name(self, device_id: str | None) -> str | None:
        device = self.catalogue.device(device_id)
        return device.name if device is not None else None

    def templates(self) -> TemplateCatalog:
        return self.template_catalog

    async def section_history(self, name: str) -> list[HistoryEntry]:
        return await self.config.history(name)

    async def restore_section(self, name: str, entry_id: int) -> BaseModel:
        """Restore a history entry; live sections are reloaded like after a normal save."""
        restored = await self.config.restore(name, entry_id)
        if name in LIVE_SECTIONS:
            await self._reload_live_sections(resubscribe=name in RESUBSCRIBE_SECTIONS)
        self._notify()
        return restored

    async def battery_adapters(self) -> Sequence[BatteryAdapterSuggestion]:
        await self.catalogue.ensure_fresh()
        if not self.catalogue.has_states:
            raise HAUnavailableError("no entity data yet")
        templates = self.template_catalog.batteries()
        return suggest_battery_adapters(templates, self.catalogue.metas())

    async def energy_suggestions(self) -> EnergySuggestions:
        try:
            prefs = await self.connection.energy_get_prefs()
        except CommandError as exc:
            if exc.code not in ("not_found", "unknown_command"):
                log.warning("ha.energy_prefs_failed", code=exc.code)
                raise EnergyPrefsFailedError(exc.code) from exc
            prefs = None  # dashboard never saved / energy integration not loaded (UNVERIFIED)
        except (HAError, TimeoutError) as exc:
            raise HAUnavailableError(str(exc)) from exc
        await self.catalogue.ensure_fresh()
        known = self.catalogue.browse.ids() if self.catalogue.has_states else None
        result = suggest_from_prefs(prefs, known_entity_ids=known)
        result = add_system_suggestions(
            result, self.template_catalog.systems(), self.catalogue.metas(), self._has_value
        )
        labels = self.catalogue.entry_labels()
        wanted = {e: labels[e] for e in result.solar_forecast_entries if e in labels}
        return replace(result, solar_forecast_labels=wanted) if wanted else result

    def _has_value(self, entity_id: str) -> bool:
        """Whether Home Assistant currently has a usable state for the entity."""
        cached = self.cache.get(entity_id) or self.catalogue.browse.get(entity_id)
        return cached is not None and cached.state.state not in UNAVAILABLE_STATES

    def _samples(self, entity_ids: Iterable[str]) -> dict[str, Sample]:
        """Live values where subscribed, otherwise the catalogue's browse copy."""
        ids = list(entity_ids)
        result = self.catalogue.browse.samples(ids)
        result.update(self.cache.samples(ids))
        return result

    async def _browse_if_needed(self, entity_ids: Iterable[str]) -> None:
        if any(eid not in self.cache for eid in entity_ids):
            await self.catalogue.ensure_fresh()

    async def system_check(self, site: SiteConfig | None) -> list[CheckItem]:
        site = site if site is not None else self.site
        ids = [r.entity_id for r in site.entity_refs()] if site is not None else []
        await self._browse_if_needed(ids)
        present = await self.config.stored_sections()
        items = run_system_check(
            site, self._samples(ids), present, self.devices, self._unit_of_entity
        )
        template = (
            self.template_catalog.get(self.tariff_config.import_.template_id)
            if self.tariff_config is not None and self.tariff_config.import_.template_id
            else None
        )
        includes = template.price_includes if isinstance(template, TariffTemplate) else None
        return [
            *items,
            *check_tariff(self.tariff_config, includes),
            *check_ha_entities(self.ha_entities_status()),
        ]

    async def preview(self, fragment: Mapping[str, Any]) -> list[PreviewItem]:
        ids = list(dict.fromkeys(entity_id for _, entity_id, _ in collect_refs(fragment)))
        await self._browse_if_needed(ids)
        return preview(fragment, self._samples(ids))

    def flows(self) -> FlowSnapshot | None:
        if self.site is None:
            return None
        ids = [r.entity_id for r in self.site.entity_refs()]
        return compute_flows(self.site, self.cache.samples(ids))

    def history_sources(self) -> HistorySources | None:
        context = self._summary_context()
        devices = {} if self.devices is None else {d.id: d.name for d in self.devices.devices}
        timeseries = self.timeseries

        async def live_day(day: date) -> DaySummaryRow | None:
            assert timeseries is not None
            return await DaySummaryJob(timeseries, self.clock).preview(day, self._summary_context())

        return HistorySources(
            decision_log=self.decision_log,
            timeseries=timeseries,
            plans=self.plans,
            context=HistoryContext(
                tz=context.tz,
                tz_name=context.tz_name,
                battery=context.battery,
                currency=context.currency,
                devices=devices,
            ),
            clock=self.clock,
            live_day=None if timeseries is None or not self._time_zone_settled() else live_day,
        )

    async def today_summary(self) -> DaySummaryRow | None:
        """The row today's ``day_summary`` would get now (the history API's live day), for the
        HA site sensors; ``None`` without a time series, a settled time zone or a measured slot."""
        timeseries = self.timeseries
        if timeseries is None or not self._time_zone_settled():
            return None
        context = self._summary_context()
        today = self.clock().astimezone(context.tz).date()
        return await DaySummaryJob(timeseries, self.clock).preview(today, context)

    async def recent_pv_accuracy(self) -> tuple[list[AccuracyDayRow], str]:
        """The PV ``accuracy_day`` rows of the last three local days and the id of the blended
        source (the HA site sensor prefers it); no rows without a time series."""
        timeseries = self.timeseries
        if timeseries is None or not self._time_zone_settled():
            return [], BLENDED_SOURCE_ID
        today = self.clock().astimezone(self._blend_context().tz).date()
        rows = await timeseries.accuracy_days.between(
            today - timedelta(days=3), today - timedelta(days=1)
        )
        return [r for r in rows if r.kind == "pv"], BLENDED_SOURCE_ID

    async def decisions(
        self,
        limit: int,
        *,
        device_id: str | None = None,
        kinds: Collection[DecisionKind] | None = None,
    ) -> list[Decision]:
        return await self.decision_log.latest(limit, device_id=device_id, kinds=kinds)

    async def export_config(self) -> dict[str, Any]:
        return await self.config.export_json()

    async def diagnostics(self) -> DiagnosticsOut:
        return await collect_diagnostics(self)

    async def import_config(self, data: object) -> list[str]:
        sections = await self.config.import_json(data)
        await self._reload_live_sections(resubscribe=True)
        if self.ha_entities is not None:
            self.ha_entities.reconfigure()
        if self.notifications is not None:
            self.notifications.reconfigure()
        self._notify()
        return sections

    async def _reload_live_sections(self, *, resubscribe: bool) -> None:
        """After a restore or import: re-read what the control layer runs on and apply it."""
        before = (self.site, self.devices, self.region)
        forecast_before = self.forecast
        devices_before = self.devices
        tariff_before = self.tariff_config
        controller_before = overrides_for(self.expert, "controller")
        assets_before = (self.battery_config, self.inverter_config)
        await self._load_live_sections()
        if resubscribe:
            await self._resubscribe()
        if self.tariff_config != tariff_before or (self.site, self.region) != before[::2]:
            await self._rebuild_tariff()
        if self.planning is not None:
            self.planning.update_settings(self._planning_settings())
        # A restored or imported ``expert`` section takes effect through the same hand-over as
        # a ``PUT`` (control-safety review of PR 5-E): never only at the next restart.
        # So does a battery, an inverter or a goal that changes what grid charging may do: the gate
        # keeps its own copy of that policy (ADR-0029).
        if (
            (self.site, self.devices, self.region) != before
            or (self.battery_config, self.inverter_config) != assets_before
            or overrides_for(self.expert, "controller") != controller_before
            or self._battery_policy_changed()
        ):
            await self._rebuild_stack()
        elif self.stack is not None:
            self.stack.set_goals(self.goals or GoalsConfig())
        if self.forecast != forecast_before:
            await self._rebuild_pv_service()
        if self.forecast != forecast_before or self.devices != devices_before:
            await self._rebuild_load_service()
        await self._sync_modes()
        self._planning_event("config")

    def add_change_listener(self, listener: Callable[[], None]) -> Callable[[], None]:
        self._listeners.append(listener)

        def remove() -> None:
            with contextlib.suppress(ValueError):
                self._listeners.remove(listener)

        return remove

    def add_health_listener(self, listener: Callable[[], None]) -> Callable[[], None]:
        self._health_listeners.append(listener)

        def remove() -> None:
            with contextlib.suppress(ValueError):
                self._health_listeners.remove(listener)

        return remove

# SPDX-License-Identifier: Apache-2.0
"""The services interface the API depends on.

The API never touches Home Assistant, the safety gate or the database directly; it
talks to this protocol. ``suncore.app.runtime`` implements it for the real process
(and the demo), tests implement it with small fakes.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, tzinfo
from pathlib import Path
from typing import Any, Final, Literal, Protocol

from pydantic import BaseModel

from suncore.api.diagnostics_models import DiagnosticsOut
from suncore.api.flex_types import GridEvents, GridStatus
from suncore.core.balance import FlowSnapshot
from suncore.core.battery import BatteryModel, ManualChargeRequest
from suncore.core.battery_view import BatteryModelView
from suncore.core.config import OperationConfig
from suncore.core.controlstate import (
    BatteryControlState,
    ControlState,
    DeviceControlState,
    OverrideCommand,
)
from suncore.core.decisions import Decision, DecisionKind, OperatingMode
from suncore.core.detection import (
    BatteryAdapterSuggestion,
    DetectedEntity,
    EnergySuggestions,
)
from suncore.core.flex import EvMode, EvState, EvTarget, ProgramJob
from suncore.core.haentities import HaEntitiesStatus
from suncore.core.site import SiteConfig
from suncore.core.verification_view import VerificationView
from suncore.core.wizard import CheckItem, PreviewItem
from suncore.forecast.views import (
    ForecastAccuracyView,
    LoadForecastView,
    PvForecastView,
    RiskView,
)
from suncore.lab.models import LabSettings, LabStatus
from suncore.notify import NotifyStatus, TestResult
from suncore.planner.views import PlanStatusView, PlanSummary, PlanView, ReplanAck
from suncore.sim.backtest_models import BacktestJobView, BacktestRequest
from suncore.storage import DecisionLog, HistoryEntry, PlanSnapshotStore, TimeseriesStore
from suncore.storage.summaries import DaySummaryRow
from suncore.tariff.report import PriceReport
from suncore.templates import TemplateCatalog

FATAL_HA_STATES: Final = frozenset({"auth_failed", "closed"})
"""Connection states that a restart of the app may fix or that mean it is shutting down."""


@dataclass(frozen=True, slots=True)
class HealthReport:
    """Liveness facts for ``/health`` and the live feed.

    ``/health`` is the Supervisor watchdog's liveness signal, not a readiness probe:
    a Home Assistant core restart (``connecting``/``reconnecting``/``disconnected``) must
    not make the watchdog restart this app, so only a failed database check or a
    terminal connection state (``auth_failed``, ``closed``) turns ``ok`` false (503).
    The connection state itself is always in the body.
    """

    ha_state: str
    """``suncore.ha.ConnectionState`` value (``connected``, ``reconnecting``, ...)."""
    ha_last_update_age_s: float | None
    db_ok: bool
    version: str

    @property
    def ok(self) -> bool:
        return self.db_ok and self.ha_state not in FATAL_HA_STATES


@dataclass(frozen=True, slots=True)
class EntityQuery:
    """What ``GET /api/v1/entities`` asks for.

    * nothing: the Phase 1 picker (all power and battery sensors);
    * ``role``: a site role (``grid_power``, ``battery_soc``, ...);
    * ``template_id`` and ``role``: a role of a template; ``device_id`` is the registry device
      of the entity already chosen for the role named by ``same_device_as``.
    """

    role: str | None = None
    template_id: str | None = None
    device_id: str | None = None
    device_name: str | None = None
    """Name of the device of an entity already chosen; ranks same-named candidates first."""
    include_hidden: bool = False
    """Also hidden, diagnostic and config entities (ranked lower); disabled stay excluded."""


@dataclass(frozen=True, slots=True)
class HistoryContext:
    """The configuration of the moment the history endpoints present figures in."""

    tz: tzinfo
    tz_name: str
    battery: BatteryModel | None = None
    """For the equivalent full cycles of a live day; ``None`` leaves them out."""
    currency: str | None = None
    devices: Mapping[str, str] = field(default_factory=dict)
    """Controlled devices: id -> display name (the device history lists exactly these)."""


@dataclass(frozen=True, slots=True)
class HistorySources:
    """Everything the history, plan-at and decision-explain endpoints read (Phase 5 WP4).

    ``timeseries`` and ``plans`` are ``None`` when their database is unavailable (``timeseries.db``
    too new or unopenable); the endpoints then answer ``api.error.history_unavailable``.
    """

    decision_log: DecisionLog
    timeseries: TimeseriesStore | None
    plans: PlanSnapshotStore | None
    context: HistoryContext
    clock: Callable[[], datetime]
    live_day: Callable[[date], Awaitable[DaySummaryRow | None]] | None = None
    """The row a not yet frozen day would get now (``None``: no live day)."""


class BacktestService(Protocol):
    """The backtest job runner (Phase 5 WP6, ``suncore.app.backtests.BacktestJobs``)."""

    async def start(self, request: BacktestRequest) -> BacktestJobView:
        """Start a run; raises ``BacktestWindowError``, ``BacktestBusyError``,
        ``BacktestUnavailableError`` (``suncore.sim.backtest_models``)."""
        ...

    async def runs(self) -> list[BacktestJobView]:
        """The kept runs, newest first, without results."""
        ...

    async def get(self, run_id: int) -> BacktestJobView | None: ...

    async def cancel(self, run_id: int) -> Literal["cancelled", "deleted"] | None:
        """Cancel a running run or delete a finished one; ``None`` if unknown."""
        ...


@dataclass(frozen=True, slots=True)
class PeerPolicy:
    """Who may talk to the API (see ``suncore.api.security``)."""

    enforce: bool
    allowed_peers: tuple[str, ...] = ("172.30.32.2",)
    health_local_peers: tuple[str, ...] = ("127.0.0.1", "::1")


class LabControl(Protocol):
    """Labs (ADR-0030): start, stop and compare the live simulation."""

    @property
    def services(self) -> Services | None:
        """The services of the running lab; ``None`` while it is off."""
        ...

    async def status(self) -> LabStatus: ...

    async def start(self, settings: LabSettings) -> None:
        """Start or change the lab; :class:`~suncore.lab.models.LabError` if it cannot run."""
        ...

    async def stop(self) -> None: ...

    async def reset(self) -> None: ...


class Services(Protocol):
    """Everything the HTTP/WS layer needs."""

    @property
    def version(self) -> str: ...

    @property
    def demo(self) -> bool: ...

    @property
    def is_lab(self) -> bool:
        """These services are the lab's (ADR-0030): a simulation, the UI says so."""
        ...

    @property
    def lab(self) -> LabControl | None:
        """The lab next to these services; ``None`` in the lab itself."""
        ...

    @property
    def mode(self) -> str:
        """Global operating mode value (``shadow`` in Phase 1)."""
        ...

    @property
    def max_import_bytes(self) -> int: ...

    @property
    def peer_policy(self) -> PeerPolicy: ...

    @property
    def static_dir(self) -> Path | None: ...

    async def health(self) -> HealthReport: ...

    async def get_site(self) -> SiteConfig | None: ...

    async def put_site(self, site: SiteConfig) -> None:
        """Store the site configuration and resubscribe the entities."""
        ...

    async def get_section(self, name: str) -> BaseModel | None:
        """Any config section by name; ``None`` if never stored."""
        ...

    async def put_section(self, name: str, model: BaseModel) -> BaseModel:
        """Store a config section, return what was stored (see ``Runtime.put_section``)."""
        ...

    async def entities(self, query: EntityQuery) -> Sequence[DetectedEntity]:
        """Ranked entities from the registry snapshot and state cache (no per-request HA call).

        Raises :class:`HAUnavailableError` while nothing is known yet,
        :class:`UnknownRoleError` / :class:`UnknownTemplateError` for bad queries.
        """
        ...

    def templates(self) -> TemplateCatalog:
        """The template catalogue loaded at startup (built-in plus user directory)."""
        ...

    async def section_history(self, name: str) -> list[HistoryEntry]:
        """Replaced bodies of a section, newest first; ``UnknownSectionError`` if not a section."""
        ...

    async def restore_section(self, name: str, entry_id: int) -> BaseModel:
        """Make a history entry current again; ``HistoryEntryNotFoundError`` if it is gone."""
        ...

    async def energy_suggestions(self) -> EnergySuggestions:
        """Energy dashboard suggestions; ``HAUnavailableError`` if Home Assistant is unreachable."""
        ...

    async def battery_adapters(self) -> Sequence[BatteryAdapterSuggestion]:
        """Battery adapters that fit the installed entities, best first (ADR-0024);
        ``HAUnavailableError`` without entity data."""
        ...

    async def system_check(self, site: SiteConfig | None) -> list[CheckItem]:
        """System check of ``site`` (``None`` = the stored site) against the current values."""
        ...

    async def preview(self, fragment: Mapping[str, Any]) -> list[PreviewItem]:
        """Live values of an unsaved fragment; ``PreviewTooLargeError`` if it is too big."""
        ...

    def flows(self) -> FlowSnapshot | None:
        """Current flows, ``None`` while no site is configured."""
        ...

    async def decisions(
        self,
        limit: int,
        *,
        device_id: str | None = None,
        kinds: Collection[DecisionKind] | None = None,
    ) -> list[Decision]:
        """Newest first; ``device_id`` filters by the decision's device, ``kinds`` by kind."""
        ...

    def history_sources(self) -> HistorySources | None:
        """What the history endpoints read; ``None`` while nothing can be read (tests, stub)."""
        ...

    def backtests(self) -> BacktestService | None:
        """The backtest jobs; ``None`` without a time-series database (tests, stub)."""
        ...

    # --- forecasts (Phase 4 WP5) ---------------------------------------------------------

    async def pv_forecast(self, hours: int) -> PvForecastView:
        """The PV forecast of every configured source for the next ``hours`` (W, P10/P50/P90),
        its freshness, and the blended forecast with its weights and calibration state."""
        ...

    async def forecast_accuracy(self) -> ForecastAccuracyView:
        """MAE and bias (actual - forecast) per source and horizon bucket from the nightly job,
        including the blended forecast (source id ``blended``) and the load forecast (source id
        ``load_profile``)."""
        ...

    async def load_forecast(self, hours: int) -> LoadForecastView:
        """The base load forecast for the next ``hours`` (W, P10/P50/P90) with its day types,
        temperature term and quality (Phase 4 WP6)."""
        ...

    async def forecast_risk(self) -> RiskView:
        """The current morning buffer and evening target with their reasons, the windows of
        the net energy and the source of the error distribution (Phase 4 WP7)."""
        ...

    async def battery_model(self) -> BatteryModelView:
        """The learned battery values and the state-of-charge floor in force (ADR-0027)."""
        ...

    # --- control (Phase 3 WP9) ---------------------------------------------------------

    def control_state(self) -> ControlState:
        """Per-device and site state of the control layer as of the latest tick."""
        ...

    async def emergency_stop(self) -> None:
        """Release every device and refuse all writes until cleared; persisted, idempotent."""
        ...

    async def clear_emergency_stop(self) -> None:
        """Allow control again (modes are unchanged); idempotent."""
        ...

    async def override_device(self, device_id: str, command: OverrideCommand) -> DeviceControlState:
        """Boost / pause / resume one device; raises :class:`UnknownDeviceError`."""
        ...

    def proposals(self) -> list[Decision]:
        """Open assisted-mode proposals, oldest first."""
        ...

    async def flex_view(self, device_id: str) -> tuple[EvState | None, ProgramJob | None]:
        """The runtime EV state and the open program job of a device (PR 6-M); raises
        :class:`UnknownDeviceError`."""
        ...

    async def set_ev_state(self, device_id: str, mode: EvMode, target: EvTarget | None) -> EvState:
        """Set a charger's mode and target; raises :class:`UnknownDeviceError` or
        :class:`NotAnEvError`. Only the state the controller reads changes."""
        ...

    async def arm_program(self, device_id: str, deadline: datetime) -> ProgramJob:
        """Arm a program job; raises :class:`UnknownDeviceError`, :class:`ProgramJobError`."""
        ...

    async def cancel_program(self, device_id: str) -> ProgramJob:
        """Cancel the waiting job (the controller then releases the device); raises
        :class:`UnknownDeviceError`, :class:`ProgramJobError`."""
        ...

    async def grid_status(self) -> GridStatus:
        """Island, §14a and the month's peak."""
        ...

    async def grid_events(self, days: int) -> GridEvents:
        """Grid events of the last ``days`` and the stored monthly peaks."""
        ...

    async def confirm_proposal(self, intent_id: str) -> Decision:
        """Confirm a proposal (it is re-submitted as the user's intent) and return the gate's
        decision; raises :class:`UnknownProposalError`."""
        ...

    async def dismiss_proposal(self, intent_id: str) -> None:
        """Drop a proposal; raises :class:`UnknownProposalError`."""
        ...

    async def set_global_mode(self, mode: OperatingMode) -> OperationConfig:
        """Set the global operating mode and apply it (devices that fall to shadow are released)."""
        ...

    async def set_device_mode(
        self, device_id: str, mode: OperatingMode, identity: str | None
    ) -> OperationConfig:
        """Set one device's mode. Raising it above shadow needs the device's current identity
        token (``DeviceControlState.identity``): raises :class:`UnknownDeviceError`,
        :class:`DeviceIdentityChangedError`."""
        ...

    async def set_battery_mode(self, mode: OperatingMode, identity: str | None) -> OperationConfig:
        """Set the battery's mode (ADR-0013). Raising it above shadow needs the battery's current
        identity token (``BatteryControlState.identity``): raises
        :class:`BatteryNotControllableError` (no adapter), :class:`DeviceIdentityChangedError`."""
        ...

    async def start_battery_charge(self, request: ManualChargeRequest) -> BatteryControlState:
        """Start a manual charge from the grid (ADR-0024): raises
        :class:`BatteryNotControllableError`, :class:`ManualChargeRefusedError`,
        :class:`ManualChargeWindowError`."""
        ...

    async def cancel_battery_charge(self) -> BatteryControlState:
        """End the manual charge (idempotent); raises :class:`BatteryNotControllableError`."""
        ...

    async def set_inverter_mode(self, mode: OperatingMode, identity: str | None) -> OperationConfig:
        """Set the inverter limit's mode (PR 6-G). Raising it above shadow needs the adapter's
        current identity token (``InverterControlState.identity``): raises
        :class:`InverterNotControllableError` (no adapter), :class:`DeviceIdentityChangedError`."""
        ...

    # --- inverter limit verification (PR 7-J, plan phase 7 WP8) ----------------------------

    def inverter_verification(self) -> VerificationView:
        """The verification procedure's state (``idle`` when none ran since the start)."""
        ...

    async def start_inverter_verification(self) -> VerificationView:
        """Start the test; raises ``VerificationRefusedError`` with the reasons it cannot."""
        ...

    async def confirm_inverter_verification(self) -> VerificationView:
        """The user confirmed the proposed test limit: it goes to the gate as their intent;
        raises ``VerificationRefusedError`` when nothing waits for a confirmation."""
        ...

    async def abort_inverter_verification(self) -> VerificationView:
        """Stop the test; a held test limit is released through the gate at once."""
        ...

    def add_control_listener(self, listener: Callable[[], None]) -> Callable[[], None]:
        """Call ``listener`` whenever the control state may have changed (tick, decision, mode)."""
        ...

    async def prices(self, hours: int) -> PriceReport:
        """The planning prices (15-minute grid) with source and freshness.

        Raises :class:`TariffNotConfiguredError` while no usable tariff exists.
        """
        ...

    # --- planner (Phase 4 WP9) -----------------------------------------------------------

    async def plan_view(self, hours: int) -> PlanView:
        """The current plan (intervals from now to ``hours`` ahead) and whether the controller
        follows it; ``Plan.default()`` before the first plan."""
        ...

    async def plan_status(self) -> PlanStatusView:
        """Last run (time, duration, outcome), pending events and the next scheduled run."""
        ...

    async def replan(self) -> ReplanAck:
        """Queue a planner run (debounced); returns at once."""
        ...

    def plan_summary(self) -> PlanSummary:
        """The short form of the current plan for the live feed."""
        ...

    def ha_entities_status(self) -> HaEntitiesStatus:
        """State of the Home Assistant entity surface (MQTT discovery, ADR-0016)."""
        ...

    async def ha_entities_republish(self) -> bool:
        """Announce the entities and their states again; ``False`` = no broker session."""
        ...

    def notifications_status(self) -> NotifyStatus:
        """Whether push and action buttons work as configured, and why not (ADR-0016)."""
        ...

    def notify_entity_targets(self) -> list[str]:
        """``notify.*`` entities Home Assistant knows (the choices for ``entity`` targets)."""
        ...

    async def notifications_test(self) -> TestResult:
        """Send a test message to every configured push target."""
        ...

    def add_plan_listener(self, listener: Callable[[], None]) -> Callable[[], None]:
        """Call ``listener`` whenever a new plan was handed over."""
        ...

    async def export_config(self) -> dict[str, Any]: ...

    async def diagnostics(self) -> DiagnosticsOut:
        """The anonymised diagnostics document (BRIEF section 5, PR 7-I): built from an
        allowlist, pseudonyms salted per call, secrets and coordinates never included."""
        ...

    async def import_config(self, data: object) -> list[str]:
        """Validate and replace; raises ``ImportRejectedError`` on bad input."""
        ...

    def add_change_listener(self, listener: Callable[[], None]) -> Callable[[], None]:
        """Call ``listener`` whenever entity data or the connection state changes."""
        ...

    def add_health_listener(self, listener: Callable[[], None]) -> Callable[[], None]:
        """Call ``listener`` only when the connection state changes (not per entity event)."""
        ...


class HAUnavailableError(RuntimeError):
    """Home Assistant cannot be reached right now."""


class EnergyPrefsFailedError(RuntimeError):
    """Home Assistant answered ``energy/get_prefs`` with an error (not "not configured")."""


class UnknownRoleError(LookupError):
    """The requested role does not exist (site role or role of the template)."""


class UnknownTemplateError(LookupError):
    """No template with the requested id is loaded."""


class TariffNotConfiguredError(LookupError):
    """No usable tariff (none stored, no region, or its template is missing)."""

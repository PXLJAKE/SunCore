# SPDX-License-Identifier: Apache-2.0
"""FastAPI application factory.

All paths are relative-friendly for Home Assistant ingress: the proxy strips its prefix,
and the SPA addresses the API relatively (``api/v1/...``).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import re
from typing import Any, Final

from fastapi import (
    FastAPI,
    HTTPException,
    Query,
    Request,
    WebSocket,
    WebSocketDisconnect,
)
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import BaseModel, TypeAdapter
from pydantic_core import PydanticCustomError
from starlette.websockets import WebSocketState

from suncore.api.backtests import register_backtests
from suncore.api.diagnostics import register_diagnostics
from suncore.api.flex import register_flex
from suncore.api.history import register_decisions, register_history
from suncore.api.lab import LAB_PREFIX, LabGateway, register_lab
from suncore.api.limits import BodyLimitMiddleware
from suncore.api.models import (
    BatteryAdapterSuggestionOut,
    CheckOut,
    CheckRequest,
    ConfigHistoryEntryOut,
    ControlMessage,
    DecisionsMessage,
    DeviceModeRequest,
    EmergencyStopOut,
    EnergyPrefsOut,
    EntityCandidateOut,
    ErrorOut,
    FlowsMessage,
    FlowsOut,
    HaEntitiesRepublishOut,
    HaEntitiesStatusOut,
    HealthMessage,
    HealthOut,
    HistoryRestoreOut,
    ImportResultOut,
    InfoOut,
    LiveMessage,
    ModeRequest,
    NotificationsStatusOut,
    NotificationTestOut,
    PlanMessage,
    PreviewItemOut,
    PreviewOut,
    SnapshotMessage,
    TemplateDetailOut,
    TemplateListOut,
    ValidationErrorOut,
    VerificationRefusedOut,
    template_list,
)
from suncore.api.params import PARAMS_MAX_BYTES, guard_expert_document, register_params
from suncore.api.security import (
    PeerCheckMiddleware,
    RequireHeaderMiddleware,
    SecurityHeadersMiddleware,
)
from suncore.api.services import (
    EnergyPrefsFailedError,
    EntityQuery,
    HAUnavailableError,
    Services,
    TariffNotConfiguredError,
    UnknownRoleError,
    UnknownTemplateError,
)
from suncore.api.validation import validation_exception_handler
from suncore.core.battery import ManualChargeRequest
from suncore.core.battery_view import BatteryModelView
from suncore.core.config import (
    SECTION_MODELS,
    MqttPasswordIsMaskError,
    NotificationsConfig,
    OperationConfig,
    TariffConfig,
    formula_on_all_in_source,
    missing_action_params,
    mqtt_password_is_mask,
)
from suncore.core.controlstate import (
    BatteryControlState,
    BatteryModeRequest,
    BatteryNotControllableError,
    ControlState,
    DeviceControlState,
    DeviceIdentityChangedError,
    InverterModeRequest,
    InverterNotControllableError,
    ManualChargeRefusedError,
    ManualChargeWindowError,
    ModeRaiseRejectedError,
    OverrideCommand,
    OverrideUntilPastError,
    UnknownDeviceError,
    UnknownProposalError,
    manual_charge_window,
    override_until_past,
)
from suncore.core.decisions import Decision
from suncore.core.site import SiteConfig
from suncore.core.verification_view import VerificationRefusedError, VerificationView
from suncore.core.wizard import PreviewTooLargeError
from suncore.forecast.views import (
    MAX_VIEW_HOURS,
    ForecastAccuracyView,
    LoadForecastView,
    PvForecastView,
    RiskView,
)
from suncore.planner.views import PlanStatusView, PlanView, ReplanAck
from suncore.storage.errors import (
    ConfigCorruptError,
    HistoryEntryNotFoundError,
    ImportRejectedError,
    UnknownSectionError,
)
from suncore.tariff.report import PriceReport
from suncore.templates import TemplateCatalog
from suncore.templates.models import ActionSeries, TariffTemplate, TemplateKind

log = logging.getLogger(__name__)

API_PREFIX: Final = "/api/v1"
DECISIONS_MAX: Final = 1000
PRICES_MAX_HOURS: Final = 72
PLAN_MAX_HOURS: Final = 48

# Stable error keys for ``detail``; the SPA renders them through the message catalogue.
ERR_HA_UNAVAILABLE: Final = "api.error.ha_unavailable"
ERR_IMPORT_TOO_LARGE: Final = "api.error.import_too_large"
ERR_INVALID_JSON: Final = "api.error.invalid_json"
ERR_IMPORT_REJECTED: Final = "api.error.import_rejected"
ERR_NOT_FOUND: Final = "api.error.not_found"
ERR_UNKNOWN_SECTION: Final = "api.error.unknown_section"
ERR_UNKNOWN_ROLE: Final = "api.error.unknown_role"
ERR_UNKNOWN_TEMPLATE: Final = "api.error.unknown_template"
ERR_ROLE_REQUIRED: Final = "api.error.role_required"
ERR_ENERGY_PREFS_FAILED: Final = "api.error.energy_prefs_failed"
ERR_HISTORY_NOT_FOUND: Final = "api.error.history_not_found"
ERR_HISTORY_INVALID: Final = "api.error.history_invalid"
ERR_PREVIEW_TOO_LARGE: Final = "api.error.preview_too_large"
ERR_BODY_TOO_LARGE: Final = "api.error.body_too_large"
ERR_UNKNOWN_DEVICE: Final = "api.error.unknown_device"
ERR_UNKNOWN_PROPOSAL: Final = "api.error.unknown_proposal"
ERR_DEVICE_IDENTITY_CHANGED: Final = "api.error.device_identity_changed"
ERR_MODE_RAISE_REJECTED: Final = "api.error.mode_raise_rejected"
ERR_TARIFF_NOT_CONFIGURED: Final = "api.error.tariff_not_configured"
ERR_PLANNING_UNAVAILABLE: Final = "api.error.planning_unavailable"
ERR_BATTERY_NOT_CONTROLLABLE: Final = "api.error.battery_not_controllable"
ERR_INVERTER_NOT_CONTROLLABLE: Final = "api.error.inverter_not_controllable"
ERR_VERIFICATION_REFUSED: Final = "api.error.verification_refused"
BODY_MAX_BYTES: Final = 64 * 1024
"""Limit of the small JSON bodies of the wizard endpoints (check, preview)."""
SECTION_MAX_BYTES: Final = 256 * 1024
"""Limit of ``PUT /config/<section>``."""
BODY_LIMITS: Final = [
    ("PUT", re.compile(rf"{re.escape(API_PREFIX)}/config/[^/]+"), SECTION_MAX_BYTES),
    ("PUT", re.compile(rf"{re.escape(API_PREFIX)}/params"), PARAMS_MAX_BYTES),
    ("POST", re.compile(rf"{re.escape(API_PREFIX)}/params/reset"), PARAMS_MAX_BYTES),
    ("POST", re.compile(rf"{re.escape(API_PREFIX)}/wizard/check"), BODY_MAX_BYTES),
    ("POST", re.compile(rf"{re.escape(API_PREFIX)}/preview"), BODY_MAX_BYTES),
    ("PUT", re.compile(rf"{re.escape(API_PREFIX)}/devices/[^/]+/ev"), BODY_MAX_BYTES),
    ("POST", re.compile(rf"{re.escape(API_PREFIX)}/devices/[^/]+/program/arm"), BODY_MAX_BYTES),
    # Security review 1.0 (SEC-06): every other route that takes a JSON body. Their bodies are
    # a few hundred bytes; the cap only stops a huge body before it is parsed.
    ("PUT", re.compile(rf"{re.escape(API_PREFIX)}/notifications/settings"), BODY_MAX_BYTES),
    ("POST", re.compile(rf"{re.escape(API_PREFIX)}/devices/[^/]+/override"), BODY_MAX_BYTES),
    ("PUT", re.compile(rf"{re.escape(API_PREFIX)}/operation/mode"), BODY_MAX_BYTES),
    ("PUT", re.compile(rf"{re.escape(API_PREFIX)}/operation/devices/[^/]+"), BODY_MAX_BYTES),
    ("PUT", re.compile(rf"{re.escape(API_PREFIX)}/operation/battery"), BODY_MAX_BYTES),
    ("PUT", re.compile(rf"{re.escape(API_PREFIX)}/operation/inverter"), BODY_MAX_BYTES),
    ("POST", re.compile(rf"{re.escape(API_PREFIX)}/battery/charge"), BODY_MAX_BYTES),
    ("POST", re.compile(rf"{re.escape(API_PREFIX)}/backtests"), BODY_MAX_BYTES),
    ("PUT", re.compile(rf"{re.escape(API_PREFIX)}/lab"), BODY_MAX_BYTES),
]
SNAPSHOT_DECISIONS: Final = 20


def create_app(
    services: Services,
    *,
    live_min_interval_s: float = 0.5,
    live_health_interval_s: float = 5.0,
) -> FastAPI:
    """Build the API around ``services`` (real runtime or test fakes)."""
    app = FastAPI(
        title="SunCore API",
        version=services.version,
        docs_url=None,
        redoc_url=None,
    )
    app.add_middleware(BodyLimitMiddleware, rules=BODY_LIMITS)
    app.add_middleware(RequireHeaderMiddleware)  # SEC-13: inside the peer check
    app.add_middleware(PeerCheckMiddleware, policy=services.peer_policy)
    app.add_middleware(SecurityHeadersMiddleware)  # outermost: the 403 carries them too
    app.add_exception_handler(RequestValidationError, validation_exception_handler)
    _register_http(app, services)
    _register_prices(app, services)
    _register_plan(app, services)
    _register_ha_entities(app, services)
    _register_notifications(app, services)
    register_history(app, services)
    register_flex(app, services)
    register_diagnostics(app, services)
    register_params(app, services)
    register_backtests(app, services)
    _register_live(app, services, live_min_interval_s, live_health_interval_s)
    register_lab(app, services, API_PREFIX)
    if services.lab is not None:
        app.mount(LAB_PREFIX, LabGateway(services.lab, create_app))
    _mount_spa(app, services)
    app.openapi = lambda: _openapi(app)  # type: ignore[method-assign]
    return app


def _register_http(app: FastAPI, services: Services) -> None:
    @app.get("/health", response_model=HealthOut, responses={503: {"model": HealthOut}})
    async def health() -> Response:
        report = await services.health()
        body = HealthOut.from_report(report)
        return JSONResponse(body.model_dump(mode="json"), status_code=200 if report.ok else 503)

    @app.get(f"{API_PREFIX}/info", response_model=InfoOut)
    async def info() -> InfoOut:
        return InfoOut.model_validate(
            {
                "version": services.version,
                "demo": services.demo,
                "lab": services.is_lab,
                "lab_running": services.lab is not None and services.lab.services is not None,
                "mode": services.mode,
            }
        )

    _register_sections(app, services)
    _register_history(app, services)
    _register_control(app, services)
    _register_battery_charge(app, services)
    _register_inverter_mode(app, services)
    _register_inverter_verification(app, services)
    _register_forecast(app, services)
    register_decisions(app, services)

    @app.get(
        f"{API_PREFIX}/entities",
        response_model=list[EntityCandidateOut],
        responses={
            404: {"model": ErrorOut, "description": "Unknown role or template"},
            400: {"model": ErrorOut, "description": "Role missing"},
            503: {"model": ErrorOut, "description": "Home Assistant not reachable"},
        },
    )
    async def entities(
        role: str | None = Query(default=None, max_length=64),
        template: str | None = Query(default=None, max_length=96),
        device_id: str | None = Query(default=None, max_length=128),
        device_name: str | None = Query(default=None, max_length=128),
        include_hidden: bool = False,
    ) -> list[EntityCandidateOut]:
        """Entities for a site role (``role``) or a template role (``template`` + ``role``).

        Without parameters: the unranked power and battery sensors of the Phase 1 picker.
        ``include_hidden`` also lists hidden, diagnostic and config entities (ranked lower);
        disabled entities never appear. ``device_name`` (template roles) ranks candidates of a
        device with that name first. Served from the registry snapshot and state cache,
        never per-request from HA.
        """
        if template is not None and role is None:
            raise HTTPException(status_code=400, detail=ERR_ROLE_REQUIRED)
        try:
            found = await services.entities(
                EntityQuery(
                    role=role,
                    template_id=template,
                    device_id=device_id,
                    device_name=device_name,
                    include_hidden=include_hidden,
                )
            )
        except HAUnavailableError as exc:
            raise HTTPException(status_code=503, detail=ERR_HA_UNAVAILABLE) from exc
        except UnknownRoleError as exc:
            raise HTTPException(status_code=404, detail=ERR_UNKNOWN_ROLE) from exc
        except UnknownTemplateError as exc:
            raise HTTPException(status_code=404, detail=ERR_UNKNOWN_TEMPLATE) from exc
        return [EntityCandidateOut.from_detected(c) for c in found]

    _register_templates(app, services)
    _register_wizard(app, services)

    @app.get(f"{API_PREFIX}/config/export")
    async def export_config() -> dict[str, Any]:
        return await services.export_config()

    @app.post(
        f"{API_PREFIX}/config/import",
        response_model=ImportResultOut,
        # Explicit descriptions: the defaults come from http.HTTPStatus, whose
        # phrases differ between Python 3.12 and 3.13 (OpenAPI drift guard).
        responses={
            413: {"model": ErrorOut, "description": "Import too large"},
            422: {"model": ErrorOut, "description": "Import rejected"},
        },
    )
    async def import_config(request: Request) -> ImportResultOut:
        limit = services.max_import_bytes
        declared = request.headers.get("content-length")
        if declared is not None and declared.isdigit() and int(declared) > limit:
            raise HTTPException(status_code=413, detail=ERR_IMPORT_TOO_LARGE)
        chunks: list[bytes] = []
        size = 0
        async for chunk in request.stream():
            size += len(chunk)
            if size > limit:
                raise HTTPException(status_code=413, detail=ERR_IMPORT_TOO_LARGE)
            chunks.append(chunk)
        try:
            data = json.loads(b"".join(chunks))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise HTTPException(status_code=422, detail=ERR_INVALID_JSON) from exc
        try:
            sections = await services.import_config(data)
        except ImportRejectedError as exc:
            log.info("config import rejected: %s", exc)  # reason stays in the log
            raise HTTPException(status_code=422, detail=ERR_IMPORT_REJECTED) from exc
        return ImportResultOut(imported_sections=sections)


def _register_forecast(app: FastAPI, services: Services) -> None:
    """PV and load forecasts and their measured accuracy (Phase 4 WP5/WP6; read only, no UI
    yet)."""

    @app.get(f"{API_PREFIX}/forecast/pv", response_model=PvForecastView)
    async def forecast_pv(
        hours: int = Query(default=48, ge=1, le=MAX_VIEW_HOURS),
    ) -> PvForecastView:
        """Per source the latest good P10/P50/P90 in W from the current quarter hour on, with
        its freshness, and ``blended``: the forecast the planner uses (sources bias-calibrated
        where active, blended by inverse 14-day MAE), its weights per horizon bucket, the
        calibration state per source, and the blend without and with every learnt
        calibration for comparison."""
        return await services.pv_forecast(hours)

    @app.get(f"{API_PREFIX}/forecast/accuracy", response_model=ForecastAccuracyView)
    async def forecast_accuracy() -> ForecastAccuracyView:
        """MAE and bias per source and horizon bucket (0-6 h, 6-24 h, 24-48 h) over the last 14
        days, plus the source id ``blended`` (the blended forecast); ``bias_w = actual -
        forecast`` (positive: the source under-forecasts); ``n`` counts 15-minute intervals;
        clipped quarter hours are excluded; computed nightly. The source id ``load_profile`` is
        the base load forecast (scored on every quarter hour, not only in daylight), ``load_ml``
        the optional machine-learning (KNN) load model scored the same way unless
        ``forecast.learning.load_ml_mode`` is ``off``. ``load_model`` compares the two ("ML vs
        profile": pooled 14-day MAE) and says which one the planner uses and why
        (``forecast.load_model.*`` reason); ``null`` without a load forecast."""
        return await services.forecast_accuracy()

    @app.get(f"{API_PREFIX}/forecast/load", response_model=LoadForecastView)
    async def forecast_load(
        hours: int = Query(default=48, ge=1, le=MAX_VIEW_HOURS),
    ) -> LoadForecastView:
        """The base load forecast (house consumption without the configured devices; W,
        P10/P50/P90 on the 15-minute grid from the current quarter hour), learnt from the
        history per day type (workday/weekend/holiday) with an optional temperature term; its
        quality (``ok``, ``cold_start``, ``no_history``), the day type of every forecast date
        and where it came from, and how many quarter hours lacked a device measurement."""
        return await services.load_forecast(hours)

    @app.get(f"{API_PREFIX}/forecast/risk", response_model=RiskView)
    async def forecast_risk() -> RiskView:
        """The risk model now: the windows ``rest_of_today``, ``night``, ``next_day`` and
        ``bridge`` (night + next day) with PV, base load and net energy (P50 and at the risk
        level's quantile), the morning buffer ("battery first until X %") and the evening
        target with their structured reasons, and whether the error distribution is
        ``learned`` (from ``min_history_days`` days of measured net errors) or still taken from
        the ``source_quantiles``. Targets are ``null`` until the ``battery`` section has a
        model."""
        return await services.forecast_risk()

    @app.get(f"{API_PREFIX}/battery/model", response_model=BatteryModelView)
    async def battery_model() -> BatteryModelView:
        """What SunCore learned about the battery from its history (capacity in Wh, charge and
        discharge efficiency as shares of 1, whether the plan uses them), the state of charge
        it never plans to discharge below, where that floor comes from (``settings``,
        ``season`` or ``inverter``) and an installed entity that reports the inverter's own
        minimum when none is configured."""
        return await services.battery_model()


def _register_prices(app: FastAPI, services: Services) -> None:
    @app.get(
        f"{API_PREFIX}/prices",
        response_model=PriceReport,
        responses={404: {"model": ErrorOut, "description": "No usable tariff is configured"}},
        operation_id="get_prices",
    )
    async def prices(
        hours: int = Query(default=48, ge=1, le=PRICES_MAX_HOURS),
    ) -> PriceReport:
        """Import and export prices on the 15-minute grid from now to the end of the known
        prices (at least 24 h where the tariff allows, at most ``hours``), with the source
        and its freshness. A price is ``null`` where no source value covers the interval."""
        try:
            return await services.prices(hours)
        except TariffNotConfiguredError as exc:
            raise HTTPException(status_code=404, detail=ERR_TARIFF_NOT_CONFIGURED) from exc


def _register_plan(app: FastAPI, services: Services) -> None:
    """The planner: current plan, scheduler status and a manual replan (Phase 4 WP9)."""

    @app.get(
        f"{API_PREFIX}/plan",
        response_model=PlanView,
        operation_id="get_plan",
        responses={409: {"model": ErrorOut, "description": "The planner is not running"}},
    )
    async def plan(hours: int = Query(default=PLAN_MAX_HOURS, ge=1, le=PLAN_MAX_HOURS)) -> PlanView:
        """The current plan from now to ``hours`` ahead: per 15-minute interval the expected
        flows, prices, battery and device bands and the reasons; who made it (``solver``,
        ``heuristic`` or ``default`` = none yet), the solver statistics, ``stale`` and whether
        the controller follows it (``in_use``; else ``fallback`` says why)."""
        try:
            return await services.plan_view(hours)
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=ERR_PLANNING_UNAVAILABLE) from exc

    @app.get(
        f"{API_PREFIX}/plan/status",
        response_model=PlanStatusView,
        operation_id="plan_status",
        responses={409: {"model": ErrorOut, "description": "The planner is not running"}},
    )
    async def plan_status() -> PlanStatusView:
        """Last run (time, duration, outcome and reason), pending events and the next run."""
        try:
            return await services.plan_status()
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=ERR_PLANNING_UNAVAILABLE) from exc

    @app.post(
        f"{API_PREFIX}/plan/replan",
        response_model=ReplanAck,
        status_code=202,
        operation_id="replan",
        responses={409: {"model": ErrorOut, "description": "The planner is not running"}},
    )
    async def replan() -> ReplanAck:
        """Ask for a new plan. Debounced (at most one event-triggered run per minute) and
        answered at once with the earliest start; the new plan arrives as a ``plan`` message
        on the live feed."""
        try:
            return await services.replan()
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=ERR_PLANNING_UNAVAILABLE) from exc


def _register_ha_entities(app: FastAPI, services: Services) -> None:
    """Status of the MQTT entity surface and a manual republish (Phase 6 WP3)."""

    @app.get(
        f"{API_PREFIX}/ha-entities/status",
        response_model=HaEntitiesStatusOut,
        operation_id="ha_entities_status",
    )
    async def ha_entities_status() -> HaEntitiesStatusOut:
        """Whether SunCore's entities are published in Home Assistant: the state (``disabled``,
        ``no_broker``, ``connecting``, ``connected``, ``error``), where the broker comes from,
        the number of entities and, when something is wrong, a reason key and (without a
        broker) the hint key for installing the Mosquitto broker app. Everything else in
        SunCore works without it."""
        return HaEntitiesStatusOut.from_core(services.ha_entities_status())

    @app.post(
        f"{API_PREFIX}/ha-entities/republish",
        response_model=HaEntitiesRepublishOut,
        operation_id="ha_entities_republish",
    )
    async def ha_entities_republish() -> HaEntitiesRepublishOut:
        """Publish the discovery configs and all states again (for a broker without the Home
        Assistant birth message). ``republished`` is ``false`` when there is no broker session."""
        return HaEntitiesRepublishOut(republished=await services.ha_entities_republish())


def _register_notifications(app: FastAPI, services: Services) -> None:
    """Notification settings, status and a test message (Phase 6 WP5)."""

    @app.get(
        f"{API_PREFIX}/notifications/settings",
        response_model=NotificationsConfig,
        operation_id="notifications_settings",
    )
    async def settings() -> NotificationsConfig:
        """Categories, push targets, quiet hours and the daily cap (the ``notifications``
        section; defaults while nothing is stored)."""
        stored = await services.get_section("notifications")
        return stored if isinstance(stored, NotificationsConfig) else NotificationsConfig()

    @app.put(
        f"{API_PREFIX}/notifications/settings",
        response_model=NotificationsConfig,
        operation_id="notifications_put_settings",
    )
    async def put_settings(body: NotificationsConfig) -> NotificationsConfig:
        """Replace the notification settings; the service picks them up at once."""
        stored = await services.put_section("notifications", body)
        assert isinstance(stored, NotificationsConfig)
        return stored

    @app.get(
        f"{API_PREFIX}/notifications/status",
        response_model=NotificationsStatusOut,
        operation_id="notifications_status",
    )
    async def status() -> NotificationsStatusOut:
        """Whether the confirm buttons work (``active``) or Home Assistant refused the event
        subscription (``refused``: plain messages with a pointer to the panel), how many push
        targets can carry buttons, and the ``notify`` entities to choose from."""
        return NotificationsStatusOut.from_core(
            services.notifications_status(), services.notify_entity_targets()
        )

    @app.post(
        f"{API_PREFIX}/notifications/test",
        response_model=NotificationTestOut,
        operation_id="notifications_test",
    )
    async def test() -> NotificationTestOut:
        """Send a test message to every push target (at most one every five seconds)."""
        return NotificationTestOut.from_core(await services.notifications_test())


def _register_battery_charge(app: FastAPI, services: Services) -> None:
    """The user's manual charge from the grid (ADR-0024)."""

    @app.post(
        f"{API_PREFIX}/battery/charge",
        response_model=BatteryControlState,
        responses={
            404: {"model": ErrorOut, "description": "No battery adapter (observe-only)"},
            409: {"model": ErrorOut, "description": "Cannot start now (the reason's key)"},
        },
    )
    async def start_battery_charge(body: ManualChargeRequest) -> BatteryControlState:
        """Charge the battery from the grid now, with a fixed power up to a target state of
        charge and at most until ``until`` (ADR-0024). Every write passes the safety gate."""
        try:
            return await services.start_battery_charge(body)
        except BatteryNotControllableError as exc:
            raise HTTPException(status_code=404, detail=ERR_BATTERY_NOT_CONTROLLABLE) from exc
        except ManualChargeRefusedError as exc:
            raise HTTPException(status_code=409, detail=exc.reason.key) from exc
        except ManualChargeWindowError as exc:
            error = manual_charge_window()
            raise RequestValidationError(
                [
                    {
                        "type": error.type,
                        "loc": ("body", "until"),
                        "msg": error.message(),
                        "ctx": error.context or {},
                    }
                ]
            ) from exc

    @app.delete(
        f"{API_PREFIX}/battery/charge",
        response_model=BatteryControlState,
        responses={404: {"model": ErrorOut, "description": "No battery adapter (observe-only)"}},
    )
    async def cancel_battery_charge() -> BatteryControlState:
        """End the manual charge and give the battery back; nothing happens without one."""
        try:
            return await services.cancel_battery_charge()
        except BatteryNotControllableError as exc:
            raise HTTPException(status_code=404, detail=ERR_BATTERY_NOT_CONTROLLABLE) from exc


def _register_control(app: FastAPI, services: Services) -> None:
    """Control state, emergency stop, overrides, proposals and operating modes (WP9)."""

    @app.get(f"{API_PREFIX}/control/state", response_model=ControlState)
    async def control_state() -> ControlState:
        """Per device: observed state, power estimate with uncertainty, effective mode, hold and
        release state, the controller's reasons and the newest gate decision; for the site the
        smoothed total and free surplus and the deficit; the open proposals."""
        return services.control_state()

    @app.post(f"{API_PREFIX}/control/emergency-stop", response_model=EmergencyStopOut)
    async def emergency_stop() -> EmergencyStopOut:
        """Release every device (baseline restored) and refuse all writes until cleared."""
        await services.emergency_stop()
        return EmergencyStopOut(active=True)

    @app.post(f"{API_PREFIX}/control/emergency-stop/clear", response_model=EmergencyStopOut)
    async def clear_emergency_stop() -> EmergencyStopOut:
        """Allow control again; the operating modes are unchanged."""
        await services.clear_emergency_stop()
        return EmergencyStopOut(active=False)

    @app.post(
        f"{API_PREFIX}/devices/{{device_id}}/override",
        response_model=DeviceControlState,
        responses={404: {"model": ErrorOut, "description": "Unknown device"}},
    )
    async def override(device_id: str, body: OverrideCommand) -> DeviceControlState:
        """Boost (N minutes), pause (until a time or until resumed) or resume one device."""
        try:
            return await services.override_device(device_id, body)
        except UnknownDeviceError as exc:
            raise HTTPException(status_code=404, detail=ERR_UNKNOWN_DEVICE) from exc
        except OverrideUntilPastError as exc:
            # Same 422 body as a request validation error: only the service knows the clock.
            error = override_until_past()
            raise RequestValidationError(
                [{"type": error.type, "loc": ("body", "until"), "msg": error.message()}]
            ) from exc

    @app.get(f"{API_PREFIX}/proposals", response_model=list[Decision])
    async def proposals() -> list[Decision]:
        """Open assisted-mode proposals, oldest first (valid until ``expires_at``)."""
        return services.proposals()

    @app.post(
        f"{API_PREFIX}/proposals/{{intent_id}}/confirm",
        response_model=Decision,
        responses={404: {"model": ErrorOut, "description": "Unknown or expired proposal"}},
    )
    async def confirm_proposal(intent_id: str) -> Decision:
        """Confirm: the proposal is submitted as the user's intent; the answer is the gate's
        decision (``accepted``, ``rejected`` by an invariant, ``failed`` ...)."""
        try:
            return await services.confirm_proposal(intent_id)
        except UnknownProposalError as exc:
            raise HTTPException(status_code=404, detail=ERR_UNKNOWN_PROPOSAL) from exc

    @app.post(
        f"{API_PREFIX}/proposals/{{intent_id}}/dismiss",
        status_code=204,
        responses={404: {"model": ErrorOut, "description": "Unknown or expired proposal"}},
    )
    async def dismiss_proposal(intent_id: str) -> Response:
        try:
            await services.dismiss_proposal(intent_id)
        except UnknownProposalError as exc:
            raise HTTPException(status_code=404, detail=ERR_UNKNOWN_PROPOSAL) from exc
        return Response(status_code=204)

    @app.put(f"{API_PREFIX}/operation/mode", response_model=OperationConfig)
    async def set_global_mode(body: ModeRequest) -> OperationConfig:
        """Set the global operating mode. A device runs in ``min(global, device)``; lowering to
        shadow releases the controlled devices (after their minimum run or pause time)."""
        return await services.set_global_mode(body.mode)

    @app.put(
        f"{API_PREFIX}/operation/devices/{{device_id}}",
        response_model=OperationConfig,
        responses={
            404: {"model": ErrorOut, "description": "Unknown device"},
            409: {
                "model": ErrorOut,
                "description": "The device changed since its identity was read",
            },
        },
    )
    async def set_device_mode(device_id: str, body: DeviceModeRequest) -> OperationConfig:
        """Set one device's mode. Anything above shadow needs the device's ``identity`` token
        from the control state; shadow never does."""
        try:
            return await services.set_device_mode(device_id, body.mode, body.identity)
        except UnknownDeviceError as exc:
            raise HTTPException(status_code=404, detail=ERR_UNKNOWN_DEVICE) from exc
        except DeviceIdentityChangedError as exc:
            raise HTTPException(status_code=409, detail=ERR_DEVICE_IDENTITY_CHANGED) from exc

    @app.put(
        f"{API_PREFIX}/operation/battery",
        response_model=OperationConfig,
        responses={
            404: {"model": ErrorOut, "description": "No battery adapter (observe-only)"},
            409: {
                "model": ErrorOut,
                "description": "The battery changed since its identity was read",
            },
        },
    )
    async def set_battery_mode(body: BatteryModeRequest) -> OperationConfig:
        """Set the battery's mode (ADR-0013). Anything above shadow needs the battery's
        ``identity`` token from the control state; shadow never does. An adapter whose hardware
        fallback is not measured runs at most assisted whatever is stored."""
        try:
            return await services.set_battery_mode(body.mode, body.identity)
        except BatteryNotControllableError as exc:
            raise HTTPException(status_code=404, detail=ERR_BATTERY_NOT_CONTROLLABLE) from exc
        except DeviceIdentityChangedError as exc:
            raise HTTPException(status_code=409, detail=ERR_DEVICE_IDENTITY_CHANGED) from exc


def _register_inverter_mode(app: FastAPI, services: Services) -> None:
    """``PUT /api/v1/operation/inverter`` (PR 6-G)."""

    @app.put(
        f"{API_PREFIX}/operation/inverter",
        response_model=OperationConfig,
        responses={
            404: {"model": ErrorOut, "description": "No inverter limit adapter"},
            409: {
                "model": ErrorOut,
                "description": "The inverter adapter changed since its identity was read",
            },
        },
    )
    async def set_inverter_mode(body: InverterModeRequest) -> OperationConfig:
        """Set the inverter limit's mode (PR 6-G, ADR-0018 decision 3). Anything above shadow
        needs the adapter's ``identity`` token from the control state; shadow never does. An
        adapter whose limit is not verified (``inverter.limit_verified``) runs at most assisted
        whatever is stored."""
        try:
            return await services.set_inverter_mode(body.mode, body.identity)
        except InverterNotControllableError as exc:
            raise HTTPException(status_code=404, detail=ERR_INVERTER_NOT_CONTROLLABLE) from exc
        except DeviceIdentityChangedError as exc:
            raise HTTPException(status_code=409, detail=ERR_DEVICE_IDENTITY_CHANGED) from exc


def _refused(exc: VerificationRefusedError) -> JSONResponse:
    body = VerificationRefusedOut(detail=ERR_VERIFICATION_REFUSED, reasons=list(exc.reasons))
    return JSONResponse(body.model_dump(mode="json"), status_code=409)


def _register_inverter_verification(app: FastAPI, services: Services) -> None:
    """The inverter limit verification (PR 7-J, plan phase 7 WP8, ADR-0018 addendum).

    The procedure proposes; every write goes through the safety gate as the user's intent. No
    body: nothing the client sends can choose a limit, a window or a duration.
    """
    path = f"{API_PREFIX}/inverter/verification"
    refused: dict[int | str, dict[str, Any]] = {
        409: {"model": VerificationRefusedOut, "description": "Preconditions not met"}
    }

    @app.get(path, response_model=VerificationView)
    async def verification() -> VerificationView:
        """The procedure's state: phase, the reasons it waits or ended, the baseline and the
        proposed test limit, live export, house load and battery, the last stored outcome."""
        return services.inverter_verification()

    @app.post(path, response_model=VerificationView, responses=refused)
    async def start_verification() -> Response:
        """Start the test (the inverter asset must be assisted). 409 lists the reasons."""
        try:
            view = await services.start_inverter_verification()
        except VerificationRefusedError as exc:
            return _refused(exc)
        return JSONResponse(view.model_dump(mode="json"))

    @app.post(f"{path}/confirm", response_model=VerificationView, responses=refused)
    async def confirm_verification() -> Response:
        """Confirm the proposed test limit: it goes to the safety gate as the user's intent."""
        try:
            view = await services.confirm_inverter_verification()
        except VerificationRefusedError as exc:
            return _refused(exc)
        return JSONResponse(view.model_dump(mode="json"))

    @app.post(f"{path}/abort", response_model=VerificationView)
    async def abort_verification() -> VerificationView:
        """Stop the test; a held test limit is given back through the gate at once."""
        return await services.abort_inverter_verification()


def _register_sections(app: FastAPI, services: Services) -> None:
    """``GET``/``PUT /api/v1/config/<section>`` for every section, typed by its model.

    One pair of routes per section (instead of a ``{section}`` path parameter) so that the
    OpenAPI document and the generated client carry the exact model of each section.
    """
    for name, model in SECTION_MODELS.items():
        _register_section(app, services, name, model)


def _register_section(app: FastAPI, services: Services, name: str, model: type[BaseModel]) -> None:
    path = f"{API_PREFIX}/config/{name}"

    async def get_section() -> BaseModel | None:
        if name == "site":
            return await services.get_site()
        return await services.get_section(name)

    async def put_section(body: BaseModel) -> BaseModel:
        if name == "site":
            assert isinstance(body, SiteConfig)
            await services.put_site(body)
            return body
        if isinstance(body, TariffConfig):
            _check_tariff_against_catalog(body, services.templates())
        if name == "expert":
            guard_expert_document(await services.get_section(name), body)
        try:
            return await services.put_section(name, body)
        except ModeRaiseRejectedError as exc:
            raise HTTPException(status_code=409, detail=ERR_MODE_RAISE_REJECTED) from exc
        except MqttPasswordIsMaskError as exc:
            # Same 422 body as model validation: only the store knows whether a secret exists.
            error = mqtt_password_is_mask()
            raise RequestValidationError(
                [{"type": error.type, "loc": ("body", "password"), "msg": error.message()}]
            ) from exc

    # FastAPI reads the body type from the annotations; they are per section, hence dynamic.
    put_section.__annotations__ = {"body": model, "return": model}
    app.add_api_route(
        path,
        get_section,
        methods=["GET"],
        response_model=model | None,
        operation_id=f"get_config_{name}",
        summary=f"Get the {name} section",
    )
    app.add_api_route(
        path,
        put_section,
        methods=["PUT"],
        response_model=model,
        responses={
            413: {"model": ErrorOut, "description": "Body too large"},
            **(
                {409: {"model": ErrorOut, "description": "The document would raise a mode"}}
                if name == "operation"
                else {}
            ),
        },
        operation_id=f"put_config_{name}",
        summary=f"Replace the {name} section",
    )


def _check_tariff_against_catalog(tariff: TariffConfig, catalog: TemplateCatalog) -> None:
    """Checks a tariff needs the template catalogue for (same 422 body as model validation)."""
    template_id = tariff.import_.template_id
    template = catalog.get(template_id) if template_id is not None else None
    includes = template.price_includes if isinstance(template, TariffTemplate) else None
    includes = tariff.import_.price_includes or includes  # the user's statement wins
    problems: list[tuple[tuple[str, ...], PydanticCustomError]] = []
    error = formula_on_all_in_source(tariff, includes)
    if error is not None:
        problems.append((("body", "import", "formula"), error))
    if isinstance(template, TariffTemplate) and isinstance(template.price_series, ActionSeries):
        required = [p.name for p in template.price_series.params if p.required]
        problems.extend(
            (("body", "import", "action_params", name), error)
            for name, error in missing_action_params(tariff, template.id, required)
        )
    if problems:
        raise RequestValidationError(
            [
                {"type": e.type, "loc": loc, "msg": e.message(), "ctx": e.context or {}}
                for loc, e in problems
            ]
        )


def _history_error(exc: Exception) -> HTTPException:
    if isinstance(exc, UnknownSectionError):
        return HTTPException(status_code=404, detail=ERR_UNKNOWN_SECTION)
    if isinstance(exc, HistoryEntryNotFoundError):
        return HTTPException(status_code=404, detail=ERR_HISTORY_NOT_FOUND)
    return HTTPException(status_code=409, detail=ERR_HISTORY_INVALID)


def _register_history(app: FastAPI, services: Services) -> None:
    @app.get(
        f"{API_PREFIX}/config/{{section}}/history",
        response_model=list[ConfigHistoryEntryOut],
        responses={404: {"model": ErrorOut, "description": "Unknown section"}},
    )
    async def history(section: str) -> list[ConfigHistoryEntryOut]:
        """Replaced bodies of a section, newest first (the last 20)."""
        try:
            entries = await services.section_history(section)
        except UnknownSectionError as exc:
            raise _history_error(exc) from exc
        return [ConfigHistoryEntryOut.from_entry(e) for e in entries]

    @app.post(
        f"{API_PREFIX}/config/{{section}}/history/{{entry_id}}/restore",
        response_model=HistoryRestoreOut,
        responses={
            404: {"model": ErrorOut, "description": "Unknown section or history entry"},
            409: {"model": ErrorOut, "description": "The stored body no longer validates"},
        },
    )
    async def restore(section: str, entry_id: int) -> HistoryRestoreOut:
        """Make a history entry current again (the current body moves to the history)."""
        try:
            restored = await services.restore_section(section, entry_id)
        except (UnknownSectionError, HistoryEntryNotFoundError, ConfigCorruptError) as exc:
            raise _history_error(exc) from exc
        return HistoryRestoreOut(
            section=section, body=restored.model_dump(mode="json", by_alias=True)
        )


def _register_templates(app: FastAPI, services: Services) -> None:
    @app.get(f"{API_PREFIX}/templates", response_model=TemplateListOut)
    async def templates(kind: TemplateKind | None = None) -> TemplateListOut:
        """Template gallery; ``errors`` lists user templates that failed to load."""
        return template_list(services.templates(), kind)

    @app.get(
        f"{API_PREFIX}/templates/{{template_id}}",
        response_model=TemplateDetailOut,
        responses={404: {"model": ErrorOut, "description": "Unknown template"}},
    )
    async def template(template_id: str) -> TemplateDetailOut:
        catalog = services.templates()
        found = catalog.get(template_id)
        if found is None:
            raise HTTPException(status_code=404, detail=ERR_UNKNOWN_TEMPLATE)
        return TemplateDetailOut(origin=catalog.origins.get(template_id, "builtin"), template=found)


def _register_wizard(app: FastAPI, services: Services) -> None:
    @app.get(
        f"{API_PREFIX}/wizard/energy-prefs",
        response_model=EnergyPrefsOut,
        responses={
            502: {"model": ErrorOut, "description": "Home Assistant refused the request"},
            503: {"model": ErrorOut, "description": "Home Assistant not reachable"},
        },
    )
    async def energy_prefs() -> EnergyPrefsOut:
        """Suggestions from the Energy dashboard; ``configured: false`` if it was never saved."""
        try:
            return EnergyPrefsOut.from_core(await services.energy_suggestions())
        except HAUnavailableError as exc:
            raise HTTPException(status_code=503, detail=ERR_HA_UNAVAILABLE) from exc
        except EnergyPrefsFailedError as exc:
            raise HTTPException(status_code=502, detail=ERR_ENERGY_PREFS_FAILED) from exc

    @app.get(
        f"{API_PREFIX}/wizard/battery-adapters",
        response_model=list[BatteryAdapterSuggestionOut],
        responses={503: {"model": ErrorOut, "description": "Home Assistant not reachable"}},
    )
    async def battery_adapters() -> list[BatteryAdapterSuggestionOut]:
        """Battery adapters that fit the installed entities, best first (never applied here)."""
        try:
            found = await services.battery_adapters()
        except HAUnavailableError as exc:
            raise HTTPException(status_code=503, detail=ERR_HA_UNAVAILABLE) from exc
        return [BatteryAdapterSuggestionOut.from_core(s) for s in found]

    @app.post(
        f"{API_PREFIX}/wizard/check",
        response_model=CheckOut,
        responses={413: {"model": ErrorOut, "description": "Body too large"}},
    )
    async def check(body: CheckRequest | None = None) -> CheckOut:
        """System check of the stored site (or of ``site`` in the body) against live values."""
        site = body.site if body is not None else None
        return CheckOut.from_core(await services.system_check(site))

    @app.post(
        f"{API_PREFIX}/preview",
        response_model=PreviewOut,
        responses={
            413: {"model": ErrorOut, "description": "Body too large"},
            422: {"model": ErrorOut, "description": "Fragment names too many entities"},
        },
    )
    async def preview(fragment: dict[str, Any]) -> PreviewOut:
        """Live values of every entity in an unsaved SiteConfig or DeviceConfig fragment."""
        try:
            items = await services.preview(fragment)
        except PreviewTooLargeError as exc:
            raise HTTPException(status_code=422, detail=ERR_PREVIEW_TOO_LARGE) from exc
        return PreviewOut(items=[PreviewItemOut.from_core(i) for i in items])


def _register_live(
    app: FastAPI, services: Services, live_min_interval_s: float, live_health_interval_s: float
) -> None:
    @app.websocket(f"{API_PREFIX}/live")
    async def live(ws: WebSocket) -> None:
        await ws.accept()
        wake = _Wake()
        removers = (
            services.add_change_listener(wake.flows),
            services.add_health_listener(wake.health),
            services.add_control_listener(wake.control),
            services.add_plan_listener(wake.plan),
        )
        pump = asyncio.create_task(
            _pump(ws, services, wake, live_min_interval_s, live_health_interval_s)
        )
        drain = asyncio.create_task(_drain(ws))
        try:
            await asyncio.wait({pump, drain}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for remove in removers:
                remove()
            for task in (pump, drain):
                task.cancel()
            await asyncio.gather(pump, drain, return_exceptions=True)
            await _close_quietly(ws)


# --- live feed ------------------------------------------------------------------


class _Wake:
    """Wake-up signal of the pump: flow data changed and/or the connection state did."""

    def __init__(self) -> None:
        self.event = asyncio.Event()
        self.flows_changed = False
        self.health_changed = False
        self.control_changed = False
        self.plan_changed = False

    def flows(self) -> None:
        self.flows_changed = True
        self.event.set()

    def health(self) -> None:
        self.health_changed = True
        self.event.set()

    def control(self) -> None:
        self.control_changed = True
        self.event.set()

    def plan(self) -> None:
        self.plan_changed = True
        self.event.set()

    def take(self) -> tuple[bool, bool, bool, bool]:
        taken = (self.flows_changed, self.health_changed, self.control_changed, self.plan_changed)
        self.flows_changed = self.health_changed = self.control_changed = False
        self.plan_changed = False
        self.event.clear()
        return taken


def _client_gone(ws: WebSocket, exc: RuntimeError) -> bool:
    """A ``RuntimeError`` is a disconnect only if the client side is really gone."""
    if ws.client_state is WebSocketState.DISCONNECTED:
        return True
    log.error("live websocket failed: %r", exc)
    return False


async def _close_quietly(ws: WebSocket) -> None:
    try:
        await ws.close()
    except WebSocketDisconnect:
        pass
    except RuntimeError as exc:
        if ws.application_state is not WebSocketState.DISCONNECTED:
            _client_gone(ws, exc)  # logs unless the client has gone


async def _drain(ws: WebSocket) -> None:
    """Read and ignore client messages so a disconnect is noticed."""
    try:
        while True:
            await ws.receive_text()
    except WebSocketDisconnect:
        return
    except RuntimeError as exc:
        _client_gone(ws, exc)  # either way the feed ends; the handler closes the socket


def _flows_out(services: Services) -> FlowsOut | None:
    snap = services.flows()
    return None if snap is None else FlowsOut.from_core(snap)


async def _pump(
    ws: WebSocket,
    services: Services,
    wake: _Wake,
    min_interval_s: float,
    health_interval_s: float,
) -> None:
    loop = asyncio.get_running_loop()
    try:
        health = await services.health()
        latest = await services.decisions(SNAPSHOT_DECISIONS)
        snapshot = SnapshotMessage(
            flows=_flows_out(services),
            health=HealthOut.from_report(health),
            decisions=latest,
            control=services.control_state(),
        )
        await ws.send_json(snapshot.model_dump(mode="json"))
        last_decisions = _decision_keys(latest)
        next_health = loop.time() + health_interval_s
        wake.take()
        while True:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(
                    wake.event.wait(), timeout=max(0.0, next_health - loop.time())
                )
            flows_changed, state_changed, control_changed, plan_changed = wake.take()
            if flows_changed:
                msg = FlowsMessage(flows=_flows_out(services))
                await ws.send_json(msg.model_dump(mode="json"))
            if plan_changed:
                pmsg = PlanMessage(plan=services.plan_summary())
                await ws.send_json(pmsg.model_dump(mode="json"))
            if control_changed:
                cmsg = ControlMessage(control=services.control_state())
                await ws.send_json(cmsg.model_dump(mode="json"))
            # Health (with its DB check) runs on its own cadence or on a connection state
            # change, never per flow or control event.
            check_decisions = control_changed
            if state_changed or loop.time() >= next_health:
                health = await services.health()
                next_health = loop.time() + health_interval_s
                hmsg = HealthMessage(health=HealthOut.from_report(health))
                await ws.send_json(hmsg.model_dump(mode="json"))
                check_decisions = True
            if check_decisions:
                latest = await services.decisions(SNAPSHOT_DECISIONS)
                keys = _decision_keys(latest)
                if keys != last_decisions:
                    last_decisions = keys
                    dmsg = DecisionsMessage(decisions=latest)
                    await ws.send_json(dmsg.model_dump(mode="json"))
            if flows_changed or control_changed:
                await asyncio.sleep(min_interval_s)  # throttle: coalesce changes meanwhile
    except WebSocketDisconnect:
        return
    except RuntimeError as exc:
        if _client_gone(ws, exc):
            return
        raise
    except Exception:
        log.exception("live feed failed")
        raise


def _decision_keys(decisions: list[Decision]) -> list[tuple[str, str, str]]:
    return [(d.ts.isoformat(), d.intent.id, d.kind.value) for d in decisions]


# --- static SPA -----------------------------------------------------------------


# Vite names everything under ``assets/`` by content hash, so those files never change and
# may be kept for good. The page itself names the current chunks and must be revalidated on
# every load: without a ``Cache-Control`` header browsers keep it by heuristic freshness, and
# after an app update the old page asked for chunks that no longer existed (blank views).
_SPA_HASHED_PREFIX = "assets/"
_CACHE_IMMUTABLE = "public, max-age=31536000, immutable"
_CACHE_REVALIDATE = "no-cache"


def _mount_spa(app: FastAPI, services: Services) -> None:
    root = services.static_dir
    if root is None:
        return
    root = root.resolve()
    index = root / "index.html"
    if not index.is_file():
        return

    @app.get("/{path:path}", include_in_schema=False)
    async def spa(path: str) -> Response:
        if path == "health" or path.startswith("api/") or path == "api":
            raise HTTPException(status_code=404, detail=ERR_NOT_FOUND)
        candidate = (root / path).resolve()
        hashed = path.startswith(_SPA_HASHED_PREFIX)
        if path and candidate.is_file() and candidate.is_relative_to(root):
            cache = _CACHE_IMMUTABLE if hashed else _CACHE_REVALIDATE
            return FileResponse(candidate, headers={"Cache-Control": cache})
        if hashed:
            # A chunk of an older build: answering with the page would hide the miss behind
            # a 200 and the browser would try to run HTML as a module.
            raise HTTPException(status_code=404, detail=ERR_NOT_FOUND)
        return FileResponse(index, headers={"Cache-Control": _CACHE_REVALIDATE})


# --- OpenAPI --------------------------------------------------------------------


def _openapi(app: FastAPI) -> dict[str, Any]:
    """OpenAPI plus the WebSocket message schemas (FastAPI cannot describe those)."""
    if app.openapi_schema is not None:
        return app.openapi_schema
    from fastapi.openapi.utils import get_openapi  # noqa: PLC0415

    schema = get_openapi(
        title=app.title,
        version=app.version,
        routes=app.routes,
        description="SunCore HTTP API. Live updates: WebSocket `api/v1/live` (see LiveMessage).",
    )
    live = TypeAdapter(LiveMessage).json_schema(ref_template="#/components/schemas/{model}")
    components = schema.setdefault("components", {}).setdefault("schemas", {})
    for name, definition in live.pop("$defs", {}).items():
        components.setdefault(name, definition)
    components["LiveMessage"] = live
    _use_validation_error_schema(schema)
    app.openapi_schema = schema
    return schema


def _use_validation_error_schema(schema: dict[str, Any]) -> None:
    """Describe automatic 422 responses with our body instead of FastAPI's default one."""
    components = schema["components"]["schemas"]
    ours = TypeAdapter(ValidationErrorOut).json_schema(ref_template="#/components/schemas/{model}")
    for name, definition in ours.pop("$defs", {}).items():
        components.setdefault(name, definition)
    components["ValidationErrorOut"] = ours
    default_ref = "#/components/schemas/HTTPValidationError"
    for methods in schema["paths"].values():
        for operation in methods.values():
            response = operation.get("responses", {}).get("422")
            if response is None:
                continue
            content = response.get("content", {}).get("application/json", {})
            if content.get("schema", {}).get("$ref") == default_ref:
                content["schema"] = {"$ref": "#/components/schemas/ValidationErrorOut"}
                response["description"] = "Validation error"
    components.pop("HTTPValidationError", None)
    components.pop("ValidationError", None)

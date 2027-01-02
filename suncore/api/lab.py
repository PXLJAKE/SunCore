# SPDX-License-Identifier: Apache-2.0
"""Labs over HTTP: its switch and figures, and the whole lab under ``lab/`` (ADR-0030)."""

from __future__ import annotations

import dataclasses
from collections.abc import Callable
from datetime import date, datetime
from typing import Any, Final

from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel
from starlette.types import ASGIApp, Receive, Scope, Send

from suncore.api.models import ErrorOut
from suncore.api.services import LabControl, Services
from suncore.lab.models import LabError, LabSettings, LabStatus

LAB_PREFIX: Final = "/lab"
ERR_LAB_OFF: Final = "lab.error.off"


class LabComparisonOut(BaseModel):
    days: int
    first: date | None
    last: date | None
    real_cost: float | None
    lab_cost: float | None
    lab_no_battery_cost: float | None
    lab_charge_wh: float
    lab_discharge_wh: float
    currency: str | None


class LabOut(BaseModel):
    available: bool
    """``False`` inside the lab: there is no lab in the lab."""
    running: bool = False
    live: bool = False
    since: datetime | None = None
    soc_pct: float | None = None
    settings: LabSettings = LabSettings()
    comparison: LabComparisonOut | None = None

    @classmethod
    def from_status(cls, status: LabStatus) -> LabOut:
        return cls(
            available=True,
            running=status.running,
            live=status.live,
            since=status.since,
            soc_pct=status.soc_pct,
            settings=status.settings,
            comparison=LabComparisonOut(**dataclasses.asdict(status.comparison)),
        )


def register_lab(app: FastAPI, services: Services, prefix: str) -> None:
    def control() -> LabControl:
        if services.lab is None:
            raise HTTPException(status_code=404, detail=ERR_LAB_OFF)
        return services.lab

    missing: dict[int | str, dict[str, Any]] = {
        404: {"model": ErrorOut, "description": "No lab here"}
    }

    @app.get(f"{prefix}/lab", response_model=LabOut)
    async def lab_status() -> LabOut:
        if services.lab is None:
            return LabOut(available=False)
        return LabOut.from_status(await services.lab.status())

    @app.put(
        f"{prefix}/lab",
        response_model=LabOut,
        responses={**missing, 409: {"model": ErrorOut, "description": "The lab cannot run"}},
    )
    async def lab_start(settings: LabSettings) -> LabOut:
        """Start the lab, or apply new settings to the running one."""
        lab = control()
        try:
            await lab.start(settings)
        except LabError as exc:
            raise HTTPException(status_code=409, detail=exc.key) from exc
        return LabOut.from_status(await lab.status())

    @app.post(f"{prefix}/lab/stop", response_model=LabOut, responses=missing)
    async def lab_stop() -> LabOut:
        lab = control()
        await lab.stop()
        return LabOut.from_status(await lab.status())

    @app.post(f"{prefix}/lab/reset", response_model=LabOut, responses=missing)
    async def lab_reset() -> LabOut:
        """Stop the lab and delete everything it recorded."""
        lab = control()
        await lab.reset()
        return LabOut.from_status(await lab.status())


class LabGateway:
    """Hands ``lab/...`` to the running lab's own application.

    Mounted behind the middlewares of the real application (peer check, headers); the lab's
    application has the same ones, so its body limits see the same paths as always.
    """

    def __init__(self, lab: LabControl, build: Callable[[Services], ASGIApp]) -> None:
        self._lab = lab
        self._build = build
        self._served: Services | None = None
        self._app: ASGIApp | None = None

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        running = self._lab.services
        if running is not self._served:
            self._served = running
            self._app = None if running is None else self._build(running)
        path = str(scope["path"])
        inner = path.removeprefix(str(scope.get("root_path", ""))) or "/"
        if self._app is not None:
            scope = {**scope, "path": inner, "raw_path": inner.encode(), "root_path": ""}
            await self._app(scope, receive, send)
        elif scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1001})
        elif inner.startswith("/api/"):
            await JSONResponse({"detail": ERR_LAB_OFF}, 503)(scope, receive, send)
        else:  # an old tab or bookmark: back to the real SunCore
            await RedirectResponse("../", 307)(scope, receive, send)


__all__ = ["LAB_PREFIX", "LabGateway", "LabOut", "register_lab"]

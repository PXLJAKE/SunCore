# SPDX-License-Identifier: Apache-2.0
"""What the user sets for the lab, and what the lab tells about itself (ADR-0030)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from typing import Annotated, Self

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints, model_validator

MAX_LAB_LOADS = 5
"""More loads would not make the trial better, only slower."""

Power = Annotated[float, Field(gt=0, le=100_000, allow_inf_nan=False)]


class LabLoad(BaseModel):
    """A made-up load that SunCore may switch in the lab."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]
    power_w: Power


class LabSettings(BaseModel):
    """The made-up battery and loads."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    capacity_wh: Annotated[float, Field(ge=500, le=1_000_000, allow_inf_nan=False)] = 10_000.0
    max_charge_w: Power = 5_000.0
    max_discharge_w: Power = 5_000.0
    min_soc_pct: Annotated[float, Field(ge=5, le=90, allow_inf_nan=False)] = 10.0
    start_soc_pct: Annotated[float, Field(ge=0, le=100, allow_inf_nan=False)] = 50.0
    loads: Annotated[tuple[LabLoad, ...], Field(max_length=MAX_LAB_LOADS)] = ()

    @model_validator(mode="after")
    def _start_above_floor(self) -> Self:
        if self.start_soc_pct < self.min_soc_pct:
            return self.model_copy(update={"start_soc_pct": self.min_soc_pct})
        return self


class LabState(BaseModel):
    """``lab.json``: survives a restart of the app."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    settings: LabSettings = LabSettings()
    enabled: bool = False
    since: AwareDatetime | None = None
    soc_pct: float | None = None
    changed: AwareDatetime | None = None
    """When battery or loads were last changed: the comparison starts again after it."""


@dataclass(frozen=True, slots=True)
class LabComparison:
    """Cost of the days that are complete in both, real plant against lab."""

    days: int
    first: date | None = None
    last: date | None = None
    real_cost: float | None = None
    lab_cost: float | None = None
    """Both as paid to the grid, less the worth of what the battery gained (ADR-0026)."""
    lab_no_battery_cost: float | None = None
    """The lab's house with the lab's tariff, but without its battery."""
    lab_charge_wh: float = 0.0
    lab_discharge_wh: float = 0.0
    currency: str | None = None


class LabError(Exception):
    """The lab cannot do that; ``key`` is the message for the user."""

    def __init__(self, key: str) -> None:
        super().__init__(key)
        self.key = key


@dataclass(frozen=True, slots=True)
class LabStatus:
    settings: LabSettings
    running: bool
    since: datetime | None
    soc_pct: float | None
    live: bool
    """PV and house load of the real plant are arriving."""
    comparison: LabComparison


__all__ = [
    "MAX_LAB_LOADS",
    "LabComparison",
    "LabError",
    "LabLoad",
    "LabSettings",
    "LabState",
    "LabStatus",
]

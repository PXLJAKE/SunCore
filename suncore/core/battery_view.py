# SPDX-License-Identifier: Apache-2.0
"""What the API shows about the battery model in use (ADR-0027)."""

from __future__ import annotations

from typing import Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict

FloorSource = Literal["settings", "season", "inverter"]


class LearnedBatteryOut(BaseModel):
    """What was learned; the efficiencies are ``null`` while the house load is not measured."""

    model_config = ConfigDict(frozen=True)

    capacity_wh: float
    charge_efficiency: float | None
    discharge_efficiency: float | None
    charge_runs: int
    discharge_runs: int
    learned_at: AwareDatetime
    in_use: bool
    """``false``: switched off, or learned against another configured capacity."""


class BatteryModelView(BaseModel):
    """The values SunCore plans with next to the settings."""

    model_config = ConfigDict(frozen=True)

    learned: LearnedBatteryOut | None
    floor_pct: float | None
    """SunCore never plans to discharge below it (``null`` without a battery model)."""
    floor_source: FloorSource
    inverter_min_soc_pct: float | None
    """The inverter's own minimum as last read."""
    inverter_min_soc_suggestion: str | None
    """An installed entity that reports it, when none is configured."""


__all__ = ["BatteryModelView", "FloorSource", "LearnedBatteryOut"]

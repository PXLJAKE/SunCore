# SPDX-License-Identifier: Apache-2.0
"""What a period leaves in the battery and what it wears (ADR-0026).

A bill alone calls charging a loss and discharging a gain. The energy that is in the battery at
the end and was not at the start belongs to the period that paid for it.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta

from suncore.analysis.cost import SlotPrices
from suncore.analysis.energy import SlotEnergy
from suncore.analysis.flows import Flows
from suncore.core.battery import BatteryModel
from suncore.core.series import TimeSeries


@dataclass(frozen=True, slots=True)
class BatteryLedger:
    stored_wh: float | None
    """Stored at the end minus stored at the start; ``None`` without a charge level."""
    stored_price: float | None
    """Currency per stored kWh; ``None`` without a price."""
    wear_cost: float


def stored_change_wh(
    soc_pct: TimeSeries, start: datetime, end: datetime, battery: BatteryModel
) -> float | None:
    """Change of the stored energy over ``[start, end)``. The level at the start is the last one
    before it, so the changes of consecutive days add up to the change of all of them."""
    before: float | None = None
    last: float | None = None
    for i, value in enumerate(soc_pct.values):
        if value is None:
            continue
        at = soc_pct.start + i * soc_pct.step
        if at < start - timedelta(hours=1):
            continue
        if at >= end:
            break
        if at < start or before is None:
            before = value
        if at >= start:
            last = value
    if before is None or last is None:
        return None
    return (last - before) / 100 * battery.capacity_wh


def battery_ledger(
    soc_pct: TimeSeries | None,
    start: datetime,
    end: datetime,
    battery: BatteryModel,
    *,
    slots: Iterable[SlotEnergy],
    prices: SlotPrices,
    flows: Flows,
) -> BatteryLedger:
    paid = [prices[s.start][0] for s in slots if s.start in prices]
    mean = sum(paid) / len(paid) if paid else None
    return BatteryLedger(
        stored_wh=None if soc_pct is None else stored_change_wh(soc_pct, start, end, battery),
        stored_price=None if mean is None else mean * battery.discharge_efficiency,
        wear_cost=(flows.charge_wh + flows.discharge_wh) / 2000 * battery.degradation_cost_per_kwh,
    )

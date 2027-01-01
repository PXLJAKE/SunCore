# SPDX-License-Identifier: Apache-2.0
"""Feed in instead of charging: when the battery should leave the PV surplus alone (ADR-0031).

The objective already weighs the export against the stored energy. Without an order the inverter
charges anyway, so the plan's export never happens. This module finds the slots in which the plan
exports although the battery has room, and keeps only those where that clearly pays:

* **later sun is worth less**: the battery is still filled the same day, in hours with a lower
  export price (``price``) or in which the export limit would throw PV away (``limit``);
* **storing does not pay**: the export earns more than the energy could save in any later hour
  (``value``).

Not charging is a bet on the forecast, and losing it costs more than winning it brings. So the gain
must reach :data:`MARGIN`, the sun of the *cautious* forecast (P10) must still fill the battery as
far as planned, no target of the user may be open, and a hold lasts at least :data:`MIN_SLOTS`.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from typing import Final, Literal

from suncore.planner.inputs import PlannerInputs, PriceMode
from suncore.planner.model import Economics, Schedule

MARGIN: Final = 0.01
"""Least gain per exported kWh (currency) for which the battery is kept from charging."""
STICKY_MARGIN: Final = 0.005
"""The same where the plan in force already holds it: nearly equal prices change nothing."""
MIN_SLOTS: Final = 2
MIN_EXPORT_W: Final = 100.0
RESERVE_ROOM_PCT: Final = 5.0
"""The battery charges first until it is this far above the reserve."""
FILL_WINDOW: Final = timedelta(hours=14)
"""Later sun counts for filling the battery within the same day only."""
EPS_W: Final = 1.0

type Cause = Literal["price", "limit", "value"]


@dataclass(frozen=True, slots=True)
class FeedIn:
    """Why the surplus of a slot is exported although the battery has room."""

    cause: Cause
    price: float
    later_price: float | None = None
    later_slot: int | None = None


def _export_worth(inputs: PlannerInputs, schedule: Schedule, t: int) -> tuple[float, bool]:
    """What one more kWh of surplus brings in slot ``t``, and whether the export limit binds."""
    limit = inputs.export_limit_at(t)
    full = limit is not None and schedule.export_w[t] >= limit - EPS_W
    if full or schedule.curtail_w[t] > EPS_W:
        return 0.0, True
    return (0.0 if inputs.discouraged(t) else inputs.export_price[t]), False


def _stored_worth(inputs: PlannerInputs, t: int) -> float:
    """The most one kWh of surplus stored in slot ``t`` could save in any later hour, whether the
    forecast sees a need for it or not: a battery that looks big enough today is no reason."""
    battery = inputs.battery
    assert battery is not None
    model = battery.model
    later = max(inputs.import_price[t:])
    return later * model.round_trip_efficiency - model.degradation_cost_per_kwh


def _filled_anyway(inputs: PlannerInputs, schedule: Schedule, t: int, window: range) -> bool:
    """The cautious forecast still charges the battery as far as the plan wants."""
    battery = inputs.battery
    assert battery is not None
    top = max(window, key=lambda u: schedule.soc_wh[u])
    need = schedule.soc_wh[top] - schedule.soc_wh[t]
    sun = sum(
        min(battery.max_charge_w, max(0.0, inputs.pv_p10[u] - inputs.load_p50[u])) * inputs.hours[u]
        for u in window
        if u <= top
    )
    return sun * battery.model.charge_efficiency >= need


def _slot(
    inputs: PlannerInputs, econ: Economics, schedule: Schedule, t: int, margin: float
) -> FeedIn | None:
    battery = inputs.battery
    assert battery is not None
    before = battery.soc_wh if t == 0 else schedule.soc_wh[t - 1]
    floor = battery.model.soc_to_wh(min(100.0, battery.reserve_pct + RESERVE_ROOM_PCT))
    if (
        schedule.pv_charge_w[t] > EPS_W
        or schedule.grid_charge_w[t] > EPS_W
        or schedule.export_w[t] < MIN_EXPORT_W
        or before < floor
        or battery.max_wh - before < MIN_EXPORT_W * inputs.hours[t]
    ):
        return None
    if any(
        slot is not None and slot >= t and not goal.orders_only
        for goal, slot in zip(inputs.goals, econ.goal_slots, strict=True)
    ):
        return None
    price = inputs.export_price[t]
    end = inputs.starts[t] + FILL_WINDOW
    window = range(t + 1, next((u for u in range(t, inputs.n) if inputs.starts[u] > end), inputs.n))
    filling = [u for u in window if schedule.pv_charge_w[u] > EPS_W]
    if filling:
        worth, limited, slot = min((*_export_worth(inputs, schedule, u), u) for u in filling)
        if price - worth < margin or not _filled_anyway(inputs, schedule, t, window):
            return None
        return FeedIn("limit" if limited else "price", price, worth, slot)
    if price - _stored_worth(inputs, t) < margin:
        return None
    return FeedIn("value", price)


def feed_in_slots(
    inputs: PlannerInputs, econ: Economics, schedule: Schedule
) -> list[FeedIn | None]:
    """Per slot: why the battery is kept from charging (``None`` = it charges as it likes)."""
    if inputs.battery is None or inputs.price_mode is PriceMode.FLAT:
        return [None] * inputs.n
    previous = inputs.previous
    held = {
        i.start
        for i in (() if previous is None else previous.intervals)
        if i.battery is not None and i.battery.charge_lock
    }
    out = [
        _slot(inputs, econ, schedule, t, STICKY_MARGIN if start in held else MARGIN)
        for t, start in enumerate(inputs.starts)
    ]
    t = 0
    while t < inputs.n:
        end = t
        while end < inputs.n and out[end] is not None:
            end += 1
        running = t == 0 and inputs.starts[0] in held
        if 0 < end - t < MIN_SLOTS and not running:
            out[t:end] = [None] * (end - t)
        t = max(end, t + 1)
    return out


__all__ = ["FeedIn", "feed_in_slots"]

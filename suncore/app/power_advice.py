# SPDX-License-Identifier: Apache-2.0
"""The power advice sensor ("Strom-Ampel"): is now a good time to use electricity at home?

Advice for people who start a washing machine or a dishwasher themselves. It reads the site view
and the plan and never switches anything.

What counts is the power that is **free now**: PV that is exported or flows into the battery
(``battery_w - grid_w``, battery + = charging, grid + = import). The battery's state of charge
does not count: a battery that was filled from the grid at night makes nothing free, and while it
charges from the grid the import cancels the charging.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from statistics import median
from typing import Final, Literal

from suncore.core.control import Plan, PlanInterval
from suncore.core.controlstate import SiteControlState
from suncore.core.signals import Quality

Advice = Literal["use_now", "one_device", "small_devices", "cheap", "wait", "normal", "save"]

LEVEL: Final[dict[Advice, int]] = {
    "save": 0,
    "wait": 1,
    "normal": 1,
    "small_devices": 2,
    "cheap": 2,
    "one_device": 2,
    "use_now": 3,
}
"""The colour of a traffic light: 0 red, 1 yellow, 2 light green, 3 green."""

USE_NOW_W: Final = 2500.0
"""Room for two large appliances, or one that heats at full power."""
ONE_DEVICE_W: Final = 1000.0
SMALL_W: Final = 300.0
KEEP_FACTOR: Final = 0.8
"""A surplus step already reached is kept down to this share of its threshold."""
COVERED_W: Final = 150.0
"""Import below this counts as "the battery covers the house"."""

LOOK_AHEAD: Final = timedelta(hours=6)
"""Nobody waits longer than this for a better moment."""
PRICE_WINDOW: Final = timedelta(hours=24)
MIN_PRICE_WINDOW: Final = timedelta(hours=4)
MIN_SPREAD: Final = 0.2
"""Prices that vary by less than this share of their median are treated as a fixed price."""

SMOOTH: Final = timedelta(minutes=3)
CONFIRM: Final = timedelta(minutes=2)
"""A new advice must hold this long before it is shown; a cloud or a kettle changes nothing."""

_STEPS: Final[tuple[tuple[Advice, float], ...]] = (
    ("use_now", USE_NOW_W),
    ("one_device", ONE_DEVICE_W),
    ("small_devices", SMALL_W),
)
_ORDER: Final[dict[Advice, int]] = {"small_devices": 1, "one_device": 2, "use_now": 3}


@dataclass(frozen=True, slots=True)
class PriceView:
    """Where the current price stands among the next 24 hours."""

    now: float
    low: float
    """At or below: one of the cheap hours."""
    high: float
    """At or above: one of the expensive hours."""


def free_power_w(site: SiteControlState | None) -> float | None:
    """PV power that is exported or stored now; ``None`` without trusted values."""
    if site is None or site.grid_w is None or site.quality is not Quality.OK:
        return None
    if site.battery_w is None:
        # A battery that reports a state of charge but no power: the balance is unknown.
        return None if site.soc_pct is not None else -site.grid_w
    return site.battery_w - site.grid_w


def _upcoming(plan: Plan | None, now: datetime, span: timedelta) -> Sequence[PlanInterval]:
    if plan is None:
        return ()
    return [i for i in plan.intervals if i.end > now and i.start < now + span]


def price_view(plan: Plan | None, now: datetime) -> PriceView | None:
    """``None`` with a fixed price, without prices or when the current price is a guess."""
    priced = [i for i in _upcoming(plan, now, PRICE_WINDOW) if i.prices is not None]
    current = next((i.prices for i in priced if i.covers(now)), None)
    if current is None or current.estimated:
        return None
    if priced[-1].end - now < MIN_PRICE_WINDOW:
        return None
    prices = [i.prices.import_price for i in priced if i.prices is not None]
    low, high = min(prices), max(prices)
    if high - low < MIN_SPREAD * abs(median(prices)) or high == low:
        return None
    quarter = (high - low) / 4
    return PriceView(now=current.import_price, low=low + quarter, high=high - quarter)


def better_soon(plan: Plan | None, now: datetime, prices: PriceView | None) -> bool:
    """The plan expects room for one appliance, or a cheap price, within the next hours."""
    for interval in _upcoming(plan, now, LOOK_AHEAD):
        if interval.start <= now:
            continue
        flows = interval.expected
        if flows is not None and flows.pv_p50_w - flows.load_w - flows.devices_w >= ONE_DEVICE_W:
            return True
        if (
            prices is not None
            and interval.prices is not None
            and not interval.prices.estimated
            and interval.prices.import_price <= prices.low
        ):
            return True
    return False


def advise(  # noqa: PLR0911 - one return per step, in order of priority
    *,
    free_w: float,
    grid_w: float,
    plan: Plan | None,
    now: datetime,
    grid_restricted: bool = False,
    current: Advice | None = None,
) -> Advice:
    """The advice for this moment. ``current`` is the one shown now (hysteresis).

    ``grid_restricted``: island operation or a limit of the grid operator; then only free PV
    counts, not the price.
    """
    shown = 0 if current is None else _ORDER.get(current, 0)
    for step, threshold in _STEPS:
        keeps = shown >= _ORDER[step]
        if free_w >= threshold * (KEEP_FACTOR if keeps else 1.0):
            return step
    if grid_restricted:
        return "save"
    prices = price_view(plan, now)
    interval = None if plan is None else plan.interval_at(now)
    if (
        interval is not None
        and interval.prices is not None
        and not interval.prices.estimated
        and interval.prices.import_price <= 0
    ):
        return "use_now"
    if prices is not None and prices.now <= prices.low:
        return "cheap"
    if better_soon(plan, now, prices):
        return "wait"
    if prices is not None:
        return "save" if prices.now >= prices.high else "normal"
    return "normal" if grid_w <= COVERED_W else "save"


class PowerAdvice:
    """Keeps the advice calm: smoothed power, and a change must hold for :data:`CONFIRM`."""

    def __init__(self) -> None:
        self._samples: deque[tuple[datetime, float, float]] = deque()
        self._shown: Advice | None = None
        self._next: Advice | None = None
        self._next_since: datetime | None = None

    def update(
        self,
        site: SiteControlState | None,
        plan: Plan | None,
        now: datetime,
        *,
        grid_restricted: bool = False,
    ) -> Advice | None:
        """The advice to show; ``None`` without trusted measurements for the smoothing time."""
        if self._samples and self._samples[-1][0] > now:  # the clock was set back
            self._samples.clear()
            self._next = self._next_since = None
        free = free_power_w(site)
        if free is not None and site is not None and site.grid_w is not None:
            self._samples.append((now, free, site.grid_w))
        while self._samples and now - self._samples[0][0] > SMOOTH:
            self._samples.popleft()
        if not self._samples:
            self._shown = self._next = self._next_since = None
            return None
        new = advise(
            free_w=median(s[1] for s in self._samples),
            grid_w=median(s[2] for s in self._samples),
            plan=plan,
            now=now,
            grid_restricted=grid_restricted,
            current=self._shown,
        )
        if self._shown is None or new == self._shown:
            self._shown, self._next, self._next_since = new, None, None
        elif new != self._next or self._next_since is None:
            self._next, self._next_since = new, now
        elif now - self._next_since >= CONFIRM:
            self._shown, self._next, self._next_since = new, None, None
        return self._shown


__all__ = ["LEVEL", "Advice", "PowerAdvice", "PriceView", "advise", "free_power_w", "price_view"]

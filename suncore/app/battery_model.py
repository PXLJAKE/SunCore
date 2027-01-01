# SPDX-License-Identifier: Apache-2.0
"""The battery as it really is (ADR-0027): learned capacity and efficiency, live SoC floors.

* :class:`BatteryModelLearner` learns once a night from the recorded quarter hours
  (``suncore.analysis.battery_learn``), keeps the result in ``learned_param`` and lays it over
  the settings for everything that *plans*. The safety gate keeps the configured model.
* :func:`read_inverter_min_soc` reads the minimum SoC set in the inverter.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Final

import structlog

from suncore.analysis.battery_learn import LearnedBattery, learn_battery, with_learned
from suncore.core.battery import BatterySettings
from suncore.core.battery_view import LearnedBatteryOut
from suncore.core.measurements import (
    SITE_BATTERY_W,
    SITE_GRID_W,
    SITE_HOUSE_W,
    SITE_PV_W,
    SITE_SOC_PCT,
)
from suncore.core.series import SeriesUnit, TimeRange
from suncore.ha.cache import EntityCache, parse_numeric
from suncore.storage import LearnedParamStore, TimeseriesStore
from suncore.storage.learned import NS_BATTERY_MODEL

log = structlog.get_logger(__name__)

WINDOW_DAYS: Final = 60
"""Long enough for full cycles in winter, short enough to follow an ageing battery."""
KEY: Final = "site"
STEP: Final = timedelta(minutes=15)

ATTR_INVERTER_MIN_SOC: Final = "inverter_min_soc"
"""Attribute of the minimum-SoC number of ``kostal_modbus_control`` (``number.py``,
``extra_state_attributes``): the inverter's own minimum, while the state is the limit this
integration holds."""


class BatteryModelLearner:
    def __init__(
        self,
        timeseries: TimeseriesStore | None,
        params: LearnedParamStore | None,
        clock: Callable[[], datetime],
    ) -> None:
        self._timeseries = timeseries
        self._params = params
        self._clock = clock
        self.learned: LearnedBattery | None = None
        self.learned_at: datetime | None = None

    async def load(self) -> None:
        """Take over what was learned before (never raises)."""
        if self._params is None:
            return
        try:
            stored = await self._params.get(NS_BATTERY_MODEL, KEY)
        except Exception:
            log.exception("battery_model.load_failed")
            return
        if stored is not None:
            self.learned = LearnedBattery.from_payload(stored.payload)
            self.learned_at = stored.updated_at

    def planned(self, settings: BatterySettings) -> BatterySettings:
        """``settings`` with the learned model, for planning only."""
        if not settings.learn_model or settings.model is None:
            return settings
        model = with_learned(settings.model, self.learned)
        if model is settings.model:
            return settings
        return settings.model_copy(update={"model": model})

    def out(self, settings: BatterySettings) -> LearnedBatteryOut | None:
        value, at = self.learned, self.learned_at
        if value is None or at is None:
            return None
        return LearnedBatteryOut(
            capacity_wh=value.capacity_wh,
            charge_efficiency=value.charge_efficiency,
            discharge_efficiency=value.discharge_efficiency,
            charge_runs=value.charge_runs,
            discharge_runs=value.discharge_runs,
            learned_at=at,
            in_use=self.planned(settings) is not settings,
        )

    async def nightly(self, settings: BatterySettings, *, house_measured: bool) -> None:
        """Learn from the last :data:`WINDOW_DAYS` days (never raises).

        Without a usable result the last one stays: a winter without full cycles does not
        forget the capacity.
        """
        store, params = self._timeseries, self._params
        if store is None or params is None or settings.model is None or not settings.learn_model:
            return
        end = self._clock()
        window = TimeRange(start=end - timedelta(days=WINDOW_DAYS), end=end)
        try:
            read = store.read_series
            battery = await read(SITE_BATTERY_W, window, "15m", SeriesUnit.W)
            soc = await read(SITE_SOC_PCT, window, "15m", SeriesUnit.PERCENT)
            grid = await read(SITE_GRID_W, window, "15m", SeriesUnit.W)
            pv = await read(SITE_PV_W, window, "15m", SeriesUnit.W)
            house = (
                await read(SITE_HOUSE_W, window, "15m", SeriesUnit.W) if house_measured else None
            )
            learned = learn_battery(
                battery_w=battery.values,
                soc_pct=soc.values,
                grid_w=grid.values,
                pv_w=pv.values,
                house_w=None if house is None else house.values,
                hours=STEP / timedelta(hours=1),
                capacity_wh=settings.model.capacity_wh,
            )
            if learned is None:
                log.info("battery_model.not_enough_data")
                return
            await params.put(NS_BATTERY_MODEL, KEY, learned.payload())
        except Exception:
            log.exception("battery_model.learn_failed")
            return
        self.learned, self.learned_at = learned, end
        log.info("battery_model.learned", **learned.payload())


def _percent(value: object) -> float | None:
    number = (
        parse_numeric(value)
        if isinstance(value, str)
        else float(value)
        if isinstance(value, int | float) and not isinstance(value, bool)
        else None
    )
    return number if number is not None and 0 <= number <= 100 else None


def read_inverter_min_soc(cache: EntityCache, entity_id: str) -> float | None:
    """The minimum SoC the inverter reports (%), ``None`` when it cannot be read.

    An entity with the attribute :data:`ATTR_INVERTER_MIN_SOC` is read by the attribute alone:
    its state is a limit somebody holds over Modbus, not the setting of the inverter.
    """
    cached = cache.get(entity_id)
    if cached is None:
        return None
    attributes = cached.state.attributes
    if ATTR_INVERTER_MIN_SOC in attributes:
        return _percent(attributes[ATTR_INVERTER_MIN_SOC])
    return _percent(cached.state.state)


def suggest_inverter_min_soc(cache: EntityCache) -> str | None:
    """The one entity that reports the inverter's own minimum, ``None`` for none or several."""
    found = [
        entity_id
        for entity_id in cache.ids()
        if (cached := cache.get(entity_id)) is not None
        and ATTR_INVERTER_MIN_SOC in cached.state.attributes
    ]
    return found[0] if len(found) == 1 else None


__all__ = [
    "BatteryModelLearner",
    "read_inverter_min_soc",
    "suggest_inverter_min_soc",
]

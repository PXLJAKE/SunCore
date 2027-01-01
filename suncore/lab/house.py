# SPDX-License-Identifier: Apache-2.0
"""The lab's house: measured PV and load, simulated battery and loads (ADR-0030).

Built on the simulator of the demo mode: :class:`LiveHouse` replaces its weather and load
profile by the values of the real plant, everything else (inverter, service calls, devices) is
the same code the scenarios test.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Final

from suncore.ha.connection import EntityState
from suncore.lab.models import LabSettings
from suncore.sim.demo_devices import DemoDevices, DemoEntity
from suncore.sim.devices import SwitchParams, build_device_set
from suncore.sim.fake_ha import BATTERY_ID, GRID_ID, HOUSE_ID, PV_ID, SOC_ID, FakeHAConnection
from suncore.sim.house import BatteryParams, House, HouseParams, HouseState
from suncore.sim.inverter import InverterParams
from suncore.sim.scenario import Scenario, SimDeviceSpec

LAB_STEP_S: Final = 5
MAX_STEP_S: Final = 60.0
"""After a pause of the process the battery is not charged for the time nobody looked."""
CALL_LOG_KEPT: Final = 50
LAB_SITE_IDS: Final = frozenset({GRID_ID, PV_ID, BATTERY_ID, SOC_ID, HOUSE_ID})


@dataclass(frozen=True, slots=True)
class LiveReading:
    """PV power and house load (without any battery) of the real plant, in W."""

    pv_w: float
    house_w: float


LiveSource = Callable[[], LiveReading | None]


def load_id(index: int) -> str:
    return f"lab_load_{index + 1}"


def lab_scenario(settings: LabSettings, start: datetime, soc_pct: float | None) -> Scenario:
    soc = settings.start_soc_pct if soc_pct is None else soc_pct
    floor = min(settings.min_soc_pct, soc)
    return Scenario(
        name="lab",
        start=start,
        duration_s=LAB_STEP_S,
        step_s=LAB_STEP_S,
        house=HouseParams(
            battery=BatteryParams(
                capacity_wh=settings.capacity_wh,
                max_charge_w=settings.max_charge_w,
                max_discharge_w=settings.max_discharge_w,
                soc_min_pct=floor,
                initial_soc_pct=soc,
            ),
            inverter=InverterParams(min_soc_pct=settings.min_soc_pct),
        ),
        devices=tuple(
            SimDeviceSpec(
                id=load_id(i),
                physics=SwitchParams(
                    friendly_name=load.name, nominal_w=load.power_w, power_sensor=True
                ),
            )
            for i, load in enumerate(settings.loads)
        ),
    )


class LiveHouse(House):
    """A house whose PV and base load are measured."""

    def __init__(self, scenario: Scenario, source: LiveSource, clock: Callable[[], datetime]):
        super().__init__(scenario.house, scenario.start, scenario.step_s)
        self._source = source
        self._clock = clock
        self._last = scenario.start
        self._state: HouseState | None = None
        self.live = False

    @property
    def time(self) -> datetime:
        return max(self._clock(), self._last)

    def step(self, extra_load_w: float = 0.0, *, island: bool = False) -> HouseState:
        del island
        when = self.time
        elapsed = min((when - self._last).total_seconds(), MAX_STEP_S)
        self._last = when
        self._index += 1
        inverter = self.inverter
        assert inverter is not None
        reading = self._source()
        self.live = reading is not None
        if reading is None:  # the battery stands still, the sensors are unavailable
            return HouseState(
                time=when,
                pv_w=0.0,
                load_w=extra_load_w,
                battery_w=0.0,
                soc_pct=inverter.reported_soc_pct,
                grid_w=extra_load_w,
                cloud_factor=1.0,
                devices_w=extra_load_w,
            )
        load_w = max(0.0, reading.house_w) + extra_load_w
        pv_w = max(0.0, reading.pv_w)
        battery_w = inverter.dispatch(when, pv_w - load_w, max(elapsed, 0.001))
        inverter.log.fallback_active.clear()  # test aids that would grow for ever here
        inverter.log.writes.clear()
        return HouseState(
            time=when,
            pv_w=pv_w,
            load_w=load_w,
            battery_w=battery_w,
            soc_pct=inverter.reported_soc_pct,
            grid_w=load_w + battery_w - pv_w,
            cloud_factor=1.0,
            devices_w=extra_load_w,
        )


class LabDevices(DemoDevices):
    """Only the lab's loads: no demo prices, forecasts, weather or counters."""

    def __post_init__(self) -> None:
        self.is_default = False
        self.devices = build_device_set([(d.id, d.physics) for d in self.scenario.devices])

    def step(self, state: HouseState) -> None:
        self.advance_devices(state.time)
        self._state = state

    def entities(self) -> list[DemoEntity]:
        if self._state is None:
            return []
        return [
            DemoEntity(s.entity_id, s.state, s.attributes)
            for s in self.devices.states(self._state.time)
        ]


class LabHouseConnection(FakeHAConnection):
    """The simulator's Home Assistant for the lab's house, in real time and without an end."""

    def __init__(
        self,
        scenario: Scenario,
        source: LiveSource,
        *,
        clock: Callable[[], datetime],
        sleep: Callable[[float], Awaitable[None]],
    ) -> None:
        super().__init__(scenario, clock=clock, sleep=sleep)
        self._source = source

    def _new_house(self) -> House:
        return LiveHouse(self._scenario, self._source, self._clock)

    def _new_devices(self) -> DemoDevices:
        return LabDevices(self._scenario)

    @property
    def live(self) -> bool:
        return isinstance(self._house, LiveHouse) and self._house.live

    @property
    def soc_pct(self) -> float | None:
        return None if self._house_state is None else self._house_state.soc_pct

    def entity_ids(self) -> frozenset[str]:
        """Everything the lab simulates; any other entity is the real Home Assistant's."""
        return frozenset(self._published)

    def published(self) -> dict[str, EntityState]:
        return dict(self._published)

    def _faults_at(
        self, offset_s: int
    ) -> tuple[bool, tuple[frozenset[str], frozenset[str], frozenset[str]]]:
        del offset_s
        gone: frozenset[str] = frozenset() if self.live else LAB_SITE_IDS
        return False, (gone, frozenset(), frozenset())

    def advance(self) -> bool:
        del self.call_log[:-CALL_LOG_KEPT]
        self._apply_step(emit=True)
        return True


__all__ = [
    "LAB_SITE_IDS",
    "LAB_STEP_S",
    "LabDevices",
    "LabHouseConnection",
    "LiveHouse",
    "LiveReading",
    "LiveSource",
    "lab_scenario",
    "load_id",
]

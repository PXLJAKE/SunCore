# SPDX-License-Identifier: Apache-2.0
"""The lab's Home Assistant: real prices and forecasts, a simulated plant, no way to write.

:class:`ReadOnlyHome` is the whole surface the lab has to the real Home Assistant. It has no
service call, no notification and no access to the wrapped connection's ``service_caller``
(ADR-0030 decision 2). :class:`LabConnection` joins it with the lab's simulated house; writes go
to the simulator, which does not know a real entity.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Mapping, Sequence
from datetime import datetime
from typing import Any

from suncore.ha.connection import (
    ConnectionState,
    EntityListener,
    EntityState,
    EntityUpdate,
    HAConnection,
    NotificationActionListener,
    NotifyNotAllowedError,
    RegistryListener,
    ServiceCaller,
    StateListener,
    Unsubscribe,
)
from suncore.lab.house import LabHouseConnection


class ReadOnlyHome:
    """The reading methods of a real connection, and nothing else."""

    __slots__ = (
        "add_entity_listener",
        "add_state_listener",
        "area_registry_list",
        "call_action_response",
        "close",
        "connect",
        "current_state",
        "device_registry_list",
        "energy_get_prefs",
        "energy_solar_forecast",
        "entity_registry_list_for_display",
        "get_config",
        "get_states",
        "statistics_during_period",
        "subscribe_entities",
        "subscribe_registry_updates",
    )

    def __init__(self, home: HAConnection) -> None:
        def current_state() -> ConnectionState:
            return home.state

        self.current_state = current_state
        self.connect = home.connect
        self.close = home.close
        self.add_state_listener = home.add_state_listener
        self.add_entity_listener = home.add_entity_listener
        self.subscribe_entities = home.subscribe_entities
        self.get_states = home.get_states
        self.get_config = home.get_config
        self.entity_registry_list_for_display = home.entity_registry_list_for_display
        self.device_registry_list = home.device_registry_list
        self.area_registry_list = home.area_registry_list
        self.energy_get_prefs = home.energy_get_prefs
        self.energy_solar_forecast = home.energy_solar_forecast
        self.subscribe_registry_updates = home.subscribe_registry_updates
        self.statistics_during_period = home.statistics_during_period
        # Only actions of ``READ_ONLY_ACTIONS`` (prices, forecasts) pass the connection's check.
        self.call_action_response = home.call_action_response


class LabConnection:
    """:class:`~suncore.ha.connection.HAConnection` of the lab."""

    def __init__(self, home: HAConnection, house: LabHouseConnection) -> None:
        self._home = ReadOnlyHome(home)
        self.house = house
        self._entity_listeners: list[EntityListener] = []
        self._subscribed: frozenset[str] = frozenset()
        self.house.add_entity_listener(self._on_house)
        self._home.add_entity_listener(self._on_home)

    # --- state and entities ------------------------------------------------------------------

    @property
    def state(self) -> ConnectionState:
        """The real connection's state: without it prices and forecasts are missing too."""
        return self._home.current_state()

    def add_state_listener(self, listener: StateListener) -> Unsubscribe:
        return self._home.add_state_listener(listener)

    def add_entity_listener(self, listener: EntityListener) -> Unsubscribe:
        self._entity_listeners.append(listener)

        def remove() -> None:
            if listener in self._entity_listeners:
                self._entity_listeners.remove(listener)

        return remove

    async def connect(self) -> None:
        await self.house.connect()
        await self._home.connect()

    async def close(self) -> None:
        await self.house.close()
        await self._home.close()

    def _simulated(self, entity_ids: Collection[str]) -> frozenset[str]:
        return frozenset(entity_ids) & self.house.entity_ids()

    async def subscribe_entities(self, entity_ids: Collection[str]) -> None:
        self._subscribed = frozenset(entity_ids)
        # The simulator ignores ids it does not know; the real one must not hear of its ids.
        await self.house.subscribe_entities(self._subscribed)
        await self._home.subscribe_entities(self._subscribed - self.house.entity_ids())

    def _on_house(self, update: EntityUpdate) -> None:
        # Never as a full snapshot: that would drop every real entity from the cache.
        if update.changed:
            self._emit(EntityUpdate(changed=update.changed, removed=update.removed))

    def _on_home(self, update: EntityUpdate) -> None:
        if not update.full:
            self._emit(update)
            return
        simulated = {e: s for e, s in self.house.published().items() if e in self._subscribed}
        self._emit(EntityUpdate(changed={**update.changed, **simulated}, full=True))

    def _emit(self, update: EntityUpdate) -> None:
        for listener in tuple(self._entity_listeners):
            listener(update)

    async def get_states(self) -> list[EntityState]:
        simulated = self.house.published()
        real = await self._home.get_states()
        return [*simulated.values(), *(s for s in real if s.entity_id not in simulated)]

    # --- reading the real Home Assistant -------------------------------------------------------

    async def get_config(self) -> Mapping[str, Any]:
        return await self._home.get_config()

    async def entity_registry_list_for_display(self) -> Mapping[str, Any]:
        return await self._home.entity_registry_list_for_display()

    async def device_registry_list(self) -> Sequence[Mapping[str, Any]]:
        return await self._home.device_registry_list()

    async def area_registry_list(self) -> Sequence[Mapping[str, Any]]:
        return await self._home.area_registry_list()

    async def energy_get_prefs(self) -> Mapping[str, Any] | None:
        return await self._home.energy_get_prefs()

    async def energy_solar_forecast(self) -> Mapping[str, Mapping[str, float]]:
        return await self._home.energy_solar_forecast()

    async def subscribe_registry_updates(self, listener: RegistryListener) -> Unsubscribe:
        return await self._home.subscribe_registry_updates(listener)

    async def call_action_response(
        self,
        domain: str,
        service: str,
        data: Mapping[str, Any] | None = None,
        *,
        target: Mapping[str, Any] | None = None,
        min_interval_s: float | None = None,
        max_wait_s: float = 0.0,
        rate_key: str | None = None,
    ) -> dict[str, Any]:
        return await self._home.call_action_response(
            domain,
            service,
            data,
            target=target,
            min_interval_s=min_interval_s,
            max_wait_s=max_wait_s,
            rate_key=rate_key,
        )

    async def statistics_during_period(
        self,
        statistic_ids: Sequence[str],
        start: datetime,
        end: datetime | None = None,
        *,
        period: str = "hour",
        types: Sequence[str] | None = None,
        units: Mapping[str, str] | None = None,
    ) -> Mapping[str, Sequence[Mapping[str, Any]]]:
        """The lab's sensors have no statistics: their history is copied at the start."""
        ids = [s for s in statistic_ids if s not in self.house.entity_ids()]
        if not ids:
            return {}
        return await self._home.statistics_during_period(
            ids, start, end, period=period, types=types, units=units
        )

    # --- writing: only into the simulator, or not at all ------------------------------------------

    def service_caller(self) -> ServiceCaller:
        return self.house.service_caller()

    async def notify(
        self,
        domain: str,
        service: str,
        data: Mapping[str, Any],
        target: Mapping[str, Any] | None = None,
    ) -> None:
        del data, target
        msg = f"the lab sends no notifications ({domain}.{service})"
        raise NotifyNotAllowedError(msg)

    def set_notify_services(self, services: Collection[str]) -> None:
        del services

    async def subscribe_notification_actions(
        self,
        listener: NotificationActionListener,
        on_lost: Callable[[], None] | None = None,
    ) -> Unsubscribe:
        del listener, on_lost
        return lambda: None


__all__ = ["LabConnection", "ReadOnlyHome"]

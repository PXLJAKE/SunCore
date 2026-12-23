# SPDX-License-Identifier: Apache-2.0
"""Set-point lift on a ``number`` entity (hot water of a heat pump, ADR-0017 decision 5).

Many heat-pump integrations expose the hot-water target as a ``number`` in °C instead of a
``water_heater`` (Viessmann ViCare, Wolf, Luxtronik, Stiebel Eltron ISG, Overkiz ...). The driver
writes ``number.set_value`` (field ``value``; core checks the entity's ``min``/``max`` but not its
``step``, research/ha-websocket-api.md).

Rules, on top of the gate's (comfort band, never below the user's base):

* only for a ``heat_pump`` device;
* **only °C**: an entity with any other unit, or none, reads as unavailable and is never written -
  a number carries no other proof that it is a temperature;
* clamped to the entity's ``min``/``max`` and snapped to its ``step`` toward the user's base.
  Without a ``min``/``max``, or with a base outside them, a lift is refused:
  clamping could otherwise land on the wrong side of the user's base;
* a write is skipped only when Home Assistant *and* the last value sent agree on the target, and a
  release is always sent: the reported value of a slow integration (ism7mqtt, cloud polling) can be
  minutes old, and a release judged against it would leave the lift standing.

A number has no "off" state: whether hot water is enabled at all is the heat pump's business, and
a lifted target does not enable it. Release writes the takeover set-point back.

``UNVERIFIED``: simulator only, no real heat pump has been driven.
"""

from __future__ import annotations

import math
from typing import Final

from suncore.core.control import DeviceState
from suncore.core.decisions import Action, Intent, SetpointAction
from suncore.core.devices import DeviceConfig, DeviceKind, SetpointControl
from suncore.core.signals import Quality
from suncore.devices.drivers.base import (
    EntityDriver,
    EntityStateView,
    ServiceWriter,
    StateLookup,
    WriteRefusedError,
    as_float,
)
from suncore.devices.setpoint import snap_setpoint

CELSIUS: Final = "°C"
SAME_SETPOINT_C: Final = 1e-6


def _same(a: float, b: float) -> bool:
    return math.isclose(a, b, abs_tol=SAME_SETPOINT_C)


class NumberSetpointDriver(EntityDriver):
    """Lift the hot-water set-point of a heat pump behind one ``number`` entity."""

    def __init__(self, device: DeviceConfig, *, write: ServiceWriter, states: StateLookup) -> None:
        if not isinstance(device.control, SetpointControl):
            msg = f"NumberSetpointDriver needs a setpoint control, got {device.control.kind}"
            raise TypeError(msg)
        super().__init__(device, write=write, states=states)
        self._control = device.control
        self._entity = self.entity_id(device.control.role)
        self._sent_c: float | None = None
        """Last value sent; NaN while (or after) a call whose outcome is unknown."""
        if not self._entity.startswith("number."):
            msg = f"NumberSetpointDriver needs a number entity, got {self._entity}"
            raise ValueError(msg)
        if device.kind is not DeviceKind.HEAT_PUMP:
            msg = f"a number set-point needs device kind heat_pump, got {device.kind.value}"
            raise ValueError(msg)

    def _view(self) -> EntityStateView | None:
        """The usable state: available and in °C."""
        view = self.lookup(self._entity)
        if view is None or view.attributes.get("unit_of_measurement") != CELSIUS:
            return None
        return view

    def _target(self) -> float | None:
        view = self._view()
        return None if view is None else as_float(view.state)

    def effective_step_c(self, view: EntityStateView | None = None) -> float:
        """Set-point grid in force: the entity's ``step``, else the control's ``step_c``."""
        view = view if view is not None else self._view()
        step = as_float(view.attributes.get("step")) if view is not None else None
        return step if step is not None and step > 0 else self._control.step_c

    async def read_back(self) -> Action | None:
        target = self._target()
        return None if target is None else SetpointAction(setpoint_c=target, base_c=target)

    def device_state(self) -> DeviceState:
        target = self._target()
        if target is None:
            return DeviceState(quality=Quality.UNAVAILABLE)
        return DeviceState(on=True, mode="heat", setpoint_c=target)

    async def apply(self, intent: Intent) -> str | None:
        action = intent.action
        if not isinstance(action, SetpointAction):
            raise self.unsupported(intent)
        self.begin_apply()
        return await self._set_setpoint(action)

    async def _set_setpoint(self, action: SetpointAction) -> str | None:
        view = self._view()
        current = self._target()
        if view is None or current is None:
            raise WriteRefusedError(f"{self._entity} is unavailable or not in {CELSIUS}")
        minimum = as_float(view.attributes.get("min"))
        maximum = as_float(view.attributes.get("max"))
        if minimum is None or maximum is None or not minimum <= action.base_c <= maximum:
            raise WriteRefusedError(
                f"{self._entity}: base {action.base_c} is not within min {minimum} / max {maximum}"
            )
        target = snap_setpoint(
            action.setpoint_c,
            base=action.base_c,
            step=self.effective_step_c(view),
            minimum=minimum,
            maximum=maximum,
        )
        if _same(current, target) and (self._sent_c is None or _same(self._sent_c, target)):
            return None  # write only on change
        return await self._send(target)

    async def _send(self, target: float) -> str | None:
        self._sent_c = math.nan
        await self.call("number", "set_value", self._entity, {"value": target})
        self._sent_c = target
        return self.last_context_id()

    async def release(self, baseline: Action | None) -> None:
        """Write the user's own value back, unconditionally and unrounded (one idempotent write)."""
        self.begin_apply()
        if not isinstance(baseline, SetpointAction):
            return
        if self._target() is None:
            raise WriteRefusedError(f"{self._entity} is unavailable or not in {CELSIUS}")
        await self._send(baseline.setpoint_c)


__all__ = ["NumberSetpointDriver"]

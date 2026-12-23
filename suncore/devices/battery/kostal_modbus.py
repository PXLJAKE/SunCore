# SPDX-License-Identifier: Apache-2.0
"""The ``kostal_modbus`` battery adapter: Kostal §3.5 limits through ``modbus.write_register``.

Facts (``docs/research/kostal-plenticore-modbus.md`` §3.5 and "Phase 4 verification",
``ha-websocket-api.md`` "Modbus write action"):

* registers 1280 / 1282 max charge / discharge power (W, float32 in two registers), 1284 / 1286
  the same "in the fallback case", 1288 time until fallback (U32, 30-10800 s). "As soon as
  register 1280 or 1282 has been written, they must continue to be written cyclically. If this
  no longer happens, after ... (register 1288) the limits in 1284 and 1286 become active": a
  documented hardware watchdog;
* external battery management must be enabled: register 1080 = ``0x02``; it is read through a
  modbus sensor the user configured, and the adapter refuses every write otherwise;
* ``modbus.write_register`` (hub, ``slave`` - default 1, so the unit id is always sent -,
  address, value as a list of raw 16-bit words) has **no float32**, **no read action** and
  **only logs a failed write**: the adapter encodes floats itself (word order from register 5,
  the battery configuration) and every write is confirmed through the modbus sensors.

Sequence: before the first limit the fallback registers 1284 / 1286 get the battery's own limits
(1076 / 1078) and 1288 the configured timeout (default 60 s), and the gate reads them back
(:meth:`prepared`) - otherwise nothing else is written. While a limit is held the gate calls
:meth:`keep_alive` every ``heartbeat_s`` (default 20 s) and the adapter re-writes 1280 / 1282.
Release stops the heartbeat and writes the battery's own limits to 1280 / 1282 explicitly; a
dead SunCore leaves the inverter in its own control after the timeout.

**Grid charging (§3.4, ADR-0024)**, only with the role ``charge_setpoint`` mapped: register 1034 is
the DC charge power set-point (W, negative = charge). While SunCore charges, it writes *only* 1034,
at least twice per ``setpoint_timeout_s`` (the time set in the inverter's web server, not readable).
Any further write to an external battery register keeps the last set-point in force, so a charge
ends with one write of 0 W and then **silence** for the timeout plus a margin: :meth:`refusal`
answers ``safety.battery_setpoint_settling`` and nothing is written. The same silence follows a
start, because a set-point of an earlier process may still be in force.

``modbus.write_register`` is a **write** action of this adapter only: it goes through the same
rate-limited ``ServiceCaller.write`` as every device write and is never a read-only action.

``UNVERIFIED`` on hardware: external battery management is not enabled on the maintainer's
inverter yet; the fallback timer has not been measured (the gate caps this adapter at assisted
until ``battery.fallback_measured``); the U32 word order; the modbus hub set-up through the UI.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Final

from suncore.core.battery import (
    BatteryAction,
    BatteryCapability,
    BatteryRanges,
    BatterySettings,
    FieldRange,
    ModbusByteOrder,
    ModbusLink,
)
from suncore.core.battery_adapter import (
    CHARGE_SETPOINT_ROLE,
    KOSTAL_MODBUS_ROLES,
    BatteryAdapterSpec,
    ModbusRegisterSpec,
)
from suncore.core.decisions import Action, Intent, Reason
from suncore.devices.battery.base import BatteryDriver
from suncore.devices.battery.modbus_codec import float32_words, uint32_words
from suncore.devices.drivers.base import ServiceWriter, StateLookup, WriteRefusedError

MODBUS_DOMAIN: Final = "modbus"
WRITE_REGISTER: Final = "write_register"
FALLBACK_TOLERANCE_W: Final = 1.0
DEFAULT_MODBUS_SETTLE_S: Final = 15.0
"""Until a modbus sensor polled the register again (the user's ``scan_interval``; UNVERIFIED)."""

REASON_EXTERNAL_CONTROL_OFF: Final = "safety.battery_external_control_off"
REASON_BYTE_ORDER_MISMATCH: Final = "safety.battery_byte_order_mismatch"
REASON_SETPOINT_SETTLING: Final = "safety.battery_setpoint_settling"
SETPOINT_MARGIN_S: Final = 15.0
"""Silence after a set-point beyond the inverter's timeout (a late write, a proxy's retry)."""
_BYTE_ORDER: Final = {0: ModbusByteOrder.LITTLE, 1: ModbusByteOrder.BIG}
"""Register 5: ``0x00`` little-endian (CDAB), ``0x01`` big-endian (ABCD)."""


class KostalModbusDriver(BatteryDriver):
    """§3.5 charge/discharge limits with the inverter's own fallback (``kostal_modbus``)."""

    def __init__(
        self,
        spec: BatteryAdapterSpec,
        settings: BatterySettings,
        *,
        write: ServiceWriter,
        states: StateLookup,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        if spec.modbus is None:
            msg = "kostal_modbus: the template has no register map"
            raise ValueError(msg)
        if settings.modbus is None:
            msg = "kostal_modbus: battery.modbus (hub, unit id, byte order) is not configured"
            raise ValueError(msg)
        missing = [r for r in KOSTAL_MODBUS_ROLES if r not in settings.entities]
        if missing:
            msg = f"kostal_modbus: unmapped roles {', '.join(missing)}"
            raise ValueError(msg)
        settle = spec.settle_s if spec.settle_s is not None else DEFAULT_MODBUS_SETTLE_S
        super().__init__(settings, write=write, states=states, settle_s=settle)
        self._registers: ModbusRegisterSpec = spec.modbus
        self._link: ModbusLink = settings.modbus
        self._fallback_written: tuple[float, float] | None = None
        self._clock = clock if clock is not None else lambda: datetime.now(UTC)
        self._setpoint: int | None = (
            spec.modbus.charge_setpoint if CHARGE_SETPOINT_ROLE in settings.entities else None
        )
        self._charging = False
        """A charge set-point of this adapter may be in force (set before the first write)."""
        self._setpoint_at: datetime | None = None
        self._wrote = False
        """This process applied a state (else a set-point in 1034 is an earlier process's)."""
        self._silent_until: datetime | None = None
        if self._setpoint is not None:
            self._be_silent()
        timeout = self._link.fallback_timeout_s
        if not (
            self._registers.fallback_timeout_min_s
            <= timeout
            <= self._registers.fallback_timeout_max_s
        ):
            msg = "kostal_modbus: fallback_timeout_s outside the register's range"
            raise ValueError(msg)

    @property
    def capabilities(self) -> frozenset[BatteryCapability]:
        caps = {
            BatteryCapability.CHARGE_LIMIT,
            BatteryCapability.DISCHARGE_LIMIT,
            BatteryCapability.HARDWARE_FALLBACK,
        }
        if self._setpoint is not None:
            caps.add(BatteryCapability.GRID_CHARGE)
        return frozenset(caps)

    @property
    def heartbeat_s(self) -> float | None:
        if self._setpoint is None:
            return self._link.heartbeat_s
        return min(self._link.heartbeat_s, self._link.setpoint_timeout_s / 2)

    @property
    def link(self) -> ModbusLink:
        return self._link

    # --- reading ------------------------------------------------------------------------------

    def own_limits(self) -> tuple[float, float] | None:
        """The battery's own charge / discharge limits (registers 1076 / 1078)."""
        charge = self.value_of("own_charge_limit")
        discharge = self.value_of("own_discharge_limit")
        if charge is None or discharge is None or charge < 0 or discharge < 0:
            return None
        return charge, discharge

    def _be_silent(self) -> None:
        self._silent_until = self._clock() + timedelta(
            seconds=self._link.setpoint_timeout_s + SETPOINT_MARGIN_S
        )

    def _setpoint_expired(self) -> bool:
        """No set-point was written for the timeout plus margin (the gate let go after an
        override, without a release): the inverter left external control by itself."""
        at = self._setpoint_at
        span = timedelta(seconds=self._link.setpoint_timeout_s + SETPOINT_MARGIN_S)
        return at is None or self._clock() - at > span

    def _setpoint_charge_w(self) -> float | None:
        """The charge power register 1034 shows (it keeps the last value after a fallback)."""
        value = self.value_of(CHARGE_SETPOINT_ROLE)
        return None if value is None else max(0.0, -value)

    def refusal(self) -> Reason | None:
        refused = self._precondition()
        if refused is not None or self._silent_until is None:
            return refused
        left = (self._silent_until - self._clock()).total_seconds()
        if left <= 0:
            self._silent_until = None
            return None
        return Reason(key=REASON_SETPOINT_SETTLING)

    def _precondition(self) -> Reason | None:
        """Register 1080 and the byte order."""
        value = self.value_of("external_control")
        expected = self._registers.external_control_value
        if value is None or round(value) != expected:
            return Reason(
                key=REASON_EXTERNAL_CONTROL_OFF,
                args={
                    "value": "unknown" if value is None else str(round(value)),
                    "expected": expected,
                },
            )
        reported = self.value_of("byte_order")
        order = None if reported is None else _BYTE_ORDER.get(round(reported))
        if order is not self._link.byte_order:
            # Register 5 decides how the floats are encoded: never write with a guessed order.
            return Reason(
                key=REASON_BYTE_ORDER_MISMATCH,
                args={
                    "configured": self._link.byte_order.value,
                    "reported": "unknown" if order is None else order.value,
                },
            )
        return None

    def fallback_limits(self) -> tuple[float, float]:
        """What 1284/1286 get: the larger of the battery model's and the battery's own limits
        (1076/1078 when known; their dynamics over temperature and SoC are ``UNVERIFIED``)."""
        own = self.own_limits()
        charge, discharge = self._model.max_charge_w, self._model.max_discharge_w
        if own is not None:
            charge, discharge = max(charge, own[0]), max(discharge, own[1])
        return charge, discharge

    def ranges(self) -> BatteryRanges:
        own = self.own_limits()
        charge, discharge = self._model.max_charge_w, self._model.max_discharge_w
        if own is not None:
            charge, discharge = min(own[0], charge), min(own[1], discharge)
        return BatteryRanges(
            max_charge_w=FieldRange(0.0, charge),
            max_discharge_w=FieldRange(0.0, discharge),
            # Without the battery's own limit (1076) nothing is known about what it may take.
            grid_charge_w=FieldRange(0.0, charge)
            if self._setpoint is not None and own is not None
            else None,
        )

    def prepared(self) -> bool:
        """The fallback registers show what this adapter **wrote** to them (review 4-G, M2):
        not the live battery limits, which may move. Nothing written yet = not prepared."""
        written = self._fallback_written
        charge = self.value_of("fallback_charge_limit")
        discharge = self.value_of("fallback_discharge_limit")
        timeout = self.value_of("fallback_timeout")
        if written is None or charge is None or discharge is None or timeout is None:
            return False
        return (
            abs(charge - written[0]) <= FALLBACK_TOLERANCE_W
            and abs(discharge - written[1]) <= FALLBACK_TOLERANCE_W
            and round(timeout) == self._link.fallback_timeout_s
        )

    async def takeover_baseline(self) -> Action | None:
        """The battery's own limits (1076/1078): what a ``None`` field means and what a release
        restores. The limit registers 1280/1282 may hold a stale foreign value (review M1)."""
        own = self.own_limits()
        if own is None:
            return None
        return BatteryAction(
            max_charge_w=own[0],
            max_discharge_w=own[1],
            grid_charge_w=None if self._setpoint is None else 0.0,
        )

    async def read_back(self) -> Action | None:
        applied = self._applied
        if self._charging and applied is not None:
            # §3.4: only the set-point is written and in force; 1280/1282 show older values.
            grid = self._setpoint_charge_w()
            if grid is None:
                return None
            return applied.model_copy(update={"grid_charge_w": grid})
        charge = self.value_of("charge_limit")
        discharge = self.value_of("discharge_limit")
        if charge is None or discharge is None:
            return None
        # 1034 keeps its last value after the inverter fell back, so it says nothing here.
        return BatteryAction(
            max_charge_w=max(0.0, charge),
            max_discharge_w=max(0.0, discharge),
            grid_charge_w=None if self._setpoint is None else 0.0,
        )

    # --- writing ------------------------------------------------------------------------------

    def _interrupted_charge(self) -> bool:
        """Released without an ``apply`` of this process (a restart) while 1034 shows a charge."""
        return not self._wrote and (self._setpoint_charge_w() or 0.0) > 0

    async def _register(self, address: int, words: list[int]) -> None:
        await self.service(
            MODBUS_DOMAIN,
            WRITE_REGISTER,
            data={
                "hub": self._link.hub,
                "slave": self._link.slave,
                "address": address,
                "value": words,
            },
        )

    async def _float(self, address: int, value: float) -> None:
        await self._register(address, float32_words(float(value), self._link.byte_order))

    async def arm_fallback(self) -> None:
        """Fallback registers first: 1284/1286 = :meth:`fallback_limits`, 1288 = the timeout."""
        if self.refusal() is not None:
            raise WriteRefusedError("the Modbus preconditions do not hold (1080, register 5)")
        charge, discharge = self.fallback_limits()
        self.begin()
        self._fallback_written = (charge, discharge)
        await self._float(self._registers.fallback_max_charge, charge)
        await self._float(self._registers.fallback_max_discharge, discharge)
        await self._register(
            self._registers.fallback_timeout,
            uint32_words(self._link.fallback_timeout_s, self._link.byte_order),
        )

    async def _write_limits(self, action: BatteryAction) -> None:
        own = self.fallback_limits()
        charge = own[0] if action.max_charge_w is None else action.max_charge_w
        discharge = own[1] if action.max_discharge_w is None else action.max_discharge_w
        # Both registers every time: the pair is the state the inverter holds (and re-writing
        # both keeps the documented "written cyclically" condition for either).
        await self._float(self._registers.max_charge, charge)
        await self._float(self._registers.max_discharge, discharge)

    async def _write_setpoint(self, charge_w: float) -> None:
        assert self._setpoint is not None
        self._setpoint_at = self._clock()
        await self._float(self._setpoint, -charge_w if charge_w > 0 else 0.0)

    async def apply(self, intent: Intent) -> str | None:
        action = self.battery_action(intent)
        refusal = self.refusal()
        if refusal is not None:
            raise WriteRefusedError(refusal.key)
        if not self.prepared():
            raise WriteRefusedError("the fallback registers are not confirmed")
        grid = action.grid_charge_w or 0.0
        if self._charging and grid <= 0:
            if not self._setpoint_expired():
                raise WriteRefusedError("a charge set-point is in force: release it first")
            self._charging = False
        self._wrote = True
        self.begin()
        if grid > 0:
            self._charging = True
            await self._write_setpoint(grid)
        else:
            await self._write_limits(action)
        self._applied = action
        return self.last_context_id()

    async def keep_alive(self) -> None:
        """Re-write the held limits or set-point (only while the gate's lease holds)."""
        action = self._applied
        if action is None or self.refusal() is not None:
            return
        self.begin()
        if self._charging:
            await self._write_setpoint(action.grid_charge_w or 0.0)
        else:
            await self._write_limits(action)

    async def release(self, baseline: Action | None) -> None:  # noqa: ARG002 - see below
        """Stop the heartbeat and give the inverter its own limits back explicitly.

        The release target of §3.5 is the battery's own limits (the fallback values), not the
        takeover read-back of 1280 / 1282, which may hold a stale foreign value. Without the
        own limits nothing is written: the stopped heartbeat lets the inverter fall back.

        A charge set-point (§3.4) ends with 0 W and silence instead. 0.0 has the same words in
        either byte order, so it is sent whatever the precondition sensors show.
        """
        self._applied = None
        self.begin()
        if self._setpoint is not None and (self._charging or self._interrupted_charge()):
            await self._write_setpoint(0.0)  # raises = still charging: the gate retries
            self._charging = False
            self._be_silent()
            return
        if self.refusal() is not None:
            return  # nothing can be written; the stopped heartbeat lets the inverter fall back
        own = self.fallback_limits()
        await self._float(self._registers.max_charge, own[0])
        await self._float(self._registers.max_discharge, own[1])


__all__ = [
    "MODBUS_DOMAIN",
    "REASON_EXTERNAL_CONTROL_OFF",
    "WRITE_REGISTER",
    "KostalModbusDriver",
]

# SPDX-License-Identifier: Apache-2.0
"""The ``generic`` battery adapter: template kind ``battery`` roles -> limits (WP10).

What each mapped writable role expresses comes from the template's ``controls``:

* ``min_soc`` number (%): the discharge floor (``min_soc_pct``);
* ``max_charge`` / ``max_discharge`` / ``grid_charge_power`` numbers (W, kW or % of the battery's
  maximum power): the power limits and the forced grid-charge power;
* ``mode`` select: ``no_discharge`` expresses ``max_discharge_w = 0``, ``no_charge``
  ``max_charge_w = 0``, ``force_charge`` a forced grid charge at the battery's full power;
  ``auto`` is the release baseline (exactly one per select, template validation);
* ``force_charge`` switch: on = forced grid charging, off = auto. With a ``grid_charge_power``
  number mapped as well, that number is the power and the switch starts it (ADR-0024); without
  one it charges at the battery's full power;
* ``block_discharge`` switch: on expresses ``max_discharge_w = 0``;
* ``max_soc`` number (%): where the integration stops charging by itself (``max_soc_pct``);
* ``foreign_control`` switches are only read: while one is on - or the start or block switch is
  on and SunCore did not turn it on - the adapter refuses to write (one writer).

Capabilities follow the **mapped** roles (an optional role the user left out gives nothing).
Ranges come from the entity's live ``min``/``max``/``step`` attributes intersected with the
template's; a select or switch can only express the extremes, so its range is a single value
(the gate rejects anything else, B6). ``min_soc`` is rounded **up** to the entity step by the
gate (``safety.battery.quantise``). Writes only on change, read-back is mandatory (the gate
compares after ``settle_s``). A charge starts with the target SoC and the power and only then
the switch; it ends with the switch. Release writes the baseline values of the numbers it holds and
``auto`` / off for a select / switch.

``UNVERIFIED``: no real generic battery has been driven; exercised in the simulator only.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Final

from suncore.core.battery import (
    SOC_FIELDS,
    BatteryAction,
    BatteryCapability,
    BatteryRanges,
    BatterySettings,
    FieldRange,
)
from suncore.core.battery_adapter import (
    BatteryAdapterSpec,
    BatteryModeMeaning,
    ModeSelectSpec,
    NumberLimitSpec,
)
from suncore.core.decisions import Action, Intent, Reason
from suncore.devices.battery.base import BatteryDriver
from suncore.devices.drivers.base import ServiceWriter, StateLookup, WriteRefusedError, as_float

SAME_VALUE: Final = 1e-6

REASON_FOREIGN_CONTROL: Final = Reason(key="safety.battery_foreign_control")
"""Someone else controls the battery through this integration right now."""

_RESTRICTIVE: Final = frozenset(
    {
        BatteryModeMeaning.NO_DISCHARGE,
        BatteryModeMeaning.NO_CHARGE,
        BatteryModeMeaning.FORCE_CHARGE,
    }
)

_FIELD_OF_KIND: Final = {
    "min_soc": "min_soc_pct",
    "max_soc": "max_soc_pct",
    "max_charge": "max_charge_w",
    "max_discharge": "max_discharge_w",
    "grid_charge_power": "grid_charge_w",
}


@dataclass(frozen=True, slots=True)
class _Number:
    role: str
    entity_id: str
    control: NumberLimitSpec
    field: str


_MEMORY_RATE: Final = "charge_power_w"


def _charges(state: Action | None) -> bool:
    return isinstance(state, BatteryAction) and (state.grid_charge_w or 0.0) > 0


class GenericBatteryDriver(BatteryDriver):
    """Battery limits through ``number`` / ``select`` / ``switch`` entities (``generic``)."""

    def __init__(
        self,
        spec: BatteryAdapterSpec,
        settings: BatterySettings,
        *,
        write: ServiceWriter,
        states: StateLookup,
    ) -> None:
        super().__init__(settings, write=write, states=states, settle_s=spec.settle_s)
        self._spec = spec
        self._numbers: dict[str, _Number] = {}
        self._mode: tuple[str, ModeSelectSpec] | None = None
        self._switch: str | None = None
        for number in spec.numbers:
            entity = self.entity_id(number.role)
            if entity is not None:  # else an optional role the user did not map
                field = _FIELD_OF_KIND[number.kind]
                self._numbers[field] = _Number(number.role, entity, number, field)
        if spec.mode is not None:
            entity = self.entity_id(spec.mode.role)
            if entity is not None:
                self._mode = (entity, spec.mode)
        if spec.force_switch_role is not None:
            self._switch = self.entity_id(spec.force_switch_role)
        self._block: str | None = None
        if spec.block_switch_role is not None:
            self._block = self.entity_id(spec.block_switch_role)
        self._foreign = tuple(
            entity
            for role in spec.foreign_switch_roles
            if (entity := self.entity_id(role)) is not None
        )
        self._user_rate_w: float | None = None
        self._sent: dict[str, bool] = {}
        """The last position SunCore wrote per switch since the takeover."""
        self._sent_values: dict[str, float] = {}
        """The same for numbers (in the entity's unit)."""
        self._capabilities = self._derive_capabilities()
        self._user_option: str | None = None
        self._sent_option: str | None = None
        self._started = False
        self._user_switch_on: bool | None = None
        self._attempted = False
        """A write was attempted since the last completed release: the select/switch may show
        SunCore's own (partial) position, never the user's choice (review 4-G re-check)."""

    # --- capabilities and ranges -------------------------------------------------------------

    def _mode_meanings(self) -> set[BatteryModeMeaning]:
        if self._mode is None:
            return set()
        return {o.meaning for o in self._mode[1].options}

    def _derive_capabilities(self) -> frozenset[BatteryCapability]:
        meanings = self._mode_meanings()
        caps: set[BatteryCapability] = set()
        if "min_soc_pct" in self._numbers:
            caps.add(BatteryCapability.MIN_SOC)
        if "max_soc_pct" in self._numbers:
            caps.add(BatteryCapability.MAX_SOC)
        if "max_charge_w" in self._numbers or BatteryModeMeaning.NO_CHARGE in meanings:
            caps.add(BatteryCapability.CHARGE_LIMIT)
        if (
            "max_discharge_w" in self._numbers
            or self._block is not None
            or BatteryModeMeaning.NO_DISCHARGE in meanings
        ):
            caps.add(BatteryCapability.DISCHARGE_LIMIT)
        if (
            "grid_charge_w" in self._numbers
            or self._switch is not None
            or BatteryModeMeaning.FORCE_CHARGE in meanings
        ):
            caps.add(BatteryCapability.GRID_CHARGE)
        return frozenset(caps)

    @property
    def capabilities(self) -> frozenset[BatteryCapability]:
        return self._capabilities

    @property
    def _started_rate(self) -> _Number | None:
        """The charge power number of a power + start switch pair (ADR-0024)."""
        return None if self._switch is None else self._numbers.get("grid_charge_w")

    def charge_power_assumed(self) -> bool:
        return (
            BatteryCapability.GRID_CHARGE in self._capabilities
            and "grid_charge_w" not in self._numbers
        )

    def _own_switches(self) -> tuple[str, ...]:
        """The switches that say who controls the battery. A lone ``force_charge`` switch keeps
        its older meaning: the user's position is remembered and restored."""
        started = (self._switch,) if self._started_rate is not None else ()
        return tuple(e for e in (*started, self._block) if e is not None)

    def _is_on(self, entity_id: str) -> bool:
        view = self.lookup(entity_id)
        return view is not None and view.state == "on"

    def refusal(self) -> Reason | None:
        if any(self._is_on(e) for e in self._foreign):
            return REASON_FOREIGN_CONTROL
        if not self._attempted and any(self._is_on(e) for e in self._own_switches()):
            return REASON_FOREIGN_CONTROL
        return None

    def _factor(self, number: _Number) -> float | None:
        """Entity value x factor = W (or % for ``min_soc``); ``None`` if not convertible."""
        unit = number.control.unit
        if number.field in SOC_FIELDS:
            return 1.0
        if unit == "W":
            return 1.0
        if unit == "kW":
            return 1000.0
        full = (
            self._model.max_discharge_w
            if number.field == "max_discharge_w"
            else self._model.max_charge_w
        )
        return full / 100.0

    def _number_range(self, number: _Number) -> FieldRange | None:
        view = self.lookup(number.entity_id)
        factor = self._factor(number)
        if view is None or factor is None:
            return None
        control = number.control
        low = max(control.min, as_float(view.attributes.get("min")) or control.min)
        high_attr = as_float(view.attributes.get("max"))
        high = min(control.max, high_attr if high_attr is not None else control.max)
        # The coarser of the two: a template keeps a 0.01 % entity from being written all day.
        step = max(as_float(view.attributes.get("step")) or 0.0, control.step or 0.0) or None
        if low > high:
            return None
        return FieldRange(low * factor, high * factor, None if step is None else step * factor)

    def ranges(self) -> BatteryRanges:
        values: dict[str, FieldRange | None] = {
            field: self._number_range(number) for field, number in self._numbers.items()
        }
        if self._started_rate is not None and self.lookup(self._switch) is None:
            values["grid_charge_w"] = None
        meanings = self._mode_meanings()
        mode_ok = self._mode is not None and self.lookup(self._mode[0]) is not None
        if "max_discharge_w" not in values and self._block is not None:
            block_ok = self.lookup(self._block) is not None
            values["max_discharge_w"] = FieldRange(0.0, 0.0) if block_ok else None
        if "max_discharge_w" not in values and BatteryModeMeaning.NO_DISCHARGE in meanings:
            values["max_discharge_w"] = FieldRange(0.0, 0.0) if mode_ok else None
        if "max_charge_w" not in values and BatteryModeMeaning.NO_CHARGE in meanings:
            values["max_charge_w"] = FieldRange(0.0, 0.0) if mode_ok else None
        if "grid_charge_w" not in values:
            full = self._model.max_charge_w
            if self._switch is not None:
                switch_ok = self.lookup(self._switch) is not None
                values["grid_charge_w"] = FieldRange(full, full) if switch_ok else None
            elif BatteryModeMeaning.FORCE_CHARGE in meanings:
                values["grid_charge_w"] = FieldRange(full, full) if mode_ok else None
        return BatteryRanges(**values)

    # --- reading ------------------------------------------------------------------------------

    def _number_value(self, number: _Number) -> float | None:
        view = self.lookup(number.entity_id)
        factor = self._factor(number)
        raw = None if view is None else as_float(view.state)
        if raw is None or factor is None or raw < 0:
            # Below zero is a meaning of the integration's own (Victron -1 = no limit, Fronius
            # negative = the opposite direction): not a limit SunCore could give back.
            return None
        return raw * factor

    def _mode_meaning(self) -> BatteryModeMeaning | None:
        if self._mode is None:
            return None
        view = self.lookup(self._mode[0])
        if view is None:
            return None
        for option in self._mode[1].options:
            if option.value == view.state:
                return option.meaning
        return BatteryModeMeaning.OTHER

    def _direct_values(self) -> dict[str, float | None] | None:
        """What the numbers and the start/block switches show (``None`` = one is unavailable)."""
        values: dict[str, float | None] = {}
        for field, number in self._numbers.items():
            value = self._number_value(number)
            if value is None:
                return None
            values[field] = value
        if any(self.lookup(e) is None for e in self._own_switches()):
            return None
        if self._started_rate is not None and self._switch is not None:
            values["grid_charge_w"] = values["grid_charge_w"] if self._is_on(self._switch) else 0.0
        if self._block is not None and "max_discharge_w" not in values:
            blocked = self._is_on(self._block)
            values["max_discharge_w"] = 0.0 if blocked else self._model.max_discharge_w
        return values

    async def read_back(self) -> Action | None:
        """The readable limits; ``None`` when an entity the adapter holds is unavailable."""
        values = self._direct_values()
        if values is None:
            return None
        meaning = self._mode_meaning()
        if self._mode is not None and meaning is None:
            return None
        meanings = self._mode_meanings()
        if "max_discharge_w" not in values and BatteryModeMeaning.NO_DISCHARGE in meanings:
            discharge = meaning is BatteryModeMeaning.NO_DISCHARGE
            values["max_discharge_w"] = 0.0 if discharge else self._model.max_discharge_w
        if "max_charge_w" not in values and BatteryModeMeaning.NO_CHARGE in meanings:
            charge = meaning is BatteryModeMeaning.NO_CHARGE
            values["max_charge_w"] = 0.0 if charge else self._model.max_charge_w
        if "grid_charge_w" not in values:
            if self._switch is not None:
                view = self.lookup(self._switch)
                if view is None:
                    return None
                values["grid_charge_w"] = self._model.max_charge_w if view.state == "on" else 0.0
            elif BatteryModeMeaning.FORCE_CHARGE in meanings:
                forced = meaning is BatteryModeMeaning.FORCE_CHARGE
                values["grid_charge_w"] = self._model.max_charge_w if forced else 0.0
        if not values:
            return None
        grid, cap = values.get("grid_charge_w"), values.get("max_charge_w")
        if grid is not None and cap is not None and grid > cap:
            values["max_charge_w"] = None  # forced charging overrides a cap (report the force)
        return BatteryAction(**values)

    # --- writing ------------------------------------------------------------------------------

    async def apply(self, intent: Intent) -> str | None:
        action = self.battery_action(intent)
        self.begin()
        if not self._attempted:
            # Only before the first write attempt: after a failed or partial write the select
            # and switch may already show SunCore's position (review 4-G re-check, minor 3).
            self._remember_user_options()
            self._attempted = True
        self._applied = action  # before the writes: a partly written charge counts as SunCore's
        await self._write_state(action)
        return self.last_context_id()

    def _remember_user_options(self) -> None:
        """At takeover: the user's own select option and switch state, restored by ``release``
        (a ``BatteryAction`` baseline cannot hold them; not persisted - after a restart the
        release falls back to ``auto`` / off, the template's release baseline)."""
        if self._mode is not None:
            view = self.lookup(self._mode[0])
            if view is not None and any(o.value == view.state for o in self._mode[1].options):
                self._user_option = view.state
        if self._switch is not None:
            view = self.lookup(self._switch)
            if view is not None and view.state in ("on", "off"):
                self._user_switch_on = view.state == "on"
        if self._started_rate is not None:
            self._user_rate_w = self._number_value(self._started_rate)

    async def _write_state(self, action: BatteryAction) -> None:
        rate = self._started_rate
        charge_w = action.grid_charge_w or 0.0
        if rate is not None and charge_w <= 0:
            await self._write_switch(on=False)  # before anything else: end the charge
        if self._block is not None and "max_discharge_w" not in self._numbers:
            cap = action.max_discharge_w
            await self._write_toggle(self._block, on=cap is not None and cap <= 0 >= charge_w)
        for field, number in self._numbers.items():
            if number is rate:
                continue
            value = getattr(action, field)
            if value is not None:
                await self._write_number(number, value)
        if self._mode is not None:
            await self._write_mode(action)
        if rate is not None and charge_w > 0:
            # Every call waits for the integration: the switch follows only accepted values.
            await self._write_number(rate, charge_w)
            await self._write_switch(on=True)
        if self._switch is not None and "grid_charge_w" not in self._numbers:
            grid = action.grid_charge_w
            if grid is not None:
                await self._write_switch(on=grid > 0)

    async def _write_number(self, number: _Number, value: float) -> None:
        view = self.lookup(number.entity_id)
        factor = self._factor(number)
        if view is None or factor is None:
            raise WriteRefusedError(f"{number.entity_id} is unavailable")
        if not math.isfinite(value):
            raise WriteRefusedError(f"{number.field} is not finite")
        target = round(value / factor, 6)
        current = as_float(view.state)
        sent = self._sent_values.get(number.entity_id, target)
        if (
            current is not None
            and math.isclose(current, target, abs_tol=SAME_VALUE)
            and math.isclose(sent, target, abs_tol=SAME_VALUE)
        ):
            return  # write only on change; the state may still show the value before the last write
        await self.service(
            "number", "set_value", data={"value": target}, entity_id=number.entity_id
        )
        self._sent_values[number.entity_id] = target

    def _wanted_meaning(self, action: BatteryAction) -> BatteryModeMeaning:
        meanings = self._mode_meanings()
        if (
            "grid_charge_w" not in self._numbers
            and self._switch is None
            and BatteryModeMeaning.FORCE_CHARGE in meanings
            and (action.grid_charge_w or 0) > 0
        ):
            return BatteryModeMeaning.FORCE_CHARGE
        if (
            "max_discharge_w" not in self._numbers
            and self._block is None
            and BatteryModeMeaning.NO_DISCHARGE in meanings
            and action.max_discharge_w is not None
            and action.max_discharge_w <= 0
        ):
            return BatteryModeMeaning.NO_DISCHARGE
        if (
            "max_charge_w" not in self._numbers
            and BatteryModeMeaning.NO_CHARGE in meanings
            and action.max_charge_w is not None
            and action.max_charge_w <= 0
        ):
            return BatteryModeMeaning.NO_CHARGE
        return BatteryModeMeaning.AUTO

    async def _write_mode(self, action: BatteryAction) -> None:
        assert self._mode is not None
        entity, control = self._mode
        wanted = self._wanted_meaning(action)
        option = next(o.value for o in control.options if o.meaning is wanted)
        view = self.lookup(entity)
        if view is None:
            raise WriteRefusedError(f"{entity} is unavailable")
        if view.state == option:
            self._sent_option = option
            return
        if wanted is BatteryModeMeaning.AUTO and self._mode_meaning() not in _RESTRICTIVE:
            return  # nothing to lift: the user's own option (e.g. ``other``) stays
        await self.service("select", "select_option", data={"option": option}, entity_id=entity)
        self._sent_option = option

    async def _write_switch(self, *, on: bool) -> None:
        """The start switch. SunCore's charge counts as running from the first attempt to start
        it until a switch-off went through (a failed one must not make it the user's)."""
        assert self._switch is not None
        self._started = self._started or on
        await self._write_toggle(self._switch, on=on)
        self._started = on

    async def _write_toggle(self, entity_id: str, *, on: bool) -> None:
        view = self.lookup(entity_id)
        if view is None:
            raise WriteRefusedError(f"{entity_id} is unavailable")
        shown = view.state == "on"
        if shown == on == self._sent.get(entity_id, on):
            return
        # The cached state may still show the position before SunCore's last write: a charge
        # that was just started is switched off even while the cache says "off".
        # A switch-on that timed out may still land, a failed switch-off may not have: both
        # keep the position at "on", so the next switch-off is sent.
        self._sent[entity_id] = self._sent.get(entity_id, False) or on
        await self.service("switch", "turn_on" if on else "turn_off", entity_id=entity_id)
        self._sent[entity_id] = on

    async def release(self, baseline: Action | None) -> None:
        """Back to the baseline: the numbers SunCore holds, the user's own select option and
        switch state (else ``auto`` / off).

        Raises :class:`WriteRefusedError` when an entity that must be restored is unavailable:
        a release that cannot be written is a failed release (the gate keeps the original
        baseline and retries), never a silent success (review 4-G, B1).
        """
        self.begin()
        rate = self._started_rate
        sent = None if self._applied is None else self._applied.grid_charge_w
        if rate is not None and rate.entity_id in self._sent_values:
            sent = self._sent_values[rate.entity_id] * (self._factor(rate) or 1.0)
        # The gate puts a field the user changed into the baseline: a charge they started
        # themselves goes on. A charge of SunCore whose power they changed still ends.
        theirs = _charges(baseline) and not (self._started or self.charging())
        self._applied = None
        for entity in self._own_switches():
            if not (theirs and entity == self._switch):
                await self._write_toggle(entity, on=False)  # first: end the charge or the lock
        if (
            rate is not None
            and self._user_rate_w is not None
            # else the user changed it since (the old value: the state lags behind the write)
            and sent
            and self._rate_is(rate, sent, self._user_rate_w)
        ):
            await self._write_number(rate, self._user_rate_w)
        if isinstance(baseline, BatteryAction):
            for field, number in self._numbers.items():
                if number is rate:
                    continue
                value = getattr(baseline, field)
                if value is None:
                    continue
                if self.lookup(number.entity_id) is None:
                    raise WriteRefusedError(f"{number.entity_id} is unavailable")
                await self._write_number(number, value)
        await self._restore_mode()
        if self._switch is not None and "grid_charge_w" not in self._numbers:
            if self.lookup(self._switch) is None:
                raise WriteRefusedError(f"{self._switch} is unavailable")
            await self._write_toggle(self._switch, on=theirs or bool(self._user_switch_on))
        self.forget()

    async def _restore_mode(self) -> None:
        if self._mode is None:
            return
        entity, control = self._mode
        view = self.lookup(entity)
        if view is None:
            raise WriteRefusedError(f"{entity} is unavailable")
        option = self._user_option or next(
            o.value for o in control.options if o.meaning is BatteryModeMeaning.AUTO
        )
        picked = self._sent_option is not None and view.state != self._sent_option
        if view.state != option and not picked:  # else the user chose a third option
            await self.service("select", "select_option", data={"option": option}, entity_id=entity)

    def _rate_is(self, rate: _Number, *values: float) -> bool:
        """The integration may round the power to its own step."""
        shown, factor = self._number_value(rate), self._factor(rate) or 1.0
        margin = (rate.control.step or 1.0) * factor
        return shown is not None and any(abs(shown - v) < margin for v in values)

    def ends_own_charge(self) -> bool:
        return self._started_rate is not None and (self._started or self.charging())

    def memory(self) -> dict[str, float]:
        rate = None if self._started_rate is None else self._number_value(self._started_rate)
        return {} if rate is None else {_MEMORY_RATE: rate}

    def recall(self, memory: Mapping[str, float], held: BatteryAction | None) -> None:
        if self._user_rate_w is None:
            self._user_rate_w = memory.get(_MEMORY_RATE)
        if self._applied is None:
            self._applied = held

    def forget(self) -> None:
        self._applied = None
        self._user_option = self._sent_option = None
        self._started = False
        self._user_switch_on = None
        self._user_rate_w = None
        self._sent, self._sent_values = {}, {}
        self._attempted = False


__all__ = ["GenericBatteryDriver"]

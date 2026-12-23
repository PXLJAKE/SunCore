# SPDX-License-Identifier: Apache-2.0
"""Charging from the grid (ADR-0024): the exact service calls of both routes, their order, what a
release restores and when an adapter refuses to write."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from suncore.core.battery import (
    BatteryAction,
    BatteryCapability,
    BatteryModel,
    BatterySettings,
    FieldRange,
    ModbusByteOrder,
    ModbusLink,
)
from suncore.core.site import EntityRef
from suncore.devices.battery import BatteryDriver, create_battery_driver
from suncore.devices.battery.modbus_codec import words_float32
from suncore.devices.drivers.base import WriteRefusedError
from suncore.templates import BatteryTemplate, load_templates
from tests.devices.drivers.fakes import Call, FakeHA, intent

CATALOG = load_templates(Path(__file__).resolve().parents[3] / "templates")
MODEL = BatteryModel(capacity_wh=29_600, max_charge_w=13_000, max_discharge_w=13_000)

START, BLOCK = "switch.charge_start", "switch.block_discharge"
OTHER = "switch.discharge_start"
RATE, TARGET = "number.charge_rate", "number.max_soc"
INTEGRATION = {
    "charge_start_switch": START,
    "charge_rate_number": RATE,
    "max_soc_number": TARGET,
    "block_discharge_switch": BLOCK,
    "discharge_start_switch": OTHER,
}


def battery(ha: FakeHA, template_id: str, entities: dict[str, str], **kw: Any) -> BatteryDriver:
    found = CATALOG.get(template_id)
    assert isinstance(found, BatteryTemplate)
    clock = kw.pop("clock", None)
    settings = BatterySettings(
        adapter_template_id=template_id,
        entities={r: EntityRef(entity_id=e) for r, e in entities.items()},
        model=MODEL,
        **kw,
    )
    return create_battery_driver(
        found.adapter_spec(), settings, write=ha.write, states=ha.lookup, clock=clock
    )


def act(**fields: float) -> Any:
    return intent(BatteryAction(**fields), asset="battery")


def follow(ha: FakeHA) -> None:
    """Every accepted call shows at once, like Home Assistant after a blocking call."""

    def on_call(call: Call) -> None:
        entity = call.target["entity_id"]
        known = ha.states[entity]
        if call.domain == "switch":
            ha.set(entity, "on" if call.service == "turn_on" else "off")
        else:
            assert call.service_data is not None
            ha.set(entity, str(call.service_data["value"]), **known.attributes)

    ha.on_call = on_call


def integration(ha: FakeHA, *, live: bool = True) -> BatteryDriver:
    for switch in (START, BLOCK, OTHER):
        ha.set(switch, "off")
    ha.set(RATE, "4200", min=0, max=17_600, step=100, unit_of_measurement="W")
    ha.set(TARGET, "100", min=5, max=100, step=1, unit_of_measurement="%")
    if live:
        follow(ha)
    return battery(ha, "kostal.plenticore_battery_control", INTEGRATION)


def calls(ha: FakeHA) -> list[tuple[str, Any]]:
    out: list[tuple[str, Any]] = []
    for c in ha.calls:
        value = c.service if c.service_data is None else c.service_data["value"]
        out.append((c.target["entity_id"], value))
    return out


async def test_the_integration_route_can_charge_hand_over_a_target_and_lock() -> None:
    driver = integration(FakeHA())
    assert driver.capabilities == {
        BatteryCapability.GRID_CHARGE,
        BatteryCapability.MAX_SOC,
        BatteryCapability.DISCHARGE_LIMIT,
    }
    assert driver.ranges().grid_charge_w == FieldRange(0, 17_600, 100)
    assert driver.ranges().max_soc_pct == FieldRange(5, 100, 1)
    assert await driver.read_back() == BatteryAction(
        grid_charge_w=0, max_soc_pct=100, max_discharge_w=13_000
    )


async def test_target_then_power_then_switch_and_the_other_way_round() -> None:
    ha = FakeHA()
    driver = integration(ha)
    baseline = await driver.takeover_baseline()
    await driver.apply(act(grid_charge_w=3000, max_soc_pct=60, max_discharge_w=13_000))
    assert calls(ha) == [(TARGET, 60), (RATE, 3000), (START, "turn_on")]
    observed = await driver.read_back()
    assert isinstance(observed, BatteryAction)
    assert (observed.grid_charge_w, observed.max_soc_pct) == (3000, 60)
    ha.calls.clear()
    await driver.apply(act(grid_charge_w=2000, max_soc_pct=60, max_discharge_w=13_000))
    assert calls(ha) == [(RATE, 2000)]  # a new power needs no restart of the charge
    ha.calls.clear()
    await driver.release(baseline)
    assert calls(ha) == [(START, "turn_off"), (RATE, 4200), (TARGET, 100)]


async def test_a_refused_power_never_starts_the_charge() -> None:
    ha = FakeHA()
    driver = integration(ha)

    def refuse(call: Call) -> None:
        if call.target["entity_id"] == RATE:
            raise RuntimeError("Home Assistant refused")

    ha.on_call = refuse
    with pytest.raises(RuntimeError):
        await driver.apply(act(grid_charge_w=3000, max_soc_pct=60))
    assert START not in [entity for entity, _ in calls(ha)]


async def test_a_charge_is_switched_off_although_the_cache_still_shows_off() -> None:
    """Cancelled right after the start: the state of the switch has not arrived yet."""
    ha = FakeHA()
    driver = integration(ha, live=False)
    baseline = await driver.takeover_baseline()
    await driver.apply(act(grid_charge_w=3000))
    assert ha.states[START].state == "off"
    await driver.release(baseline)
    assert (START, "turn_off") in calls(ha)


async def test_lock_and_charge_replace_each_other() -> None:
    ha = FakeHA()
    driver = integration(ha)
    baseline = await driver.takeover_baseline()
    await driver.apply(act(max_discharge_w=0, grid_charge_w=0))
    assert calls(ha) == [(BLOCK, "turn_on")]
    ha.calls.clear()
    await driver.apply(act(grid_charge_w=3000, max_discharge_w=13_000))
    assert calls(ha) == [(BLOCK, "turn_off"), (RATE, 3000), (START, "turn_on")]
    ha.calls.clear()
    await driver.apply(act(max_discharge_w=0, grid_charge_w=0))
    assert calls(ha) == [(START, "turn_off"), (BLOCK, "turn_on")]
    ha.calls.clear()
    await driver.release(baseline)
    assert (BLOCK, "turn_off") in calls(ha)


@pytest.mark.parametrize("entity_id", [START, BLOCK, OTHER])
async def test_a_switch_someone_else_turned_on_forbids_every_write(entity_id: str) -> None:
    ha = FakeHA()
    driver = integration(ha)
    assert driver.refusal() is None
    ha.set(entity_id, "on")
    refusal = driver.refusal()
    assert refusal is not None
    assert refusal.key == "safety.battery_foreign_control"


async def test_its_own_charge_is_no_foreign_control() -> None:
    ha = FakeHA()
    driver = integration(ha)
    await driver.apply(act(grid_charge_w=3000))
    assert ha.states[START].state == "on"
    assert driver.refusal() is None
    ha.set(OTHER, "on")
    assert driver.refusal() is not None


async def test_a_release_with_an_unavailable_switch_fails_loudly() -> None:
    ha = FakeHA()
    driver = integration(ha)
    await driver.apply(act(grid_charge_w=3000))
    ha.set(START, "unavailable")
    assert await driver.read_back() is None
    with pytest.raises(WriteRefusedError):
        await driver.release(BatteryAction(max_soc_pct=100))


# --- the Kostal set-point 1034 ---------------------------------------------------------------

SENSORS = {
    "byte_order": 5,
    "external_control": 1080,
    "charge_limit": 1280,
    "discharge_limit": 1282,
    "fallback_charge_limit": 1284,
    "fallback_discharge_limit": 1286,
    "fallback_timeout": 1288,
    "own_charge_limit": 1076,
    "own_discharge_limit": 1078,
    "charge_setpoint": 1034,
}


class Clock:
    def __init__(self) -> None:
        self.now = datetime(2026, 12, 23, 20, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now


async def setpoint(ha: FakeHA, clock: Clock, *, shown: str = "0") -> BatteryDriver:
    values = {5: "0", 1080: "2", 1076: "13000", 1078: "13000", 1034: shown}
    for register in SENSORS.values():
        ha.set(f"sensor.k_{register}", values.get(register, "0"))
    return battery(
        ha,
        "kostal.plenticore_g3_modbus",
        {role: f"sensor.k_{register}" for role, register in SENSORS.items()},
        modbus=ModbusLink(slave=71, byte_order=ModbusByteOrder.LITTLE),
        clock=clock,
    )


async def armed(ha: FakeHA, clock: Clock) -> BatteryDriver:
    driver = await setpoint(ha, clock)
    clock.now += timedelta(seconds=80)
    await driver.arm_fallback()
    for register, value in ((1284, "13000"), (1286, "13000"), (1288, "60")):
        ha.set(f"sensor.k_{register}", value)
    assert driver.prepared()
    ha.calls.clear()
    return driver


def registers(ha: FakeHA) -> list[tuple[int, float]]:
    out = []
    for c in ha.calls:
        assert c.service_data is not None
        value = words_float32(c.service_data["value"], ModbusByteOrder.LITTLE)
        out.append((c.service_data["address"], value))
    return out


async def test_only_the_setpoint_is_written_while_charging() -> None:
    ha, clock = FakeHA(), Clock()
    driver = await armed(ha, clock)
    assert BatteryCapability.GRID_CHARGE in driver.capabilities
    await driver.apply(act(grid_charge_w=3000))
    await driver.keep_alive()
    assert registers(ha) == [(1034, -3000), (1034, -3000)]
    assert driver.heartbeat_s is not None
    assert driver.heartbeat_s <= 30


async def test_the_end_is_one_zero_and_then_silence() -> None:
    ha, clock = FakeHA(), Clock()
    driver = await armed(ha, clock)
    await driver.apply(act(grid_charge_w=3000))
    ha.calls.clear()
    await driver.release(None)
    assert registers(ha) == [(1034, 0)]
    clock.now += timedelta(seconds=70)
    refusal = driver.refusal()
    assert refusal is not None
    assert refusal.key == "safety.battery_setpoint_settling"
    await driver.keep_alive()
    assert len(ha.calls) == 1
    clock.now += timedelta(seconds=10)
    assert driver.refusal() is None


async def test_limits_wait_until_the_setpoint_was_released() -> None:
    ha, clock = FakeHA(), Clock()
    driver = await armed(ha, clock)
    await driver.apply(act(grid_charge_w=3000))
    with pytest.raises(WriteRefusedError):
        await driver.apply(act(max_discharge_w=0))


async def test_a_charge_left_by_a_crash_is_ended_by_the_recovery_release() -> None:
    ha, clock = FakeHA(), Clock()
    driver = await setpoint(ha, clock, shown="-3000")
    assert driver.refusal() is not None  # silent at first: another set-point may still be alive
    await driver.release(None)
    assert registers(ha) == [(1034, 0)]


async def test_without_the_role_there_is_no_grid_charging() -> None:
    ha = FakeHA()
    await setpoint(ha, Clock())
    roles = {r: f"sensor.k_{n}" for r, n in SENSORS.items() if r != "charge_setpoint"}
    link = ModbusLink(slave=71, byte_order=ModbusByteOrder.LITTLE)
    driver = battery(ha, "kostal.plenticore_g3_modbus", roles, modbus=link)
    assert BatteryCapability.GRID_CHARGE not in driver.capabilities
    assert driver.refusal() is None


# --- findings of the control-safety review ------------------------------------------------------


async def test_lagging_number_states_do_not_leave_target_and_power_behind() -> None:
    ha = FakeHA()
    driver = integration(ha, live=False)
    baseline = await driver.takeover_baseline()
    await driver.apply(act(grid_charge_w=3000, max_soc_pct=60))
    ha.calls.clear()
    await driver.release(baseline)
    assert calls(ha) == [(START, "turn_off"), (RATE, 4200), (TARGET, 100)]


async def test_a_restarted_driver_restores_the_users_power_unless_it_changed() -> None:
    for shown, expected in ((3000, [(RATE, 4200)]), (5000, [])):
        ha = FakeHA()
        first = integration(ha)
        memory = first.memory()
        held = BatteryAction(grid_charge_w=3000, max_soc_pct=60)
        await first.apply(intent(held, asset="battery"))
        ha.set(RATE, str(shown), **ha.states[RATE].attributes)
        ha.calls.clear()
        second = battery(ha, "kostal.plenticore_battery_control", INTEGRATION)
        second.recall(memory, held)
        await second.release(BatteryAction(max_soc_pct=100))
        assert [c for c in calls(ha) if c[0] == RATE] == expected


async def test_after_letting_go_a_running_charge_is_foreign() -> None:
    ha = FakeHA()
    driver = integration(ha)
    await driver.apply(act(max_discharge_w=0, grid_charge_w=0))
    ha.set(BLOCK, "off")
    ha.set(START, "on")
    driver.forget()
    assert driver.refusal() is not None


async def test_a_charge_the_user_starts_during_a_lock_goes_on_after_letting_go() -> None:
    ha = FakeHA()
    driver = integration(ha)
    baseline = await driver.takeover_baseline()
    assert isinstance(baseline, BatteryAction)
    await driver.apply(act(max_discharge_w=0))
    ha.set(BLOCK, "off")
    ha.set(RATE, "3500", min=0, max=17_600, step=100, unit_of_measurement="W")
    ha.set(START, "on")
    ha.calls.clear()
    await driver.release(baseline.model_copy(update={"grid_charge_w": 3500}))
    assert (START, "turn_off") not in calls(ha)
    assert RATE not in [entity for entity, _ in calls(ha)]
    assert ha.states[START].state == "on"


async def test_a_charge_of_suncore_ends_although_the_user_changed_its_power() -> None:
    ha = FakeHA()
    driver = integration(ha)
    baseline = await driver.takeover_baseline()
    assert isinstance(baseline, BatteryAction)
    await driver.apply(act(grid_charge_w=3000, max_soc_pct=60))
    ha.set(RATE, "2500", min=0, max=17_600, step=100, unit_of_measurement="W")
    ha.calls.clear()
    await driver.release(baseline.model_copy(update={"grid_charge_w": 2500}))
    assert calls(ha) == [(START, "turn_off"), (TARGET, 100)]


async def test_a_start_that_timed_out_is_switched_off_by_the_next_lock() -> None:
    ha = FakeHA()
    driver = integration(ha)
    follow_on, failing = ha.on_call, True
    assert follow_on is not None

    def on_call(call: Call) -> None:
        if failing and call.target["entity_id"] == START:
            raise RuntimeError("timeout")
        follow_on(call)

    ha.on_call = on_call
    with pytest.raises(RuntimeError):
        await driver.apply(act(grid_charge_w=3000, max_soc_pct=60))
    failing = False
    ha.calls.clear()
    await driver.apply(act(max_discharge_w=0))  # the switch still shows "off"
    assert calls(ha)[0] == (START, "turn_off")


async def test_a_failed_switch_off_is_sent_again_although_the_cache_shows_off() -> None:
    ha = FakeHA()
    driver = integration(ha, live=False)  # the switch keeps showing "off"
    await driver.apply(act(grid_charge_w=3000, max_soc_pct=60))
    failing = True

    def on_call(call: Call) -> None:
        if failing and call.service == "turn_off":
            raise RuntimeError("timeout")

    ha.on_call = on_call
    with pytest.raises(RuntimeError):
        await driver.apply(act(max_discharge_w=0))
    failing = False
    ha.calls.clear()
    await driver.apply(act(max_discharge_w=0))
    assert calls(ha)[0] == (START, "turn_off")

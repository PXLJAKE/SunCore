# SPDX-License-Identifier: Apache-2.0
"""Hot-water set-point lift behind a ``number`` entity (Wolf, Viessmann, Luxtronik ...)."""

from __future__ import annotations

import pytest

from suncore.core.decisions import SetpointAction, StepAction
from suncore.core.devices import DeviceConfig, DeviceKind
from suncore.core.signals import Quality
from suncore.core.site import EntityRef
from suncore.devices.drivers import (
    ActionNotSupportedError,
    NumberSetpointDriver,
    WriteRefusedError,
    create_driver,
)
from tests.devices.drivers.fakes import FakeHA, intent
from tests.safety.test_heatpump import lift_device

NUMBER = "number.dhw_target"
UP = SetpointAction(setpoint_c=55.0, base_c=50.0)


def number_device(**update: object) -> DeviceConfig:
    return lift_device().model_copy(
        update={"entities": {"water_heater": EntityRef(entity_id=NUMBER)}, **update}
    )


def make(state: str = "50.0", **attrs: object) -> tuple[NumberSetpointDriver, FakeHA]:
    ha = FakeHA()
    base = {"unit_of_measurement": "°C", "min": 40.0, "max": 60.0, "step": 1.0}
    ha.set(NUMBER, state, **{**base, **attrs})
    driver = create_driver(number_device(), write=ha.write, states=ha.lookup)
    assert isinstance(driver, NumberSetpointDriver)
    return driver, ha


async def test_lift_writes_number_set_value_and_release_restores() -> None:
    driver, ha = make()
    assert await driver.read_back() == SetpointAction(setpoint_c=50.0, base_c=50.0)
    state = driver.device_state()
    assert (state.on, state.mode, state.setpoint_c) == (True, "heat", 50.0)
    await driver.apply(intent(UP, "dhw"))
    assert ha.sent == [("number", "set_value", {"entity_id": NUMBER}, {"value": 55.0})]
    ha.set(NUMBER, "55.0", unit_of_measurement="°C", min=40.0, max=60.0, step=1.0)
    await driver.apply(intent(UP, "dhw"))
    assert len(ha.sent) == 1  # write only on change
    await driver.release(SetpointAction(setpoint_c=48.5, base_c=48.5))
    assert ha.sent[-1][3] == {"value": 48.5}  # the user's own value, even off the step grid


async def test_a_stale_reported_value_never_suppresses_the_way_back() -> None:
    """The integration still reports 50 minutes after 55 was written (safety review B1)."""
    driver, ha = make()
    await driver.apply(intent(UP, "dhw"))
    back = SetpointAction(setpoint_c=50.0, base_c=50.0)
    await driver.apply(intent(back, "dhw"))
    await driver.release(back)
    assert [c[3] for c in ha.sent] == [{"value": 55.0}, {"value": 50.0}, {"value": 50.0}]
    # a fresh driver (restart after a crash) knows nothing of the 55 and sends anyway
    fresh = create_driver(number_device(), write=ha.write, states=ha.lookup)
    await fresh.release(back)
    assert len(ha.sent) == 4


@pytest.mark.parametrize(
    "attrs", [{"min": None}, {"max": None}, {"max": 49.0}, {"min": 51.0}], ids=str
)
async def test_no_lift_without_a_range_that_holds_the_base(attrs: dict[str, object]) -> None:
    driver, ha = make(**attrs)
    with pytest.raises(WriteRefusedError):
        await driver.apply(intent(UP, "dhw"))
    assert ha.calls == []
    await driver.release(SetpointAction(setpoint_c=50.0, base_c=50.0))
    assert ha.sent[-1][3] == {"value": 50.0}  # giving back is always possible


async def test_lift_is_clamped_to_the_entity_and_snapped_toward_the_base() -> None:
    driver, ha = make(max=53.0)
    await driver.apply(intent(SetpointAction(setpoint_c=58.0, base_c=50.0), "dhw"))
    assert ha.sent[-1][3] == {"value": 53.0}
    driver, ha = make(step=2.0)
    await driver.apply(intent(UP, "dhw"))
    assert ha.sent[-1][3] == {"value": 54.0}


def test_step_falls_back_to_the_control() -> None:
    driver, _ = make(step=None)
    assert driver.effective_step_c() == 1.0  # lift_device: step_c 1
    driver, _ = make(step=0.5)
    assert driver.effective_step_c() == 0.5


@pytest.mark.parametrize(
    ("state", "unit"),
    [("50", None), ("50", "%"), ("122", "°F"), ("unavailable", "°C"), ("unknown", "°C")],
)
async def test_anything_but_a_celsius_number_is_never_written(state: str, unit: str | None) -> None:
    driver, ha = make(state, unit_of_measurement=unit)
    assert driver.device_state().quality is Quality.UNAVAILABLE
    assert await driver.read_back() is None
    with pytest.raises(WriteRefusedError):
        await driver.apply(intent(UP, "dhw"))
    with pytest.raises(WriteRefusedError):
        await driver.release(SetpointAction(setpoint_c=50.0, base_c=50.0))
    assert ha.calls == []


async def test_only_setpoints_and_only_heat_pumps() -> None:
    driver, ha = make()
    with pytest.raises(ActionNotSupportedError):
        await driver.apply(intent(StepAction(step=1), "dhw"))
    await driver.release(None)
    assert ha.calls == []
    with pytest.raises(ValueError, match="heat_pump"):
        create_driver(number_device(kind=DeviceKind.CLIMATE), write=ha.write, states=ha.lookup)

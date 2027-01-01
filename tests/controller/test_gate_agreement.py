# SPDX-License-Identifier: Apache-2.0
"""The controller asks for as much surplus as the gate demands for the same step up."""

from __future__ import annotations

import pytest

from suncore.controller.allocation import Allocator
from suncore.controller.hysteresis import DeviceMachine
from suncore.controller.levels import ConfigQuantiser, build_levels
from suncore.core.control import ControlSettings, DeviceState, PowerEstimate
from suncore.core.decisions import StepAction
from suncore.safety.invariants import InvariantContext, power_delta_w
from suncore.safety.runtime import DeviceRuntime
from tests.safety.helpers import T0, flows, steps_device, surplus

SETTINGS = ControlSettings()


@pytest.mark.parametrize(
    ("estimate", "need_w"),
    [
        (None, 2000.0),
        (PowerEstimate(value_w=0.0, uncertainty_w=10.0), 3000.0),  # thermostat open
        (PowerEstimate(value_w=1000.0, uncertainty_w=30.0), 2030.0),
        (PowerEstimate(value_w=2500.0, uncertainty_w=60.0), 2000.0),
    ],
)
def test_a_step_up_needs_the_same_on_both_sides(
    estimate: PowerEstimate | None, need_w: float
) -> None:
    device = steps_device()
    state = DeviceState(on=True, step=1)
    machine = DeviceMachine(device=device, settings=SETTINGS)
    machine.table = build_levels(device, state, SETTINGS, ConfigQuantiser({device.id: device}))
    assert machine.table is not None
    lower = Allocator._gate_lower_w(machine, estimate, state)
    context = InvariantContext(
        action=StepAction(step=2),
        device=device,
        state=state,
        runtime=DeviceRuntime(device_id=device.id),
        now=T0,
        settings=SETTINGS,
        flows=flows(),
        surplus=surplus(9000.0),
        estimate=estimate,
    )
    assert machine.table.level(2).power_w - lower == need_w
    assert power_delta_w(context) == need_w

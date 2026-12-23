# SPDX-License-Identifier: Apache-2.0
"""Rules every built-in heat-pump template keeps, whatever the manufacturer."""

from __future__ import annotations

from pathlib import Path

import pytest

from suncore.core.devices import DeviceKind, SetpointControl, SgContacts, SgReadyControl
from suncore.core.sgready import contact_path
from suncore.templates import DeviceTemplate, load_templates

CATALOG = load_templates(Path(__file__).resolve().parents[2] / "templates")
TEMPLATES = {
    t.id: t
    for t in CATALOG.templates.values()
    if isinstance(t, DeviceTemplate) and t.device_kind is DeviceKind.HEAT_PUMP
}
SG = sorted(i for i, t in TEMPLATES.items() if isinstance(t.defaults.control, SgReadyControl))
LIFT = sorted(i for i, t in TEMPLATES.items() if isinstance(t.defaults.control, SetpointControl))
BLOCK = SgContacts(a=True, b=False)
"""Contact A alone is the utility lock in every source the templates cite."""


def test_all_heat_pump_templates_are_covered() -> None:
    assert set(SG) | set(LIFT) == set(TEMPLATES)
    assert {"wolf.sg_ready", "wolf.dhw_setpoint"} <= set(TEMPLATES)


@pytest.mark.parametrize("template_id", SG)
def test_sg_ready_never_names_or_passes_the_utility_lock(template_id: str) -> None:
    control = TEMPLATES[template_id].defaults.control
    assert isinstance(control, SgReadyControl)
    assert not control.allow_forced  # state 4 is the user's opt-in
    if control.forced is not None:
        control = control.model_copy(update={"allow_forced": True})
    assert BLOCK not in control.steps
    for start in control.steps:
        for target in control.steps:
            path = contact_path(control, start, target)
            assert path is not None
            assert BLOCK not in path


def test_luxtronik_normal_operation_needs_contact_b() -> None:
    """Both contacts open is *lowered* operation there, not normal operation."""
    control = TEMPLATES["alpha_innotec.sg_ready"].defaults.control
    assert isinstance(control, SgReadyControl)
    assert control.normal == SgContacts(a=False, b=True)
    assert control.intensified == SgContacts(a=True, b=True)


@pytest.mark.parametrize("template_id", LIFT)
def test_lifts_stay_small_and_bounded(template_id: str) -> None:
    template = TEMPLATES[template_id]
    control = template.defaults.control
    assert isinstance(control, SetpointControl)
    assert control.shift_max_c <= 5
    assert template.defaults.comfort is not None
    assert template.defaults.comfort.max_c <= 55
    matcher = template.roles[control.role].matcher
    if matcher.domain == "number":
        assert matcher.units == ["°C"]

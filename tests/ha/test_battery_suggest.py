# SPDX-License-Identifier: Apache-2.0
"""Suggested battery adapters (ADR-0024): any integration, also a second one, never a guess."""

from __future__ import annotations

from pathlib import Path

import pytest

from suncore.core.detection import BatteryAdapterSuggestion
from suncore.core.entities import EntityMeta
from suncore.ha.battery_suggest import suggest_battery_adapters
from suncore.templates import load_templates

TEMPLATES = load_templates(Path(__file__).resolve().parents[2] / "templates").batteries()


def entity(entity_id: str, platform: str, device: str = "d1", **kw: str) -> EntityMeta:
    return EntityMeta.of(entity_id, platform=platform, device_id=device, **kw)  # type: ignore[arg-type]


def kostal(name: str = "plenticore", device: str = "d1") -> list[EntityMeta]:
    p = "kostal_modbus_control"
    return [
        entity(f"switch.{name}_charge_start", p, device),
        entity(f"switch.{name}_discharge_start", p, device),
        entity(f"switch.{name}_block_charge", p, device),
        entity(f"switch.{name}_block_discharge", p, device),
        entity(f"number.{name}_set_charge_rate", p, device, unit="W", device_class="power"),
        entity(f"number.{name}_set_discharge_rate", p, device, unit="W", device_class="power"),
        entity(f"number.{name}_battery_maximum_soc_limit", p, device, unit="%"),
        entity(f"number.{name}_battery_minimum_soc_limit", p, device, unit="%"),
    ]


def suggest(metas: list[EntityMeta]) -> tuple[BatteryAdapterSuggestion, ...]:
    return suggest_battery_adapters(TEMPLATES, metas)


def test_the_kostal_control_integration_next_to_another_one() -> None:
    core = entity("number.scb_battery_min_soc", "kostal_plenticore", "d2", unit="%")
    best, *others = suggest([core, *kostal()])
    assert best.template_id == "kostal.plenticore_battery_control"
    assert best.grid_charge
    assert best.entities == {
        "charge_start_switch": "switch.plenticore_charge_start",
        "charge_rate_number": "number.plenticore_set_charge_rate",
        "max_soc_number": "number.plenticore_battery_maximum_soc_limit",
        "block_discharge_switch": "switch.plenticore_block_discharge",
        "discharge_start_switch": "switch.plenticore_discharge_start",
        "block_charge_switch": "switch.plenticore_block_charge",
    }
    assert "generic.battery" not in [o.template_id for o in others]


def test_two_inverters_are_the_users_choice() -> None:
    found = suggest([*kostal("a", "d1"), *kostal("b", "d2")])
    assert "kostal.plenticore_battery_control" not in [s.template_id for s in found]


def test_another_manufacturer_by_the_names_of_one_device() -> None:
    p = "acme_ess"
    found = suggest(
        [
            entity("number.acme_battery_max_charge_power", p, unit="W"),
            entity("number.acme_battery_max_discharge_power", p, unit="W"),
            entity("number.acme_battery_forced_charge_power", p, unit="W"),
            entity("switch.acme_battery_forced_charge", p),
            entity("number.acme_battery_min_soc", p, unit="%"),
            entity("number.acme_battery_max_soc", p, unit="%"),
            entity("switch.kitchen_light", "hue", "d9"),
        ]
    )
    assert [s.template_id for s in found] == ["generic.battery"]
    assert found[0].entities == {
        "min_soc_number": "number.acme_battery_min_soc",
        "max_soc_number": "number.acme_battery_max_soc",
        "max_charge_number": "number.acme_battery_max_charge_power",
        "max_discharge_number": "number.acme_battery_max_discharge_power",
        "grid_charge_number": "number.acme_battery_forced_charge_power",
        "force_charge_switch": "switch.acme_battery_forced_charge",
    }


@pytest.mark.parametrize(
    "metas",
    [
        [],
        [entity("switch.pump", "shelly"), entity("number.boiler_limit", "shelly", unit="W")],
        [entity("number.acme_battery_max_charge_power", "acme", unit="W")],
    ],
)
def test_nothing_fitting_means_no_suggestion(metas: list[EntityMeta]) -> None:
    assert suggest(metas) == ()


def number(entity_id: str, platform: str, **kw: str) -> EntityMeta:
    """A control as nearly every integration creates it: in the ``config`` category."""
    return entity(entity_id, platform, entity_category="config", **kw)


@pytest.mark.parametrize(
    ("meta", "template_id", "grid_charge"),
    [
        (
            number(
                "number.battery_maximum_discharging_power",
                "huawei_solar",
                translation_key="storage_maximum_discharging_power",
                unit="W",
            ),
            "huawei.solar_battery",
            False,
        ),
        (
            number(
                "number.sigen_plant_ess_discharge_cut_off_state_of_charge",
                "sigen",
                unit="%",
            ),
            "sigenergy.battery",
            False,
        ),
        (
            number("switch.goodwe_fast_charging", "goodwe", translation_key="fast_charging"),
            "goodwe.fast_charging",
            True,
        ),
    ],
)
def test_controls_in_the_config_category_are_suggested(
    meta: EntityMeta, template_id: str, grid_charge: bool
) -> None:
    (found,) = suggest([meta])
    assert (found.template_id, found.grid_charge) == (template_id, grid_charge)
    assert list(found.entities.values()) == [meta.entity_id]


@pytest.mark.parametrize("flags", [{"disabled": True}, {"hidden": True}])
def test_a_disabled_or_hidden_control_is_not_suggested(flags: dict[str, bool]) -> None:
    meta = EntityMeta.of(
        "number.solax_selfuse_discharge_min_soc", platform="solax_modbus", unit="%", **flags
    )
    assert suggest([meta]) == ()


def test_a_diagnostic_entity_is_not_suggested() -> None:
    meta = entity(
        "number.solax_selfuse_discharge_min_soc",
        "solax_modbus",
        unit="%",
        entity_category="diagnostic",
    )
    assert suggest([meta]) == ()

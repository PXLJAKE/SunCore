# SPDX-License-Identifier: Apache-2.0
"""System templates: recognising PV systems and adding to the Energy dashboard suggestions."""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from suncore.core.detection import EnergySuggestions
from suncore.core.entities import EntityMeta
from suncore.ha.detect import detect_site_role
from suncore.ha.energy_import import suggest_from_prefs
from suncore.ha.systems import MAX_PV, add_system_suggestions, detect_systems
from suncore.templates import load_templates
from suncore.templates.models import SystemTemplate

SYSTEMS = load_templates(Path(__file__).resolve().parents[2] / "templates").systems()
EMPTY = EnergySuggestions(configured=False)


def sensor(
    entity_id: str, platform: str, key: str | None = None, *, cls: str = "power", **kw: object
) -> EntityMeta:
    unit = {"power": "W", "battery": "%", "energy": "kWh"}[cls]
    return EntityMeta.of(  # type: ignore[arg-type]
        entity_id, platform=platform, translation_key=key, device_class=cls, unit=unit, **kw
    )


HUAWEI = [
    sensor("sensor.hw_grid", "huawei_solar", "power_meter_active_power"),
    sensor("sensor.hw_pv", "huawei_solar", "input_power"),
    sensor("sensor.hw_bat", "huawei_solar", "storage_charge_discharge_power"),
    sensor("sensor.hw_soc", "huawei_solar", "storage_state_of_capacity", cls="battery"),
]
KOSTAL_REST = [
    sensor("sensor.scb_grid", "kostal_plenticore", "grid_power"),
    sensor("sensor.scb_pv", "kostal_plenticore", "solar_power"),
    sensor("sensor.scb_home", "kostal_plenticore", "home_power"),
    sensor("sensor.scb_bat", "kostal_plenticore", "battery_power"),
    sensor("sensor.scb_soc", "kostal_plenticore", "battery_soc", cls="battery"),
]
SUNSPEC = [
    sensor("sensor.kostal_g3_meter_three_phase_wye_watts", "sunspec2"),
    sensor("sensor.kostal_g3_mppt_module_0_dc_power", "sunspec2"),
    sensor("sensor.kostal_g3_mppt_module_1_dc_power", "sunspec2"),
    sensor("sensor.kostal_g3_battery_base_total_power", "sunspec2"),
    sensor("sensor.kostal_g3_battery_base_state_of_charge", "sunspec2", cls="battery"),
]


def run(
    metas: list[EntityMeta], base: EnergySuggestions = EMPTY, dead: frozenset[str] = frozenset()
) -> EnergySuggestions:
    return add_system_suggestions(base, SYSTEMS, metas, lambda e: e not in dead)


def paths(result: EnergySuggestions) -> dict[str, object]:
    return {s.path: s.value for s in result.suggestions}


def notes(result: EnergySuggestions) -> list[tuple[str, object]]:
    return [(n.key, n.args.get("system")) for n in result.notes]


def test_unknown_installation_changes_nothing() -> None:
    assert run([sensor("sensor.x", "acme", "grid_power")]) is EMPTY


def test_without_dashboard_everything_comes_from_the_integration() -> None:
    result = run(HUAWEI)
    assert paths(result) == {
        "grid.power": {"entity_id": "sensor.hw_grid", "invert_sign": True},
        "pv.0.name": "Huawei",
        "pv.0.power": {"entity_id": "sensor.hw_pv", "invert_sign": False},
        "battery.power": {"entity_id": "sensor.hw_bat", "invert_sign": False},
        "battery.soc": {"entity_id": "sensor.hw_soc", "invert_sign": False},
    }
    assert result.configured is False
    assert result.systems == ("Huawei",)
    keys = {s.path: s.reason.key for s in result.suggestions}
    assert keys["grid.power"] == "wizard.system.reason.inverted"
    assert keys["pv.0.power"] == "wizard.system.reason.sensor"


def test_same_inverter_through_two_integrations_is_never_mixed() -> None:
    dead = frozenset(m.entity_id for m in KOSTAL_REST)
    result = run([*KOSTAL_REST, *SUNSPEC], dead=dead)
    used = {v["entity_id"] for v in paths(result).values() if isinstance(v, dict)}
    assert used == {m.entity_id for m in SUNSPEC}  # the one with live values wins
    assert ("wizard.system.note.other_system", "KOSTAL") not in notes(result)  # same brand
    other = run([*HUAWEI, *SUNSPEC])
    assert len(other.systems) == 1
    assert [k for k, _ in notes(other)] == ["wizard.system.note.other_system"]


def test_a_complete_dashboard_stays_as_it_is() -> None:
    """Both integrations read one inverter, the dashboard uses the second one: no change."""
    prefs = {
        "energy_sources": [
            {"type": "grid", "stat_rate": SUNSPEC[0].entity_id},
            {"type": "solar", "stat_rate": SUNSPEC[1].entity_id},
            {"type": "solar", "stat_rate": SUNSPEC[2].entity_id},
            {
                "type": "battery",
                "stat_rate": SUNSPEC[3].entity_id,
                "stat_soc": SUNSPEC[4].entity_id,
            },
        ]
    }
    base = suggest_from_prefs(prefs)
    result = run([*KOSTAL_REST, *SUNSPEC], base)
    assert result == base


def test_dashboard_with_power_is_completed_only_from_its_own_integration() -> None:
    prefs = {"energy_sources": [{"type": "grid", "stat_rate": "sensor.hw_grid"}]}
    base = suggest_from_prefs(prefs)
    result = run([*HUAWEI, *SUNSPEC], base)
    assert result.systems == ("Huawei",)
    assert paths(result)["grid.power"] == {"entity_id": "sensor.hw_grid", "invert_sign": False}
    assert paths(result)["battery.soc"] == {"entity_id": "sensor.hw_soc", "invert_sign": False}
    assert base.site == {"grid": {"power": {"entity_id": "sensor.hw_grid", "invert_sign": False}}}
    foreign = run(SUNSPEC, base)
    assert foreign.suggestions == base.suggestions


def test_dashboard_with_counters_only_gets_the_power_sensors() -> None:
    prefs = {"energy_sources": [{"type": "grid", "stat_energy_from": "sensor.meter_kwh"}]}
    result = run(HUAWEI, suggest_from_prefs(prefs))
    assert {"grid.energy_import", "grid.power", "pv.0.power", "battery.power"} <= set(paths(result))


def test_two_grid_meters_are_a_question_not_a_guess() -> None:
    second = sensor("sensor.hw_grid_2", "huawei_solar", "power_meter_active_power")
    result = run([*HUAWEI, second])
    assert "grid.power" not in paths(result)
    assert ("wizard.system.note.ambiguous", "Huawei") in notes(result)
    # an unavailable leftover does not count
    alive = run([*HUAWEI, second], dead=frozenset({"sensor.hw_grid_2"}))
    assert paths(alive)["grid.power"] == {"entity_id": "sensor.hw_grid", "invert_sign": True}


def test_several_inverters_become_arrays_with_unique_names() -> None:
    twins = [
        sensor(f"sensor.pv_{i}", "huawei_solar", "input_power", name="Input power")
        for i in range(2)
    ]
    found = paths(run(twins))
    assert (found["pv.0.name"], found["pv.1.name"]) == ("Input power", "Input power #2")
    many = [sensor(f"sensor.p{i}", "huawei_solar", "input_power") for i in range(MAX_PV + 1)]
    result = run(many)
    assert result.suggestions == ()
    assert notes(result) == [("wizard.system.note.ambiguous", "Huawei")]


def test_pv_that_includes_the_battery_is_not_offered() -> None:
    metas = [
        sensor("sensor.solaredge_i1_dc_power", "solaredge_modbus_multi"),
        sensor("sensor.solaredge_i1_m1_ac_power", "solaredge_modbus_multi"),
    ]
    assert "pv.0.power" in paths(run(metas))
    metas.append(sensor("sensor.solaredge_i1_b1_dc_power", "solaredge_modbus_multi"))
    result = run(metas)
    assert "pv.0.power" not in paths(result)
    assert ("wizard.system.note.pv_with_battery", "SolarEdge") in notes(result)


def test_battery_without_a_signed_power_sensor_is_explained() -> None:
    metas = [
        sensor("sensor.fr_pv", "fronius", "power_photovoltaics"),
        sensor("sensor.fr_soc", "fronius", "state_of_charge", cls="battery"),
    ]
    result = run(metas)
    assert "battery.soc" not in paths(result)
    assert ("wizard.system.note.battery_power_missing", "Fronius") in notes(result)


def test_unconfirmed_sign_asks_the_user() -> None:
    result = run([sensor("sensor.deye_grid", "solarman", "grid_power")])
    assert result.suggestions[0].reason.key == "wizard.system.reason.check_sign"


def test_hidden_and_disabled_entities_are_ignored_diagnostic_ones_are_not() -> None:
    metas = [
        sensor("sensor.goodwe_battery_power", "goodwe", entity_category="diagnostic"),
        sensor("sensor.goodwe_battery_state_of_charge", "goodwe", cls="battery"),
        sensor("sensor.goodwe_active_power", "goodwe", hidden=True),
        sensor("sensor.goodwe_pv_power", "goodwe", disabled=True),
    ]
    (system,) = detect_systems(SYSTEMS, metas, lambda _: True)
    assert system.groups == {"battery"}


def test_picker_ranks_the_known_sensor_first_and_knows_its_sign() -> None:
    metas = [
        sensor("sensor.a_grid_meter", "template", name="Grid power"),
        sensor("sensor.goodwe_battery_power", "goodwe", entity_category="diagnostic"),
        *HUAWEI,
    ]
    grid = detect_site_role("grid_power", metas, systems=SYSTEMS)
    assert (grid[0].meta.entity_id, grid[0].suggested_invert) == ("sensor.hw_grid", True)
    assert "system" in grid[0].criteria
    assert grid[1].suggested_invert is None
    battery = {
        m.meta.entity_id: m for m in detect_site_role("battery_power", metas, systems=SYSTEMS)
    }
    assert battery["sensor.goodwe_battery_power"].suggested_invert is True
    plain = detect_site_role("battery_power", metas)
    assert "sensor.goodwe_battery_power" not in {m.meta.entity_id for m in plain}


def _doc(**role: object) -> dict[str, object]:
    matcher = {
        "domain": "sensor",
        "platforms": ["acme"],
        "device_class": "power",
        "translation_key": "p",
    }
    return {
        "id": "acme.system",
        "kind": "system",
        "schema_version": 1,
        "name": "template.acme.system.name",
        "brand": "Acme",
        "source": [{"title": "t", "url": "https://example.org", "date": "2026-12-23"}],
        "tested_with": [],
        "capabilities": [],
        "unverified": ["everything"],
        "roles": {"grid_power": {"matcher": matcher, **role}},
    }


def test_system_template_rules() -> None:
    assert SystemTemplate.model_validate(_doc()).roles["grid_power"].invert_sign is False
    base = _doc()
    matcher = base["roles"]["grid_power"]["matcher"]  # type: ignore[index]
    bad: list[tuple[dict[str, object], str]] = [
        ({**base, "id": "acme", "name": "template.acme.name"}, "<vendor>"),
        ({**base, "roles": {}}, "at least one role"),
        ({**base, "capabilities": ["on_off"]}, "only reads"),
        ({**base, "roles": {"grid_import_power": {"matcher": matcher}}}, "belong together"),
        ({**base, "roles": {"battery_soc": {"matcher": matcher}}}, "device_class: battery"),
        ({**base, "roles": {"pv_power": {"matcher": matcher, "invert_sign": True}}}, "no sign"),
        (_doc(only_without_battery=True), "belongs to `pv_power`"),
        (_doc(matcher={**matcher, "platforms": None}), "`platforms` is required"),
        (_doc(matcher={**matcher, "translation_key": None}), "entity id pattern"),
        (
            {
                **_doc(sign_verified=False),
                "unverified": [],
                "tested_with": [{"integration": "a", "version": "1"}],
            },
            "unconfirmed sign",
        ),
    ]
    for doc, message in bad:
        with pytest.raises(ValidationError, match=message):
            SystemTemplate.model_validate(doc)

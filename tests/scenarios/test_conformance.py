# SPDX-License-Identifier: Apache-2.0
"""Template conformance: every built-in template resolves against the fake HA metadata.

For each template under ``templates/`` a scenario file ``tests/scenarios/<kind>/<id>.yaml``
states what the demo installation must resolve to. The test loads the real template and
the fake connection's registry and states (``FakeHAConnection.entity_metas``), then checks:

* every required role has candidates, and exactly one *top-ranked* candidate unless the
  scenario says the tie is intended (``tied``; a required role then names the user's choice in
  ``pick``) or the role has no candidate (``none``);
* the criteria that matched (the "reason" shown in the wizard) are the expected ones;
* ``same_device_as`` roles are resolved against the device of the chosen base entity;
* units of matched entities parse (power/energy) and equal the expected unit;
* kind specific facts: a device can be instantiated from the template defaults and the
  resolved mapping, the tariff price unit equals the currency of the HA configuration, the
  forecast attribute carries the declared fields in the declared unit and resolution, the
  region currency is consistent with the HA configuration;
* tariffs with a price curve run the real adapter (``suncore.tariff``) on the curve: from the
  simulator (Tibber: the fake answers ``tibber.get_prices``) or from a documented-shape fixture
  (``tests/fixtures/tariff``) for integrations the simulator does not model. A scenario may
  list ``extra_entities`` - the registry metadata of fixture entities - and states what the
  adapter must return under ``expect``.
"""

from __future__ import annotations

import asyncio
import itertools
import re
from collections.abc import AsyncIterator, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest
import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from suncore.core.balance import compute_flows
from suncore.core.battery import (
    BATTERY_ACTION_FIELDS,
    BatteryModel,
    BatterySettings,
    ModbusByteOrder,
    ModbusLink,
)
from suncore.core.config import InverterConfig, InverterModbusLink
from suncore.core.detection import EnergySuggestions
from suncore.core.devices import DeviceConfig, control_roles
from suncore.core.entities import EntityMeta
from suncore.core.series import TimeRange, floor_to_step
from suncore.core.signals import Quality, Sample
from suncore.core.site import EntityRef, SiteConfig
from suncore.core.units import Dimension, parse_unit
from suncore.devices.battery import create_battery_driver
from suncore.devices.inverter import create_inverter_driver
from suncore.ha.connection import EntityState
from suncore.ha.systems import add_system_suggestions
from suncore.sim.fake_ha import FakeHAConnection
from suncore.sim.scenario import load_scenario
from suncore.tariff import EntityReading, SourceBinding, TemplatePriceSource
from suncore.tariff.units import normalise_price_unit
from suncore.templates import (
    BatteryTemplate,
    DeviceTemplate,
    ForecastTemplate,
    InverterTemplate,
    RegionTemplate,
    SystemTemplate,
    TariffTemplate,
    Template,
    load_templates,
    matched_criteria,
    rank_entities,
)
from suncore.templates.models import AttributeSeries, EnergyDashboardSeries

pytestmark = pytest.mark.simulator

ROOT = Path(__file__).resolve().parents[2]
SCENARIOS = Path(__file__).resolve().parent
CATALOG = load_templates(ROOT / "templates")


class RoleExpectation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    entity: str | None = None
    tied: list[str] = Field(default_factory=list)
    pick: str | None = None
    """A required role may be tied if the user has to choose; ``pick`` is that choice."""
    none: bool = False
    unit: str | None = None
    criteria: list[str] | None = None


class ExtraEntity(BaseModel):
    """Registry metadata of an entity of a documented-shape fixture (not in the demo house)."""

    model_config = ConfigDict(extra="forbid")

    entity_id: str
    platform: str | None = None
    unit: str | None = None
    translation_key: str | None = None
    device_class: str | None = None
    device_id: str | None = None
    """Registry device (``same_device_as`` roles of a fixture device, e.g. a wallbox)."""
    state: str = "0"
    """State when the fixture has no entity of this id (action fixtures carry none)."""


class SegmentExpectation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    step_min: int
    points: int


class SeriesExpectation(BaseModel):
    """What the adapter returns for the curve."""

    model_config = ConfigDict(extra="forbid")

    segments: list[SegmentExpectation] | None = None
    min_points: int | None = None
    first_price: float | None = None
    """First known price, currency/kWh (after the MWh conversion)."""
    includes: str | None = None
    matches_state: bool = False
    """The first price equals the state of the price role's entity (the sim's Tibber)."""


class SuggestionExpectation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    entity: str
    invert: bool


class ScenarioFile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    template: str
    sim_scenario: str
    fixture: str | None = None
    """Documented-shape fixture under ``tests/fixtures/tariff`` (entities and/or response)."""
    user_input: dict[str, Any] = Field(default_factory=dict)
    extra_entities: list[ExtraEntity] = Field(default_factory=list)
    roles: dict[str, RoleExpectation]
    expect: SeriesExpectation | None = None
    capabilities: list[str] | None = None
    """Battery and inverter templates: what the adapter built from the resolved mapping can
    execute."""
    suggestions: dict[str, SuggestionExpectation] = Field(default_factory=dict)
    """System templates: every entity reference the wizard suggests, by SiteConfig path."""
    house_w: float | None = None
    """System templates: house consumption the balance yields with the suggested signs."""


def _scenario_files() -> dict[str, Path]:
    return {p.stem: p for p in sorted(SCENARIOS.glob("*/*.yaml"))}


FILES = _scenario_files()


def _load(path: Path) -> ScenarioFile:
    return ScenarioFile.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))


def test_every_builtin_template_has_a_scenario_and_vice_versa() -> None:
    assert set(CATALOG.templates) == set(FILES)
    for template_id, path in FILES.items():
        template = CATALOG.templates[template_id]
        assert path.parent.name == template.kind, f"{path} is in the wrong kind directory"
        assert _load(path).template == template_id


@pytest.fixture
async def fake() -> AsyncIterator[FakeHAConnection]:
    never = asyncio.Event()

    async def sleep(_: float) -> None:
        await never.wait()

    conn = FakeHAConnection(
        load_scenario("summer_day"),
        clock=lambda: datetime(2026, 6, 21, tzinfo=UTC),
        sleep=sleep,
        start_offset_s=13 * 3600,  # 13:00 local: AC and pool pump run, sun is up
    )
    await conn.connect()
    yield conn
    await conn.close()


def _resolve(
    template: Template, metas: list[EntityMeta], picks: Mapping[str, str] | None = None
) -> dict[str, list[tuple[EntityMeta, int]]]:
    """Rank candidates per role; roles with ``same_device_as`` follow their base role.

    A base role the scenario resolves by a user ``pick`` (tied candidates) hands the registry
    device of the picked entity to the roles that follow it; otherwise the first ranked one.
    """
    by_id = {m.entity_id: m for m in metas}
    roles = getattr(template, "roles", {})
    ranked: dict[str, list[tuple[EntityMeta, int]]] = {}
    for name, spec in roles.items():
        if spec.same_device_as is None:
            ranked[name] = rank_entities(spec.matcher, metas)
    for name, spec in roles.items():
        if spec.same_device_as is not None:
            base = ranked[spec.same_device_as]
            assert len(base) >= 1, f"base role {spec.same_device_as} of {name} has no candidate"
            picked = (picks or {}).get(spec.same_device_as)
            anchor = by_id[picked] if picked is not None else base[0][0]
            ranked[name] = rank_entities(spec.matcher, metas, same_device_id=anchor.device_id)
    return ranked


def _top(ranked: list[tuple[EntityMeta, int]]) -> list[EntityMeta]:
    if not ranked:
        return []
    best = ranked[0][1]
    return [m for m, s in ranked if s == best]


def _check_tied(
    name: str,
    expected: RoleExpectation,
    top: list[EntityMeta],
    *,
    required: bool,
    resolved: dict[str, EntityMeta],
    by_id: Mapping[str, EntityMeta],
) -> None:
    assert {m.entity_id for m in top} == set(expected.tied), name
    if required:  # the user has to choose between the tied candidates
        assert expected.pick in expected.tied, f"{name}: a required role needs a pick"
    if expected.pick is not None:  # an optional role may be chosen too
        assert expected.pick in expected.tied, f"{name}: the pick must be a tied candidate"
        resolved[name] = by_id[expected.pick]


@pytest.mark.parametrize("template_id", sorted(FILES))
async def test_template_conforms(template_id: str, fake: FakeHAConnection) -> None:  # noqa: PLR0912 - one branch per kind
    scenario = _load(FILES[template_id])
    template = CATALOG.templates[template_id]
    if isinstance(template, SystemTemplate):
        _check_system(template, scenario)
        return
    fixture = _fixture(scenario)
    metas = [*fake.entity_metas(), *_extra_metas(scenario)]
    by_id = {m.entity_id: m for m in metas}
    states = {s.entity_id: s for s in await fake.get_states()}
    states.update(_extra_states(scenario, fixture))
    ranked = _resolve(
        template, metas, {r: e.pick for r, e in scenario.roles.items() if e.pick is not None}
    )

    assert set(scenario.roles) == set(getattr(template, "roles", {})), "scenario must cover roles"
    resolved: dict[str, EntityMeta] = {}
    for name, expected in scenario.roles.items():
        spec = template.roles[name]  # type: ignore[union-attr]
        top = _top(ranked[name])
        if expected.none:
            assert not ranked[name], f"{name}: expected no candidate, got {ranked[name]}"
            assert not spec.required, f"{name}: a required role cannot be unresolved"
            continue
        if expected.tied:
            _check_tied(name, expected, top, required=spec.required, resolved=resolved, by_id=by_id)
        else:
            assert [m.entity_id for m in top] == [expected.entity], f"{name}: {ranked[name]}"
            resolved[name] = top[0]
            if expected.criteria is not None:
                same = by_id[expected.entity].device_id if spec.same_device_as else None  # type: ignore[index]
                hits = matched_criteria(spec.matcher, top[0], same_device_id=same)
                assert hits is not None
                assert set(hits) == set(expected.criteria), name
        if expected.unit is not None:
            for meta in top:
                assert meta.unit == expected.unit, f"{name}: {meta.unit}"
                if meta.device_class in ("power", "energy"):
                    assert parse_unit(meta.unit) is not None

    if isinstance(template, DeviceTemplate):
        _check_device(template, scenario, resolved)
    elif isinstance(template, TariffTemplate):
        await _check_tariff(
            template, scenario, fake=fake, resolved=resolved, states=states, fixture=fixture
        )
    elif isinstance(template, ForecastTemplate):
        await _check_forecast(template, fake, resolved, states)
    elif isinstance(template, RegionTemplate):
        await _check_region(template, fake)
    elif isinstance(template, BatteryTemplate):
        await _check_battery(template, scenario, resolved, states)
    elif isinstance(template, InverterTemplate):
        await _check_inverter(template, scenario, resolved, states)


def _check_system(template: SystemTemplate, scenario: ScenarioFile) -> None:
    """The real suggestion code maps the fixture entities, the result is a valid site, and the
    power flows computed from it with the suggested signs give the expected house value."""
    metas = _extra_metas(scenario)
    result = add_system_suggestions(
        EnergySuggestions(configured=False), CATALOG.systems(), metas, lambda _: True
    )
    assert result.systems == (template.brand,)
    got = {
        s.path: (s.value["entity_id"], s.value["invert_sign"])
        for s in result.suggestions
        if isinstance(s.value, dict)
    }
    assert got == {p: (e.entity, e.invert) for p, e in scenario.suggestions.items()}
    site = SiteConfig.model_validate(result.site)
    now = datetime(2026, 6, 21, 12, tzinfo=UTC)
    samples = {
        e.entity_id: Sample(float(e.state), parse_unit(e.unit or ""), now, Quality.OK)
        for e in scenario.extra_entities
    }
    flows = compute_flows(site, samples)
    assert scenario.house_w is not None
    assert flows.house_w.value == pytest.approx(scenario.house_w, abs=1)


async def _check_inverter(
    template: InverterTemplate,
    scenario: ScenarioFile,
    resolved: Mapping[str, EntityMeta],
    states: Mapping[str, EntityState],
) -> None:
    """The real inverter adapter is built from the resolved mapping for every capability the
    scenario states; it reads the limit back from the fixture state and never writes."""
    assert scenario.capabilities is not None, "inverter scenarios state the capabilities"
    assert sorted(c.value for c in template.capabilities) == sorted(scenario.capabilities)

    async def no_write(*_: object, **__: object) -> object:
        msg = "conformance never writes"
        raise AssertionError(msg)

    for capability in scenario.capabilities:
        config = InverterConfig(
            adapter=template.driver,
            capability=capability,  # type: ignore[arg-type]
            limit_entity=EntityRef(entity_id=resolved["limit"].entity_id),
            nominal_ac_w=10_000.0,
            template_id=template.id,
            modbus=InverterModbusLink(slave=71) if template.driver == "kostal_modbus" else None,
        )
        driver = create_inverter_driver(
            template.adapter_spec(),
            config,
            write=no_write,
            states=states.get,  # type: ignore[arg-type]
        )
        assert driver.capability == capability
        assert await driver.read_back() is not None, capability
        low, high = driver.limit_range()
        assert low <= high


async def _check_battery(
    template: BatteryTemplate,
    scenario: ScenarioFile,
    resolved: Mapping[str, EntityMeta],
    states: Mapping[str, EntityState],
) -> None:
    """The real adapter is built from the resolved mapping; it reports the expected
    capabilities and live ranges, and its read-back works on the fixture states."""
    for name, spec in template.roles.items():
        if spec.required:
            assert name in resolved, f"required role {name} unresolved"
    settings = BatterySettings(
        adapter_template_id=template.id,
        entities={r: EntityRef(entity_id=m.entity_id) for r, m in resolved.items()},
        model=BatteryModel(capacity_wh=10_000, max_charge_w=5000, max_discharge_w=5000),
        modbus=ModbusLink(slave=71, byte_order=ModbusByteOrder.LITTLE)
        if template.driver == "kostal_modbus"
        else None,
    )

    async def no_write(*_: object, **__: object) -> object:
        msg = "conformance never writes"
        raise AssertionError(msg)

    driver = create_battery_driver(
        template.adapter_spec(),
        settings,
        write=no_write,
        states=states.get,  # type: ignore[arg-type]
    )
    assert scenario.capabilities is not None, "battery scenarios state the capabilities"
    assert sorted(c.value for c in driver.capabilities) == sorted(scenario.capabilities)
    assert await driver.read_back() is not None
    ranges = driver.ranges()
    for field in BATTERY_ACTION_FIELDS:
        capability = {
            "max_charge_w": "charge_limit",
            "max_discharge_w": "discharge_limit",
            "min_soc_pct": "min_soc",
            "grid_charge_w": "grid_charge",
            "max_soc_pct": "max_soc",
        }[field]
        assert (ranges.of(field) is not None) == (capability in scenario.capabilities), field


def _check_device(
    template: DeviceTemplate, scenario: ScenarioFile, resolved: Mapping[str, EntityMeta]
) -> None:
    for name, spec in template.roles.items():
        if spec.required:
            assert name in resolved, f"required role {name} unresolved"
    defaults = template.defaults
    power_model: dict[str, Any] = defaults.power_model.model_dump(exclude_none=True)
    power_model.pop("nominal_w", None)
    if "nominal_w" in scenario.user_input:
        power_model["nominal_w"] = scenario.user_input["nominal_w"]
    config = DeviceConfig.model_validate(
        {
            "id": re.sub(r"\W", "_", template.id),
            "template_id": template.id,
            "name": template.id,
            "kind": template.device_kind.value,
            "entities": {r: EntityRef(entity_id=m.entity_id) for r, m in resolved.items()},
            "power_model": power_model,
            "control": defaults.control.model_dump(exclude_none=True),
            "min_run_s": defaults.min_run_s,
            "min_pause_s": defaults.min_pause_s,
            "settle_s": defaults.settle_s,
            "comfort": scenario.user_input.get("comfort"),
            "ev": defaults.ev.model_dump(exclude_none=True) if defaults.ev is not None else None,
            "program": _program(defaults.program, scenario.user_input.get("program")),
        }
    )
    for role in control_roles(config.control):
        assert role in config.entities, role
    assert config.max_switches_per_hour is None  # None = safety default, not unlimited


def _program(defaults: BaseModel | None, user: object) -> dict[str, Any] | None:
    """A program template's defaults plus what the user confirms (``resume_confirmed``)."""
    if defaults is None:
        return None
    program: dict[str, Any] = defaults.model_dump(exclude_none=True)
    if isinstance(user, Mapping):
        program.update(user)
    return program


FIXTURES = ROOT / "tests" / "fixtures" / "tariff"


def _fixture(scenario: ScenarioFile) -> dict[str, Any]:
    if scenario.fixture is None:
        return {}
    data = yaml.safe_load((FIXTURES / f"{scenario.fixture}.yaml").read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


def _extra_metas(scenario: ScenarioFile) -> list[EntityMeta]:
    return [
        EntityMeta.of(
            e.entity_id,
            platform=e.platform,
            unit=e.unit,
            translation_key=e.translation_key,
            device_class=e.device_class,
            device_id=e.device_id,
        )
        for e in scenario.extra_entities
    ]


def _extra_states(scenario: ScenarioFile, fixture: Mapping[str, Any]) -> dict[str, EntityState]:
    from_fixture = {e["entity_id"]: e for e in fixture.get("entities", [])}
    states: dict[str, EntityState] = {}
    for extra in scenario.extra_entities:
        recorded = from_fixture.get(extra.entity_id)
        states[extra.entity_id] = EntityState(
            extra.entity_id,
            str(recorded["state"]) if recorded else extra.state,
            dict(recorded["attributes"]) if recorded else {},
        )
    return states


def _currency_of(unit: str) -> str:
    return normalise_price_unit(unit).split("/")[0]


async def _check_tariff(
    template: TariffTemplate,
    scenario: ScenarioFile,
    *,
    fake: FakeHAConnection,
    resolved: Mapping[str, EntityMeta],
    states: Mapping[str, EntityState],
    fixture: Mapping[str, Any],
) -> None:
    currency = scenario.user_input.get("currency") or (await fake.get_config())["currency"]
    price = resolved["price"]
    assert price.unit is not None
    # the entity unit may carry a currency symbol (EPEX Spot `€/kWh`) and the other energy scale
    # (Nord Pool sensors are per kWh, its action per MWh): the currency has to agree
    assert (
        _currency_of(price.unit)
        == template.price_unit.replace("{currency}", currency).split("/")[0]
    )
    assert float(states[price.entity_id].state) is not None  # the state is a number
    if template.price_series is None:
        return
    series = template.price_series
    assert series.fields.value_unit == template.price_unit  # one unit for the whole template
    if scenario.expect is not None:
        await _check_series(
            template,
            scenario,
            fake=fake,
            resolved=resolved,
            states=states,
            fixture=fixture,
            currency=currency,
        )


async def _check_series(
    template: TariffTemplate,
    scenario: ScenarioFile,
    *,
    fake: FakeHAConnection,
    resolved: Mapping[str, EntityMeta],
    states: Mapping[str, EntityState],
    fixture: Mapping[str, Any],
    currency: str,
) -> None:
    """Run the real adapter on the scenario's curve and compare with the expectation."""
    expect = scenario.expect
    assert expect is not None
    user = scenario.user_input
    now = datetime.fromisoformat(user["now"]) if "now" in user else fake.sim_time
    assert now is not None
    first = floor_to_step(
        datetime.fromisoformat(user["window_start"]) if "window_start" in user else now
    )
    window = TimeRange(
        start=first, end=first + timedelta(hours=float(user.get("window_hours", 48)))
    )
    readings = {
        entity_id: EntityReading(state.state, state.attributes)
        for entity_id, state in states.items()
    }

    async def action(
        domain: str, service: str, data: Mapping[str, Any], **_: float
    ) -> Mapping[str, Any]:
        if "response" in fixture:
            return fixture["response"]  # type: ignore[no-any-return]
        return await fake.call_action_response(domain, service, data)

    source = TemplatePriceSource(
        template,
        SourceBinding(
            tz=ZoneInfo(user.get("timezone", "Europe/Berlin")),
            entities={role: meta.entity_id for role, meta in resolved.items()},
            action_params=user.get("action_params", {}),
            series_key=user.get("series_key"),
            currency=currency,
        ),
        action=action,  # type: ignore[arg-type]
        attributes=readings.get,
        clock=lambda: now,
    )
    data = await source.fetch_segments(window, now)
    if expect.segments is not None:
        got = [(int(s.step.total_seconds() // 60), len(s)) for s in data.segments]
        assert got == [(e.step_min, e.points) for e in expect.segments]
    if expect.min_points is not None:
        assert sum(len(s) for s in data.segments) >= expect.min_points
    values = [v for s in data.segments for v in s.import_price.values if v is not None]
    assert values, "the adapter returned no price"
    if expect.first_price is not None:
        assert values[0] == pytest.approx(expect.first_price)
    if expect.matches_state:
        price = resolved["price"]
        # the state is the total price of the running slot, rounded to 3 decimals
        assert values[0] == pytest.approx(float(states[price.entity_id].state), abs=0.0006)
    if expect.includes is not None:
        assert {s.price_includes for s in data.segments} == {expect.includes}


def _energy_kwh(points: Sequence[float], unit_text: str, resolution_min: int) -> float:
    """Energy of equally spaced values: power = mean over the slot, energy = per slot."""
    unit = parse_unit(unit_text)
    assert unit is not None
    base = sum(points) * unit.factor  # W or Wh
    wh = base * resolution_min / 60 if unit.dimension is Dimension.POWER else base
    return wh / 1000


async def _check_forecast(
    template: ForecastTemplate,
    fake: FakeHAConnection,
    resolved: Mapping[str, EntityMeta],
    states: Mapping[str, EntityState],
) -> None:
    series = template.series
    fields = series.fields
    assert parse_unit(fields.value_unit) is not None
    if isinstance(series, EnergyDashboardSeries):
        entries = await fake.energy_solar_forecast()
        assert entries
        hours = entries["sim_entry_forecast_solar"]
        stamps = sorted(datetime.fromisoformat(k) for k in hours)
        assert all(s.utcoffset() is not None for s in stamps)
        assert all(v >= 0 for v in hours.values())
        # The integration drops only a zero at 00:00:00: spacing is a multiple of the period.
        assert {
            (b - a).total_seconds() / 60 % template.resolution_min
            for a, b in itertools.pairwise(stamps)
        } == {0.0}
        return
    assert isinstance(series, AttributeSeries)
    resolved_roles = [r for r in series.roles if r in resolved]
    assert resolved_roles, "a forecast scenario resolves at least one series role"
    for role in resolved_roles:
        entity = states[resolved[role].entity_id]
        attribute = entity.attributes[series.attribute]
        if series.shape == "mapping":
            assert isinstance(attribute, dict)
            assert attribute, role
            stamps = [datetime.fromisoformat(k) for k in attribute]
            values = list(attribute.values())
            assert all(isinstance(v, int | float) and v >= 0 for v in values)
        else:
            assert isinstance(attribute, list)
            assert attribute, role
            required = {fields.timestamp_field, fields.value_field}
            required |= {f for f in (fields.p10_field, fields.p90_field) if f is not None}
            assert all(required <= set(p) for p in attribute)
            stamps = [datetime.fromisoformat(p[fields.timestamp_field]) for p in attribute]
            values = [p[fields.value_field] for p in attribute]
            if fields.p10_field is not None and fields.p90_field is not None:
                # A band may be null (Helios before it has learned); a given one brackets P50.
                banded = [p for p in attribute if p[fields.p10_field] is not None]
                assert banded, role
                assert all(
                    p[fields.p10_field] <= p[fields.value_field] <= p[fields.p90_field]
                    for p in banded
                )
        assert all(s.utcoffset() is not None for s in stamps)  # offsets, never naive times
        assert stamps == sorted(stamps)
        deltas = {(b - a).total_seconds() / 60 for a, b in itertools.pairwise(stamps)}
        assert deltas == {template.resolution_min}
        state_unit = parse_unit(entity.attributes["unit_of_measurement"])
        assert state_unit is not None
        if state_unit.dimension is not Dimension.ENERGY:
            continue  # a power sensor (Helios "Power now") states the current value, not a sum
        # The day sensor's state is the sum of its series (kWh).
        expected = _energy_kwh(values, fields.value_unit, template.resolution_min)
        assert float(entity.state) * state_unit.factor / 1000 == pytest.approx(expected, abs=0.05)


async def _check_region(template: RegionTemplate, fake: FakeHAConnection) -> None:
    config = await fake.get_config()
    assert re.fullmatch(r"[A-Z]{3}", config["currency"])
    if template.currency is None:
        assert template.country == "generic"  # taken from the HA configuration at runtime
    else:
        assert template.currency == config["currency"]
    if template.timezone is not None:
        ZoneInfo(template.timezone)
    if template.feed_in_tiers:
        assert template.source
    if template.country == "DE":
        assert template.negative_price_rule.value == "no_remuneration"
        assert template.unverified  # law text and tier table are not verified


def test_scenario_files_reject_unknown_keys(tmp_path: Path) -> None:
    bad = tmp_path / "x.yaml"
    bad.write_text("template: a.b\nsim_scenario: s\nroles: {}\noops: 1\n", encoding="utf-8")
    with pytest.raises(ValidationError):
        _load(bad)

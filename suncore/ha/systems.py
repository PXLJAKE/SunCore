# SPDX-License-Identifier: Apache-2.0
"""PV systems recognised by their integration (template kind ``system``, ADR-0022).

A system template says which entities of an integration are the grid, PV and battery sensors
and which direction they count in. :func:`detect_systems` finds the templates that match the
installation; :func:`add_system_suggestions` fills what the Energy dashboard left open.
**Nothing is applied**: the wizard shows every suggestion with its reason.

Rules, all chosen so that a wrong mapping is less likely than a missing one:

* the Energy dashboard wins: a group (grid, PV, battery) it covers is left alone;
* if the dashboard names any power sensor, only integrations it already uses may add to it, so
  a second integration that reads the same inverter never mixes in;
* a group comes from one integration only, and the best covered integration goes first;
* a role other than ``pv_power`` needs exactly one matching entity. Two grid meters are a
  question for the user (a note), not a guess. Every PV sensor is an array of its own;
* battery power and state of charge are suggested together or not at all (the site needs both);
* the house sensor is not suggested: SunCore computes the house from the other flows, and a
  vendor's value leaves out what other devices generate. The template still ranks it in the
  picker (:func:`suncore.ha.detect.detect_site_role`).
"""

from __future__ import annotations

import copy
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any, Final

from suncore.core.decisions import Reason
from suncore.core.detection import EnergySuggestions, Suggestion
from suncore.core.entities import EntityMeta
from suncore.ha.energy_import import fold_site
from suncore.templates import SystemTemplate, matched_criteria

MAX_PV: Final = 16
"""More PV sensors than this are no arrays of one house; the user picks then."""
_NAME_MAX: Final = 80
_GRID_POWER_PATHS: Final = ("grid.power", "grid.import_power", "grid.export_power")
_BATTERY_POWER_PATHS: Final = ("battery.power", "battery.charge_power", "battery.discharge_power")


_PAIRS: Final[Mapping[str, tuple[str, str]]] = {
    "grid": ("grid_import_power", "grid_export_power"),
    "battery": ("battery_charge_power", "battery_discharge_power"),
}


@dataclass(frozen=True, slots=True)
class DetectedSystem:
    """What one system template found."""

    template: SystemTemplate
    picks: Mapping[str, EntityMeta]
    """Role to its only candidate (never ``pv_power``)."""
    pv: tuple[EntityMeta, ...] = ()
    ambiguous: tuple[str, ...] = ()
    """Roles with several candidates."""
    pv_includes_battery: bool = False
    """PV sensors were left out because they include the battery's power."""
    platforms: frozenset[str] = field(default_factory=frozenset)
    usable: int = 0
    """Matched entities that have a value right now."""

    @property
    def groups(self) -> frozenset[str]:
        """Groups this system can fill completely."""
        found = set()
        if self._power_roles("grid"):
            found.add("grid")
        if self.pv:
            found.add("pv")
        if self._power_roles("battery") and "battery_soc" in self.picks:
            found.add("battery")
        return frozenset(found)

    def _power_roles(self, group: str) -> tuple[str, ...]:
        if f"{group}_power" in self.picks:
            return (f"{group}_power",)
        pair = _PAIRS[group]
        return pair if all(r in self.picks for r in pair) else ()

    def power(self, group: str) -> dict[str, EntityMeta]:
        """The signed sensor of grid or battery, or its pair; empty if neither is complete."""
        return {role: self.picks[role] for role in self._power_roles(group)}


def _candidates(
    template: SystemTemplate, metas: Sequence[EntityMeta], has_value: Callable[[str], bool]
) -> dict[str, list[EntityMeta]]:
    """Role to matching entities; those without a value only count if no other one has any."""
    result: dict[str, list[EntityMeta]] = {}
    for name, role in template.roles.items():
        found = [m for m in metas if matched_criteria(role.matcher, m) is not None]
        alive = [m for m in found if has_value(m.entity_id)]
        chosen = found if name == "pv_power" else (alive or found)
        if chosen:
            result[name] = sorted(chosen, key=lambda m: m.entity_id)
    return result


def detect_systems(
    templates: Iterable[SystemTemplate],
    metas: Iterable[EntityMeta],
    has_value: Callable[[str], bool],
) -> list[DetectedSystem]:
    """Systems with at least one matching entity, the best covered one first.

    Diagnostic entities count (GoodWe files its battery power there); disabled entities and
    those the user hid do not.
    """
    by_platform: dict[str, list[EntityMeta]] = {}
    for meta in metas:
        if meta.platform is not None and not meta.disabled and not meta.hidden:
            by_platform.setdefault(meta.platform, []).append(meta)
    result: list[DetectedSystem] = []
    for template in templates:
        platforms = {p for role in template.roles.values() for p in role.matcher.platforms or ()}
        pool = [m for p in sorted(platforms) for m in by_platform.get(p, ())]
        found = _candidates(template, pool, has_value) if pool else {}
        if not found:
            continue
        pv = found.pop("pv_power", [])
        role = template.roles.get("pv_power")
        mixed = bool(
            pv
            and role is not None
            and role.only_without_battery
            and any(name.startswith("battery_") for name in found)
        )
        too_many = len(pv) > MAX_PV
        ambiguous = [name for name, items in found.items() if len(items) > 1]
        if too_many:
            ambiguous.append("pv_power")
        everything = [*pv, *(m for items in found.values() for m in items)]
        result.append(
            DetectedSystem(
                template=template,
                picks={name: items[0] for name, items in found.items() if len(items) == 1},
                pv=() if mixed or too_many else tuple(pv),
                ambiguous=tuple(ambiguous),
                pv_includes_battery=mixed,
                platforms=frozenset(m.platform for m in everything if m.platform is not None),
                usable=sum(has_value(m.entity_id) for m in everything),
            )
        )
    result.sort(key=lambda s: (-len(s.groups), -s.usable, s.template.id))
    return result


class _Filler:
    def __init__(self, base: EnergySuggestions) -> None:
        self.suggestions = list(base.suggestions)
        self.notes = list(base.notes)
        self.site: dict[str, Any] = copy.deepcopy(dict(base.site))
        self.paths = {s.path for s in base.suggestions}
        self.used = {
            s.value["entity_id"]
            for s in base.suggestions
            if isinstance(s.value, Mapping) and "entity_id" in s.value
        }
        self.systems: list[str] = []

    def covered(self, group: str) -> bool:
        if group == "grid":
            return any(p in self.paths for p in _GRID_POWER_PATHS)
        if group == "battery":
            return "battery.soc" in self.paths and self._battery_power()
        return any(p.startswith("pv.") for p in self.paths)

    def _battery_power(self) -> bool:
        return any(p in self.paths for p in _BATTERY_POWER_PATHS)

    def note(self, key: str, **args: str | int | float | bool) -> None:
        reason = Reason(key=key, args=args)
        if reason not in self.notes:
            self.notes.append(reason)

    def _add(self, system: DetectedSystem, path: str, value: Any, reason: Reason) -> None:
        self.suggestions.append(Suggestion(path, value, reason))
        self.paths.add(path)
        fold_site(self.site, path, value)
        if system.template.brand not in self.systems:
            self.systems.append(system.template.brand)

    def entity(self, system: DetectedSystem, path: str, role_name: str, meta: EntityMeta) -> None:
        """Suggest ``meta`` for ``path`` unless the path or the entity is already taken."""
        if path in self.paths or meta.entity_id in self.used:
            return
        role = system.template.roles[role_name]  # type: ignore[index]
        brand = system.template.brand
        if not role.sign_verified:
            reason = Reason(key="wizard.system.reason.check_sign", args={"system": brand})
        elif role.invert_sign:
            reason = Reason(key="wizard.system.reason.inverted", args={"system": brand})
        else:
            reason = Reason(key="wizard.system.reason.sensor", args={"system": brand})
        self.used.add(meta.entity_id)
        value = {"entity_id": meta.entity_id, "invert_sign": role.invert_sign}
        self._add(system, path, value, reason)

    def pv(self, system: DetectedSystem) -> None:
        names: set[str] = set()
        free = [m for m in system.pv if m.entity_id not in self.used]
        for index, meta in enumerate(free):
            label = system.template.brand if len(free) == 1 else (meta.name or "").strip()
            name = label[:_NAME_MAX] or f"PV {index + 1}"
            if name in names:
                name = f"{name[: _NAME_MAX - 4]} #{index + 1}"
            names.add(name)
            reason = Reason(
                key="wizard.system.reason.sensor", args={"system": system.template.brand}
            )
            self._add(system, f"pv.{index}.name", name, reason)
            self.entity(system, f"pv.{index}.power", "pv_power", meta)

    def fill(self, system: DetectedSystem, group: str) -> None:
        if group == "grid":
            for role, meta in system.power("grid").items():
                self.entity(system, role.replace("grid_", "grid.", 1), role, meta)
        elif group == "battery":
            # The dashboard may know the power but not the state of charge: never mix two powers.
            powers = {} if self._battery_power() else system.power("battery")
            for role, meta in powers.items():
                self.entity(system, role.replace("battery_", "battery.", 1), role, meta)
            self.entity(system, "battery.soc", "battery_soc", system.picks["battery_soc"])
        else:
            self.pv(system)

    def counters(self, system: DetectedSystem) -> None:
        for role, path in (
            ("grid_energy_import", "grid.energy_import"),
            ("grid_energy_export", "grid.energy_export"),
        ):
            if role in system.picks:
                self.entity(system, path, role, system.picks[role])

    def explain_gap(self, system: DetectedSystem, group: str) -> None:
        """Why a recognised system could not fill ``group``."""
        brand = system.template.brand
        if group == "pv" and system.pv_includes_battery:
            self.note("wizard.system.note.pv_with_battery", system=brand)
            return
        roles = [r for r in system.ambiguous if r.startswith(group) and "energy" not in r]
        if roles:
            self.note("wizard.system.note.ambiguous", system=brand, group=group)
        elif group == "battery" and "battery_soc" in system.picks:
            self.note("wizard.system.note.battery_power_missing", system=brand)


def add_system_suggestions(
    base: EnergySuggestions,
    templates: Iterable[SystemTemplate],
    metas: Iterable[EntityMeta],
    has_value: Callable[[str], bool],
) -> EnergySuggestions:
    """``base`` plus what recognised integrations can add (see the module docstring)."""
    metas = list(metas)
    systems = detect_systems(templates, metas, has_value)
    if not systems:
        return base
    filler = _Filler(base)
    platforms = {m.platform for m in metas if m.entity_id in filler.used}
    anchored = [s for s in systems if s.platforms & platforms]
    has_power = any(p in _GRID_POWER_PATHS or p.endswith(".power") for p in filler.paths)
    systems = anchored if has_power else [*anchored, *(s for s in systems if s not in anchored)]
    for group in ("grid", "pv", "battery"):
        if filler.covered(group):
            continue
        source = next((s for s in systems if group in s.groups), None)
        if source is not None:
            filler.fill(source, group)
            if group == "grid":
                filler.counters(source)
            continue
        for system in systems:
            filler.explain_gap(system, group)
    if filler.systems:
        for system in systems:
            if system.groups and system.template.brand not in filler.systems:
                filler.note("wizard.system.note.other_system", system=system.template.brand)
    return replace(
        base,
        suggestions=tuple(filler.suggestions),
        notes=tuple(filler.notes),
        site=filler.site,
        systems=tuple(filler.systems),
    )

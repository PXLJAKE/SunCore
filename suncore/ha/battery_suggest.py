# SPDX-License-Identifier: Apache-2.0
"""Which battery adapter fits the installed integrations, with an entity per role (ADR-0024).

A suggestion only: the wizard shows it and the user confirms. Any integration counts, also a
second one next to the integration the battery's sensors come from.

* A template for a named integration fits when every required role has exactly one best entity.
  Two inverters of the same integration are a tie: the user has to choose.
* The generic template requires nothing, so it is judged by its roles' ``prefer`` patterns: only
  entities whose name says what they do count, and all of them must belong to one device.

Integrations put the entities that control a battery into the ``config`` category, which the
pickers hide by default. Here they are what is looked for, so the category does not count against
them; disabled, hidden and diagnostic entities stay out.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import replace
from typing import Final

from suncore.core.detection import BatteryAdapterSuggestion
from suncore.core.entities import EntityMeta
from suncore.ha.detect import Match, detect_template_role, is_candidate, prefers
from suncore.templates import BatteryTemplate, RoleSpec

GENERIC_MIN_ROLES: Final = 2
BATTERY_WORDS: Final = "batter|akku|speicher|soc"


def _single_best(matches: Sequence[Match]) -> EntityMeta | None:
    if not matches or (len(matches) > 1 and matches[0].score == matches[1].score):
        return None
    return matches[0].meta


def _controls_charging(template: BatteryTemplate, entities: dict[str, str]) -> bool:
    return any(
        template.controls[role].kind in ("grid_charge_power", "force_charge")
        for role in entities
        if role in template.controls
    )


def _named(
    template: BatteryTemplate, metas: Sequence[EntityMeta]
) -> BatteryAdapterSuggestion | None:
    entities: dict[str, str] = {}
    for role, spec in template.roles.items():
        best = _single_best(detect_template_role(spec, metas))
        if best is None:
            if spec.required:
                return None
            continue
        entities[role] = best.entity_id
    return _suggestion(template, entities)


def _generic(
    template: BatteryTemplate, metas: Sequence[EntityMeta]
) -> BatteryAdapterSuggestion | None:
    devices: dict[str, list[EntityMeta]] = {}
    for meta in metas:
        if meta.device_id is not None and is_candidate(meta):
            devices.setdefault(meta.device_id, []).append(meta)
    best: BatteryAdapterSuggestion | None = None
    for _, members in sorted(devices.items()):
        if not any(prefers(BATTERY_WORDS, m) for m in members):
            continue
        entities: dict[str, str] = {}
        for role, spec in template.roles.items():
            match = _hinted(spec, members)
            if match is not None and match not in entities.values():
                entities[role] = match
        if len(entities) < GENERIC_MIN_ROLES:
            continue
        found = _suggestion(template, entities)
        if best is None or _rank(found) < _rank(best):
            best = found
    return best


def _hinted(spec: RoleSpec, metas: Sequence[EntityMeta]) -> str | None:
    if spec.prefer is None:
        return None
    best = _single_best(detect_template_role(spec, metas))
    return best.entity_id if best is not None and prefers(spec.prefer, best) else None


def _suggestion(template: BatteryTemplate, entities: dict[str, str]) -> BatteryAdapterSuggestion:
    return BatteryAdapterSuggestion(
        template_id=template.id,
        name=template.name,
        entities=entities,
        grid_charge=_controls_charging(template, entities),
    )


def _rank(s: BatteryAdapterSuggestion) -> tuple[bool, int, str]:
    return (not s.grid_charge, -len(s.entities), s.template_id)


def suggest_battery_adapters(
    templates: Iterable[BatteryTemplate], metas: Iterable[EntityMeta]
) -> tuple[BatteryAdapterSuggestion, ...]:
    """The adapters that fit, best first: named integrations before the generic template, those
    that can charge from the grid before the others."""
    known = [
        replace(m, entity_category=None) if m.entity_category == "config" else m for m in metas
    ]
    named: list[BatteryAdapterSuggestion] = []
    generic: list[BatteryAdapterSuggestion] = []
    for template in templates:
        if any(spec.required for spec in template.roles.values()):
            found = _named(template, known)
            if found is not None:
                named.append(found)
        else:
            found = _generic(template, known)
            if found is not None:
                generic.append(found)
    named.sort(key=_rank)
    generic.sort(key=_rank)
    taken = {e for s in named for e in s.entities.values()}
    # The same entities once more under the generic template would only confuse.
    rest = [s for s in generic if not taken & set(s.entities.values())]
    return (*named, *rest)


__all__ = ["suggest_battery_adapters"]

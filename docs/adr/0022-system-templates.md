# ADR-0022: Known PV systems as read-only `system` templates

- **Status:** proposed (default applies)
- **Date:** 2026-12-23
- **Deciders:** maintainer, lead engineer
- **Research:** [`integrations.md`](../research/integrations.md) ("PV system sensors");
  ADR-0006, ADR-0012; BRIEF §4.2

## Context

SunCore reads any power sensor, but only the Energy dashboard told it which one and in which
direction it counts. Without a dashboard (or with energy counters only) the user maps every
sensor and sign by hand. The direction differs per integration: Huawei counts export as
positive, SENEC import; Fronius counts discharging, Victron charging.

## Options considered

- **A – a table in Python** (`detect.py`). Quick, but contributors cannot add a system without
  code, and sources and open facts have no place.
- **B – extend the `battery`/`inverter` templates.** Those describe *writing* and need drivers,
  roles and a safety review; most systems should be readable long before they are controllable.
- **C – a new read-only template kind `system`.** One file per integration with a matcher and
  a sign per site role, `source` and `unverified` as for every template.

## Decision

Option C, additive to schema v1.

- A system template has no capabilities, drivers or controls. It leads to suggestions in the
  wizard and to the ranking and sign hint of the entity picker, never to a stored setting.
- Roles are the fixed site roles; each needs a platform plus a translation key or an entity id
  pattern, so generic entities can never match.
- The Energy dashboard wins per group (grid, PV, battery). If it names a power sensor, only the
  integrations it uses may add to it. A group is filled from one integration only: one inverter
  is often read through two integrations and must not count twice.
- Several candidates for a role other than PV lead to a note, not to a guess.
- `sign_verified: false` marks a direction without a source; the wizard asks the user to check.
- The house sensor only ranks in the picker. SunCore computes the house from the other flows,
  which also covers generators the vendor does not see.

## Consequences

- Existing configurations are untouched; nothing is migrated.
- A renamed entity of an integration without translation keys is not recognised and is mapped
  by hand as before.
- Batteries that report charging and discharging in two sensors use the pair
  `charge_power`/`discharge_power` of `BatteryConfig` (same rules as the grid pair).

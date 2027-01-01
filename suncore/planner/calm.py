# SPDX-License-Identifier: Apache-2.0
"""Few changes between "hold the battery" and "let it serve the house" (ADR-0025).

The LP decides every quarter hour on its own. Where prices are nearly the same, a tiny change of
the forecast moves the hours it holds the battery in, and a quarter hour that is only partly
served counts as held. In the trial of December 2026 that switched the discharge lock on 92 times
in eight days, half of them for two minutes or less.

After the solve this module looks at the runs of held and served slots. A run is turned into what
surrounds it - for the first run that is what the plan in force says now - if that costs at most
:data:`SWITCH_COST` per change it saves. The battery is then simulated the way the inverter works
(held: no discharge, served: everything the house needs), so the comparison counts what really
happens, on the planner's own objective: targets, reserve and prices keep their weight.
"""

from __future__ import annotations

from dataclasses import replace
from itertools import pairwise
from typing import Final

from suncore.planner.inputs import PlannerInputs
from suncore.planner.model import (
    Economics,
    Schedule,
    build_problem,
    vector_from_schedule,
    violations,
)

EPS_W: Final = 1.0
SWITCH_COST: Final = 0.01
"""Most a saved change of the discharge lock may cost (currency)."""
MAX_ROUNDS: Final = 40
GAP_SLOTS: Final = 4
"""A held battery stays held through this many slots without a planned deficit (1 h)."""


def _possible_w(inputs: PlannerInputs, econ: Economics, t: int, energy_wh: float) -> float:
    """What the battery could give the house in slot ``t`` starting from ``energy_wh``."""
    battery = inputs.battery
    if battery is None:
        return 0.0
    floor = min(battery.reserve_wh, battery.soc_wh)
    room = (energy_wh - floor) * battery.model.discharge_efficiency / inputs.hours[t]
    return max(0.0, min(econ.deficit_w[t], battery.max_discharge_w, room))


def held_slots(inputs: PlannerInputs, econ: Economics, schedule: Schedule) -> list[bool | None]:
    """Per slot: ``True`` held, ``False`` served, ``None`` nothing to decide (no deficit, an
    empty battery or grid charging)."""
    battery = inputs.battery
    out: list[bool | None] = []
    energy = 0.0 if battery is None else battery.soc_wh
    for t in range(inputs.n):
        possible = _possible_w(inputs, econ, t, energy)
        if possible <= EPS_W or schedule.grid_charge_w[t] > EPS_W:
            out.append(None)
        else:
            out.append(schedule.discharge_w(t) < possible - EPS_W)
        energy = schedule.soc_wh[t]
    return out


def held_before(inputs: PlannerInputs) -> bool | None:
    """What the plan in force says for now (``None`` = no plan, or it charges from the grid)."""
    previous = inputs.previous
    interval = None if previous is None else previous.interval_at(inputs.now)
    if interval is None or interval.battery is None or interval.battery.grid_charge_max_w:
        return None
    return interval.battery.discharge_lock


def carry_locks(inputs: PlannerInputs, econ: Economics, locks: list[bool]) -> list[bool]:
    """Keep a lock through short gaps in which the forecast sees no deficit: PV still charges the
    battery, and a cloud does not empty it between two held hours."""
    out = list(locks)
    last = -1 if held_before(inputs) else None
    for t, lock in enumerate(locks):
        if lock:
            if last is not None and 0 < t - last - 1 <= GAP_SLOTS:
                out[last + 1 : t] = [True] * (t - last - 1)
            last = t
        elif econ.deficit_w[t] > EPS_W:
            last = None
    return out


def _simulate(
    inputs: PlannerInputs, econ: Economics, schedule: Schedule, held: list[bool | None]
) -> Schedule:
    """``schedule`` with the battery held or serving as ``held`` says; charging, devices and
    everything else stay as planned as far as the battery has room."""
    battery = inputs.battery
    assert battery is not None
    model = battery.model
    ceiling = max(battery.max_wh, battery.soc_wh)
    energy = battery.soc_wh
    grid, served, pv, bought, export, curtail, soc = ([0.0] * inputs.n for _ in range(7))
    for t in range(inputs.n):
        hours = inputs.hours[t]
        possible = _possible_w(inputs, econ, t, energy)
        if held[t] is None:
            served[t] = min(schedule.battery_load_w[t], possible)
        else:
            served[t] = 0.0 if held[t] else possible
        grid[t] = econ.deficit_w[t] - served[t]
        room = max(0.0, ceiling - energy) / (hours * model.charge_efficiency)
        pv[t] = min(schedule.pv_charge_w[t], room)
        bought[t] = min(schedule.grid_charge_w[t], room - pv[t])
        rest = schedule.export_w[t] + schedule.pv_charge_w[t] - pv[t]
        # Like the solver: PV the fuller battery cannot take is not exported at a price below zero
        # or where the export counts for nothing, but curtailed.
        unwanted = inputs.export_price[t] < 0 or inputs.discouraged(t)
        limit = 0.0 if unwanted else inputs.export_limit_at(t)
        export[t] = rest if limit is None else min(rest, max(limit, schedule.export_w[t]))
        curtail[t] = schedule.curtail_w[t] + rest - export[t]
        energy += hours * (
            model.charge_efficiency * (pv[t] + bought[t]) - served[t] / model.discharge_efficiency
        )
        soc[t] = energy
    return replace(
        schedule,
        grid_load_w=tuple(grid),
        battery_load_w=tuple(served),
        pv_charge_w=tuple(pv),
        grid_charge_w=tuple(bought),
        export_w=tuple(export),
        curtail_w=tuple(curtail),
        soc_wh=tuple(soc),
    )


def _exports_usable_surplus(
    inputs: PlannerInputs, econ: Economics, schedule: Schedule, candidate: Schedule
) -> bool:
    """A battery held longer is full earlier: does ``candidate`` export PV a device could use?"""
    for t in range(inputs.n):
        if candidate.export_w[t] + candidate.curtail_w[t] <= (
            schedule.export_w[t] + schedule.curtail_w[t] + EPS_W
        ):
            continue
        for j, device in enumerate(inputs.devices):
            free = device.allowed[t] and candidate.devices_w[j][t] < device.max_w - EPS_W
            if free and econ.device_value[j][t] > inputs.export_price[t]:
                return True
    return False


def _runs(held: list[bool | None]) -> list[tuple[bool, list[int]]]:
    out: list[tuple[bool, list[int]]] = []
    for t, state in enumerate(held):
        if state is None:
            continue
        if out and out[-1][0] == state:
            out[-1][1].append(t)
        else:
            out.append((state, [t]))
    return out


def _switches(held: list[bool | None], before: bool | None) -> int:
    states = [state for state, _ in _runs(held)]
    if before is not None:
        states.insert(0, before)
    return sum(a != b for a, b in pairwise(states))


def lock_changes(inputs: PlannerInputs, econ: Economics, schedule: Schedule) -> int:
    """How often ``schedule`` switches between held and served, the state now included."""
    return _switches(held_slots(inputs, econ, schedule), held_before(inputs))


def calm(inputs: PlannerInputs, econ: Economics, schedule: Schedule) -> Schedule:
    """``schedule`` with fewer changes of the discharge lock, or ``schedule`` itself."""
    if inputs.battery is None or any(any(w > EPS_W for w in f.battery_w) for f in schedule.flex):
        return schedule
    before = held_before(inputs)
    held = held_slots(inputs, econ, schedule)
    if _switches(held, before) == 0:
        return schedule
    problem, layout = build_problem(inputs, econ)

    def cost_of(candidate: Schedule) -> float:
        return float(problem.cost @ vector_from_schedule(inputs, layout, econ, candidate))

    best = schedule
    current = cost_of(_simulate(inputs, econ, schedule, held))
    for _ in range(MAX_ROUNDS):
        found: tuple[float, float, list[bool | None], Schedule] | None = None
        now = _switches(held, before)
        for index, (state, slots) in enumerate(_runs(held)):
            if index == 0 and before in (None, state):
                continue  # nothing before it to join
            flipped = list(held)
            for t in slots:
                flipped[t] = not state
            saved = now - _switches(flipped, before)
            if saved <= 0:
                continue
            candidate = _simulate(inputs, econ, schedule, flipped)
            if _exports_usable_surplus(inputs, econ, schedule, candidate):
                continue
            cost = cost_of(candidate)
            each = (cost - current) / saved
            if each <= SWITCH_COST and (found is None or each < found[0]):
                found = (each, cost, flipped, candidate)
        if found is None:
            break
        _, current, held, best = found
    if best is schedule or violations(inputs, best, econ):
        return schedule
    return best


__all__ = ["SWITCH_COST", "calm", "carry_locks", "held_before", "held_slots", "lock_changes"]

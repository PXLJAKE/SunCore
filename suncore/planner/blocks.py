# SPDX-License-Identifier: Apache-2.0
"""Grid charging in few, coherent blocks (ADR-0023).

With quarter-hour prices the LP buys in the cheapest single slots and so switches charging on and
off for fractions of a cent. Inverters do not like that (Kostal's external control waits out its
Modbus timeout before it charges again), and nobody can follow such a plan. After the solve the
charging of a night (blocks less than :data:`CLUSTER_GAP` slots apart) is moved into the cheapest
*contiguous* window that can take the same energy and the problem is solved again with grid
charging allowed only there, at the window's mean price (so the solver has no reason to skip a
slot in between; :data:`EARLY_PER_SLOT` makes it start at the window's beginning). The result is
kept if it costs at most :data:`START_COST` more per start it saves; the energy, the targets and
everything else stay up to the solver.

The comparison leaves out the penalty for a live SoC below the reserve: it would buy the first
kWh at once, at any allowed price, only to be above the planning floor a few hours earlier.
A block that is already running is preferred over a later one of nearly the same price.

:func:`drop_small_blocks` leaves out a block of a few percent that would gain less than
:data:`START_COST` (the battery fell from 100 to 98 % and the night is still cheap): it is not
worth a start.
"""

from __future__ import annotations

import statistics
import time
from dataclasses import replace
from typing import Final

from suncore.planner.inputs import PlannerInputs
from suncore.planner.model import (
    GC,
    LOW,
    Economics,
    Schedule,
    SolverBackend,
    build_problem,
    objective,
    schedule_from_vector,
    vector_from_schedule,
    violations,
)

EPS_W: Final = 1.0
CLUSTER_GAP: Final = 16
"""Blocks closer than this many slots (4 h) belong to the same cheap period."""
START_COST: Final = 0.05
"""Most a saved start may cost (currency)."""
SMALL_BLOCK_SHARE: Final = 0.05
"""A block below this share of the capacity is small: it may be left out."""
EARLY_PER_SLOT: Final = 1e-5
"""Tie-breaker per kWh and slot inside a window."""
MIN_TIME_S: Final = 0.2


def charge_blocks(schedule: Schedule) -> list[tuple[int, int]]:
    """Runs of grid charging as ``(first, last)`` slots."""
    out: list[tuple[int, int]] = []
    for t, power in enumerate(schedule.grid_charge_w):
        if power <= EPS_W:
            continue
        if out and out[-1][1] == t - 1:
            out[-1] = (out[-1][0], t)
        else:
            out.append((t, t))
    return out


def _clusters(blocks: list[tuple[int, int]]) -> list[list[tuple[int, int]]]:
    out: list[list[tuple[int, int]]] = []
    for block in blocks:
        if out and block[0] - out[-1][-1][1] <= CLUSTER_GAP:
            out[-1].append(block)
        else:
            out.append([block])
    return out


def _charging_now(inputs: PlannerInputs) -> bool:
    previous = inputs.previous
    if previous is None:
        return False
    return any(
        i.start == inputs.starts[0] and i.battery is not None and (i.battery.grid_charge_max_w or 0)
        for i in previous.intervals
    )


def _window(
    inputs: PlannerInputs, schedule: Schedule, first: int, last: int, *, running: bool
) -> tuple[int, int] | None:
    """The cheapest contiguous window in ``[first, last]`` for the energy planned there."""
    hours = inputs.hours
    need = sum(schedule.grid_charge_w[t] * hours[t] for t in range(first, last + 1))
    best: tuple[float, int, int] | None = None
    for begin in range(first, last + 1):
        left, cost, t = need, 0.0, begin
        while t <= last and left > EPS_W:
            # What the battery takes from PV or the limits leave to others is not available.
            cap = min(
                inputs.grid_charge_at(t),
                max(0.0, _charge_limit_w(inputs) - schedule.pv_charge_w[t]),
            )
            if cap <= EPS_W:
                break
            energy = min(left, cap * hours[t])
            cost += energy / 1000 * inputs.import_price[t]
            left -= energy
            t += 1
        if left > EPS_W:
            continue
        if begin == 0 and running:
            cost -= START_COST
        if best is None or cost < best[0] - 1e-9:
            best = (cost, begin, t - 1)
    return None if best is None else (best[1], best[2])


def _charge_limit_w(inputs: PlannerInputs) -> float:
    return 0.0 if inputs.battery is None else inputs.battery.max_charge_w


def _money(inputs: PlannerInputs, econ: Economics, schedule: Schedule) -> float:
    """The objective without the penalty of a live SoC below the reserve (module doc)."""
    problem, layout = build_problem(inputs, econ)
    cost = problem.cost.copy()
    cost[[layout.var(t, LOW) for t in range(layout.n)]] = 0.0
    return float(cost @ vector_from_schedule(inputs, layout, econ, schedule))


def merge_charge_blocks(
    inputs: PlannerInputs,
    econ: Economics,
    schedule: Schedule,
    solver: SolverBackend,
    *,
    time_limit_s: float,
    mip_gap: float,
) -> Schedule:
    """``schedule`` with coherent grid charging, or ``schedule`` itself (module doc)."""
    blocks = charge_blocks(schedule)
    if not blocks or time_limit_s < MIN_TIME_S:
        return schedule
    running = _charging_now(inputs)
    clusters = _clusters(blocks)
    starts_late = running and 0 < clusters[0][0][0] <= CLUSTER_GAP
    if len(blocks) == len(clusters) and not starts_late:
        return schedule
    allowance = [0.0] * inputs.n
    windows: list[tuple[int, int]] = []
    for i, cluster in enumerate(clusters):
        first = 0 if i == 0 and starts_late else cluster[0][0]
        last = cluster[-1][1]
        window = _window(inputs, schedule, first, last, running=running)
        spans = cluster if window is None else [window]
        windows += spans
        for begin, end in spans:
            for t in range(begin, end + 1):
                allowance[t] = inputs.grid_charge_at(t)
    narrowed = replace(inputs, grid_charge_w=tuple(allowance))
    problem, layout = build_problem(narrowed, econ)
    for begin, end in windows:
        slots = range(begin, end + 1)
        per_kwh = [problem.cost[layout.var(t, GC)] / inputs.hours[t] for t in slots]
        mean = statistics.fmean(per_kwh)
        for t in slots:
            price = mean + EARLY_PER_SLOT * (t - begin)
            problem.cost[layout.var(t, GC)] = price * inputs.hours[t]
    try:
        result = solver.solve(problem, time_limit_s=time_limit_s, mip_gap=mip_gap)
    except Exception:
        return schedule  # the first solution stands
    if result.x is None or result.status != "optimal":
        return schedule
    merged = schedule_from_vector(narrowed, layout, result.x)
    saved = len(blocks) - len(charge_blocks(merged))
    better = saved > 0 or (saved == 0 and starts_late)
    if not better or violations(inputs, merged, econ):
        return schedule
    extra = _money(inputs, econ, merged) - _money(inputs, econ, schedule)
    return merged if extra <= START_COST * max(1, saved) else schedule


def drop_small_blocks(
    inputs: PlannerInputs,
    econ: Economics,
    schedule: Schedule,
    solver: SolverBackend,
    *,
    time_limit_s: float,
    mip_gap: float,
) -> Schedule:
    """``schedule`` without grid charging that is not worth its start (module doc). A running
    charge and one that a target needs (its penalty is far above) stay."""
    deadline = time.perf_counter() + time_limit_s
    running = _charging_now(inputs)
    small = 0.0 if inputs.battery is None else SMALL_BLOCK_SHARE * inputs.battery.capacity_wh
    allowance = [
        inputs.grid_charge_at(t) if schedule.grid_charge_w[t] > EPS_W else 0.0
        for t in range(inputs.n)
    ]
    for begin, end in charge_blocks(schedule):
        left = deadline - time.perf_counter()
        if left < MIN_TIME_S:
            break
        bought = sum(schedule.grid_charge_w[t] * inputs.hours[t] for t in range(begin, end + 1))
        if (begin == 0 and running) or bought > small:
            continue
        without = [0.0 if begin <= t <= end else w for t, w in enumerate(allowance)]
        problem, layout = build_problem(replace(inputs, grid_charge_w=tuple(without)), econ)
        try:
            result = solver.solve(problem, time_limit_s=left, mip_gap=mip_gap)
        except Exception:
            break
        if result.x is None or result.status != "optimal":
            continue
        smaller = schedule_from_vector(inputs, layout, result.x)
        if violations(inputs, smaller, econ):
            continue
        # The full objective: what a target or the reserve asks for stays.
        if objective(inputs, smaller, econ) - objective(inputs, schedule, econ) <= START_COST:
            schedule, allowance = smaller, without
    return schedule


__all__ = ["charge_blocks", "drop_small_blocks", "merge_charge_blocks"]

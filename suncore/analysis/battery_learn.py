# SPDX-License-Identifier: Apache-2.0
"""Capacity and efficiency of the battery, learned from its own history (ADR-0027).

From the recorded quarter hours the module takes *runs*: stretches in which the battery only
charges or only discharges. The energy of a run divided by the change of the state of charge
says how many Wh one percent costs (charging, ``a_c``) and how many it gives back
(discharging, ``a_d``). With equal losses both ways

* ``capacity = 100 * sqrt(a_c * a_d)`` and
* the losses inside the battery are ``a_d / a_c`` for a full cycle.

The battery power is measured at the battery terminals on hybrid inverters, so the losses of
the inverter are not in it. They are added from quarter hours without PV in which the house
load is **measured**: what the grid delivers beyond the house is what the charge costs. With a
derived house load that difference is the battery power by definition; the efficiencies are
then left as configured.

What is ignored: the ends of the SoC range (the battery management corrects its reading
there), quarter hours with a gap, and jumps of the reading that the energy does not explain
(a recalibration, e.g. 17 % to 6 % within minutes). A run that still differs much from the
median is dropped. Too little data, widely scattered runs or an implausible result mean
``None``: nothing is guessed.

Signs: battery + = charging, grid + = import, PV + = generation, house + = consumption.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from statistics import median
from typing import Final

from suncore.core.battery import BatteryModel

MIN_POWER_W: Final = 200.0
"""Below this mean power a quarter hour is standby noise, not a run."""
SOC_LOW_PCT: Final = 15.0
SOC_HIGH_PCT: Final = 95.0
MIN_RUN_PCT: Final = 8.0
"""A reading in whole percent makes shorter runs too coarse."""
MIN_RUNS: Final = 4
MIN_TOTAL_PCT: Final = 100.0
"""Per direction: fewer runs or less change than this is not enough to learn from."""
JUMP_FACTOR: Final = 2.0
JUMP_SLACK_PCT: Final = 1.5
"""A step larger than ``JUMP_FACTOR`` times what the energy explains plus this is a jump."""
MAX_DEVIATION: Final = 0.2
"""A run further than this from the median of its direction is dropped."""
MAX_SPREAD: Final = 0.1
"""The mean deviation of the remaining runs must stay below this."""
CAPACITY_RANGE: Final = (0.6, 1.2)
"""Learned capacity as a share of the configured one; outside, a setting or sensor is wrong."""
RTE_RANGE: Final = (0.7, 1.05)
"""Plausible full-cycle share inside the battery (slightly above 1 = measuring error)."""
MAX_EFFICIENCY: Final = 0.995
MIN_CONVERTER_EFFICIENCY: Final = 0.7
MAX_PV_W: Final = 50.0
MIN_CONVERTER_WH: Final = 10_000.0
"""Per direction: energy needed before the inverter losses count as known."""
DERIVED_HOUSE_W: Final = 1.0
"""A house load this close to the balance of the other meters was derived, not measured."""


@dataclass(frozen=True, slots=True)
class LearnedBattery:
    """The learned values; the efficiencies are ``None`` while the house is not measured."""

    capacity_wh: float
    charge_efficiency: float | None
    discharge_efficiency: float | None
    charge_runs: int
    discharge_runs: int
    configured_capacity_wh: float
    """The setting it was learned against: another setting makes the result void."""

    def payload(self) -> dict[str, float | int | None]:
        return {
            "capacity_wh": round(self.capacity_wh, 1),
            "charge_efficiency": _rounded(self.charge_efficiency),
            "discharge_efficiency": _rounded(self.discharge_efficiency),
            "charge_runs": self.charge_runs,
            "discharge_runs": self.discharge_runs,
            "configured_capacity_wh": self.configured_capacity_wh,
        }

    @classmethod
    def from_payload(cls, data: Mapping[str, object]) -> LearnedBattery | None:
        """The stored value, ``None`` when it is not usable (then it is learned again)."""
        capacity = _positive(data.get("capacity_wh"))
        configured = _positive(data.get("configured_capacity_wh"))
        if capacity is None or configured is None:
            return None
        runs = [_positive(data.get(k)) or 0.0 for k in ("charge_runs", "discharge_runs")]
        return cls(
            capacity_wh=capacity,
            charge_efficiency=_share(data.get("charge_efficiency")),
            discharge_efficiency=_share(data.get("discharge_efficiency")),
            charge_runs=int(runs[0]),
            discharge_runs=int(runs[1]),
            configured_capacity_wh=configured,
        )


def _rounded(value: float | None) -> float | None:
    return None if value is None else round(value, 4)


def _positive(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value) if math.isfinite(value) and value > 0 else None


def _share(value: object) -> float | None:
    number = _positive(value)
    return None if number is None else min(number, MAX_EFFICIENCY)


def _runs(
    battery_w: Sequence[float | None],
    soc_pct: Sequence[float | None],
    *,
    hours: float,
    sign: int,
    capacity_wh: float,
) -> list[tuple[float, float]]:
    """``(energy Wh, SoC change %)`` of every usable run in one direction, both positive.

    The recorded SoC is the mean of its quarter hour, so it belongs to the middle of it: the
    energy between two readings is half of each quarter hour.
    """
    out: list[tuple[float, float]] = []
    energy = change = 0.0

    def close() -> None:
        nonlocal energy, change
        if change >= MIN_RUN_PCT:
            out.append((energy, change))
        energy = change = 0.0

    for i in range(1, min(len(battery_w), len(soc_pct))):
        p0, p1, s0, s1 = battery_w[i - 1], battery_w[i], soc_pct[i - 1], soc_pct[i]
        if p0 is None or p1 is None or s0 is None or s1 is None:
            close()
            continue
        inside = min(s0, s1) >= SOC_LOW_PCT and max(s0, s1) <= SOC_HIGH_PCT
        if not inside or min(sign * p0, sign * p1) < MIN_POWER_W:
            close()
            continue
        step_wh = sign * (p0 + p1) / 2 * hours
        step_pct = sign * (s1 - s0)
        explained = 100 * step_wh / capacity_wh
        if abs(step_pct) > JUMP_FACTOR * explained + JUMP_SLACK_PCT:
            close()
            continue
        energy += step_wh
        change += step_pct
    close()
    return out


def _wh_per_pct(runs: list[tuple[float, float]]) -> tuple[float, int] | None:
    """Wh per percent over all runs and how many counted; ``None`` = not enough or scattered."""
    if not runs:
        return None
    middle = median(e / c for e, c in runs)
    kept = [(e, c) for e, c in runs if abs(e / c / middle - 1) <= MAX_DEVIATION]
    total = sum(c for _, c in kept)
    if len(kept) < MIN_RUNS or total < MIN_TOTAL_PCT:
        return None
    value = sum(e for e, _ in kept) / total
    spread = sum(c * abs(e / c / value - 1) for e, c in kept) / total
    return (value, len(kept)) if spread <= MAX_SPREAD else None


def _converter(
    battery_w: Sequence[float | None],
    grid_w: Sequence[float | None],
    pv_w: Sequence[float | None],
    house_w: Sequence[float | None],
    *,
    hours: float,
) -> tuple[float, float] | None:
    """Inverter efficiency ``(charging, discharging)``, ``None`` = not known in both directions."""
    sums = {1: [0.0, 0.0], -1: [0.0, 0.0]}  # sign -> [battery Wh, AC Wh]
    for b, g, p, h in zip(battery_w, grid_w, pv_w, house_w, strict=False):
        if b is None or g is None or p is None or h is None:
            continue
        if p > MAX_PV_W or abs(b) < MIN_POWER_W or abs(g + p - b - h) < DERIVED_HOUSE_W:
            continue
        entry = sums[1 if b > 0 else -1]
        entry[0] += abs(b) * hours
        entry[1] += (g - h if b > 0 else h - g) * hours
    (dc_in, ac_in), (dc_out, ac_out) = sums[1], sums[-1]
    if min(dc_in, dc_out) < MIN_CONVERTER_WH or min(ac_in, ac_out) <= 0:
        return None
    eta = dc_in / ac_in, ac_out / dc_out
    if not all(MIN_CONVERTER_EFFICIENCY <= e <= RTE_RANGE[1] for e in eta):
        return None
    return eta


def learn_battery(
    *,
    battery_w: Sequence[float | None],
    soc_pct: Sequence[float | None],
    grid_w: Sequence[float | None],
    pv_w: Sequence[float | None],
    house_w: Sequence[float | None] | None,
    hours: float,
    capacity_wh: float,
) -> LearnedBattery | None:
    """Learn from aligned series of equal step (``hours``); ``capacity_wh`` is the setting.

    ``house_w`` is the measured house load (``None`` without a house sensor).
    """
    charge, discharge = (
        _wh_per_pct(_runs(battery_w, soc_pct, hours=hours, sign=sign, capacity_wh=capacity_wh))
        for sign in (1, -1)
    )
    if charge is None or discharge is None:
        return None
    (a_c, n_c), (a_d, n_d) = charge, discharge
    capacity = 100 * math.sqrt(a_c * a_d)
    rte = a_d / a_c
    low, high = CAPACITY_RANGE
    if not low * capacity_wh <= capacity <= high * capacity_wh:
        return None
    if not RTE_RANGE[0] <= rte <= RTE_RANGE[1]:
        return None
    eta_c = eta_d = None
    converter = (
        None if house_w is None else _converter(battery_w, grid_w, pv_w, house_w, hours=hours)
    )
    if converter is not None:
        inner = math.sqrt(min(1.0, rte))
        eta_c, eta_d = (min(MAX_EFFICIENCY, inner * e) for e in converter)
    return LearnedBattery(
        capacity_wh=capacity,
        charge_efficiency=eta_c,
        discharge_efficiency=eta_d,
        charge_runs=n_c,
        discharge_runs=n_d,
        configured_capacity_wh=capacity_wh,
    )


def with_learned(model: BatteryModel, learned: LearnedBattery | None) -> BatteryModel:
    """``model`` with the learned values; unchanged when they belong to another setting."""
    if learned is None or abs(learned.configured_capacity_wh - model.capacity_wh) > 0.5:
        return model
    low, high = CAPACITY_RANGE
    if not low * model.capacity_wh <= learned.capacity_wh <= high * model.capacity_wh:
        return model
    changes = {"capacity_wh": learned.capacity_wh}
    if learned.charge_efficiency is not None and learned.discharge_efficiency is not None:
        changes["charge_efficiency"] = learned.charge_efficiency
        changes["discharge_efficiency"] = learned.discharge_efficiency
    return model.model_copy(update=changes)


__all__ = ["LearnedBattery", "learn_battery", "with_learned"]

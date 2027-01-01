// SPDX-License-Identifier: Apache-2.0
// The form of the Labs page: kWh and kW for people, Wh and W for the API.
import type { Lab, LabSettings } from '../api/types';

export interface LabForm {
  capacity: number | null;
  charge: number | null;
  discharge: number | null;
  minSoc: number | null;
  startSoc: number | null;
  loads: { name: string; power: number | null }[];
}

interface RealBattery {
  capacity_wh: number;
  max_charge_w: number;
  max_discharge_w: number;
}

/** Before the first start the real battery's size is the best proposal. */
export function labForm(lab: Lab, real: RealBattery | null): LabForm {
  const s = lab.settings;
  const size = !lab.since && real ? real : s;
  return {
    capacity: size.capacity_wh / 1000,
    charge: size.max_charge_w / 1000,
    discharge: size.max_discharge_w / 1000,
    minSoc: s.min_soc_pct,
    startSoc: s.start_soc_pct,
    loads: s.loads.map((l) => ({ name: l.name, power: l.power_w })),
  };
}

const between = (v: number | null, lo: number, hi: number): v is number =>
  v !== null && Number.isFinite(v) && v >= lo && v <= hi;

/** What the API takes, or `null` while a field is empty or out of range. */
export function labSettings(f: LabForm): LabSettings | null {
  if (
    !between(f.capacity, 0.5, 1000) ||
    !between(f.charge, 0.001, 100) ||
    !between(f.discharge, 0.001, 100) ||
    !between(f.minSoc, 5, 90) ||
    !between(f.startSoc, 0, 100)
  )
    return null;
  const loads: { name: string; power_w: number }[] = [];
  for (const load of f.loads) {
    const name = load.name.trim();
    if (!name || !between(load.power, 1, 100_000)) return null;
    loads.push({ name, power_w: load.power });
  }
  return {
    capacity_wh: Math.round(f.capacity * 1000),
    max_charge_w: Math.round(f.charge * 1000),
    max_discharge_w: Math.round(f.discharge * 1000),
    min_soc_pct: f.minSoc,
    start_soc_pct: f.startSoc,
    loads,
  };
}

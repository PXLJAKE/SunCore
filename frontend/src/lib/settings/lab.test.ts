// SPDX-License-Identifier: Apache-2.0
import { describe, expect, it } from 'vitest';
import type { Lab } from '../api/types';
import { labForm, labSettings } from './lab';

const LAB = {
  available: true,
  running: false,
  live: false,
  since: null,
  soc_pct: null,
  comparison: null,
  settings: {
    capacity_wh: 10_000,
    max_charge_w: 5_000,
    max_discharge_w: 5_000,
    min_soc_pct: 10,
    start_soc_pct: 50,
    loads: [{ name: 'Pumpe', power_w: 800 }],
  },
} as Lab;
const REAL = { capacity_wh: 29_600, max_charge_w: 4_200, max_discharge_w: 8_000 };

describe('labs form', () => {
  it('proposes the real battery before the first start only', () => {
    expect(labForm(LAB, REAL).capacity).toBe(29.6);
    expect(labForm({ ...LAB, since: '2027-01-01T00:00:00Z' }, REAL).capacity).toBe(10);
    expect(labForm(LAB, null).charge).toBe(5);
  });

  it('turns back into the same settings', () => {
    expect(labSettings(labForm(LAB, null))).toEqual(LAB.settings);
  });

  it('refuses empty and impossible fields', () => {
    const form = labForm(LAB, null);
    expect(labSettings({ ...form, capacity: null })).toBeNull();
    expect(labSettings({ ...form, minSoc: 99 })).toBeNull();
    expect(labSettings({ ...form, loads: [{ name: ' ', power: 5 }] })).toBeNull();
    expect(labSettings({ ...form, loads: [{ name: 'x', power: null }] })).toBeNull();
  });
});

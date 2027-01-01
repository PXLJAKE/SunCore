// SPDX-License-Identifier: Apache-2.0
import { describe, expect, it } from 'vitest';
import type { ActualData } from './actual';
import type { ChartColors } from './chartOption';
import type { ChartData } from './model';
import { tipGroups, type TipInput } from './tooltip';

const colors = new Proxy({}, { get: (_, k) => String(k) }) as ChartColors;
const data: ChartData = {
  start: [0, 900_000],
  endMs: 1_800_000,
  pvP10: [100, 200],
  pvP50: [150, 300],
  pvP90: [200, 400],
  loadW: [500, 600],
  devicesW: [1000, 0],
  batteryW: [0, -700],
  importW: [1350, 0],
  exportW: [0, 0],
  socPct: [50, 48],
  importPrice: [0.34, null],
  exportPrice: [0.07, null],
  reasons: [[], []],
};
const actual: ActualData = {
  times: [0],
  stepMs: 900_000,
  pvW: [120],
  houseW: [600],
  gridW: [-30],
  batteryW: [null],
  socPct: [51],
  devices: {},
};
const input = (over: Partial<TipInput> = {}): TipInput => ({
  data,
  index: 0,
  inPlan: true,
  ms: 0,
  actual: null,
  lanes: [],
  compare: null,
  colors,
  texts: {
    label: (k) => k,
    segment: (k) => k,
    off: 'off',
    laneName: (id) => id,
    power: (w) => `${w} W`,
    percent: (p) => `${p} %`,
    price: (v) => String(v),
    range: (lo, hi) => `${lo}-${hi}`,
  },
  ...over,
});
const rows = (over: Partial<TipInput> = {}) => tipGroups(input(over)).groups.flatMap((g) => g.rows);

describe('tipGroups', () => {
  it('puts measured and planned side by side, in the colours of the chart', () => {
    const { groups, hasMeasured } = tipGroups(input({ actual }));
    expect(hasMeasured).toBe(true);
    expect(groups[0]!.rows).toEqual([
      { label: 'pv', color: 'pv', measured: '120 W', planned: '150 W' },
      { label: 'house', color: 'load', measured: '600 W', planned: '1500 W' },
      { label: 'devices', color: 'devices', measured: '', planned: '1000 W' },
    ]);
    // Planned import, measured export: both directions have their line.
    expect(groups[1]!.rows).toContainEqual(
      expect.objectContaining({ label: 'grid_import', measured: '0 W', planned: '1350 W' }),
    );
    expect(groups[1]!.rows).toContainEqual(
      expect.objectContaining({ label: 'grid_export', measured: '30 W', planned: '0 W' }),
    );
  });
  it('names only the direction that is used, and the range of a forecast', () => {
    const got = rows({ index: 1, ms: 900_000, actual });
    expect(got.map((r) => r.label)).toEqual(['pv', 'house', 'grid_import', 'discharge', 'soc']);
    expect(got[0]!.note).toBe('200-400');
    expect(got.find((r) => r.label === 'discharge')!.planned).toBe('700 W');
  });
  it('has no measured column for a step without values', () => {
    const empty = { ...actual, pvW: [null], houseW: [null], gridW: [null], socPct: [null] };
    expect(tipGroups(input({ actual: empty })).hasMeasured).toBe(false);
  });
  it('lists the devices that run or may run, but not the battery', () => {
    const seg = { fromMs: 0, toMs: 900_000 };
    const lanes: TipInput['lanes'] = [
      { id: 'battery', battery: true, planned: [{ ...seg, kind: 'charge' }], actual: [] },
      { id: 'pump', battery: false, planned: [{ ...seg, kind: 'prefer_on' }], actual: [] },
      { id: 'idle', battery: false, planned: [], actual: [] },
    ];
    const got = rows({ lanes, actual }).filter((r) =>
      ['battery', 'pump', 'idle'].includes(r.label),
    );
    expect(got).toEqual([
      { label: 'pump', color: 'devices', measured: 'off', planned: 'prefer_on' },
    ]);
  });
  it('shows the measurement alone outside the plan, and the compared plan inside', () => {
    expect(rows({ inPlan: false, actual }).every((r) => r.planned == null)).toBe(true);
    const compare = { socPct: [40, 41], batteryW: [5, 6] };
    expect(rows({ compare }).map((r) => r.label)).toContain('compared_soc');
  });
});

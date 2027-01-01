// SPDX-License-Identifier: Apache-2.0
import { describe, expect, it } from 'vitest';
import {
  buildOption,
  chartHeight,
  stepPoints,
  withAlpha,
  type ChartColors,
  type ChartLabels,
} from './chartOption';
import type { ChartData } from './model';

const colors: ChartColors = {
  text: '#111111',
  textSecondary: '#555555',
  divider: '#cccccc',
  card: '#ffffff',
  pv: '#c77700',
  load: '#111111',
  battery: '#00796b',
  devices: '#0b6fa4',
  gridImport: '#2f6fa8',
  gridExport: '#7040b8',
  target: '#8a5100',
  now: '#555555',
  batteryOut: '#c2185b',
};
const labels: ChartLabels = {
  pvBand: 'band',
  panelPower: 'P power',
  panelFlows: 'P flows',
  panelSoc: 'P soc',
  panelPrice: 'P price',
  pv: 'pv',
  house: 'house',
  devices: 'devices',
  gridImport: 'import',
  gridExport: 'export',
  charge: 'charge',
  discharge: 'discharge',
  soc: 'soc',
  importPrice: 'iprice',
  exportPrice: 'eprice',
  morningBuffer: (p) => `morning ${p}`,
  eveningTarget: (p) => `evening ${p}`,
  now: 'now',
  decision: 'decision',
  measured: 'measured',
  planned: 'planned',
  comparedSoc: 'c-soc',
  comparedBattery: 'c-battery',
  laneName: (id) => `lane ${id}`,
  power: (w) => `${w} W`,
  percent: (p) => `${p} %`,
  price: (v) => String(v),
  axisTime: (ms) => String(ms),
  tooltip: (i) => {
    const el = document.createElement('div');
    el.textContent = `interval ${i}`;
    return el;
  },
};
const data: ChartData = {
  start: [0, 900_000, 1_800_000],
  endMs: 2_700_000,
  pvP10: [100, 200, null],
  pvP50: [150, 300, 0],
  pvP90: [200, 400, null],
  loadW: [50, 60, 70],
  devicesW: [0, 0, 0],
  batteryW: [10, -20, 0],
  importW: [0, 5, 0],
  exportW: [3, 0, 0],
  socPct: [50, 55, null],
  importPrice: [0.3, 0.31, 0.32],
  exportPrice: [0.08, 0.08, 0.08],
  reasons: [[], [], []],
};

type Series = {
  name: string;
  type: string;
  data: unknown[];
  step?: string;
  markLine?: { data: unknown[] };
};
const build = (over: Partial<Parameters<typeof buildOption>[0]> = {}) =>
  buildOption({
    data,
    lines: { morningPct: 30, eveningPct: 80 },
    nowMs: 900_000,
    colors,
    labels,
    compact: false,
    ...over,
  }) as unknown as {
    series: Series[];
    grid: unknown[];
    legend: { data: string[] }[];
    tooltip: { formatter: (p: unknown) => HTMLElement };
  };

describe('buildOption', () => {
  it('draws the range of the forecast as stacked P10 and P90-P10', () => {
    const [low, band] = build().series.filter((s) => s.name === 'band');
    const want = [
      [0, 100],
      [899_999, 100],
      [900_000, 200],
      [1_799_999, 200],
      [1_800_000, null],
    ];
    expect(low!.data.slice(0, 5)).toEqual(want);
    expect(band!.data.slice(0, 5)).toEqual(want);
  });
  it('holds a value from the start of its interval to its end', () => {
    expect(stepPoints([0, 10], 20, [1, null])).toEqual([
      [0, 1],
      [9, 1],
      [10, null],
      [20, null],
    ]);
  });
  it('splits grid and battery by direction and leaves gaps instead of zero lines', () => {
    const o = build({
      data: { ...data, batteryW: [100, -200, 0], importW: [0, 500, 0], exportW: [300, 0, 0] },
    });
    const at = (name: string) => o.series.find((s) => s.name === name)!.data;
    expect(at('charge')[0]).toEqual([0, 100]);
    expect(at('charge')).toContainEqual([900_000, null]);
    expect(at('discharge')).toContainEqual([900_000, -200]);
    expect(at('import')[0]).toEqual([0, null]);
    expect(at('export')[0]).toEqual([0, -300]);
  });
  it('shows the whole consumption, devices included', () => {
    const o = build({ data: { ...data, devicesW: [1000, 0, 0] } });
    expect(o.series.find((s) => s.name === 'house')!.data[0]).toEqual([0, 1050]);
  });
  it('plots the SoC at the end of each interval with the target lines', () => {
    const o = build();
    const soc = o.series.find((s) => s.name === 'soc')!;
    expect(soc.data[0]).toEqual([900_000, 50]);
    const names = (soc.markLine!.data as { name: string }[]).map((d) => d.name);
    expect(names).toEqual(['morning 30', 'evening 80']);
    expect(
      build({ lines: { morningPct: null, eveningPct: null } }).series.find((s) => s.name === 'soc')!
        .markLine!.data,
    ).toEqual([]);
  });
  it('writes the names of two close target lines at opposite ends', () => {
    const at = (morningPct: number, eveningPct: number) =>
      (
        build({ lines: { morningPct, eveningPct } }).series.find((s) => s.name === 'soc')!.markLine!
          .data as unknown as { label: { position: string } }[]
      ).map((d) => d.label.position);
    expect(at(51, 51)).toEqual(['insideStartTop', 'insideEndTop']);
    expect(at(30, 80)).toEqual(['insideEndTop', 'insideEndTop']);
  });
  it('shows the now line only inside the plan', () => {
    const inside = build().series.find((s) => s.name === 'marks-0')!.markLine!.data;
    expect(inside).toHaveLength(1);
    const outside = build({ nowMs: 99_000_000 }).series.find((s) => s.name === 'marks-0')!.markLine!
      .data;
    expect(outside).toEqual([]);
  });
  it('names the lines above their own panel and builds the tooltip from the axis value', () => {
    const o = build();
    expect(o.legend.map((x) => x.data)).toEqual([
      ['pv', 'band', 'house', 'devices'],
      ['import', 'export', 'charge', 'discharge'],
      ['iprice', 'eprice'],
    ]);
    expect(o.tooltip.formatter([{ axisValue: 1_000_000 }]).textContent).toBe('interval 1');
    expect(o.tooltip.formatter({}).textContent).toBe('interval 0');
  });
  it('has room for the legend on narrow screens', () => {
    expect(chartHeight(true)).toBeGreaterThan(chartHeight(false) - 80);
    expect(build({ compact: true }).grid).toHaveLength(4);
  });
});

describe('buildOption extras', () => {
  const actual = {
    times: [0, 900_000],
    stepMs: 900_000,
    pvW: [1, 2],
    houseW: [3, 4],
    gridW: [5, 6],
    batteryW: [7, 8],
    socPct: [50, 51],
    devices: {},
  };
  const lanes = [
    {
      id: 'battery',
      battery: true,
      planned: [{ fromMs: 0, toMs: 900_000, kind: 'charge' as const }],
      actual: [],
    },
  ];
  it('adds measured lines, a Gantt panel with a shared zoom and the compare lines', () => {
    const o = build({
      actual,
      lanes,
      compare: { socPct: [1, 2, 3], batteryW: [1, 2, 3] },
      window: { fromMs: -1000, toMs: 5_000_000 },
      marker: { atMs: 900_000, fromMs: 900_000, toMs: 1_800_000 },
    }) as unknown as {
      series: Series[];
      grid: unknown[];
      xAxis: { min: number; max: number }[];
      dataZoom: { xAxisIndex: number[] }[];
      legend: { data: string[] }[];
    };
    expect(o.legend).toHaveLength(4);
    expect(o.series.filter((s) => s.type === 'custom')).toHaveLength(2);
    expect(o.grid).toHaveLength(5);
    expect(o.dataZoom[0]!.xAxisIndex).toEqual([0, 1, 2, 3, 4]);
    expect(o.xAxis[0]).toMatchObject({ min: -1000, max: 5_000_000 });
    expect(o.series.find((s) => s.name === 'marks-0')!.markLine!.data).toHaveLength(2);
    expect(chartHeight(false, true, 1)).toBeGreaterThan(chartHeight(false));
  });
  it('draws the measurement strong up to now and the plan strong after it', () => {
    const o = build({ actual, nowMs: 1_800_000 }) as unknown as {
      series: (Series & { lineStyle: { type?: number[]; width: number } })[];
    };
    const [plan, measured, before] = o.series.filter((s) => s.name === 'pv');
    expect(plan!.data[0]).toEqual([1_800_000, 0]);
    expect(measured!.data[0]).toEqual([0, 1]);
    expect(measured!.lineStyle).toMatchObject({ width: 2 });
    expect(before!.data[0]).toEqual([0, 150]);
    expect(before!.lineStyle.type).toBeDefined();
  });
});

describe('withAlpha', () => {
  it('converts hex and rgb colours and leaves others alone', () => {
    expect(withAlpha('#c77700', 0.5)).toBe('rgba(199, 119, 0, 0.5)');
    expect(withAlpha('#fff', 0.1)).toBe('rgba(255, 255, 255, 0.1)');
    expect(withAlpha('rgb(1, 2, 3)', 0.2)).toBe('rgba(1, 2, 3, 0.2)');
    expect(withAlpha('red', 0.2)).toBe('red');
  });
});

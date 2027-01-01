// SPDX-License-Identifier: Apache-2.0
// The ECharts option of the plan chart as a pure function of the plan data, the theme colours and
// the translated labels. No ECharts runtime is imported here (types only), so the logic is
// unit-testable without a canvas and stays out of the first-paint bundle.
import type { EChartsCoreOption } from 'echarts/core';
import type { ActualData } from './actual';
import type { CompareSeries } from './compare';
import { SEG_KINDS, type GanttLane, type SegKind } from './gantt';
import type { ChartData, TargetLines } from './model';
import { indexAt } from './model';
import type { TimeWindow } from './target';

/** Theme colours, read from the CSS variables (HA names) of the chart's container. */
export interface ChartColors {
  text: string;
  textSecondary: string;
  divider: string;
  card: string;
  pv: string;
  load: string;
  battery: string;
  devices: string;
  gridImport: string;
  gridExport: string;
  target: string;
  now: string;
  /** Discharge of the battery (Gantt). */
  batteryOut: string;
}

/** Everything the chart says, already translated and formatted for the active locale. */
export interface ChartLabels {
  /** Headings of the panels, top to bottom. */
  panelPower: string;
  panelFlows: string;
  panelSoc: string;
  panelPrice: string;
  pvBand: string;
  pv: string;
  /** The whole house: base load and devices. */
  house: string;
  devices: string;
  gridImport: string;
  gridExport: string;
  charge: string;
  discharge: string;
  soc: string;
  importPrice: string;
  exportPrice: string;
  morningBuffer: (pct: number) => string;
  eveningTarget: (pct: number) => string;
  now: string;
  /** Names of the two sides of the now line. */
  measured: string;
  planned: string;
  /** The marker of a decision (`#/plan?at=`). */
  decision: string;
  comparedSoc: string;
  comparedBattery: string;
  /** Name of a Gantt lane (a device name, or the battery). */
  laneName: (id: string) => string;
  power: (w: number) => string;
  percent: (pct: number) => string;
  price: (value: number) => string;
  axisTime: (ms: number) => string;
  /** DOM content of the tooltip for the interval at `index`. */
  tooltip: (index: number, ms: number) => HTMLElement;
}

export interface ChartInput {
  data: ChartData;
  lines: TargetLines;
  nowMs: number;
  colors: ChartColors;
  labels: ChartLabels;
  /** Narrow screens need more room for the legend. */
  compact: boolean;
  /** The time axis; defaults to the span of the plan data. */
  window?: TimeWindow;
  /** What was measured: the strong lines of the past, with the plan thin and dashed beside it. */
  actual?: ActualData | null;
  lanes?: readonly GanttLane[];
  /** Plan B of a comparison. */
  compare?: CompareSeries | null;
  /** The decision a link points at: its time and the interval it falls into. */
  marker?: { atMs: number; fromMs: number; toMs: number } | null;
}

/** Colour with alpha from a CSS colour string (`#rrggbb`, `#rgb` or `rgb()`); unchanged if unknown. */
export function withAlpha(color: string, alpha: number): string {
  const c = color.trim();
  const hex = /^#([0-9a-f]{3}|[0-9a-f]{6})$/i.exec(c);
  if (hex) {
    const h = hex[1]!.length === 3 ? [...hex[1]!].map((x) => x + x).join('') : hex[1]!;
    const [r, g, b] = [0, 2, 4].map((i) => Number.parseInt(h.slice(i, i + 2), 16));
    return `rgba(${r}, ${g}, ${b}, ${alpha})`;
  }
  const rgb = /^rgba?\(\s*(\d+)[\s,]+(\d+)[\s,]+(\d+)/.exec(c);
  return rgb ? `rgba(${rgb[1]}, ${rgb[2]}, ${rgb[3]}, ${alpha})` : c;
}

type Point = [number, number | null];

/** Values as steps: every interval holds its value from its start to its end. */
export function stepPoints(
  start: readonly number[],
  endMs: number,
  values: readonly (number | null | undefined)[],
): Point[] {
  const out: Point[] = [];
  start.forEach((ms, i) => {
    const v = values[i] ?? null;
    const end = start[i + 1] ?? endMs;
    out.push([ms, v]);
    // One millisecond short, so the pointer near the end still finds this interval.
    if (v !== null && end - 1 > ms) out.push([end - 1, v]);
  });
  if (start.length > 0) out.push([endMs, null]);
  return out;
}

/** Height of one Gantt lane: its name, the planned bar and the measured bar. */
export const LANE_HEIGHT = 48;
const GAP = 16;
const HEADING = 22;
const LEGEND_ROW = 24;
/** Height of the plots: power, grid and battery, state of charge, price. */
const PLOTS = [170, 150, 90, 80] as const;

interface Panel {
  top: number;
  height: number;
  /** Top of the panel's own legend. */
  legendTop: number;
}

interface Layout {
  panels: Panel[];
  total: number;
}

/** Each panel has a heading and its own legend, right above the lines it names. */
function layout(compact: boolean, compare: boolean, laneCount: number): Layout {
  const names = legendSizes(compare);
  const panels: Panel[] = [];
  let y = 0;
  PLOTS.forEach((height, i) => {
    const legendTop = y + HEADING;
    const top = legendTop + Math.ceil(names[i]! / (compact ? 2 : 5)) * LEGEND_ROW + 10;
    panels.push({ top, height, legendTop });
    y = top + height + GAP;
  });
  if (laneCount > 0) {
    const height = laneCount * LANE_HEIGHT + 6;
    panels.push({ top: y, height, legendTop: y });
    y += height + GAP;
  }
  return { panels, total: y - GAP + 28 };
}

/** Number of names in the legend of each panel. */
const legendSizes = (compare: boolean): number[] => [4, compare ? 5 : 4, compare ? 2 : 0, 2];

/** Height of the chart container in px for the layout above. */
export function chartHeight(compact: boolean, compare = false, laneCount = 0): number {
  return layout(compact, compare, laneCount).total;
}

/** Fill colour of a segment kind (planned ones are drawn outlined and lighter). */
export function segColor(c: ChartColors, kind: SegKind): string {
  switch (kind) {
    case 'prefer_on':
    case 'run':
      return c.devices;
    case 'start':
      return c.pv;
    case 'allowed':
      return withAlpha(c.devices, 0.5);
    case 'partial':
      return withAlpha(c.devices, 0.6);
    case 'prefer_off':
      return c.textSecondary;
    case 'charge':
      return c.battery;
    case 'discharge':
      return c.batteryOut;
    case 'lock':
      return c.target;
  }
}

interface RenderApi {
  value(dim: number): number;
  coord(value: [number, number]): [number, number];
  size(value: [number, number]): [number, number];
}
interface RenderParams {
  coordSys: { x: number; y: number; width: number; height: number };
}

/** A segment as a rectangle of the lane, cut at the plot area (zoom moves it past the edges). */
function renderSegment(c: ChartColors) {
  return (params: RenderParams, api: RenderApi) => {
    const cs = params.coordSys;
    const [x0, yCentre] = api.coord([api.value(0), api.value(2)]);
    const [x1] = api.coord([api.value(1), api.value(2)]);
    const band = api.size([0, 1])[1];
    const planned = api.value(3) === 0;
    const kind = SEG_KINDS[api.value(4)] ?? 'allowed';
    const barH = 12;
    const top = yCentre - band / 2 + 18 + (planned ? 0 : barH + 4);
    const left = Math.max(x0, cs.x);
    const right = Math.min(x1, cs.x + cs.width);
    if (right <= left) return { type: 'group', children: [] };
    const color = segColor(c, kind);
    return {
      type: 'rect',
      shape: { x: left, y: top, width: Math.max(1, right - left), height: barH, r: 2 },
      style: planned
        ? { fill: withAlpha(color, kind === 'allowed' ? 0.25 : 0.4), stroke: color, lineWidth: 1.5 }
        : { fill: color },
    };
  };
}

/** The name of a lane, above its bars. */
function renderLaneName(c: ChartColors, name: (lane: number) => string) {
  return (params: RenderParams, api: RenderApi) => {
    const cs = params.coordSys;
    const lane = api.value(2);
    const [, yCentre] = api.coord([api.value(0), lane]);
    const band = api.size([0, 1])[1];
    return {
      type: 'text',
      style: {
        text: name(lane),
        x: cs.x + 4,
        y: yCentre - band / 2 + 2,
        fill: c.text,
        fontSize: 12,
        fontWeight: 600,
      },
      silent: true,
    };
  };
}

export function buildOption(input: ChartInput): EChartsCoreOption {
  const { data, lines, nowMs, colors: c, labels: l, compact } = input;
  const start = data.start;
  const win = input.window ?? { fromMs: start[0] ?? 0, toMs: data.endMs };
  const actual = input.actual ?? null;
  const lanes = input.lanes ?? [];
  const compare = input.compare ?? null;
  const marker = input.marker ?? null;
  const lay = layout(compact, compare !== null, lanes.length);
  const right = compact ? 12 : 24;
  const lastGrid = lay.panels.length - 1;
  const actualEnd = actual ? (actual.times.at(-1) ?? 0) + actual.stepMs : 0;
  /** First interval whose plan is not yet covered by measurements. */
  const split = actual ? splitIndex(start, Math.min(nowMs, actualEnd)) : 0;

  const axisLabel = { color: c.textSecondary, fontSize: 11, hideOverlap: true };
  const xAxis = (gridIndex: number) => ({
    type: 'time' as const,
    gridIndex,
    min: win.fromMs,
    max: win.toMs,
    axisLine: { lineStyle: { color: c.divider } },
    splitLine: { show: true, lineStyle: { color: c.divider, opacity: 0.5 } },
    axisTick: { show: gridIndex === lastGrid },
    axisLabel: {
      ...axisLabel,
      show: gridIndex === lastGrid,
      formatter: (v: number) => l.axisTime(v),
    },
    axisPointer: { show: true, lineStyle: { color: c.textSecondary } },
  });
  const yAxis = (
    gridIndex: number,
    name: string,
    format: (v: number) => string,
    extra: object = {},
  ) => ({
    type: 'value' as const,
    gridIndex,
    // The heading of the panel, above its legend.
    name,
    nameLocation: 'end' as const,
    nameGap: lay.panels[gridIndex]!.top - lay.panels[gridIndex]!.legendTop + 4,
    nameTextStyle: {
      align: 'left' as const,
      padding: [0, 0, 0, -48],
      color: c.text,
      fontSize: 13,
      fontWeight: 600,
    },
    splitNumber: 4,
    axisLine: { show: false },
    axisTick: { show: false },
    axisLabel: { ...axisLabel, formatter: format },
    splitLine: { lineStyle: { color: c.divider, opacity: 0.5 } },
    ...extra,
  });
  const legend = (panel: number, names: string[]) => ({
    top: lay.panels[panel]!.legendTop,
    left: 0,
    itemWidth: 14,
    itemHeight: 8,
    itemGap: 12,
    textStyle: { color: c.text, fontSize: 12 },
    inactiveColor: c.textSecondary,
    data: names,
  });

  const nowInside = nowMs >= win.fromMs && nowMs <= win.toMs;
  const pastEnd = Math.min(nowMs, win.toMs);
  const width = win.toMs - win.fromMs;
  const sideLabel = (text: string, show: boolean, position: string, dx: number) => ({
    show,
    formatter: text,
    position,
    // Above the plot, on both sides of the word at the now line.
    offset: [dx, -19],
    color: c.textSecondary,
    fontSize: 11,
    fontWeight: 600,
  });
  /** The now line, the shaded past and the marked decision, in every panel. */
  const marks = lay.panels.map((_, i) => ({
    name: `marks-${i}`,
    type: 'line',
    xAxisIndex: i,
    yAxisIndex: i,
    data: [],
    silent: true,
    tooltip: { show: false },
    markLine: {
      silent: true,
      symbol: 'none',
      animation: false,
      data: [
        ...(nowInside
          ? [
              {
                xAxis: nowMs,
                lineStyle: { color: c.text, type: 'solid' as const, width: 1.5 },
                label: {
                  show: i === 0,
                  formatter: l.now,
                  color: c.text,
                  fontSize: 11,
                  fontWeight: 600,
                  position: 'end' as const,
                  distance: 1,
                },
              },
            ]
          : []),
        ...(marker
          ? [
              {
                xAxis: marker.atMs,
                lineStyle: { color: c.target, type: 'dashed' as const, width: 2 },
                label: {
                  show: i === 0,
                  formatter: l.decision,
                  color: c.text,
                  fontSize: 11,
                  position: 'insideEndTop' as const,
                },
              },
            ]
          : []),
      ],
    },
    markArea: {
      silent: true,
      data: [
        ...(actual && pastEnd > win.fromMs
          ? [
              [
                {
                  xAxis: win.fromMs,
                  itemStyle: { color: withAlpha(c.textSecondary, 0.08) },
                  label: sideLabel(
                    l.measured,
                    i === 0 && pastEnd - win.fromMs > width * (compact ? 0.35 : 0.1),
                    'insideTopRight',
                    -16,
                  ),
                },
                { xAxis: pastEnd },
              ],
            ]
          : []),
        ...(actual && nowInside
          ? [
              [
                {
                  xAxis: nowMs,
                  itemStyle: { color: 'transparent' },
                  label: sideLabel(
                    l.planned,
                    i === 0 && win.toMs - nowMs > width * (compact ? 0.35 : 0.1),
                    'insideTopLeft',
                    16,
                  ),
                },
                { xAxis: win.toMs },
              ],
            ]
          : []),
        ...(marker
          ? [
              [
                { xAxis: marker.fromMs, itemStyle: { color: withAlpha(c.target, 0.15) } },
                { xAxis: marker.toMs },
              ],
            ]
          : []),
      ],
    },
  }));

  const line = (
    name: string,
    panel: number,
    points: Point[],
    color: string,
    extra: object = {},
  ) => ({
    name,
    type: 'line',
    xAxisIndex: panel,
    yAxisIndex: panel,
    data: points,
    symbol: 'none',
    lineStyle: { color, width: 2 },
    itemStyle: { color },
    z: 3,
    ...extra,
  });
  const faint = (color: string) => ({
    lineStyle: { color, width: 1.25, type: [4, 3], opacity: 0.75 },
    z: 2,
  });
  const fill = (color: string, alpha: number) => ({
    areaStyle: { color: withAlpha(color, alpha) },
  });
  /**
   * One quantity over the whole window. What counts is drawn strong: the measurement where there
   * is one, the plan after it. The plan of the measured part stays as a thin dashed line. All
   * parts carry one name, so one legend entry switches them together.
   */
  const quantity = (
    name: string,
    panel: number,
    color: string,
    plan: readonly (number | null)[],
    measured: readonly (number | null)[] | null,
    extra: object = {},
  ) => [
    line(name, panel, stepPoints(start.slice(split), data.endMs, plan.slice(split)), color, extra),
    ...(actual && measured
      ? [
          line(name, panel, stepPoints(actual.times, actualEnd, measured), color, extra),
          ...(split > 0
            ? [
                line(
                  name,
                  panel,
                  stepPoints(
                    start.slice(0, split),
                    start[split] ?? data.endMs,
                    plan.slice(0, split),
                  ),
                  color,
                  faint(color),
                ),
              ]
            : []),
        ]
      : []),
  ];
  const sumLoad = data.loadW.map((w, i) => w + (data.devicesW[i] ?? 0));
  /** One direction of a signed power; the other one leaves a gap instead of a line at zero. */
  const only = (values: readonly (number | null)[], sign: 1 | -1): (number | null)[] =>
    values.map((w) => (w != null && w * sign >= MIN_FLOW_W ? w : null));
  const signedGrid = data.importW.map((w, i) => w - (data.exportW[i] ?? 0));

  // The planned SoC is the value at the END of an interval.
  const socAt = (values: readonly (number | null)[], from: number, to: number): Point[] =>
    start
      .slice(from, to)
      .map((ms, k): Point => [ms + intervalMs(data, from + k), values[from + k] ?? null]);
  /** Two goals this close (percentage points) write their names at opposite ends of the chart. */
  const namesCollide =
    lines.morningPct != null &&
    lines.eveningPct != null &&
    Math.abs(lines.morningPct - lines.eveningPct) < 20;
  const targetLine = (value: number | null, name: (pct: number) => string, atStart = false) =>
    value == null
      ? []
      : [
          {
            yAxis: value,
            name: name(value),
            label: {
              show: true,
              formatter: name(value),
              position: atStart ? ('insideStartTop' as const) : ('insideEndTop' as const),
              color: c.text,
              fontSize: 11,
            },
          },
        ];
  const targetLines = {
    silent: true,
    symbol: 'none',
    animation: false,
    lineStyle: { color: c.target, type: 'dashed' as const, width: 1.5 },
    data: [
      ...targetLine(lines.morningPct, l.morningBuffer, namesCollide),
      ...targetLine(lines.eveningPct, l.eveningTarget),
    ],
  };

  const laneIndex = lanes.map((_, i) => i);
  const segData = lanes.flatMap((lane, i) =>
    [lane.planned, lane.actual].flatMap((segs, sub) =>
      segs.map((s) => [s.fromMs, s.toMs, i, sub, SEG_KINDS.indexOf(s.kind)]),
    ),
  );
  const ganttSeries =
    lanes.length > 0
      ? [
          {
            name: 'gantt',
            type: 'custom',
            xAxisIndex: 4,
            yAxisIndex: 4,
            data: segData,
            encode: { x: [0, 1], y: 2 },
            renderItem: renderSegment(c),
            z: 2,
          },
          {
            name: 'gantt-names',
            type: 'custom',
            xAxisIndex: 4,
            yAxisIndex: 4,
            data: laneIndex.map((i) => [win.fromMs, win.fromMs, i]),
            encode: { x: [0, 1], y: 2 },
            renderItem: renderLaneName(c, (i) => l.laneName(lanes[i]?.id ?? '')),
            silent: true,
            z: 3,
          },
        ]
      : [];
  const comparedStyle = { lineStyle: { color: c.target, width: 2, type: [6, 3] }, z: 4 };

  return {
    animation: false,
    backgroundColor: 'transparent',
    textStyle: { color: c.text },
    legend: [
      legend(0, [l.pv, l.pvBand, l.house, l.devices]),
      legend(1, [
        l.gridImport,
        l.gridExport,
        l.charge,
        l.discharge,
        ...(compare ? [l.comparedBattery] : []),
      ]),
      ...(compare ? [legend(2, [l.soc, l.comparedSoc])] : []),
      legend(3, [l.importPrice, l.exportPrice]),
    ],
    tooltip: {
      trigger: 'axis',
      triggerOn: 'mousemove|click',
      confine: true,
      enterable: false,
      transitionDuration: 0,
      backgroundColor: c.card,
      borderColor: c.divider,
      textStyle: { color: c.text, fontSize: 12 },
      axisPointer: { type: 'line', lineStyle: { color: c.textSecondary } },
      extraCssText: 'max-width: min(24rem, 92vw); white-space: normal;',
      formatter: (params: unknown): HTMLElement => {
        const first = (Array.isArray(params) ? params[0] : params) as
          { axisValue?: number } | undefined;
        const ms = typeof first?.axisValue === 'number' ? first.axisValue : (start[0] ?? 0);
        return l.tooltip(Math.max(0, indexAt(start, ms)), ms);
      },
    },
    axisPointer: { link: [{ xAxisIndex: 'all' }] },
    dataZoom: [
      {
        type: 'inside',
        xAxisIndex: lay.panels.map((_, i) => i),
        filterMode: 'none',
        zoomOnMouseWheel: 'ctrl',
        moveOnMouseMove: true,
        moveOnMouseWheel: false,
        preventDefaultMouseMove: false,
        minSpan: 4,
      },
    ],
    grid: lay.panels.map((p) => ({ left: 52, right, top: p.top, height: p.height })),
    xAxis: lay.panels.map((_, i) => xAxis(i)),
    yAxis: [
      yAxis(0, l.panelPower, (v) => l.power(v)),
      yAxis(1, l.panelFlows, (v) => l.power(v)),
      yAxis(2, l.panelSoc, (v) => l.percent(v), { min: 0, max: 100, interval: 25 }),
      yAxis(3, l.panelPrice, (v) => l.price(v), { scale: true }),
      ...(lanes.length > 0
        ? [
            {
              type: 'category' as const,
              gridIndex: 4,
              data: laneIndex,
              inverse: true,
              axisLine: { show: false },
              axisTick: { show: false },
              axisLabel: { show: false },
              splitLine: { show: true, lineStyle: { color: c.divider, opacity: 0.6 } },
            },
          ]
        : []),
    ],
    series: [
      ...marks,
      {
        name: l.pvBand,
        type: 'line',
        xAxisIndex: 0,
        yAxisIndex: 0,
        data: stepPoints(start.slice(split), data.endMs, data.pvP10.slice(split)),
        stack: 'pv-band',
        symbol: 'none',
        lineStyle: { opacity: 0 },
        itemStyle: { color: withAlpha(c.pv, 0.35) },
        silent: true,
        tooltip: { show: false },
      },
      {
        name: l.pvBand,
        type: 'line',
        xAxisIndex: 0,
        yAxisIndex: 0,
        data: stepPoints(
          start.slice(split),
          data.endMs,
          data.pvP10.slice(split).map((lo, i) => {
            const hi = data.pvP90[split + i];
            return lo != null && hi != null ? Math.max(0, hi - lo) : null;
          }),
        ),
        stack: 'pv-band',
        symbol: 'none',
        lineStyle: { opacity: 0 },
        areaStyle: { color: withAlpha(c.pv, 0.2) },
        itemStyle: { color: withAlpha(c.pv, 0.35) },
        silent: true,
      },
      line(
        l.devices,
        0,
        stepPoints(start.slice(split), data.endMs, only(data.devicesW.slice(split), 1)),
        c.devices,
        {
          lineStyle: { opacity: 0 },
          ...fill(c.devices, 0.3),
          z: 1,
        },
      ),
      ...quantity(l.pv, 0, c.pv, data.pvP50, actual?.pvW ?? null),
      ...quantity(l.house, 0, c.load, sumLoad, actual?.houseW ?? null),
      ...quantity(
        l.gridImport,
        1,
        c.gridImport,
        only(signedGrid, 1),
        actual && only(actual.gridW, 1),
        { lineStyle: { color: c.gridImport, width: 1 }, ...fill(c.gridImport, 0.35), z: 1 },
      ),
      ...quantity(
        l.gridExport,
        1,
        c.gridExport,
        only(signedGrid, -1),
        actual && only(actual.gridW, -1),
        { lineStyle: { color: c.gridExport, width: 1 }, ...fill(c.gridExport, 0.35), z: 1 },
      ),
      ...quantity(
        l.charge,
        1,
        c.battery,
        only(data.batteryW, 1),
        actual && only(actual.batteryW, 1),
      ),
      ...quantity(
        l.discharge,
        1,
        c.batteryOut,
        only(data.batteryW, -1),
        actual && only(actual.batteryW, -1),
      ),
      line(l.soc, 2, socAt(data.socPct, Math.max(0, split - 1), start.length), c.battery, {
        ...fill(c.battery, 0.12),
        markLine: targetLines,
      }),
      ...(actual
        ? [
            line(
              l.soc,
              2,
              actual.times.map((ms, i): Point => [
                ms + actual.stepMs / 2,
                actual.socPct[i] ?? null,
              ]),
              c.battery,
              fill(c.battery, 0.12),
            ),
            line(l.soc, 2, socAt(data.socPct, 0, split), c.battery, faint(c.battery)),
          ]
        : []),
      line(l.importPrice, 3, stepPoints(start, data.endMs, data.importPrice), c.gridImport),
      line(l.exportPrice, 3, stepPoints(start, data.endMs, data.exportPrice), c.gridExport),
      ...(compare
        ? [
            line(l.comparedSoc, 2, socAt(compare.socPct, 0, start.length), c.target, comparedStyle),
            line(
              l.comparedBattery,
              1,
              stepPoints(start, data.endMs, compare.batteryW),
              c.target,
              comparedStyle,
            ),
          ]
        : []),
      ...ganttSeries,
    ],
  };
}

/** Powers below this are noise: the grid and battery lines leave a gap there. */
const MIN_FLOW_W = 10;

/** Index of the first interval that starts at or after `ms`. */
function splitIndex(start: readonly number[], ms: number): number {
  const i = start.findIndex((s) => s >= ms);
  return i < 0 ? start.length : i;
}

/** Length of interval `i` in ms (the next start, or the plan end for the last one). */
function intervalMs(data: ChartData, i: number): number {
  const next = i + 1 < data.start.length ? data.start[i + 1]! : data.endMs;
  return Math.max(0, next - data.start[i]!);
}

// SPDX-License-Identifier: Apache-2.0
// The rows of the plan chart's tooltip as plain data: one line per quantity that matters at this
// time, in the colour the chart gives it, measured and planned side by side.
import type { TipGroup, TipRow } from '../components/PlanTooltip.svelte';
import { actualIndex, type ActualData } from './actual';
import { segColor, type ChartColors } from './chartOption';
import type { CompareSeries } from './compare';
import { segAt, type GanttLane, type GanttSeg, type SegKind } from './gantt';
import type { ChartData } from './model';

export interface TipTexts {
  label: (key: TipKey) => string;
  segment: (kind: SegKind) => string;
  off: string;
  laneName: (id: string) => string;
  power: (w: number) => string;
  percent: (pct: number) => string;
  price: (perKwh: number) => string;
  range: (lo: number, hi: number) => string;
}
export type TipKey =
  | 'pv'
  | 'house'
  | 'devices'
  | 'grid_import'
  | 'grid_export'
  | 'charge'
  | 'discharge'
  | 'soc'
  | 'import_price'
  | 'export_price'
  | 'compared_battery'
  | 'compared_soc';

export interface TipInput {
  data: ChartData;
  /** Interval of the plan, and whether the time is inside it. */
  index: number;
  inPlan: boolean;
  ms: number;
  actual: ActualData | null;
  lanes: readonly GanttLane[];
  compare: CompareSeries | null;
  colors: ChartColors;
  texts: TipTexts;
}

type Num = number | null | undefined;
/** Below this a power counts as none. */
const MIN_W = 10;

export function tipGroups(input: TipInput): { groups: TipGroup[]; hasMeasured: boolean } {
  const { data, index: i, inPlan, ms, actual, colors: c, texts: x } = input;
  const step = actual ? actualIndex(actual, ms) : -1;
  // The running step has no values yet: no column of dashes for it.
  const a =
    actual &&
    [actual.pvW, actual.houseW, actual.gridW, actual.batteryW, actual.socPct].some(
      (values) => values[step] != null,
    )
      ? step
      : -1;
  const plan = (values: readonly Num[]): Num => (inPlan ? values[i] : null);
  const real = (values: readonly Num[] | undefined): Num => (a >= 0 ? values?.[a] : null);
  const show = (v: Num, f: (n: number) => string): string | null => (v == null ? null : f(v));

  const power = (key: TipKey, color: string, measured: Num, planned: Num): TipRow => ({
    label: x.label(key),
    color,
    measured: show(measured, x.power),
    planned: show(planned, x.power),
  });
  /** A signed power as up to two lines, one per direction; a direction nobody uses is left out. */
  const both = (
    keys: [TipKey, TipKey],
    cols: [string, string],
    measured: Num,
    planned: Num,
  ): TipRow[] => {
    const side = (v: Num, sign: 1 | -1): Num => (v == null ? null : Math.max(0, v * sign));
    const rows = ([1, -1] as const)
      .map((sign, k) => ({
        used: [measured, planned].some((v) => (side(v, sign) ?? 0) >= MIN_W),
        row: power(keys[k]!, cols[k]!, side(measured, sign), side(planned, sign)),
      }))
      .filter((r, k, all) => r.used || (k === 0 && !all.some((o) => o.used)));
    return measured == null && planned == null ? [] : rows.map((r) => r.row);
  };

  const pv = power('pv', c.pv, real(actual?.pvW), plan(data.pvP50));
  const [lo, hi] = [plan(data.pvP10), plan(data.pvP90)];
  // The range belongs to a forecast; next to a measurement it only adds numbers.
  if (a < 0 && lo != null && hi != null && hi - lo >= MIN_W) pv.note = x.range(lo, hi);
  const load = plan(data.loadW);
  const devices = plan(data.devicesW);
  const grid = inPlan ? (data.importW[i] ?? 0) - (data.exportW[i] ?? 0) : null;
  const soc: TipRow = {
    label: x.label('soc'),
    color: c.battery,
    measured: show(real(actual?.socPct), x.percent),
    planned: show(plan(data.socPct), x.percent),
  };
  const price = (key: TipKey, color: string, v: Num): TipRow[] =>
    v == null ? [] : [{ label: x.label(key), color, measured: '', planned: x.price(v) }];

  const groups: TipGroup[] = [
    {
      rows: [
        pv,
        power('house', c.load, real(actual?.houseW), load == null ? null : load + (devices ?? 0)),
        ...(devices != null && devices >= MIN_W
          ? [{ ...power('devices', c.devices, null, devices), measured: '' }]
          : []),
      ],
    },
    {
      rows: [
        ...both(
          ['grid_import', 'grid_export'],
          [c.gridImport, c.gridExport],
          real(actual?.gridW),
          grid,
        ),
        ...both(
          ['charge', 'discharge'],
          [c.battery, c.batteryOut],
          real(actual?.batteryW),
          plan(data.batteryW),
        ),
        ...(soc.measured !== null || soc.planned !== null ? [soc] : []),
      ],
    },
    {
      rows: [
        ...price('import_price', c.gridImport, plan(data.importPrice)),
        ...price('export_price', c.gridExport, plan(data.exportPrice)),
      ],
    },
  ];
  if (input.compare && inPlan) {
    const only = (key: TipKey, v: Num, f: (n: number) => string): TipRow => ({
      label: x.label(key),
      color: c.target,
      measured: '',
      planned: show(v, f),
    });
    groups.push({
      rows: [
        only('compared_battery', input.compare.batteryW[i], x.power),
        only('compared_soc', input.compare.socPct[i], x.percent),
      ],
    });
  }
  const seg = (s: GanttSeg | null | undefined): string => (s ? x.segment(s.kind) : x.off);
  // The battery has its own lines above; a device that neither runs nor may run says nothing.
  groups.push({
    rows: input.lanes.flatMap((lane) => {
      const planned = segAt(lane.planned, ms);
      const measured = segAt(lane.actual, ms);
      if (lane.battery || (!planned && !measured)) return [];
      return [
        {
          label: x.laneName(lane.id),
          color: segColor(c, (measured ?? planned)!.kind),
          measured: seg(measured),
          planned: seg(planned),
        },
      ];
    }),
  });
  return { groups: groups.filter((g) => g.rows.length > 0), hasMeasured: a >= 0 };
}

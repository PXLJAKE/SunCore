// SPDX-License-Identifier: Apache-2.0
import { describe, expect, it } from 'vitest';
import type { PlanInterval, PlanView, RiskView } from '../api/types';
import fixture from './fixtures/plan-2026-11-29.json';
import {
  buildChartData,
  currentState,
  hasIntervals,
  indexAt,
  planTotals,
  plannedActions,
  reasonKind,
  surplusExpected,
  targetLines,
  windowIntervals,
} from './model';

const T0 = Date.parse('2026-06-21T08:00:00Z');
const iso = (n: number): string => new Date(T0 + n * 900_000).toISOString();

function interval(n: number, over: Partial<PlanInterval> = {}, battery_w = 500): PlanInterval {
  return {
    start: iso(n),
    end: iso(n + 1),
    devices: {},
    battery: { charge_from_surplus: true, charge_lock: false, discharge_lock: false },
    expected: {
      pv_p10_w: 1000,
      pv_p50_w: 2000,
      pv_p90_w: 3000,
      load_w: 600,
      import_w: 0,
      export_w: 0,
      battery_w,
      soc_pct: 50 + n,
      devices_w: 0,
      curtail_w: 0,
    },
    prices: { import_price: 0.3, export_price: 0.08, estimated: false },
    reasons: [{ key: 'planner.battery.charge_surplus', args: { power_w: 500 } }],
    ...over,
  } as PlanInterval;
}

const view = (intervals: PlanInterval[]): PlanView =>
  ({ plan: { intervals, reasons: [], source: 'solver' } }) as unknown as PlanView;

describe('windowIntervals', () => {
  const v = view(Array.from({ length: 200 }, (_, n) => interval(n)));
  it('drops ended intervals and cuts at the window', () => {
    const now = new Date(T0 + 2 * 900_000 + 1000);
    const w = windowIntervals(v, 24, now);
    expect(w[0]!.start).toBe(iso(2));
    expect(w.length).toBe(96 + 1);
    expect(windowIntervals(v, 48, now).length).toBeGreaterThan(w.length);
  });
  it('is empty without a plan', () => {
    expect(windowIntervals(null, 24, new Date())).toEqual([]);
  });
});

describe('buildChartData', () => {
  it('maps quantiles, flows, SoC and prices per interval', () => {
    const d = buildChartData([interval(0), interval(1, { prices: null, expected: null })]);
    expect(d.start).toEqual([T0, T0 + 900_000]);
    expect(d.endMs).toBe(T0 + 2 * 900_000);
    expect(d.pvP10).toEqual([1000, null]);
    expect(d.pvP50).toEqual([2000, 0]);
    expect(d.socPct).toEqual([50, null]);
    expect(d.importPrice).toEqual([0.3, null]);
    expect(d.reasons[0]![0]!.key).toBe('planner.battery.charge_surplus');
  });
  it('handles an empty plan', () => {
    expect(buildChartData([]).start).toEqual([]);
  });
});

describe('indexAt', () => {
  const start = [10, 20, 30];
  it('finds the containing interval', () => {
    expect(indexAt(start, 5)).toBe(-1);
    expect(indexAt(start, 10)).toBe(0);
    expect(indexAt(start, 29)).toBe(1);
    expect(indexAt(start, 999)).toBe(2);
    expect(indexAt([], 1)).toBe(-1);
  });
});

describe('targetLines', () => {
  it('reads the buffer and the evening target, null without a model', () => {
    const risk = {
      morning_buffer: { soc_pct: 40 },
      evening_target: { soc_pct: 85 },
    } as unknown as RiskView;
    expect(targetLines(risk)).toEqual({ morningPct: 40, eveningPct: 85 });
    expect(targetLines(null)).toEqual({ morningPct: null, eveningPct: null });
  });
  it('shows what the sun reaches, or no line, when the plan says the target is out of reach', () => {
    const risk = { morning_buffer: null, evening_target: { soc_pct: 100 } } as unknown as RiskView;
    const limited = (level: string) =>
      interval(0, {
        reasons: [
          {
            key: 'planner.battery.evening_limited',
            args: { level, soc_pct: 42, wanted_pct: 100 },
          },
        ],
      });
    expect(targetLines(risk, [limited('part')]).eveningPct).toBe(42);
    expect(targetLines(risk, [limited('none')]).eveningPct).toBeNull();
  });
});

describe('reasonKind', () => {
  it('knows actions, states and treats an unknown key as a state', () => {
    expect(reasonKind('planner.battery.grid_charge')).toBe('action');
    expect(reasonKind('planner.battery.hold_for_evening')).toBe('action');
    expect(reasonKind('planner.device.surplus')).toBe('action');
    expect(reasonKind('planner.battery.at_reserve')).toBe('state');
    expect(reasonKind('planner.battery.target_shortfall')).toBe('state');
    expect(reasonKind('planner.interval.balanced')).toBe('state');
    expect(reasonKind('planner.something.new')).toBe('state');
  });
});

const quiet = (n: number) =>
  interval(n, { reasons: [{ key: 'planner.interval.balanced', args: {} }] });
const reserve = (n: number) =>
  interval(n, { reasons: [{ key: 'planner.battery.at_reserve', args: { soc_pct: 6 } }] });
const lock = (n: number) =>
  interval(n, {
    battery: { charge_from_surplus: false, charge_lock: false, discharge_lock: true },
    reasons: [
      { key: 'planner.battery.discharge_house', args: {} },
      { key: 'planner.battery.hold_for_evening', args: { soc_pct: 80, time: '19:00' } },
    ],
  });
const gridCharge = (n: number) =>
  interval(n, {
    battery: {
      charge_from_surplus: true,
      charge_lock: false,
      discharge_lock: false,
      grid_charge_max_w: 3000,
    },
    reasons: [{ key: 'planner.battery.grid_charge', args: { power_w: 3000 } }],
  });

describe('plannedActions', () => {
  it('lists only actions: a state is never a planned action', () => {
    // charging from surplus, the reserve and "balanced" describe how things are
    const list = [interval(0), reserve(1), quiet(2), interval(3)];
    expect(plannedActions(list, new Date(T0), 10)).toEqual([]);
  });
  it('merges consecutive intervals with the same actions and keeps the SoC span', () => {
    const list = [interval(0), interval(1), interval(2), lock(3), lock(4), gridCharge(5)];
    const a = plannedActions(list, new Date(T0), 10);
    expect(a).toHaveLength(2);
    expect(a[0]!.start.toISOString()).toBe(iso(3));
    expect(a[0]!.end.toISOString()).toBe(iso(5));
    expect(a[0]!.dischargeLock).toBe(true);
    expect(a[0]!.socFromPct).toBe(52);
    expect(a[0]!.socToPct).toBe(54);
    expect(a[1]!.gridChargeW).toBe(3000);
    expect(a[1]!.socFromPct).toBe(54);
  });
  it('puts the action first, as the headline, and keeps the states as context', () => {
    const a = plannedActions([interval(0), lock(1)], new Date(T0), 10)[0]!;
    expect(a.headline?.key).toBe('planner.battery.hold_for_evening');
    expect(a.reasons.map((r) => r.key)).toEqual([
      'planner.battery.hold_for_evening',
      'planner.battery.discharge_house',
    ]);
  });
  it('starts a new run after intervals without an action', () => {
    const list = [interval(0), lock(1), reserve(2), lock(3)];
    expect(plannedActions(list, new Date(T0), 10)).toHaveLength(2);
  });
  it('does not list an action that is already under way', () => {
    const list = [lock(0), lock(1), lock(2), interval(3), gridCharge(4)];
    const a = plannedActions(list, new Date(T0 + 600_000), 10);
    expect(a).toHaveLength(1);
    expect(a[0]!.headline?.key).toBe('planner.battery.grid_charge');
    // ... but lists the next one although it follows without a gap
    const b = plannedActions([lock(0), gridCharge(1)], new Date(T0), 10);
    expect(b.map((x) => x.headline?.key)).toEqual(['planner.battery.grid_charge']);
  });
  it('skips what is over and respects the limit', () => {
    const list = [interval(0), lock(1), interval(2), gridCharge(3), interval(4), lock(5)];
    expect(plannedActions(list, new Date(T0 + 1_800_000), 10)[0]!.gridChargeW).toBe(3000);
    expect(plannedActions(list, new Date(T0), 2)).toHaveLength(2);
  });
  it('is empty when nothing is planned', () => {
    expect(plannedActions([quiet(0)], new Date(T0), 5)).toEqual([]);
    expect(plannedActions([], new Date(T0), 5)).toEqual([]);
  });
});

describe('currentState', () => {
  it('describes the interval that contains now and how long that holds', () => {
    const list = [reserve(0), reserve(1), reserve(2), interval(3)];
    const c = currentState(list, new Date(T0 + 600_000))!;
    expect(c.kind).toBe('state');
    expect(c.headline?.key).toBe('planner.battery.at_reserve');
    expect(c.until.toISOString()).toBe(iso(3));
    expect(c.socPct).toBe(50);
  });
  it('is an action while one is under way, with the action as the headline', () => {
    const c = currentState([lock(0), lock(1), interval(2)], new Date(T0))!;
    expect(c.kind).toBe('action');
    expect(c.headline?.key).toBe('planner.battery.hold_for_evening');
    expect(c.until.toISOString()).toBe(iso(2));
    expect(c.reasons.map((r) => r.key)).toEqual([
      'planner.battery.hold_for_evening',
      'planner.battery.discharge_house',
    ]);
  });
  it('ends at a gap in the plan', () => {
    const c = currentState([reserve(0), reserve(2)], new Date(T0))!;
    expect(c.until.toISOString()).toBe(iso(1));
  });
  it('is null when the plan has no interval for now', () => {
    expect(currentState([], new Date(T0))).toBeNull();
    expect(currentState([reserve(2)], new Date(T0))).toBeNull();
    expect(currentState([reserve(0)], new Date(T0 + 900_000))).toBeNull();
  });
  it('has no headline for an interval without reasons', () => {
    const c = currentState([interval(0, { reasons: [] })], new Date(T0))!;
    expect(c.headline).toBeNull();
    expect(c.kind).toBe('state');
  });
});

describe('surplusExpected', () => {
  it('is true when any interval expects more solar power than the house needs', () => {
    expect(surplusExpected([interval(0)])).toBe(true);
    const dark = interval(0);
    dark.expected = { ...dark.expected!, pv_p50_w: 100, load_w: 600 };
    expect(surplusExpected([dark])).toBe(false);
    expect(surplusExpected([])).toBe(false);
  });
});

describe('the plan of 2026-11-29 (the finding behind PR 8-C)', () => {
  const intervals = fixture.intervals as unknown as PlanInterval[];
  const now = new Date(fixture.now);
  it('has no planned action: the reserve and an unreachable target are states', () => {
    expect(plannedActions(windowIntervals(view(intervals), 24, now), now, 12)).toEqual([]);
    expect(surplusExpected(intervals)).toBe(false);
  });
  it('shows the reserve as the current state, until the plan ends', () => {
    const c = currentState(intervals, now)!;
    expect(c.kind).toBe('state');
    expect(c.headline?.key).toBe('planner.battery.at_reserve');
    expect(c.until.toISOString()).toBe(new Date('2026-11-30T02:00:00+01:00').toISOString());
    expect(c.reasons.map((r) => r.key)).toContain('planner.battery.target_shortfall');
  });
});

describe('planTotals', () => {
  it('sums energy over the intervals and tracks the SoC range and the cost', () => {
    const list = [
      interval(0, {}, 500),
      interval(1, {
        expected: {
          pv_p50_w: 0,
          load_w: 1000,
          import_w: 1000,
          export_w: 0,
          battery_w: 0,
          soc_pct: 40,
        },
        battery: { grid_charge_max_w: 0 },
      } as Partial<PlanInterval>),
    ];
    const t = planTotals(list);
    expect(t.hours).toBeCloseTo(0.5);
    expect(t.pvKwh).toBeCloseTo(0.5);
    expect(t.importKwh).toBeCloseTo(0.25);
    expect(t.minSocPct).toBe(40);
    expect(t.maxSocPct).toBe(50);
    expect(t.endSocPct).toBe(40);
    expect(t.netCost).toBeCloseTo(0.25 * 0.3);
  });
  it('counts grid charging only where the plan allows it', () => {
    const grid = interval(
      0,
      {
        battery: { charge_from_surplus: false, discharge_lock: false, grid_charge_max_w: 3000 },
        expected: {
          pv_p50_w: 0,
          load_w: 500,
          import_w: 3500,
          export_w: 0,
          battery_w: 3000,
          soc_pct: 60,
        },
      } as Partial<PlanInterval>,
      3000,
    );
    expect(planTotals([grid]).gridChargeKwh).toBeCloseTo(0.75);
  });
});

describe('hasIntervals', () => {
  it('is false for the default plan', () => {
    expect(hasIntervals(null)).toBe(false);
    expect(hasIntervals(view([]))).toBe(false);
    expect(hasIntervals(view([interval(0)]))).toBe(true);
  });
});

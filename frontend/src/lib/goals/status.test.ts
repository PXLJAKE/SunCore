// SPDX-License-Identifier: Apache-2.0
import { describe, expect, it } from 'vitest';
import type { BatterySettings, GoalsConfig, PlanInterval } from '../api/types';
import { activeGoals, goalLimit, oneOffFromForm, presetTimes } from './status';

const NOW = new Date('2026-11-29T12:00:00Z');
const interval = (hour: number, reasons: PlanInterval['reasons']): PlanInterval =>
  ({
    start: new Date(NOW.getTime() + hour * 3_600_000).toISOString(),
    end: new Date(NOW.getTime() + (hour + 0.25) * 3_600_000).toISOString(),
    reasons,
  }) as unknown as PlanInterval;
const goals = (over: Partial<GoalsConfig>): GoalsConfig =>
  ({ schema_version: 2, ...over }) as GoalsConfig;
const AT = '2026-11-29T18:00:00Z';
const SHORT = {
  key: 'planner.battery.target_shortfall',
  args: { goal: 'one_off', planned_pct: 42 },
};

describe('activeGoals', () => {
  it('names no goal where the user set none (state of 2026-11-29)', () => {
    expect(activeGoals(goals({}), null, [interval(1, [])], 50, NOW)).toEqual([]);
  });
  it('judges a one-off goal by the plan', () => {
    const g = goals({ one_off: { soc_pct: 100, at: AT, hold_until: null, allow_grid: false } });
    const due = { key: 'planner.battery.one_off_target', args: {} };
    const status = (reasons: PlanInterval['reasons'], soc = 50) =>
      activeGoals(g, null, [interval(5, reasons)], soc, NOW)[0];
    expect(status([due])?.status).toBe('planned');
    expect(status([due], 100)?.status).toBe('reached');
    expect(status([due, SHORT])).toMatchObject({ status: 'missed', plannedPct: 42 });
    expect(status([])?.status).toBe('far');
    expect(activeGoals(g, null, [], null, NOW)[0]?.status).toBe('unknown');
    expect(activeGoals(g, null, [], null, new Date('2026-11-29T18:00:01Z'))).toEqual([]);
  });
  it('lists the daily target and the full battery', () => {
    const g = goals({ battery_target: { soc_pct: 80, time: '18:00' } });
    const full = { strategy: 'prefer_full' } as BatterySettings;
    expect(activeGoals(g, full, [], null, NOW).map((x) => x.kind)).toEqual(['daily', 'full']);
  });
});

describe('the one-off form', () => {
  const form = {
    soc: 100,
    at: '2026-11-30T08:00',
    hold: true,
    until: '2026-11-30T16:00',
    grid: true,
  };
  it('builds a goal only from values that fit together', () => {
    expect(oneOffFromForm(form, NOW)).toMatchObject({ soc_pct: 100, allow_grid: true });
    expect(oneOffFromForm({ ...form, until: '2026-11-30T07:00' }, NOW)).toBeNull();
    expect(oneOffFromForm({ ...form, until: '2026-12-20T07:00' }, NOW)).toBeNull();
    expect(oneOffFromForm({ ...form, at: '2026-11-28T08:00' }, NOW)).toBeNull();
    expect(oneOffFromForm({ ...form, at: '' }, NOW)).toBeNull();
    expect(oneOffFromForm({ ...form, soc: null }, NOW)).toBeNull();
    expect(oneOffFromForm({ ...form, hold: false, until: '' }, NOW)?.hold_until).toBeNull();
  });
  it('offers times that lie ahead', () => {
    for (const preset of ['today', 'outage'] as const) {
      const late = new Date(2026, 10, 29, 21, 0);
      expect(presetTimes(preset, late).at.getTime()).toBeGreaterThan(late.getTime());
    }
  });
  it('says what keeps SunCore from acting', () => {
    const b = { adapter_template_id: 'x', setpoint_measured: false } as BatterySettings;
    expect(goalLimit(null, 'automatic', true)).toBe('observe');
    expect(goalLimit(b, 'shadow', true)).toBe('shadow');
    expect(goalLimit(b, 'automatic', true)).toBe('unconfirmed');
    expect(goalLimit(b, 'automatic', false)).toBeNull();
  });
});

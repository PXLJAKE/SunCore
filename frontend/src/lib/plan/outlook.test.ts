// SPDX-License-Identifier: Apache-2.0
import { cleanup, render, screen } from '@testing-library/svelte';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { api } from '../api/client';
import type { PlanInterval, RiskView } from '../api/types';
import DayLine from '../components/DayLine.svelte';
import PlanTerms from '../components/PlanTerms.svelte';
import { applyLanguage } from '../i18n/index.svelte';
import { dayOutlook } from './outlook';

beforeEach(() => applyLanguage('en'));
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

const T0 = Date.parse('2026-11-29T20:00:00Z'); // 21:00 in Berlin: three hours to midnight
const at = (h: number): string => new Date(T0 + h * 3_600_000).toISOString();
function hour(n: number, soc: number, key = 'planner.battery.at_reserve'): PlanInterval {
  return {
    start: at(n),
    end: at(n + 1),
    devices: {},
    battery: { charge_from_surplus: true, discharge_lock: false },
    expected: {
      pv_p50_w: 100,
      load_w: 900,
      devices_w: 100,
      import_w: 1000,
      export_w: 0,
      battery_w: 0,
      soc_pct: soc,
      curtail_w: 0,
    },
    reasons: [{ key, args: {} }],
  } as unknown as PlanInterval;
}
const outlook = (intervals: PlanInterval[]) => dayOutlook(intervals, new Date(T0), 'Europe/Berlin');

describe('dayOutlook', () => {
  it("counts only to the site's midnight and names no action when there is none", () => {
    const o = outlook([hour(0, 6), hour(1, 6), hour(2, 6), hour(3, 50), hour(4, 90)]);
    expect(o?.pvKwh).toBeCloseTo(0.3);
    expect(o?.loadKwh).toBeCloseTo(3);
    expect(o?.battery).toEqual({ trend: 'stays', pct: 6 });
    expect(o?.action).toBe('none');
  });
  it('tells the trend of the battery and the first action', () => {
    const o = outlook([hour(0, 60), hour(1, 50), hour(2, 40, 'planner.battery.grid_charge')]);
    expect(o?.battery).toEqual({ trend: 'falls', pct: 40 });
    expect(o?.action).toBe('later');
    expect(o?.at?.toISOString()).toBe(at(2));
    expect(outlook([hour(0, 60, 'planner.battery.grid_charge')])?.action).toBe('now');
  });
  it('is null without an interval of today', () => {
    expect(outlook([])).toBeNull();
    expect(outlook([hour(5, 50)])).toBeNull();
  });
});

describe('DayLine', () => {
  it('is a few plain sentences', () => {
    render(DayLine, { props: { outlook: outlook([hour(0, 6), hour(1, 6)])! } });
    expect(screen.getByTestId('plan-day-line').textContent?.replace(/\s+/g, ' ').trim()).toBe(
      'Rest of today: about 0.2 kWh of sun and 2 kWh of consumption. ' +
        'The battery stays at about 6 %. SunCore does not plan to intervene today.',
    );
  });

  it('does not claim to intervene while SunCore only watches', () => {
    const o = outlook([hour(0, 60, 'planner.battery.grid_charge')])!;
    render(DayLine, { props: { outlook: o, watching: true } });
    expect(screen.getByTestId('plan-day-line').textContent).toMatch(
      /SunCore would intervene right now, but switches nothing\./,
    );
  });
});

describe('PlanTerms', () => {
  it('explains each term with the value that applies now', async () => {
    vi.spyOn(api, 'batteryModel').mockResolvedValue({ floor_pct: 15 } as never);
    render(PlanTerms, {
      props: {
        risk: { risk: 'cautious' } as RiskView,
        lines: { eveningPct: null, morningPct: 40 },
      },
    });
    expect(await screen.findByText('15 %')).toBeTruthy();
    expect(screen.getByText('40 %')).toBeTruthy();
    expect(screen.getByText('none at the moment')).toBeTruthy();
    expect(screen.getByText('cautious')).toBeTruthy();
  });
});

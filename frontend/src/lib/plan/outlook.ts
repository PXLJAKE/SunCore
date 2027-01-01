// SPDX-License-Identifier: Apache-2.0
// The day line above the plan chart: what the plan expects until midnight, as numbers. Pure.
import type { PlanInterval } from '../api/types';
import { currentState, planTotals, plannedActions } from './model';
import { dayInZone } from './zone';

/** A change of the charge below this (percentage points) reads as "stays". */
const STAYS_PCT = 3;

export interface DayOutlook {
  pvKwh: number;
  loadKwh: number;
  battery: { trend: 'stays' | 'rises' | 'falls'; pct: number } | null;
  /** The first time SunCore intervenes: now, later (`at`) or not at all today. */
  action: 'now' | 'later' | 'none';
  at: Date | null;
}

/** The rest of the site's day; `null` when the plan has no interval of it. */
export function dayOutlook(
  intervals: readonly PlanInterval[],
  now: Date,
  zone: string,
): DayOutlook | null {
  const today = dayInZone(now.getTime(), zone);
  const rest = intervals.filter(
    (i) => Date.parse(i.end) > now.getTime() && dayInZone(Date.parse(i.start), zone) === today,
  );
  if (rest.length === 0) return null;
  const totals = planTotals(rest);
  const first = rest[0]?.expected?.soc_pct ?? null;
  const last = totals.endSocPct;
  const change = first == null || last == null ? 0 : last - first;
  const running = currentState(rest, now)?.kind === 'action';
  const next = plannedActions(rest, now, 1)[0] ?? null;
  return {
    pvKwh: totals.pvKwh,
    loadKwh: totals.loadKwh,
    battery:
      last == null
        ? null
        : {
            trend: Math.abs(change) < STAYS_PCT ? 'stays' : change > 0 ? 'rises' : 'falls',
            pct: last,
          },
    action: running ? 'now' : next ? 'later' : 'none',
    at: running ? null : (next?.start ?? null),
  };
}

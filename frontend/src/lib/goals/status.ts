// SPDX-License-Identifier: Apache-2.0
// The goals page: which goals apply now and what the plan says about each. Pure.
import type { MessageArgs } from '../i18n/core';
import type { BatterySettings, GoalsConfig, OneOffGoal, PlanInterval } from '../api/types';

export type GoalStatus = 'reached' | 'planned' | 'missed' | 'far' | 'unknown';

export interface ActiveGoal {
  kind: 'one_off' | 'daily' | 'full';
  socPct: number | null;
  /** When it is due: an instant (one-off) or `HH:MM` (daily). */
  at: Date | string | null;
  until: Date | null;
  status: GoalStatus | null;
  plannedPct: number | null;
  /** The plan's reason why it is out of reach. */
  cause: { key: string; args: MessageArgs } | null;
}

/** The one-off goal while it still counts; an ended one stays stored without effect. */
export function oneOffNow(goals: GoalsConfig | null, now: Date): OneOffGoal | null {
  const goal = goals?.one_off ?? null;
  return goal && Date.parse(goal.hold_until ?? goal.at) > now.getTime() ? goal : null;
}

const SHORTFALL = 'planner.battery.target_shortfall';
const CAUSE = 'planner.battery.shortfall_cause';

function judge(
  goal: 'user_target' | 'one_off',
  keys: readonly string[],
  socPct: number,
  intervals: readonly PlanInterval[],
  soc: number | null,
): Pick<ActiveGoal, 'status' | 'plannedPct' | 'cause'> {
  const none = { plannedPct: null, cause: null };
  const due = intervals.find((i) => i.reasons.some((r) => keys.includes(r.key)));
  if (!due) return { status: intervals.length > 0 ? 'far' : 'unknown', ...none };
  const short = due.reasons.find((r) => r.key === SHORTFALL && r.args?.goal === goal);
  if (short) {
    const planned = Number(short.args?.planned_pct);
    const cause = due.reasons.find((r) => r.key === CAUSE);
    return {
      status: 'missed',
      plannedPct: Number.isFinite(planned) ? planned : null,
      cause: cause ? { key: cause.key, args: cause.args ?? {} } : null,
    };
  }
  // A daily target lies ahead again every day: being above it now says nothing about then.
  const reached = goal === 'one_off' && soc !== null && soc >= socPct - 0.5;
  return { status: reached ? 'reached' : 'planned', ...none };
}

export function activeGoals(
  goals: GoalsConfig | null,
  battery: BatterySettings | null,
  intervals: readonly PlanInterval[],
  soc: number | null,
  now: Date,
): ActiveGoal[] {
  const rest = intervals.filter((i) => Date.parse(i.end) > now.getTime());
  const out: ActiveGoal[] = [];
  const once = oneOffNow(goals, now);
  if (once) {
    const at = new Date(once.at);
    const keys = at > now ? ['planner.battery.one_off_target'] : ['planner.battery.one_off_hold'];
    out.push({
      kind: 'one_off',
      socPct: once.soc_pct,
      at,
      until: once.hold_until ? new Date(once.hold_until) : null,
      ...judge('one_off', keys, once.soc_pct, rest, soc),
    });
  }
  const daily = goals?.battery_target;
  if (daily) {
    out.push({
      kind: 'daily',
      socPct: daily.soc_pct,
      at: daily.time,
      until: null,
      ...judge('user_target', ['planner.battery.user_target'], daily.soc_pct, rest, soc),
    });
  }
  if (battery?.strategy === 'prefer_full') {
    out.push({
      kind: 'full',
      socPct: null,
      at: null,
      until: null,
      status: null,
      plannedPct: null,
      cause: null,
    });
  }
  return out;
}

/** What keeps SunCore from acting on a one-off goal by itself; `null` = nothing. */
export function goalLimit(
  battery: BatterySettings | null,
  mode: 'shadow' | 'assisted' | 'automatic' | null,
  allowGrid: boolean,
): 'observe' | 'shadow' | 'assisted' | 'unconfirmed' | null {
  if (!battery?.adapter_template_id) return 'observe';
  if (mode === 'shadow' || mode === 'assisted') return mode;
  return allowGrid && !battery.setpoint_measured ? 'unconfirmed' : null;
}

export type OneOffPreset = 'today' | 'outage';

/** What the two buttons fill in: full by 18:00 today (or in 4 h), or by 8:00 tomorrow and kept
 * until 16:00. */
export function presetTimes(preset: OneOffPreset, now: Date): { at: Date; until: Date | null } {
  const at = new Date(now);
  if (preset === 'today') {
    at.setHours(18, 0, 0, 0);
    return { at: at > now ? at : new Date(now.getTime() + 4 * 3_600_000), until: null };
  }
  at.setDate(at.getDate() + 1);
  at.setHours(8, 0, 0, 0);
  const until = new Date(at);
  until.setHours(16);
  return { at, until };
}

const WEEK_MS = 7 * 24 * 3_600_000;

/** The goal of the form, or `null` when the values do not fit together. */
export function oneOffFromForm(
  f: { soc: number | null; at: string; hold: boolean; until: string; grid: boolean },
  now: Date,
): OneOffGoal | null {
  const at = new Date(f.at).getTime();
  const until = f.hold ? new Date(f.until).getTime() : null;
  if (f.soc === null || f.soc < 1 || f.soc > 100 || !(at > now.getTime())) return null;
  if (until !== null && !(until > at && until <= at + WEEK_MS)) return null;
  return {
    soc_pct: f.soc,
    at: new Date(at).toISOString(),
    hold_until: until === null ? null : new Date(until).toISOString(),
    allow_grid: f.grid,
  };
}

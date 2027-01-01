// SPDX-License-Identifier: Apache-2.0
// Pure helpers that turn the control state into what the cards show.
import type { Decision, DeviceControlState, OperatingMode, Reason } from '../api/types';

export const MODE_ORDER: readonly OperatingMode[] = ['shadow', 'assisted', 'automatic'];

const startOfDay = (d: Date): number =>
  new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime();

/** Whether a hold ends today, tomorrow or later (calendar days in the user's time zone). */
export function holdDay(until: Date, now: Date): 'today' | 'tomorrow' | 'later' {
  const days = Math.round((startOfDay(until) - startOfDay(now)) / 86_400_000);
  if (days <= 0) return 'today';
  return days === 1 ? 'tomorrow' : 'later';
}

/** Whole seconds until `expiresAt` (never negative); `null` when the proposal does not expire. */
export function secondsLeft(expiresAt: string | null | undefined, now: number): number | null {
  if (!expiresAt) return null;
  const ms = Date.parse(expiresAt) - now;
  return Number.isNaN(ms) ? null : Math.max(0, Math.ceil(ms / 1000));
}

/** `m:ss` for a countdown. */
export function clock(seconds: number): string {
  const m = Math.floor(seconds / 60);
  const s = seconds % 60;
  return `${m}:${String(s).padStart(2, '0')}`;
}

export type StateView =
  | { kind: 'unknown' }
  | { kind: 'on' | 'off' }
  | { kind: 'step'; step: number }
  | { kind: 'level'; value: number }
  | { kind: 'setpoint'; setpoint: number; base: number | null };

/** What to say about the device's observed state (set-point vs base for shifted climates). */
export function stateView(d: DeviceControlState): StateView {
  const s = d.state;
  if (!s) return { kind: 'unknown' };
  if (s.setpoint_c != null && d.kind === 'climate' && s.on) {
    return { kind: 'setpoint', setpoint: s.setpoint_c, base: d.base_setpoint_c };
  }
  if (s.step != null && s.on !== false) return { kind: 'step', step: s.step };
  // An adjustable load at level 0 draws nothing: it is off (not "Level 0 W", which reads as power).
  if (s.value != null && d.kind === 'number_load') {
    return s.value === 0 ? { kind: 'off' } : { kind: 'level', value: s.value };
  }
  if (s.on == null) return { kind: 'unknown' };
  return { kind: s.on ? 'on' : 'off' };
}

/** Device id -> name, to label decisions and proposals; `extra` adds assets such as the battery. */
export function nameMap(
  devices: readonly Pick<DeviceControlState, 'device_id' | 'name'>[],
  extra: Iterable<readonly [string, string]> = [],
): Map<string, string> {
  return new Map<string, string>([...devices.map((d) => [d.device_id, d.name] as const), ...extra]);
}

/** Proposals that can still be confirmed (oldest first, as the server sends them). */
export const openProposals = (proposals: readonly Decision[], now: number): Decision[] =>
  proposals.filter((p) => secondsLeft(p.expires_at, now) !== 0);

/**
 * Power a device is only assumed to draw in shadow or assisted mode (the controller's virtual
 * level is above what the sensors see). The API has no split, so it is derived here:
 * `committed_w` is `max(real, virtual)` for such devices.
 */
export function virtualDraw(d: DeviceControlState): number {
  if (d.effective_mode === 'automatic') return 0;
  // Like the controller: a device that is not seen as on, or whose estimate cannot be trusted,
  // really draws nothing, so its whole planned level only "would run".
  const trusted = d.estimate?.quality === 'ok' || d.estimate?.quality === 'stale';
  if (d.state?.on === false || !trusted) return Math.max(0, d.committed_w ?? 0);
  const extra = (d.committed_w ?? 0) - (d.estimate?.value_w ?? 0);
  return extra > Math.max(50, d.estimate?.uncertainty_w ?? 0) ? extra : 0;
}

/** What the allocation counts, split into power that really runs and power that only "would" run. */
export function allocationSplit(
  allocatedW: number,
  devices: readonly DeviceControlState[],
): { running: number; wouldRun: number } {
  const wouldRun = devices.reduce((sum, d) => sum + virtualDraw(d), 0);
  return { running: Math.max(0, allocatedW - wouldRun), wouldRun };
}

export type Quality = 'ok' | 'stale' | 'unavailable' | 'invalid';
/** Catalogue key for a value of bad quality, `null` when the value can be trusted. */
export function qualityKey(
  q: Quality | undefined | null,
): 'quality.stale' | 'quality.unavailable' | 'quality.invalid' | null {
  if (q === 'stale') return 'quality.stale';
  if (q === 'unavailable') return 'quality.unavailable';
  if (q === 'invalid') return 'quality.invalid';
  return null;
}

/** Catalogue keys of the operating modes: full name and the short label of a mode switch. */
export const MODE_KEY = {
  shadow: 'mode.shadow',
  assisted: 'mode.assisted',
  automatic: 'mode.automatic',
} as const satisfies Record<OperatingMode, string>;
export const MODE_SHORT_KEY = {
  shadow: 'mode.short.shadow',
  assisted: 'mode.short.assisted',
  automatic: 'mode.short.automatic',
} as const satisfies Record<OperatingMode, string>;

const reasonId = (r: Reason): string => `${r.key}\u0000${JSON.stringify(r.args ?? {})}`;

/**
 * Splits the reasons of a short decision list into those every entry carries (same key and
 * arguments, e.g. "Shadow mode: calculated only") and the rest per entry, so the shared note is
 * shown once instead of on every line. With fewer than two entries nothing is shared.
 */
export function splitSharedReasons(decisions: readonly Decision[]): {
  shared: Reason[];
  own: Reason[][];
} {
  const first = decisions[0];
  if (decisions.length < 2 || !first) {
    return { shared: [], own: decisions.map((d) => [...d.reasons]) };
  }
  const common = new Set(first.reasons.map(reasonId));
  for (const d of decisions.slice(1)) {
    const ids = new Set(d.reasons.map(reasonId));
    for (const id of common) if (!ids.has(id)) common.delete(id);
  }
  return {
    shared: first.reasons.filter((r) => common.has(reasonId(r))),
    own: decisions.map((d) => d.reasons.filter((r) => !common.has(reasonId(r)))),
  };
}

/**
 * Why SunCore does nothing with this device right now, for the one line on its card: it only
 * watches, or the controller's first reason. `null` when it is at work, or when a badge on the
 * card already says so (paused, emergency stop, controlled by hand, waiting for the release).
 */
export function idleReason(d: DeviceControlState): Reason | null {
  if (d.paused || d.held || d.release_pending) return null;
  if (d.effective_mode === 'shadow') return { key: 'card.idle.shadow', args: {} };
  if (d.under_control) return null;
  return d.reasons[0] ?? null;
}

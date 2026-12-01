// SPDX-License-Identifier: Apache-2.0
// What a view sees of the plan store's clock (runes need a `.svelte.ts` file).
import { flushSync } from 'svelte';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { planApi } from '../api/client';
import type { PlanInterval, PlanStatus, PlanView } from '../api/types';
import { currentState, windowIntervals } from '../plan/model';
import { PlanStore } from './plan.svelte';

const quarter = (start: string, end: string): PlanInterval =>
  ({ start, end, reasons: [{ key: 'plan.reason.battery_covers_load', args: {} }] }) as PlanInterval;
const viewAt = (generated_at: string, intervals: PlanInterval[]): PlanView =>
  ({ generated_at, plan: { intervals } }) as unknown as PlanView;

let store: PlanStore;
beforeEach(() => {
  store = new PlanStore();
  vi.useFakeTimers();
  vi.spyOn(planApi, 'status').mockResolvedValue({ running: false } as unknown as PlanStatus);
});
afterEach(() => {
  store.stopClock();
  vi.useRealTimers();
  vi.restoreAllMocks();
});

describe('PlanStore clock in a view', () => {
  it('finds the current interval of a plan that arrived after the last minute tick', async () => {
    vi.setSystemTime(new Date('2026-06-21T19:29:40Z'));
    vi.spyOn(planApi, 'plan').mockResolvedValue(
      viewAt('2026-06-21T19:29:40Z', [quarter('2026-06-21T19:15:00Z', '2026-06-21T19:30:00Z')]),
    );
    await store.refresh();

    let current: ReturnType<typeof currentState> = null;
    const stop = $effect.root(() => {
      const now = $derived(new Date(store.nowMs));
      $effect(() => {
        current = currentState(windowIntervals(store.view, 24, now), now);
      });
    });
    flushSync();
    expect(current).not.toBeNull();

    // 25 s later the next plan starts at the quarter hour just begun; the minute tick is not due.
    vi.advanceTimersByTime(25_000);
    vi.spyOn(planApi, 'plan').mockResolvedValue(
      viewAt('2026-06-21T19:30:05Z', [quarter('2026-06-21T19:30:00Z', '2026-06-21T19:45:00Z')]),
    );
    await store.refresh();
    flushSync();
    expect(current).not.toBeNull();
    expect(current!.until.toISOString()).toBe('2026-06-21T19:45:00.000Z');
    stop();
  });
});

// SPDX-License-Identifier: Apache-2.0
import { afterEach, describe, expect, it, vi } from 'vitest';
import { planApi } from '../api/client';
import { historyApi } from '../api/history';
import type { HistorySummary, PriceReport } from '../api/types';
import { DAY_MS, PRICE_MS, TodayStore } from './today.svelte';

const report = (over: Partial<PriceReport> = {}): PriceReport =>
  ({
    formula_missing: false,
    slots: [{ start: '2027-01-01T00:00:00Z', import_price: 0.3441, export_price: 0.0727 }],
    ...over,
  }) as PriceReport;
const day = { key: '2027-01-01' } as HistorySummary;

afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
});

describe('TodayStore', () => {
  it('reads the price every minute and the day every five', async () => {
    vi.useFakeTimers({ now: 1_800_000_000_000 });
    const prices = vi.spyOn(planApi, 'prices').mockResolvedValue(report());
    const summary = vi.spyOn(historyApi, 'summary').mockResolvedValue(day);
    const store = new TodayStore();
    const stop = store.start();
    await vi.advanceTimersByTimeAsync(PRICE_MS);
    expect(store.price?.import_price).toBe(0.3441);
    await vi.waitFor(() => expect(store.day).toEqual(day));
    expect(summary).toHaveBeenCalledTimes(1);
    await vi.advanceTimersByTimeAsync(DAY_MS);
    expect(summary).toHaveBeenCalledTimes(2);
    const calls = prices.mock.calls.length;
    stop();
    await vi.advanceTimersByTimeAsync(DAY_MS);
    expect(prices).toHaveBeenCalledTimes(calls);
  });

  it('shows no price without an end price or after a failed read', async () => {
    vi.spyOn(historyApi, 'summary').mockRejectedValue(new Error('x'));
    const prices = vi.spyOn(planApi, 'prices').mockResolvedValue(report());
    const store = new TodayStore();
    await store.refresh();
    expect(store.price).not.toBeNull();
    prices.mockResolvedValue(report({ formula_missing: true }));
    await store.refresh();
    expect(store.price).toBeNull();
    prices.mockRejectedValue(new Error('404'));
    await store.refresh();
    expect(store.price).toBeNull();
    expect(store.day).toBeNull();
  });
});

// SPDX-License-Identifier: Apache-2.0
// What the "Energy now" card shows next to the live values: the price of this quarter hour and
// today's figures. Polled while the page is visible; a failed read keeps nothing stale on screen.
import { planApi } from '../api/client';
import type { HistorySummary, PriceReport } from '../api/types';

/** The price changes on the quarter hour: a minute is late enough. */
export const PRICE_MS = 60_000;
/** The day is computed from the recorded quarter hours, so more often shows nothing new. */
export const DAY_MS = 5 * 60_000;

/** Right after a start the first prices are still on their way: no notice without an error. */
const MISSING_GRACE_MS = 15 * 60_000;

export interface MissingPrices {
  since: string;
  error: PriceReport['freshness']['last_error'];
}

export class TodayStore {
  price = $state.raw<PriceReport['slots'][number] | null>(null);
  /** Since when the tariff has no price for the present, and why; `null` while it has one. */
  missing = $state.raw<MissingPrices | null>(null);
  day = $state.raw<HistorySummary | null>(null);
  private dayAt = 0;

  async refresh(now = Date.now()): Promise<void> {
    const wantsDay = now - this.dayAt >= DAY_MS;
    if (wantsDay) this.dayAt = now;
    await Promise.all([this.loadPrice(), wantsDay ? this.loadDay() : undefined]);
  }

  /** Poll until the returned function is called. */
  start(): () => void {
    const tick = (): void => {
      if (document.visibilityState !== 'hidden') void this.refresh();
    };
    this.dayAt = 0;
    tick();
    const timer = setInterval(tick, PRICE_MS);
    document.addEventListener('visibilitychange', tick);
    return () => {
      clearInterval(timer);
      document.removeEventListener('visibilitychange', tick);
    };
  }

  async loadPrice(): Promise<void> {
    try {
      const report = await planApi.prices(1);
      // A bare spot price is not what the user pays: show nothing instead.
      this.price = report.formula_missing ? null : (report.slots[0] ?? null);
      const { missing_since: since, last_error: error } = report.freshness;
      const late = since != null && Date.now() - Date.parse(since) > MISSING_GRACE_MS;
      this.missing = since && (error || late) ? { since, error } : null;
    } catch {
      this.price = null;
      this.missing = null; // no tariff, or no connection: neither is "no prices"
    }
  }

  private async loadDay(): Promise<void> {
    try {
      const { historyApi } = await import('../api/history');
      this.day = await historyApi.summary({ period: 'day' });
    } catch {
      this.day = null;
    }
  }
}

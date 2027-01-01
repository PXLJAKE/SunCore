<!-- SPDX-License-Identifier: Apache-2.0 -->
<script lang="ts">
  // Today's energy and money in the "Energy now" card (loaded on demand).
  import type { HistorySummary } from '../api/types';
  import { t, tNumber, type MessageKey } from '../i18n/index.svelte';

  interface Props {
    day: HistorySummary;
    hasBattery: boolean;
  }
  let { day, hasBattery }: Props = $props();

  const e = $derived(day.energy);
  const c = $derived(day.cost);
  const wh = (v: number): string =>
    t('unit.kwh', { value: tNumber(v / 1000, { maximumFractionDigits: 1 }) });
  const money = (v: number | null): string =>
    v == null || !c.currency
      ? '–'
      : t('history.money', {
          value: tNumber(v, { minimumFractionDigits: 2, maximumFractionDigits: 2 }),
          currency: c.currency,
        });

  const rows = $derived<{ id: string; label: MessageKey; value: string; tone: string }[]>([
    { id: 'house', label: 'today.house', value: wh(e.house_wh), tone: 'house' },
    { id: 'pv', label: 'today.pv', value: wh(e.pv_wh), tone: 'pv' },
    { id: 'import', label: 'today.import', value: wh(e.import_wh), tone: 'grid-in' },
    { id: 'export', label: 'today.export', value: wh(e.export_wh), tone: 'grid-out' },
    ...(hasBattery
      ? [
          {
            id: 'charge',
            label: 'today.charge' as const,
            value: wh(e.charge_wh),
            tone: 'bat-in',
          },
          {
            id: 'discharge',
            label: 'today.discharge' as const,
            value: wh(e.discharge_wh),
            tone: 'bat-out',
          },
        ]
      : []),
    { id: 'savings', label: 'today.savings', value: money(c.savings_total), tone: '' },
    { id: 'revenue', label: 'today.revenue', value: money(c.export_revenue), tone: '' },
  ]);
</script>

<section class="today" aria-labelledby="today-title" data-testid="today">
  <h4 id="today-title" class="kicker">{t('today.title')}</h4>
  <dl>
    {#each rows as r (r.id)}
      <div data-testid="today-{r.id}">
        <dt>
          {#if r.tone}<span class="dot" style:--tone="var(--sc-energy-{r.tone})" aria-hidden="true"
            ></span>{/if}{t(r.label)}
        </dt>
        <dd>{r.value}</dd>
      </div>
    {/each}
  </dl>
</section>

<style>
  .today {
    display: grid;
    gap: var(--sc-space-2);
  }
  dl {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(min(100%, 11rem), 1fr));
    gap: var(--sc-space-1) var(--sc-space-5);
    margin: 0;
  }
  dl > div {
    display: flex;
    flex-wrap: wrap;
    justify-content: space-between;
    align-items: baseline;
    gap: var(--sc-space-2);
    padding: 2px 0;
    border-bottom: 1px solid var(--sc-outline);
  }
  dt {
    color: var(--sc-text-muted);
    font-size: var(--sc-font-sm);
  }
  dd {
    margin: 0;
    font-weight: var(--sc-weight-strong);
    font-variant-numeric: tabular-nums;
    white-space: nowrap;
  }
  .dot {
    display: inline-block;
    width: 8px;
    height: 8px;
    margin-inline-end: var(--sc-space-2);
    border-radius: 50%;
    background: var(--tone);
  }
</style>

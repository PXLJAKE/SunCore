<!-- SPDX-License-Identifier: Apache-2.0 -->
<script module lang="ts">
  /** One line of the tooltip; `null` shows a dash. */
  export interface TipRow {
    label: string;
    color: string;
    measured?: string | null;
    planned?: string | null;
    /** A second, quiet line under the label. */
    note?: string;
  }
  export interface TipGroup {
    rows: TipRow[];
  }
</script>

<script lang="ts">
  // The tooltip of the plan chart: a small table with the colours of the chart, measured and
  // planned side by side, and the most important reasons below.
  import type { Reason } from '../api/types';
  import { t } from '../i18n/index.svelte';
  import ReasonList from './ReasonList.svelte';

  interface Props {
    title: string;
    groups: readonly TipGroup[];
    hasMeasured: boolean;
    hasPlan: boolean;
    reasons: readonly Reason[];
  }
  let { title, groups, hasMeasured, hasPlan, reasons }: Props = $props();

  /** More would bury the values again. */
  const MAX_REASONS = 2;
  const shown = $derived(reasons.slice(0, MAX_REASONS));
  const more = $derived(reasons.length - shown.length);
</script>

<div class="tip" data-testid="plan-tooltip">
  <table>
    <thead>
      <tr>
        <th scope="col" class="title">{title}</th>
        {#if hasMeasured}<th scope="col">{t('plan.tt.actual')}</th>{/if}
        {#if hasPlan}<th scope="col">{t('plan.tt.planned')}</th>{/if}
      </tr>
    </thead>
    {#each groups as g, i (i)}
      <tbody>
        {#each g.rows as r (r.label)}
          <tr>
            <th scope="row">
              <span class="sw" style:--c={r.color} aria-hidden="true"></span>{r.label}
              {#if r.note}<small>{r.note}</small>{/if}
            </th>
            {#if hasMeasured}<td>{r.measured ?? '–'}</td>{/if}
            {#if hasPlan}<td class:quiet={hasMeasured}>{r.planned ?? '–'}</td>{/if}
          </tr>
        {/each}
      </tbody>
    {/each}
  </table>
  {#if !hasPlan}<p class="quiet">{t('plan.tt.no_plan')}</p>{/if}
  {#if shown.length > 0}
    <div class="why">
      <strong>{t('plan.tt.why')}</strong>
      <ReasonList reasons={shown} />
      {#if more > 0}<p class="quiet">{t('plan.tt.more', { count: more })}</p>{/if}
    </div>
  {/if}
</div>

<style>
  .tip {
    display: grid;
    gap: var(--sc-space-2);
    font-size: var(--sc-font-sm);
  }
  table {
    border-collapse: collapse;
    width: 100%;
  }
  th,
  td {
    padding: 1px 0;
    vertical-align: top;
  }
  th {
    font-weight: normal;
    text-align: start;
  }
  td,
  thead th + th {
    padding-inline-start: var(--sc-space-4);
    text-align: end;
    white-space: nowrap;
  }
  td {
    font-weight: var(--sc-weight-strong);
    font-variant-numeric: tabular-nums;
  }
  thead th {
    padding-bottom: var(--sc-space-1);
    color: var(--sc-text-muted);
    font-size: var(--sc-font-xs);
  }
  .title {
    color: var(--sc-text);
    font-size: var(--sc-font-sm);
    font-weight: var(--sc-weight-strong);
    white-space: nowrap;
  }
  tbody tr:first-child > * {
    border-top: 1px solid var(--sc-outline);
    padding-top: var(--sc-space-1);
  }
  tbody tr:last-child > * {
    padding-bottom: var(--sc-space-1);
  }
  .sw {
    display: inline-block;
    width: 10px;
    height: 10px;
    margin-inline-end: var(--sc-space-2);
    border-radius: 2px;
    background: var(--c);
  }
  small {
    display: block;
    padding-inline-start: 18px;
    color: var(--sc-text-muted);
  }
  .quiet {
    margin: 0;
    color: var(--sc-text-muted);
    font-weight: normal;
  }
</style>

<!-- SPDX-License-Identifier: Apache-2.0 -->
<script lang="ts">
  // The technical terms of the plan, each with one sentence and the value that applies now.
  import { onMount } from 'svelte';
  import { api } from '../api/client';
  import type { RiskView } from '../api/types';
  import { t, tPercent, type MessageKey } from '../i18n/index.svelte';
  import type { TargetLines } from '../plan/model';
  import Disclosure from '../ui/Disclosure.svelte';

  interface Props {
    risk: RiskView;
    lines: TargetLines;
  }
  let { risk, lines }: Props = $props();

  const LEVEL: Record<RiskView['risk'], MessageKey> = {
    cautious: 'plan.term.risk.cautious',
    balanced: 'plan.term.risk.balanced',
    bold: 'plan.term.risk.bold',
  };
  let floorPct = $state<number | null>(null);
  onMount(() => {
    void api
      .batteryModel()
      .then((view) => (floorPct = view.floor_pct))
      .catch(() => undefined);
  });

  const pct = (value: number | null): string =>
    value == null ? t('plan.term.no_value') : tPercent(value);
  const terms = $derived([
    { id: 'reserve', value: pct(floorPct) },
    { id: 'evening', value: pct(lines.eveningPct) },
    { id: 'morning', value: pct(lines.morningPct) },
    { id: 'risk', value: t(LEVEL[risk.risk]) },
  ] as const);
</script>

<Disclosure summary={t('plan.term.title')} testid="plan-terms">
  <dl>
    {#each terms as term (term.id)}
      <div>
        <dt>{t(`plan.term.${term.id}`)}: <span>{term.value}</span></dt>
        <dd>{t(`plan.term.${term.id}_hint`)}</dd>
      </div>
    {/each}
  </dl>
  <a href="#/settings">{t('plan.term.change')}</a>
</Disclosure>

<style>
  dl {
    display: grid;
    gap: var(--sc-space-3);
    margin: 0;
  }
  dt {
    font-weight: var(--sc-weight-strong);
  }
  dt span {
    font-variant-numeric: tabular-nums;
  }
  dd {
    margin: 0;
    color: var(--sc-text-muted);
    font-size: var(--sc-font-sm);
  }
  a {
    display: inline-flex;
    align-items: center;
    min-height: var(--sc-target);
  }
</style>

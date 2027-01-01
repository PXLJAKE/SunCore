<!-- SPDX-License-Identifier: Apache-2.0 -->
<script lang="ts">
  import { t, tNumber, tPercent, tTime } from '../i18n/index.svelte';
  import type { DayOutlook } from '../plan/outlook';

  interface Props {
    outlook: DayOutlook;
    /** Shadow mode, or no battery control at all: the plan is worked out, nothing is switched. */
    watching?: boolean;
  }
  let { outlook, watching = false }: Props = $props();

  const action = $derived(
    watching && outlook.action !== 'none' ? (`would_${outlook.action}` as const) : outlook.action,
  );
  const kwh = (value: number): string => tNumber(value, { maximumFractionDigits: 1 });
</script>

<p class="day" data-testid="plan-day-line" data-action={outlook.action}>
  {t('plan.today.energy', { pv: kwh(outlook.pvKwh), load: kwh(outlook.loadKwh) })}
  {#if outlook.battery}
    {t('plan.today.battery', {
      trend: outlook.battery.trend,
      soc: tPercent(outlook.battery.pct),
    })}
  {/if}
  {t('plan.today.action', {
    action,
    time: outlook.at ? tTime(outlook.at) : '',
  })}
</p>

<style>
  .day {
    margin: 0;
    max-width: 60rem;
    font-size: var(--sc-font-md);
  }
</style>

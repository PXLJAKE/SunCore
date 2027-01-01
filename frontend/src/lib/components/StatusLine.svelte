<!-- SPDX-License-Identifier: Apache-2.0 -->
<script lang="ts">
  // One line on top of "Now": is everything there that SunCore needs, and does it act?
  import type { ControlState, PlanView } from '../api/types';
  import { t } from '../i18n/index.svelte';
  import type { LinkStatus } from '../stores/live.svelte';
  import Chip, { type ChipTone } from '../ui/Chip.svelte';

  interface Props {
    link: LinkStatus;
    control: ControlState | null;
    plan: PlanView | null;
    pricesMissing: boolean;
  }
  let { link, control, plan, pricesMissing }: Props = $props();

  const NO_FORECAST = 'planner.input.no_pv_forecast';
  const connected = $derived(link === 'live' || link === 'degraded');
  const mode = $derived(control?.global_mode ?? 'shadow');
  const forecast = $derived(!plan?.plan.reasons.some((r) => r.key === NO_FORECAST));
  // During an emergency stop every device is paused: the red banner says it once.
  const paused = $derived(
    control?.emergency_stop ? 0 : (control?.devices.filter((d) => d.paused).length ?? 0),
  );
  const tone = (ok: boolean): ChipTone => (ok ? 'ok' : 'warn');
</script>

<ul class="line" aria-label={t('now.status')} data-testid="status-line">
  {#if link !== 'connecting'}
    <li><Chip tone={tone(connected)}>{t('now.status.ha', { ok: String(connected) })}</Chip></li>
  {/if}
  {#if control?.emergency_stop}
    <li><Chip tone="error">{t('estop.active')}</Chip></li>
  {:else if control}
    <li>
      <Chip tone={mode === 'shadow' ? 'info' : 'ok'}>{t('now.status.mode', { mode })}</Chip>
    </li>
  {/if}
  {#if plan}
    <li>
      <Chip tone={tone(!pricesMissing)}
        >{t('now.status.prices', { ok: String(!pricesMissing) })}</Chip
      >
    </li>
    <li><Chip tone={tone(forecast)}>{t('now.status.forecast', { ok: String(forecast) })}</Chip></li>
  {/if}
  {#if paused > 0}
    <li><Chip tone="warn">{t('now.status.paused', { count: paused })}</Chip></li>
  {/if}
</ul>

<style>
  .line {
    display: flex;
    flex-wrap: wrap;
    gap: var(--sc-space-2);
    margin: 0;
    padding: 0;
    list-style: none;
  }
</style>

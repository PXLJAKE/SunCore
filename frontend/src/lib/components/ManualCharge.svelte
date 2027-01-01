<!-- SPDX-License-Identifier: Apache-2.0 -->
<script lang="ts">
  // The user's own charge from the grid (ADR-0024): power, target and end time, no plan needed.
  import type { BatteryControlState } from '../api/types';
  import { parseDeadline, toLocalInput } from '../flex/present';
  import { t, tDynamic, tPercent, tPower, tTime } from '../i18n/index.svelte';
  import { BATTERY_SCOPE, control } from '../stores/control.svelte';
  import Disclosure from '../ui/Disclosure.svelte';
  import NumberField from './NumberField.svelte';

  interface Props {
    battery: BatteryControlState;
  }
  let { battery }: Props = $props();

  const uid = $props.id();
  const DEFAULT_HOURS = 4;
  const UNIT = { w: 'W', pct: '%' } as const;

  let power = $state<number | null>(3000);
  let target = $state<number | null>(80);
  let until = $state(toLocalInput(new Date(Date.now() + DEFAULT_HOURS * 3_600_000)));
  let invalid = $state(false);

  const busy = $derived(control.busy[BATTERY_SCOPE] ?? false);
  const charge = $derived(battery.manual_charge ?? null);
  const refusal = $derived(battery.manual_charge_refusal ?? null);
  const ended = $derived(battery.manual_charge_ended ?? null);
  const handsOver = $derived(battery.capabilities.includes('max_soc'));
  const hasFallback = $derived(battery.capabilities.includes('hardware_fallback'));

  async function start(event: SubmitEvent): Promise<void> {
    event.preventDefault();
    const end = parseDeadline(until, new Date());
    invalid =
      !end.ok || power === null || power < 100 || target === null || target < 1 || target > 100;
    if (invalid || !end.ok || power === null || target === null) return;
    await control.startBatteryCharge({ power_w: power, target_soc_pct: target, until: end.iso });
  }
</script>

{#snippet handover()}
  {#if !hasFallback}
    <p class="hint" data-testid="manual-charge-handover">
      {t(handsOver ? 'bcard.manual.handover' : 'bcard.manual.no_handover')}
    </p>
  {/if}
{/snippet}

<section class="manual" aria-label={t('bcard.manual.title')} data-testid="manual-charge">
  {#if charge}
    <h4>{t('bcard.manual.title')}</h4>
    <p role="status" data-testid="manual-charge-running">
      {t('bcard.manual.running', {
        power: tPower(charge.power_w),
        target: tPercent(charge.target_soc_pct),
        until: tTime(new Date(charge.until)),
      })}
    </p>
    <div>
      <button
        type="button"
        class="btn small secondary"
        disabled={busy}
        data-testid="manual-charge-stop"
        onclick={() => void control.cancelBatteryCharge()}>{t('bcard.manual.stop')}</button
      >
    </div>
    {@render handover()}
  {:else}
    {#if ended}
      <p class="hint" data-testid="manual-charge-ended">
        {tDynamic(ended.key, ended.args, 'reason.unknown')}
      </p>
    {/if}
    <!-- Used now and then: the form opens on demand and leaves the card short. -->
    <Disclosure summary={t('bcard.manual.title')} testid="manual-charge-open">
      <form onsubmit={start} novalidate data-testid="manual-charge-form">
        <div class="cols">
          <NumberField
            label={t('bcard.manual.power')}
            bind:value={power}
            unit={UNIT.w}
            min={100}
            step={100}
          />
          <NumberField
            label={t('bcard.manual.target')}
            bind:value={target}
            unit={UNIT.pct}
            min={1}
            max={100}
            step={1}
          />
          <div class="field">
            <label for="{uid}-until">{t('bcard.manual.until')}</label>
            <input id="{uid}-until" class="input" type="datetime-local" bind:value={until} />
          </div>
        </div>
        {#if invalid}
          <p class="err" role="alert" data-testid="manual-charge-invalid">
            {t('bcard.manual.invalid')}
          </p>
        {/if}
        {#if refusal}
          <p class="hint" data-testid="manual-charge-refusal">
            {tDynamic(refusal.key, refusal.args, 'reason.unknown')}
          </p>
        {/if}
        <div>
          <button
            type="submit"
            class="btn small"
            disabled={busy || refusal !== null}
            data-testid="manual-charge-start">{t('bcard.manual.start')}</button
          >
        </div>
      </form>
      {#if battery.effective_mode === 'assisted'}
        <p class="hint">{t('bcard.manual.assisted')}</p>
      {/if}
      {@render handover()}
    </Disclosure>
  {/if}
</section>

<style>
  .manual,
  form {
    display: grid;
    gap: var(--sc-space-2);
  }
  h4,
  p {
    margin: 0;
  }
  .cols {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(10rem, 1fr));
    gap: var(--sc-space-3);
  }
  .field {
    display: grid;
    gap: var(--sc-space-1);
    align-content: start;
  }
  .err {
    color: var(--sc-error);
  }
</style>

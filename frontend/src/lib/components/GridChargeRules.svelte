<!-- SPDX-License-Identifier: Apache-2.0 -->
<!-- Power, price level and weekly schedule of grid charging. Shared by step 8 and the goals page. -->
<script lang="ts">
  import { t } from '../i18n/index.svelte';
  import { wizard } from '../stores/wizard.svelte';
  import { NIGHT_SCHEDULE } from '../wizard/goalsForm';
  import { emptyWindow, scheduleFromApi } from '../wizard/scheduleForm';
  import NumberField from './NumberField.svelte';
  import WindowFields from './WindowFields.svelte';

  const UNIT = { w: 'W' } as const;
  const currency = $derived(wizard.region.currency || '');
</script>

<NumberField
  label={t('gc.max_power')}
  bind:value={wizard.battery.gridChargeMaxPowerW}
  unit={UNIT.w}
  min={1}
  step={100}
  hint={t('gc.max_power_hint')}
/>
<NumberField
  label={t('gc.max_price', { currency })}
  bind:value={wizard.battery.gridChargeMaxPrice}
  min={-10}
  max={100}
  step={0.001}
  hint={t('gc.max_price_hint')}
/>
<div class="stack" data-testid="gc-schedule">
  <h4>{t('gc.schedule')}</h4>
  <p class="hint">{t('gc.schedule_hint')}</p>
  <ul class="windows">
    {#each wizard.battery.gridChargeSchedule as _row, i (i)}
      <li>
        <span class="tier-no">{t('win.n', { n: i + 1 })}</span>
        <WindowFields
          bind:window={
            () => wizard.battery.gridChargeSchedule[i]!,
            (v) => (wizard.battery.gridChargeSchedule[i] = v)
          }
          label={t('win.n', { n: i + 1 })}
        />
        <button
          type="button"
          class="btn secondary small"
          onclick={() => wizard.battery.gridChargeSchedule.splice(i, 1)}
          >{t('win.remove', { n: i + 1 })}</button
        >
      </li>
    {/each}
  </ul>
  <p class="hint">{t('win.crosses_midnight')}</p>
  <div class="row">
    <button
      type="button"
      class="btn secondary"
      data-testid="gc-add"
      onclick={() => wizard.battery.gridChargeSchedule.push(emptyWindow())}>{t('win.add')}</button
    >
    <button
      type="button"
      class="btn secondary"
      onclick={() => (wizard.battery.gridChargeSchedule = scheduleFromApi(NIGHT_SCHEDULE))}
      >{t('gc.night')}</button
    >
  </div>
</div>

<style>
  .windows {
    display: grid;
    gap: 12px;
    margin: 0;
    padding: 0;
    list-style: none;
  }
  .windows li {
    display: grid;
    gap: 8px;
    padding: 12px;
    border: 1px solid var(--divider-color);
    border-radius: 8px;
  }
  .tier-no {
    font-weight: 700;
  }
  .row {
    display: flex;
    flex-wrap: wrap;
    gap: 8px;
  }
</style>

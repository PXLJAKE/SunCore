<!-- SPDX-License-Identifier: Apache-2.0 -->
<script lang="ts">
  // Battery settings: learned capacity and efficiency, the inverter's own minimum and the
  // seasonal reserve, with the values SunCore plans with right now (ADR-0027).
  import { onMount } from 'svelte';
  import { api } from '../api/client';
  import type { BatteryModelView } from '../api/types';
  import { i18n, t, tNumber, tPercent, type MessageKey } from '../i18n/index.svelte';
  import { wizard } from '../stores/wizard.svelte';
  import NumberField from './NumberField.svelte';
  import RolePicker from './RolePicker.svelte';

  const uid = $props.id();
  const MONTHS = [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12];
  const FLOOR_KEY: Record<BatteryModelView['floor_source'], MessageKey> = {
    settings: 'bat.floor_settings',
    season: 'bat.floor_season',
    inverter: 'bat.floor_inverter',
  };
  const monthName = (m: number): string =>
    new Intl.DateTimeFormat(i18n.locale, { month: 'long' }).format(new Date(2024, m - 1, 1));

  const energy = (wh: number): string => `${tNumber(wh / 1000, { maximumFractionDigits: 1 })} kWh`;

  let view = $state.raw<BatteryModelView | null>(null);
  const learned = $derived(view?.learned ?? null);
  const suggestion = $derived(
    wizard.battery.inverterMinSoc.entity_id.trim() === ''
      ? (view?.inverter_min_soc_suggestion ?? null)
      : null,
  );

  onMount(() => {
    void api
      .batteryModel()
      .then((res) => (view = res))
      .catch(() => (view = null));
  });
</script>

<div data-testid="battery-learned">
  <label class="check">
    <input type="checkbox" bind:checked={wizard.battery.learnModel} />
    {t('bat.learn')}
  </label>
  <p class="hint">{t('bat.learn_hint')}</p>
  {#if view && wizard.battery.learnModel}
    {#if learned}
      <p class="hint" role="status">
        {t('bat.learned_capacity', {
          learned: energy(learned.capacity_wh),
          configured: energy((wizard.battery.capacityKwh ?? 0) * 1000),
        })}
        {#if learned.charge_efficiency != null && learned.discharge_efficiency != null}
          {t('bat.learned_efficiency', {
            charge: tPercent(learned.charge_efficiency * 100),
            discharge: tPercent(learned.discharge_efficiency * 100),
          })}
        {:else}
          {t('bat.learned_efficiency_missing')}
        {/if}
        {#if !learned.in_use}{t('bat.learned_unused')}{/if}
      </p>
    {:else}
      <p class="hint" role="status">{t('bat.learned_none')}</p>
    {/if}
  {/if}

  <RolePicker
    label={t('bat.inverter_min_soc')}
    role="battery_min_soc"
    bind:field={wizard.battery.inverterMinSoc}
    optional
    namedOnly
    hint={t('bat.inverter_min_soc_hint')}
  />
  {#if suggestion}
    <button
      type="button"
      class="btn small secondary"
      onclick={() => (wizard.battery.inverterMinSoc.entity_id = suggestion)}
    >
      {t('bat.inverter_min_soc_use', { entity: suggestion })}
    </button>
  {/if}

  <label class="check">
    <input type="checkbox" bind:checked={wizard.battery.seasonEnabled} />
    {t('bat.season')}
  </label>
  <p class="hint">{t('bat.season_hint')}</p>
  {#if wizard.battery.seasonEnabled}
    <div class="cols">
      <NumberField
        label={t('bat.season_reserve')}
        bind:value={wizard.battery.seasonReservePct}
        unit="%"
        min={0}
        max={100}
      />
      <div class="field">
        <label for="{uid}-from">{t('bat.season_from')}</label>
        <select id="{uid}-from" class="input" bind:value={wizard.battery.seasonFrom}>
          {#each MONTHS as m (m)}<option value={m}>{monthName(m)}</option>{/each}
        </select>
      </div>
      <div class="field">
        <label for="{uid}-to">{t('bat.season_to')}</label>
        <select id="{uid}-to" class="input" bind:value={wizard.battery.seasonTo}>
          {#each MONTHS as m (m)}<option value={m}>{monthName(m)}</option>{/each}
        </select>
      </div>
    </div>
  {/if}
  {#if view?.floor_pct != null}
    <p class="hint" role="status" data-testid="battery-floor">
      {t(FLOOR_KEY[view.floor_source], { pct: tPercent(view.floor_pct) })}
    </p>
  {/if}
</div>

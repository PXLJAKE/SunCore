<!-- SPDX-License-Identifier: Apache-2.0 -->
<script lang="ts">
  import { onMount } from 'svelte';
  import { FormError } from '../../api/errors';
  import GridChargeRules from '../../components/GridChargeRules.svelte';
  import NumberField from '../../components/NumberField.svelte';
  import PriceField from '../../components/PriceField.svelte';
  import PriorityList from '../../components/PriorityList.svelte';
  import ProfilePicker from '../../components/ProfilePicker.svelte';
  import WizardShell from '../../components/WizardShell.svelte';
  import { t } from '../../i18n/index.svelte';
  import { SaveState, wizard } from '../../stores/wizard.svelte';
  import { orderedDevices, withPriorities } from '../../wizard/priorities';
  import { TIME_PATTERN } from '../../wizard/goalsForm';
  import { validateBatteryForm } from '../../wizard/batteryForm';
  import { isWindowValid } from '../../wizard/scheduleForm';

  const save = new SaveState();
  const uid = $props.id();
  const UNIT = { pct: '%' } as const;
  const hasBattery = $derived(wizard.site.battery.enabled || wizard.saved.site?.battery != null);

  let order = $state<string[]>([]);

  onMount(() => {
    order = orderedDevices(wizard.devices).map((d) => d.id);
  });

  async function onsave(): Promise<void> {
    if (wizard.goals.targetEnabled && !TIME_PATTERN.test(wizard.goals.targetTime)) {
      throw new FormError(['goals.error.time']);
    }
    if (hasBattery) {
      const errors = validateBatteryForm(wizard.battery, wizard.batteryUsesModbus);
      if (errors.includes('grid_charge_needs_rule')) throw new FormError(['gc.needs_rule']);
      if (wizard.battery.gridChargeSchedule.some((w) => !isWindowValid(w))) {
        throw new FormError(['win.no_days']);
      }
    }
    if (order.length > 0) {
      const next = withPriorities(wizard.devices, order);
      if (next.some((d, i) => d.priority !== wizard.devices[i]!.priority)) {
        await wizard.saveDevices((cur) => withPriorities(cur, order));
      }
    }
    await wizard.saveGoals();
    if (hasBattery) await wizard.saveBattery();
  }
</script>

<WizardShell step="priorities" intro={t('prio.intro')} {save} {onsave} skippable>
  {#if hasBattery}<ProfilePicker />{/if}
  <section class="card stack" aria-labelledby="{uid}-prio">
    <h3 id="{uid}-prio">{t('prio.title')}</h3>
    <p class="hint">{t('prio.hint')}</p>
    <PriorityList bind:order />
  </section>

  <fieldset class="card" data-testid="grid-charge">
    <legend>{t('gc.title')}</legend>
    {#if !hasBattery}
      <p class="hint">{t('gc.no_battery')}</p>
    {:else}
      <p class="hint">{t('gc.hint')}</p>
      <label class="check">
        <input
          type="checkbox"
          bind:checked={wizard.battery.gridChargeEnabled}
          data-testid="gc-enable"
        />
        {t('gc.enable')}
      </label>
      {#if wizard.battery.gridChargeEnabled}
        <label class="check">
          <input
            type="checkbox"
            bind:checked={wizard.battery.gridChargeEconomic}
            data-testid="gc-economic"
          />
          {t('gc.economic')}
        </label>
        <p class="hint">{t('gc.economic_hint')}</p>
        <GridChargeRules />
      {/if}
      <details data-testid="autarky">
        <summary>{t('gc.autarky')}</summary>
        <PriceField
          label={t('gc.autarky')}
          bind:value={wizard.battery.autarkyWeightPerKwh}
          min={0}
          max={1}
          hint={t('gc.autarky_hint')}
        />
      </details>
    {/if}
  </fieldset>

  <fieldset class="card">
    <legend>{t('goals.title')}</legend>
    <label class="check">
      <input type="checkbox" bind:checked={wizard.goals.targetEnabled} />
      {t('goals.battery_target')}
    </label>
    {#if wizard.goals.targetEnabled}
      <div class="cols">
        <NumberField
          label={t('goals.target_soc')}
          bind:value={wizard.goals.targetSoc}
          unit={UNIT.pct}
          min={0}
          max={100}
        />
        <div class="field">
          <label for="{uid}-time">{t('goals.target_time')}</label>
          <input id="{uid}-time" class="input" type="time" bind:value={wizard.goals.targetTime} />
        </div>
      </div>
    {/if}
    <label class="check">
      <input type="checkbox" bind:checked={wizard.goals.climateBeforeExport} />
      {t('goals.climate_before_export')}
    </label>
    <p class="hint">{t('goals.climate_hint')}</p>
    <label class="check">
      <input type="checkbox" bind:checked={wizard.goals.gridChargeNightOnly} />
      {t('goals.grid_charge_night')}
    </label>
    <p class="hint">{t('goals.stored_note')}</p>
    {#if hasBattery}<p class="hint">{t('gc.goals_note')}</p>{/if}
  </fieldset>
</WizardShell>

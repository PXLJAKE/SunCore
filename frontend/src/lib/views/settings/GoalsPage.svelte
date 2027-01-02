<!-- SPDX-License-Identifier: Apache-2.0 -->
<!-- Goals in one place (Phase 8, package 5): what applies now, a one-off goal, and the standing
     goals of battery, grid charging and devices. Saved through the wizard's store. -->
<script lang="ts">
  import { onMount, untrack } from 'svelte';
  import { FormError } from '../../api/errors';
  import type { RiskLevel } from '../../api/types';
  import GridChargeRules from '../../components/GridChargeRules.svelte';
  import NumberField from '../../components/NumberField.svelte';
  import OneOffGoalCard from '../../components/OneOffGoalCard.svelte';
  import PriorityList from '../../components/PriorityList.svelte';
  import ProfilePicker from '../../components/ProfilePicker.svelte';
  import { isUsable } from '../../flow';
  import { activeGoals, type ActiveGoal } from '../../goals/status';
  import { t, tDateTime, tDynamic, tPercent } from '../../i18n/index.svelte';
  import { pageRows } from '../../settings/summary';
  import { live } from '../../stores/live.svelte';
  import { plan } from '../../stores/plan.svelte';
  import { SaveState, wizard } from '../../stores/wizard.svelte';
  import { hasModel, validateBatteryForm } from '../../wizard/batteryForm';
  import { TIME_PATTERN } from '../../wizard/goalsForm';
  import { orderedDevices, withPriorities } from '../../wizard/priorities';
  import { isWindowValid } from '../../wizard/scheduleForm';
  import StepRows from './StepRows.svelte';

  const uid = $props.id();
  const UNIT = { pct: '%' } as const;
  const RISKS: readonly RiskLevel[] = ['cautious', 'balanced', 'bold'];
  const save = new SaveState();
  let savedOnce = $state(false);

  onMount(() => void plan.refresh());
  $effect(() => plan.syncWithFeed());

  const hasBattery = $derived(wizard.saved.site?.battery != null);
  const ready = $derived(hasBattery && hasModel(wizard.battery));
  const soc = $derived.by(() => {
    const reading = live.flows?.battery_soc_pct;
    return isUsable(reading) ? reading.value : null;
  });
  const now = $derived(new Date(plan.nowMs));
  const active = $derived(
    activeGoals(
      wizard.saved.goals,
      hasBattery ? wizard.saved.battery : null,
      plan.view?.plan.intervals ?? [],
      soc,
      now,
    ),
  );

  function text(goal: ActiveGoal): string {
    const value = tPercent(goal.socPct ?? 0);
    if (goal.kind === 'full') return t('goal.now.full');
    if (goal.kind === 'daily') return t('goal.now.daily', { soc: value, at: String(goal.at) });
    return t('goal.now.one_off', {
      soc: value,
      at: tDateTime(goal.at as Date),
      hold: goal.until ? 'yes' : 'no',
      until: goal.until ? tDateTime(goal.until) : '',
    });
  }

  // --- the standing goals: one form, one save ------------------------------------------------
  const saved = $derived(orderedDevices(wizard.devices).map((d) => d.id));
  let order = $state<string[]>([]);
  $effect(() => {
    const ids = saved;
    untrack(() => (order = [...ids]));
  });
  const dirty = $derived(
    wizard.dirty().some((s) => s === 'battery' || s === 'goals') ||
      order.join('|') !== saved.join('|'),
  );
  type GridMode = 'off' | 'auto' | 'rules';
  const GRID_MODES: readonly GridMode[] = ['off', 'auto', 'rules'];
  const b = $derived(wizard.battery);
  const ruled = $derived(b.gridChargeMaxPrice != null || b.gridChargeSchedule.length > 0);
  // "By my own rules" is open as soon as it is chosen, before the first rule is filled in.
  const gridMode = $derived<GridMode>(
    !b.gridChargeEnabled ? 'off' : b.gridChargeEconomic && !ruled ? 'auto' : 'rules',
  );
  function setGrid(mode: GridMode): void {
    wizard.battery.gridChargeEnabled = mode !== 'off';
    if (mode === 'off') return;
    wizard.battery.gridChargeEconomic = mode === 'auto';
    if (mode === 'auto') {
      wizard.battery.gridChargeMaxPrice = null;
      wizard.battery.gridChargeSchedule = [];
    }
  }

  async function store(): Promise<void> {
    if (wizard.goals.targetEnabled && !TIME_PATTERN.test(wizard.goals.targetTime)) {
      throw new FormError(['goals.error.time']);
    }
    if (ready) {
      if (validateBatteryForm(b, wizard.batteryUsesModbus).includes('grid_charge_needs_rule')) {
        throw new FormError(['gc.needs_rule']);
      }
      if (b.gridChargeSchedule.some((w) => !isWindowValid(w))) {
        throw new FormError(['win.no_days']);
      }
    }
    if (order.join('|') !== saved.join('|')) {
      const wanted = [...order];
      await wizard.saveDevices((cur) => withPriorities(cur, wanted));
    }
    await wizard.saveGoals();
    if (ready) await wizard.saveBattery();
  }
  async function onsave(): Promise<void> {
    savedOnce = await save.run(store);
  }
  async function discard(): Promise<void> {
    save.clear();
    await wizard.discard();
    order = [...saved];
  }

  const rows = $derived(pageRows('goals', wizard.saved));
</script>

<section class="card stack" aria-labelledby="{uid}-now" data-testid="goals-now">
  <h4 id="{uid}-now">{t('goal.now.title')}</h4>
  {#each active as goal (goal.kind)}
    <div class="goal" data-goal={goal.kind} data-status={goal.status}>
      <p class="name">{text(goal)}</p>
      {#if goal.status}
        <p class="hint">
          {t('goal.status', { status: goal.status, planned: tPercent(goal.plannedPct ?? 0) })}
          {#if goal.cause}{tDynamic(goal.cause.key, goal.cause.args, 'reason.unknown')}{/if}
        </p>
      {/if}
    </div>
  {:else}
    <p>{t('goal.now.none')}</p>
  {/each}
</section>

{#if ready}
  <ProfilePicker />
  <OneOffGoalCard {now} />

  <section class="card stack" aria-labelledby="{uid}-battery" data-testid="goals-battery">
    <h4 id="{uid}-battery">{t('goal.battery.title')}</h4>
    <label class="check">
      <input type="checkbox" data-testid="goal-daily" bind:checked={wizard.goals.targetEnabled} />
      {t('goal.battery.daily')}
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
    <div class="cols">
      <NumberField
        label={t('bat.reserve')}
        bind:value={wizard.battery.reservePct}
        unit={UNIT.pct}
        min={0}
        max={100}
        hint={t('bat.reserve_hint')}
      />
      <div class="field">
        <label for="{uid}-risk">{t('bat.risk')}</label>
        <select
          id="{uid}-risk"
          class="input"
          aria-describedby="{uid}-risk-hint"
          bind:value={wizard.battery.risk}
        >
          {#each RISKS as risk (risk)}
            <option value={risk}>{t(`bat.risk.${risk}`)}</option>
          {/each}
        </select>
        <p class="hint" id="{uid}-risk-hint">{t('bat.risk_hint')}</p>
      </div>
    </div>
  </section>

  <fieldset class="card stack" data-testid="goals-grid">
    <legend>{t('goal.grid.title')}</legend>
    {#each GRID_MODES as mode (mode)}
      <div class="option">
        <label class="radio">
          <input
            type="radio"
            name="{uid}-grid"
            value={mode}
            checked={gridMode === mode}
            aria-describedby="{uid}-grid-{mode}"
            onchange={() => setGrid(mode)}
          />
          {t(`goal.grid.${mode}`)}
        </label>
        <p class="hint" id="{uid}-grid-{mode}">{t(`goal.grid.${mode}_hint`)}</p>
      </div>
    {/each}
    {#if gridMode === 'rules'}
      <label class="check">
        <input type="checkbox" bind:checked={wizard.battery.gridChargeEconomic} />
        {t('gc.economic')}
      </label>
      <GridChargeRules />
    {/if}
  </fieldset>
{:else}
  <p class="notice info">{t('goal.no_battery')}</p>
{/if}

<section class="card stack" aria-labelledby="{uid}-devices" data-testid="goals-devices">
  <h4 id="{uid}-devices">{t('goal.devices.title')}</h4>
  <p class="hint">{t('prio.hint')}</p>
  <PriorityList bind:order />
  <label class="check">
    <input type="checkbox" bind:checked={wizard.goals.climateBeforeExport} />
    {t('goals.climate_before_export')}
  </label>
  <p class="hint">{t('goals.climate_hint')}</p>
</section>

{#if dirty || save.error}
  <div class="bar card" data-testid="goals-save-bar">
    <div role="status">
      <p>{t('goal.unsaved')}</p>
      {#each save.messages as key (key)}<p class="err">{t(key)}</p>{/each}
      {#if save.error && save.messages.length === 0}
        <p class="err">{tDynamic(save.error, undefined, 'api.error.unknown')}</p>
      {/if}
    </div>
    <div class="row">
      <button type="button" class="btn secondary" onclick={() => void discard()}
        >{t('settings.unsaved.discard')}</button
      >
      <button
        type="button"
        class="btn"
        disabled={save.saving}
        data-testid="goals-save"
        onclick={() => void onsave()}>{t('goal.save')}</button
      >
    </div>
  </div>
{:else if savedOnce}
  <p class="notice info" role="status" data-testid="goals-saved">{t('goal.saved')}</p>
{/if}

<h4>{t('goal.more.title')}</h4>
<StepRows {rows} />

<style>
  h4,
  p {
    margin: 0;
  }
  .goal {
    display: grid;
    gap: 2px;
  }
  /* The explanation belongs to its option: close to it and in line with its text. */
  .option .hint {
    margin-inline-start: calc(20px + var(--sc-space-2));
  }
  .name {
    font-weight: var(--sc-weight-strong);
  }
  .bar {
    position: sticky;
    bottom: calc(var(--sc-sticky-bottom, 0px) + var(--sc-space-2));
    z-index: 3;
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    justify-content: space-between;
    gap: var(--sc-space-2) var(--sc-space-4);
    box-shadow: var(--sc-elev-2);
  }
  .row {
    display: flex;
    flex-wrap: wrap;
    gap: var(--sc-space-2);
  }
  .err {
    color: var(--sc-error);
  }
</style>

<!-- SPDX-License-Identifier: Apache-2.0 -->
<!-- "Full by X, keep until Y", once (ADR-0029). Saved at once, apart from the other goals. -->
<script lang="ts">
  import { untrack } from 'svelte';
  import { toLocalInput } from '../flex/present';
  import {
    goalLimit,
    oneOffFromForm,
    oneOffNow,
    presetTimes,
    type OneOffPreset,
  } from '../goals/status';
  import { t, tDynamic } from '../i18n/index.svelte';
  import { live } from '../stores/live.svelte';
  import { SaveState, wizard } from '../stores/wizard.svelte';
  import NumberField from './NumberField.svelte';

  interface Props {
    now: Date;
  }
  let { now }: Props = $props();

  const uid = $props.id();
  const UNIT = { pct: '%' } as const;
  const save = new SaveState();

  const stored = $derived(oneOffNow(wizard.saved.goals, now));
  let form = $state(untrack(() => blank('today')));
  let invalid = $state(false);

  function blank(preset: OneOffPreset) {
    const { at, until } = presetTimes(preset, now);
    return {
      soc: 100 as number | null,
      at: toLocalInput(at),
      hold: until !== null,
      until: toLocalInput(until ?? new Date(at.getTime() + 4 * 3_600_000)),
      grid: preset === 'outage',
    };
  }

  const limit = $derived(
    goalLimit(
      wizard.saved.battery,
      live.control?.battery?.effective_mode ?? null,
      stored?.allow_grid ?? form.grid,
    ),
  );

  async function start(event: SubmitEvent): Promise<void> {
    event.preventDefault();
    const goal = oneOffFromForm(form, now);
    invalid = goal === null;
    if (goal) await save.run(() => wizard.saveOneOff(goal));
  }
</script>

<section class="card stack" aria-labelledby="{uid}-title" data-testid="goal-once">
  <h4 id="{uid}-title">{t('goal.once.title')}</h4>
  <p class="hint">{t('goal.once.hint')}</p>
  {#if stored}
    <div>
      <button
        type="button"
        class="btn secondary"
        disabled={save.saving}
        data-testid="goal-once-end"
        onclick={() => void save.run(() => wizard.saveOneOff(null))}>{t('goal.once.end')}</button
      >
    </div>
  {:else}
    <div class="row">
      {#each ['today', 'outage'] as const as preset (preset)}
        <button
          type="button"
          class="btn secondary small"
          data-testid="goal-preset-{preset}"
          onclick={() => (form = blank(preset))}>{t(`goal.once.${preset}`)}</button
        >
      {/each}
    </div>
    <form class="stack" onsubmit={start} novalidate>
      <div class="cols">
        <NumberField
          label={t('goals.target_soc')}
          bind:value={form.soc}
          unit={UNIT.pct}
          min={1}
          max={100}
          step={1}
        />
        <div class="field">
          <label for="{uid}-at">{t('goal.once.at')}</label>
          <input id="{uid}-at" class="input" type="datetime-local" bind:value={form.at} />
        </div>
      </div>
      <label class="check">
        <input type="checkbox" bind:checked={form.hold} />
        {t('goal.once.hold')}
      </label>
      {#if form.hold}
        <div class="field">
          <label for="{uid}-until">{t('goal.once.until')}</label>
          <input id="{uid}-until" class="input" type="datetime-local" bind:value={form.until} />
        </div>
      {/if}
      <label class="check">
        <input type="checkbox" bind:checked={form.grid} data-testid="goal-once-grid" />
        {t('goal.once.grid')}
      </label>
      <p class="hint">{t('goal.once.grid_hint')}</p>
      {#if invalid}
        <p class="notice error" role="alert" data-testid="goal-once-invalid">
          {t('goal.once.invalid')}
        </p>
      {/if}
      <div>
        <button type="submit" class="btn" disabled={save.saving} data-testid="goal-once-start"
          >{t('goal.once.start')}</button
        >
      </div>
    </form>
  {/if}
  {#if save.error}
    <p class="notice error" role="alert">{tDynamic(save.error, undefined, 'api.error.unknown')}</p>
  {/if}
  {#if (stored ? stored.hold_until : form.hold) && !wizard.saved.site?.grid.backup}
    <p class="notice warn" data-testid="goal-once-island">{t('goal.once.no_island')}</p>
  {/if}
  {#if limit}
    <p class="notice warn" data-testid="goal-once-limit">{t('goal.once.limits', { why: limit })}</p>
  {/if}
</section>

<style>
  h4,
  p {
    margin: 0;
  }
  .row {
    display: flex;
    flex-wrap: wrap;
    gap: var(--sc-space-2);
  }
</style>

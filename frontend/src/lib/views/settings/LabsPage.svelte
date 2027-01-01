<!-- SPDX-License-Identifier: Apache-2.0 -->
<!-- Labs (ADR-0030): switch, made-up battery and loads, comparison with the real plant. -->
<script lang="ts">
  import { onMount } from 'svelte';
  import { labApi } from '../../api/client';
  import { describeError } from '../../api/errors';
  import type { Lab } from '../../api/types';
  import NumberField from '../../components/NumberField.svelte';
  import { formatDateTime, numberFormat } from '../../i18n/format';
  import { i18n, t, tDynamic } from '../../i18n/index.svelte';
  import { labForm, labSettings, type LabForm } from '../../settings/lab';
  import { wizard } from '../../stores/wizard.svelte';

  const UNIT = { kwh: 'kWh', kw: 'kW', pct: '%', w: 'W' } as const;
  const MAX_LOADS = 5;
  const REFRESH_MS = 15_000;

  let lab = $state.raw<Lab | null>(null);
  let form = $state<LabForm | null>(null);
  let error = $state<string | null>(null);
  let busy = $state(false);
  let asking = $state(false);

  async function run(call: () => Promise<Lab>): Promise<void> {
    if (busy) return;
    busy = true;
    error = null;
    try {
      lab = await call();
    } catch (e) {
      error = tDynamic(describeError(e).key, undefined, 'api.error.unknown');
    } finally {
      busy = false;
    }
  }

  onMount(() => {
    void (async () => {
      await Promise.all([run(labApi.get), wizard.ensureLoaded()]);
      if (lab) form = labForm(lab, wizard.saved.battery?.model ?? null);
    })();
    const timer = setInterval(() => {
      if (!busy && lab?.running)
        void labApi.get().then(
          (l) => (lab = l),
          () => undefined,
        );
    }, REFRESH_MS);
    return () => clearInterval(timer);
  });

  function start(event: SubmitEvent): void {
    event.preventDefault();
    const settings = form && labSettings(form);
    if (!settings) error = t('lab.invalid');
    else void run(() => labApi.start(settings));
  }

  async function reset(): Promise<void> {
    asking = false;
    await run(labApi.reset);
  }

  const money = (value: number, currency: string): string =>
    numberFormat(i18n.locale, { style: 'currency', currency }).format(value);
  const day = (iso: string): string =>
    new Intl.DateTimeFormat(i18n.locale, { day: 'numeric', month: 'numeric' }).format(
      new Date(`${iso}T12:00:00`),
    );
  const c = $derived(lab?.comparison ?? null);
</script>

{#if error}<p class="notice error" role="alert" data-testid="lab-error">{error}</p>{/if}

{#if lab?.available && form}
  <section class="card stack" data-testid="lab-status">
    {#if lab.running}
      <p role="status">
        {t('lab.running', {
          since: lab.since ? formatDateTime(new Date(lab.since), i18n.locale) : '',
          soc: Math.round(lab.soc_pct ?? 0),
        })}
      </p>
      {#if !lab.live}<p class="notice warn">{t('lab.no_values')}</p>{/if}
      <div class="row">
        <a class="btn" href="lab/" data-testid="lab-open">{t('lab.open')}</a>
        <button
          type="button"
          class="btn secondary"
          disabled={busy}
          data-testid="lab-stop"
          onclick={() => void run(labApi.stop)}>{t('lab.stop')}</button
        >
      </div>
    {:else}
      <p role="status">{t('lab.off')}</p>
    {/if}
  </section>

  {#if lab.since}
    <section class="card stack" data-testid="lab-compare">
      <h4>{t('lab.compare')}</h4>
      {#if c && c.days > 0 && c.first && c.last && c.real_cost != null && c.lab_cost != null}
        {@const currency = c.currency ?? 'EUR'}
        <p>{t('lab.compare.days', { days: c.days, first: day(c.first), last: day(c.last) })}</p>
        <dl>
          <dt>{t('lab.compare.real')}</dt>
          <dd>{money(c.real_cost, currency)}</dd>
          <dt>{t('lab.compare.lab')}</dt>
          <dd>{money(c.lab_cost, currency)}</dd>
          <dt>{t('lab.compare.saved')}</dt>
          <dd class="strong">{money(c.real_cost - c.lab_cost, currency)}</dd>
        </dl>
        <p class="hint">{t('lab.compare.hint')}</p>
      {:else}
        <p class="hint">{t('lab.compare.none')}</p>
      {/if}
    </section>
  {/if}

  <form class="card stack" onsubmit={start} novalidate>
    <h4>{t('lab.battery')}</h4>
    <div class="cols">
      <NumberField
        label={t('lab.capacity')}
        bind:value={form.capacity}
        unit={UNIT.kwh}
        min={0.5}
        max={1000}
      />
      <NumberField
        label={t('lab.charge')}
        bind:value={form.charge}
        unit={UNIT.kw}
        min={0.1}
        max={100}
      />
      <NumberField
        label={t('lab.discharge')}
        bind:value={form.discharge}
        unit={UNIT.kw}
        min={0.1}
        max={100}
      />
      <NumberField
        label={t('lab.min_soc')}
        bind:value={form.minSoc}
        unit={UNIT.pct}
        min={5}
        max={90}
      />
      {#if !lab.since}
        <NumberField
          label={t('lab.start_soc')}
          bind:value={form.startSoc}
          unit={UNIT.pct}
          min={0}
          max={100}
        />
      {/if}
    </div>
    <h4>{t('lab.loads')}</h4>
    <p class="hint">{t('lab.loads.hint')}</p>
    {#each form.loads as load, i (i)}
      <div class="load" data-testid="lab-load">
        <div class="field">
          <label for="lab-load-{i}">{t('lab.load.name')}</label>
          <input id="lab-load-{i}" class="input" maxlength="80" bind:value={load.name} />
        </div>
        <NumberField
          label={t('lab.load.power')}
          bind:value={load.power}
          unit={UNIT.w}
          min={1}
          max={100000}
        />
        <button type="button" class="btn secondary small" onclick={() => form?.loads.splice(i, 1)}
          >{t('lab.load.remove', { name: load.name || t('lab.loads') })}</button
        >
      </div>
    {/each}
    {#if form.loads.length < MAX_LOADS}
      <div>
        <button
          type="button"
          class="btn secondary small"
          data-testid="lab-load-add"
          onclick={() => form?.loads.push({ name: '', power: null })}>{t('lab.load.add')}</button
        >
      </div>
    {/if}
    <div class="row">
      <button type="submit" class="btn" disabled={busy} data-testid="lab-start"
        >{t(lab.running ? 'lab.apply' : 'lab.start')}</button
      >
      {#if lab.since && !asking}
        <button
          type="button"
          class="btn secondary"
          disabled={busy}
          data-testid="lab-reset"
          onclick={() => (asking = true)}>{t('lab.reset')}</button
        >
      {/if}
    </div>
    {#if asking}
      <div class="notice warn">
        <p>{t('lab.reset.ask')}</p>
        <div class="row">
          <button
            type="button"
            class="btn small"
            data-testid="lab-reset-yes"
            onclick={() => void reset()}>{t('lab.reset.yes')}</button
          >
          <button type="button" class="btn secondary small" onclick={() => (asking = false)}
            >{t('lab.cancel')}</button
          >
        </div>
      </div>
    {/if}
  </form>
{:else if lab && !lab.available}
  <p class="notice">{t('lab.error.off')}</p>
{/if}

<style>
  h4,
  p,
  dl {
    margin: 0;
  }
  .row {
    display: flex;
    flex-wrap: wrap;
    gap: var(--sc-space-2);
  }
  .load {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(10rem, 1fr));
    gap: var(--sc-space-3);
    align-items: end;
  }
  dl {
    display: grid;
    grid-template-columns: auto auto;
    justify-content: start;
    gap: var(--sc-space-1) var(--sc-space-5);
  }
  dd {
    margin: 0;
    text-align: end;
    font-variant-numeric: tabular-nums;
  }
  .strong {
    font-weight: var(--sc-weight-strong);
  }
</style>

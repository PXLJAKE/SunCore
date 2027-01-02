<!-- SPDX-License-Identifier: Apache-2.0 -->
<!-- The price in Labs: fixed or from the exchange; everything else in the full tariff step. -->
<script lang="ts">
  import { FormError } from '../../api/errors';
  import type { TariffConfig } from '../../api/types';
  import NumberField from '../../components/NumberField.svelte';
  import PriceField from '../../components/PriceField.svelte';
  import RolePicker from '../../components/RolePicker.svelte';
  import { t, tDynamic } from '../../i18n/index.svelte';
  import { stepHash } from '../../router.svelte';
  import { EXCHANGE_TEMPLATE, labTariffForm, withLabTariff } from '../../settings/labTariff';
  import { stepSummary } from '../../settings/summary';
  import { SaveState, wizard } from '../../stores/wizard.svelte';

  const KINDS = ['fixed', 'end_price', 'exchange', 'other'] as const;
  const UNIT = { pct: '%' } as const;
  const GERMAN_VAT = 19;
  const uid = $props.id();
  const save = new SaveState();
  const usualVat = $derived(wizard.saved.region?.region_id.startsWith('de') ? GERMAN_VAT : 0);

  // Follows what is stored until it is edited here; a save stores it and reads it back. Compared as
  // text: the page reads all settings again after other changes, and that must not undo an edit.
  const stored = $derived(JSON.stringify(wizard.saved.tariff ?? null));
  let form = $derived.by(() => {
    const own = $state(labTariffForm(JSON.parse(stored) as TariffConfig | null, usualVat));
    return own;
  });
  let done = $state(false);

  function choose(kind: (typeof KINDS)[number]): void {
    form.kind = kind;
    done = false;
  }

  async function onsubmit(event: SubmitEvent): Promise<void> {
    event.preventDefault();
    const next = withLabTariff(wizard.saved.tariff, $state.snapshot(form));
    done = await save.run(async () => {
      if (!next) throw new FormError(['lab.invalid']);
      wizard.tariff = next;
      await wizard.saveTariff();
    });
  }
</script>

<form class="card stack" {onsubmit} novalidate data-testid="lab-tariff">
  <fieldset>
    <legend>{t('lab.tariff')}</legend>
    <p class="hint">{t('lab.tariff.hint')}</p>
    {#each KINDS as kind (kind)}
      <label class="radio">
        <input
          type="radio"
          name="{uid}-kind"
          value={kind}
          checked={form.kind === kind}
          onchange={() => choose(kind)}
        />
        {t(`lab.tariff.${kind}`)}
      </label>
    {/each}
  </fieldset>

  {#if form.kind === 'fixed'}
    <PriceField label={t('tariff.price_per_kwh')} bind:value={form.fixed} />
  {:else if form.kind !== 'other'}
    <RolePicker
      label={t(form.kind === 'exchange' ? 'lab.tariff.sensor' : 'lab.tariff.end_sensor')}
      role="price"
      template={EXCHANGE_TEMPLATE}
      hint={t(form.kind === 'exchange' ? 'lab.tariff.sensor_hint' : 'lab.tariff.end_sensor_hint')}
      bind:field={form.sensor}
    />
  {/if}
  {#if form.kind === 'exchange'}
    <div class="cols">
      <PriceField
        label={t('lab.tariff.surcharge')}
        bind:value={form.surcharge}
        hint={t('lab.tariff.surcharge_hint')}
      />
      <NumberField
        label={t('tariff.formula_vat')}
        bind:value={form.vatPct}
        unit={UNIT.pct}
        min={0}
        max={100}
        hint={t('lab.tariff.vat_hint')}
      />
    </div>
  {:else if form.kind === 'other'}
    <p class="hint">{stepSummary('tariff', wizard.saved)}</p>
  {/if}

  {#each save.messages as key (key)}<p class="notice error" role="alert">{t(key)}</p>{/each}
  {#if save.error && save.messages.length === 0}
    <p class="notice error" role="alert">
      {tDynamic(save.error, undefined, 'api.error.unknown')}
    </p>
  {/if}
  {#if done}<p class="hint" role="status" data-testid="lab-tariff-saved">{t('goal.saved')}</p>{/if}
  <div class="row">
    {#if form.kind !== 'other'}
      <button type="submit" class="btn" disabled={save.saving} data-testid="lab-tariff-save"
        >{t('lab.apply')}</button
      >
    {/if}
    <a class="btn secondary" href={stepHash('tariff')}>{t('lab.tariff.all')}</a>
  </div>
</form>

<style>
  p {
    margin: 0;
  }
  fieldset {
    display: grid;
    gap: var(--sc-space-2);
    margin: 0;
    padding: 0;
    border: 0;
  }
  legend {
    padding: 0 0 var(--sc-space-2);
    font-weight: var(--sc-weight-strong);
  }
  .row {
    display: flex;
    flex-wrap: wrap;
    gap: var(--sc-space-2);
  }
</style>

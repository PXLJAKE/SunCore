<!-- SPDX-License-Identifier: Apache-2.0 -->
<!-- Quick profiles on top of step 8: sets the controls below; saved with the step. -->
<script lang="ts">
  import { untrack } from 'svelte';
  import { t } from '../i18n/index.svelte';
  import { wizard } from '../stores/wizard.svelte';
  import { emptyBatteryForm, hasModel } from '../wizard/batteryForm';
  import { activeProfile, applyProfile, PROFILE_IDS } from '../wizard/profiles';

  const uid = $props.id();
  const active = $derived(activeProfile(wizard));
  const ready = $derived(hasModel(wizard.battery));
  // Where the reserve returns to when "reserve" is left: what applied when the page was opened,
  // or the default once that profile is already stored.
  const usualReserve = untrack(() => {
    const own = active === 'reserve' ? null : wizard.battery.reservePct;
    const site = wizard.saved.site?.battery?.min_soc_pct;
    return own ?? emptyBatteryForm({ minSocPct: site }).reservePct!;
  });
</script>

<fieldset class="card" data-testid="profiles" disabled={!ready}>
  <legend>{t('profile.title')}</legend>
  <p class="hint">{t(ready ? 'profile.hint' : 'profile.needs_model')}</p>
  {#each PROFILE_IDS as id (id)}
    <label class="radio">
      <input
        type="radio"
        name="{uid}-profile"
        value={id}
        checked={active === id}
        aria-describedby="{uid}-{id}"
        onchange={() => applyProfile(id, wizard, usualReserve)}
      />
      {t(`profile.${id}`)}
    </label>
    <p class="hint" id="{uid}-{id}">{t(`profile.${id}_hint`)}</p>
  {/each}
  {#if ready}
    <p role="status" data-testid="profile-state">
      {active ? '' : t('profile.own')}
      {t('profile.reserve_now', { pct: wizard.battery.reservePct ?? 0 })}
    </p>
  {/if}
</fieldset>

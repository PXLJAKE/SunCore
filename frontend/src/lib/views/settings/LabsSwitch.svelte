<!-- SPDX-License-Identifier: Apache-2.0 -->
<!-- Labs (ADR-0030) on or off. Everything else about it is set inside the lab. -->
<script lang="ts">
  import { onMount } from 'svelte';
  import { labApi } from '../../api/client';
  import { describeError } from '../../api/errors';
  import type { Lab } from '../../api/types';
  import { t, tDynamic } from '../../i18n/index.svelte';
  import { labForm, labSettings } from '../../settings/lab';
  import { app } from '../../stores/app.svelte';
  import { wizard } from '../../stores/wizard.svelte';
  import Switch from '../../ui/Switch.svelte';

  const uid = $props.id();
  const hintId = `${uid}-hint`;
  const calls = labApi(false);
  let lab = $state.raw<Lab | null>(null);
  let error = $state<string | null>(null);
  let busy = $state(false);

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

  onMount(() => void run(calls.get));

  async function toggle(): Promise<void> {
    if (!lab) return;
    const now = lab;
    await run(async () => {
      if (now.running) return calls.stop();
      await wizard.ensureLoaded();
      // The first start proposes the size of the real battery.
      const first = labSettings(labForm(now, wizard.saved.battery?.model ?? null));
      return calls.start(first ?? now.settings);
    });
    await app.load(); // the entry in the navigation
  }
</script>

{#if lab?.available || error}
  <section class="card" aria-labelledby="{uid}-t" data-testid="lab-status">
    <div class="line">
      <div class="text">
        <h4 id="{uid}-t">{t('settings.page.labs')}</h4>
        <p class="hint" id={hintId}>{t('lab.switch.hint')}</p>
      </div>
      {#if lab?.available}
        <Switch
          checked={lab.running}
          label={t('settings.page.labs')}
          describedby={hintId}
          {busy}
          testid="lab-toggle"
          onclick={() => void toggle()}
        />
      {/if}
    </div>
    {#if error}<p class="notice error" role="alert" data-testid="lab-error">{error}</p>{/if}
    {#if lab?.running}
      <p role="status">{t('lab.on')}</p>
      <p><a class="btn small" href="lab/" data-testid="lab-open">{t('lab.open')}</a></p>
    {/if}
  </section>
{/if}

<style>
  section,
  .text {
    display: grid;
    gap: var(--sc-space-2);
  }
  .text {
    flex: 1;
    min-width: 0;
  }
  h4,
  p {
    margin: 0;
  }
  h4 {
    font-size: var(--sc-font-md);
    font-weight: var(--sc-weight-strong);
  }
  .line {
    display: flex;
    align-items: center;
    gap: var(--sc-space-4);
  }
</style>

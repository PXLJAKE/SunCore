<!-- SPDX-License-Identifier: Apache-2.0 -->
<script lang="ts">
  import { t, tDateTime } from '../i18n/index.svelte';
  import { live } from '../stores/live.svelte';
  import Banner from '../ui/Banner.svelte';

  const text = $derived.by(() => {
    const since = live.control?.emergency_stop_since;
    const active = t('estop.active_text');
    return since ? `${t('estop.since', { time: tDateTime(new Date(since)) })} ${active}` : active;
  });
</script>

{#if live.control?.emergency_stop}
  <Banner tone="error" title={t('estop.active')} testid="estop-banner">{text}</Banner>
{/if}

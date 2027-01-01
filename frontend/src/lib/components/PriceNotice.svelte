<!-- SPDX-License-Identifier: Apache-2.0 -->
<script lang="ts">
  import { t, tDateTime, tDynamic } from '../i18n/index.svelte';
  import type { MissingPrices } from '../stores/today.svelte';
  import type { MessageArgs } from '../i18n/core';

  interface Props {
    missing: MissingPrices | null;
  }
  let { missing }: Props = $props();
</script>

{#if missing}
  <p class="notice warn" role="status" data-testid="price-notice">
    {t('now.prices_missing', { time: tDateTime(new Date(missing.since)) })}
    {#if missing.error}{tDynamic(missing.error.key, missing.error.args as MessageArgs)}{/if}
    <a href="#/setup/tariff">{t('now.prices_open')}</a>
  </p>
{/if}

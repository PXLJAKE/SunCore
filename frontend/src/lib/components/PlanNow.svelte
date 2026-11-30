<!-- SPDX-License-Identifier: Apache-2.0 -->
<script lang="ts">
  import { tReason } from '../control/reasonText';
  import { t, tDateTime, tTime } from '../i18n/index.svelte';
  import type { CurrentState } from '../plan/model';
  import ReasonList from './ReasonList.svelte';

  interface Props {
    /** What the plan says about this moment; `null` when it has no interval for it. */
    current: CurrentState | null;
    now: Date;
    testid?: string;
  }
  let { current, now, testid = 'plan-current' }: Props = $props();

  /** A time alone is clear for the next half day; beyond that the day is named as well. */
  const HALF_DAY_MS = 12 * 3_600_000;
  const until = (end: Date): string =>
    end.getTime() - now.getTime() > HALF_DAY_MS ? tDateTime(end) : tTime(end);
</script>

{#if !current?.headline}
  <p class="hint" data-testid="{testid}-none">{t('plan.current.none')}</p>
{:else}
  <!-- One sentence, marked as a state or as an action: a state is not something SunCore does. -->
  <div class="current" data-testid={testid} data-kind={current.kind}>
    <p class="what">
      <span class="chip-tag" data-testid="{testid}-kind"
        >{current.kind === 'action' ? t('plan.kind.action') : t('plan.kind.state')}</span
      >
      <span>{tReason(current.headline)}</span>
    </p>
    <p class="hint">
      <time datetime={current.until.toISOString()}
        >{t('plan.current.until', { time: until(current.until) })}</time
      >
    </p>
    {#if current.reasons.length > 1}
      <details>
        <summary>{t('plan.current.more')}</summary>
        <ReasonList reasons={current.reasons.slice(1)} />
      </details>
    {/if}
  </div>
{/if}

<style>
  .current {
    display: grid;
    gap: var(--sc-space-2);
  }
  .what {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: var(--sc-space-1) var(--sc-space-2);
    margin: 0;
  }
  .hint {
    margin: 0;
  }
  summary {
    min-height: var(--sc-target);
    display: flex;
    align-items: center;
    cursor: pointer;
    font-size: var(--sc-font-sm);
    font-weight: var(--sc-weight-strong);
    color: var(--sc-accent);
  }
</style>

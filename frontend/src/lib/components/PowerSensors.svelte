<!-- SPDX-License-Identifier: Apache-2.0 -->
<!-- Power of the grid or the battery: one signed sensor, or a pair that is never negative. -->
<script lang="ts">
  import type { ValidationIssue } from '../api/types';
  import { t, type MessageKey } from '../i18n/index.svelte';
  import type { RefField } from '../wizard/forms';
  import type { SensorMode } from '../wizard/siteForm';
  import RolePicker from './RolePicker.svelte';
  import SignCheck from './SignCheck.svelte';

  interface Props {
    kind: 'grid' | 'battery';
    mode: SensorMode;
    power: RefField;
    plus: RefField;
    minus: RefField;
    /** Server issues of a field of this section. */
    at: (field: string) => ValidationIssue[];
  }
  let {
    kind,
    mode = $bindable(),
    power = $bindable(),
    plus = $bindable(),
    minus = $bindable(),
    at,
  }: Props = $props();

  const uid = $props.id();
  const pair = $derived(
    kind === 'grid'
      ? (['import_power', 'export_power'] as const)
      : (['charge_power', 'discharge_power'] as const),
  );
</script>

<div class="radios" role="radiogroup" aria-label={t(`${kind}.mode`)}>
  {#each ['single', 'pair'] as const as m (m)}
    <label class="radio">
      <input
        type="radio"
        name="{uid}-mode"
        value={m}
        checked={mode === m}
        onchange={() => (mode = m)}
      />
      {t(`${kind}.mode.${m}`)}
    </label>
  {/each}
</div>
{#if mode === 'single'}
  <RolePicker
    label={t(`${kind}.power`)}
    role="{kind}_power"
    bind:field={power}
    signed
    hint={t(`${kind}.power_hint`)}
    issues={at('power')}
  />
  <SignCheck {kind} path="{kind}.power" field={power} />
{:else}
  <RolePicker
    label={t(`${kind}.${pair[0]}` as MessageKey)}
    role="{kind}_{pair[0]}"
    bind:field={plus}
    issues={at(pair[0])}
  />
  <RolePicker
    label={t(`${kind}.${pair[1]}` as MessageKey)}
    role="{kind}_{pair[1]}"
    bind:field={minus}
    issues={at(pair[1])}
  />
{/if}

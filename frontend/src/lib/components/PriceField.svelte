<!-- SPDX-License-Identifier: Apache-2.0 -->
<!-- A price per kWh: typed in cents, bound in the currency (`value`, `min` and `max`). -->
<script lang="ts">
  import type { ValidationIssue } from '../api/types';
  import { priceUnit, toShown, toStored } from '../money';
  import { app } from '../stores/app.svelte';
  import NumberField from './NumberField.svelte';

  interface Props {
    label: string;
    value: number | null;
    min?: number;
    max?: number;
    hint?: string;
    issues?: readonly ValidationIssue[];
  }
  let { label, value = $bindable(), min, max, hint, issues }: Props = $props();

  const unit = $derived(priceUnit(app.region?.currency));
  const shown = (v: number | null | undefined) => (v == null ? undefined : toShown(v, unit));
</script>

<NumberField
  {label}
  bind:value={() => shown(value) ?? null, (v) => (value = v == null ? null : toStored(v, unit))}
  unit={`${unit.sign}/kWh`}
  min={shown(min)}
  max={shown(max)}
  {hint}
  {issues}
/>

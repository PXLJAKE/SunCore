<!-- SPDX-License-Identifier: Apache-2.0 -->
<!-- An on/off switch; the visible label stands next to it, `label` is for screen readers. -->
<script lang="ts">
  interface Props {
    checked: boolean;
    label: string;
    describedby?: string;
    busy?: boolean;
    testid?: string;
    onclick: () => void;
  }
  let { checked, label, describedby, busy = false, testid, onclick }: Props = $props();
</script>

<button
  type="button"
  role="switch"
  class="switch"
  aria-checked={checked}
  aria-describedby={describedby}
  aria-busy={busy}
  disabled={busy}
  data-testid={testid}
  {onclick}
>
  <span class="sr-only">{label}</span>
  <span class="track" aria-hidden="true"></span>
</button>

<style>
  .switch {
    display: inline-grid;
    place-items: center;
    flex: none;
    min-width: var(--sc-target);
    min-height: var(--sc-target);
    padding: 0;
    border: 0;
    background: none;
    cursor: pointer;
  }
  .track {
    position: relative;
    width: 44px;
    height: 26px;
    border-radius: var(--sc-radius-pill);
    background: var(--sc-outline-strong);
    transition: background-color var(--sc-motion-fast) ease;
  }
  .track::after {
    content: '';
    position: absolute;
    top: 3px;
    left: 3px;
    width: 20px;
    height: 20px;
    border-radius: 50%;
    background: var(--sc-surface);
    box-shadow: var(--sc-elev-1);
    transition: transform var(--sc-motion-fast) ease;
  }
  .switch[aria-checked='true'] .track {
    background: var(--sc-accent);
  }
  .switch[aria-checked='true'] .track::after {
    transform: translateX(18px);
  }
  .switch:disabled {
    opacity: 0.6;
    cursor: progress;
  }
</style>

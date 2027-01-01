<!-- SPDX-License-Identifier: Apache-2.0 -->
<!-- The order of the devices: drag, arrow keys or buttons. Shared by step 8 and the goals page. -->
<script lang="ts">
  import { t } from '../i18n/index.svelte';
  import { wizard } from '../stores/wizard.svelte';
  import {
    dropIndexWhileDragging,
    moveItem,
    targetFor,
    type MoveDirection,
  } from '../wizard/priorities';

  interface Props {
    /** Device ids, highest priority first. */
    order: string[];
  }
  let { order = $bindable() }: Props = $props();

  let announcement = $state('');
  let list: HTMLUListElement | undefined = $state();
  let drag = $state<{ id: string; from: number; target: number; dy: number } | null>(null);
  let startY = 0;

  const byId = $derived(new Map(wizard.devices.map((d) => [d.id, d])));
  const nameOf = (id: string): string => byId.get(id)?.name ?? id;

  function announce(id: string, to: number): void {
    announcement = t('prio.moved', { name: nameOf(id), position: to + 1, total: order.length });
  }

  function move(id: string, direction: MoveDirection): void {
    const from = order.indexOf(id);
    const to = targetFor(from, order.length, direction);
    if (to === from) {
      announcement = t(
        direction === 'up' || direction === 'first' ? 'prio.at_top' : 'prio.at_bottom',
        {
          name: nameOf(id),
        },
      );
      return;
    }
    order = moveItem(order, from, to);
    announce(id, to);
    // Keep the focus on the control that was used: the row re-renders in place.
    queueMicrotask(() =>
      list?.querySelector<HTMLElement>(`[data-move="${id}-${direction}"]`)?.focus(),
    );
  }

  const dragOffset = (id: string): string | undefined =>
    drag?.id === id ? `translateY(${drag.dy}px)` : undefined;

  function rowCenters(): number[] {
    return [...(list?.querySelectorAll<HTMLElement>('[data-row]') ?? [])].map((el) => {
      const r = el.getBoundingClientRect();
      return r.top + r.height / 2;
    });
  }

  function onPointerDown(e: PointerEvent, id: string): void {
    if (e.button !== 0 && e.pointerType === 'mouse') return;
    const from = order.indexOf(id);
    (e.currentTarget as HTMLElement).setPointerCapture(e.pointerId);
    startY = e.clientY;
    drag = { id, from, target: from, dy: 0 };
    announcement = t('prio.grabbed', { name: nameOf(id) });
  }

  function onPointerMove(e: PointerEvent): void {
    if (!drag) return;
    const target = dropIndexWhileDragging(rowCenters(), drag.from, e.clientY);
    drag = { ...drag, target, dy: e.clientY - startY };
  }

  function onPointerEnd(e: PointerEvent, cancelled: boolean): void {
    if (!drag) return;
    const { id, from, target } = drag;
    drag = null;
    (e.currentTarget as HTMLElement).releasePointerCapture?.(e.pointerId);
    if (cancelled || target === from) return;
    order = moveItem(order, from, target);
    announce(id, target);
  }

  function onHandleKey(e: KeyboardEvent, id: string): void {
    const dir: Record<string, MoveDirection> = {
      ArrowUp: 'up',
      ArrowDown: 'down',
      Home: 'first',
      End: 'last',
    };
    const d = dir[e.key];
    if (!d) return;
    e.preventDefault();
    const from = order.indexOf(id);
    const to = targetFor(from, order.length, d);
    if (to !== from) {
      order = moveItem(order, from, to);
      announce(id, to);
      queueMicrotask(() => list?.querySelector<HTMLElement>(`[data-handle="${id}"]`)?.focus());
    }
  }
</script>

{#if order.length === 0}
  <p class="hint" data-testid="prio-none">{t('prio.none')}</p>
{:else}
  <ol class="prio" bind:this={list} data-testid="prio-list">
    {#each order as id, i (id)}
      <li
        data-row
        data-id={id}
        class:dragging={drag?.id === id}
        class:target-before={drag !== null &&
          drag.id !== id &&
          drag.target === i &&
          drag.target < drag.from}
        class:target-after={drag !== null &&
          drag.id !== id &&
          drag.target === i &&
          drag.target > drag.from}
        style:transform={dragOffset(id)}
      >
        <span class="rank" aria-hidden="true">{i + 1}</span>
        <button
          type="button"
          class="handle"
          data-handle={id}
          aria-label={t('prio.handle', {
            name: nameOf(id),
            position: i + 1,
            total: order.length,
          })}
          onpointerdown={(e) => onPointerDown(e, id)}
          onpointermove={onPointerMove}
          onpointerup={(e) => onPointerEnd(e, false)}
          onpointercancel={(e) => onPointerEnd(e, true)}
          onkeydown={(e) => onHandleKey(e, id)}
        >
          <span aria-hidden="true">⋮⋮</span>
        </button>
        <span class="name">{nameOf(id)}</span>
        <span class="moves">
          <button
            type="button"
            class="btn secondary small"
            data-move="{id}-up"
            disabled={i === 0}
            onclick={() => move(id, 'up')}
            aria-label={t('prio.up', { name: nameOf(id) })}
            ><span aria-hidden="true">↑</span></button
          >
          <button
            type="button"
            class="btn secondary small"
            data-move="{id}-down"
            disabled={i === order.length - 1}
            onclick={() => move(id, 'down')}
            aria-label={t('prio.down', { name: nameOf(id) })}
            ><span aria-hidden="true">↓</span></button
          >
        </span>
      </li>
    {/each}
  </ol>
{/if}
<p class="sr-only" role="status" aria-live="polite" data-testid="prio-live">{announcement}</p>
<p class="hint">{t('prio.order_note')}</p>

<style>
  .prio {
    display: grid;
    gap: 8px;
    margin: 0;
    padding: 0;
    list-style: none;
  }
  .prio li {
    display: grid;
    grid-template-columns: auto auto 1fr auto;
    align-items: center;
    gap: 10px;
    padding: 6px 10px;
    border: 1px solid var(--divider-color);
    border-radius: 10px;
    background: var(--card-background-color);
    position: relative;
  }
  .prio li.dragging {
    z-index: 2;
    box-shadow: var(--sc-elev-2);
    border-color: var(--primary-color);
    opacity: 0.95;
  }
  .prio li.target-before {
    box-shadow: 0 -3px 0 var(--primary-color);
  }
  .prio li.target-after {
    box-shadow: 0 3px 0 var(--primary-color);
  }
  .rank {
    min-width: 1.5ch;
    font-weight: 700;
    color: var(--secondary-text-color);
  }
  .handle {
    font: inherit;
    min-width: 44px;
    min-height: 44px;
    border: 1px dashed var(--divider-color);
    border-radius: 8px;
    background: transparent;
    color: var(--secondary-text-color);
    cursor: grab;
    touch-action: none;
    letter-spacing: -2px;
  }
  .handle:active {
    cursor: grabbing;
  }
  .name {
    font-weight: 600;
    overflow-wrap: anywhere;
  }
  .moves {
    display: flex;
    gap: 6px;
  }
  .moves .btn {
    min-width: 44px;
    min-height: 44px;
    padding: 0;
  }
</style>

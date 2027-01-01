// SPDX-License-Identifier: Apache-2.0
import { cleanup, render, screen } from '@testing-library/svelte';
import { afterEach, beforeEach, describe, expect, it } from 'vitest';
import type { PlanView } from '../api/types';
import { controlState, device } from '../control/fixtures';
import { idleReason } from '../control/present';
import { applyLanguage } from '../i18n/index.svelte';
import StatusLine from './StatusLine.svelte';

beforeEach(() => applyLanguage('en'));
afterEach(() => cleanup());

const plan = (...keys: string[]): PlanView =>
  ({ plan: { reasons: keys.map((key) => ({ key, args: {} })) } }) as unknown as PlanView;
const texts = (): string[] =>
  screen.getAllByRole('listitem').map((li) => li.textContent?.trim() ?? '');

describe('StatusLine', () => {
  it('names what is there', () => {
    render(StatusLine, {
      props: { link: 'live', control: controlState(), plan: plan(), pricesMissing: false },
    });
    expect(texts()).toEqual([
      'Home Assistant connected',
      'Controls by itself',
      'Prices available',
      'Solar forecast available',
    ]);
  });
  it('names what is missing, and an emergency stop instead of the paused devices', () => {
    const paused = device({ paused: { key: 'safety.emergency_stop', args: {} } });
    const props = {
      link: 'ha_down' as const,
      plan: plan('planner.input.no_pv_forecast'),
      pricesMissing: true,
    };
    const control = controlState({ devices: [paused] });
    const { rerender } = render(StatusLine, { props: { ...props, control } });
    expect(texts()).toEqual([
      'Home Assistant not reachable',
      'Controls by itself',
      'Prices missing',
      'Solar forecast missing',
      '1 device paused',
    ]);
    void rerender({ ...props, control: { ...control, emergency_stop: true } }).then(() => {
      expect(texts()).not.toContain('1 device paused');
    });
  });
});

describe('idleReason', () => {
  it('says why nothing happens, unless a badge already does', () => {
    const waiting = { key: 'controller.no_surplus', args: { surplus_w: 100, need_w: 900 } };
    const auto = { effective_mode: 'automatic' as const, reasons: [waiting] };
    expect(idleReason(device())?.key).toBe('card.idle.shadow');
    expect(idleReason(device(auto))).toEqual(waiting);
    expect(idleReason(device({ ...auto, under_control: true }))).toBeNull();
    expect(idleReason(device({ ...auto, held: true }))).toBeNull();
    expect(idleReason(device({ ...auto, paused: waiting }))).toBeNull();
  });
});

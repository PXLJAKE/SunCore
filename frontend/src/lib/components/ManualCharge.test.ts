// SPDX-License-Identifier: Apache-2.0
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/svelte';
import { tick } from 'svelte';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { controlApi } from '../api/client';
import type { BatteryControlState } from '../api/types';
import { batteryState, controlState } from '../control/fixtures';
import { applyLanguage } from '../i18n/index.svelte';
import { control } from '../stores/control.svelte';
import BatteryCard from './BatteryCard.svelte';

beforeEach(() => {
  applyLanguage('en');
  control.errors = {};
  control.busy = {};
  vi.spyOn(controlApi, 'state').mockResolvedValue(controlState());
});
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

const card = async (over: Partial<BatteryControlState> = {}) => {
  render(BatteryCard, {
    props: {
      battery: batteryState({
        capabilities: ['grid_charge', 'max_soc'],
        battery_mode: 'automatic',
        effective_mode: 'automatic',
        ...over,
      }),
    },
  });
  await vi.dynamicImportSettled();
  await tick();
};
const input = (label: RegExp) => screen.getByLabelText(label);
const startButton = () => screen.getByTestId<HTMLButtonElement>('manual-charge-start');

describe('ManualCharge', () => {
  it('is offered only where the adapter can charge from the grid', async () => {
    await card({ capabilities: ['min_soc'] });
    expect(screen.queryByTestId('manual-charge')).toBeNull();
  });

  it('keeps the form closed until it is wanted, and shows a running charge openly', async () => {
    await card();
    expect(screen.getByTestId<HTMLDetailsElement>('manual-charge-open').open).toBe(false);
    await fireEvent.click(screen.getByText('Charge from the grid'));
    expect(startButton()).toBeTruthy();
  });

  it('sends power, target and end time', async () => {
    const post = vi.spyOn(controlApi, 'startBatteryCharge').mockResolvedValue({} as never);
    await card();
    await fireEvent.input(input(/Charging power/), { target: { value: '4200' } });
    await fireEvent.input(input(/Charge up to/), { target: { value: '60' } });
    await fireEvent.submit(screen.getByTestId('manual-charge-form'));
    await waitFor(() => expect(post).toHaveBeenCalledOnce());
    const body = post.mock.calls[0]![0];
    expect(body).toMatchObject({ power_w: 4200, target_soc_pct: 60 });
    expect(new Date(body.until).getTime()).toBeGreaterThan(Date.now());
  });

  it('does not send an incomplete form', async () => {
    const post = vi.spyOn(controlApi, 'startBatteryCharge').mockResolvedValue({} as never);
    await card();
    await fireEvent.input(input(/Charge up to/), { target: { value: '' } });
    await fireEvent.submit(screen.getByTestId('manual-charge-form'));
    expect(screen.getByTestId('manual-charge-invalid')).toBeTruthy();
    expect(post).not.toHaveBeenCalled();
  });

  it('says why it cannot start and how the last charge ended', async () => {
    await card({
      manual_charge_refusal: { key: 'safety.battery_foreign_control', args: {} },
      manual_charge_ended: { key: 'controller.battery.manual_done', args: {} },
    });
    expect(startButton().disabled).toBe(true);
    expect(screen.getByTestId('manual-charge-refusal').textContent).toMatch(/Something else/);
    expect(screen.getByTestId('manual-charge-ended').textContent).toMatch(/reached the target/);
  });

  it('shows the running charge and ends it', async () => {
    const stop = vi.spyOn(controlApi, 'cancelBatteryCharge').mockResolvedValue({} as never);
    await card({
      manual_charge: {
        power_w: 3000,
        target_soc_pct: 80,
        until: '2026-12-24T06:00:00Z',
        requested_at: '2026-12-24T01:00:00Z',
      },
    });
    const text = screen.getByTestId('manual-charge-running').textContent ?? '';
    expect(text.replace(/\s/g, ' ')).toMatch(/3 kW up to 80 %/);
    await fireEvent.click(screen.getByTestId('manual-charge-stop'));
    await waitFor(() => expect(stop).toHaveBeenCalledOnce());
  });

  it('warns when the target cannot be handed over', async () => {
    await card({ capabilities: ['grid_charge'] });
    expect(screen.getByTestId('manual-charge-handover').textContent).toMatch(/until it is full/);
  });
});

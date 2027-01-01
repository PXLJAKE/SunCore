// SPDX-License-Identifier: Apache-2.0
import { cleanup, fireEvent, render, screen } from '@testing-library/svelte';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { api } from '../api/client';
import type { BatteryModelView } from '../api/types';
import { applyLanguage } from '../i18n/index.svelte';
import { wizard } from '../stores/wizard.svelte';
import { emptyBatteryForm } from '../wizard/batteryForm';
import BatteryLearned from './BatteryLearned.svelte';

const VIEW: BatteryModelView = {
  learned: {
    capacity_wh: 30800,
    charge_efficiency: 0.96,
    discharge_efficiency: 0.95,
    charge_runs: 4,
    discharge_runs: 5,
    learned_at: '2027-01-01T01:00:00Z',
    in_use: true,
  },
  floor_pct: 15,
  floor_source: 'inverter',
  inverter_min_soc_pct: 15,
  inverter_min_soc_suggestion: 'number.min_soc_limit',
};
const text = () => (screen.getByTestId('battery-learned').textContent ?? '').replace(/\s/g, ' ');

beforeEach(() => {
  applyLanguage('en');
  wizard.battery = { ...emptyBatteryForm(), capacityKwh: 29.6 };
  vi.spyOn(api, 'entities').mockResolvedValue([]);
});
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe('BatteryLearned', () => {
  it('shows learned next to entered values and where the floor comes from', async () => {
    vi.spyOn(api, 'batteryModel').mockResolvedValue(VIEW);
    render(BatteryLearned);
    expect((await screen.findByTestId('battery-floor')).textContent).toMatch(/15.%.*inverter/);
    expect(text()).toMatch(/Learned capacity: 30.8 kWh \(your entry: 29.6 kWh\)/);
    expect(text()).toMatch(/96 % charging, 95 % discharging/);
  });

  it('takes over the suggested entity on a click only', async () => {
    vi.spyOn(api, 'batteryModel').mockResolvedValue(VIEW);
    render(BatteryLearned);
    const use = await screen.findByRole('button', { name: /number\.min_soc_limit/ });
    expect(wizard.battery.inverterMinSoc.entity_id).toBe('');
    await fireEvent.click(use);
    expect(wizard.battery.inverterMinSoc.entity_id).toBe('number.min_soc_limit');
    expect(screen.queryByRole('button', { name: /Use number/ })).toBeNull();
  });

  it('says so while nothing is learned', async () => {
    vi.spyOn(api, 'batteryModel').mockResolvedValue({ ...VIEW, learned: null });
    render(BatteryLearned);
    expect(await screen.findByText(/Not learned yet/)).toBeTruthy();
  });
});

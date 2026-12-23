// SPDX-License-Identifier: Apache-2.0
import { cleanup, render, screen } from '@testing-library/svelte';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { api } from '../../api/client';
import type { EnergyPrefs } from '../../api/types';
import EnergyStep from './EnergyStep.svelte';

const prefs = (over: Partial<EnergyPrefs>): EnergyPrefs =>
  ({
    configured: false,
    suggestions: [],
    notes: [],
    site: {},
    systems: [],
    ...over,
  }) as EnergyPrefs;

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe('EnergyStep', () => {
  it('shows suggestions of a recognised integration without an Energy dashboard', async () => {
    vi.spyOn(api, 'energyPrefs').mockResolvedValue(
      prefs({
        systems: ['Huawei'],
        suggestions: [
          {
            path: 'grid.power',
            value: { entity_id: 'sensor.meter', invert_sign: true },
            reason: { key: 'wizard.system.reason.inverted', args: { system: 'Huawei' } },
          },
        ],
      }),
    );
    render(EnergyStep);
    expect((await screen.findByTestId('energy-systems')).textContent).toContain('Huawei');
    expect(screen.getByTestId('energy-suggestions').textContent).toContain('sensor.meter');
    expect(screen.queryByTestId('energy-none')).toBeNull();
  });

  it('says so when there is neither a dashboard nor a known integration', async () => {
    vi.spyOn(api, 'energyPrefs').mockResolvedValue(prefs({}));
    render(EnergyStep);
    expect(await screen.findByTestId('energy-none')).toBeTruthy();
  });
});

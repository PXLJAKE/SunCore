// SPDX-License-Identifier: Apache-2.0
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/svelte';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { api } from '../api/client';
import type { EntityCandidate } from '../api/types';
import { clearCandidateCache } from '../stores/candidates';
import RolePicker from './RolePicker.svelte';

const candidate = (entity_id: string): EntityCandidate =>
  ({
    entity_id,
    name: entity_id,
    state: '1',
    unit: 'W',
    quality: 'ok',
    score: 10,
    criteria: [],
  }) as unknown as EntityCandidate;

afterEach(() => {
  cleanup();
  clearCandidateCache();
  vi.restoreAllMocks();
});

describe('RolePicker', () => {
  it('offers no best match by unit alone where the name has to fit', async () => {
    const show = (criteria: string[]) => {
      vi.spyOn(api, 'entitiesForRole').mockResolvedValue([
        { ...candidate('sensor.a'), criteria, available: true, value: 1 },
      ]);
      return render(RolePicker, {
        props: {
          label: 'House',
          role: 'house_power',
          namedOnly: true,
          field: { entity_id: '', invert_sign: false },
        },
      });
    };
    const plug = show(['detect.criterion.units']);
    await waitFor(() => expect(plug.container.querySelector('[data-entity]')).not.toBeNull());
    expect(plug.container.querySelector('.best-row')).toBeNull();
    cleanup();
    clearCandidateCache();
    const house = show(['detect.criterion.units', 'detect.criterion.name']);
    await waitFor(() => expect(house.container.querySelector('.best-row')).not.toBeNull());
    expect(house.container.querySelector('.best-row')?.textContent).toContain('W');
  });

  it('takes over the known sign of a recognised sensor and keeps it otherwise', async () => {
    vi.spyOn(api, 'entitiesForRole').mockResolvedValue([
      { ...candidate('sensor.known'), suggested_invert: true },
      { ...candidate('sensor.other'), suggested_invert: null },
    ]);
    const field = { entity_id: '', invert_sign: false };
    render(RolePicker, {
      props: {
        label: 'Grid power',
        role: 'grid_power',
        signed: true,
        field,
      },
    });
    const option = (id: string): Element => document.querySelector(`[data-entity="${id}"]`)!;
    await fireEvent.focus(screen.getByRole('combobox'));
    await waitFor(() => expect(option('sensor.other')).toBeTruthy());
    await fireEvent.click(option('sensor.other'));
    expect(field).toEqual({ entity_id: 'sensor.other', invert_sign: false });
    await fireEvent.click(option('sensor.known'));
    expect(field).toEqual({ entity_id: 'sensor.known', invert_sign: true });
  });

  it('asks again with hidden entities when the toggle is switched on', async () => {
    const spy = vi
      .spyOn(api, 'entitiesForRole')
      .mockImplementation(async (_role, includeHidden) => [
        candidate(includeHidden ? 'sensor.diag_power' : 'sensor.grid_power'),
      ]);
    render(RolePicker, {
      props: {
        label: 'Grid power',
        role: 'grid_power',
        field: { entity_id: '', invert_sign: false },
      },
    });
    await waitFor(() => expect(spy).toHaveBeenCalledWith('grid_power', false));
    const toggle = screen.getByLabelText('Also show hidden and diagnostic entities');
    expect((toggle as HTMLInputElement).checked).toBe(false);
    await fireEvent.click(toggle);
    await waitFor(() => expect(spy).toHaveBeenCalledWith('grid_power', true));
    await fireEvent.focus(screen.getByRole('combobox'));
    await waitFor(() =>
      expect(screen.getByRole('option').getAttribute('data-entity')).toBe('sensor.diag_power'),
    );
  });
});

// SPDX-License-Identifier: Apache-2.0
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/svelte';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { api } from '../api/client';
import type { DeviceConfig, DeviceTemplate, EntityCandidate } from '../api/types';
import { applyLanguage } from '../i18n/index.svelte';
import { clearCandidateCache } from '../stores/candidates';
import { newDeviceForm } from '../wizard/deviceForm';
import DeviceEditor from './DeviceEditor.svelte';

const TEMPLATE = {
  id: 'lg.thinq_climate',
  name: 'template.lg.thinq_climate.name',
  device_kind: 'climate',
  roles: {
    climate: {
      required: true,
      matcher: { domain: 'climate' },
      description: 'k',
      same_device_as: null,
    },
  },
  defaults: {
    power_model: { kind: 'nominal' },
    control: { kind: 'setpoint', role: 'climate', shift_max_c: 2, step_c: 1 },
    min_run_s: 600,
    min_pause_s: 300,
  },
} as unknown as DeviceTemplate;

beforeEach(() => {
  applyLanguage('en');
  vi.spyOn(api, 'entitiesForTemplate').mockResolvedValue([
    {
      entity_id: 'climate.hall',
      name: 'Hall',
      device_name: 'Hall air conditioner',
      device_id: 'd1',
      state: 'off',
      unit: '',
      quality: 'ok',
      score: 10,
      criteria: [],
    } as unknown as EntityCandidate,
  ]);
});
afterEach(() => {
  cleanup();
  clearCandidateCache();
  vi.restoreAllMocks();
});

function show(over: { id?: string; others?: string[] } = {}) {
  const form = $state(newDeviceForm(TEMPLATE, 'LG ThinQ air conditioner', 0));
  form.id = over.id ?? null;
  form.entities.climate = { entity_id: 'climate.hall', invert_sign: false };
  render(DeviceEditor, {
    props: {
      form,
      template: TEMPLATE,
      others: (over.others ?? []).map((name) => ({
        id: name,
        name,
        entities: {},
      })) as never as readonly DeviceConfig[],
      issues: [],
      saving: false,
      serverError: null,
      onsave: () => undefined,
      oncancel: () => undefined,
    },
  });
  return form;
}

describe('DeviceEditor: name', () => {
  it('takes the Home Assistant name for a new device, made unique', async () => {
    const form = show({ others: ['Hall air conditioner'] });
    await waitFor(() => expect(form.name).toBe('Hall air conditioner 2'));
    expect(screen.queryByTestId('use-ha-name')).toBeNull();
  });
  it('only offers it for a stored device', async () => {
    const form = show({ id: 'lg_1' });
    const button = await screen.findByTestId('use-ha-name');
    expect(form.name).toBe('LG ThinQ air conditioner');
    await fireEvent.click(button);
    expect(form.name).toBe('Hall air conditioner');
  });
});

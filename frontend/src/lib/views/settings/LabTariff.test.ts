// SPDX-License-Identifier: Apache-2.0
import { fireEvent, render, screen } from '@testing-library/svelte';
import { tick } from 'svelte';
import { afterEach, describe, expect, it } from 'vitest';
import type { TariffConfig } from '../../api/types';
import { wizard } from '../../stores/wizard.svelte';
import LabTariff from './LabTariff.svelte';

const tariff = (price: number): TariffConfig => ({
  schema_version: 3,
  import: { kind: 'fixed', fixed_price: price },
  export: { kind: 'none', tiers: [], remunerate_negative: false },
});
const store = (price: number) => (wizard.saved = { ...wizard.saved, tariff: tariff(price) });

const before = wizard.saved;
afterEach(() => (wizard.saved = before));

describe('LabTariff', () => {
  it('keeps what is being edited when the same settings are read again', async () => {
    store(0.3);
    render(LabTariff);
    const input = screen.getByLabelText<HTMLInputElement>(/Price per kWh/);
    await fireEvent.input(input, { target: { value: '28' } });
    store(0.3);
    await tick();
    expect(screen.getByLabelText<HTMLInputElement>(/Price per kWh/).value).toBe('28');
    store(0.31);
    await tick();
    expect(screen.getByLabelText<HTMLInputElement>(/Price per kWh/).value).not.toBe('28');
  });
});

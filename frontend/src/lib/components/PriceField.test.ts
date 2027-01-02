// SPDX-License-Identifier: Apache-2.0
import { fireEvent, render, screen } from '@testing-library/svelte';
import { afterEach, describe, expect, it } from 'vitest';
import type { RegionConfig } from '../api/types';
import { app } from '../stores/app.svelte';
import PriceField from './PriceField.svelte';

afterEach(() => (app.region = null));

describe('PriceField', () => {
  it('shows and takes cents, and keeps the value in euros', async () => {
    app.region = { currency: 'EUR' } as RegionConfig;
    let value: number | null = 0.0727;
    render(PriceField, {
      props: {
        label: 'Price',
        get value() {
          return value;
        },
        set value(v) {
          value = v;
        },
      },
    });
    const input = screen.getByLabelText<HTMLInputElement>('Price');
    expect(input.value).toBe('7.27');
    expect(screen.getByText('ct/kWh')).toBeTruthy();
    await fireEvent.input(input, { target: { value: '0.018' } });
    expect(value).toBe(0.00018);
    await fireEvent.input(input, { target: { value: '' } });
    expect(value).toBeNull();
  });
});

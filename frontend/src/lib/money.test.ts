// SPDX-License-Identifier: Apache-2.0
import { describe, expect, it } from 'vitest';
import { priceUnit, toShown, toStored } from './money';

describe('prices per kWh', () => {
  it('are in cents, also far below one cent, and come back as typed', () => {
    const ct = priceUnit('EUR');
    expect(ct).toEqual({ sign: 'ct', factor: 100 });
    for (const typed of [0, 0.018, 7.27, 34.41, 17.153, -1.5]) {
      expect(toShown(toStored(typed, ct), ct)).toBe(typed);
    }
    expect(toStored(34.41, ct)).toBe(0.3441);
    expect(toStored(0.018, ct)).toBe(0.00018);
    expect(toShown(0.07, ct)).toBe(7);
  });

  it('stay in a currency without a smaller unit in use', () => {
    const czk = priceUnit('CZK');
    expect(czk).toEqual({ sign: 'CZK', factor: 1 });
    expect(toStored(6.5, czk)).toBe(6.5);
    expect(priceUnit(undefined)).toEqual({ sign: '', factor: 1 });
  });
});

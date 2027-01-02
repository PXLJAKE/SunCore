// SPDX-License-Identifier: Apache-2.0
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { describe, expect, it } from 'vitest';
import { createTranslator, type Catalogue, type Locale, type MessageArgs } from './i18n/core';
import { applyCurrency, tDynamic } from './i18n/index.svelte';
import { priceArgs, priceUnit, toShown, toStored } from './money';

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

interface Case {
  lang: Locale;
  currency: string | null;
  key: string;
  args: MessageArgs;
  expected: string;
}

describe('prices in backend reasons', () => {
  // The same fixture as `tests/i18n/test_money.py`: panel and notifications say the same.
  const read = (path: string): unknown =>
    JSON.parse(readFileSync(resolve(__dirname, '../../..', path), 'utf8'));
  const cases = read('tests/fixtures/price_texts.json') as Case[];
  // The backend catalogue: the bundled one leaves out the texts only the backend shows.
  const translator = createTranslator({
    en: read('suncore/i18n/catalogue/en.json') as Catalogue,
    de: read('suncore/i18n/catalogue/de.json') as Catalogue,
  });
  it.each(cases)('$lang $currency $key', ({ lang, currency, key, args, expected }) => {
    expect(translator.render(lang, key, priceArgs(key, args, currency, lang))).toBe(expected);
  });

  it('use the currency of the region', () => {
    applyCurrency('EUR');
    expect(tDynamic('planner.battery.feed_in_value', { price: 0.0727 })).toContain('7.27 ct/kWh');
    applyCurrency(null);
  });
});

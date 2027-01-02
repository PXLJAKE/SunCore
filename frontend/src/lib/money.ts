// SPDX-License-Identifier: Apache-2.0
// Prices per kWh as people read them: in cents, not in euros. Only what is shown and typed;
// everything stored and sent stays in the currency itself (currency/kWh).

/** Currencies whose prices per kWh are quoted in the hundredth, with its sign. */
const MINOR: Readonly<Record<string, string>> = {
  EUR: 'ct',
  USD: '¢',
  CAD: '¢',
  AUD: 'c',
  NZD: 'c',
  GBP: 'p',
  CHF: 'Rp.',
  DKK: 'øre',
  NOK: 'øre',
  SEK: 'öre',
  PLN: 'gr',
};

export interface PriceUnit {
  /** `ct`, or the currency code where no smaller unit is in use. */
  sign: string;
  /** Shown number = stored number x factor. */
  factor: 1 | 100;
}

export function priceUnit(currency: string | null | undefined): PriceUnit {
  const sign = MINOR[currency ?? ''];
  return sign ? { sign, factor: 100 } : { sign: currency ?? '', factor: 1 };
}

// Twelve digits cut the binary rest (0.07 x 100 = 7.000000000000001) and keep what was typed.
const clean = (v: number): number => Number(v.toPrecision(12));

export const toShown = (v: number, unit: PriceUnit): number => clean(v * unit.factor);
export const toStored = (v: number, unit: PriceUnit): number => clean(v / unit.factor);

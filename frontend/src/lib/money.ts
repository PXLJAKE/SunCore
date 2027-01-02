// SPDX-License-Identifier: Apache-2.0
// Prices per kWh as people read them: in cents, not in euros. Only what is shown and typed;
// everything stored and sent stays in the currency itself (currency/kWh).
import type { Locale, MessageArgs } from './i18n/core';
import { numberFormat } from './i18n/format';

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

const PRICE_ARGS = ['price', 'later_price', 'surcharge'] as const;
/** Messages whose `price` is not per kWh (the capacity price is per kW and month). */
const OTHER_PRICE_KEYS: readonly string[] = ['planner.grid.peak'];

/**
 * The arguments of a backend reason with its prices per kWh written out: `34.41 ct/kWh`. The
 * backend sends plain numbers in the currency per kWh. Twin of `suncore/i18n/money.py`.
 */
export function priceArgs(
  key: string,
  args: MessageArgs | undefined,
  currency: string | null | undefined,
  locale: Locale,
): MessageArgs | undefined {
  if (!args || OTHER_PRICE_KEYS.includes(key)) return args;
  const { sign, factor } = priceUnit(currency);
  const digits = factor === 100 ? [1, 2] : [3, 3];
  const format = numberFormat(locale, {
    minimumFractionDigits: digits[0],
    maximumFractionDigits: digits[1],
  });
  const out = { ...args };
  for (const name of PRICE_ARGS) {
    const raw = args[name];
    // The safety layer sends the price as text, or `unknown`.
    const value = typeof raw === 'string' && raw.trim() !== '' ? Number(raw) : raw;
    if (typeof value === 'number' && Number.isFinite(value))
      out[name] = `${format.format(clean(value * factor))}${sign && ` ${sign}`}/kWh`;
  }
  return out;
}

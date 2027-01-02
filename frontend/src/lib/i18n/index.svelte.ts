// SPDX-License-Identifier: Apache-2.0
// Reactive i18n: `t(key, args)` re-renders when the locale changes.
import en from './locales/en.json';
import {
  createTranslator,
  resolveLocale,
  type Catalogue,
  type Locale,
  type MessageArgs,
} from './core';
import {
  formatDateTime,
  numberFormat,
  formatPercentValue,
  formatPower,
  formatTime,
  clockParts,
  validZone,
} from './format';
import { priceArgs } from '../money';

export type MessageKey = keyof typeof en;

// English is eager: it is the typed source of keys and the fallback for any missing key, so no
// raw key is ever shown. Every other language is a separate chunk that is fetched only when it
// is the active language (browser or region.language); first paint carries one catalogue.
const translator = createTranslator({ en });
const LOADERS: Partial<Record<Locale, () => Promise<Catalogue>>> = {
  de: () => import('./locales/de.json').then((m) => m.default),
};

/** Make the catalogue of `locale` available (no-op for English and for loaded ones). */
export async function loadLocale(locale: Locale): Promise<void> {
  if (!translator.loaded(locale)) {
    const load = LOADERS[locale];
    if (load) translator.set(locale, await load());
  }
  if (rolesWanted) await loadRoles(locale);
}

const ROLE_LOADERS: Record<Locale, () => Promise<{ default: Catalogue }>> = {
  en: () => import('./locales/en.json?roles'),
  de: () => import('./locales/de.json?roles'),
};
const rolesLoaded: Partial<Record<Locale, boolean>> = {};
let rolesWanted = false;

async function loadRoles(locale: Locale): Promise<void> {
  if (rolesLoaded[locale]) return;
  translator.extend(locale, (await ROLE_LOADERS[locale]()).default);
  rolesLoaded[locale] = true;
  i18n.loaded += 1;
}

/**
 * The descriptions of the template roles, for the views that map entities (setup, settings):
 * a lazy chunk of the active language, and of every language chosen afterwards.
 */
export function loadRoleTexts(): Promise<void> {
  rolesWanted = true;
  return loadRoles(i18n.locale);
}

function initialLocale(): Locale {
  if (typeof navigator === 'undefined') return 'en';
  return resolveLocale(navigator.languages?.length ? navigator.languages : navigator.language);
}

class I18n {
  locale = $state<Locale>(initialLocale());
  /** Home Assistant's time zone (region section); `undefined` = the browser's. */
  timeZone = $state<string | undefined>(undefined);
  /** The region's currency: prices in a reason are written in its cents. */
  currency = $state<string | undefined>(undefined);
  /** Bumped when a lazy catalogue arrives, so `t()` callers render again. */
  loaded = $state(0);

  private wanted: Locale = this.locale;

  /**
   * Switch the language. The text changes once its catalogue is there (English shows until
   * then); a newer request wins over a slower older one.
   */
  setLocale(locale: Locale): void {
    this.wanted = locale;
    const apply = () => {
      if (this.wanted !== locale) return;
      this.locale = locale;
      if (typeof document !== 'undefined') document.documentElement.lang = locale;
    };
    if (translator.loaded(locale) && (!rolesWanted || rolesLoaded[locale])) apply();
    else void loadLocale(locale).then(apply, () => undefined);
  }
}

export const i18n = new I18n();

/** Show times in the configured zone, as Home Assistant does (not the tablet's own). */
export function applyTimeZone(zone: string | null | undefined): void {
  i18n.timeZone = validZone(zone);
}

/** The currency of the region section, for the prices in backend reasons. */
export function applyCurrency(currency: string | null | undefined): void {
  i18n.currency = currency ?? undefined;
}

/** Hour and minute of a moment in the display zone. */
export function tClock(date: Date): { hour: number; minute: number } {
  return clockParts(date, i18n.timeZone);
}

/** The language preference of the region section: `auto` follows the browser. */
/** Load the catalogue of the language the page starts in (call before the first render). */
export function preloadInitialLocale(): Promise<void> {
  return loadLocale(initialLocale());
}

export function applyLanguage(pref: 'auto' | 'en' | 'de'): void {
  i18n.setLocale(pref === 'auto' ? initialLocale() : pref);
}

/** Typed lookup: unknown keys fail `svelte-check`. */
export function t(key: MessageKey, args?: MessageArgs): string {
  void i18n.loaded;
  return translator.render(i18n.locale, key, args);
}

/**
 * Lookup for keys that arrive from the backend (reasons, `api.error.*`). Unknown keys render
 * as `fallback` instead of exposing a raw key to the user.
 */
export function tDynamic(
  key: string,
  args: MessageArgs | undefined,
  fallback: MessageKey = 'reason.unknown',
): string {
  void i18n.loaded;
  if (!translator.has(key) && !translator.has(key, i18n.locale))
    return translator.render(i18n.locale, fallback, { key });
  return translator.render(i18n.locale, key, priceArgs(key, args, i18n.currency, i18n.locale));
}

/** Whether the catalogue has `key` (backend ids such as template names may not be translated). */
export function hasMessage(key: string): boolean {
  void i18n.loaded;
  // The late texts of English are not loaded next to another language.
  return translator.has(key, i18n.locale) || translator.has(key);
}

let paramsLoad: Promise<void> | null = null;

/**
 * The `param.*` catalogue (names, help texts, group titles of the parameter registry) is large
 * and only the expert area needs it: it is a separate chunk, loaded on first use.
 */
export function loadParamCatalogue(): Promise<void> {
  paramsLoad ??= Promise.all([
    import('./locales/params.en.json'),
    import('./locales/params.de.json'),
  ])
    .then(([en, de]) => {
      translator.extend('en', en.default);
      translator.extend('de', de.default);
      i18n.loaded += 1;
    })
    .catch((e: unknown) => {
      paramsLoad = null; // allow a retry
      throw e;
    });
  return paramsLoad;
}

export function tPower(watts: number): string {
  const p = formatPower(watts, i18n.locale);
  return t(p.unit === 'kw' ? 'unit.kw' : 'unit.w', { value: p.text });
}

export function tPercent(pct: number): string {
  return t('unit.percent', { value: formatPercentValue(pct, i18n.locale) });
}

export function tTime(date: Date): string {
  return formatTime(date, i18n.locale, i18n.timeZone);
}

export function tDateTime(date: Date): string {
  return formatDateTime(date, i18n.locale, i18n.timeZone);
}

/** Locale-aware number, e.g. `tNumber(3.5, { maximumFractionDigits: 1 })`. */
export function tNumber(value: number, options: Intl.NumberFormatOptions = {}): string {
  return numberFormat(i18n.locale, options).format(value);
}

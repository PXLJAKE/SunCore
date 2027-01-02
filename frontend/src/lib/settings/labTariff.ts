// SPDX-License-Identifier: Apache-2.0
// The short tariff form of Labs: a fixed price, a sensor with end prices, or exchange
// prices plus what comes on top. Any other tariff stays as the full tariff step stored it.
import type { TariffConfig } from '../api/types';
import { emptyRef, toRef, type RefField } from '../wizard/forms';
import { emptyFormula, tariffFormFromConfig, type TariffForm } from '../wizard/tariffForm';

export const EXCHANGE_TEMPLATE = 'epex_predictor.price';
export type LabTariffKind = 'fixed' | 'end_price' | 'exchange' | 'other';

export interface LabTariffForm {
  kind: LabTariffKind;
  fixed: number | null;
  sensor: RefField;
  /** Everything on top of the exchange price per kWh, VAT included (as people read a bill). */
  surcharge: number | null;
  vatPct: number | null;
}

const round = (v: number): number => Math.round(v * 1e6) / 1e6;

export function labTariffForm(cfg: TariffConfig | null, usualVatPct: number): LabTariffForm {
  const t = tariffFormFromConfig(cfg);
  const known = t.importKind === 'dynamic' && t.importTemplateId === EXCHANGE_TEMPLATE;
  const exchange = known && t.priceIncludes !== 'all_in';
  const f = t.formula;
  const vat = exchange && t.formulaEnabled ? (f.vatPct ?? 0) : usualVatPct;
  const net = (f.gridFee ?? 0) + (f.levies ?? 0) + (f.margin ?? 0);
  return {
    kind:
      t.importKind === 'fixed' ? 'fixed' : exchange ? 'exchange' : known ? 'end_price' : 'other',
    fixed: t.importFixed,
    sensor: known ? t.priceEntity : emptyRef(),
    surcharge: exchange && t.formulaEnabled ? round(net * (1 + vat / 100)) : null,
    vatPct: vat,
  };
}

/** The tariff with this choice (feed-in stays); `null` while a field is missing. */
export function withLabTariff(cfg: TariffConfig | null, f: LabTariffForm): TariffForm | null {
  const form = tariffFormFromConfig(cfg);
  if (f.kind === 'fixed') {
    if (f.fixed == null) return null;
    return { ...form, importKind: 'fixed', importFixed: f.fixed };
  }
  const sensor = toRef(f.sensor, false);
  if (f.kind === 'other' || !sensor) return null;
  const dynamic: TariffForm = {
    ...form,
    importKind: 'dynamic',
    dynamicSource: 'template',
    importTemplateId: EXCHANGE_TEMPLATE,
    priceEntity: f.sensor,
    roleEntities: {},
    actionParams: {},
    seriesKey: null,
    priceIncludes: 'all_in',
    formulaEnabled: false,
    formula: emptyFormula(),
    // The same sensor goes on with a forecast where the published prices end.
    forecastEntity: sensor,
  };
  if (f.kind === 'end_price') return dynamic;
  if (f.surcharge == null || f.vatPct == null) return null;
  return {
    ...dynamic,
    priceIncludes: null,
    formulaEnabled: true,
    formula: {
      ...emptyFormula(),
      // Stored without rounding: a round value typed here has to come back as typed.
      margin: f.surcharge / (1 + f.vatPct / 100),
      vatPct: f.vatPct,
    },
  };
}

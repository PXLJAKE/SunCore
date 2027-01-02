// SPDX-License-Identifier: Apache-2.0
// The short tariff form of Labs: a fixed price, or exchange prices plus what comes on top. Any
// other tariff stays as the full tariff step stored it.
import type { TariffConfig } from '../api/types';
import { emptyRef, toRef, type RefField } from '../wizard/forms';
import { emptyFormula, tariffFormFromConfig, type TariffForm } from '../wizard/tariffForm';

export const EXCHANGE_TEMPLATE = 'epex_predictor.price';
export type LabTariffKind = 'fixed' | 'exchange' | 'other';

export interface LabTariffForm {
  kind: LabTariffKind;
  fixed: number | null;
  sensor: RefField;
  /** Everything on top of the exchange price per kWh, VAT included (as people read a bill). */
  surcharge: number | null;
  vatPct: number | null;
}

const round = (v: number): number => Math.round(v * 1e5) / 1e5;

export function labTariffForm(cfg: TariffConfig | null, usualVatPct: number): LabTariffForm {
  const t = tariffFormFromConfig(cfg);
  const exchange = t.importKind === 'dynamic' && t.importTemplateId === EXCHANGE_TEMPLATE;
  const f = t.formula;
  const vat = exchange && t.formulaEnabled ? (f.vatPct ?? 0) : usualVatPct;
  const net = (f.gridFee ?? 0) + (f.levies ?? 0) + (f.margin ?? 0);
  return {
    kind: t.importKind === 'fixed' ? 'fixed' : exchange ? 'exchange' : 'other',
    fixed: t.importFixed,
    sensor: exchange ? t.priceEntity : emptyRef(),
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
  if (f.kind !== 'exchange' || !sensor || f.surcharge == null || f.vatPct == null) return null;
  return {
    ...form,
    importKind: 'dynamic',
    dynamicSource: 'template',
    importTemplateId: EXCHANGE_TEMPLATE,
    priceEntity: f.sensor,
    roleEntities: {},
    actionParams: {},
    seriesKey: null,
    priceIncludes: null,
    formulaEnabled: true,
    formula: {
      ...emptyFormula(),
      margin: round(f.surcharge / (1 + f.vatPct / 100)),
      vatPct: f.vatPct,
    },
    // The same sensor goes on with a forecast where the published prices end.
    forecastEntity: sensor,
  };
}

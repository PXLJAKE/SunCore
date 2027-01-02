// SPDX-License-Identifier: Apache-2.0
import { describe, expect, it } from 'vitest';
import type { TariffConfig } from '../api/types';
import { tariffFromForm } from '../wizard/tariffForm';
import { EXCHANGE_TEMPLATE, labTariffForm, withLabTariff } from './labTariff';

const FIXED: TariffConfig = {
  schema_version: 3,
  import: { kind: 'fixed', fixed_price: 0.34 },
  export: { kind: 'fixed', fixed_price: 0.07, tiers: [], remunerate_negative: false },
};

describe('labs tariff', () => {
  it('exchange prices get surcharge and VAT, and come back as typed', () => {
    const form = {
      ...labTariffForm(FIXED, 19),
      kind: 'exchange' as const,
      surcharge: 0.18,
    };
    form.sensor = { ...form.sensor, entity_id: 'sensor.epex' };
    const cfg = tariffFromForm(withLabTariff(FIXED, form)!);
    expect(cfg.import.template_id).toBe(EXCHANGE_TEMPLATE);
    expect(cfg.import.forecast_entity?.entity_id).toBe('sensor.epex');
    expect(cfg.export.fixed_price).toBe(0.07);
    const f = cfg.import.formula!;
    expect((0.1 + f.margin!) * (1 + f.vat_pct! / 100)).toBeCloseTo(0.1 * 1.19 + 0.18, 4);
    const again = labTariffForm(cfg, 0);
    expect(again).toMatchObject({ kind: 'exchange', vatPct: 19 });
    expect(again.surcharge).toBeCloseTo(0.18, 4);
  });

  it('a surcharge far below a cent comes back as typed', () => {
    const form = { ...labTariffForm(FIXED, 19), kind: 'exchange' as const, surcharge: 0.00018 };
    form.sensor = { ...form.sensor, entity_id: 'sensor.epex' };
    const cfg = tariffFromForm(withLabTariff(FIXED, form)!);
    expect(labTariffForm(cfg, 0).surcharge).toBe(0.00018);
  });

  it('a sensor with end prices gets nothing on top', () => {
    const form = { ...labTariffForm(FIXED, 19), kind: 'end_price' as const };
    expect(withLabTariff(FIXED, form)).toBeNull();
    form.sensor = { ...form.sensor, entity_id: 'sensor.epex' };
    const cfg = tariffFromForm(withLabTariff(FIXED, form)!);
    expect(cfg.import).toMatchObject({ price_includes: 'all_in', formula: null });
    expect(cfg.import.forecast_entity?.entity_id).toBe('sensor.epex');
    expect(labTariffForm(cfg, 19)).toMatchObject({
      kind: 'end_price',
      sensor: { entity_id: 'sensor.epex' },
    });
  });

  it('back to a fixed price leaves nothing of the source', () => {
    const cfg = tariffFromForm(withLabTariff(FIXED, { ...labTariffForm(FIXED, 19), fixed: 0.3 })!);
    expect(cfg.import).toMatchObject({ kind: 'fixed', fixed_price: 0.3, formula: null });
    expect(cfg.import.forecast_entity).toBeUndefined();
  });

  it('asks for what is missing and keeps another tariff alone', () => {
    const form = labTariffForm(FIXED, 19);
    expect(withLabTariff(FIXED, { ...form, fixed: null })).toBeNull();
    expect(withLabTariff(FIXED, { ...form, kind: 'exchange' })).toBeNull();
    const tou = { ...FIXED, import: { kind: 'dynamic', template_id: 'tibber.price' } };
    expect(labTariffForm(tou as TariffConfig, 19).kind).toBe('other');
  });
});

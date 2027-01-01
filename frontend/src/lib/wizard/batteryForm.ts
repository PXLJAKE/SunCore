// SPDX-License-Identifier: Apache-2.0
// Battery section (Phase 4, ADR-0013) <-> form: adapter and its entities, the model the planner
// uses, strategy and risk level, the grid-charge policy and the self-sufficiency weight. Fields
// without a form field yet (the periodic calibration charge, `fallback_measured`) are carried
// through unchanged so that saving never drops them.
import type {
  BatteryAdapterSuggestion,
  BatterySettings,
  BatteryStrategy,
  ModbusLink,
  RiskLevel,
  WeeklySchedule,
} from '../api/types';
import { emptyRef, fromRef, toRef, type RefField } from './forms';
import { scheduleFromApi, scheduleToApi, type WindowRow } from './scheduleForm';

export interface ModbusForm {
  hub: string;
  slave: number | null;
  byteOrder: ModbusLink['byte_order'];
  heartbeatS: number | null;
  fallbackTimeoutS: number | null;
  /** The timeout set in the inverter's web server (charge set-point, ADR-0024). */
  setpointTimeoutS: number | null;
}

export interface BatteryForm {
  /** Template id of the battery adapter; `''` = observe only (SunCore never writes). */
  adapterTemplateId: string;
  /** Role of the adapter template -> entity. */
  entities: Record<string, RefField>;
  modbus: ModbusForm;
  // The model (kWh and percent in the form, Wh and a 0..1 share in the document).
  capacityKwh: number | null;
  maxChargeW: number | null;
  maxDischargeW: number | null;
  chargeEfficiencyPct: number | null;
  dischargeEfficiencyPct: number | null;
  reservePct: number | null;
  bmsDriftMarginPct: number | null;
  maxSocPct: number | null;
  degradationCostPerKwh: number | null;
  gridChargeMarginPerKwh: number | null;
  strategy: BatteryStrategy;
  risk: RiskLevel;
  /** Lower bound of the morning buffer; `null` = learnt only. */
  morningBufferPct: number | null;
  bridgeNextDay: boolean;
  gridChargeEnabled: boolean;
  /** The prices decide (ADR-0023): charge only when it pays after losses, wear and margin. */
  gridChargeEconomic: boolean;
  /** Most grid charging power (W); `null` = the battery's own limit. */
  gridChargeMaxPowerW: number | null;
  gridChargeMaxPrice: number | null;
  gridChargeSchedule: WindowRow[];
  autarkyWeightPerKwh: number | null;
  /** Highest current per phase while charging from the grid; `null` = not limited. */
  phaseLimitA: number | null;
  /** Plan with the learned capacity and efficiency (ADR-0027). */
  learnModel: boolean;
  /** Entity with the minimum SoC set in the inverter (read only). */
  inverterMinSoc: RefField;
  seasonEnabled: boolean;
  seasonReservePct: number | null;
  seasonFrom: number;
  seasonTo: number;
  // Carried through unchanged.
  calibration: BatterySettings['calibration'] | null;
  fallbackMeasured: boolean;
  setpointMeasured: boolean;
  /** What the measurement was taken on (adapter, modbus link, fallback timer) when loaded. */
  fallbackBasis: string;
  /** The same for "a grid charge ends without SunCore". */
  setpointBasis: string;
  schemaVersion: number;
}

/** The setup a fallback measurement belongs to: another adapter, link or timer voids it. */
export function fallbackKey(f: BatteryForm): string {
  const m = f.modbus;
  return [
    f.adapterTemplateId,
    m.hub.trim(),
    m.slave,
    m.byteOrder,
    m.fallbackTimeoutS,
    m.setpointTimeoutS,
  ].join('|');
}

/** Whether the stored "fallback measured" still holds for the form as it is now. */
export const fallbackStillMeasured = (f: BatteryForm): boolean =>
  f.fallbackMeasured && fallbackKey(f) === f.fallbackBasis;

/** Also the entities: another start switch or a missing charge target voids the confirmation. */
const setpointKey = (f: BatteryForm): string =>
  [
    fallbackKey(f),
    ...Object.entries(f.entities)
      .map(([role, e]) => `${role}=${e.entity_id.trim()}`)
      .filter((pair) => !pair.endsWith('='))
      .sort(),
  ].join('|');

export const setpointStillMeasured = (f: BatteryForm): boolean =>
  f.setpointMeasured && setpointKey(f) === f.setpointBasis;

/** The user confirms (or takes back) that a grid charge ends without SunCore on this setup. */
export function setSetpointMeasured(f: BatteryForm, measured: boolean): void {
  f.setpointMeasured = measured;
  f.setpointBasis = setpointKey(f);
}

/** Site values that fill an empty model (the battery of the site section). */
export interface ModelDefaults {
  capacityKwh?: number | null;
  maxChargeW?: number | null;
  maxDischargeW?: number | null;
  minSocPct?: number | null;
  maxSocPct?: number | null;
}

const pct = (share: number): number => Math.round(share * 10000) / 100;
const share = (percent: number): number => Math.round(percent * 100) / 10000;
const round = (v: number, digits = 3): number => Number(v.toFixed(digits));

export const DEFAULT_MODBUS: ModbusForm = {
  hub: 'modbus_hub',
  slave: 71,
  byteOrder: 'little',
  heartbeatS: 20,
  fallbackTimeoutS: 60,
  setpointTimeoutS: 60,
};

export const PHASE_ROLES = ['phase_current_l1', 'phase_current_l2', 'phase_current_l3'] as const;

export function emptyBatteryForm(defaults: ModelDefaults = {}): BatteryForm {
  return {
    adapterTemplateId: '',
    entities: {},
    modbus: { ...DEFAULT_MODBUS },
    capacityKwh: defaults.capacityKwh ?? null,
    maxChargeW: defaults.maxChargeW ?? null,
    maxDischargeW: defaults.maxDischargeW ?? null,
    chargeEfficiencyPct: 95,
    dischargeEfficiencyPct: 95,
    reservePct: defaults.minSocPct ?? 10,
    bmsDriftMarginPct: 5,
    maxSocPct: defaults.maxSocPct ?? 100,
    degradationCostPerKwh: 0.04,
    gridChargeMarginPerKwh: 0.03,
    strategy: 'self_consumption',
    risk: 'cautious',
    morningBufferPct: null,
    bridgeNextDay: true,
    gridChargeEnabled: false,
    gridChargeEconomic: true,
    gridChargeMaxPowerW: null,
    gridChargeMaxPrice: null,
    gridChargeSchedule: [],
    autarkyWeightPerKwh: 0.01,
    learnModel: true,
    inverterMinSoc: emptyRef(),
    seasonEnabled: false,
    seasonReservePct: 30,
    seasonFrom: 3,
    seasonTo: 10,
    calibration: null,
    phaseLimitA: null,
    fallbackMeasured: false,
    setpointMeasured: false,
    fallbackBasis: '',
    setpointBasis: '',
    schemaVersion: 1,
  };
}

export function batteryFormFromConfig(
  cfg: BatterySettings | null,
  defaults: ModelDefaults = {},
): BatteryForm {
  const form = emptyBatteryForm(defaults);
  if (!cfg) return form;
  form.adapterTemplateId = cfg.adapter_template_id ?? '';
  form.entities = Object.fromEntries(
    Object.entries(cfg.entities ?? {}).map(([role, ref]) => [role, fromRef(ref)]),
  );
  const m = cfg.model;
  if (m) {
    form.capacityKwh = round(m.capacity_wh / 1000);
    form.maxChargeW = m.max_charge_w;
    form.maxDischargeW = m.max_discharge_w;
    form.chargeEfficiencyPct = pct(m.charge_efficiency ?? 0.95);
    form.dischargeEfficiencyPct = pct(m.discharge_efficiency ?? 0.95);
    form.reservePct = m.reserve_pct ?? 10;
    form.bmsDriftMarginPct = m.bms_drift_margin_pct ?? 5;
    form.maxSocPct = m.max_soc_pct ?? 100;
    form.degradationCostPerKwh = m.degradation_cost_per_kwh ?? 0.04;
    form.gridChargeMarginPerKwh = m.grid_charge_margin_per_kwh ?? 0.03;
  }
  form.strategy = cfg.strategy ?? 'self_consumption';
  form.risk = cfg.risk ?? 'cautious';
  form.morningBufferPct = cfg.morning_buffer_pct ?? null;
  form.bridgeNextDay = cfg.bridge_next_day ?? true;
  form.gridChargeEnabled = cfg.grid_charge?.enabled ?? false;
  // A policy that is switched on keeps its rules; otherwise the automatic mode is the offer.
  form.gridChargeEconomic = form.gridChargeEnabled ? (cfg.grid_charge?.economic ?? false) : true;
  form.gridChargeMaxPowerW = cfg.grid_charge?.max_power_w ?? null;
  form.gridChargeMaxPrice = cfg.grid_charge?.max_price ?? null;
  form.gridChargeSchedule = scheduleFromApi(cfg.grid_charge?.schedule);
  form.autarkyWeightPerKwh = cfg.autarky_weight_per_kwh ?? 0.01;
  form.learnModel = cfg.learn_model ?? true;
  form.inverterMinSoc = fromRef(cfg.inverter_min_soc);
  const season = cfg.seasonal_reserve;
  if (season) {
    form.seasonEnabled = true;
    form.seasonReservePct = season.reserve_pct;
    form.seasonFrom = season.first_month;
    form.seasonTo = season.last_month;
  }
  form.calibration = cfg.calibration ?? null;
  form.fallbackMeasured = cfg.fallback_measured ?? false;
  form.setpointMeasured = cfg.setpoint_measured ?? false;
  form.phaseLimitA = cfg.phase_limit_a ?? null;
  form.schemaVersion = cfg.schema_version ?? 1;
  if (cfg.modbus) {
    form.modbus = {
      hub: cfg.modbus.hub ?? 'modbus_hub',
      slave: cfg.modbus.slave,
      byteOrder: cfg.modbus.byte_order,
      heartbeatS: cfg.modbus.heartbeat_s ?? 20,
      fallbackTimeoutS: cfg.modbus.fallback_timeout_s ?? 60,
      setpointTimeoutS: cfg.modbus.setpoint_timeout_s ?? 60,
    };
  }
  form.fallbackBasis = fallbackKey(form);
  form.setpointBasis = setpointKey(form);
  return form;
}

/** Fill the form with a suggested adapter and its entities; the user still saves it. */
export function applySuggestion(form: BatteryForm, s: BatteryAdapterSuggestion): void {
  form.adapterTemplateId = s.template_id;
  form.entities = Object.fromEntries(
    Object.entries(s.entities).map(([role, id]) => [role, { ...emptyRef(), entity_id: id }]),
  );
}

/** Capacity and both power limits are what the planner needs; without them there is no model. */
export const hasModel = (f: BatteryForm): boolean =>
  f.capacityKwh != null &&
  f.capacityKwh > 0 &&
  f.maxChargeW != null &&
  f.maxChargeW > 0 &&
  f.maxDischargeW != null &&
  f.maxDischargeW > 0;

export type BatteryFormError =
  | 'grid_charge_needs_rule'
  | 'adapter_entities_missing'
  | 'phase_currents_missing'
  | 'modbus_incomplete'
  | 'heartbeat_too_slow';

/** Problems the step reports itself (the server validates the rest). */
export function validateBatteryForm(f: BatteryForm, usesModbus: boolean): BatteryFormError[] {
  const errors: BatteryFormError[] = [];
  const limited =
    f.gridChargeEconomic || f.gridChargeMaxPrice != null || f.gridChargeSchedule.length > 0;
  if (f.gridChargeEnabled && !limited) {
    errors.push('grid_charge_needs_rule');
  }
  const phases = PHASE_ROLES.map((r) => f.entities[r]?.entity_id.trim() ?? '');
  if (f.adapterTemplateId !== '' && f.phaseLimitA != null && phases.includes('')) {
    errors.push('phase_currents_missing');
  }
  if (usesModbus) {
    const m = f.modbus;
    if (
      m.hub.trim() === '' ||
      m.slave == null ||
      m.heartbeatS == null ||
      m.fallbackTimeoutS == null ||
      m.setpointTimeoutS == null
    ) {
      errors.push('modbus_incomplete');
    } else if (m.heartbeatS * 3 > m.fallbackTimeoutS) {
      errors.push('heartbeat_too_slow');
    }
  }
  return errors;
}

/**
 * The document to store. `usesModbus` says whether the chosen adapter's driver is
 * `kostal_modbus` (the form keeps the link fields around while the user switches adapters).
 */
export function batteryFromForm(form: BatteryForm, usesModbus: boolean): BatterySettings {
  const entities: NonNullable<BatterySettings['entities']> = {};
  if (form.adapterTemplateId !== '') {
    for (const [role, field] of Object.entries(form.entities)) {
      const ref = toRef(field, false);
      if (ref) entities[role] = ref;
    }
  }
  const schedule: WeeklySchedule | null = scheduleToApi(form.gridChargeSchedule);
  return {
    schema_version: form.schemaVersion,
    adapter_template_id: form.adapterTemplateId === '' ? null : form.adapterTemplateId,
    entities,
    model: hasModel(form)
      ? {
          capacity_wh: Math.round(form.capacityKwh! * 1000),
          max_charge_w: form.maxChargeW!,
          max_discharge_w: form.maxDischargeW!,
          charge_efficiency: share(form.chargeEfficiencyPct ?? 95),
          discharge_efficiency: share(form.dischargeEfficiencyPct ?? 95),
          reserve_pct: form.reservePct ?? 10,
          bms_drift_margin_pct: form.bmsDriftMarginPct ?? 5,
          max_soc_pct: form.maxSocPct ?? 100,
          degradation_cost_per_kwh: form.degradationCostPerKwh ?? 0.04,
          grid_charge_margin_per_kwh: form.gridChargeMarginPerKwh ?? 0.03,
        }
      : null,
    strategy: form.strategy,
    grid_charge: {
      enabled: form.gridChargeEnabled,
      max_price: form.gridChargeMaxPrice,
      schedule,
      economic: form.gridChargeEconomic,
      max_power_w: form.gridChargeMaxPowerW,
    },
    calibration: form.calibration ?? { enabled: false, interval_days: 30, target_soc_pct: 100 },
    risk: form.risk,
    morning_buffer_pct: form.morningBufferPct,
    bridge_next_day: form.bridgeNextDay,
    autarky_weight_per_kwh: form.autarkyWeightPerKwh ?? 0.01,
    modbus:
      usesModbus && form.adapterTemplateId !== ''
        ? {
            hub: form.modbus.hub.trim(),
            slave: form.modbus.slave ?? 71,
            byte_order: form.modbus.byteOrder,
            heartbeat_s: form.modbus.heartbeatS ?? 20,
            fallback_timeout_s: form.modbus.fallbackTimeoutS ?? 60,
            setpoint_timeout_s: form.modbus.setpointTimeoutS ?? 60,
          }
        : null,
    fallback_measured: fallbackStillMeasured(form),
    setpoint_measured: setpointStillMeasured(form),
    phase_limit_a: form.adapterTemplateId === '' ? null : form.phaseLimitA,
    learn_model: form.learnModel,
    inverter_min_soc: toRef(form.inverterMinSoc, false),
    seasonal_reserve:
      form.seasonEnabled && form.seasonReservePct != null
        ? {
            reserve_pct: form.seasonReservePct,
            first_month: form.seasonFrom,
            last_month: form.seasonTo,
          }
        : null,
  };
}

export { emptyRef };

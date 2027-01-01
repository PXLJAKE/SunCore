// SPDX-License-Identifier: Apache-2.0
// Goals and operating-mode sections <-> forms.
import type { GoalsConfig, OneOffGoal, OperatingMode, OperationConfig } from '../api/types';

export interface GoalsForm {
  targetEnabled: boolean;
  targetSoc: number | null;
  targetTime: string;
  climateBeforeExport: boolean;
  /** Goals v2: `true` = the grid-charge schedule is the night window 22:00-06:00. It never
   * enables grid charging (that is the battery section's policy). */
  gridChargeNightOnly: boolean;
  /** The stored schedule (may be a custom one); sent back unchanged while the checkbox stays
   * on. Only switching the checkbox off replaces it (with `null`). */
  storedSchedule: GoalsConfig['grid_charge_schedule'] | null;
  /** The one-off goal; set on the goals page only and carried through unchanged here. */
  oneOff: OneOffGoal | null;
}

/** The night window goals v1's `grid_charge_night_only` migrates to (22:00-06:00 daily). */
export const NIGHT_SCHEDULE: NonNullable<GoalsConfig['grid_charge_schedule']> = {
  windows: [{ days: [0, 1, 2, 3, 4, 5, 6], start: '22:00', end: '06:00' }],
};

export const DEFAULT_TARGET_TIME = '18:00';

export function goalsFormFromConfig(cfg: GoalsConfig | null): GoalsForm {
  return {
    targetEnabled: cfg?.battery_target != null,
    targetSoc: cfg?.battery_target?.soc_pct ?? 100,
    targetTime: cfg?.battery_target?.time ?? DEFAULT_TARGET_TIME,
    climateBeforeExport: cfg?.climate_before_export ?? false,
    gridChargeNightOnly: cfg ? cfg.grid_charge_schedule != null : true,
    storedSchedule: cfg?.grid_charge_schedule ?? null,
    oneOff: cfg?.one_off ?? null,
  };
}

export function goalsFromForm(form: GoalsForm): GoalsConfig {
  return {
    schema_version: 2,
    battery_target:
      form.targetEnabled && form.targetSoc != null
        ? { soc_pct: form.targetSoc, time: form.targetTime }
        : null,
    climate_before_export: form.climateBeforeExport,
    grid_charge_schedule: form.gridChargeNightOnly ? (form.storedSchedule ?? NIGHT_SCHEDULE) : null,
    one_off: form.oneOff,
  };
}

export interface OperationForm {
  mode: OperatingMode;
  /** Explicit mode per device id; a missing entry is shadow (new devices always start there). */
  deviceModes: Record<string, OperatingMode>;
  /** The battery's mode is carried through unchanged (raised only with its identity token). */
  batteryMode: OperatingMode;
  /** Carried through unchanged: the inverter mode is set on its own endpoint (PR 6-G). */
  inverterMode: OperatingMode;
}

export function operationFormFromConfig(cfg: OperationConfig | null): OperationForm {
  return {
    mode: cfg?.mode ?? 'shadow',
    deviceModes: { ...(cfg?.device_modes ?? {}) },
    batteryMode: cfg?.battery_mode ?? 'shadow',
    inverterMode: cfg?.inverter_mode ?? 'shadow',
  };
}

/** Only non-shadow entries of existing devices are stored (a missing entry means shadow). */
export function operationFromForm(
  form: OperationForm,
  deviceIds: readonly string[],
): OperationConfig {
  const device_modes: Record<string, OperatingMode> = {};
  for (const id of deviceIds) {
    const mode = form.deviceModes[id];
    if (mode && mode !== 'shadow') device_modes[id] = mode;
  }
  return {
    schema_version: 1,
    mode: form.mode,
    device_modes,
    battery_mode: form.batteryMode,
    inverter_mode: form.inverterMode,
  };
}

export const TIME_PATTERN = /^([01]\d|2[0-3]):[0-5]\d$/;

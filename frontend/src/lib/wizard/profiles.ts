// SPDX-License-Identifier: Apache-2.0
// Quick profiles of step 8: one choice that sets the controls the planner already has. Nothing
// extra is stored: which profile is active is read off the controls, so changing one of them by
// hand shows "own settings", and an update never changes a stored configuration.
import type { BatteryForm } from './batteryForm';
import type { GoalsForm } from './goalsForm';

export const PROFILE_IDS = ['economic', 'self', 'reserve'] as const;
export type ProfileId = (typeof PROFILE_IDS)[number];

/** Reserve (%) the profile "reserve" asks for; a higher one of the user stays. */
export const RESERVE_PCT = 30;
/** The default tie-breaker: costs decide. */
export const COST_WEIGHT = 0.01;
/** Self-sufficiency first: keeps solar energy at home even where feeding in pays more. */
export const SELF_WEIGHT = 0.5;

type Forms = { battery: BatteryForm; goals: GoalsForm };

/** Grid charging where the prices alone decide (a stored limit would narrow it silently). */
const pricesDecide = (b: BatteryForm): boolean =>
  b.gridChargeEnabled &&
  b.gridChargeEconomic &&
  b.gridChargeMaxPrice == null &&
  b.gridChargeSchedule.length === 0;

/** The profile the controls amount to; `null` = the user's own settings. */
export function activeProfile({ battery: b, goals }: Forms): ProfileId | null {
  if (b.strategy === 'prefer_full') {
    const full = (b.reservePct ?? 0) >= RESERVE_PCT && b.autarkyWeightPerKwh === COST_WEIGHT;
    return full && pricesDecide(b) ? 'reserve' : null;
  }
  if (b.strategy !== 'self_consumption' || goals.targetEnabled) return null;
  if (!b.gridChargeEnabled) return b.autarkyWeightPerKwh === SELF_WEIGHT ? 'self' : null;
  return pricesDecide(b) && b.autarkyWeightPerKwh === COST_WEIGHT ? 'economic' : null;
}

/**
 * Set the controls of a profile in both forms (nothing is saved here). `usualReservePct` is the
 * reserve to return to when the profile "reserve" is left. The order of the devices, the charging
 * power, the risk level and "climate before export" stay as they are.
 */
export function applyProfile(id: ProfileId, forms: Forms, usualReservePct: number): void {
  const { battery: b, goals } = forms;
  const leavesReserve = activeProfile(forms) === 'reserve' && b.reservePct === RESERVE_PCT;
  b.strategy = id === 'reserve' ? 'prefer_full' : 'self_consumption';
  b.autarkyWeightPerKwh = id === 'self' ? SELF_WEIGHT : COST_WEIGHT;
  b.gridChargeEnabled = id !== 'self';
  if (id !== 'self') {
    b.gridChargeEconomic = true;
    b.gridChargeMaxPrice = null;
    b.gridChargeSchedule = [];
  }
  if (id === 'reserve') {
    b.reservePct = Math.max(b.reservePct ?? 0, RESERVE_PCT);
  } else {
    goals.targetEnabled = false;
    if (leavesReserve) b.reservePct = usualReservePct;
  }
}

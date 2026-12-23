// SPDX-License-Identifier: Apache-2.0
import { describe, expect, it } from 'vitest';
import { batteryFormFromConfig, batteryFromForm, emptyBatteryForm } from './batteryForm';
import { goalsFormFromConfig, goalsFromForm } from './goalsForm';
import { activeProfile, applyProfile, PROFILE_IDS, RESERVE_PCT } from './profiles';
import { emptyWindow } from './scheduleForm';

function own() {
  const battery = emptyBatteryForm({ capacityKwh: 10, maxChargeW: 5000, maxDischargeW: 5000 });
  Object.assign(battery, {
    strategy: 'target_by_time',
    risk: 'bold',
    reservePct: 12,
    gridChargeEnabled: true,
    gridChargeEconomic: false,
    gridChargeMaxPrice: 0.2,
    gridChargeMaxPowerW: 3000,
    gridChargeSchedule: [emptyWindow()],
  });
  const goals = goalsFormFromConfig(null);
  goals.targetEnabled = true;
  goals.climateBeforeExport = true;
  return { battery, goals };
}

describe('quick profiles', () => {
  it.each(PROFILE_IDS)('%s is recognised after it was set, stored and loaded', (id) => {
    for (const before of [null, ...PROFILE_IDS]) {
      const forms = own();
      if (before) applyProfile(before, forms, 12);
      applyProfile(id, forms, 12);
      expect(activeProfile(forms)).toBe(id);
      const loaded = {
        battery: batteryFormFromConfig(batteryFromForm(forms.battery, false)),
        goals: goalsFormFromConfig(goalsFromForm(forms.goals)),
      };
      expect(activeProfile(loaded)).toBe(id);
    }
  });

  it('leaves the controls no profile owns alone', () => {
    for (const id of PROFILE_IDS) {
      const forms = own();
      applyProfile(id, forms, 12);
      expect(forms.battery).toMatchObject({ risk: 'bold', gridChargeMaxPowerW: 3000 });
      expect(forms.goals.climateBeforeExport).toBe(true);
    }
  });

  it('shows own settings by default and after a control was changed', () => {
    expect(activeProfile(own())).toBeNull();
    expect(
      activeProfile({ battery: emptyBatteryForm(), goals: goalsFormFromConfig(null) }),
    ).toBeNull();
    const forms = own();
    applyProfile('economic', forms, 12);
    forms.battery.gridChargeMaxPrice = 0.1;
    expect(activeProfile(forms)).toBeNull();
    applyProfile('self', forms, 12);
    forms.goals.targetEnabled = true;
    expect(activeProfile(forms)).toBeNull();
    applyProfile('reserve', forms, 12);
    forms.battery.reservePct = 20;
    expect(activeProfile(forms)).toBeNull();
  });

  it('raises the reserve and takes only its own value back', () => {
    const forms = own();
    applyProfile('reserve', forms, 12);
    expect(forms.battery.reservePct).toBe(RESERVE_PCT);
    applyProfile('economic', forms, 12);
    expect(forms.battery.reservePct).toBe(12);
    forms.battery.reservePct = 50;
    applyProfile('reserve', forms, 12);
    expect(forms.battery.reservePct).toBe(50);
    applyProfile('self', forms, 12);
    expect(forms.battery.reservePct).toBe(50);
  });
});

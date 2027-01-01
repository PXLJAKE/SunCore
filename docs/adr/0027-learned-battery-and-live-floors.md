# ADR-0027: Learned battery values and the inverter's own minimum

- **Status:** proposed (default applies)
- **Date:** 2027-01-01
- **Deciders:** maintainer, lead engineer
- **Research:** trial of 24 to 31 December 2026 (5-minute data); `number.py` of
  `kostal_plenticore_battery_control`. Extends ADR-0013 decision 3.

## Context

Capacity and efficiency are typed in once and then age. In the trial the planner worked for a day
with 26 kWh for a battery that takes about 30.8 kWh. On 26 December the state of charge fell from
17 % to 6 % within minutes without the energy to explain it: naive learning would believe that.
The minimum state of charge exists twice, in the inverter and in SunCore, and the two drift apart
when the user changes the season in the inverter.

## Options considered

- **Full range (0 to 100 %) per cycle.** Simple, but the ends are where the battery management
  corrects its reading, and a winter battery rarely makes a full cycle.
- **Write the learned values into the settings.** One number, but the user's entry is lost and the
  safety layer would follow a learned value.
- **Runs inside the range, kept next to the settings.** Chosen.

## Decision

1. **Learning.** Every night, from the quarter hours of the last 60 days: runs of one direction above
   200 W between 15 and 95 %, at least 8 points each. A gap ends a run, and so does a step of more than
   twice what the energy explains plus 1.5 points. At least four runs and 100 points per direction;
   runs more than 20 % off the median are dropped. Results outside 60 to 120 % of the configured
   capacity are refused. No result leaves the last one in place.
2. **Inverter losses** are learned only from a *measured* house load, in quarter hours without PV.
   With a derived house load they cannot be seen, and the configured efficiency stays.
3. **Use.** Planner, risk model and backtest use the learned values. The safety gate and the
   controller keep the configured model. `battery.learn_model` (default on) switches it off. Another
   capacity entry voids the result.
4. **The inverter leads.** `battery.inverter_min_soc` names an entity SunCore only reads. An entity
   SunCore writes is refused: it would read back its own value. For `kostal_modbus_control` the
   attribute `inverter_min_soc` counts, never the state, which is the limit held over Modbus.
5. **Seasonal reserve** (`battery.seasonal_reserve`) for inverters without a minimum of their own.
6. **A live floor is never a written value.** Inverter minimum and seasonal reserve raise
   the floor of planner and risk model and the devices' reserve guard, never lower it. Battery
   commands keep the configured reserve: a value read from an entity must not become a floor SunCore
   writes, because a floor above the charge may make an inverter charge from the grid. At or above
   `max_soc_pct` the reading is ignored, and one that cannot be read keeps the last one; after a
   restart the configured reserve counts until the entity reports.

## Consequences

- The plan follows an ageing battery without the user doing anything; the page shows both values.
- A floor above the current charge makes the plan hold back newly stored energy, so later intervals
  can carry a discharge lock. The command stays bounded as before: no discharge, or a minimum at the
  live charge, never the live floor. The house then imports while the battery is held.
- The seasonal reserve shapes the plan; it is not a hard limit. Without SunCore's control, and at the
  floor itself, where the plan sets no lock, the inverter can discharge below it.
- One efficiency stands for direct PV charging and for charging from the grid. The learned one comes
  from quarter hours without PV and is a little low for PV charging on hybrid inverters.

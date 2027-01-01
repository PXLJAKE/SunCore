# ADR-0031: Feed in instead of charging

- **Status:** proposed (default applies)
- **Date:** 2027-01-01
- **Deciders:** maintainer, lead engineer, `control-safety`
- **Research:** none beyond the code. Extends [ADR-0013](0013-battery-as-controlled-asset.md),
  [ADR-0018](0018-grid-limits-14a-export-backup.md) and [ADR-0023](0023-economic-grid-charging-and-holding.md).

## Context

The planner weighs the export against the stored energy and sometimes plans to export although the
battery has room: the export price falls later, an export limit would cut the noon sun off, or the
export simply earns more. Nothing told the battery. The inverter charged anyway, and the plan's
gain never came true.

## Options considered

1. **Leave it in the plan only.** The plan shows something that does not happen.
2. **A charging set-point.** Follows the plan exactly, but makes SunCore the battery's regulator.
   ADR-0013 wants limits, not set-points.
3. **A charge lock: a cap of 0 W for the planned hours.** The opposite of the discharge lock.

## Decision

Option 3.

1. **Plan** (`planner/feed_in.py`). `BatteryBand.charge_lock` marks the slots. The gain must be at
   least 0.01 per kWh (0.005 where the plan in force already holds), and a hold lasts at least two
   slots. Where later sun has to fill the battery, the cautious forecast (P10) must still fill it as
   far as planned. No lock while a target of the user is open, nor less than 5 points above the
   reserve. "Exporting earns more" compares with the dearest later import price, whether the forecast
   sees a need or not.
2. **Controller.** `max_charge_w = 0` where the adapter can cap charging
   (`kostal.plenticore_g3_modbus`, `generic.battery` with a charge limit or a "no charge" mode).
   Every other adapter shows the plan and names the gap. A discharge lock, a charge from the grid
   and the user's manual charge go first. An export at its limit ends the lock for the rest of the
   planned hours. Once a lock has ended, for whatever reason, the next one waits ten minutes.
3. **Gate, invariant B10.** A charge cap needs a fresh plan interval with `charge_lock`, a known level
   at or above the reserve, and no island operation. Before, any charge cap was accepted, but nothing
   asked for one. The lease ends with any of these conditions.

## Consequences

- The battery may still discharge under a charge lock, so the house never imports because of it.
- A wrong forecast costs at most the energy the sun no longer delivers that day.
- If SunCore stops for good while a lock is set, the Kostal limits run out by themselves (§3.5). With
  a generic adapter the cap stays until SunCore is back, like a discharge lock.
- With a fixed feed-in tariff below the import price and no export limit nothing changes.
- The plan locks a slot completely or not at all. A slot in which it charges with a part of the
  surplus stays free.
- `UNVERIFIED` on hardware. Simulator scenario: `modbus_feed_in`.

## Recommendation to the maintainer

Accept as is.

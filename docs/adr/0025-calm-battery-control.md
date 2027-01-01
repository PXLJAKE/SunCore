# ADR-0025: Calm battery control, no holding on a fixed price

- **Status:** proposed (default applies)
- **Date:** 2027-01-01
- **Deciders:** maintainer, lead engineer
- **Research:** trial on the maintainer's system, 24 to 31 December 2026 (measurements and SunCore's
  decision log); replay of 1 to 23 December with the real planner. Amends ADR-0023.

## Context

In eight days of automatic battery control the discharge lock was switched on 92 times, 46 times
for two minutes or less, and about 8 grid charges were started 28 times. From 1 January, on a fixed
price, the plan held a 54 % battery all day for the evening target while the house imported.

The log shows four causes:

1. Every refresh of prices or forecast started a planner run, with that system every minute. At
   nearly equal prices the first quarter hour flipped between "hold" and "discharge".
2. `grid_charge_max_w` was the power the solver happened to choose. A replan that lowered it below
   the running charge made the gate release the battery; a minute later it started again.
3. At the end of a quarter hour the old plan ended the charge, and the plan that continued it came
   20 s later.
4. ADR-0023 kept the evening target binding on a fixed price. Holding moves the import there from
   one hour to another at the same price, and a full battery may leave no room for the sun.

## Options considered

- **A – only a minimum duration in the controller.** Simple, but it holds a wrong state longer, and
  the gate checks a held state against the plan on every tick, so it would release it anyway.
- **B – binaries and start costs in the optimiser.** Exact, but it turns the LP into a MILP for
  every installation with a battery, within a budget of seconds on a Raspberry Pi.
- **C – a pass after the solve, a steadier band, fewer runs and a wait in the controller.**

## Decision

Option C:

- **Evening target.** It only puts the battery before the devices, on every tariff. The user's own
  target and the strategy `prefer_full` still bind.
- **Few lock changes.** `planner/calm.py` turns a held or served stretch into what surrounds it if
  that costs at most 1 ct per change it saves, measured with the planner's full objective. The
  state of the plan in force counts as what comes before. A lock stays through up to 1 h without a
  planned deficit. The pass never exports PV a device could use and never breaks a limit.
- **Few charge starts.** A block of at most 5 % of the capacity is left out if it gains less than
  the 5 ct of a start, unless a target or the reserve needs it.
- **Allowed power.** `grid_charge_max_w` is the power policy, battery and import limit allow in
  that slot next to the house, car, heat pump and programs the same plan puts on the grid (in steps
  of 500 W where these loads leave less than the battery could take). The energy is bounded by
  `grid_charge_target_soc_pct`. With a price for the peak the planned power stays the limit.
- **Hand-over.** A block that ends in one of the first two slots may finish in the next one, up to
  its target SoC and only where charging is allowed.
- **Fewer runs.** Refreshed prices and forecasts alone start at most one run per 5 minutes
  (`refresh_gap_s`). Every other event keeps `planner.min_event_gap_s`.
- **Wait before a new lock.** When the plan ended a lock, the next planned lock starts after
  10 minutes at the earliest (`relock_s`). Meanwhile the battery serves the house, which is the
  inverter's own behaviour. The lock for a charging EV and lock, charge, lock never wait.

Nothing here makes the gate more permissive. Releasing is never delayed.

## Consequences

- Replay of 1 to 23 December: 30.68 EUR saved instead of 30.70 EUR, lock switched on 10 instead of
  13 times (hourly runs). With a run every 5 minutes, nearly equal prices and a load forecast that
  moves by 10 %, 12 hours have 1 lock change instead of 31.
- A charge may run faster than the solver assumed and reaches its target earlier, in the same
  block. Where the quarter hours of a block differ, that can cost a few tenths of a cent.
- New prices reach the plan up to 5 minutes later. The gate does not depend on them.
- On a fixed price without grid charging the battery behaves like the inverter alone.
- `UNVERIFIED` on hardware: the effect on the maintainer's inverter. The constants (1 ct, 5 %, 1 h,
  5 and 10 minutes) are reasoned from the trial.

## Recommendation to the maintainer

Accept as is, and compare the number of switches over a week once the battery is automatic again.

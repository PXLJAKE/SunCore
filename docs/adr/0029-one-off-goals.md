# ADR-0029: One-off goals that fill and hold the battery

- **Status:** proposed (default applies)
- **Date:** 2027-01-01
- **Deciders:** maintainer, lead engineer, `control-safety`
- **Research:** none beyond the code. Extends [ADR-0013](0013-battery-as-controlled-asset.md),
  [ADR-0023](0023-economic-grid-charging-and-holding.md) and
  [ADR-0024](0024-battery-control-through-integration-entities.md).

## Context

The maintainer wants to say "the power goes out tomorrow: battery full by 8:00, keep it until
16:00", and "full today" without a goal that stays. The daily target has a time but no end, and
grid charging is a standing policy: in winter a full battery needs the grid even if the user
switched grid charging off for every other day. The manual charge (ADR-0024) starts now, not in
time, and holds nothing.

## Options considered

1. **Raise the reserve by hand, lower it later.** Easy to forget; never buys energy.
2. **A timed manual charge.** Bypasses the plan: no choice of the cheap hours, no PV first.
3. **A one-off goal in the `goals` section that ends by itself.** The planner does the rest.

## Decision

Option 3. `goals.one_off` holds `soc_pct`, `at`, optional `hold_until` (at most 7 days later) and
`allow_grid` (default off). Additive in schema v2.

1. **Plan.** The goal is a soft target with the weight of the daily one. With `hold_until` a second
   goal binds in every slot of the hold: what was reached stays. Both end with their time; the
   stored goal then has no effect. On the day of the goal it replaces the daily target.
2. **Grid charging.** With `allow_grid` the effective policy carries a grant for the last 24 hours
   before `at`. In that window the price level, the schedule and the spread rule do not count, nor
   does a missing price. The plan still prefers PV and the cheapest hours it knows.
3. **The gate changes in one place only**, `GridChargePolicy.allows`. A charge still needs a fresh
   plan interval, a known SoC below the maximum, the import limit, the phase guard, the battery's
   mode and a confirmed end without SunCore (ADR-0024 decision 7).
4. **Power cut.** In island operation the controller releases its limits, so the discharge lock of
   the hold does not keep the battery from feeding the house. This needs the grid state sensor.
   Without it, a lock can only fall with the integration or the inverter's own timeout, and the
   page tells the user so. A hold is not limited to proposals without that sensor: every other
   discharge lock has the same gap, and the user set this one on purpose.
5. **Restore and import.** A restored or imported section that changes the policy, the battery or
   the inverter rebuilds the control stack like a saved one, so a removed goal ends its grant.

## Consequences

- In the 24 hours the plan may also charge beyond the goal if that is cheaper later: the user
  opened grid charging for that window.
- One slack covers the whole hold: after a missed start the plan protects the level of the moment
  (it is planned again every quarter hour), not each later gain in advance.
- The hold costs self-consumption, on purpose; the plan names it (`planner.battery.one_off_hold`).
- Not built: weekly days for the daily target, several one-off goals at once.

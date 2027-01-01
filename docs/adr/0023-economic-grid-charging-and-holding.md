# ADR-0023: Economic grid charging and holding the battery by price

- **Status:** proposed (default applies; evening target on a fixed price and the charge power in
  the band changed by ADR-0025)
- **Date:** 2026-12-23
- **Deciders:** maintainer, lead engineer
- **Research:** maintainer request of 2026-12-23; replay with the maintainer's published prices and
  PV forecast of 2026-12-23/24. ADR-0013 (battery limits), ADR-0014 (backtests), how the battery
  is told to charge is a separate ADR (Kostal execution, in preparation).

## Context

The maintainer wants the battery to buy cheap night energy only when that saves money after the
losses, to buy only as much as pays, and to hold what is stored through hours that cost no more than
the energy did, also over several days with little sun. It must fit the PV forecast.

The planner already compared prices over 48 h, with 95 % efficiency each way, 4 ct/kWh of wear and a
3 ct margin, and could lock the discharge. The replay showed what was missing:

1. Grid charging needed a fixed price level or a schedule; "when it pays" could not be chosen.
2. The derived evening target (94 % before a poor day) held a 60 % battery back from 16:30 to 19:00,
   through the dearest hours of the day (35 to 37 ct), to use it later at 34 ct. Its penalty is far
   above any price, so it could also buy energy beyond what pays.
3. Unpublished prices were one flat median, and all energy left after 48 h had one flat value. The
   plan could not tell a dark week from a sunny one.
4. Quarter-hour prices scattered charging over single slots. The maintainer's inverter control waits
   out its Modbus timeout plus 15 s before it charges again.

## Options considered

### Option A – rules on top of the plan

"Charge below X, lock below Y." Easy to read, but the thresholds depend on losses, load, sun and
the next days, which is what the user does not want to work out.

### Option B – a longer horizon (96 to 120 h)

Exact in theory. Doubles the problem, and load, PV accuracy and storage are all built for 48 h.

### Option C – keep the 48 h plan, value what is left after it

A small dynamic program over the following 72 h tells what each stored kWh still saves. The plan
itself, its bands and its checks stay as they are.

## Decision

Option C, with these rules:

- **Automatic mode.** `GridChargePolicy.economic`: the known prices decide. A price level and a
  schedule may narrow it. On a price that does not vary it never charges. The migrated night window
  of the goals does not narrow it. Off by default like all grid charging.
- **Every kWh must pay.** The safety margin is part of the objective, not only of the allowance.
- **Charging power.** `GridChargePolicy.max_power_w` caps grid charging below the battery's limit.
- **Evening target.** While the known prices vary, the derived evening target only puts the battery
  before the devices. It is capped at the charge self-consumption reaches, so it neither buys nor
  holds. The user's own target and `prefer_full` still bind, and so does the target on a fixed price.
- **Unpublished prices** take the median of the same quarter hour over the last 7 days (at least 3
  days known), else the median as before. They decide about holding and about what is left at the
  end, never about buying in such an hour.
- **After the horizon.** `planner/outlook.py` values the energy left at the end in falling segments,
  from the price estimate, the PV sources as far as they reach (up to 5 days, else the last day
  repeats) and the last planned day's load. Keeping energy beyond the plan needs 0.5 ct/kWh of gain.
  Storing surplus always stays better than exporting it.
- **Blocks.** Charging of one cheap period moves into the cheapest contiguous window, if that costs
  at most 5 ct per start it saves (`planner/blocks.py`).
- **Hand-over.** `BatteryBand` carries `grid_charge_max_w`, the new `grid_charge_target_soc_pct`
  (the charge at the end of the block) and `discharge_lock`. Which entity or register they
  become is decided in the separate ADR on the execution.

**Not decided here:** the execution on an inverter, manual charging, discharging into the grid.

## Consequences

- With a varying price the battery now serves the dearest hours first and holds in cheap ones, also
  without grid charging. In the simulator's summer scenarios the pointless locks before the evening
  target disappear.
- The plan leans on forecasts for the days after tomorrow. A wrong estimate costs a hold too many or
  too few, never a purchase in an hour without a published price.
- On holidays the profile of the last 7 days overestimates prices. The margin covers part of that.
- The rule-based fallback planner still charges from the grid only for a target.
- `UNVERIFIED` on hardware. The constants (margin, 7 days, 72 h, 5 ct per start) are reasoned.
- Follow-up: replay a month of recorded prices once the history covers it (`optimizer-engineer`).

## Recommendation to the maintainer

Accept as is. The automatic mode stays off until you switch it on in step 8.

## Addendum (January 2027): estimated prices count less

In the trial of December 2026 the battery was held on 25 and 26 December for prices that were only
estimated and turned out lower. Stored energy is now worth 10 % less in hours with an estimated price
(`outlook.ESTIMATE_DISCOUNT`), inside the horizon and after it. Import, loads and the grid charging
rules keep the full estimate, so nothing is shifted *into* an uncertain hour. A tariff whose published
prices do not vary is not affected. Figures of the replay: `docs/STATUS.md`.

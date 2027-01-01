# ADR-0026: Savings with the energy left in the battery

- **Status:** proposed (default applies)
- **Date:** 2027-01-01
- **Deciders:** maintainer, lead engineer
- **Research:** evaluation of the trial of 24 to 31 December 2026. Amends ADR-0014 decision 3.

## Context

SunCore showed 14.59 EUR saved in the trial. About 11.45 EUR of that was the PV plant, which needs
no SunCore. The bill alone credited the battery with about 2 EUR, and 4.22 EUR more were still in
the battery (10 % at the start, 54 % at the end). Every night charge looked like a loss of 5 EUR.
Without prices, the sensor in Home Assistant kept an old figure for ten days.

## Options considered

- **A – only rename the figures.** Honest about the PV, but days with a grid charge stay wrong.
- **B – track the purchase price of every stored kWh.** Exact, but it needs a first-in-first-out
  ledger over all history, and a mixed PV and grid charge has no single price.
- **C – value the change of the stored energy at the mean import price of the period.**

## Decision

Option C:

- `day_summary` gets `stored_wh` (change of the charge level times the capacity), `stored_price`
  (mean import price of the day's priced slots times the discharge efficiency) and `wear_cost`.
- `savings_total` and `savings_battery` are the two savings of ADR-0014 plus the worth of the stored
  energy. For a period the changes are added first and valued with one mean price, so energy that
  only waits over midnight gains nothing. The old fields stay in the API.
- Wear is shown, not subtracted: it is an assumption per kWh, not money on a bill.
- Frozen rows get the new columns once, from the stored charge levels. Nothing else in them changes.
- In Home Assistant `savings_today` is PV and battery together, and the battery device has the new
  sensor `battery_savings_today`. Day values without data are published as `None` (unknown).

## Consequences

- A day that charges for the next one is no longer a loss day.
- The worth of the stored energy is an estimate. Sums of single days can differ by some cents from
  the figure of the whole period.
- When the battery corrects its charge level by itself, the jump counts as used or gained energy.
- Without a house sensor the load is derived from the other flows, so the battery's conversion losses
  count as consumption and the saving looks slightly too high. SunCore cannot tell them apart; the UI
  says so.

## Recommendation to the maintainer

Accept as is.

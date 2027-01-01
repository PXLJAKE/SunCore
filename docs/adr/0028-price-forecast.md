# ADR-0028: Price forecast beyond the published prices

- **Status:** proposed (default applies)
- **Date:** 2027-01-01
- **Deciders:** maintainer, lead engineer
- **Research:** EPEX Predictor, integration source `custom_components/epexpredictor/` (`sensor.py`,
  `api.py`, `README.md`) read on GitHub 2027-01-01. Amends ADR-0023 (price estimate).

## Context

Day-ahead prices end tomorrow at midnight at the latest. For later hours the plan assumes the
median of the last days (ADR-0023). In the trial of December 2026 this was wrong at Christmas: the
battery was held for evenings that turned out cheap. Wind and sun decide such days, not last week.

## Options considered

- **A - keep the median of the last days.** Free and private, blind to the weather.
- **B - an own forecast model in SunCore.** Training data, maintenance and a large dependency for
  something a specialised project already does.
- **C - call a forecast service directly.** A new outgoing connection and a key to store.
- **D - read a Home Assistant sensor with a forecast.** The user chooses the source and where it runs.

## Decision

Option D, off by default:

- Expert parameter `tariff.import.forecast_entity`, a sensor with exchange prices in the attribute
  `prices` (`startsAt`/`total` as in EPEX Predictor, or `start`/`price`) and optionally `knownUntil`.
  Only for a dynamic tariff, additive in the `tariff` section.
- SunCore learns the end price itself from the slots where both prices are published:
  `end = factor * exchange + surcharge`, the surcharge per local quarter hour, over three days.
  Nobody has to type VAT and grid fees, and a changed fee counts after two days at the latest.
- When both price curves do not fit together (other market area, other product), the forecast is not
  used, the plan says so, and the median of the last days applies.
- A published price always wins. **Grid charging still needs a published price** (ADR-0023); the
  forecast only decides what stored energy is worth later.
- A new forecast alone starts no new plan. The regular run every 15 minutes picks it up.

## Consequences

- Holding the battery for a dear evening, or using it before a windy day, rests on the weather.
- A wrong forecast can hold energy too long or release it too early, like a wrong median did. It
  cannot buy energy and changes no safety limit.
- What was learned is not stored. After a restart in the last hours before midnight, with few
  published prices left, the median applies until new prices arrive.
- A fixed price ignores the forecast.
- Not measured yet: how much money the better estimate saves. Past forecasts are not available to
  replay the trial with them.

## Recommendation to the maintainer

Accept as is. Measure the gain on a system with a dynamic tariff before recommending it widely.

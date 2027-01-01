# ADR-0030: Labs – a live simulation next to the real plant

- **Status:** proposed (default applies)
- **Date:** 2027-01-01
- **Deciders:** maintainer, lead engineer
- **Related:** ADR-0010 (connection interface), ADR-0012 (safety gate), ADR-0026 (savings)

## Context

The maintainer wants to try SunCore's battery control without touching the real battery: real PV,
real house load and real prices, a made-up battery and made-up loads, running for weeks, with
figures at the end. Real devices should go on being controlled by SunCore at the same time. Plan
section 6 of phase 8 only had short runs on a simulated house.

## Options considered

1. **A mode of the running app** that swaps the battery for a simulated one. One process, but every
   write path then has to ask whether it is real. One missed question switches a real battery.
2. **A second installation** on another Home Assistant. Well isolated, but it needs another
   computer and a way to copy live values.
3. **A second runtime in the same process** with its own databases and its own connection object,
   which has no way to write to Home Assistant.

## Decision

Option 3.

1. **Live values.** Every 5 s the lab takes PV power and house load from the real runtime. The
   battery and the loads of the lab are the simulator's. The grid power is calculated:
   `grid = house + lab loads + lab battery - PV`. The real battery does not count.
2. **No write path.** `LabConnection` reads prices, forecasts, weather and registries over a
   connection of its own. That connection is wrapped in a class that only has the reading methods.
   Service calls go to the simulator, which does not know a real entity. MQTT, evcc and
   notifications are off in the lab. So a real device that somebody adds in the lab's settings is
   never switched.
3. **Real devices** stay with the real SunCore. In the lab their use is part of the house load.
4. **Own data.** `<data>/lab/` holds the lab's databases. The start copies region, tariff,
   forecast, goals, expert values and 28 days of house load and PV. "Start over" deletes the folder.
   The lab runs in automatic mode at once, because nothing real hangs on it.
5. **The user interface is the same.** The lab is the whole SunCore under `lab/`, with a
   coloured bar that stays at the top of every page. The switch is under *Settings > Advanced*;
   while the lab runs, the main navigation has an entry for it. Battery size, loads, tariff, goals,
   comparison and reset are set inside the lab only, so the real settings and the made-up ones
   never stand side by side (changed 2027-01-01 on the maintainer's wish). New settings for the
   plant keep what was set in the lab before. The lab has no emergency stop button: it would stop
   nothing real.
6. **Missing values.** While PV or house load are unknown the lab's site sensors are `unavailable`
   and its battery stands still, like the real control would pause.

## Consequences

- Planner time doubles while the lab runs; memory grows little (demo on amd64: 132 to 142 MB a
  quarter of a minute after the start). It is off by default.
- Load and PV are measured, so the lab never changes them: a device that the real SunCore switches
  because of the real surplus looks like a given load to the lab.
- Without a house sensor the house load is derived and contains the real battery's losses.
- Comparing days counts only days that are complete in both.

## Recommendation to the maintainer

Accept as is.

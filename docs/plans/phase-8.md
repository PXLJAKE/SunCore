# Phase 8 – Outages, an understandable plan, goals page, test lab

Status: **requested by the maintainer on 2026-11-29**; the German original for the maintainer is
the Claude Doc "SunCore – Plan: Ausfälle, verständlicher Plan, Testlabor". This file is its
English copy for the repository. The questions in §11 have a recommended default; the defaults
apply until the maintainer decides.
Base: `main` at `0.3.0-beta.212` (the build that runs on the maintainer's system).
Source of truth for behaviour: [`docs/BRIEF.md`](../BRIEF.md) §5 (safety), §4.9 (UI), §4.14
(simulator); [`docs/architecture.md`](../architecture.md) §5 (watchdog); ADR-0011, ADR-0016.

Phase 8 does not add features to the optimiser. It makes the 1.0 candidate survive what the
maintainer's system does every day (Home Assistant restarts, slow cloud sensors, a price source
that returns nothing), makes the plan view say what SunCore will *do* instead of what the state
*is*, moves the goals out of the setup wizard, and adds a test lab that cannot touch the real
plant. **Nothing here loosens an invariant**: the grace periods of package 1 only delay the
*release* of a device and never allow a load increase on missing data.

## 0. Findings on the maintainer's system (2026-11-29)

| Topic | Finding | Evidence |
| --- | --- | --- |
| Restarts | Home Assistant was away for 1 to 2 minutes at 04:41, 12:53, 13:00, 13:16, 14:34, 15:04, 15:12 and 16:08 local time, more between 04:13 and 04:33 | history of `sensor.suncore_status`, log `ha.connection_lost` |
| Notifications | "SunCore paused … because values were implausible or missing" for all four air conditioners after each restart. The climate and power entities were never `unavailable` in the recorder | `safety/watchdog.py`, `notify/rules.py` (`notify.error.device_tripped`); derived from times and code, the send itself is not logged |
| Emergency stop | Active since 15:13, set in the SunCore UI. No log line exists for it | `binary_sensor.suncore_emergency_stop` |
| Prices | No Tibber prices all day: `tibber.get_prices` of the official integration returns `{"prices": {}}`. The HACS integration `tibber_prices` has values, SunCore cannot read it | log `tariff.refresh_failed` hourly |
| Device names | The four units are called "LG-ThinQ-Klimagerät", "… 2", "… 3", "… 4" | `sensor.suncore_lg_thinq_klimagerat_*` |
| Mode | Everything in shadow mode, no decision was ever made | `sensor.suncore_mode` |

Root cause of the notifications, found in the code while preparing PR 8-A: a device counts as
"tripped" for the notification rules whenever its pause reason starts with `safety.watchdog`.
After *every* reconnect the site scope enters the cool-down (`safety.watchdog_cooldown`, 120 s),
so every device was announced as tripped even when no entity was missing. In addition, Home
Assistant restores entities as `unavailable` until their integration has loaded, which trips the
device (and, for site sensors, the site) at once.

Both climate integrations stay: the official `lg_thinq` (push, energy counters, no watts) for
control and state, the HACS `smartthinq_sensors` only for the live power (polled every 5
minutes). Without PV surplus SunCore has almost nothing to control on this system: grid charging
is not wanted, there are no flexible loads, and no prices arrive.

## 1. Package 1 – Robust when data is missing

Goal: a Home Assistant restart or a dropout of a few seconds causes neither a pause nor a
notification. Everything here touches `safety/` and needs the `control-safety` review.

| No | Change | Where | Done when |
| --- | --- | --- | --- |
| 1.1 | Grace period for device sensors: a missing or `unavailable` value is bridged for up to 60 s (0 to 300 s) with the last value. Only then the safe state. During the grace period SunCore raises no load; lowering and switching off stay allowed. Grid, PV and battery sensors stay strict | `safety/watchdog.py`, `safety/invariants.py`, `safety/gate.py`, `core/control.py` | scenario "10 s dropout": no trip; "120 s dropout": trip after 60 s; property tests green |
| 1.2 | Start-up grace after a connect: SunCore waits until Home Assistant reports `RUNNING`, at most 180 s, before missing entities count as a fault. Nothing is switched in that time | `safety/watchdog.py`, `safety/gate.py`, `app/control.py` | scenario "HA restart, entities 40 s late": no trip, no notification |
| 1.3 | Calmer notifications: none for pauses under 5 minutes; devices with the same cause in one message; "Home Assistant was restarted" is named as the cause and not announced | `notify/rules.py`, `app/notifications.py`, catalogues | the restarts of 2026-11-29 replayed: 0 messages |
| 1.4 | Log: every sent notification, every watchdog trip with the entity that caused it and every emergency stop (source: UI, HA button, MQTT) goes to the log and the decision log | `notify/sink.py`, `app/runtime.py`, `safety/watchdog.py` | the three events show in the diagnostics panel |
| 1.5 | Emergency stop visible: a red banner on every page with "since when" and "clear"; a reminder after 24 h | frontend shell, `notify/rules.py` | E2E test |
| 1.6 | Fallback for a missing power measurement: when only the power sensor is gone for long and the control entity is there, SunCore continues on the learned or nominal power and marks the device "estimated" | `devices/power/`, `app/control.py` | scenario "power sensor gone for 1 h": the device stays controllable |
| 1.7 | Detect frozen device values (today only PV) | `safety/watchdog.py` | later, after 1.0 |

### 1.1 and 1.2 as built (PR 8-A)

- **Device grace.** `ControlSettings.device_grace_s` (default 60, hard range 0 to 300, expert
  parameter `controller.device_grace_s`). A device check whose only faults are `unavailable`
  (a watched sensor or the control state) starts a clock; while it runs the device scope stays
  `normal`, nothing is released and the watchdog reports the grace
  (`Watchdog.grace_reason`). The gate passes it to the invariants; the new invariant
  `check_sensor_grace` rejects every command that raises the load (`command_raises`, a command
  of unknown power counts as a raise) with `safety.sensor_grace`. After the grace period the
  device trips as before
  (release, cool-down). `invalid` and `stale` faults trip at once, and so does any fault while the
  scope is in its safe state or cool-down (a flapping sensor cannot shorten the cool-down). A
  per-device override is deferred to the device PR (8-G), which touches the device form anyway.
  - *One period per episode* (safety review F2): the clock is dropped only when the input has
    been back for `device_grace_s` without a gap. Until then the device still counts as bridged
    (no increase) and a new dropout runs on the same clock, so an input that comes and goes
    trips `device_grace_s` after its first dropout instead of being bridged for ever.
  - *What an increase is, without a measurement* (safety review F1): while the power sensor is
    bridged there is no usable estimate, and the size of a change is judged against the level
    the device is observed at (step, value, mode, charging current, SG-ready state), not against
    its nominal power. A step up, a higher value or a higher current is an increase and is
    refused by W1 and by the surplus and grid rules.
  - *W1 reads the command, not the power models* (safety review round 2, N1 and N2): a measured
    model without a nominal power that has not seen a sample yet expects 0 W from a switch-on,
    and a learned model's lower bound can sit above the level a load is set to, so both called a
    raise "no increase". W1 therefore compares the commanded level with the observed control
    state (`command_raises`): switching on what is not observed on, a set-point moved away from
    the base, a higher step, value, mode power, current or SG-ready state. No estimate enters.
    The surplus and grid rules keep judging by the power delta (`is_load_increase`).
  - Before the take-over the set-point base is the observed set-point, not what the action
    names (round 3, R3-3); a `PowerSetpointAction` is in W for every unit of the control and
    is clamped to the control's range as the driver does (R3-2, an older conversion error that
    also made the grid rules refuse a lowering on a number entity in A).
  - W1 is judged again right before the write (safety review F4): a dropout that begins while a
    submission waits for the device lock or the baseline read-back still blocks the increase.
    A take-over is checked a third time after its baseline is saved and is taken back when
    blocked (round 3, R3-4).
  - The recorded set-point base is valid only while the device is under control (confirmation
    pass, B1): a release clears it and a take-over never carries an older one along, so a
    set-point the user changed in between is the base of the next episode. A set-point is no
    raise only inside the span between the base and the observed set-point, and "0 W" on a
    number entity is the control's minimum, not a switch-off (N2).
- **Start-up grace.** `ControlSettings.startup_grace_s` (default 180, hard range 0 to 300). It
  begins at the first connect and at every restored connection. While it runs every scope is
  paused with `safety.ha_starting` and `unavailable` faults of the site *and* the devices are not
  counted; other fault kinds trip as before. It ends when `get_config` reports
  `state == "RUNNING"` (polled once per tick), when the field is absent (older servers: no
  information, the strict checks apply as before this change), or after the time limit. A
  cool-down that was running (the one after a connection loss) restarts at that moment, so
  control resumes `safe_state_cooldown_s` after Home Assistant is up, never earlier than before.
  - A scope for which an `unavailable` fault was waived enters the cool-down when the start-up
    ends, also on the first connect (safety review F3): its inputs were missing a moment ago.
    A scope whose inputs were present throughout (SunCore restarted beside a running Home
    Assistant) is not delayed.
  - A device whose input is still missing when the start-up ends is bridged by the device grace
    inside that cool-down (safety review round 2, N3): an integration may deliver its entities
    a little after Home Assistant reports that it is running. The device stays paused, every
    bridged check restarts the cool-down, and after `device_grace_s` it trips like any other
    dropout. Only this cool-down is bridged, never the one after a plausibility trip.
  - A cool-down is never moved backwards when the time limit is noticed late (F5), and the
    poll gives up after 2 s (`STARTUP_POLL_TIMEOUT_S`, never longer than a tick) instead of the
    30 s command timeout, because it runs ahead of the plausibility checks (F6).
- **Honest reasons.** The cool-down after a connection loss shows `safety.reconnect_cooldown`
  instead of `safety.watchdog_cooldown`; it is not a watchdog trip and the notification rules no
  longer treat it as one.
- **Verified interface:** `home-assistant/core` `dev` at `caed1d35` (2026-11-29):
  `core_config.py` `Config.as_dict` has `"state": self.hass.state.value`; `core.py` `CoreState`
  values `NOT_RUNNING`, `STARTING`, `RUNNING`, `STOPPING`, `FINAL_WRITE`, `STOPPED`;
  `async_start` sets `running` right before `EVENT_HOMEASSISTANT_STARTED`
  ([research note](../research/ha-websocket-api.md)).

### 1.3 and 1.4 as built (PR 8-B)

- **Five minutes.** `notify/rules.py` keeps a clock per paused device (`PAUSE_HOLD_S` = 300 s,
  a constant: question 2 may still change it). The cool-down counts as part of the pause. What
  is already paused at the first observation stays the baseline and is never announced.
- **One message per cause.** When the oldest pause of a fault kind (`unavailable`, `stale`,
  `invalid`, `jump`, `frozen`, `balance`) is due, every device paused for that kind joins the
  message: `notify.error.paused_by_input` when all wait for the same entity (a site sensor, or
  one device), `notify.error.paused` otherwise. The dedupe key is `paused:<device ids>`, so the
  30 minute interval of the error category still limits a device set that flaps; the persistent
  notification is dismissed when the last device of the message is back.
  `notify.error.device_tripped` is gone.
- **Home Assistant restarts.** `safety.connection_lost`, `safety.ha_starting` and
  `safety.reconnect_cooldown` are not trips. They come first in the watchdog's reason order and
  so hide a device's own trip; the observation reports "unknown" then, a pause that was running
  keeps its clock and its message, and nothing is announced until the trip shows again.
- **Log.** `notify.sent` for every delivered notification (key, category, text key, persistent,
  pushed; never the text), `control.watchdog_tripped` once per trip with scope, fault kind and
  entity (`control.watchdog_resumed` at its end), `control.emergency_stop` and
  `control.emergency_stop_cleared` with `source` (`api`, `ha_entity`) and `was_active`.

## 2. Package 2 – Prices

Goal: missing prices are visible at once, and SunCore can read the source that works.

| No | Change | Where | Done when |
| --- | --- | --- | --- |
| 2.1 | Clear status "No prices from Tibber since 04:17, the plan runs without price optimisation" in Now, Plan and diagnostics; a notification after 6 h | `tariff/service.py`, `tariff/report.py`, frontend | an empty `tibber.get_prices` answer shows the hint |
| 2.2 | The empty answer is an error of its own ("Tibber knows no home with prices") instead of "not reachable", with a help text | `tariff/parse.py`, `tariff/errors.py` | unit test with `{"prices": {}}` |
| 2.3 | Second price source as a template: a price sensor with forecast attributes. The attributes of the HACS integration `tibber_prices` are read on the maintainer's system first, nothing is guessed | `templates/tariff/`, `tariff/sources.py`, skill `new-adapter` | template with a simulator scenario and source |

### 2.1 and 2.2 as built (PR 8-E)

- `TariffService.missing_since`: the end of the last price before now, or the start of the service.
  The panel waits 15 minutes after a start before it says so, unless the source reported an error.
- The notice does not name the source ("no prices from Tibber"): the error text below it does.
- Diagnostics already show the tariff's last error; nothing was added there.

## 3. Package 3 – Air conditioners

| No | Change | Where | Done when |
| --- | --- | --- | --- |
| 3.1 | Detect duplicates: when the wizard finds the same LG unit through `lg_thinq` and `smartthinq_sensors`, it proposes one device: control official, watts unofficial | `ha/detect.py`, `ha/candidates.py`, LG ThinQ template | 4 instead of 8 proposals on the maintainer's system |
| 3.2 | Take the names from Home Assistant ("Saal Oma Klimaanlage" instead of "LG-ThinQ-Klimagerät 3"), renamable later | `core/wizard.py`, device step | the MQTT entities carry the room name |
| 3.3 | Detect slow sensors: read the update period from the HA history (300 s here) and set it as the cadence; a hint in the wizard | `app/cadence.py`, device step | cadence 300 s without manual work |
| 3.4 | Check which climate entity the four devices use today and switch where needed (with the maintainer, not automatically) | the maintainer's configuration | list in the PR |

### Package 3 as built (PR 8-G)

- 3.1: the editor already warned when a unit is configured twice through two integrations
  (`seemsConfiguredAlready`); nothing proposes devices by itself, so there is no list to shorten.
- 3.2: the device name of the control entity, made unique, until the user types a name.
- 3.3: the preset of 300 s for LG units exists (`SLOW_POWER_SENSOR`). Reading the period from the
  history is not built: no second slow integration is known.
- 3.4: open, needs a look at the maintainer's configuration.

## 4. Package 4 – A plan view one understands

"Next planned action" shows the first plan interval with whatever reason it has, also when the
reason only describes a state ("battery at its reserve, the house draws from the grid"). The
evening target of 100 % was not set by the user: SunCore derives it from the night's demand
(`forecast/risk.py`), capped at the maximum state of charge; 19:00 is the fallback for days
without PV in the forecast.

| No | Change | Where | Done when |
| --- | --- | --- | --- |
| 4.1 | Separate state and action: every plan reason has the kind "state" or "action". Actions are only: grid charging, holding back discharge, starting or stopping a device, limiting export, a target charge. "Battery at reserve", "house from grid", "balanced" are states | `planner/reasons.py`, `planner/explain.py`, `planner/views.py` | every reason key has a kind; a generator check enforces it |
| 4.2 | Two cards instead of one: "Now" (one sentence on the current state) and "Next" (real actions with their time). Without one: "Nothing is planned today: no surplus expected" | `Now.svelte`, `Plan.svelte`, catalogues | the plan of 2026-11-29 shows no "action" |
| 4.3 | The same filter for the HA sensor "next action" | `app/ha_site_values.py` | the sensor shows "nothing planned" instead of the current state |
| 4.4 | Honest evening target: a derived target that cannot be reached without grid charging is not shown as a warning but as one sentence ("No evening target today: the sun is not enough, grid charging is off"). Only a target the user set reports "not reachable", with the cause and two buttons (allow grid charging today, lower the target). Planner reasons only, not the optimisation | `planner/explain.py`, `planner/inputs.py`, frontend | winter day scenario: no warning; scenario with a user target: warning with cause |
| 4.5 | A day line above the plan chart: "Today: 3 kWh solar expected, 18 kWh consumption, the battery stays at its reserve, SunCore does not intervene." | `planner/views.py`, `Plan.svelte` | plausible in the demo and on the maintainer's system |
| 4.6 | Explain terms: risk level, reserve, evening target, morning buffer each get a "?" with one sentence and the current value | frontend, catalogues | no technical term without an explanation in Now and Plan |

### 4.1 to 4.3 as built (PR 8-C)

- **Kinds.** `planner/reasons.py` lists every key in `ACTION_KEYS` or `STATE_KEYS`
  (`REASON_KINDS`, `reason_kind`). Actions (15): grid charging, holding the battery back (for the
  evening, for a price), a target the user set, a device or car on surplus, a throttled device,
  a car charged from the grid or at its floor, a job start, pre-heating, an export limit, an
  avoided negative price, §14a. Everything else is a state: flows (charging from surplus,
  discharging to the house, import, export), levels (reserve, full), targets SunCore derives
  (evening target, morning buffer), shortfalls and other warnings, plan status and fallbacks. A
  key in neither set fails `scripts/gen_reason_kinds.py --check` (in `scripts/check.sh` and CI)
  and the tests; at run time a key without a kind counts as a state.
- **One table for both surfaces.** The generator writes
  `frontend/src/lib/plan/reason-kinds.json`; the panel and the HA sensor read the same kinds.
- **Panel.** `plan/model.ts`: `currentState` (the interval that contains now: its action if it
  has one, else its first state, and until when that holds) and `plannedActions` (runs of
  intervals with the same actions that begin after now). Cards **The plan right now**
  (`PlanNow.svelte`, a sentence with a "State" or "Action" tag) and **Planned next** in Now and
  Plan. An empty list says "Nothing is planned for the next 24 hours", with "no solar surplus is
  expected" when no interval expects more solar power than load.
- **HA sensor.** `next_action` shows the first action reason of the first interval that has one
  and has not ended, "Nothing planned" for a plan with time left and no action, and stays
  unknown without a usable plan.
- **Fixture.** `frontend/src/lib/plan/fixtures/plan-2026-11-29.json` is reconstructed from the
  maintainer's description (section 0), not exported from the system: reserve at 6 %, a derived
  evening target of 100 % at 19:00, its shortfall, no solar. It yields no action.

### 4.4 to 4.6 as built (PR 8-D)

- Since ADR-0025 the derived evening target only orders the surplus, so the planner already lowers
  it to what self-consumption reaches. From a gap of 5 percentage points the reason is now
  `evening_limited` ("no evening target today" when the sun adds nothing to the battery).
- The two buttons of 4.4 are not built: the cause names what to change, and a goal for today only
  comes with the goals page (5.5).
- The day line covers the rest of the site's day, not the whole day, and is computed in the panel.
- The terms are explained in one place under "The plan right now", not with a "?" at each word.

## 5. Package 5 – Goals as a page of their own

Today "Goals and mode" is a list of rows that each open a wizard step. It becomes a page in the
main navigation. The save path stays the wizard's, so there is one way to write a configuration.

| No | Change | Done when |
| --- | --- | --- |
| 5.1 | Page "Goals" with one card per goal. On top "This applies now" (active goal, period, status reached / will be reached / not reachable with the cause) | the page shows "no active goal" for the state of 2026-11-29 |
| 5.2 | Battery card: target state of charge by a time (once or weekly), evening target automatic on/off, risk level, reserve; editable in the card | a change takes effect in the next plan after "Save" |
| 5.3 | Grid charging card: off / only below a maximum import price / time window. "Off" is easy to choose | with "off" the planner never plans grid charging (planner test) |
| 5.4 | Priorities card: order of the devices, "climate before export" | order changes by dragging |
| 5.5 | Shortcut "today only": a one-off goal that expires at midnight | E2E test |
| 5.6 | Tidy the settings: forecast, base load profile and tariff each get a line "What does this do?" and the current value; the wizard stays for the first set-up | every settings row has a description and a value |

## 6. Package 6 – Test lab without the real plant

Most of it exists: the simulated house runs the real controller and the real safety layer
(`suncore/sim`, demo mode). Missing: the user's configuration and one click.

| No | Change | Done when |
| --- | --- | --- |
| 6.1 | Page "Test lab": starts a second, isolated control stack in the same process with a copy of the configuration (devices, battery size, PV power, goals) on a simulated house. It has no connection to Home Assistant | test: the lab instance owns no HA connection object; a write attempt is a programming error, not a safety risk |
| 6.2 | Scenarios to choose: sunny summer day, cloud flicker, winter day, sensor dropout of 10 s / 2 min, HA restart, cheap night prices, full battery with surplus | each runs accelerated in under a minute |
| 6.3 | Replay a real day from the HA history (PV, consumption and battery from the recording, devices simulated) | one day of the maintainer's statistics runs through |
| 6.4 | Result report: a timeline "when would SunCore have switched what and why", rejected switches with their reason, self-consumption and cost with and without SunCore | report as a page and as an export |
| 6.5 | A clear "Simulation" banner in another colour; lab data lives in a throw-away database and never reaches the history | E2E test |

Order: 6.1 and 6.2, then 6.4, last 6.3. An ADR comes first (two control stacks in one process).

## 7. Package 7 – Review of what is "hidden and unclear"

| No | Change | Done when |
| --- | --- | --- |
| 7.1 | Walk every page with the maintainer's configuration in the test lab and note what is not obvious; before screenshots | list in the PR |
| 7.2 | Start page "Now": a status line on top (mode, emergency stop, prices yes/no, forecast yes/no, HA connected), then the energy flow, then "Now" and "Next" | the six findings of §0 would have been visible at a glance |
| 7.3 | One line per device "Why is nothing happening?" (shadow, no surplus, paused because a sensor is missing since …, emergency stop) | the four air conditioners show "emergency stop" or "no surplus" |
| 7.4 | The design pass planned before 1.0 builds on 7.1 to 7.3, with before/after screenshots | screenshots in the PR |

### 1.5, 7.2 and 7.3 as built (PR 8-F)

- The red banner was there since Phase 7; it now says since when. Clearing stays in the top bar.
- Order on Now: status line, missing prices, grid badges, "Energy now", "The plan right now" and
  "Planned next", devices.
- The line on a device card is left out when a badge already names the cause (paused, held).

## 8. Pull requests and order

One topic per PR, each with tests, a simulator scenario where behaviour changes, updated docs and
`docs/STATUS.md`.

| PR | Content | Packages | Review |
| --- | --- | --- | --- |
| 8-A | Grace period for device sensors and start-up grace after a connect | 1.1, 1.2 | `control-safety` |
| 8-B | Calmer notifications, log trips and the emergency stop | 1.3, 1.4 | standard |
| 8-C | Separate "Now" and "Next", also in the HA sensor | 4.1 to 4.3 | standard |
| 8-D | Honest evening target, day line, term explanations | 4.4 to 4.6 | `optimizer-engineer` for the reasons |
| 8-E | Price status visible, the empty Tibber answer as its own error | 2.1, 2.2 | standard |
| 8-F | Status line, emergency stop banner, "why is nothing happening" per device | 1.5, 7.2, 7.3 | standard |
| 8-G | Air conditioners: duplicates, names, cadence, per-device grace | 3.1 to 3.4 | `device-adapters` |
| 8-H, 8-I | Page "Goals" (display, then editing) | 5.1 to 5.6 | standard |
| 8-J | Second price source (sensor with forecast) | 2.3 | standard |
| 8-K to 8-M | Test lab: ADR and skeleton, scenarios and report, replay of a real day | 6.1 to 6.5 | `architect`, `control-safety` |
| 8-N | Review with screenshots, then the design pass | 7.1, 7.4 | standard |
| later | Fallback power model, frozen device values | 1.6, 1.7 | `control-safety` |

8-A to 8-C fix what disturbed the maintainer on 2026-11-29. If the test lab matters more than the
goals page, 8-H/8-I and 8-K to 8-M swap places.

## 9. Tests and verification

- 8-A: unit and property tests of the watchdog (grace never extends beyond its limit, a trip
  always follows a fault that outlasts it, no fault kind other than `unavailable` is ever
  bridged), invariant tests for `check_sensor_grace`, gate tests (no release during the grace
  period, increases rejected, decreases accepted), control stack tests for the start-up poll, and
  simulator scenarios: 10 s dropout, 120 s dropout, a flapping input, HA restart with entities
  40 s late and one with a unit whose entities arrive 30 s after `RUNNING`. W1 has hand-written
  physical oracles per control kind (`tests/safety/test_command_raises.py`), and the fixes of
  both review rounds are pinned by mutation (each mutant fails a test).
- 8-B: the restarts of 2026-11-29 as a notification test (0 messages).
- 8-C: generator check "every plan reason has a kind"; the plan of 2026-11-29 as a fixture.

## 10. Risks

- A grace period hides a real outage for up to its length. Bounded: no increase during it,
  decreases stay allowed, the hard maximum is 300 s, and grid, PV and battery sensors are not
  covered.
- Home Assistant may report `RUNNING` while a cloud integration still retries its set-up. A
  device whose entities were `unavailable` during the start-up is in its cool-down then; the
  device grace bridges up to `device_grace_s` more, after that it trips (paused with the entity
  named; PR 8-B announces it only after 5 minutes).
- A sensor that drops out again and again (more often than once per `device_grace_s`) pauses its
  device after the first grace period and keeps it paused while that goes on. Intended: such an
  input is not a basis for raising a load. The pause names the entity.
- The start-up grace pauses control for up to 180 s when Home Assistant hangs in `STARTING`.
  Accepted: nothing would be controllable in that state anyway.

## 11. Open questions for the maintainer

The German originals are in the Claude Doc and in the PR descriptions.

1. Emergency stop: was it pressed on purpose at 15:13 on 2026-11-29? (Not touched.)
2. Values for 8-A and 8-B: device grace 60 s, start-up grace at most 180 s, notification only
   after 5 minutes of pause. Default: as stated.
3. Tibber: does the contract run on the account that is set up in Home Assistant? If the
   official integration keeps returning no prices, 8-J moves before 8-E.
4. Grid charging: should "off" be fixed for this system? Then the unreachable evening target
   disappears with 8-D.
5. Test lab as a page of the existing app (default) or as a separate app?
6. Goals page or test lab first? Default: goals page.

## 12. Deviations during implementation

### 8-C

- The kinds live in `planner/reasons.py` only. `planner/explain.py` and `planner/views.py`
  (named in 4.1) are unchanged: the reasons and the API keep their shape, and both surfaces
  look the kind up by key. No API field was added.
- "Nothing is planned today" became "for the next 24 hours" (48 in the plan view's long range):
  the list looks that far ahead, not to midnight.
- Shortfalls and other warnings are states. They no longer appear as entries of "Planned next";
  they show in "The plan right now" (under "More about this") and as context of an action. The
  honest evening target (4.4) is PR 8-D.
- An action that is already under way is shown in "The plan right now", not in "Planned next".
- The card titles are "The plan right now" / "Planned next" (German "Laut Plan jetzt" / "Als
  Nächstes geplant") instead of "Now" / "Next": the page itself is called "Now".
- The documentation screenshots still show the old card; they are regenerated with the design
  pass (7.4).

### 8-B

- The three events go to the application log, not to the decision log: a decision is the gate's
  verdict on an intent for one asset, and none of the three is one (a trip or a stop that
  releases nothing has no intent). They are logged as warnings instead, which puts them into the
  log section of the diagnostics export; `notify.sent` of the other categories is `info`.
- The trip is logged in `app/control.py` (where the watchdog's result arrives), not in
  `safety/watchdog.py`: 8-B changes no file under `suncore/safety`.
- The API cannot tell the panel from another caller of the HTTP API, so the stop's source is
  `api` or `ha_entity` (the button entities arrive over MQTT; there is no third path).
- The 5 minutes are a constant, not a setting, until question 2 is answered.

### 8-A

- The per-device grace override ("adjustable per device") is not in 8-A: a new `DeviceConfig`
  field changes the template schema, the device identity rules and the device form. It moves to
  8-G. The global value is an expert parameter.
- The start-up grace also covers the **site** sensors (the plan text named device entities
  only): after a restart the inverter and meter entities are `unavailable` like every other, and
  a site trip pauses every device and announced each of them.
- New in 8-A although the plan listed it under 1.3: the cool-down after a connection loss has its
  own reason (`safety.reconnect_cooldown`). Without it every reconnect still announced every
  device, which made the "no notification" criterion of 1.2 unreachable.
- From the `control-safety` review (two rounds, findings F1 to F7), beyond the plan text: the
  grace period is per episode, not per dropout (F2); a scope with a waived fault cools down
  after the start-up, also on the first connect (F3); the size of a change without a measurement
  is judged against the observed level for every control kind (F1), which also tightens the
  surplus and grid rules outside a grace period whenever a device has no usable estimate.
- Third simulator scenario `device_flapping` (gone for 5 s every 20 s): one grace period, then
  the trip; nothing is written in between.
- From the second review round: W1 is judged by the direction of the command instead of the
  power delta (N1, N2), and the device grace also bridges inside the cool-down that follows the
  start-up grace (N3), with the scenario `ha_restart_late`.

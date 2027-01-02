# Planning and battery control

SunCore can look ahead. It reads the solar forecasts and prices of the integrations you already
run, learns your house's consumption, computes a plan for the next 48 hours and, if you allow it,
sets limits on your home battery. This page explains what the planner does, what you can set,
how the battery is controlled **safely**, and how you take your first battery from shadow to
assisted mode.

Everything here starts in **shadow mode**: the plan is calculated and shown, and **nothing is
written to your battery or inverter until you say so**. Read
[Known limitations and UNVERIFIED](#10-known-limitations-and-unverified) before you rely on it:
the planner and the battery control have never run against real hardware yet.

## 1. What the planner does

The planner computes a schedule for the **next 48 hours in steps of 15 minutes**. It runs
**every 15 minutes** and again **when something changes**: new prices, a new forecast, a changed
setting, a manual change on a device, a large deviation from the plan (the battery is more than
10 percentage points away from the planned charge, or the grid power is more than 1.5 kW off for
30 minutes), or when you press **Replan now**. Runs closer than a minute are merged; new prices and
forecasts alone start at most one run every 5 minutes.

For every 15-minute interval the plan holds the expected solar power, house load, battery power,
grid import and export, the planned charge of the battery and the prices, **and the reasons**.
It minimises what you pay (import cost, minus feed-in revenue, plus a small wear cost for the
battery), within the limits you set. Cost is not everything: your targets (morning buffer,
evening target, your own target charge) are part of the model, and a small bonus for
self-sufficiency keeps the plan sensible when prices are flat (see
[the self-sufficiency weight](#the-self-sufficiency-weight)).

- **Solver or rule-based.** Normally an optimiser (HiGHS) finds the plan. It has a time budget
  (8 seconds by default) and a rule-based plan is computed first as a safety net. If the
  optimiser does not finish in time, cannot solve the model, is not available or produces a plan
  that fails the feasibility check, the **rule-based plan** is used and the plan view says so
  (badge **Rule-based** instead of **Optimiser**, with the reason). The rule-based plan is
  simpler: battery first up to the morning buffer, then consumers on surplus while the evening
  target stays reachable, grid charging only to reach a target.
- **"Why?"** Every interval carries reasons in plain language, for example "Evening target
  60.6 % (cautious risk level): the night needs 4.6 kWh" or "Hold the battery at 28.7 ct/kWh: its
  energy is worth more at 19:00". You find them in the plan view (tooltip, **The plan right
  now**, **Planned next**) and on the **Now** view.
- **State or action.** A reason either describes how things are ("The battery is at its
  reserve: the house draws from the grid", a target SunCore derived, a warning) or says that
  SunCore actively does something: charge from the grid, hold the battery back, run or throttle
  a device, limit the export, charge to a target you set. **The plan right now** shows one
  sentence about this moment, marked **State** or **Action**. **Planned next** lists only
  actions with their time. If there are none it says so, for example "Nothing is planned for the
  next 24 hours: no solar surplus is expected."
- **The plan guides, the controller decides.** The real-time controller of
  [Surplus control](surplus-control.md) keeps the last word every few seconds. The plan sets
  bands (how much power a device may use, "battery first until X %") and the controller compares
  them with what really happens. A **stale plan** (older than 2 hours) or no plan at all means
  the controller behaves exactly as without a planner. Shadow, assisted and automatic apply to
  the plan's effects as before.

![Plan view with chart, the plan right now, what is planned next and the forecast panel](../assets/screenshots/plan-tablet-light-en.png)

The **Plan** view shows a chart of the next 24 or 48 hours (solar with its P10 to P90 band,
house load, battery power, grid import and export, the planned charge with the morning buffer
and evening target as lines, and the import and export price), the planner's status (last run,
trigger, next run, failures), **The plan right now** and **Planned next** with **Why?**, a table
version of the chart for screen readers and the panel **Forecasts and accuracy**. Above the chart
stands what is still to be expected today and whether SunCore intervenes. **What do the terms
mean?** explains reserve, evening target, morning buffer and risk level with the value that applies
now. The plan is a
plan, not a switching command: every device still follows its own operating mode.

## 2. Forecasts

### Solar

SunCore does not call a weather service by itself. It reads the forecasts of integrations you
have installed, in setup step 4 (**Solar**, section **Forecast sources**):

| Source | Notes |
| --- | --- |
| Solcast | Reads the integration's forecast attributes (P10, P50, P90), or its read-only query action. SunCore never calls the Solcast API. |
| Forecast.Solar | The core integration, read through the Energy dashboard. With several entries you choose the one for this plant. |
| Open-Meteo Solar Forecast | The HACS integration. |
| Generic | A template that maps an entity's attributes to a forecast curve. |

You can use **several sources** at once. Their forecasts are **blended by their measured
accuracy**: each night SunCore compares every source with what your solar panels really produced
over the last 14 days and gives better sources more weight (every source keeps a minimum share).
Until enough days have been compared all sources count equally. You can also set a fixed share
per source (**Weight in the blend**).

On top of that SunCore learns each source's **systematic error** (for example "too high in the
morning when it is overcast") per hour of the day, season and weather class, and corrects it.
This **calibration becomes active after 30 days with data**; before that the forecasts are used
as delivered, and the panel shows "0 of 30 days with data". Hours in which the inverter or the
export limit **clipped** the output are recognised and left out of the learning, so a limited
plant does not teach the forecast to be too pessimistic.

The panel **Forecasts and accuracy** (below the plan chart) shows for every source how fresh
its data is, its error (MAE) and bias per lead time (0 to 6, 6 to 24 and 24 to 48 hours ahead),
the blend weights and the state of the calibration. Bias is actual minus forecast: positive means
the source was too low. Figures appear after the first night with enough data (**Collecting
data** until then).

**Open-Meteo:** the data of the Open-Meteo Solar Forecast integration is licensed under
**CC BY 4.0**. SunCore shows the attribution "Solar data from Open-Meteo.com, licensed under
CC BY 4.0" in the panel as soon as an Open-Meteo source is configured. SunCore itself ships no
built-in Open-Meteo or other internet fallback in this version; without a forecast source the
plan assumes no solar power at all.

### House load

The load forecast learns what your house uses **without the controlled devices**: the base load
is the house consumption minus every device SunCore may control (those are planned separately).
It builds a profile for every quarter hour of **workdays, weekends and holidays** with a slowly
fading memory (recent weeks count more), and rebuilds the last **28 days** at the first start
from Home Assistant's long-term statistics, so it does not start from zero. Until three days are
known it uses a flat guess with a wide band; without any history the plan uses a flat 500 W and
plans no consumers (a plan hint says so).

Two optional inputs in step 4 (**Load forecast inputs**) improve it:

- A **workday sensor** (the Home Assistant Workday integration). SunCore uses its state for
  today and asks `workday.check_date` for other days. If your sensor has a `days_offset`, SunCore
  handles it: Home Assistant evaluates the sensor for the date plus the offset, and SunCore
  corrects for that.
- A **weather entity**. Home Assistant keeps no statistics of a weather entity, so SunCore
  records its outdoor temperature itself. The temperature term of the load forecast becomes
  active after 14 days with a recorded temperature.

The profiles work from day one.

### The machine-learning load model

Next to the profiles SunCore runs an optional **machine-learning load model**. It looks for the
past days that resemble the coming one most (same kind of day – a holiday counts like a weekend
day –, the same time of day, a similar outdoor temperature if a weather entity is mapped, and a
similar load level over the past week) and forecasts each quarter hour from what the house used
on those days, with a band from their spread. It needs no extra software and runs in a few tens of
milliseconds.

Choose its mode in step 4 under **Machine-learning load model**:

- **Off**: it is not computed.
- **Comparison only** (default): it is computed, stored and scored every night exactly like the
  profiles, and shown in **Forecasts and accuracy** under *Machine-learning load model*, with both
  errors side by side. The plan never uses it.
- **Automatic**: the plan uses it only while two things hold: it has at least the history the
  learning setting asks for (30 days by default), **and** in last night's comparison its mean
  absolute error over the last 14 days was at least 2 % lower than the profiles'. Both models are
  compared on exactly the same forecasts and quarter hours (at least a week of them). Once in use,
  the model stays until it is no longer better at all, so it does not flip back and forth. Without
  a fresh comparison (the nightly job failed) or with a model that could not be refitted since
  yesterday, the plan stays on the profiles. Each plan then carries a short note which model it
  used and why ("not enough history yet", "not clearly better", "more accurate than the profiles"
  with both errors).

The model is refitted once a day, the comparison is computed in the nightly job, so a switch
between the models happens at most once a day. The risk model keeps learning its error
distribution from the profile forecast.

## 3. Tariffs

Step 6 (**Tariff**) tells the planner what energy costs. You enter every price per kWh in **cents**
(ct/kWh), as it stands on your bill, also small amounts such as 0.018. Import prices can be:

- **Dynamic** from Tibber, Nord Pool, ENTSO-E, EPEX Spot or Octopus Energy, through the
  integration you already run (choose the tariff template; Nord Pool needs the id of its
  configuration entry, which you can look up under **Developer tools → Actions**), or a
  **generic price list** or a **price sensor** only.
- **Fixed**, or **fixed time-of-use (HT/NT)** with periods per weekday, midnight crossing and
  months.

**Price formula.** Many sources deliver only the **spot price** (the market price). The planner
cannot optimise on that, because you pay grid fees, levies, margin and VAT on top. In **What the
price contains** choose **Spot price only (fees and taxes on top)**, switch on **Turn the spot
price into my end price** and enter the multiplier, grid fee, levies, margin and VAT (end price =
(spot × multiplier + grid fee + levies + margin) × (1 + VAT)); optional time-variable grid fees
(section 14a EnWG module 3) can be added as time windows. The formula is **only for spot
prices**: Tibber's `price` is an all-in end price (choose **End price (everything included)**), and
a fixed price needs no formula. A source that delivers bare spot prices **without** a formula is
refused by the planner: it plans without price optimisation (self-sufficiency only) and says so
("delivers bare spot prices and no price formula is configured"), and the system check warns.

**Feed-in** is **fixed**, **tiered by plant size** (you enter the rate of every tier, for example
the two German rates up to and above 10 kWp, and the last tier must cover the whole plant; the
region profile does not carry the official table yet) or **none**. **Negative-price rule:** in a
region where feed-in is not remunerated at negative prices (profile `de`), the plan values export
at zero in those intervals and prefers to put the surplus into the battery and consumers instead.
Curtailing the inverter is a separate, opt-in feature that stays off until the inverter
adapter is verified (see [Grid limits](grid-limits.md#inverter-limit-and-the-verification-test)).

Tomorrow's day-ahead prices are expected from 13:00 local time; until they arrive, later hours
without a price are estimated from the same time of day over the last week (with less than three days
of history: the median of the known prices) and marked as estimated, and
**grid charging never relies on an estimated or unknown price**. Stored energy counts 10 % less than
the estimated price in such hours: the battery waits for an estimated dear hour only if that clearly
pays.

### Price forecast for the days after (optional)

With a dynamic tariff SunCore can use a forecast that knows the weather instead of this estimate. The
free project [EPEX Predictor](https://github.com/b3nn0/EpexPredictor) fits well. There are two ways:

- **Public server, no key:** install the EpexPredictor integration as its own guide describes and
  choose **Public EpexPredictor server** during setup. Its operator gives no guarantee and may switch
  the server off at any time.
- **Your own server:** also install the EpexPredictor app, enter a free ENTSO-E API key there and
  choose **Local App** in the integration. Without a key the forecast for Germany and Austria is
  much worse, says the project.

Choose your country and leave surcharge and tax at 0. Then enter the sensor **Price prediction** in
the expert mode under **Tariff**, **Price forecast sensor**. SunCore learns VAT and surcharges itself
by comparing published exchange prices with your end prices. The plan then says which hours use the
forecast and what was learned.

Published prices always win, and the battery is never charged from the grid on a forecast. If the
sensor is unavailable or does not fit your prices, the estimate from the last week applies again.
With a fixed price the forecast brings nothing.

## 4. Targets and strategies

All of this is set in step 5 (**Battery**: sections **Battery model for the planner** and
**Strategy**) and step 8 (**Priorities and goals**).

### Quick setting

At the top of step 8 one choice sets the single controls at once. It applies once you save, and
nothing changes as long as you choose nothing.

| Profile | Strategy | Grid charging | Self-sufficiency weight | Reserve |
| --- | --- | --- | --- | --- |
| **Economical** (recommended) | Self-consumption | automatic, when it pays | 0.01 | unchanged |
| **Self-consumption** | Self-consumption | off | 0.5 | unchanged |
| **Reserve** | Keep the battery as full as possible | automatic, when it pays | 0.01 | at least 30% |

**Economical** and **Self-consumption** switch off your own battery target by a time. **Economical**
and **Reserve** clear the price level and the schedule of grid charging, so that the prices alone
decide. When you leave **Reserve**, a reserve of 30% returns to the value before it, or to the default
(the minimum charge of the battery, or 10%) once it was saved. The order of the devices, the charging
power and the risk level stay. If you change one of these controls afterwards, it says **Own settings**.

**Feed in or store?** The plan compares both. Storing pays while the feed-in tariff is below the
import price less losses and wear. Where feeding in is worth more, **Economical** plans to feed in and
**Self-consumption** stores anyway. House and devices always get solar power before the grid, and the
battery never feeds into the grid.

SunCore keeps the battery from charging for a while where that pays:

- Feeding in earns less later in the day, and the sun still fills the battery then.
- The export limit would cut off solar power around noon. The battery keeps room for it.
- Feeding in earns more than the energy in the battery could save later at all.

The gain must be at least 1 cent per kWh, and the cautious forecast must still fill the battery. A
battery target of your own always goes first, and close to the reserve the battery always charges.
With a fixed feed-in tariff below your import price and no export limit nothing changes. The battery
adapter must be able to limit charging: **KOSTAL PLENTICORE G3 battery limits over Modbus** or
**Battery with number entities** with a charge limit. With any other it only shows in the plan.

### Risk level

Forecasts are wrong sometimes, and the battery should not run empty because of it. The **risk
level** says how sure the plan must be to reach the battery targets:

| Risk level | Plans for | Meaning |
| --- | --- | --- |
| **Cautious** (default) | a poor forecast (90 %) | The targets are met in about **9 of 10 cases**. |
| **Balanced** | 75 % | The targets are met in about 3 of 4 cases. |
| **Bold** | the median forecast | The targets are met in about half of the cases. |

SunCore learns how wrong the forecasts really are, per weather class, from the difference between
the net energy that was forecast (solar minus load) and what happened. Until 30 days of history
exist it uses the sources' own P10/P90 bands (labelled as such). The learnt error decides how
large the buffers are: more uncertainty, bigger buffer.

### Morning buffer, evening target, bridging

- **Morning buffer** ("battery first until X %"). Until the battery has reached X %, solar surplus
  charges the battery before consumers get it. X is computed from the forecast: higher when the
  day is uncertain, lower when plenty of solar is expected. In the plan chart it is the dashed
  line **Morning buffer**. **Minimum morning buffer** (step 5) is your own floor under the
  learnt value; empty means learnt only. Above X the surplus goes to consumers **as long as the
  plan says the evening target is still reachable**. SunCore compares X with the **live** charge
  every few seconds, so a day that deviates from the plan is handled correctly.
- **Evening target** (dashed line **Evening target**). The charge the battery should have at the
  start of the evening deficit, so that it carries the house through the night: the night's
  consumption plus, with **Bridge into the next day** on, the missing energy of a weak next day
  (the 48-hour horizon shows it), at the chosen risk level, up to your maximum charge. It is
  never below your own target. It only decides whether the battery or the consumers get the
  **surplus**. Whether energy is held back or bought is a matter of price, and on a fixed price
  the battery simply serves the house. Exception: the strategy "as full as possible". When the
  sun is not enough for the evening target, the plan says so in one sentence and draws the level
  it can reach. This is no warning: there is nothing you need to do.
- **Your target.** The goal **Have the battery at a target charge by a time** (step 8) is a
  **floor**: the plan keeps the battery at least at that charge at that time, and the real-time
  controller keeps the battery first while it is below. The plan can ask for more, never less.

Hard limits (reserve, maximum charge, your target, the minimum morning buffer) are always set by
you and always win over what is learnt.

### Strategies

| Strategy (step 5) | What it does |
| --- | --- |
| **Self-consumption** (default) | Learnt buffers as above; the battery covers the night and bridges a poor next day where that pays. |
| **Keep the battery as full as possible** (`prefer_full`) | "Battery first" up to the maximum charge, always. Consumers only get surplus the battery cannot take. The battery is also kept for the evening: until then the house buys power. |
| **Reach a target by a time** (`target_by_time`) | Like self-consumption. The goal of step 8 (target charge and time) is a firm target with **every** strategy. |

### One-off goal: full by, keep until

Under *Settings > Goals and mode* you set a goal that counts only once: "Full today" or "Power cut
announced" (full by 8:00, keep it until 16:00). You can change the times and the charge level. The
goal ends by itself and replaces the daily target on its day.

- **Also charge from the grid for it:** in the last 24 hours before the goal SunCore may buy energy,
  at any price and even if grid charging is otherwise off. It takes the sun first and then the
  cheapest hours. Connection limit, phase limit and maximum charge level still apply.
- **Keeping it:** until the end the energy stays in the battery and the house draws from the grid.
- **During the power cut** SunCore lifts the discharge lock as soon as the sensor for backup power
  ("Grid connection" step) reports it. Without that sensor, end the goal by hand before the cut.

The card "This applies now" says whether the plan reaches the goal and, if not, why.

### The self-sufficiency weight

Step 8 has the expert field **Self-sufficiency weight per kWh**, default **0.01** (1 cent per
kWh in your currency). Think of it as a tiny bonus for every kWh you use from your own panels
instead of buying: the plan values it at 1 ct/kWh more than the price. It only decides between
options whose cost differs by **less than 1 ct/kWh**, so it costs at most 1 ct per kWh; it prevents
the optimiser from picking arbitrarily among equal-cost plans on a flat tariff. **0** means pure
cost.

### Grid charging

**Off by default.** In step 8, **Charging from the grid**: **Allow charging the battery from the
grid** only works together with at least one rule:

- **Automatic: charge only when it pays** (the default once you allow it): the prices decide, see
  below. With a fixed price it never charges from the grid.
- a **price level** ("charge only at or below this import price"), and/or
- a **weekly schedule** (windows in which charging is allowed; **Fill with the night window
  22:00–06:00** gives you a start). With both set, both must hold.

A price level or a schedule narrows the automatic mode. **Charging power from the grid** limits the
power; empty means the battery's own limit.

On a **dynamic tariff** one more rule always applies, the **spread**: SunCore only charges when a later
price is high enough above the charging price (plus the wear cost and a margin of about 3 ct per
kWh) to pay for the losses. **Without a known price SunCore never charges from the grid**, and it
needs your **import limit** (step 3) so it can never exceed the connection. Charging is only
planned for intervals the plan allows, with the live price checked again at execution.

**How much, and when is the battery held back?** The plan buys only the energy whose later use saves
more than it cost, after about 10 % losses, wear and margin, and it counts the solar power it expects
in between. For example, energy bought at 19 ct must replace imports above about 29 ct. Stored energy
is held while the house can import at a price that is no higher than what the energy will save later,
even if that is the day after tomorrow. The days after the 48-hour plan count too: with sun ahead the
battery may run down, with dark days ahead the plan keeps energy for the dear hours. Charging is
planned in one block per cheap period, and the plan names the charge at which it ends.

Whether your inverter can actually be told to charge is a question of the adapter, see
[section 7](#7-adapters). On a Kostal Plenticore it works through the integration "Kostal Plenticore
Battery Control" or through register 1034, not through the built-in Home Assistant integration: there
the plan only shows "would charge".

### Charge now

You can charge yourself, whatever plan and price say: the battery card has **Charge from the grid**
with **Charging power**, **Charge up to** and **At the latest until** (at most 12 hours). It works with
every adapter that can charge from the grid, in assisted and automatic mode. In shadow mode SunCore
writes nothing here either. The card shows why a charge cannot start, why it runs with less power and
why it ended.

These limits always hold: battery and inverter, your import limit minus the house load, the
**highest current per phase** if you entered one, and no charging during a §14a limitation. The charge
ends at the target, at the end time, with **End charging**, on an emergency stop, on a change to
shadow mode, after a restart, and as soon as someone changes the battery elsewhere.

#### First test (about 15 minutes, with you present)

1. Switch off automations that control the battery and check the adapter's prerequisites
   ([section 7](#7-adapters)). Note the charge power and the maximum charge the integration holds now.
2. Set battery control to **assisted**. Start with **2000 W**, a target 5 % above the current charge
   and an end time in 30 minutes.
3. After about a minute the battery must charge with roughly 2 kW and the grid import rise
   accordingly. If it does not charge, or charges much harder, press **End charging**.
4. Press **End charging**. The charge must stop within about a minute, and the integration must hold
   your values from step 1 again.
5. Start again and let the charge reach the target. Note the charge at which it ends.
6. Only while you stand next to it, and **without SunCore**: in the integration itself set the
   maximum charge 2 % above the current charge, the charge power to 2000 W and turn `Charge Start`
   on. Watch whether the charge stops at that limit by itself. If it does not, turn `Charge Start`
   off. Then restore your values from step 1. SunCore reports a foreign control meanwhile and writes
   nothing. Stopping the SunCore app proves nothing: on a stop SunCore releases the battery and
   switches the charge off itself.
7. If the inverter stopped by itself in step 6, tick **I have checked that a charge from the grid ends
   without SunCore** under **Settings > Battery**. Without it SunCore only proposes planned charging
   from the grid, also in automatic mode. "Charge now" always works. The change puts the battery back
   to shadow mode; set its mode again.

## 5. Control: shadow, assisted, automatic

The battery has its own **Battery** card on the **Now** view and its own mode, like a device:

![Battery card and next planned actions on the Now view](../assets/screenshots/now-battery-tablet-light-en.png)

| Mode | What SunCore does with the battery |
| --- | --- |
| **Shadow mode** (default) | Calculates and shows what it **would** set ("SunCore would set"). Writes nothing. |
| **Assisted mode** | Proposes limits under **Suggestions waiting for you**; **Confirm** carries one out, and it still passes the safety checks. |
| **Automatic mode** | Writes limits itself within all limits. |

The battery acts in the **lower** of the overall mode and its own mode, exactly like a device.
**Switching the battery to assisted or automatic** asks for a confirmation that carries the
battery's **identity** (the adapter, its mapped entities and the site's charge and power
sensors). If you change the adapter or those entities, or import a configuration, the battery
**falls back to shadow**, and a stored settings document cannot raise the mode by itself.

**What SunCore writes: limits only.** Never a power set-point. SunCore tells the inverter how
much the battery **may** charge or discharge, or at which charge it must stop (a minimum charge),
and the inverter's own self-consumption control does the rest. Charging from solar needs no write
at all. When the plan needs no limit, SunCore **releases** the battery: it restores what the
inverter had before (its "baseline"), and the inverter works on its own again. SunCore never
writes values above that baseline, so it can only **restrict**, never open up.

**The effective reserve** protects the energy you rely on. It is the **higher** of the minimum
charge of your inverter (step 5, **Minimum charge**) and the **reserve plus the BMS drift
margin** (**Battery model for the planner**; the drift margin, 5 % by default, is for batteries
whose reading sags at night). The plan never goes below it, and the safety layer refuses to
write a minimum charge below it. SunCore holds **no permanent minimum-charge floor** on the
inverter: it writes a minimum charge only for planned intervals where the plan wants to keep
energy for later, and your own, lower floor outside such an interval stays as it is.

Two settings in the battery step can raise the effective reserve, never lower it:

- **Minimum charge set in the inverter:** pick the entity that shows it. SunCore only reads it.
  When you change the value in the inverter, SunCore follows by itself. For "Kostal Plenticore
  Battery Control" SunCore suggests the right entity.
- **Higher reserve in some months:** for inverters without a minimum of their own, for example 30%
  from March to October. The drift margin is added as for the normal reserve. It shapes the
  plan but is not a hard limit: at the reserve itself and in shadow mode the inverter discharges
  by its own rules.

**Learning capacity and efficiency.** Every night SunCore works out from the last 60 days how much
energy fits into the battery and how much is lost on the way in and out. That takes at least four
longer charges and four longer discharges. Jumps of the reading do not count. The efficiency is
only learned when a sensor measures the house consumption. The planner uses the learned values, the
safety layer keeps using your entries. The battery step shows both and lets you switch it off.

**Checks.** Every write is read back from the device (both Kostal paths can fail without an
error), only happens on change and is limited in rate. Three failed writes in a row pause
battery control. A battery value that freezes, an unknown charge, a stale plan or any
fault pauses control and **releases** the battery. A release is complete only when the read-back
shows the original values; until then SunCore retries and writes nothing else.

**If you change something yourself.** A limit you set by hand (in the inverter's app or in Home
Assistant) is recognised by its value and **respected**: SunCore lets go without writing and keeps
its hands off until **04:00 the next day**. One documented corner case: a value you choose that
SunCore **itself had already tried or written in the same control phase** looks like SunCore's
own value, and is reset to the baseline at the release. That is the safe direction (the
inverter's own settings), but it means your manual choice is lost in that one case; repeat it
after the release. Anything else you changed stays.

**Emergency stop.** The red button in the header releases the battery like every device within
10 seconds and nothing is written until you end the stop. A normal **Stop**, restart or update of
the app also releases the battery before the connection closes. After a crash the record of what
SunCore held is persisted, and at the next start, once Home Assistant is connected, the battery is
released.

**Assisted until the timer is measured.** Some adapters can fall back to the inverter's own
limits by themselves when SunCore goes silent (Kostal Modbus does, through a timer in the
inverter). Until you have **measured** that timer on your system (see
[section 7](#measuring-the-fallback-timer)), such a battery is **capped at assisted mode**: the
card says so, and automatic acts like assisted.

## 6. Walk-through: your first battery to assisted

Do this on a day with sun (the fallback measurement in
section 7 needs the evening instead), with the battery well above its reserve and while you are at home.

1. **Prepare.** Finish the setup assistant. In step 5 enter the capacity, the maximum charging
   and discharging power and the reserve (**Battery model for the planner**), choose the
   **strategy** and **risk level** (the defaults are fine), and choose a **Battery adapter**
   (see [section 7](#7-adapters)). In step 3 enter your **import limit**. Export a backup under
   **Settings**.
2. **Stay in shadow.** Open the **Plan** view for a day or two. Does the chart look plausible?
   Read the reasons under **The plan right now** and **Planned next**. Is the evening target near
   what the night really needs? Does the plan say "Rule-based" or show warnings (see
   [Troubleshooting](#9-troubleshooting))? On the **Now** view the battery card shows
   **Current limits** (what the inverter has now) and, when relevant, **SunCore would set**.
3. **Check the forecasts.** After the first night look at **Forecasts and accuracy**. A source
   with a huge bias or very stale data is worth fixing first.
4. **Switch the battery to assisted.** On the battery card choose **Assisted mode**, read the
   dialog and confirm. The overall mode must be **Assisted** or **Automatic** as well (step 9 or
   **Settings → Operating mode**), otherwise the battery stays in the lower one. Devices keep
   their own modes.
5. **Wait for a proposal.** Proposals appear when the plan wants a limit, for example a
   discharge lock ("Battery discharge held back" in **Planned next**). That can take
   hours or days: with a flat tariff and a full battery the plan may never need one. A proposal
   is valid for 2 minutes. **Confirm** only if the reason makes sense; **Dismiss** otherwise.
6. **Watch the first write.** After **Confirm** the card shows **SunCore holds these limits**.
   Look at the inverter's own display or the Home Assistant entity: the value must match (SunCore
   checks this itself and reports a mismatch). Kostal REST needs up to 35 seconds.
7. **Know your exits.** **Shadow mode** on the card releases the battery. **Emergency stop** in
   the header releases it at once. Setting a limit yourself makes SunCore let go until 04:00.
8. **Only then think about automatic**, after several days of sensible proposals. Adapters
   without a hardware fallback (generic, Kostal REST) are not capped, but a limit stays on the
   inverter until SunCore releases it or restarts: stay in assisted for a long time, and consider
   that a conscious choice.

## 7. Adapters

In step 5, **Control**, choose the **Battery adapter**. The default is **Observe only (SunCore
never writes)**: the battery is part of the plan, but you set it yourself. The battery card
lists what the adapter **can set**.

![Wizard step 5: battery sensors, model, adapter and strategy](../assets/screenshots/wizard-battery-tablet-light-en.png)

### Generic: Home Assistant entities

**Battery with number entities (generic).** Maps optional entities of your battery
integration: minimum and maximum charge (%), maximum charge and discharge power (W or kW), a forced
grid-charge power, and one switch each that starts the charge or blocks the discharge. SunCore
sets whichever you map; roles you leave empty are not
used. It also restores whatever the numbers held before. The adapter has never been driven on a
real battery (**Not verified with real hardware**); start in shadow and compare. This is the
adapter to use if your integration can force grid charging through a number.

### Kostal Plenticore through "Kostal Plenticore Battery Control" (charging from the grid)

Adapter **KOSTAL PLENTICORE through "Kostal Plenticore Battery Control"**, for the integration
[kostal_plenticore_battery_control](https://github.com/mbuhansen/kostal_plenticore_battery_control)
(HACS). SunCore writes no registers here. It hands the integration the **charge target** (`Battery
Maximum SOC Limit`) and the **charging power** (`Set Charge Rate`) and then turns `Charge Start` on.
At the end it turns `Charge Start` off and restores your own values. The integration's grid
protection (EMS Grid Protection) keeps working. A **discharge lock** is possible as well (`Block
Discharge`).

If the integration is installed, step 5 lists the adapter under **Suggestion for your system** with
the matching entities. Check them and click **Use this**; nothing is mapped without asking. For other
manufacturers SunCore looks for matching entities for the generic adapter in the same way. The
entities may come from any integration, also from a second one next to the one with your readings.

Needed first:

- External battery management via Modbus is enabled in the inverter (by the installer).
- The timeout in the integration is **the same** as in the inverter's web server.
- `House Fuse Size` is right and `EMS Grid Protection` is on.
- No automation and no other system (for example evcc) controls the battery while SunCore is above
  shadow mode. If a control switch of the integration is already on, SunCore writes nothing and says
  so.

**If SunCore stops while charging, the integration goes on charging.** It has no fallback for a
missing SunCore. Only the charge target it was given and its grid protection still bound the charge
then, the end time does not. Whether the target really ends a forced charge at the inverter is
`UNVERIFIED`. When SunCore starts again, it switches its own charge off.

### Kostal Plenticore through the Home Assistant integration

Adapter **KOSTAL PLENTICORE (Home Assistant integration, minimum SoC)**. It can set **only the
minimum charge** (`Battery:MinSoc`): SunCore uses it as a **discharge lock** for planned
intervals and gives it back afterwards. It **cannot limit the power and cannot charge from the
grid** (the REST interface has no such set-point): a planned grid charge is only **shown**
("would charge from the grid, but the adapter cannot force charging"), never executed. Because
the inverter's number has steps of 5 %, SunCore rounds **up**. A failed write is silent in this
integration, so SunCore reads the value back after about 35 seconds and only believes what it
sees. Without hardware fallback the lock stays until SunCore releases it: SunCore only locks for
planned intervals, never open-ended.

**The `Battery:MinSoc` entity is disabled by default in Home Assistant.** Enable it:

1. Open **Settings → Devices & services** and the **Kostal Plenticore** integration, then your
   inverter device.
2. Show the disabled entities (a note such as "+N entities not shown" lets you expand them, or
   use the filter for disabled entities) and open the number **Battery min SoC**.
3. Open its **settings** (gear icon), switch **Enabled** on and save. Home Assistant reloads the
   integration after about 30 seconds; the entity then shows a value between 5 and 100 %.
4. Compare the value with the minimum charge of your inverter's own display.
5. In SunCore step 5, **Control**, choose the Kostal adapter and map the role **"Battery min SoC"
   number of the inverter**. If the picker does not list it yet, tick **Also show hidden and
   diagnostic entities**. The optional select **Battery charging / usage mode** is read only.
6. Check the signs in the **Check the sign** panel of step 5 (the battery sign of the Kostal REST
   integration is `UNVERIFIED`), then keep the battery in **shadow** and watch the first
   proposals in assisted mode.

(The menu names are from memory of Home Assistant, not clicked through for this guide; they differ
between versions.)

### Kostal Plenticore through Modbus (§3.5 limits)

Adapter **KOSTAL PLENTICORE G3 battery limits over Modbus (§3.5)**. It can set the **maximum
charge and discharge power** and has a **hardware fallback**: SunCore re-writes the limits every
20 seconds; if it stops, the inverter returns to its fallback limits after a timer (60 seconds
by default). It needs:

- **External battery management via Modbus enabled by the installer** (register 1080 must read
  `2`; SunCore refuses to write otherwise). How it is enabled is not documented here.
- A **`modbus` hub** in Home Assistant (whether it can be created in the UI is `UNVERIFIED`;
  assume YAML) with the inverter's unit id (Kostal default 71) and one sensor per register:
  1080, 1280, 1282, 1284, 1286, 1288, 1076, 1078, and register 5. Each is mapped to the role
  with that register's name in step 5.
- The **word order of register 5** (**Little endian** or **Big endian**) entered under **Modbus
  link**. SunCore never guesses it.

This adapter **runs in the simulator only** so far, because the maintainer's inverter does not
have external battery management enabled yet. It is **capped at assisted** until
`fallback_measured` is set.

#### Charging from the grid through register 1034

If you also map the role for the charge set-point (a `modbus` sensor on register 1034), this adapter
can charge from the grid at a fixed power. SunCore keeps re-writing the set-point; if SunCore stops,
the inverter ends the charge by itself after its own timeout. Enter that timeout under **Timeout set
in the inverter's web server** exactly as it is set there. After each charge SunCore waits for it
before it writes again. Planned charging is only proposed until you tick the box from the
[first test](#first-test-about-15-minutes-with-you-present).
Only **one** system may write these registers: SunCore could otherwise overwrite someone else's stop.
If several systems read, use a Modbus proxy and enter its address in the `modbus` hub.

#### Measuring the fallback timer

Do this **once**, while you are at home. It proves that the inverter really returns to its own
limits when SunCore goes silent, which is why automatic is allowed at all.

**Safe test, in short:** with all devices in shadow and the battery in assisted, confirm one
discharge lock in the evening (house load above solar), kill SunCore abruptly so that it cannot
hand anything back, and watch when the battery starts discharging again. Expected: 40 to 60
seconds after the kill (the configured timer minus the time since SunCore's last re-write), plus
the delay of your power sensor.

Before you start:

- The battery is well above its reserve (for example 30 points), the house load is low and no
  large load starts (no wallbox, no heat-pump boost, no cooking). Solar is **below** the house
  load, so the battery is discharging before the test (evening or a dull day). The lock SunCore
  proposes is a **full discharge lock** (0 W): the house imports its whole load for a few
  minutes, and, if the inverter does not fall back, until you restore it. It is not an
  emergency-stop situation.
- Put **every device card in Shadow mode** (the overall mode stays Assisted). A killed SunCore
  can release nothing: a device it had switched on would stay on while the battery is locked,
  and no import limit is watched any more.
- Leave the Modbus timer at its default (`fallback_timeout_s` 60 s, `heartbeat_s` 20 s). The
  sensor of register 1080 shows `2`, and you know the battery's own limits (1076, 1078). The
  fallback registers are checked in step 2.
- You can see the **battery power** and the **grid power** with timestamps (a history graph).
- You know how to reach the Home Assistant host's shell (for example the "Advanced SSH & Web
  Terminal" app with protection mode off) **or** can otherwise end the app abruptly. Turn
  protection mode back on after the test.
- **Turn the app's Watchdog switch OFF** (the app's **Info** page) before the test. With the
  watchdog on, the Supervisor restarts a killed container at once, SunCore releases the battery
  and writes the limits itself within the 60 seconds, and the test shows a fall-back that never
  happened (a false positive). Turn the watchdog back on afterwards. (Behaviour read in the
  Supervisor source, `supervisor/apps/app.py` watchdog, on 2026-10-28; `UNVERIFIED` on HA OS.)
- **Abort criteria:** a modbus error in the log, register 1080 not `2`, a sensor that does not
  show what SunCore wrote, the charge approaching the reserve, grid import near your connection
  limit, solar starting to cover the load, SunCore running again before you observed the
  fall-back (see step 4), or anything you do not understand. Then do not continue: start the
  app (it releases the battery after reconnecting), switch the battery card to **Shadow mode**
  and check the log. If the limit does not return on its own: start SunCore and check that the
  register 1282 sensor shows the battery's own discharge limit and that the battery discharges
  again. If that fails too, have your installer (or installer access to the inverter's web
  interface) switch off external battery management via Modbus. Until then keep large loads
  off: a stuck discharge lock costs grid import but does not harm the battery. Leave
  `fallback_measured` at false.

Steps:

1. Set the battery to **Assisted mode** (see [section 6](#6-walk-through-your-first-battery-to-assisted)).
2. Wait for a proposal that contains a **discharge limit** (the plan shows "Battery discharge
   held back"). **Confirm** it once. The card shows **SunCore holds these limits**, and the
   register 1282 sensor shows the value. Now check the fallback registers SunCore armed before
   this write: 1288 shows 60, and 1284 and 1286 show the battery's own limits or higher. If not,
   abort.
3. Confirm the effect: with a discharge limit of 0 W the battery power goes to about 0 W and the
   house imports. Wait for at least one heartbeat (20 s) to see the value held. If the battery
   was not discharging before (solar covers the load), the test cannot show the fall-back: let
   the proposal run out and try another evening.
4. Note the time (to the second). While the card still shows **SunCore holds these limits**,
   end the container with `docker kill <name>` without a `--signal` option (that sends SIGKILL).
   Find the name with `docker ps` (it ends in `suncore`; the exact name is `UNVERIFIED`). Never
   use `docker stop`, `docker restart`, `docker kill --signal=TERM`, `ha apps stop` or the Stop
   button: they let SunCore shut down cleanly and hand the battery back, which proves nothing.
   Check on the app page and with `docker ps` that the app **stays stopped**. Later, after you
   start it, look in the **Decision log** for the entry "Restart after an unclean stop"
   (`safety.crash_recovery`): its time must be **after** the fall-back you observed, otherwise
   SunCore wrote the limits itself and the measurement is void.
5. Watch the battery power and the grid power. When the inverter falls back, the battery starts
   to discharge into the house and the grid import drops. Note the time when that happens. The
   time from the kill to that moment is your result. It is the timer minus the time since
   SunCore's last re-write (0 to 20 s), plus your sensor delay. Do not use the 1280/1282
   sensors for this: they may keep showing SunCore's last value after the fall-back
   (`UNVERIFIED`).
6. **Expected:** the battery discharges again between about 40 and 60 seconds after the kill,
   plus one sensor step (15 seconds assumed). Much faster than 35 seconds means something other
   than the inverter's timer gave the limits back (SunCore was not killed abruptly, or something
   else wrote them): the run is void. If the battery has not started to discharge after three
   times the configured timer (3 minutes), **abort**: start SunCore, and take the inverter back
   by hand as described above.
7. Start the app again. It finds the record of what it held and releases the battery (writes the
   own limits) once Home Assistant is connected. Turn the app's Watchdog back on and set the
   device cards back to their earlier modes.
8. Repeat once for confidence. If both runs fell back as expected: **export** the configuration
   under **Settings**, set `"fallback_measured": true` in the `battery` section of the file
   (`sections → battery → body`), and **import** it again. The battery card then no longer shows
   the assisted cap (the setting has no switch in the panel yet). `fallback_measured` is your
   own statement; SunCore does not check it. It only lifts the cap: it does not switch anything
   to automatic and does not change the timer or the heartbeat. It is valid only for the timer
   you measured with, on this inverter and firmware. If you change `fallback_timeout_s` or
   `heartbeat_s`, update the inverter firmware, replace the inverter or re-wire the modbus hub,
   set it back to false and measure again. An import resets the overall mode and the battery to
   shadow, as it always does: switch them again, one step at a time.

If either run did not fall back, fell back later than 60 seconds plus one sensor step, or was
void, leave `fallback_measured` at false (the cap stays) and open an issue with your
measurements.

## 8. What else you will see

- **Settings** lists **Battery (control and planning)** (adapter, strategy, risk level) and
  **PV forecast** (the number of sources). Both can be opened, restored and exported like every
  section.
- **Setup step 10** shows the **First plan**: expected solar, consumption, import and export of
  the next hours and the battery's lowest, highest and final charge. **Update the preview**
  recomputes it.
- The **Decision log** also lists battery decisions with reasons.
- The planner needs the battery's charge. Without it ("Waiting for the battery's state of charge
  before planning") there is no plan.

## 9. Troubleshooting

- **"There is no plan yet: SunCore controls on surplus rules only."** The planner has not run.
  It waits for prices and forecasts and starts at the latest 5 minutes after the first
  connection; the plan view's hint names what is missing (for example "Waiting for the
  battery's state of charge" or "Nothing to plan yet: the site is not set up or Home Assistant is
  not connected"). Press **Replan now** after you fixed it.
- **"The plan is older than … h" / stale.** After 2 hours without a new plan SunCore stops
  using it and controls on surplus rules only (the Phase 3 behaviour). Look at the **Planner**
  block for failures and the log; the last good plan stays shown, flagged as stale.
- **Plan is "Rule-based".** The optimiser did not deliver; the badge's reason says why (time
  budget, solver not available, ...). The rule-based plan is safe but less clever.
- **"No electricity prices: planning for self-sufficiency only"** or **"… delivers bare spot
  prices and no price formula is configured"** (the same warning appears in the system check of
  step 10). The plan runs in a flat mode without price optimisation. Check the price source
  (**Tariff** status) or add the price formula in step 6.
- **"The battery's state of charge is unknown: the battery is left out of the plan"**, **"No
  solar forecast"**, **"No load forecast yet"**. Fix the entity or add a forecast source (step 4);
  the plan names every missing input.
- **Your target "cannot be reached".** The plan says "Your target of 70 % at 18:00 cannot be
  reached: the plan expects 55 %" and names the cause: the sun is not enough, and charging from the
  grid is off or limited by price, times or power. Lower the target or allow grid charging. Only a
  target you set yourself is reported like this.
- **The battery card says "Paused: …".** Battery control is paused for a reason (frozen
  reading, stale inputs, a failed release, three failed writes). The reason names it; it
  resumes after the values are plausible again.
- **"The battery adapter cannot force charging: shown only".** Expected with the built-in
  Kostal integration. Choose an adapter that can charge from the grid ([section 7](#7-adapters)).
- **No accuracy figures.** They are computed each night; wait for the first night with data.
- **More** in the troubleshooting section of the
  [app description](https://github.com/pxljake/suncore/blob/main/addon/suncore/DOCS.md) and in
  [Surplus control](surplus-control.md).

## 10. Known limitations and UNVERIFIED

- **Never run on real hardware by the project so far.** Planner, forecasts, tariffs and the
  battery path are tested in the simulator and with fixtures read from the integrations' source
  code. Wording and menu paths in this guide were not clicked through on a real Home Assistant.
- **Kostal Modbus** runs in the simulator only: how external battery management is enabled, the
  inverter's fallback timer and the byte order of register 5 and of the timer register 1288
  are unverified. The procedure
  above is meant to measure it.
- **Kostal REST:** the sign of the battery and grid power, how soon the minimum charge is read
  back (35 seconds assumed) and whether out-of-range values are clamped are unverified.
- **Grid charging** (Kostal Plenticore Battery Control, register 1034, generic) has run in the
  simulator only. Unverified: whether the target handed over ends a forced charge at the inverter,
  and how long its timeout really is.
- **Generic adapter:** exercised in the simulator only.
- **The planner's weights and rules** (penalties for missed targets, the value of energy left at
  the end of the horizon, the device budget) are reasoned, not fitted. On a day with far less sun
  than forecast (below about half of the planned solar energy) the evening target can be
  missed by a few percentage points, because the consumers took their share first. Solve times on a
  Raspberry Pi (aarch64) are not measured; on a PC they are a few milliseconds.
- **Calibration and risk constants** (clear-sky classes, shrinkage, bounds 0.5–1.5, default bands
  per weather class) are reasoned, not fitted to real data; they need your 30 days.
- **Tariffs:** how VAT applies to negative spot prices is assumed; the negative-price rule for
  all-in sources such as Tibber uses the end price as a stand-in; the publication time of
  tomorrow's prices (13:00) is assumed; Nord Pool's configuration entry id must be entered by hand;
  the official German feed-in tier table is not built in.
- **Not modelled:** thermal behaviour of air conditioners and water heaters in the plan (they
  only get the surplus). Export limiting through the inverter, peak shaving, the wallbox, the
  heat pump and shiftable programs are planned and controlled by separate features: see
  [Grid limits](grid-limits.md), [EV charging](ev-charging.md), [Heat pump](heat-pump.md) and
  [Programs](programs.md).
- **History:** the plan view, the history view and the analysis exist since Phase 5.
- **After a restart** the first plan is computed from scratch (stored plans are not read back).
- **Time series** (`timeseries.db`) are not part of the app backup; SunCore rebuilds 28 days of
  quarter-hour history from Home Assistant's statistics. The learnt corrections need new days.
- **Downgrade:** this version stores its data in database schema 6 (`timeseries.db` schema 3),
  which earlier versions cannot open. Export the configuration before updating.
- **Compared with EMHASS and Predbat:** both are far more mature optimisers with years of
  field experience; SunCore's planner is new and unproven on hardware. What SunCore adds is one
  app with forecasts, plan, battery control, a safety layer, shadow mode and a reason for every
  decision, set up through a wizard. evcc remains the better choice for charge points.

See also: [Quick start](quick-start.md), [Surplus control](surplus-control.md),
[Contribute a device template](device-templates.md), [compatibility list](compatibility.md).

# Heat pump

SunCore can use surplus solar power to heat a hot-water store a little more than usual. It does
this in one of two ways:

- **SG-Ready** (template `generic.heat_pump_sg_ready`): two potential-free contacts, switched
  through two Home Assistant `switch` entities, put the heat pump into "normal" or "raised"
  operation.
- **Set-point lift** (template `generic.heat_pump_dhw_setpoint`): a `water_heater` entity whose
  target temperature SunCore raises within a band you set.

**This is the least tested part of SunCore.** No heat pump was available: it has run in the
simulator only. Like every device it starts in shadow mode and runs at most assisted until you
confirm the behaviour.

## 1. Set it up

In the setup assistant, step *Devices*, choose the template and map the entities:

- **SG-Ready:** the two contact switches (A and B) and, strongly recommended, a **store
  temperature probe** (a temperature sensor of the hot-water store). Enter the electrical power
  the pump draws while it runs. Without a probe SunCore never goes beyond state 2.
- **Set-point lift:** the `water_heater` entity. SunCore only writes values inside the entity's
  own minimum and maximum.
- Both: the **comfort band** (default 45 to 55 °C) and the *behaviour confirmed* checkbox
  ("I checked the behaviour of this device and confirm it") once shadow mode looked right.

The default contact mapping is **normal = A off, B off; raised = A off, B on; forced = A on, B
on; (block = A on, B off)**. This is the common wiring but the SG-Ready label document was not
read: **check your heat pump's manual before you switch to assisted.**

## 2. Templates by manufacturer

| Manufacturer | SG-Ready contacts | Hot water set-point (integration) |
| --- | --- | --- |
| Wolf (CHA, FHA) | `wolf.sg_ready` | `wolf.dhw_setpoint` (ism7mqtt, HeatWrite) |
| Vaillant | `vaillant.sg_ready` | `vaillant.mypyllant_dhw` (mypyllant) |
| Viessmann | – | `viessmann.vicare_dhw` (ViCare) |
| Stiebel Eltron | `stiebel_eltron.sg_ready` | `stiebel_eltron.isg_dhw` (stiebel_eltron_isg) |
| Bosch Compress | `bosch.sg_ready` | – |
| alpha innotec, Novelan (Luxtronik) | `alpha_innotec.sg_ready` | `alpha_innotec.luxtronik_dhw` (luxtronik2) |
| NIBE (S) | `nibe.sg_ready` | – |
| Mitsubishi Ecodan | `mitsubishi.sg_ready` | `mitsubishi.melcloud_dhw` (MELCloud, MELCloud Home) |
| Samsung EHS | – | `samsung.ehs_dhw` (SmartThings) |
| LG Therma V | – | `lg.thinq_heat_pump_dhw` (ThinQ) |
| Midea | – | `midea.dhw` (Midea) |
| Atlantic, Thermor | – | `atlantic.overkiz_dhw` (Overkiz) |
| Qube | – | `qube.dhw` (HR Energy Qube) |

The editor shows what to set on the heat pump itself first. Any other brand works with a generic
template: `generic.heat_pump_sg_ready` for contacts, `generic.heat_pump_dhw_setpoint` for a
`water_heater` entity, `generic.heat_pump_dhw_number` for a `number` entity in °C.

- **Wolf:** Home Assistant's own Wolf SmartSet integration only reads. With contacts, set WP025 to SG
  (factory setting: PV). State 3 only recommends a start; to store more heat than usual set WP027
  above 0 K and tick "Allow SG-Ready state 4".
- **alpha innotec / Luxtronik:** both contacts open is *lowered* operation there. Normal operation
  needs contact B closed, so close it before you start and do not use the generic template.
  **A closed with B open is the utility lock:** if relay B alone fails during raised operation, heating
  and hot water stay off until B closes again, and SunCore cannot repair that. Use one relay module for
  both contacts. Safer still is B on the normally closed (NC) side of its relay: without power
  the heat pump then runs normally. That works **only** with an inverted switch entity (in the relay
  firmware or as a template switch), otherwise every lift becomes the lock. Check both states on the
  Luxtronik display before you leave shadow mode.
- **Bosch, Vaillant, alpha innotec:** the templates offer no state 4. Vaillant does not support it,
  on the Compress AWEi the same contacts are the utility lock, and on the Luxtronik the raised
  operation is already the top state.
- **BSB-LAN:** not offered on purpose. Its water heater entity changes the normal or the reduced
  set-point, whichever is active, so SunCore could restore your value into the wrong one.

The manufacturer templates lift the hot water in one step of up to 5 K instead of many small ones:
cloud services limit the number of calls, and some controllers (Wolf BM-2) store every set-point in
a memory with limited write cycles.

## 3. What SunCore does

| Aspect | Behaviour |
| --- | --- |
| SG state 2 (normal) | The resting state. |
| SG state 3 (raised) | Used when there is surplus and the store is below the comfort maximum. |
| SG state 4 (forced on) | **Only with your explicit opt-in** (`allow_forced`). Off by default. |
| SG state 1 (utility block) | **Never.** SunCore does not write it, and the two contacts are switched one after the other so that a change never passes through it. |
| Dwell | At least 10 minutes between two state changes, besides the minimum run (20 min), the minimum pause (10 min) and 3 switches per hour. |
| Comfort band | Never raised at or above the band's maximum, and not with an unknown or stale probe. Restart hysteresis: 3 K below the maximum. |
| Set-point lift | Up to 5 K in 0.5 K steps, inside the comfort band, never below your own set-point. |
| Fail-safe | Back to state 2 (or your own set-point) at once, ignoring dwell and switch limits, when the probe is unknown or stale, the heat limit is reached, there is no probe, §14a is active (device flagged) or the house is in island operation. Nothing is raised while such a cause holds. |
| Release | An emergency stop, shadow mode, a trip or a stopped app restore the contacts or the set-point you had before. A lock someone else set (state 1, or state 4 without opt-in) is left as it is, never lifted. |

## 4. Planning, model and COP

The planner treats the store as a first-order thermal model. When the learner has enough history
(about two weeks of probe, power and weather data, 15-minute resolution) it fits the heat loss
against the **outdoor** temperature and the pump's **COP** against the outdoor temperature. Until
then the planner uses a generic air-to-water COP curve and an energy-only model. The device card
shows the **SG state**, the **lift**, the COP range (marked "assumed" when it is the generic
curve) and the learned model's error. It does not show the COP at the current weather yet.

The plan pre-heats the store with surplus. Pre-heating with cheap **grid** power is planned
only if you opt in (`grid_preheat`), and **the controller does not execute it yet.**

## 5. Known limits and UNVERIFIED

- Simulator only. The contact mapping, the vendor's SG-Ready behaviour and which integrations
  expose hot water as a `water_heater` (and how fast they apply a target) are unverified.
- The template defaults (dwell 600 s, minimum run 1200 s, pause 600 s, 3 per hour, comfort band
  45 to 55 °C, restart 3 K) are conservative design values, not manufacturer or legionella
  rules.
- The model learns losses against the outdoor temperature. A store indoors loses to the room,
  and a small fast store stays energy-only with 15-minute data.
- A set-point lift with an unknown temperature has no extra fail-safe: the set-point itself is
  bounded by the comfort band and the entity's range.
- There is no SG-Ready-through-a-select template and no heat-pump entities in Home Assistant
  yet (see [Home Assistant entities](home-assistant-entities.md)). Heating circuits, cooling
  and space heating are not controlled.

See also: [Surplus control](surplus-control.md), [Grid limits](grid-limits.md),
[Planning and battery control](planning-and-battery.md).

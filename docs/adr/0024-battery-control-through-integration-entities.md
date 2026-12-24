# ADR-0024: Charging from the grid through integration entities, the Kostal set-point as second route

- **Status:** proposed (the maintainer asked for this on 2026-12-22/23; default applies)
- **Date:** 2026-12-23
- **Deciders:** maintainer, lead engineer, `control-safety`
- **Research:** [`kostal-plenticore-modbus.md`](../research/kostal-plenticore-modbus.md) (§3.4,
  §3.5, "Grid charging check 2026-12-23"); extends [ADR-0013](0013-battery-as-controlled-asset.md)

## Context

ADR-0013 left §3.4 set-points open: §3.5 can only limit and the REST integration has no power
set-point, so planned grid charging is never executed on a Kostal. The maintainer wants to charge
with a fixed power up to a target SoC, by hand and without the planner (reserve, one-off
charges; from 2027-01-01 the tariff is fixed, so the planner has no price reason to charge).

Facts (sources in the research note):

- Register 1034 is the DC charge power set-point (W float, negative = charge, RW). It needs
  "external via protocol (Modbus TCP)" (register 1080 = 2), set by the installer.
- KOSTAL's manual: without external signals the inverter returns to its internal control after a
  time set in the web server. The value is not readable in the documented register map. evcc and
  forum users use 60 s. `UNVERIFIED` on the maintainer's inverter.
- openHAB users report that a set-point stays in force as long as *any* external battery register
  is still written. A §3.5 heartbeat could therefore keep an old 1034 value alive.
- `modbus.write_register` does not report a failed write (ADR-0013).
- The gate accepts grid charging only from a fresh plan interval (B3).
- The maintainer's inverter is reached through a Modbus TCP proxy (Home Assistant app
  `ha-modbusproxy`), because it copes badly with several connections. The proxy (source read
  2026-12-23) forwards every function code unchanged, one request at a time, tries twice and has a
  10 s timeout, so a write can arrive up to about 20 s late.
- The custom integration `kostal_modbus_control` (4.4.0, source read) writes 1034 the same way:
  every timeout / 2, then silence for timeout + 15 s after a stop. On the maintainer's system a
  1 kW request through the proxy ramped the battery to 518 W of charging before it was stopped
  (recorder, 2026-12-22 23:18-23:20). This shows the register path works, not that SunCore does.
- That integration also lowers its charge power so that no phase exceeds 90 % of the configured
  house fuse ("EMS grid protection"), and keeps a maximum SoC (register 1044). Its control
  switches exclude each other. It does **not** stop when Home Assistant apps such as SunCore stop.
- The maintainer prefers SunCore to use such an integration instead of writing registers itself,
  with the entities suggested, for other manufacturers and from a second integration too.

## Options considered

1. **Entities of an installed integration** (a charge power `number`, a start `switch`, optionally
   a block-discharge `switch` and a maximum-SoC `number`). Works for any manufacturer, the
   integration's own protection applies, one writer on the bus. SunCore cannot stop a charge once
   it is dead itself.
2. **§3.4 set-point 1034 in the `kostal_modbus` driver.** Fixed power, falls back by itself; needs
   YAML modbus sensors and a time set in the inverter's web server.
3. **AC set-point 1026.** Same mechanism; firmware problems are reported for its sibling 1024, and
   evcc uses 1034 in the field. Rejected for now.
4. **Switch "Battery Manual Charge"** (REST, installer). Only full power (about 16 kW measured) and
   no fallback. Rejected.

For the manual charge: (a) fake a plan interval, or (b) an explicit, bounded user permission next
to the plan. (a) would hide who asked for the import.

## Decision

Option 1 first, option 2 as the second route, with (b). One battery has exactly one adapter, so the
two routes never run together.

1. **Integration route** (`generic` driver, template `kostal.plenticore_battery_control`, optional
   roles in `generic.battery`). A `force_charge` switch together with a `grid_charge_power` number
   charges at that power. Order: hand over the target SoC, then the power, then switch on. End:
   switch off first, then restore the user's power and maximum SoC. Any failed step before the
   switch leaves it off.
   - *No dead-man, by design of the integration.* If SunCore dies, the integration goes on. The
     bounds that remain are the target SoC handed over as `max_soc_pct` (the integration keeps
     it by itself; whether that ends a charge forced through 1034 is `UNVERIFIED`) and its own
     fuse protection. SunCore's restart switches a charge it had started
     off. Where no maximum-SoC entity is mapped, the panel says so.
   - *One writer.* While a control switch of the integration is on that SunCore did not turn on,
     SunCore refuses to write (`safety.battery_foreign_control`). If the user changes a held entity,
     the existing override rule applies: SunCore lets go. During a charge, or while anything SunCore
     wrote would stay behind, that is a release (the power and target SunCore handed over go back,
     fields the user changed stay), because a low target left behind would keep PV out of the
     battery. A stopped charge is never started again.
   - *The user's charge power* is stored with the takeover, so a restart restores it too.
2. **Register route** (`kostal_modbus`). With the optional role `charge_setpoint` (a modbus sensor of
   1034) mapped, the adapter gains `grid_charge`. While charging it writes **only** 1034, every
   `min(heartbeat_s, setpoint_timeout_s / 2)`; the §3.5 limits are not written meanwhile. The end is
   one write of 0 W, then silence for `setpoint_timeout_s` plus a margin. All writes are refused
   (`safety.battery_setpoint_settling`) until then, so no later heartbeat keeps a set-point alive.
   If the 0 W write is lost, the inverter's own timeout ends the charge.
3. **Manual charge.** `ManualCharge(power_w, target_soc_pct, until)`: at most 12 h, kept in
   memory only. It replaces the *plan and price* conditions of B3 and nothing else. The controller
   submits it as the user's intent, so it also runs in assisted mode; in shadow it is refused.
4. **Bounds that always hold:** battery and inverter limit (1076, model), the site import limit
   minus the house load and reserve (unknown limit = no charging), no charging under §14a, in island
   or in a cool-down, the adapter's preconditions, and the read-back.
5. **Phase guard.** Optional `battery.phase_limit_a` with the roles `phase_current_l1..l3`: the
   charge is judged per phase (symmetric three-phase inverter); an unknown current refuses it.
6. **It ends** at the target SoC, at the end time, on cancel, emergency stop, shadow mode, a change
   of the battery by someone else, or a restart (not persisted; the start-up recovery releases the
   battery). A safety trip, stale inputs or a §14a signal stop the charging at once; it goes on when
   the fault clears before the end time. An emergency stop or shadow mode voids the permission in
   the gate at that moment, not at the next tick.
7. **Planned charging is only proposed** on every adapter, whatever the mode, until the user confirms
   `battery.setpoint_measured`: they saw a charge end without SunCore, at the inverter's timeout
   (register route) or at the handed-over target (integration route). Without that proof a stopped
   SunCore could leave a charge running that nobody asked for. The manual charge is not affected.
   SunCore cannot check the statement; it is void once the wizard maps another adapter or entity.
   An adapter without a target entity or timeout has nothing that ends the charge by itself, so it
   should only be confirmed there if the integration really stops on its own.
   Setting it changes the battery's identity, so the battery returns to shadow. The existing
   `fallback_measured` covers register 1288 only, a different timer. (Amended 2026-12-23: before, only
   the register route was held back.)
   With a start switch or mode but no power number, SunCore only assumes the charge power and cannot
   vouch for the import limit; a planned charge stays proposed there even when the end is confirmed.
   A planned charge ends at the plan's target SoC in the gate and in the controller, also on an
   adapter that cannot take the target over.
8. **One writer, no own proxy.** SunCore ships no Modbus proxy. The Home Assistant modbus hub may
   point to one (recommended when several systems read), and SunCore then writes through it; the
   heartbeat must tolerate a late write. A proxy serialises requests, it does not arbitrate:
   exactly one system may write the external battery registers. On the register route the battery
   control of `kostal_modbus_control` or evcc stays off while SunCore is above shadow.
9. **Suggestions.** The wizard proposes the adapter whose template matches the installed entities
   best and the entity for each role, from any integration. The user confirms; nothing is mapped
   silently.

**Not decided here:** MQTT entities for the manual charge, a Home Assistant action (needs the
companion integration, ADR-0021), discharging to the grid, MDC.

## Consequences

- Positive: a user can charge at a chosen power with the integration they already have; the gate
  still judges every write.
- Negative: on the integration route a charge outlives a dead SunCore; it is not ended at the end
  time, only by the handed-over target SoC (if that holds) or a full battery. On the register
  route the inverter's timeout ends it.
- Negative: after a charge the battery idles until the timeout ran out (about a minute). While
  charging, PV above the set-point is not stored.
- Register route: the §3.4 timeout is a precondition the software cannot read: the guide tells the
  user to set it
  to `setpoint_timeout_s` and to measure it.
- Nothing counts as hardware-tested until the maintainer confirms it (`tested_with: []`).

## Recommendation to the maintainer

Accept as is; use the integration route and run the 2 kW test first.

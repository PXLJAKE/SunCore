# PV systems and Modbus

SunCore talks to your inverter through Home Assistant. Every system whose
power sensors exist there can be used, whatever the manufacturer. You need:

- **grid power**: one sensor with a sign, or one for import and one for feed-in
- **PV power**: one or more sensors
- **battery** (optional): one power sensor with a sign, or one for charging and
  one for discharging, and the state of charge

## Systems SunCore recognises

For the integrations below the setup wizard suggests the sensors with the
right sign, also without an Energy dashboard. Nothing is applied without your
choice. The details are in the [compatibility list](compatibility.md).

| System | Integration | Good to know |
| --- | --- | --- |
| Enphase | `enphase_envoy` | grid and battery power need current transformers |
| E3/DC | `e3dc_rscp` | |
| FoxESS | `foxess_modbus` | |
| Fronius | `fronius` | |
| GoodWe | `goodwe` | |
| Huawei | `huawei_solar` | not with a SmartGuard (EMMA) |
| KOSTAL | `kostal_plenticore`, `sunspec`, `sunspec2` | |
| SENEC | `senec` | |
| Sigenergy | `sigen` | |
| SMA | `sma` | |
| SolarEdge | `solaredge_modbus_multi` | with a battery choose the PV sensor yourself |
| SolaX | `solax_modbus` | |
| sonnen | `sonnenbatterie` | |
| Sungrow | `sungrow_modbus` | |
| Tesla | `powerwall`, `teslemetry`, `tesla_fleet` | the last two use the cloud and are slower |
| Victron | `victron_gx` | needs a grid meter |
| Deye, Sunsynk, Sofar and others | `solarman` | check the sign of grid and battery |

Except for KOSTAL these were written from the source of the integration, not
tried on a real system. Compare the values in the summary of the wizard with
your inverter's app. If one is wrong, please report it.

**Any other system:** choose the sensors yourself in the steps Grid, Solar and
Battery.

**Charging and discharging in two sensors** (SMA, for example): choose
"Separate charge and discharge sensors" in the Battery step.

**Cloud integrations** that update every few minutes are too slow for surplus
control. Use a local integration if there is one.

## Controlling the battery

SunCore can also control the battery if the integration offers a suitable
number or switch. The wizard suggests the adapter in the battery step. It is
only used once you accept it, and then runs in shadow mode: SunCore only shows
what it would do.

| System | Holding energy back through | Charging from the grid |
| --- | --- | --- |
| KOSTAL (Plenticore) | switch "Block Discharge" or minimum state of charge | yes, with adjustable power and target |
| GoodWe | no | yes, "Fast charging" (from Home Assistant 2027.1); you set power and target in Home Assistant |
| Huawei | maximum discharge power (needs elevated permissions in the integration) | no |
| Fronius (GEN24) | minimum reserve | no |
| Sigenergy | discharge cut-off (enable the number first, read-only mode off) | no |
| Victron | minimum state of charge of ESS | no |
| Enphase | reserve | no |
| Tesla Powerwall | reserve (`teslemetry`, `tesla_fleet`, `tessie`) | no |
| sonnen | reserve (needs write access of the JSON API) | no |
| FoxESS | minimum state of charge on grid | no |
| SolaX | minimum state of charge in self-use | no |

Apart from KOSTAL, none of these adapters has run on a real system. Leave them
in shadow mode for a few days and use assisted mode after that.

- **Charging by the system itself:** if the reserve is above the state of
  charge, some systems charge from the grid. When holding energy back, SunCore
  sets the current state of charge, rounded up to the step of the number.
- **GoodWe:** do not set "Fast charging power" higher than the maximum charge
  power in SunCore. SunCore checks your grid connection with that value. Because
  it does not know the real power, it never starts a planned charge by itself
  but proposes it to you.
- **Huawei with backup power:** it is not verified whether the discharge hold
  also applies in backup operation. If the grid fails during a hold, the house
  could be without power.
- **Not controllable yet:** Sungrow, SolarEdge, E3/DC, SENEC, SMA and Solarman.
  There is no suitable number, control needs several settings that belong
  together, or frequent writing can wear out the inverter's memory (SolarEdge).
  The readings work all the same.
- **Other systems:** with "Battery with number entities (generic)" you map
  numbers and switches yourself, also from a second integration.

## Modbus: only one connection

Many inverters cope badly with more than one Modbus connection. Typical signs
are gaps in the sensors or values that freeze.

- SunCore does not open a Modbus connection of its own. It reads the sensors
  of Home Assistant, and also writes only through Home Assistant.
- Do not let two integrations, or Home Assistant and another program, connect
  to the inverter at the same time.
- If several programs need the data, put a Modbus proxy in between and point
  all of them to the proxy instead of the inverter. The proxy keeps the only
  connection.
- Sensors from Home Assistant's own `modbus` integration work like all others.
  Give them `device_class: power` and the unit `W`, then they are easy to find.

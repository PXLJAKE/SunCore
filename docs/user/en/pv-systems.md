# PV systems and Modbus

SunCore talks to your inverter through Home Assistant. Every system whose
power sensors exist there can be used, whatever the manufacturer. You need:

- **grid power**: one sensor with a sign, or one for import and one for feed-in
- **PV power**: one or more sensors
- **battery** (optional): one power sensor with a sign, and the state of charge

## Systems SunCore recognises

For the integrations below the setup wizard suggests the sensors with the
right sign, also without an Energy dashboard. Nothing is applied without your
choice. The details are in the [compatibility list](compatibility.md).

| System | Integration | Good to know |
| --- | --- | --- |
| Enphase | `enphase_envoy` | grid and battery power need current transformers |
| E3/DC | `e3dc_rscp` | enable the battery net change sensor (`battery-netchange`), it is disabled by default |
| FoxESS | `foxess_modbus` | |
| Fronius | `fronius` | enable the sensor "Power battery", it is disabled by default |
| GoodWe | `goodwe` | |
| Huawei | `huawei_solar` | not with a SmartGuard (EMMA) |
| KOSTAL | `kostal_plenticore`, `sunspec`, `sunspec2` | |
| SENEC | `senec` | |
| Sigenergy | `sigen` | |
| SMA | `sma` | grid and PV only, see below |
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

**Charging and discharging in two sensors** (SMA, for example): SunCore needs
one signed sensor at the moment. Create a template sensor in Home Assistant
that subtracts discharging from charging.

**Cloud integrations** that update every few minutes are too slow for surplus
control. Use a local integration if there is one.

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

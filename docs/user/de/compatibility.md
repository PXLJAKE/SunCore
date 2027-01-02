<!-- Generiert von scripts/gen_compat.py aus templates/. Nicht von Hand ändern. -->

# Kompatibilitätsliste

Diese Liste wird aus den eingebauten Vorlagen in `templates/` erzeugt. Eine Vorlage beschreibt,
wie SunCore die Entitäten eines Geräts, Tarifs oder einer Prognosequelle findet und welche
Standardwerte es nutzt. Sie heißt **nicht**, dass das Gerät gesteuert wird: Jedes Gerät startet im
Schattenmodus, und eine Vorlage, die nur im Simulator getestet wurde, lief nie an echter Hardware.

- **Getestet mit** nennt die Integrationsversionen, gegen die jemand die Vorlage auf einem
  laufenden Home Assistant geprüft hat. *nicht auf Hardware getestet* heißt: Die Vorlage wurde aus
  dem Quelltext der Integration geschrieben und lief nur im Simulator.
- **Ungeprüft** ist die Zahl der Tatsachen, die die Vorlage als ungeprüft aufführt. Sie stehen in
  der Vorlagendatei.
- **Verschiebbare Programme hinter einer Steckdose:** Lege eine Home-Assistant-Automatisierung an,
  die die Steckdose einschaltet, wenn sie viele Stunden aus war, falls SunCore nicht läuft, während
  das Programm wartet (siehe [Überschussregelung](surplus-control.md), "Verschiebbare Programme").
- **PV-Anlagen (Sensoren)** lesen nur: Damit schlägt der Assistent die Netz-, PV- und
  Batteriesensoren einer Integration mit dem richtigen Vorzeichen vor. Jede andere Integration
  geht auch, dann wählst du die Sensoren selbst (siehe [PV-Anlagen und Modbus](pv-systems.md)).
- Eigene Vorlagen (in `/data/templates`) stehen nicht in dieser Liste. Wie du ein Gerät beiträgst,
  steht unter [Gerätevorlage beitragen](device-templates.md).

## PV-Anlagen (Sensoren)

| Id | Art | Name | Integration / Plattformen | Fähigkeiten | Getestet mit | Ungeprüft |
| --- | --- | --- | --- | --- | --- | --- |
| `e3dc.rscp` | system | E3/DC-Hauskraftwerk (RSCP) | `e3dc_rscp` | – | nicht auf Hardware getestet | 1 |
| `enphase.envoy` | system | Enphase IQ Gateway | `enphase_envoy` | – | nicht auf Hardware getestet | 2 |
| `foxess.modbus` | system | FoxESS-Wechselrichter (Modbus) | `foxess_modbus` | – | nicht auf Hardware getestet | 2 |
| `fronius.solar` | system | Fronius (Solar API) | `fronius` | – | nicht auf Hardware getestet | 1 |
| `goodwe.inverter` | system | GoodWe-Wechselrichter | `goodwe` | – | nicht auf Hardware getestet | 2 |
| `huawei.solar` | system | Huawei SUN2000 / LUNA2000 | `huawei_solar` | – | nicht auf Hardware getestet | 2 |
| `kostal.plenticore_rest` | system | KOSTAL PLENTICORE (REST) | `kostal_plenticore` | – | nicht auf Hardware getestet | 1 |
| `kostal.sunspec` | system | KOSTAL PLENTICORE (Modbus/SunSpec) | `sunspec`, `sunspec2` | – | nicht auf Hardware getestet | 2 |
| `senec.home` | system | SENEC.Home | `senec` | – | nicht auf Hardware getestet | 1 |
| `sigenergy.local` | system | Sigenergy SigenStor (Modbus) | `sigen` | – | nicht auf Hardware getestet | 2 |
| `sma.solar` | system | SMA-Wechselrichter | `sma` | – | nicht auf Hardware getestet | 2 |
| `solaredge.modbus_multi` | system | SolarEdge (Modbus Multi) | `solaredge_modbus_multi` | – | nicht auf Hardware getestet | 3 |
| `solarman.inverter` | system | Wechselrichter mit Solarman-Logger (Deye, Sunsynk, Sofar …) | `solarman` | – | nicht auf Hardware getestet | 2 |
| `solax.modbus` | system | SolaX-Wechselrichter (Modbus) | `solax_modbus` | – | nicht auf Hardware getestet | 3 |
| `sonnen.battery` | system | sonnenBatterie | `sonnenbatterie` | – | nicht auf Hardware getestet | 2 |
| `sungrow.modbus` | system | Sungrow-Hybridwechselrichter (Modbus) | `sungrow_modbus` | – | nicht auf Hardware getestet | 1 |
| `tesla.energy_site` | system | Tesla-Energiestandort (Cloud) | `tesla_fleet`, `teslemetry` | – | nicht auf Hardware getestet | 2 |
| `tesla.powerwall` | system | Tesla Powerwall (lokales Gateway) | `powerwall` | – | nicht auf Hardware getestet | 1 |
| `victron.gx` | system | Victron GX | `victron_gx` | – | nicht auf Hardware getestet | 2 |

## Geräte

| Id | Art | Name | Integration / Plattformen | Fähigkeiten | Getestet mit | Ungeprüft |
| --- | --- | --- | --- | --- | --- | --- |
| `alpha_innotec.luxtronik_dhw` | device | Luxtronik-Wärmepumpe Warmwasser (alpha innotec, Novelan) | `luxtronik2` | `power_measured`, `temperature_setpoint` | nicht auf Hardware getestet | 3 |
| `alpha_innotec.sg_ready` | device | alpha-innotec-Wärmepumpe, Luxtronik (SG-Ready-Kontakte) | beliebig | `power_measured`, `sg_ready` | nicht auf Hardware getestet | 6 |
| `atlantic.overkiz_dhw` | device | Atlantic-/Thermor-Warmwasser-Wärmepumpe (Overkiz) | `overkiz` | `power_measured`, `temperature_setpoint` | nicht auf Hardware getestet | 4 |
| `bosch.sg_ready` | device | Bosch-Compress-Wärmepumpe (SG-Ready-Kontakte) | beliebig | `power_measured`, `sg_ready` | nicht auf Hardware getestet | 4 |
| `evcc.loadpoint` | device | evcc-Ladepunkt (MQTT) | beliebig | `ev_charging` | nicht auf Hardware getestet | 9 |
| `generic.climate` | device | Allgemeines Klimagerät | beliebig | `energy_counter`, `hvac_modes`, `power_measured`, `temperature_setpoint` | nicht auf Hardware getestet | 3 |
| `generic.heat_pump_dhw_number` | device | Warmwasser-Sollwert der Wärmepumpe (Zahlen-Entität) | beliebig | `power_measured`, `temperature_setpoint` | nicht auf Hardware getestet | 3 |
| `generic.heat_pump_dhw_setpoint` | device | Warmwasser-Sollwert der Wärmepumpe (Water-Heater-Entität) | beliebig | `power_measured`, `temperature_setpoint` | nicht auf Hardware getestet | 4 |
| `generic.heat_pump_sg_ready` | device | Wärmepumpe mit SG-Ready-Kontakten (zwei Schalter) | beliebig | `power_measured`, `sg_ready` | nicht auf Hardware getestet | 6 |
| `generic.number_load` | device | Verbraucher mit Number-Entität | beliebig | `power_measured`, `power_setpoint` | nicht auf Hardware getestet | 3 |
| `generic.program_notify` | device | Verschiebbares Programm (Benachrichtigung) | beliebig | `power_measured` | nicht auf Hardware getestet | 2 |
| `generic.program_plug` | device | Verschiebbares Programm (Steckdose) | beliebig | `on_off`, `power_measured` | nicht auf Hardware getestet | 4 |
| `generic.program_remote` | device | Verschiebbares Programm (Fernstart-Schalter) | beliebig | `power_measured`, `remote_start` | nicht auf Hardware getestet | 3 |
| `generic.switch` | device | Schalter oder Zwischenstecker | beliebig | `on_off`, `power_measured` | nicht auf Hardware getestet | 2 |
| `generic.wallbox` | device | Wallbox (allgemeine Entitäten) | beliebig | `ev_charging`, `power_measured` | nicht auf Hardware getestet | 5 |
| `generic.water_heater_relays` | device | Warmwasserspeicher mit 1-3 Relais | beliebig | `power_measured`, `power_setpoint` | nicht auf Hardware getestet | 7 |
| `generic.water_heater_steps` | device | Warmwasserspeicher mit Leistungsstufen (Select-Entität) | beliebig | `power_measured`, `power_setpoint` | nicht auf Hardware getestet | 7 |
| `lg.thinq_climate` | device | LG-ThinQ-Klimagerät | `lg_thinq` | `energy_counter`, `fan_modes`, `hvac_modes`, `power_measured`, `preset_modes`, `temperature_setpoint` | nicht auf Hardware getestet | 7 |
| `lg.thinq_heat_pump_dhw` | device | LG-Wärmepumpe Warmwasser (ThinQ) | `lg_thinq` | `power_measured`, `temperature_setpoint` | nicht auf Hardware getestet | 3 |
| `midea.dhw` | device | Midea-Wärmepumpe Warmwasser | `midea` | `power_measured`, `temperature_setpoint` | nicht auf Hardware getestet | 4 |
| `mitsubishi.melcloud_dhw` | device | Mitsubishi Ecodan Warmwasser (MELCloud) | `melcloud`, `melcloud_home` | `power_measured`, `temperature_setpoint` | nicht auf Hardware getestet | 3 |
| `mitsubishi.sg_ready` | device | Mitsubishi-Ecodan-Wärmepumpe (SG-Ready-Kontakte) | beliebig | `power_measured`, `sg_ready` | nicht auf Hardware getestet | 3 |
| `nibe.sg_ready` | device | NIBE-Wärmepumpe (SG-Ready-Kontakte) | beliebig | `power_measured`, `sg_ready` | nicht auf Hardware getestet | 3 |
| `qube.dhw` | device | Qube-Wärmepumpe Warmwasser | `hr_energy_qube` | `power_measured`, `temperature_setpoint` | nicht auf Hardware getestet | 2 |
| `samsung.ehs_dhw` | device | Samsung-EHS-Wärmepumpe Warmwasser (SmartThings) | `smartthings` | `power_measured`, `temperature_setpoint` | nicht auf Hardware getestet | 3 |
| `stiebel_eltron.isg_dhw` | device | Stiebel-Eltron-Wärmepumpe Warmwasser (ISG) | `stiebel_eltron_isg` | `power_measured`, `temperature_setpoint` | nicht auf Hardware getestet | 4 |
| `stiebel_eltron.sg_ready` | device | Stiebel-Eltron-Wärmepumpe (SG-Ready-Kontakte) | beliebig | `power_measured`, `sg_ready` | nicht auf Hardware getestet | 3 |
| `vaillant.mypyllant_dhw` | device | Vaillant-Wärmepumpe Warmwasser (myVAILLANT) | `mypyllant` | `power_measured`, `temperature_setpoint` | nicht auf Hardware getestet | 4 |
| `vaillant.sg_ready` | device | Vaillant-Wärmepumpe (SG-Ready-Kontakte) | beliebig | `power_measured`, `sg_ready` | nicht auf Hardware getestet | 3 |
| `viessmann.vicare_dhw` | device | Viessmann-Wärmepumpe Warmwasser (ViCare) | `vicare` | `power_measured`, `temperature_setpoint` | nicht auf Hardware getestet | 3 |
| `wolf.dhw_setpoint` | device | Wolf-Wärmepumpe Warmwasser (ism7mqtt oder HeatWrite) | `heatwrite`, `mqtt` | `power_measured`, `temperature_setpoint` | nicht auf Hardware getestet | 5 |
| `wolf.sg_ready` | device | Wolf-Wärmepumpe (SG-Ready-Kontakte) | beliebig | `power_measured`, `sg_ready` | nicht auf Hardware getestet | 4 |

## Batterien

| Id | Art | Name | Integration / Plattformen | Fähigkeiten | Getestet mit | Ungeprüft |
| --- | --- | --- | --- | --- | --- | --- |
| `enphase.battery` | battery | Enphase-Akku (Reserve) | `enphase_envoy` | `min_soc_limit` | nicht auf Hardware getestet | 3 |
| `foxess.battery` | battery | FoxESS-Akku (Mindest-Ladestand) | `foxess_modbus` | `min_soc_limit` | nicht auf Hardware getestet | 3 |
| `fronius.solar_battery` | battery | Fronius-Akku (Reserve) | `fronius` | `min_soc_limit` | nicht auf Hardware getestet | 3 |
| `generic.battery` | battery | Akku mit Zahlen-Entitäten (generisch) | beliebig | `charge_limit`, `discharge_limit`, `grid_charge`, `max_soc_limit`, `min_soc_limit` | nicht auf Hardware getestet | 3 |
| `goodwe.fast_charging` | battery | GoodWe-Schnellladen | `goodwe` | `grid_charge` | nicht auf Hardware getestet | 4 |
| `huawei.solar_battery` | battery | Huawei-Akku (Entladeleistung) | `huawei_solar` | `discharge_limit` | nicht auf Hardware getestet | 4 |
| `kostal.plenticore` | battery | KOSTAL PLENTICORE (Home-Assistant-Integration, Mindest-Ladestand) | `kostal_plenticore` | `min_soc_limit` | nicht auf Hardware getestet | 4 |
| `kostal.plenticore_battery_control` | battery | KOSTAL PLENTICORE über „Kostal Plenticore Battery Control“ | `kostal_modbus_control` | `discharge_limit`, `grid_charge`, `max_soc_limit`, `power_measured` | nicht auf Hardware getestet | 4 |
| `kostal.plenticore_g3_modbus` | battery | KOSTAL PLENTICORE G3 Akku-Grenzen über Modbus (§3.5) | `modbus` | `charge_limit`, `discharge_limit`, `grid_charge`, `hardware_fallback` | nicht auf Hardware getestet | 6 |
| `sigenergy.battery` | battery | Sigenergy-Akku (Mindest-Ladestand) | `sigen` | `min_soc_limit` | nicht auf Hardware getestet | 4 |
| `solax.battery` | battery | SolaX-Akku (Mindest-Ladestand) | `solax_modbus` | `min_soc_limit` | nicht auf Hardware getestet | 4 |
| `sonnen.reserve` | battery | sonnenBatterie (Reserve) | `sonnenbatterie` | `min_soc_limit` | nicht auf Hardware getestet | 2 |
| `tesla.backup_reserve` | battery | Tesla Powerwall (Reserve) | `tesla_fleet`, `teslemetry`, `tessie` | `min_soc_limit` | nicht auf Hardware getestet | 4 |
| `victron.ess` | battery | Victron ESS (Mindest-Ladestand) | `victron_gx` | `min_soc_limit` | nicht auf Hardware getestet | 3 |

## Wechselrichter-Grenzen

| Id | Art | Name | Integration / Plattformen | Fähigkeiten | Getestet mit | Ungeprüft |
| --- | --- | --- | --- | --- | --- | --- |
| `generic.inverter_limit` | inverter | Wechselrichter-Limit über eine Number-Entität (generisch) | beliebig | `ac_limit`, `export_limit` | nicht auf Hardware getestet | 3 |
| `kostal.plenticore_g3_modbus_limit` | inverter | KOSTAL PLENTICORE G3 Wirkleistungsvorgabe über Modbus (Register 533) | `modbus` | `ac_limit` | nicht auf Hardware getestet | 4 |
| `kostal.plenticore_power_limit` | inverter | KOSTAL PLENTICORE Wirkleistungsbegrenzung (Home-Assistant-Integration) | `kostal_plenticore` | `export_limit` | nicht auf Hardware getestet | 4 |

## Tarife

| Id | Art | Name | Integration / Plattformen | Fähigkeiten | Getestet mit | Ungeprüft |
| --- | --- | --- | --- | --- | --- | --- |
| `entsoe.price` | tariff | ENTSO-E Day-Ahead-Preis (kWh) | `entsoe` | `price_curve`, `price_now` | nicht auf Hardware getestet | 4 |
| `entsoe.price_mwh` | tariff | ENTSO-E Day-Ahead-Preis (MWh-Skala) | `entsoe` | `price_curve`, `price_now` | nicht auf Hardware getestet | 4 |
| `epex_predictor.price` | tariff | EPEX Predictor: Börsenpreis | `epexpredictor` | `price_curve`, `price_now` | nicht auf Hardware getestet | 2 |
| `epex_spot.market_price` | tariff | EPEX-Spot-Marktpreis | `epex_spot` | `price_curve`, `price_now` | nicht auf Hardware getestet | 4 |
| `epex_spot.total_price` | tariff | EPEX-Spot-Gesamtpreis | `epex_spot` | `price_curve`, `price_now` | nicht auf Hardware getestet | 4 |
| `generic.price_list` | tariff | Allgemeine Preisliste (Sensor-Attribut) | beliebig | `price_curve`, `price_now` | nicht auf Hardware getestet | 3 |
| `nordpool.price` | tariff | Nord-Pool-Day-Ahead-Preis | `nordpool` | `price_curve`, `price_now` | nicht auf Hardware getestet | 6 |
| `octopus_energy.rates` | tariff | Octopus-Energy-Tarife | `octopus_energy` | `price_curve`, `price_now` | nicht auf Hardware getestet | 4 |
| `tibber.price` | tariff | Tibber dynamischer Preis | `tibber` | `price_curve`, `price_now` | nicht auf Hardware getestet | 6 |

## PV-Prognosen

| Id | Art | Name | Integration / Plattformen | Fähigkeiten | Getestet mit | Ungeprüft |
| --- | --- | --- | --- | --- | --- | --- |
| `energy_dashboard.pv` | forecast | PV-Prognose aus dem Energie-Dashboard (jede dort verknüpfte Integration) | beliebig | `pv_curve` | nicht auf Hardware getestet | 3 |
| `forecast_solar.pv` | forecast | Forecast.Solar-PV-Prognose (Energie-Dashboard) | beliebig | `pv_curve` | nicht auf Hardware getestet | 8 |
| `generic.pv_forecast` | forecast | Allgemeine PV-Prognose (Attribut eines Template-Sensors) | `template` | `pv_curve` | nicht auf Hardware getestet | 1 |
| `helios_forecast.pv` | forecast | Helios-Forecast-PV-Prognose (lernt von deiner Anlage) | `helios_forecast` | `pv_curve`, `pv_quantiles` | helios_forecast 2026.9.6 | 5 |
| `open_meteo_solar_forecast.pv` | forecast | Open-Meteo Solar Forecast | `open_meteo_solar_forecast` | `pv_curve` | nicht auf Hardware getestet | 5 |
| `solcast.pv` | forecast | Solcast-PV-Prognose | `solcast_solar` | `pv_curve`, `pv_quantiles` | nicht auf Hardware getestet | 4 |

## Regionen

| Id | Art | Name | Integration / Plattformen | Fähigkeiten | Getestet mit | Ungeprüft |
| --- | --- | --- | --- | --- | --- | --- |
| `de` | region | Deutschland | – | `negative_price_rule` | – | 2 |
| `generic` | region | Anderes Land (neutrales Profil) | – | – | – | 1 |

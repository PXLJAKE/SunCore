# PV-Anlagen und Modbus

SunCore spricht über Home Assistant mit deinem Wechselrichter. Jede Anlage,
deren Leistungssensoren dort vorhanden sind, lässt sich nutzen, egal von
welchem Hersteller. Du brauchst:

- **Netzleistung**: einen Sensor mit Vorzeichen oder je einen für Bezug und Einspeisung
- **PV-Leistung**: einen oder mehrere Sensoren
- **Batterie** (optional): einen Leistungssensor mit Vorzeichen und den Ladestand

## Anlagen, die SunCore erkennt

Für die folgenden Integrationen schlägt der Assistent die Sensoren mit dem
richtigen Vorzeichen vor, auch ohne Energie-Dashboard. Ohne deine Auswahl wird
nichts übernommen. Einzelheiten stehen in der
[Kompatibilitätsliste](compatibility.md).

| Anlage | Integration | Gut zu wissen |
| --- | --- | --- |
| Enphase | `enphase_envoy` | Netz- und Batterieleistung brauchen Stromwandler |
| E3/DC | `e3dc_rscp` | den Sensor für die Netto-Batterieleistung (`battery-netchange`) aktivieren, er ist ab Werk deaktiviert |
| FoxESS | `foxess_modbus` | |
| Fronius | `fronius` | den Sensor "Power battery" aktivieren, er ist ab Werk deaktiviert |
| GoodWe | `goodwe` | |
| Huawei | `huawei_solar` | nicht mit SmartGuard (EMMA) |
| KOSTAL | `kostal_plenticore`, `sunspec`, `sunspec2` | |
| SENEC | `senec` | |
| Sigenergy | `sigen` | |
| SMA | `sma` | nur Netz und PV, siehe unten |
| SolarEdge | `solaredge_modbus_multi` | mit Batterie den PV-Sensor selbst wählen |
| SolaX | `solax_modbus` | |
| sonnen | `sonnenbatterie` | |
| Sungrow | `sungrow_modbus` | |
| Tesla | `powerwall`, `teslemetry`, `tesla_fleet` | die letzten beiden laufen über die Cloud und sind langsamer |
| Victron | `victron_gx` | braucht einen Netzzähler |
| Deye, Sunsynk, Sofar und andere | `solarman` | Vorzeichen von Netz und Batterie prüfen |

Außer bei KOSTAL stammen die Angaben aus dem Quelltext der Integration und
wurden nicht an einer echten Anlage geprüft. Vergleiche die Werte in der
Zusammenfassung des Assistenten mit der App deines Wechselrichters. Stimmt
etwas nicht, melde es bitte.

**Jede andere Anlage:** Wähle die Sensoren in den Schritten Netz, PV und
Batterie selbst aus.

**Laden und Entladen in zwei Sensoren** (zum Beispiel SMA): SunCore braucht
derzeit einen Sensor mit Vorzeichen. Lege in Home Assistant einen
Template-Sensor an, der das Entladen vom Laden abzieht.

**Cloud-Integrationen**, die nur alle paar Minuten aktualisieren, sind für die
Überschussregelung zu langsam. Nimm eine lokale Integration, wenn es eine gibt.

## Modbus: nur eine Verbindung

Viele Wechselrichter kommen mit mehr als einer Modbus-Verbindung schlecht
zurecht. Typische Anzeichen sind Lücken in den Sensoren oder Werte, die
stehen bleiben.

- SunCore öffnet keine eigene Modbus-Verbindung. Es liest die Sensoren von
  Home Assistant und schreibt auch nur über Home Assistant.
- Lass nicht zwei Integrationen oder Home Assistant und ein anderes Programm
  gleichzeitig auf den Wechselrichter zugreifen.
- Brauchen mehrere Programme die Daten, setze einen Modbus-Proxy dazwischen
  und trage bei allen den Proxy statt des Wechselrichters ein. Der Proxy hält
  dann die einzige Verbindung.
- Sensoren aus der `modbus`-Integration von Home Assistant funktionieren wie
  alle anderen. Gib ihnen `device_class: power` und die Einheit `W`, dann sind
  sie leicht zu finden.

# PV-Anlagen und Modbus

SunCore spricht über Home Assistant mit deinem Wechselrichter. Jede Anlage,
deren Leistungssensoren dort vorhanden sind, lässt sich nutzen, egal von
welchem Hersteller. Du brauchst:

- **Netzleistung**: einen Sensor mit Vorzeichen oder je einen für Bezug und Einspeisung
- **PV-Leistung**: einen oder mehrere Sensoren
- **Batterie** (optional): einen Leistungssensor mit Vorzeichen oder je einen
  für Laden und Entladen, dazu den Ladestand

## Anlagen, die SunCore erkennt

Für die folgenden Integrationen schlägt der Assistent die Sensoren mit dem
richtigen Vorzeichen vor, auch ohne Energie-Dashboard. Ohne deine Auswahl wird
nichts übernommen. Einzelheiten stehen in der
[Kompatibilitätsliste](compatibility.md).

| Anlage | Integration | Gut zu wissen |
| --- | --- | --- |
| Enphase | `enphase_envoy` | Netz- und Batterieleistung brauchen Stromwandler |
| E3/DC | `e3dc_rscp` | |
| FoxESS | `foxess_modbus` | |
| Fronius | `fronius` | |
| GoodWe | `goodwe` | |
| Huawei | `huawei_solar` | nicht mit SmartGuard (EMMA) |
| KOSTAL | `kostal_plenticore`, `sunspec`, `sunspec2` | |
| SENEC | `senec` | |
| Sigenergy | `sigen` | |
| SMA | `sma` | |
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

**Laden und Entladen in zwei Sensoren** (zum Beispiel SMA): Wähle im Schritt
Batterie "Getrennte Sensoren für Laden und Entladen".

**Cloud-Integrationen**, die nur alle paar Minuten aktualisieren, sind für die
Überschussregelung zu langsam. Nimm eine lokale Integration, wenn es eine gibt.

## Batterie steuern

SunCore kann die Batterie auch steuern, wenn die Integration passende Zahlen
oder Schalter hat. Der Assistent schlägt den Adapter im Schritt Batterie vor.
Übernommen wird er erst, wenn du zustimmst, und danach läuft er im
Schattenmodus: SunCore zeigt nur, was es tun würde.

| Anlage | Energie zurückhalten über | Aus dem Netz laden |
| --- | --- | --- |
| KOSTAL (Plenticore) | Schalter "Block Discharge" oder Mindest-Ladestand | ja, mit einstellbarer Leistung und Ladeziel |
| GoodWe | nein | ja, "Fast charging" (ab Home Assistant 2027.1); Leistung und Ziel stellst du in Home Assistant ein |
| Huawei | maximale Entladeleistung (braucht erhöhte Rechte in der Integration) | nein |
| Fronius (GEN24) | Mindestreserve | nein |
| Sigenergy | Entladeschluss (Zahl zuerst aktivieren, Nur-Lese-Modus aus) | nein |
| Victron | Mindest-Ladestand von ESS | nein |
| Enphase | Reserve | nein |
| Tesla Powerwall | Reserve (`teslemetry`, `tesla_fleet`, `tessie`) | nein |
| sonnen | Reserve (Schreibzugriff der JSON-API nötig) | nein |
| FoxESS | Mindest-Ladestand am Netz | nein |
| SolaX | Mindest-Ladestand im Eigenverbrauch | nein |

Außer KOSTAL wurde keiner dieser Adapter an einer echten Anlage betrieben.
Lass sie erst einige Tage im Schattenmodus und nutze danach den assistierten
Modus.

- **Laden durch die Anlage selbst:** Liegt die Reserve über dem Ladestand,
  laden manche Anlagen aus dem Netz nach. SunCore setzt beim Zurückhalten den
  aktuellen Ladestand, auf die Schrittweite der Zahl aufgerundet.
- **GoodWe:** Stelle "Fast charging power" nicht höher ein als die maximale
  Ladeleistung in SunCore. Mit diesem Wert prüft SunCore deinen Netzanschluss.
  Weil SunCore die echte Leistung nicht kennt, startet es geplante Ladungen nie
  von allein, sondern schlägt sie dir vor.
- **Huawei mit Notstrom:** Ob die Sperre der Entladung auch im Notstrombetrieb
  gilt, ist nicht geprüft. Fällt das Netz während einer Sperre aus, könnte das
  Haus ohne Strom sein.
- **Noch nicht steuerbar:** Sungrow, SolarEdge, E3/DC, SENEC, SMA und
  Solarman. Dort gibt es keine passende Zahl, die Steuerung braucht mehrere
  zusammenhängende Einstellungen, oder häufiges Schreiben kann den Speicher
  des Wechselrichters abnutzen (SolarEdge). Die Messwerte funktionieren
  trotzdem.
- **Andere Anlagen:** Mit "Akku mit Zahlen-Entitäten (generisch)" ordnest du
  Zahlen und Schalter selbst zu, auch aus einer zweiten Integration.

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

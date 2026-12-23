# Schnellstart

SunCore ist **Pre-Alpha** (Phase 4). Diese Version hilft dir mit einem
Einrichtungs-Assistenten, deine Anlage zu beschreiben, zeigt deinen
Energiefluss live an, steuert Geräte aus deinem Solarüberschuss und plant mit
Prognosen, Preisen und deinem Akku die nächsten 48 Stunden. Sie startet im
**Schattenmodus**: Es wird nichts geschaltet und keine Grenze und kein
Sollwert geschrieben, bis du selbst ein Gerät oder den Akku auf Automatik (oder
assistiert) stellst, siehe [Überschusssteuerung](surplus-control.md) und
[Planung und Akkusteuerung](planning-and-battery.md). Die vollständige
App-Beschreibung (englisch) steht in [`addon/suncore/DOCS.md`](https://github.com/pxljake/suncore/blob/main/addon/suncore/DOCS.md).

## 1. Installieren

1. Öffne in Home Assistant **Einstellungen → Apps → App-Store**.
2. Menü (drei Punkte) → **Repositories** → füge
   `https://github.com/pxljake/suncore` hinzu.
3. Installiere **SunCore (beta)**, solange es kein stabiles Release gibt,
   starte die App und aktiviere **In der Seitenleiste anzeigen**.

Die Menünamen unterscheiden sich je nach Home-Assistant-Version; ältere
Versionen zeigen **Add-ons** und **Add-on-Store** statt **Apps** und
**App-Store**.

Du willst dich erst umsehen? Schalte auf dem Reiter **Konfiguration** der
App die Option `demo_mode` ein und starte neu. Ein simuliertes, fertig
eingerichtetes Haus speist das Panel; von deiner Installation wird nichts
gelesen.

## 2. Panel öffnen: der Assistent startet

Öffne **SunCore** in der Seitenleiste (nur für Administratoren). Beim
ersten Start öffnet sich der Einrichtungs-Assistent von selbst. Er hat zehn
Schritte, zeigt deinen Fortschritt, speichert jeden Schritt und lässt sich
jederzeit mit **Einrichtung verlassen** beenden; du machst dort weiter, wo
du aufgehört hast (**Einrichtung fortsetzen** in den Einstellungen). Hast du
die Phase-1-Version genutzt, landest du einmalig im Assistenten, mit deinen
alten Sensoren schon eingetragen.

Während der Einrichtung wird nichts geschaltet (und danach auch nicht, bis du es erlaubst).
Zu jedem gewählten Sensor
siehst du den aktuellen Wert und kannst ihn sofort prüfen.
Vorzeichenkonvention überall: **Netz positiv = Bezug**, **Batterie positiv
= Laden**, Solar positiv = Erzeugung.

## 3. Die zehn Schritte

### Region und Sprache

Wähle das **Regionsprofil** (es legt Währung, Zeitzone und Regeln wie die
Einspeisevergütung fest) und die **Sprache**. Nimm das neutrale Profil,
falls dein Land nicht aufgeführt ist.

![Schritt Region und Sprache](../assets/screenshots/wizard-region-tablet-light-de.png)

### Energie-Dashboard

Hast du das Energie-Dashboard von Home Assistant eingerichtet, liest
SunCore es und schlägt Sensoren für Netz, PV und Batterie vor. Hake die
gewünschten Vorschläge an und wähle **N Vorschläge übernehmen und weiter** (N ist die Zahl der
angehakten; bei einem heißt es "Vorschlag").
Ohne deine Auswahl wird nichts übernommen, und du kannst alles in den
nächsten Schritten ändern. Oft enthält das Dashboard nur Energiezähler
(kWh) und keine Leistungssensoren; dann sagt SunCore das, und du wählst den
Leistungssensor selbst. Kennt SunCore deine PV-Integration, schlägt es die
fehlenden Sensoren von dort vor, auch ohne Dashboard (siehe
[PV-Anlagen und Modbus](pv-systems.md)). Kein Vorschlag? Überspring den Schritt.

![Schritt Energie-Dashboard](../assets/screenshots/wizard-energy-tablet-light-de.png)

### Netzanschluss

Wähle **Ein Sensor mit Vorzeichen** oder **Getrennte Bezugs- und
Einspeise-Sensoren**. Optional: ein Sensor für den Hausverbrauch (sonst
wird er aus Netz, PV und Batterie berechnet), Grenzen für Bezug und
Einspeisung und das Signal des Netzbetreibers nach § 14a EnWG
(Deutschland). Hier kannst du auch Spitzenkappung, Nulleinspeisung, „0 W bei negativen
Einspeisepreisen“ und eine Ersatzstrom-Entität (Inselbetrieb) einschalten. Alles ist optional und
steht in den [Netzgrenzen](grid-limits.md).

Der Bereich **Vorzeichen prüfen** fragt zum Beispiel, ob der Netzanschluss gerade
Bezug oder Einspeisung zeigt, und ob das stimmt. Antworte **Ja, stimmt**
oder **Nein, Vorzeichen umkehren**. Fließt gerade fast nichts, prüfe später
noch einmal, wenn deutlich etwas fließt.

![Schritt Netzanschluss](../assets/screenshots/wizard-grid-tablet-light-de.png)

### Photovoltaik

Füge jede PV-Anlage mit ihrem **Leistungssensor**, der installierten
Leistung in kWp sowie Neigung und Ausrichtung hinzu (Azimut: 0 = Nord,
180 = Süd). Unter **Prognosequellen** wählst du eine oder **mehrere**
Solarprognosen (Solcast, Forecast.Solar, Open-Meteo Solar Forecast oder eine
generische Vorlage); SunCore bietet die an, die es in Home Assistant findet,
und mischt sie danach, wie gut jede lag (das **Gewicht in der Mischung** ist
automatisch, solange du keinen festen Anteil setzt). Bei Forecast.Solar mit
mehreren verknüpften Einträgen wählst du den **Forecast.Solar-Eintrag** dieser
Anlage. Optional ergänzt du unter **Eingaben der Lastprognose** einen
**Arbeitstag-Sensor** und eine **Wetter-Entität**: Sie verbessern die Prognose
der Hauslast. Ganz ohne Prognosequelle geht es auch; der Plan rechnet dann
ohne Solarstrom. Siehe [Prognosen](planning-and-battery.md#2-prognosen).

![Schritt Photovoltaik](../assets/screenshots/wizard-pv-tablet-light-de.png)

### Batterie

Wähle den Sensor für die Batterieleistung (positiv = Laden) und den für den
Ladestand, oder **Keine Batterie**. Meldet deine Anlage Laden und Entladen
getrennt, wähle **Getrennte Sensoren für Laden und Entladen**. Kapazität, Mindest- und maximaler
Ladestand und die Leistungsgrenzen sind zum Beobachten optional, der Planer
braucht sie aber. Unter **Steuerung** wählst du einen **Akku-Adapter**: Die
Vorgabe **Nur beobachten (SunCore schreibt nie)** überlässt den Akku dir; ein
Adapter (generische Home-Assistant-Entitäten, Kostal Plenticore über die
Home-Assistant-Integration oder über Modbus) lässt SunCore später Grenzen
setzen, und der Akku startet trotzdem im Schattenmodus. Danach füllst du das
**Akkumodell für den Planer** (Kapazität, Leistungsgrenzen, Reserve,
BMS-Driftreserve) und wählst die **Strategie** (Eigenverbrauch, Akku möglichst
voll halten oder Zielladestand zu einer Uhrzeit erreichen), die
**Risikostufe** (vorsichtig ist die Vorgabe, die Ziele werden dann in etwa 9
von 10 Fällen erreicht), einen optionalen **Mindest-Morgenpuffer** und **Bis
in den nächsten Tag überbrücken**. Alles ist in
[Planung und Akkusteuerung](planning-and-battery.md#4-ziele-und-strategien)
erklärt, die Adapter in [Adapter](planning-and-battery.md#7-adapter).

![Schritt Batterie](../assets/screenshots/wizard-battery-tablet-light-de.png)

### Tarif

Gib den **Bezugspreis** (**Fester Preis**, **Fester Zeittarif (HT/NT)** oder
**Dynamischer Preis**) und die **Einspeisevergütung** ein (fest, gestaffelt nach
Anlagengröße oder keine). Ein dynamischer Preis braucht einen Preissensor oder
eine Tarif-Vorlage (Tibber, Nord Pool, ENTSO-E, EPEX Spot, Octopus Energy oder
eine generische Preisliste). Liefert die Quelle nur den reinen Börsenpreis,
wähle unter **Was der Preis enthält** die Option **Nur Börsenpreis** und trage
deine **Preisformel** ein (Netzentgelt, Abgaben, Aufschlag, MwSt); ohne sie kann
der Planer nicht nach Preisen optimieren. Der Planer nutzt diese Preise; siehe
[Tarife](planning-and-battery.md#3-tarife).

![Schritt Tarif](../assets/screenshots/wizard-tariff-tablet-light-de.png)

### Verbraucher

Füge die Geräte hinzu, die SunCore später steuern darf. Durchsuche die
Galerie, wähle eine Vorlage (zum Beispiel ein LG-ThinQ-Klimagerät, einen
Schalter oder eine einstellbare Last), ordne ihre Entitäten zu, prüfe
Leistungsmodell und Schutzzeiten und speichere. Der Assistent sortiert
deine Entitäten und sagt dir, warum ein Kandidat passt. Neue Geräte starten
immer im Schattenmodus.

Eine Klimagerät-Vorlage hat einen optionalen **Leistungssensor**. Nutze ihn,
wenn ein anderes Gerät die Leistung misst, zum Beispiel ein Zwischenstecker
oder die HACS-Integration `smartthinq_sensors` (Sensor „Energy current“):
SunCore wählt dann das Leistungsmodell **Gemessen** vor. Solche Sensoren
aktualisieren oft nur alle paar Minuten (bei `smartthinq_sensors` alle
5 Minuten), der Wert ist also träge. Läuft dasselbe Klimagerät über zwei
Integrationen (zum Beispiel `lg_thinq` und `smartthinq_sensors`), steuere es
nur über **eine** davon: Der Editor zeigt einen Hinweis, wenn du eine zweite
Entität eines bereits eingerichteten Geräts wählst, und die Systemprüfung am
Ende warnt davor. Beide vergleichen die Gerätenamen in Home Assistant und
reagieren nur auf zwei *verschiedene* Integrationen mit gleichem Gerätenamen;
hast du eines der Geräte in Home Assistant umbenannt (eigener Name), bleiben
Hinweis und Warnung stumm.

![Hinweis im Geräte-Editor](../assets/screenshots/device-duplicate-hint-tablet-light-de.png)

![Warnung der Systemprüfung](../assets/screenshots/wizard-summary-duplicate-tablet-light-de.png)

![Schritt Verbraucher](../assets/screenshots/wizard-devices-tablet-light-de.png)

Die Galerie hat auch eine Wallbox ([E-Auto laden](ev-charging.md)), einen evcc-Ladepunkt, eine
Wärmepumpe ([Wärmepumpe](heat-pump.md)) und verschiebbare Programme
([Programme](programs.md)). Geräte dieser Arten laufen höchstens assistiert, bis du das
Kontrollkästchen setzt, mit dem du bestätigst, dass du ihr Verhalten geprüft hast.

Fehlt dein Gerät? Siehe
[Gerätevorlage beitragen](device-templates.md) und die generierte
[Kompatibilitätsliste](compatibility.md) (englisch).

### Prioritäten und Ziele

Ziehe die Geräte am Griff oder nutze die Pfeil-Schaltflächen oder die Pfeiltasten, um festzulegen, wer
den Überschuss zuerst bekommt. Position 1 wird zuerst bedient. Ziele
entscheiden, ob die Ladeleistung der Batterie für Geräte als Überschuss zählt
(Ziel-Ladestand der Batterie zu einer Uhrzeit, Klimagerät vor Einspeisung);
siehe [Batterie und Ziele](surplus-control.md#batterie-und-ziele). Unter **Laden
aus dem Netz** kannst du erlauben, den Akku aus dem Netz zu laden, nur unter
einer Preisgrenze und in einem Wochenplan (standardmäßig aus; siehe
[Netzladen](planning-and-battery.md#netzladen)). Das Expertenfeld
**Autarkie-Gewicht je kWh** ist ein kleiner Gleichstand-Entscheider für den
Planer ([erklärt hier](planning-and-battery.md#das-autarkie-gewicht)).

![Schritt Prioritäten und Ziele](../assets/screenshots/wizard-priorities-tablet-light-de.png)

### Betriebsmodus

Wähle den **Gesamtmodus**: **Schattenmodus** (Standard: SunCore rechnet und
protokolliert, schaltet nichts), **Assistierter Modus** (es schlägt vor, du
bestätigst) oder **Automatikmodus** (es handelt selbstständig). Dieser Schritt
setzt nur den Gesamtmodus. Jedes Gerät hat einen eigenen Modus, den du in der
Ansicht **Jetzt** änderst, und ein Gerät handelt nur im niedrigeren von beiden,
Automatik braucht also beides. Lass es vorerst auf Schatten.

![Schritt Betriebsmodus](../assets/screenshots/wizard-mode-tablet-light-de.png)

### Zusammenfassung und Check

Der **Systemcheck** prüft Einheiten, Vorzeichen, die Leistungsbilanz und ob
die Sensoren aktuelle Werte liefern. Behebe alles, was mit einem Kreuz
markiert ist (Schritt über die Liste öffnen), wähle **Erneut prüfen** und
dann **Einrichtung abschließen**. Warnungen blockieren nicht. Eine Warnung,
dass der Tarif reine Börsenpreise ohne Preisformel liefert, heißt: Der Plan
kann nicht nach Preisen optimieren, ergänze die Formel im Schritt **Tarif**.
Die Zusammenfassung zeigt außerdem den **Ersten Plan**: erwartete
Solarenergie, Verbrauch, Bezug und Einspeisung der nächsten Stunden sowie
tiefsten, höchsten und letzten Ladestand des Akkus. **Vorschau aktualisieren**
berechnet ihn neu.

![Schritt Zusammenfassung und Check](../assets/screenshots/wizard-summary-tablet-light-de.png)

Das Panel folgt auch dem dunklen Design deines Geräts:

![Zusammenfassung auf einem Tablet, dunkles Design](../assets/screenshots/wizard-summary-tablet-dark-de.png)

## 4. Was Schattenmodus bedeutet

SunCore berechnet, was es tun würde, und protokolliert es als **Hätte
geschaltet**, schaltet aber nichts und schreibt keinen Sollwert. Der
Schattenmodus ist der Standard für das ganze System und für jedes neue Gerät.
Ein Gerät wird nur gesteuert, wenn **sowohl** der Gesamtmodus **als auch** der
eigene Modus des Geräts auf Automatik (oder assistiert, wo du jede Aktion
bestätigst) stehen. Lass SunCore einen Tag oder länger im Schattenmodus laufen,
lies das Protokoll und stelle erst dann ein einzelnes Gerät um: Die
Schritt-für-Schritt-Anleitung ist
[Dein erstes Gerät auf Automatik](surplus-control.md#8-dein-erstes-gerät-auf-automatik).

## 5. Die Ansicht Jetzt

Nach **Einrichtung abschließen** zeigt die Ansicht **Jetzt** Solar, Netz,
Batterie und Haus mit animierten Flüssen, die Karte **Überschuss**, eine
**Akku**-Karte (Ladestand, Leistung, geltende Grenzen, Modus-Umschalter des Akkus
und **Warum?**), die **Nächsten geplanten Aktionen** und eine Karte je Gerät mit
Zustand, geschätzter Leistung, Modus-Umschalter und **Warum?**. Die rote
Schaltfläche **Not-Aus** in der Kopfzeile gibt alle Geräte und den Akku sofort
zurück. Die Seite **Plan** zeigt den 24- oder 48-Stunden-Plan mit den Prognosen
und ihrer Genauigkeit.

![Ansicht Jetzt auf einem Tablet, helles Design](../assets/screenshots/now-tablet-light-de.png)

![Akku-Karte und nächste geplante Aktionen](../assets/screenshots/now-battery-tablet-light-de.png)

Das **Entscheidungsprotokoll** (Ansicht **Entscheidungen**) listet jede
Entscheidung mit ihren Gründen. Wie das alles funktioniert, was passiert, wenn
du ein Gerät selbst änderst, und was SunCore bei Fehlern tut, steht in der
[Überschusssteuerung](surplus-control.md); Plan, Prognosen und Akku stehen in
[Planung und Akkusteuerung](planning-and-battery.md), mit einem Ablauf, um deinen
ersten Akku in den assistierten Modus zu nehmen.

Sobald Daten gesammelt sind, zeigt der **Verlauf**, was das Haus getan und gespart hat:
[Verlauf und Analyse](history-and-analysis.md). Das **Entscheidungsprotokoll** hat je Zeile ein
**Warum?**: [Entscheidungen und "Warum?"](decision-log.md). Später kannst du den
[Expertenmodus](expert-mode.md) und [Was-wäre-wenn und Backtest](what-if-and-backtesting.md)
ausprobieren.

## 6. Später ändern

Öffne **Einstellungen**. Sie haben fünf Seiten: **Deine Anlage** (Region, Netz,
PV, Akku und Tarif), **Geräte**, **Ziele und Betriebsart**, **Home Assistant**
(Entitäten über MQTT und Benachrichtigungen) und **Erweitert** (Expertenmodus,
frühere Versionen, Sicherung, Diagnose, Info). Jeder Bereich zeigt eine
Kurzfassung und die Schaltfläche **Bearbeiten**, die den passenden Schritt des
Assistenten öffnet.

![Einstellungen als Übersicht](../assets/screenshots/settings-tablet-light-de.png)

- **Einrichtung erneut durchlaufen** (auf **Deine Anlage**) startet den
  Assistenten mit deinen aktuellen Werten neu.
- **Frühere Versionen** (auf **Erweitert**): Jedes Speichern behält die vorige Version. Mit
  **Versionen anzeigen** und **Wiederherstellen** machst du eine Änderung
  rückgängig.
- **Sicherung** (auf **Erweitert**): **Konfiguration exportieren** speichert alles als Datei,
  **Konfiguration importieren** lädt eine. Nutze das vor Experimenten und
  beim Umzug auf eine neue Installation.
- Ungespeicherte Änderungen sind geschützt: Beim Verlassen einer Seite wird
  vorher nachgefragt.

## Fehlersuche

- **Der Vorzeichen-Check sagt, die Bilanz geht nicht auf.** Ein Sensor, eine
  Einheit oder ein Vorzeichen ist falsch. Der Systemcheck nennt den Teil
  (etwa, dass das Umkehren des Netz-Vorzeichens die Bilanz schließen
  würde); geh zurück zu diesem Schritt und antworte **Nein, Vorzeichen
  umkehren**.
- **Ein Sensor wird wegen seiner Einheit abgelehnt.** Leistungssensoren
  müssen W oder kW liefern, Energiezähler Wh oder kWh, Ladestände %.
  SunCore rät nie Einheiten; wähle eine andere Entität oder korrigiere die
  Integration.
- **„wurde seit einiger Zeit nicht aktualisiert“ oder „ist nicht verfügbar“.** Die
  Quell-Integration liefert nichts mehr. Prüfe sie in Home Assistant;
  SunCore markiert den Wert, statt ihn zu verwenden.
- **Keine Vorschläge oder Sortierung, oder ein Hinweis, dass die Registry
  nicht verfügbar ist.** Für die Erkennung liest SunCore die Entitäts-,
  Geräte- und Bereichs-Registry von Home Assistant. Ist sie nicht
  verfügbar, fällt SunCore auf eine einfache Liste der Zustände mit
  schlichteren Regeln zurück: Deine Entitäten findest du weiterhin mit dem
  Suchfeld, nur die Sortierung ist ungenauer. Bleibt es dabei, aktualisiere
  Home Assistant und melde deine Version.
- **Der Schritt Energie-Dashboard ist leer.** Dein Energie-Dashboard hat
  keine Leistungssensoren oder ist nicht eingerichtet, und SunCore kennt deine
  PV-Integration nicht. Überspring den Schritt und wähle Leistungssensoren selbst.
- **Ein Gerät fehlt in der Galerie.** Siehe
  [Gerätevorlage beitragen](device-templates.md) oder nimm eine generische
  Vorlage (Schalter, Klima, einstellbare Last).
- Mehr im Abschnitt Troubleshooting der
  [App-Beschreibung](https://github.com/pxljake/suncore/blob/main/addon/suncore/DOCS.md) (englisch).

## Was SunCore noch nicht kann

Bedenke das, bevor du dich darauf verlässt. SunCore hat jetzt Prognosen, Tarife, einen
48-Stunden-Planer, Akkusteuerung, E-Auto-Laden (direkt oder über evcc), Wärmepumpen- und
Programmsteuerung, Netzgrenzen und Entitäten in Home Assistant, aber **nichts davon ist je an
echter Hardware gelaufen**: Dafür ist dein Schattenlauf da. Jedes Gerät startet im
Schattenmodus. Ein Kostal-Modbus-Akku bleibt auf assistiert begrenzt, bis der Rückfall-Timer des
Wechselrichters gemessen ist, und das Wechselrichter-Limit bleibt aus, bis es geprüft ist (das
Panel hat noch keinen Prüfdialog). Kostal Plenticore lässt sich nicht zum Laden aus dem Netz
auffordern. Home Assistant zeigt die Werte von E-Auto, Wärmepumpe und Programmen nur lesend
(Befehle dafür gibt es noch nicht), und es gibt keine Begleit-Integration und keine eigene
Lovelace-Karte (ein [Dashboard-Rezept](dashboard-recipe.md) mit eingebauten Karten ist geplant).

Verglichen mit evcc (Ladepunkte, Jahre an Hardware-Erfahrung), EMHASS und Predbat
(Batterieoptimierung) sind SunCores Planer und seine Wallbox-Steuerung neu und unerprobt. Seine
Stärken sind eine App mit Sicherheitsschicht, Schattenmodus und einer Begründung zu jeder
Entscheidung; es kann auch mit evcc zusammenarbeiten (siehe
[E-Auto laden](ev-charging.md#5-evcc-als-akteur)). Die Liste der
offenen Punkte steht in den
[Bekannten Grenzen](planning-and-battery.md#10-bekannte-grenzen-und-unverified)
und in der [Überschusssteuerung](surplus-control.md#bekannte-grenzen-und-unverified);
die
[Roadmap](https://github.com/pxljake/suncore/blob/main/docs/roadmap.md) zeigt, wann welcher Teil
kommt.

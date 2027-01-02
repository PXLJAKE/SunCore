# Was-wäre-wenn und Backtest

**Was-wäre-wenn** spielt den echten SunCore-Planer über vergangene Tage mit Einstellungen durch,
die du wählst, und vergleicht das Ergebnis mit dem, was wirklich geschah. So kannst du fragen:
"Hätte sich ein größerer Akku oder eine andere Reserve gelohnt?", bevor du etwas änderst. Es
schreibt nichts an deine Geräte und lässt deine gespeicherten Einstellungen unverändert.

Es ist eine Experten-Funktion: Schalte den [Expertenmodus](expert-mode.md) ein, dann erscheint
unter **Analyse** der Reiter **Was-wäre-wenn** (`#/whatif`). Bei ausgeschaltetem Expertenmodus zeigt
ein Deep-Link nur einen Hinweis.

![Was-wäre-wenn auf einem Tablet](../assets/screenshots/whatif-tablet-light-de.png)

## 1. Einen Lauf starten

Unter **Neuer Lauf**:

1. **Zeitraum:** ganze Tage, die vorbei sind (spätestens gestern). Standard sind die letzten 14
   Tage, höchstens 30.
2. **Planer-Einstellungen:** nur für Was-wäre-wenn freigegebene Einstellungen, derzeit das
   Zeitbudget des Planers (auf 10 s begrenzt) und die Solver-Lücke.
3. **Akku:** Strategie, Größe, Lade- und Entladeleistung, Reserve, Autarkie-Gewicht, Laden aus dem
   Netz "nie" oder "bis zu einem Preis". Lass ein Feld leer, um den eingestellten Wert zu
   behalten. Größe, Leistung und Reserve brauchen ein eingerichtetes Batteriemodell.
4. **Tarif:** die gespeicherten Preise oder ein fester Bezugs- und Einspeisepreis.
   Hoch-/Niedertarife und Preisformeln gibt es noch nicht.
5. **Zusätzlich mit perfekter Vorhersage durchspielen:** nimmt die echte Solarleistung und Last
   als Prognose, das Beste, was der Plan erreichen kann. Das verdoppelt die Laufzeit etwa.

Drücke **Backtest starten**. Es läuft immer nur ein Lauf, und keiner startet, während der Planer
rechnet (der Server antwortet 409; versuche es gleich nochmal). Du kannst abbrechen. Die letzten
fünf Läufe bleiben gespeichert und lassen sich anzeigen oder löschen.

## 2. Was durchgespielt wird

Für jede Stunde jedes Tages baut SunCore die Planer-Eingaben aus dem, **was damals bekannt war**:
die jüngste vor dieser Stunde gespeicherte PV- und Lastprognose, die gespeicherten Preise (die
Preise des Folgetags gelten ab 13:00 Ortszeit als bekannt) und den simulierten Ladestand. Der
echte Planer (HiGHS plus regelbasierter Rückfall) berechnet einen Plan, und die Stunde wird
innerhalb des Plan-Bands gegen die tatsächliche Solarleistung und Hauslast ausgeführt. Auf
denselben bepreisten Intervallen werden verglichen: **Ist** (gemessen), **Was-wäre-wenn** und
optional **perfekte Vorhersage**. Die Vergleichswerte ohne PV und nur PV aus dem Verlauf stehen
ebenfalls dabei.

## 3. Das Ergebnis lesen

Das Urteil sagt, dass der Zeitraum weniger, mehr oder gleich viel gekostet hätte. Darunter:

- **Was nicht nachgebildet wird** (immer lesen),
- die Liste der Änderungen mit den tatsächlich verwendeten Werten (ein Wert über der
  Hardware-Grenze oder ein begrenztes Budget steht als gewünscht und als verwendet),
- eine Vergleichstabelle, Diagramme für Nettokosten je Tag, Ladestand und Netzleistung mit PNG,
  eine Tagestabelle mit CSV und die **übersprungenen Tage** mit Grund.

Ein Tag wird übersprungen, wenn weniger als 80 % gemessen wurden, keine Preise gespeichert sind
oder keine PV- oder Lastprognose gespeichert ist (Prognosen werden 45 Tage aufbewahrt, Preise
400 Tage).

## 4. Grenzen

Das Ergebnis ist **der perfekt ausgeführte Plan**: eine Schätzung dessen, was die Einstellungen
leisten können, kein Versprechen, was der Regler getan hätte.

- Regler und Sicherheitsschicht werden nicht nachgespielt. Die Ausführung folgt dem Akku-Band des
  Plans wie ein Eigenverbrauchs-Wechselrichter, nicht dem geplanten Sollwert.
- Geräte behalten ihre gemessene Last. Das Verschieben von Geräten wird nicht nachgespielt.
- Der gelernte Morgenpuffer und das Abendziel werden nicht nachgespielt; es gelten die
  eingestellten Ziele, und die Lastprognose kommt aus den Profilen statt aus dem ML-Modell.
- Kosten sind nur der Netzaustausch: keine Grundgebühren, kein Akku-Verschleiß.
- Preise gelten ab ihrer Veröffentlichung am Vortag als bekannt.
- Das Zeitbudget des Planers ist begrenzt, ein Lauf kann also leicht vom echten Planer abweichen.

### Erwartete Genauigkeit

Ohne jede Änderung gespielt, sollte der Lauf nahe an den aufgezeichneten Kosten landen. Der
eigene Test von SunCore verlangt, dass der Lauf innerhalb von **5 %** der aufgezeichneten Kosten
liegt; auf den letzten 14 Tagen der Demo liegt er +1,1 % daneben. Betrachte 5 % als erwartete
Toleranz: Ein Was-wäre-wenn, das um weniger als das billiger ist, liegt im Rauschen. Auf deinen
eigenen Daten ist dieser Wert noch nicht gemessen.

## 5. Laufzeit auf kleiner Hardware

Auf einem Rechner in Desktop-Klasse brauchen 14 Tage etwa 9 s (etwa 17 s mit perfekter
Vorhersage) und 30 Tage etwa 23 s, bei höchstens rund 80 MB. Ein Lauf endet nach 15 Minuten oder
wenn der Prozess 280 MB überschreitet. Derselbe Lauf auf einem Raspberry Pi 4 oder einem Home
Assistant Green ist **noch nicht gemessen** (`UNVERIFIED`); beginne mit einem kurzen Zeitraum.

## 6. Labs: mit einem ausgedachten Akku testen

In Labs läuft SunCore ein zweites Mal. Du schaltest es unter *Einstellungen > Erweitert* ein.
Solar, Hausverbrauch und Preise sind deine echten Werte. Der Akku und die Verbraucher sind
ausgedacht. So siehst du, was eine andere Akkugröße oder ein anderer Tarif bringt, und kannst
Einstellungen ausprobieren.

- **Nichts Echtes wird geschaltet.** Labs liest aus Home Assistant, kann dort aber nichts ändern.
  Dein echtes SunCore steuert daneben normal weiter. Der Strom deiner echten Geräte zählt in Labs
  zum Hausverbrauch.
- Solange Labs an ist, steht neben „Einstellungen“ der Punkt **Labs**. Er führt in das zweite
  SunCore. Dort steht auf jeder Seite oben ein farbiger Balken, der beim Scrollen stehen bleibt. Mit
  **Verlassen** kommst du zurück.
- Alles für Labs stellst du in Labs unter *Einstellungen* ein: Akku, Verbraucher, Strompreis,
  Netzladen, Ziele, Empfehlungen und die Reihenfolge der Verbraucher. In den normalen
  Einstellungen steht davon nichts.
- Beim ersten Start übernimmt Labs deine Einstellungen für Tarif, Prognose und Ziele. Danach sind
  sie getrennt: Ändere sie in Labs, und dein echtes SunCore bleibt, wie es ist.
- Der **Strompreis in Labs** ist frei: fest, dynamisch oder jeder andere Tarif, den SunCore kennt. Für
  einen dynamischen Preis nimmst du den Sensor der Integration EPEX Predictor. Hast du dort Aufschlag
  und Steuer eingetragen, wähle *Sensor mit dem fertigen Endpreis*. Sonst wähle *Börsenpreis plus
  Aufschläge* und trage sie in Labs ein. Beides zusammen würde sie doppelt zählen.
- Labs läuft auch nach einem Neustart weiter. Ab dem ersten ganzen Tag steht auf der Seite, was
  der Strom echt gekostet hat und was er in Labs gekostet hätte, mit und ohne den ausgedachten
  Akku. Änderst du Akku, Verbraucher oder Tarif, beginnt der Vergleich neu.
- **Was wäre wenn** steht in Labs ohne Expertenmodus unter *Analyse* und rechnet mit den Tagen, die
  Labs aufgezeichnet hat.
- **Von vorn anfangen** löscht alles, was Labs aufgezeichnet hat, auch Ziele, Tarif und
  Reihenfolge von Labs.

Solange Labs läuft, rechnet SunCore zwei Pläne statt einem. Ohne eigenen Sensor für den
Hausverbrauch rechnet SunCore ihn aus; dann stecken die Verluste deines echten Akkus mit darin.

## Siehe auch

[Verlauf und Analyse](history-and-analysis.md) · [Expertenmodus](expert-mode.md)

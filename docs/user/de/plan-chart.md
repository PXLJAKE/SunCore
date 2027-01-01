# Plan-Diagramm

Die Ansicht **Plan** zeigt, was SunCore für die nächsten 24 oder 48 Stunden vorhat, und seit
Phase 5 auch, wie das zu den Messwerten passt. Diese Seite beschreibt das Neue. Was der Planer
tut, steht in [Planung und Akkusteuerung](planning-and-battery.md).

![Planansicht auf einem Tablet](../assets/screenshots/plan-tablet-light-de.png)

## 1. Was du siehst

- Je Thema ein eigenes Feld mit eigener Farblegende: **Erzeugung und Verbrauch** (der Anteil der
  Geräte ist grün hinterlegt, die wahrscheinliche Spanne der Solarprognose orange), **Netz und
  Akku** (Bezug und Laden über null, Einspeisung und Entladen darunter), **Ladestand** und **Preis**.
- Die Linie **Jetzt** trennt die Vergangenheit vom Plan. Links davon zeigen kräftige Linien, was
  **gemessen** wurde, und dünne gestrichelte, was der Plan erwartet hatte. Rechts davon zeigen
  kräftige Linien den **Plan**. Das Fenster beginnt drei Stunden vor jetzt; Messwerte haben
  15 Minuten Auflösung.
- Ein **Zeitplan je gesteuertem Gerät und für den Akku** (Gantt): geplante Balken sind
  umrandet, gemessene gefüllt. Ein Gerät gilt als gelaufen, wenn es mindestens die Hälfte des
  Intervalls an war. Der Akku zeigt Lade-, Entlade- und Sperrzeiten.
- Ein **Tooltip** (darüberfahren oder tippen): eine kleine Tabelle in den Farben des Diagramms mit
  gemessenem und geplantem Wert nebeneinander, den Geräten, die laufen oder laufen dürfen, und den
  zwei wichtigsten Gründen.
- Eine Farblegende sowie unter den Diagrammen Tabellen und eine Textfassung des Zeitplans für
  Screenreader.

## 2. Zoomen und Verschieben

Die Felder teilen eine Zeitachse. Nutze die Schaltflächen oder die Tastatur im Diagramm:
Pfeiltasten verschieben, **+** und **-** zoomen, **0** setzt zurück. Der Zoom steht nicht in der
Adresse.

## 3. Zurückblicken und vergleichen

Das Panel **Zurückblicken und vergleichen** setzt Deep-Links:

- **Tag** zeigt einen vergangenen Tag (`#/plan?day=JJJJ-MM-TT`; der Verlauf verlinkt hierher).
- **Plan zum Zeitpunkt** zeigt den damals gültigen Plan (`#/plan?at=<Zeit>`; die Entscheidungen
  verlinken hierher, und das Intervall der Entscheidung ist markiert).
- **Vergleichen mit dem Plan von** zeichnet Ladestand und Akkuleistung des zweiten Plans
  gestrichelt und listet die abweichenden Intervalle.

Pläne werden **14 Tage** aufbewahrt. Für eine ältere Zeit sagt die Ansicht, dass kein Plan
gespeichert ist; die Messwerte erscheinen trotzdem. Für ein Fenster in der Vergangenheit stammen
die geplanten Werte aus einem Schnappschuss am Fensteranfang, nicht aus einem neuen Plan je
Stunde.

## 4. Export

**Plan als CSV**, **Messwerte als CSV** (die fünf Standort-Signale und höchstens drei Geräte) und
**Vergleich als CSV** sowie **PNG**.

## Siehe auch

[Verlauf und Analyse](history-and-analysis.md) · [Entscheidungen und "Warum?"](decision-log.md)

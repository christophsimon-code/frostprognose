# Frostprognose Mollram

Korrigierte Temperaturvorschau für den unteren Sensor **MS-TL0189** der Marillenanlage.
Das System vergleicht jede Nacht die Vorhersagen der Wettermodelle (ICON-D2, ICON-EU, ECMWF)
mit den Messwerten deiner mySens-Sensoren und lernt daraus, wie stark die Modelle bei dir danebenliegen.

## Was du tun musst

**Sensordaten: kommen automatisch über die mySens-Schnittstelle** (jede Stunde, alle Sensoren).
Voraussetzung: Der mySens-Token ist bei GitHub als Secret `MYSENS_TOKEN` hinterlegt
(Repository → Settings → Secrets and variables → Actions). Ein Excel-Export ist nur noch nötig,
wenn die Schnittstelle einmal länger ausfällt:
1. In mySens den Export für MS-TL0189 herunterladen (Excel).
2. Auf GitHub im Ordner `daten/sensor` auf „Add file → Upload files“ tippen und die Datei hineinziehen.
   Der Dateiname muss die Sensornummer enthalten (z. B. `MS-TL0189_...xlsx`) – so wie mySens ihn liefert.
3. „Commit changes“ tippen. Nach ca. 3 Minuten hat das System neu gelernt und die Seite ist aktualisiert.

Überschneidende Zeiträume in mehreren Dateien sind kein Problem.

**Nach jeder Nacht mit Frostschutz (Kerzen, Öfen, Beregnung) beim Referenzsensor**
In `daten/ausschluss.csv` eine Zeile ergänzen, z. B. `MS-TL0189,2027-03-15,Kerzen unten`.
Datum = der Morgen der Frostnacht. Sonst lernt das System aus verfälschten Werten.

## Was automatisch passiert
- Jede Stunde: Sensordaten von mySens holen, neueste Modellrechnungen holen und speichern, Korrektur neu lernen, Vorschau und Soll-Ist-Vergleich aktualisieren.
- Seite: https://christophsimon-code.github.io/frostprognose/

## Aufbau (technisch)
- `frost/system.py` – Daten, Lernen (Ridge-Regression je Vorlauf 0/1/2 Tage), ehrliche Prüfung (Monat ausgelassen)
- `web/vorlage.html` – Vorschau-Seite; `site/` – fertige Seite (wird erzeugt)
- `daten/archiv` – archivierte Vortagesprognosen 2025–2026 zum Anlernen; `daten/sammlung` – eigenes Archiv ab 6.12.2026
- `.github/workflows/aktualisieren.yml` – alle 3 Stunden: Modelle holen, archivieren, Vorschau rechnen, Seite (Zweig gh-pages) veröffentlichen
- Datenquellen: DWD Open Data (ICON-D2, ICON-EU), ECMWF Open Data (CC BY 4.0), GeoSphere Austria Data Hub (CC BY 4.0)

Lokal: `pip install -r requirements.txt && python run.py`

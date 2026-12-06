# Frostprognose Mollram

Korrigierte Temperaturvorschau für den unteren Sensor **MS-TL0189** der Marillenanlage.
Das System vergleicht jede Nacht die Vorhersagen der Wettermodelle (ICON-D2, ICON-EU, ECMWF)
mit den Messwerten deiner mySens-Sensoren und lernt daraus, wie stark die Modelle bei dir danebenliegen.

## Was du tun musst

**Alle 2–4 Wochen (ab Februar am besten wöchentlich): neuen mySens-Export hochladen**
1. In mySens den Export für MS-TL0189 herunterladen (Excel).
2. Auf GitHub im Ordner `daten/sensor` auf „Add file → Upload files“ tippen und die Datei hineinziehen.
   Der Dateiname muss die Sensornummer enthalten (z. B. `MS-TL0189_...xlsx`) – so wie mySens ihn liefert.
3. „Commit changes“ tippen. Nach ca. 3 Minuten hat das System neu gelernt und die Seite ist aktualisiert.

Überschneidende Zeiträume in mehreren Dateien sind kein Problem.

**Nach jeder Nacht mit Frostschutz (Kerzen, Öfen, Beregnung) beim Referenzsensor**
In `daten/ausschluss.csv` eine Zeile ergänzen, z. B. `MS-TL0189,2027-03-15,Kerzen unten`.
Datum = der Morgen der Frostnacht. Sonst lernt das System aus verfälschten Werten.

## Was automatisch passiert
- Täglich früh: Modellarchiv nachladen, Korrektur neu lernen, Soll-Ist-Vergleich aktualisieren.
- Die Seite holt beim Öffnen und alle 30 Minuten die neuesten Modellvorhersagen und korrigiert sie.

## Aufbau (technisch)
- `frost/system.py` – Daten, Lernen (Ridge-Regression je Vorlauf 0/1/2 Tage), ehrliche Prüfung (Monat ausgelassen)
- `web/vorlage.html` – Vorschau-Seite; `site/` – fertige Seite (wird erzeugt)
- `daten/archiv` – gespeicherte Vortagesprognosen der Modelle (Open-Meteo Previous-Runs-API)
- `.github/workflows/aktualisieren.yml` – tägliche Aktualisierung und Veröffentlichung über GitHub Pages
- Optional: Open-Meteo-API-Schlüssel als Repository-Secret `OPEN_METEO_APIKEY` (kommerzielle Nutzung)

Lokal: `pip install -r requirements.txt && python run.py`

"""mySens-Schnittstelle: Sensordaten automatisch holen (statt Excel-Export).

Doku: https://mysens.at/api-documentation  ·  Server: https://mysens.network/api/
Token: Umgebungsvariable MYSENS_TOKEN (bei GitHub als Repository-Secret hinterlegt).
Pro Abfrage höchstens 31 Tage; normal nur die letzten 30 Tage abrufbar.
Gespeichert wird in daten/sensor/api/<Sensor>.csv, Zeit in Ortszeit (Wien), 15-Minuten-Werte.
"""
import json, os, time, urllib.parse, urllib.request
import pandas as pd

API = "https://mysens.network/api/"
TZ = "Europe/Vienna"
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ORDNER = os.path.join(ROOT, "daten", "sensor", "api")
# welche Sensortypen gesammelt werden (Bodensensor und Regen für spätere Auswertungen)
TYPEN = {"Air", "AverageWindSpeed", "RainFall", "Soil", "WeatherStation"}


def _token():
    t = os.environ.get("MYSENS_TOKEN", "").strip()
    if not t:
        raise RuntimeError("MYSENS_TOKEN fehlt")
    return t


def _get(pfad, **query):
    url = API + pfad + ("?" + urllib.parse.urlencode(query) if query else "")
    for i in range(4):
        try:
            req = urllib.request.Request(url, headers={"api_token": _token(), "User-Agent": "frostprognose"})
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            if e.code in (401, 403, 404, 400):
                raise
            if i == 3:
                raise
            time.sleep(30 if e.code == 429 else 5 * (i + 1))
        except Exception:  # noqa: BLE001
            if i == 3:
                raise
            time.sleep(5 * (i + 1))


def sensoren():
    return [s for s in _get("sensors") if s.get("sensor_type") in TYPEN]


def daten(sensor_id, start, ende):
    """15-Minuten-Werte zwischen start und ende (UTC, pandas.Timestamp), in Stücken zu 30 Tagen."""
    teile, a = [], start
    while a < ende:
        b = min(a + pd.Timedelta(days=30), ende)
        j = _get(f"sensors/{sensor_id}/data", start_date=f"{a:%Y-%m-%dT%H:%M:%SZ}", end_date=f"{b:%Y-%m-%dT%H:%M:%SZ}")
        if j.get("data"):
            teile.append(pd.DataFrame(j["data"]))
        a = b
        time.sleep(1)
    if not teile:
        return pd.DataFrame()
    d = pd.concat(teile)
    t = pd.to_datetime(d.pop("time_stamp"), utc=True).dt.tz_convert(TZ).dt.tz_localize(None)
    d.index = pd.DatetimeIndex(t, name="zeit")
    return d[~d.index.duplicated(keep="last")].sort_index()


def datei(name):
    return os.path.join(ORDNER, f"{name}.csv")


def lesen(name):
    p = datei(name)
    if not os.path.exists(p):
        return pd.DataFrame()
    return pd.read_csv(p, index_col="zeit", parse_dates=["zeit"])


def aktualisieren(ab=None, tage=3):
    """Neue Werte aller Sensoren anhängen. ab: Startdatum für den ersten, vollständigen Abruf."""
    os.makedirs(ORDNER, exist_ok=True)
    jetzt = pd.Timestamp.now(tz="UTC").tz_localize(None)
    for s in sensoren():
        name = s["physical_sensor"]
        alt = lesen(name)
        if ab is not None:
            start = pd.Timestamp(ab)
        elif len(alt):
            # Ortszeit -> UTC grob (eine Stunde Reserve), plus Überlappung, damit Nachlieferungen ankommen
            start = max(alt.index.max() - pd.Timedelta(days=tage), jetzt - pd.Timedelta(days=29))
            start = start - pd.Timedelta(hours=2)
        else:
            start = jetzt - pd.Timedelta(days=29)
        try:
            neu = daten(s["sensor_id"], start, jetzt)
        except Exception as e:  # noqa: BLE001
            print(f"  {name}: Abruf gescheitert ({e})")
            continue
        if len(neu) == 0:
            print(f"  {name}: keine neuen Werte")
            continue
        ges = pd.concat([alt, neu])
        ges = ges[~ges.index.duplicated(keep="last")].sort_index()
        ges.to_csv(datei(name), float_format="%.2f")
        print(f"  {name}: {len(neu)} Werte geholt, gesamt {len(ges)} bis {ges.index.max():%d.%m. %H:%M}")


if __name__ == "__main__":
    import sys
    aktualisieren(ab=sys.argv[1] if len(sys.argv) > 1 else None)

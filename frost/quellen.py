"""Offizielle, kostenlose Wetterdaten (auch für Betriebe erlaubt, Quellenangabe nötig):

- Deutscher Wetterdienst (DWD) Open Data: ICON-D2 (2 km), ICON-EU (7 km)
- ECMWF Open Data (CC BY 4.0): IFS 0,25°
- GeoSphere Austria Data Hub (CC BY 4.0): AROME 1 km und Ensemble 1 km

Jede Abfrage liefert eine Tabelle: Gültigkeitszeit (österreichische Ortszeit, ohne Zeitzone) x Werte,
dazu die Startzeit der Modellrechnung (UTC).
"""
import json, os, re, tempfile, urllib.request
from concurrent.futures import ThreadPoolExecutor
import numpy as np, pandas as pd

LAT, LON = 47.764144, 16.093881
TZ = "Europe/Vienna"
DWD = "https://opendata.dwd.de/weather/nwp/v1/m/{modell}/p/{var}/r/"
GEO = "https://dataset.api.hub.geosphere.at/v1/timeseries/forecast/"
UA = {"User-Agent": "frostprognose (private Obstanlage)"}


def _get(url, timeout=45, versuche=4):
    """Herunterladen mit Wiederholung – kurze Netzstörungen am Server sollen den Lauf nicht stoppen."""
    import time
    for i in range(versuche):
        try:
            req = urllib.request.Request(url, headers=UA)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read()
        except Exception:  # noqa: BLE001
            if i == versuche - 1:
                raise
            time.sleep(5 * (i + 1) ** 2)


def _links(url):
    return [h for h in re.findall(r'href="([^"]+)"', _get(url).decode()) if not h.startswith("..")]


def _ortszeit(utc_index):
    return pd.DatetimeIndex(utc_index).tz_localize("UTC").tz_convert(TZ).tz_localize(None)


# ---------------------------------------------------------------- DWD ICON (Dreiecksgitter)
_INDEX = {}


def _grib_werte(daten):
    import eccodes
    with tempfile.NamedTemporaryFile(suffix=".grib2") as f:
        f.write(daten)
        f.flush()
        with open(f.name, "rb") as fh:
            g = eccodes.codes_grib_new_from_file(fh)
            v = eccodes.codes_get_values(g)
            eccodes.codes_release(g)
    return v


def _zellindex(modell):
    """Nummer der Gitterzelle, die der Anlage am nächsten liegt (einmal je Modell)."""
    if modell in _INDEX:
        return _INDEX[modell]
    cache = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "daten", f"gitter_{modell}.json")
    if os.path.exists(cache):
        _INDEX[modell] = json.load(open(cache))["index"]
        return _INDEX[modell]
    koord = {}
    for v in ("CLAT", "CLON"):
        lauf = _links(DWD.format(modell=modell, var=v))[-1]
        koord[v] = _grib_werte(_get(DWD.format(modell=modell, var=v) + lauf + "s/PT000H00M.grib2"))
    d = (koord["CLAT"] - LAT) ** 2 + ((koord["CLON"] - LON) * np.cos(np.radians(LAT))) ** 2
    i = int(np.argmin(d))
    json.dump({"index": i, "lat": float(koord["CLAT"][i]), "lon": float(koord["CLON"][i])}, open(cache, "w"))
    _INDEX[modell] = i
    return i


def dwd(modell="icon-d2", stunden=48):
    """Neueste vollständige Rechnung von ICON-D2 oder ICON-EU an der Anlage."""
    vars_ = {"T_2M": "t2m", "TD_2M": "td", "CLCT": "cloud", "U_10M": "u", "V_10M": "v"}
    letzter = f"PT{stunden:03d}H00M.grib2"
    laeufe = _links(DWD.format(modell=modell, var="T_2M"))[::-1]
    lauf = next(l for l in laeufe[:4] if letzter in _links(DWD.format(modell=modell, var="T_2M") + l + "s/"))
    i = _zellindex(modell)

    def eins(aufgabe):
        var, h = aufgabe
        try:
            v = _grib_werte(_get(DWD.format(modell=modell, var=var) + lauf + f"s/PT{h:03d}H00M.grib2"))[i]
        except Exception:  # einzelne fehlende Datei
            v = np.nan
        return var, h, float(v)

    with ThreadPoolExecutor(8) as ex:
        res = list(ex.map(eins, [(v, h) for v in vars_ for h in range(stunden + 1)]))
    start = pd.Timestamp(urllib.request.unquote(lauf.strip("/")))
    df = pd.DataFrame(res, columns=["var", "h", "wert"]).pivot(index="h", columns="var", values="wert").rename(columns=vars_)
    df.index = _ortszeit([start + pd.Timedelta(hours=int(h)) for h in df.index])
    df["t2m"] -= 273.15
    df["td"] -= 273.15
    df["wind"] = np.hypot(df.pop("u"), df.pop("v")) * 3.6  # km/h wie im Lernarchiv
    return start, df[["t2m", "td", "cloud", "wind"]]


# ---------------------------------------------------------------- ECMWF IFS
def ecmwf(stunden=72):
    import eccodes
    from ecmwf.opendata import Client
    steps = list(range(0, stunden + 1, 3))
    with tempfile.TemporaryDirectory() as tmp:
        ziel = os.path.join(tmp, "ec.grib2")
        # dieselben offenen ECMWF-Daten liegen auf mehreren Spiegeln; der erste, der schnell antwortet, gewinnt
        fehler = []
        for quelle in ("aws", "google", "ecmwf"):
            try:
                r = Client(source=quelle, maximum_retries=3, retry_after=10).retrieve(
                    type="fc", step=steps, param=["2t", "2d", "tcc", "10u", "10v"], target=ziel)
                break
            except Exception as e:  # noqa: BLE001
                fehler.append(f"{quelle}: {e}"[:200])
        else:
            raise RuntimeError("; ".join(fehler))
        rows = []
        with open(ziel, "rb") as fh:
            while True:
                g = eccodes.codes_grib_new_from_file(fh)
                if g is None:
                    break
                # bilinear zwischen den 4 nächsten Gitterpunkten (wie im Lernarchiv)
                n = eccodes.codes_grib_find_nearest(g, LAT, LON, npoints=4)
                w = np.array([1 / max(p["distance"], 1e-3) for p in n])
                v = float(np.dot(w, [p["value"] for p in n]) / w.sum())
                rows.append((eccodes.codes_get(g, "shortName"), eccodes.codes_get(g, "step"), v))
                eccodes.codes_release(g)
    start = pd.Timestamp(r.datetime)
    df = pd.DataFrame(rows, columns=["var", "h", "wert"]).pivot_table(index="h", columns="var", values="wert")
    df.index = _ortszeit([start + pd.Timedelta(hours=int(h)) for h in df.index])
    out = pd.DataFrame({"t2m": df["2t"] - 273.15, "td": df["2d"] - 273.15, "cloud": df["tcc"] * 100,
                        "wind": np.hypot(df["10u"], df["10v"]) * 3.6})
    # stündlich (Open-Meteo liefert ECMWF ebenfalls stündlich interpoliert)
    out = out.resample("1h").interpolate("linear")
    return start, out


# ---------------------------------------------------------------- GeoSphere Austria
def geosphere(datensatz="nwp-v2-1h-1km", parameter="2t,2r,tcc,10u,10v"):
    url = f"{GEO}{datensatz}?parameters={parameter}&lat_lon={LAT},{LON}&output_format=geojson"
    j = json.loads(_get(url))
    p = j["features"][0]["properties"]["parameters"]
    df = pd.DataFrame({k: v["data"] for k, v in p.items()},
                      index=_ortszeit(pd.to_datetime(j["timestamps"]).tz_convert("UTC").tz_localize(None)))
    start = pd.Timestamp(j["reference_time"]).tz_convert("UTC").tz_localize(None)
    if "2t" in df:
        out = pd.DataFrame({"t2m": df["2t"], "cloud": df["tcc"], "wind": np.hypot(df["10u"], df["10v"]) * 3.6}, index=df.index)
        a, b = 17.62, 243.12
        gam = np.log(df["2r"].clip(1, 100) / 100) + a * df["2t"] / (b + df["2t"])
        out["td"] = b * gam / (a - gam)
        return start, out
    return start, df.rename(columns={"2t_p10": "t2m_p10", "2t_p50": "t2m_p50", "2t_p90": "t2m_p90"})


def aus_sammlung(k, max_alter_h=30):
    """Letzte gespeicherte Rechnung einer Quelle – Ersatz, wenn der Abruf gerade scheitert."""
    import glob
    ordner = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "daten", "sammlung", k)
    dateien = sorted(glob.glob(os.path.join(ordner, "*", "*.csv")))
    if not dateien:
        return None
    start = pd.Timestamp(os.path.basename(dateien[-1])[:-4] + ":00")
    if pd.Timestamp.now(tz="UTC").tz_localize(None) - start > pd.Timedelta(hours=max_alter_h):
        return None
    df = pd.read_csv(dateien[-1], index_col="zeit", parse_dates=["zeit"])
    return start, df


def alle():
    """Alle Quellen holen; eine ausgefallene Quelle stoppt die anderen nicht."""
    jobs = {"d2": lambda: dwd("icon-d2", 48), "eu": lambda: dwd("icon-eu", 72), "ec": lambda: ecmwf(72),
            "arome": lambda: geosphere(), "ens": lambda: geosphere("ensemble-v2-1h-1km", "2t_p10,2t_p50,2t_p90"),
            "nowcast": lambda: geosphere("nowcast-v1-15min-1km", "t2m,td,rh2m,ff,rr")}
    out = {}
    for k, f in jobs.items():
        try:
            out[k] = f()
            print(f"  {k}: Rechnung {out[k][0]:%d.%m. %H:%M} UTC, {len(out[k][1])} Stunden")
        except Exception as e:  # noqa: BLE001
            ersatz = aus_sammlung(k) if k != "nowcast" else None
            if ersatz is not None:
                out[k] = ersatz
                ERSATZ.add(k)
                print(f"  {k}: Abruf gescheitert ({e}) – nehme gespeicherte Rechnung {ersatz[0]:%d.%m. %H:%M} UTC")
            else:
                print(f"  {k}: nicht verfügbar ({e})")
    return out


ERSATZ = set()

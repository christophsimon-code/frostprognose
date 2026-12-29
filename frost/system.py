"""Frostprognose Mollram – Datenaufbereitung, Lernen, Prüfen.

Ablauf (run.py):
  1. Modellvorhersagen aus dem Open-Meteo-Archiv nachladen (nur fehlende Tage)
  2. Sensordaten aus daten/sensor/*.xlsx einlesen (mySens-Export)
  3. Nächte bilden (18:00 Vortag bis 09:00), beeinflusste Nächte ausschließen
  4. Korrektur je Vorlauf (heute Nacht / morgen / übermorgen) neu lernen
  5. Ehrlich prüfen: jede Nacht wird mit einer Korrektur vorhergesagt,
     die diese Nacht beim Lernen nicht kannte
  6. Ergebnis in site/index.html schreiben
"""
import glob, json, os, re, time, urllib.request, urllib.parse
from datetime import date, timedelta
import numpy as np, pandas as pd
from sklearn.linear_model import Ridge

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATEN = os.path.join(ROOT, "daten")
ARCHIV = os.path.join(DATEN, "archiv")

LAT, LON = 47.764144, 16.093881
REFERENZ = "MS-TL0189"          # unterer Sensor, maßgeblich für Frost
START = "2025-01-01"
MODELLE = {"d2": "icon_d2", "eu": "icon_eu", "ec": "ecmwf_ifs025"}
VARS = ["temperature_2m", "temperature_2m_previous_day1", "temperature_2m_previous_day2",
        "dew_point_2m_previous_day1", "cloud_cover_previous_day1", "wind_speed_10m_previous_day1"]
MERKMALE = ["d2", "ec", "td", "cloud", "wind", "clearcalm", "s", "c"]
STUENDLICH = ["d2", "eu", "ec", "cloud", "wind", "ccn", "hs", "hc", "s", "c"]
VORLAUF = {0: "temperature_2m", 1: "temperature_2m_previous_day1", 2: "temperature_2m_previous_day2"}


# ---------------------------------------------------------------- Modellarchiv
def _api_url():
    key = os.environ.get("OPEN_METEO_APIKEY")
    host = "customer-previous-runs-api.open-meteo.com" if key else "previous-runs-api.open-meteo.com"
    return f"https://{host}/v1/forecast", key


def _lade(modell, von, bis):
    url, key = _api_url()
    q = dict(latitude=LAT, longitude=LON, timezone="Europe/Vienna", start_date=von, end_date=bis,
             models=modell, hourly=",".join(VARS))
    if key:
        q["apikey"] = key
    for versuch in range(4):
        try:
            with urllib.request.urlopen(url + "?" + urllib.parse.urlencode(q), timeout=120) as r:
                j = json.load(r)
            if "hourly" in j:
                d = pd.DataFrame(j["hourly"])
                d["time"] = pd.to_datetime(d["time"])
                return d.set_index("time")
            raise RuntimeError(j.get("reason"))
        except Exception as e:  # noqa: BLE001
            print(f"  {modell}: Versuch {versuch + 1} fehlgeschlagen: {e}")
            time.sleep(20 * (versuch + 1))
    return None


def archiv(modell):
    p = os.path.join(ARCHIV, f"{modell}.csv.gz")
    if os.path.exists(p):
        return pd.read_csv(p, index_col=0, parse_dates=True)
    start = os.path.join(ARCHIV, f"_start_{modell}.json")
    if os.path.exists(start):
        d = pd.DataFrame(json.load(open(start))["hourly"])
        d["time"] = pd.to_datetime(d["time"])
        return d.set_index("time")
    return pd.DataFrame(columns=VARS)


def archiv_aktualisieren():
    heute = date.today()
    for modell in MODELLE.values():
        alt = archiv(modell)
        # die letzten Tage immer neu holen (Vortagesprognosen kommen verzögert vollständig an)
        von = (alt.index.max().date() - timedelta(days=4)) if len(alt) else date.fromisoformat(START)
        neu = _lade(modell, von.isoformat(), heute.isoformat())
        if neu is not None:
            alt = pd.concat([alt[alt.index < pd.Timestamp(von)], neu])
            alt = alt[~alt.index.duplicated(keep="last")].sort_index()
            print(f"  {modell}: bis {alt.index.max()}")
        alt.to_csv(os.path.join(ARCHIV, f"{modell}.csv.gz"))
    for f in glob.glob(os.path.join(ARCHIV, "_start_*.json")):
        os.remove(f)


# ---------------------------------------------------------------- Sensoren
def sensoren():
    teile = {}
    for f in sorted(glob.glob(os.path.join(DATEN, "sensor", "*.xls*"))):
        m = re.search(r"MS-[A-Z]+\d+", os.path.basename(f))
        if not m:
            print("  übersprungen (keine Sensornummer im Dateinamen):", f)
            continue
        d = pd.read_excel(f)
        d = d.iloc[:, :3]
        d.columns = ["t", "T", "RH"]
        d["t"] = pd.to_datetime(d["t"], errors="coerce")
        for c in ("T", "RH"):
            d[c] = pd.to_numeric(d[c], errors="coerce")
        teile.setdefault(m.group(0), []).append(d.dropna(subset=["t", "T"]))
    # automatisch über die mySens-Schnittstelle geholte 15-Minuten-Werte (daten/sensor/api)
    for f in sorted(glob.glob(os.path.join(DATEN, "sensor", "api", "MS-TL*.csv"))):
        d = pd.read_csv(f, parse_dates=["zeit"]).rename(columns={"zeit": "t", "air_temperature": "T", "air_humidity": "RH"})
        if "T" in d:
            teile.setdefault(os.path.basename(f)[:-4], []).append(d[["t", "T", "RH"]].dropna(subset=["t", "T"]))
    out = {}
    for sid, ds in teile.items():
        d = pd.concat(ds).drop_duplicates("t").sort_values("t").set_index("t")
        out[sid] = d[(d["T"] > -40) & (d["T"] < 50)]
    return out


def ausschluss(sensor):
    a = pd.read_csv(os.path.join(DATEN, "ausschluss.csv"), comment="#")
    return set(pd.to_datetime(a[a.sensor == sensor].nacht))


# ---------------------------------------------------------------- Nächte
def _nacht(idx):
    return (idx + pd.Timedelta(hours=6)).normalize()


def _nachtfenster(df):
    return df[(df.index.hour >= 18) | (df.index.hour < 9)]


def nacht_minimum(s, sensor):
    z = _nachtfenster(s)
    g = z.groupby(_nacht(z.index))

    def luecke(x):
        t = x.index.to_series()
        n = x.name
        return max(t.diff().max() if len(t) > 1 else pd.Timedelta("15h"),
                   t.iloc[0] - (n - pd.Timedelta(hours=6)), (n + pd.Timedelta(hours=9)) - t.iloc[-1])

    tmin = g["T"].min()
    gap = g.apply(luecke)
    tmin = tmin[gap <= pd.Timedelta("2h")]
    return tmin[~tmin.index.isin(ausschluss(sensor))]


def merkmale(A, vorlauf):
    """A: dict kurzname -> Archiv-DataFrame. Liefert Merkmale je Nacht."""
    col = VORLAUF[vorlauf]
    X = {}
    for k in ("d2", "eu", "ec"):
        d = A[k]
        if col not in d or d[col].notna().sum() == 0:
            continue
        z = _nachtfenster(d)[col]
        g = z.groupby(_nacht(z.index))
        v = g.min()
        v[g.count() < 14] = np.nan
        X[k] = v
    X = pd.DataFrame(X)
    if "d2" not in X:
        X["d2"] = np.nan
    X["d2"] = X["d2"].fillna(X["eu"])
    z = _nachtfenster(A["eu"])
    g = z.groupby(_nacht(z.index))
    X["td"] = g["dew_point_2m_previous_day1"].min()
    X["cloud"] = g["cloud_cover_previous_day1"].mean()
    X["wind"] = g["wind_speed_10m_previous_day1"].mean()
    return ergaenzen(X)


def ergaenzen(X):
    X["clearcalm"] = (100 - X.cloud) / 100 * np.exp(-X.wind / 10)
    doy = X.index.dayofyear
    X["s"] = np.sin(2 * np.pi * doy / 365)
    X["c"] = np.cos(2 * np.pi * doy / 365)
    return X


# ---------------------------------------------------------------- Lernen + Prüfen
def lernen():
    A = {k: archiv(m) for k, m in MODELLE.items()}
    S = sensoren()
    ref = S[REFERENZ]
    y_all = nacht_minimum(ref, REFERENZ)
    ergebnis = {"merkmale": MERKMALE, "vorlauf": {}, "stand": date.today().isoformat(),
                "sensor_bis": str(ref.index.max())[:16], "naechte": int(len(y_all))}
    pruef = {}
    luecke = wolkenluecke(A)
    for v in (0, 1, 2):
        X = merkmale(A, v).reindex(y_all.index)
        ok = X[MERKMALE].notna().all(1)
        X, y = X[ok], y_all[ok]
        # ehrliche Prüfung: Nacht für Nacht mit einer Korrektur, die den Monat dieser Nacht nicht kannte
        monat = X.index.to_period("M")
        p = pd.Series(index=X.index, dtype=float)
        for m in monat.unique():
            tr = monat != m
            p[~tr] = Ridge(alpha=1).fit(X[MERKMALE][tr], y[tr]).predict(X[MERKMALE][~tr])
        res = y - p
        klar_schwelle = float(X.clearcalm.quantile(0.6))
        klar = X.clearcalm > klar_schwelle
        fj = X.index.month.isin([3, 4])
        frost = fj & (y < 1)
        r = Ridge(alpha=1).fit(X[MERKMALE], y)
        ergebnis["vorlauf"][v] = {
            "coef": dict(zip(MERKMALE, map(float, r.coef_))), "intercept": float(r.intercept_),
            "klar_schwelle": klar_schwelle,
            "q05_klar": float(np.quantile(res[klar], 0.05)), "q05_sonst": float(np.quantile(res[~klar], 0.05)),
            "mae_fj": float(res[fj].abs().mean()), "mae_fj_d2": float((X.d2 - y)[fj].abs().mean()),
            "mae_frost": float(res[frost].abs().mean()), "mae_frost_d2": float((X.d2 - y)[frost].abs().mean()),
            "n": int(len(y)),
            "kalt_schwelle": KALT,
            "q05_lage": abschlag_je_lage(res, klar, p, luecke), "luecke_wolken": LUECKE_WOLKEN, "luecke_wind": LUECKE_WIND}
        pruef[v] = pd.DataFrame({"gemessen": y, "vorschau": p, "d2": X.d2, "ec": X.ec})
        if v == 0:
            p0, q0 = p, ergebnis["vorlauf"][0]["q05_lage"]
    ergebnis["stuendlich"] = stuendlich_lernen(A, ref)
    ergebnis["abend"] = abend_lernen(A, ref, y_all, p0, q0)
    pruef["gemessen"] = y_all
    return ergebnis, pruef


KALT = -2.0                          # ab dieser vorhergesagten Tiefsttemperatur gilt eine Nacht als "kalt"
LUECKE_WOLKEN, LUECKE_WIND = 50, 6   # Wolkenlücke: mind. eine Stunde < 50 % Wolken bei < 6 km/h Wind


def wolkenluecke(A):
    """Je Nacht: hat ICON-EU in der Nacht mindestens eine Stunde mit Wolkenlücke und fast keinem Wind?"""
    z = _nachtfenster(A["eu"])
    g = _nacht(z.index)
    cmin = z["cloud_cover_previous_day1"].groupby(g).min()
    wmin = z["wind_speed_10m_previous_day1"].groupby(g).min()
    return (cmin < LUECKE_WOLKEN) & (wmin < LUECKE_WIND)


def abschlag_je_lage(res, klar, vorschau, luecke=None):
    """Ungünstiger Fall je Wetterlage: 5-%-Wert der Prüffehler für
    klar+ruhig und kalt (Vorschau unter -2 °C) / klar+ruhig / bewölkt oder windig.
    Grund: Die Modelle liegen bei dir vor allem in kalten, klaren, windstillen Nächten zu warm
    (starke Bodeninversion, Kaltluftsee) – egal in welchem Monat."""
    kalt = vorschau.reindex(res.index) < KALT
    ges = float(np.quantile(res, 0.05))
    q = lambda m: min(ges, float(np.quantile(res[m], 0.05))) if m.sum() >= 15 else ges
    out = {"klar_kalt": q(klar & kalt), "klar": q(klar & ~kalt), "sonst": q(~klar)}
    if luecke is not None:
        # bewölkte Nacht mit vorhergesagter Wolkenlücke bei Windstille: Aufklaren lässt die Senke rasch auskühlen
        lu = luecke.reindex(res.index).fillna(False).astype(bool)
        out["luecke"] = min(out["sonst"], q(~klar & lu))
        out["sonst"] = q(~klar & ~lu)
    return out


def stunden_messung(T):
    """Gemessene Stundenwerte: Mittel der Werte von 30 Minuten vor bis 30 Minuten nach der vollen Stunde."""
    obs = T.resample("30min").mean()
    obs.index = obs.index + pd.Timedelta("30min")
    obs = obs.resample("1h").mean()
    return obs


def stunden_merkmale(A, index):
    H = pd.DataFrame(index=index)
    for k in ("d2", "eu", "ec"):
        H[k] = A[k]["temperature_2m_previous_day1"]
    H["d2"] = H.d2.fillna(H.eu)
    H["cloud"] = A["eu"]["cloud_cover_previous_day1"]
    H["wind"] = A["eu"]["wind_speed_10m_previous_day1"]
    hr = H.index.hour
    nacht = ((hr >= 19) | (hr <= 7)).astype(float)
    H["ccn"] = (100 - H.cloud) / 100 * np.exp(-H.wind / 10) * nacht
    H["hs"], H["hc"] = np.sin(2 * np.pi * hr / 24), np.cos(2 * np.pi * hr / 24)
    doy = H.index.dayofyear
    H["s"], H["c"] = np.sin(2 * np.pi * doy / 365), np.cos(2 * np.pi * doy / 365)
    return H


def stuendlich_lernen(A, ref):
    obs = stunden_messung(ref["T"])
    H = stunden_merkmale(A, obs.index)
    ok = H[STUENDLICH].notna().all(1) & obs.notna()
    r = Ridge(alpha=1).fit(H[STUENDLICH][ok], obs[ok])
    return {"merkmale": STUENDLICH, "coef": dict(zip(STUENDLICH, map(float, r.coef_))), "intercept": float(r.intercept_)}


# ---------------------------------------------------------------- Abendkorrektur
ABEND_STUNDEN = [19, 20, 21, 22, 23, 0, 1, 2, 3, 4]
ABEND_SCHWELLE = -1.5     # ab so viel "kälter als erwartet" gilt der eigene, tiefere ungünstige Fall


def nachtkurve(h, D, p):
    """Stundenkurve der Nacht (18–9 Uhr) an die Tiefsttemperatur p angeglichen – genau wie in der Vorschau."""
    w = h[D - pd.Timedelta(hours=6): D + pd.Timedelta(hours=9)]
    n = len(w)
    g = np.array([min(1, (j + 1) / 3, (n - j) / 3) for j in range(n)])
    return w + (p - w.min()) * g


def abend_lernen(A, ref, y, p, q_lage):
    """Wie stark sagt die gemessene Abweichung am Abend den Fehler der Tiefsttemperatur voraus?
    Ehrlich geprüft: Stundenkurve und Faktoren jeweils ohne den Monat der geprüften Nacht gelernt."""
    obs = stunden_messung(ref["T"])
    H = stunden_merkmale(A, obs.index)
    okH = H[STUENDLICH].notna().all(1)
    h = pd.Series(index=H.index, dtype=float)
    mon = H.index.to_period("M")
    for m in mon.unique():
        tr, te = (mon != m) & okH & obs.notna(), (mon == m) & okH
        if te.sum():
            h[te] = Ridge(alpha=1).fit(H[STUENDLICH][tr], obs[tr]).predict(H[STUENDLICH][te])
    T = ref["T"]
    zeilen = []
    for D in p.index:
        k = nachtkurve(h, D, p[D])
        if len(k) < 16 or k.isna().any():
            continue
        z = {"nacht": D, "res": y[D] - p[D], "y": y[D], "p": p[D]}
        for t in ABEND_STUNDEN:
            zt = D.normalize() + pd.Timedelta(hours=t) - (pd.Timedelta(days=1) if t >= 12 else pd.Timedelta(0))
            z[f"d{t}"] = obs.get(zt, np.nan) - k.get(zt, np.nan)
            z[f"m{t}"] = T[D - pd.Timedelta(hours=6): zt + pd.Timedelta(minutes=30)].min()
        zeilen.append(z)
    R = pd.DataFrame(zeilen).set_index("nacht")
    out, mon = {}, R.index.to_period("M")
    for t in ABEND_STUNDEN:
        d = R.dropna(subset=[f"d{t}", f"m{t}"])
        if len(d) < 100:
            continue
        x = d[[f"d{t}"]].values
        # Faktor ehrlich (Monat ausgelassen) für die Prüfung, dann aus allen Nächten für den Betrieb
        pk = pd.Series(index=d.index, dtype=float)
        md = d.index.to_period("M")
        for m in md.unique():
            tr = md != m
            b = Ridge(alpha=1, fit_intercept=False).fit(x[tr], d.res[tr]).coef_[0]
            pk[~tr] = d.p[~tr] + b * d[f"d{t}"][~tr]
        pk = np.minimum(pk, d[f"m{t}"])            # die Nacht kann nicht wärmer enden als bisher gemessen
        neu = d.y - pk
        kalt = d[f"d{t}"] < ABEND_SCHWELLE
        b = float(Ridge(alpha=1, fit_intercept=False).fit(x, d.res).coef_[0])
        q_kalt = float(np.quantile(neu[kalt], 0.05)) if kalt.sum() >= 15 else None
        out[str(t)] = {"faktor": b, "q05_kalt": q_kalt, "n": int(len(d)), "n_kalt": int(kalt.sum()),
                       "mae_vorher": float(d.res.abs().mean()), "mae_nachher": float(neu.abs().mean()),
                       "mae_kalt_vorher": float(d.res[kalt].abs().mean()) if kalt.sum() else None,
                       "mae_kalt_nachher": float(neu[kalt].abs().mean()) if kalt.sum() else None,
                       "fehler_kalt_vorher": float(d.res[kalt].mean()) if kalt.sum() else None,
                       "fehler_kalt_nachher": float(neu[kalt].mean()) if kalt.sum() else None,
                       "unter_ungünstig_kalt_vorher": float((d.res[kalt] < q_lage["sonst"]).mean()) if kalt.sum() else None}
    return {"stunden": out, "schwelle": ABEND_SCHWELLE}


# ---------------------------------------------------------------- Seite bauen
def soll_ist_tabelle(pruef, tage=7):
    """Gemessener Tiefstwert gegen die Vorschau, die am Abend davor (bis 18 Uhr) auf der Seite stand.
    Für Nächte vor dem Start der Seite (6.12.2026) wird die nachgerechnete Vortagesvorschau verwendet."""
    y = pruef["gemessen"].sort_index()
    y = y[y.index > y.index.max() - pd.Timedelta(days=tage)]
    pfad = os.path.join(DATEN, "verlauf.csv")
    V = pd.read_csv(pfad, parse_dates=["stand", "nacht"]) if os.path.exists(pfad) else pd.DataFrame(columns=["stand", "nacht"])
    p1 = pruef[1]
    zeilen = []
    for n, g in y.items():
        f = V[(V.nacht == n) & (V.stand <= n - pd.Timedelta(hours=6))].sort_values("stand")
        if len(f):
            r = f.iloc[-1]
            zeilen.append({"n": n.strftime("%Y-%m-%d"), "g": round(g, 1), "v": round(float(r.tmin), 1), "u": round(float(r.unguenstig), 1),
                           "d2": round(float(r.d2), 1), "ar": None if pd.isna(r.arome) else round(float(r.arome), 1), "live": True})
        elif n in p1.index and not p1.loc[n].isna().any():
            r = p1.loc[n]
            zeilen.append({"n": n.strftime("%Y-%m-%d"), "g": round(g, 1), "v": round(r.vorschau, 1), "u": None,
                           "d2": round(r.d2, 1), "ar": None, "live": False})
    return zeilen


def seite_bauen(ergebnis, pruef):
    soll_ist = soll_ist_tabelle(pruef)
    frost = []
    daten = dict(ergebnis, soll_ist=soll_ist, frost=frost, lat=LAT, lon=LON)
    vorlage = open(os.path.join(ROOT, "web", "vorlage.html"), encoding="utf-8").read()
    import hashlib
    roh = vorlage + json.dumps(daten, sort_keys=True, ensure_ascii=False)
    daten["version"] = hashlib.sha1(roh.encode("utf-8")).hexdigest()[:12]
    html = vorlage.replace("/*DATEN*/null", json.dumps(daten, separators=(",", ":"), ensure_ascii=False))
    os.makedirs(os.path.join(ROOT, "site"), exist_ok=True)
    open(os.path.join(ROOT, "site", "index.html"), "w", encoding="utf-8").write(html)
    open(os.path.join(ROOT, "site", "version.txt"), "w").write(daten["version"])
    json.dump(daten, open(os.path.join(ROOT, "site", "korrektur.json"), "w"), indent=1, ensure_ascii=False)

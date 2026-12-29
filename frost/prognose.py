"""Aktuelle Vorschau berechnen (läuft alle 3 Stunden).

1. Neueste Rechnungen von ICON-D2, ICON-EU, ECMWF, AROME und Ensemble holen
2. Im eigenen Archiv daten/sammlung/ speichern (daraus lernt das System später)
3. Mit der gelernten Korrektur (site/korrektur.json) die Vorschau rechnen
4. site/vorschau.json schreiben – die Seite liest diese Datei
"""
import json, os
from datetime import datetime
import numpy as np, pandas as pd
from . import quellen

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SAMMLUNG = os.path.join(ROOT, "daten", "sammlung")
SITE = os.path.join(ROOT, "site")


def speichern(daten):
    for k, (start, df) in daten.items():
        ordner = os.path.join(SAMMLUNG, k, f"{start:%Y-%m}")
        os.makedirs(ordner, exist_ok=True)
        df.round(2).to_csv(os.path.join(ordner, f"{start:%Y-%m-%dT%H}.csv"), index_label="zeit")


def _lin(coef, intercept, f):
    s = intercept
    for k, c in coef.items():
        v = f.get(k)
        if v is None or not np.isfinite(v):
            return None
        s += c * v
    return float(s)


def _doy(t):
    d = t.dayofyear
    return np.sin(2 * np.pi * d / 365), np.cos(2 * np.pi * d / 365)


ABEND_MAX_WAERMER = 1.0   # nach oben höchstens 1 °C korrigieren (Vorsicht geht vor)


def abendkorrektur(p, q, kurve, a, jetzt, mess, ab):
    """Laufende Nacht: gemessene Abweichung am TL0189 gegen die Stundenkurve -> Tiefstwert und ungünstiger Fall.
    kurve: Stundenkurve der Nacht, bereits an p angeglichen. mess: 15-Minuten-Messwerte (Ortszeit)."""
    if mess is None or not len(mess) or not ab or not ab.get("stunden"):
        return p, q, None
    st = ab["stunden"]
    for zurueck in range(0, 3):
        t = (jetzt - pd.Timedelta(minutes=30)).floor("h") - pd.Timedelta(hours=zurueck)
        if t < a + pd.Timedelta(hours=1) or t not in kurve.index or not np.isfinite(kurve[t]):
            continue
        fenster = mess[(mess.index > t - pd.Timedelta(minutes=30)) & (mess.index <= t + pd.Timedelta(minutes=30))]
        if len(fenster) < 3:
            continue
        h = str(t.hour) if str(t.hour) in st else ("4" if 5 <= t.hour <= 12 and "4" in st else None)
        if h is None:
            return p, q, None
        dev = float(fenster.mean() - kurve[t])
        bisher = float(mess[(mess.index >= a) & (mess.index <= jetzt)].min())
        neu = min(p + min(st[h]["faktor"] * dev, ABEND_MAX_WAERMER), bisher)
        q_neu = q
        if dev < ab["schwelle"] and st[h].get("q05_kalt") is not None:
            q_neu = min(q, st[h]["q05_kalt"])
        info = dict(stunde=t.strftime("%H:%M"), abweichung=round(dev, 1), vorher=round(p, 1),
                    korrektur=round(neu - p, 1), bisher_min=round(bisher, 1))
        return neu, q_neu, info
    return p, q, None


def rechnen(daten, korr, jetzt=None, mess=None):
    jetzt = jetzt if jetzt is not None else pd.Timestamp.now(tz=quellen.TZ).tz_localize(None)
    d2 = daten.get("d2", (None, pd.DataFrame()))[1]
    eu = daten["eu"][1]
    ec = daten["ec"][1]
    arome = daten.get("arome", (None, pd.DataFrame()))[1]
    ens = daten.get("ens", (None, pd.DataFrame()))[1]
    zeiten = eu.index.union(ec.index)
    zeiten = zeiten[(zeiten >= jetzt.floor("h") - pd.Timedelta(hours=6)) & (zeiten <= jetzt + pd.Timedelta(hours=72))]
    H = pd.DataFrame(index=zeiten)
    H["eu"] = eu.t2m.reindex(zeiten)
    H["d2"] = d2.t2m.reindex(zeiten) if len(d2) else np.nan
    H["d2"] = H.d2.fillna(H.eu)
    H["ec"] = ec.t2m.reindex(zeiten)
    H["cloud"] = eu.cloud.reindex(zeiten)
    H["wind"] = eu.wind.reindex(zeiten)
    H["td"] = eu.td.reindex(zeiten)
    H["arome"] = arome.t2m.reindex(zeiten) if len(arome) else np.nan
    H["ens10"] = ens.t2m_p10.reindex(zeiten) if len(ens) else np.nan
    H["cloud_arome"] = arome.cloud.reindex(zeiten) if len(arome) else np.nan

    # stündliche Kurve
    st = korr["stuendlich"]
    kurve = []
    for t, r in H.iterrows():
        nacht = 1.0 if (t.hour >= 19 or t.hour <= 7) else 0.0
        s, c = _doy(t)
        f = dict(d2=r.d2, eu=r.eu, ec=r.ec, cloud=r.cloud, wind=r.wind,
                 ccn=(100 - r.cloud) / 100 * np.exp(-r.wind / 10) * nacht,
                 hs=np.sin(2 * np.pi * t.hour / 24), hc=np.cos(2 * np.pi * t.hour / 24), s=s, c=c)
        kurve.append(_lin(st["coef"], st["intercept"], f))
    H["kurve"] = pd.Series(kurve, index=H.index, dtype=float)
    H["unten"] = H["kurve"]

    naechte = []
    for k in range(4):
        D = jetzt.normalize() + pd.Timedelta(days=k)
        a, b = D - pd.Timedelta(hours=6), D + pd.Timedelta(hours=9)
        if b < jetzt:
            continue
        w = H[(H.index >= a) & (H.index <= b)]
        if w.d2.count() < 14 or w.ec.count() < 14:
            continue
        vorlauf = int(max(0, min(2, (D + pd.Timedelta(hours=6) - jetzt).total_seconds() // 86400)))
        L = korr["vorlauf"][str(vorlauf)] if str(vorlauf) in korr["vorlauf"] else korr["vorlauf"][vorlauf]
        s, c = _doy(D)
        f = dict(d2=w.d2.min(), ec=w.ec.min(), td=w.td.min(), cloud=w.cloud.mean(), wind=w.wind.mean(), s=s, c=c)
        f["clearcalm"] = (100 - f["cloud"]) / 100 * np.exp(-f["wind"] / 10)
        p = _lin(L["coef"], L["intercept"], f)
        if p is None:
            continue
        klar = f["clearcalm"] > L["klar_schwelle"]
        luecke = (not klar) and bool((w.cloud.min() < L.get("luecke_wolken", -1)) and (w.wind.min() < L.get("luecke_wind", -1)))
        ql = L.get("q05_lage")
        if ql:
            q = (ql["klar_kalt"] if (klar and p < L["kalt_schwelle"]) else ql["klar"] if klar
                 else ql["luecke"] if (luecke and "luecke" in ql) else ql["sonst"])
        else:
            q = L["q05_klar"] if klar else L["q05_sonst"]
        n = len(w)
        abend = None
        if vorlauf == 0:
            g0 = np.array([min(1, (j + 1) / 3, (n - j) / 3) for j in range(n)])
            p, q, abend = abendkorrektur(p, q, w.kurve + (p - w.kurve.min()) * g0, a, jetzt, mess, korr.get("abend"))
        # Kurve in der Nacht an die vorhergesagte Tiefsttemperatur angleichen (weich an den Rändern)
        delta = p - w.kurve.min()
        for j, t in enumerate(w.index):
            g = min(1, (j + 1) / 3, (n - j) / 3)
            H.loc[t, "kurve"] = H.loc[t, "kurve"] + delta * g
            H.loc[t, "unten"] = H.loc[t, "kurve"] + q * g
        w = H[(H.index >= a) & (H.index <= b)]
        naechte.append(dict(
            nacht=D.strftime("%Y-%m-%d"), vorlauf=vorlauf, tmin=round(p, 1), unguenstig=round(p + q, 1),
            strahlung=bool(klar), luecke=bool(luecke), abend=abend, kalt=bool(klar and p < L.get("kalt_schwelle", -99)), d2=round(f["d2"], 1), ec=round(f["ec"], 1),
            arome=None if w.arome.count() < 10 else round(w.arome.min(), 1),
            ens10=None if w.ens10.count() < 10 else round(w.ens10.min(), 1),
            unter0=int((w.kurve < 0).sum()), unter1=int((w.kurve < -1).sum()), unter2=int((w.kurve < -2).sum()),
            ab0=next((t.strftime("%H:%M") for t, v in w.kurve.items() if v < 0), None),
            bis0=next((t.strftime("%H:%M") for t, v in list(w.kurve.items())[::-1] if v < 0), None),
            tmin_zeit=w.kurve.idxmin().strftime("%H:%M"),
            wolken=round(float(f["cloud"])), wind=round(float(f["wind"]), 1),
            wolken_arome=None if w.cloud_arome.count() < 10 else round(float(w.cloud_arome.mean()))))
    rec = lambda s: [None if not np.isfinite(v) else round(float(v), 1) for v in s]
    return dict(
        stand=jetzt.strftime("%Y-%m-%dT%H:%M"),
        rechnungen={k: f"{v[0]:%Y-%m-%dT%H:%M}" for k, v in daten.items()},
        naechte=naechte[:3],
        stunden=dict(zeit=[t.strftime("%Y-%m-%dT%H:%M") for t in H.index], vorschau=rec(H.kurve),
                     unten=rec(H.unten), d2=rec(H.d2), arome=rec(H.arome),
                     wolken=rec(H.cloud), wind=rec(H.wind)))


def laufen():
    print("Wetterdaten holen …")
    daten = quellen.alle()
    if "eu" not in daten or "ec" not in daten:
        # kein Fehler-Mail: beim nächsten stündlichen Lauf wird es wieder versucht, die Seite warnt bei alter Vorschau
        print("::warning::ICON-EU oder ECMWF gerade nicht erreichbar – Vorschau bleibt auf dem letzten Stand.")
        return None
    speichern({k: v for k, v in daten.items() if k not in quellen.ERSATZ})
    korr = json.load(open(os.path.join(SITE, "korrektur.json"), encoding="utf-8"))
    from . import mysens
    d = mysens.lesen("MS-TL0189")
    mess = d["air_temperature"].dropna() if len(d) and "air_temperature" in d else None
    v = rechnen(daten, korr, mess=mess)
    v["messung"] = messung()
    json.dump(v, open(os.path.join(SITE, "vorschau.json"), "w", encoding="utf-8"), ensure_ascii=False)
    verlauf_speichern(v)
    for n in v["naechte"]:
        print(f"  Nacht auf {n['nacht']}: {n['tmin']:+.1f} °C (ungünstig {n['unguenstig']:+.1f}), ICON-D2 {n['d2']:+.1f}")
    return v


def messung(sensor="MS-TL0189", stunden=40):
    """Gemessene 15-Minuten-Werte des Referenzsensors (über die mySens-Schnittstelle) für die Grafik."""
    from . import mysens
    d = mysens.lesen(sensor)
    if not len(d) or "air_temperature" not in d:
        return None
    jetzt = pd.Timestamp.now(tz=quellen.TZ).tz_localize(None)
    d = d[d.index >= jetzt - pd.Timedelta(hours=stunden)]["air_temperature"].dropna()
    if not len(d):
        return None
    return dict(sensor=sensor, zeit=[t.strftime("%Y-%m-%dT%H:%M") for t in d.index], t=[round(float(x), 1) for x in d])


VERLAUF = os.path.join(ROOT, "daten", "verlauf.csv")
SPALTEN = ["stand", "nacht", "vorlauf", "tmin", "unguenstig", "d2", "ec", "arome", "ens10", "strahlung", "wolken", "wind",
           "abend_abweichung", "abend_korrektur"]


def verlauf_speichern(v):
    """Jede ausgegebene Vorschau festhalten – daraus entsteht der echte Soll-Ist-Vergleich."""
    zeilen = []
    for n in v["naechte"]:
        z = dict(stand=v["stand"], **{k: n.get(k) for k in SPALTEN[1:]})
        ab = n.get("abend") or {}
        z["abend_abweichung"], z["abend_korrektur"] = ab.get("abweichung"), ab.get("korrektur")
        zeilen.append(z)
    neu = pd.DataFrame(zeilen, columns=SPALTEN)
    if os.path.exists(VERLAUF):
        with open(VERLAUF, encoding="utf-8") as fh:
            kopf = fh.readline().strip().split(",")
        if kopf != SPALTEN:   # neue Spalten: Datei einmal mit allen Spalten neu schreiben
            alt = pd.read_csv(VERLAUF)
            pd.concat([alt.reindex(columns=SPALTEN), neu]).to_csv(VERLAUF, index=False)
            return
    neu.to_csv(VERLAUF, mode="a", header=not os.path.exists(VERLAUF), index=False)

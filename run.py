"""Alles in einem Schritt: python run.py
   1. Korrektur aus Sensordaten + Modellarchiv lernen und prüfen (site/korrektur.json, site/index.html)
   2. Neueste Modellrechnungen holen, im Archiv speichern, Vorschau rechnen (site/vorschau.json)
   Nur lernen:  python run.py --nur-lernen
"""
import sys
from frost import system

print("1/2 Korrektur lernen und prüfen …")
erg, pruef = system.lernen()
for v, L in erg["vorlauf"].items():
    print(f"  Vorlauf {v}: Frostnächte Ø {L['mae_frost']:.2f} °C (ICON-D2 {L['mae_frost_d2']:.2f}), {L['n']} Nächte")
system.seite_bauen(erg, pruef)
if "--nur-lernen" not in sys.argv:
    from frost import prognose
    print("2/2 Vorschau rechnen …")
    prognose.laufen()
print("fertig")

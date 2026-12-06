"""Alles in einem Schritt: python run.py   (ohne Internet: python run.py --offline)"""
import sys
from frost import system

if "--offline" not in sys.argv:
    print("1/3 Modellarchiv aktualisieren …")
    system.archiv_aktualisieren()
print("2/3 Korrektur lernen und prüfen …")
erg, pruef = system.lernen()
for v, L in erg["vorlauf"].items():
    print(f"  Vorlauf {v}: Frühjahr Ø {L['mae_fj']:.2f} °C (ICON-D2 {L['mae_fj_d2']:.2f}), "
          f"Frostnächte Ø {L['mae_frost']:.2f} °C (ICON-D2 {L['mae_frost_d2']:.2f}), {L['n']} Nächte")
print("3/3 Seite bauen …")
system.seite_bauen(erg, pruef)
print("fertig: site/index.html")

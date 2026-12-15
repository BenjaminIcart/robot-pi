"""Recherche l'avant grâce aux aimants, se centre précisément et s'arrête."""
from time import sleep
from moteur import Moteur

MAINTIEN = True      # True = moteur bloqué en position, False = relâché à la fin

m = Moteur()
try:
    if not m.calibrer():
        raise SystemExit("❌ Centrage impossible")
    if MAINTIEN:
        print("Position maintenue (Ctrl+C pour relâcher)")
        while True:
            sleep(1)
except KeyboardInterrupt:
    print("Arrêt")
finally:
    m.desactiver()

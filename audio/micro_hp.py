"""Micro du Pi -> haut-parleur en direct, avec anti-Larsen
(bande voix, porte de bruit, léger décalage de hauteur, limiteur)."""
import subprocess

MICRO    = "plughw:CARD=Audio,DEV=0"
HP       = "plughw:CARD=MAX98357A,DEV=0"
GAIN_DB  = 15         # commence bas, monte petit à petit
SEUIL    = -45        # porte de bruit : en dessous (dB), le son est coupé
DECALAGE = 40         # décalage de hauteur en cents (30-60, casse la boucle)
BUFFER   = 1024

cmd = [
    "sox", "-q", "--buffer", str(BUFFER),
    "-t", "alsa", MICRO,
    "-t", "alsa", HP,
    "sinc", "300-3400",
    "compand", ".05,.2", f"-inf,{SEUIL - 0.1},-inf,{SEUIL},{SEUIL}", "0", "-90", ".1",
    "pitch", str(DECALAGE),
    "gain", "-l", str(GAIN_DB),
]

print(f"🎙️ → 🔊 gain +{GAIN_DB} dB, porte {SEUIL} dB (Ctrl+C pour arrêter)")
try:
    subprocess.run(cmd)
except KeyboardInterrupt:
    print("Arrêt")

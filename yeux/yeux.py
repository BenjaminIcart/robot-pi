"""Yeux LED : chaque œil (2 LED) fait un fondu enchaîné continu en PWM."""
from gpiozero import PWMLED
from time import sleep, monotonic
import math

# vitesse = tours par seconde | sens -1 = rotation inversée (effet miroir)
YEUX = [
    {"nom": "gauche", "pins": (5, 6),   "vitesse": 0.8, "sens": +1},  # broches 29, 31
    {"nom": "droit",  "pins": (16, 26), "vitesse": 0.8, "sens": -1},  # broches 36, 37
]

FREQ_PWM = 400      # Hz, évite le scintillement
LUM_MAX  = 1.0      # luminosité max (0 à 1)
LUM_MIN  = 0.02     # luminosité mini (0 = éteint complètement)
GAMMA    = 2.2      # correction pour un fondu naturel à l'œil
TICK     = 0.01     # rafraîchissement (100 fois par seconde)

for y in YEUX:
    y["leds"] = [PWMLED(p, frequency=FREQ_PWM) for p in y["pins"]]


def lum(x):
    return LUM_MIN + (LUM_MAX - LUM_MIN) * (x ** GAMMA)


t0 = monotonic()
try:
    print("Yeux en rotation (Ctrl+C pour arrêter)")
    while True:
        t = monotonic() - t0
        for y in YEUX:
            a = 2 * math.pi * y["vitesse"] * t * y["sens"]
            y["leds"][0].value = lum(0.5 + 0.5 * math.sin(a))
            y["leds"][1].value = lum(0.5 + 0.5 * math.sin(a + math.pi))
        sleep(TICK)
except KeyboardInterrupt:
    print("Arrêt")
finally:
    for y in YEUX:
        for led in y["leds"]:
            led.off()
            led.close()

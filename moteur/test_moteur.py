"""Test minimal : fait un tour dans un sens puis un tour dans l'autre."""
from gpiozero import OutputDevice
from time import sleep

STEP = OutputDevice(27)                      # broche 13
DIR  = OutputDevice(23)                      # broche 16
EN   = OutputDevice(24, active_high=False)   # broche 18

EN.on()
try:
    for sens in (True, False):
        DIR.value = sens
        print("Sens :", sens)
        for _ in range(1600):                # 1 tour en 1/8 de pas
            STEP.on();  sleep(0.001)
            STEP.off(); sleep(0.001)
        sleep(0.5)
finally:
    EN.off()

"""Diagnostic du TMC2209 par UART : détection, erreurs, test des fils EN/STEP/DIR.
Câblage en plus : broche 8 (TX) -> 1 kΩ -> PDN_UART, broche 10 (RX) -> PDN_UART.
L'alim moteur (VM) doit être allumée."""
import serial, time
from gpiozero import OutputDevice

STEP = OutputDevice(27)                      # broche 13
DIR  = OutputDevice(23)                      # broche 16
EN   = OutputDevice(24, active_high=False)   # broche 18

ser = serial.Serial("/dev/serial0", 115200, timeout=0.1)
ADDR = 0


def crc8(data):
    crc = 0
    for b in data:
        for _ in range(8):
            crc = ((crc << 1) ^ 0x07) & 0xFF if (crc >> 7) ^ (b & 1) else (crc << 1) & 0xFF
            b >>= 1
    return crc


def lire(reg):
    d = [0x05, ADDR, reg]
    ser.reset_input_buffer()
    ser.write(bytes(d + [crc8(d)]))
    r = ser.read(12)
    if len(r) == 12:
        r = r[4:]                            # retire l'écho
    if len(r) < 8 or crc8(r[:7]) != r[7]:
        return None
    return int.from_bytes(r[3:7], "big")


def ecrire(reg, val):
    d = [0x05, ADDR, reg | 0x80] + list(val.to_bytes(4, "big"))
    ser.reset_input_buffer()
    ser.write(bytes(d + [crc8(d)]))
    ser.read(8)                              # écho


def bit(v, n):
    return (v >> n) & 1


# --- 1. Détection ---
print("=== Détection ===")
ioin = lire(0x06)
if ioin is None:
    print("❌ Aucune réponse du driver")
    print("   → vérifie : alim VM allumée, broches 8/10 → PDN_UART, résistance 1 kΩ, UART activé")
    raise SystemExit
version = ioin >> 24
print(f"✅ Driver détecté, version 0x{version:02X}", "(TMC2209)" if version == 0x21 else "(⚠️ inattendu)")

# --- 2. État et erreurs ---
print("\n=== État ===")
gstat = lire(0x01)
drv   = lire(0x6F)
if gstat is not None:
    if bit(gstat, 0): print("ℹ️ reset depuis la dernière lecture (normal au démarrage)")
    if bit(gstat, 1): print("❌ drv_err : le driver s'est coupé (surchauffe ou court-circuit)")
    if bit(gstat, 2): print("❌ uv_cp : tension VM trop faible")
if drv is not None:
    erreurs = {0: "pré-alerte surchauffe", 1: "SURCHAUFFE",
               2: "court-circuit GND bobine A", 3: "court-circuit GND bobine B",
               4: "court-circuit VM bobine A", 5: "court-circuit VM bobine B"}
    trouve = [txt for n, txt in erreurs.items() if bit(drv, n)]
    print("❌ " + ", ".join(trouve) if trouve else "✅ aucune erreur")
    print(f"   courant actuel : {(drv >> 16) & 0x1F}/31 | à l'arrêt : {'oui' if bit(drv, 31) else 'non'}")
ecrire(0x01, 0x07)                           # efface les drapeaux GSTAT

# --- 3. Test des fils ---
print("\n=== Test des fils ===")
BROCHES = {"EN": 18, "STEP": 13, "DIR": 16}


def test(nom, sortie, n_bit, inverse=False):
    res = []
    for etat in (False, True):
        sortie.value = etat
        time.sleep(0.05)
        v = lire(0x06)
        if v is None:
            print(f"   {nom} : pas de réponse")
            return
        attendu = int(not etat) if inverse else int(etat)
        res.append(bit(v, n_bit) == attendu)
    ok = all(res)
    print(f"{'✅' if ok else '❌'} {nom} (broche {BROCHES[nom]})"
          + ("" if ok else " : le driver ne voit pas le changement → fil à vérifier"))
    sortie.off()


test("EN",   EN,   0, inverse=True)   # EN actif = broche à 0
test("STEP", STEP, 7)
test("DIR",  DIR,  9)

EN.off()
ser.close()

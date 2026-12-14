"""Recherche l'avant (1 aimant) grâce aux 2 capteurs, se centre précisément et s'arrête.
Capteur AVANT sur GPIO17 (aimant seul), capteur ARRIERE sur GPIO22 (3 aimants)."""
from gpiozero import OutputDevice, Button
from time import sleep

# --- Broches ---
STEP = OutputDevice(27)              # broche 13
DIR  = OutputDevice(23)              # broche 16
EN   = OutputDevice(24, active_high=False)  # broche 18

# --- Réglages ---
MICROPAS     = 8
PAS_PAR_TOUR = 200 * MICROPAS        # 1600


def deg(a):                          # degrés -> pas
    return round(PAS_PAR_TOUR * a / 360)


PAS_ANGLE    = deg(45)               # amplitude des passages de mesure (±45°)
RECHERCHE    = [15, 30, 50, 70, 90]  # balayages de recherche (°), max ±90 à cause de la fente
MAINTIEN     = True                  # True = moteur bloqué en position, False = relâché à la fin

DELAI_MIN    = 0.0006
DELAI_MAX    = 0.002
RAMPE        = 80
DELAI_HOMING = 0.002
ANTI_REBOND  = 3

SENS_PLUS  = True
SENS_MOINS = not SENS_PLUS

pos = 0                              # position en pas (0 = centre avant une fois trouvé)


# --- Capteurs ---
class Capteur:
    def __init__(self, gpio, nom):
        self.btn = Button(gpio, pull_up=True)
        self.nom = nom
        self.vus = []                # (début, fin, complet)
        self.demarrer(0)

    def demarrer(self, p):
        self.etat = self.btn.is_pressed
        self.cpt = 0
        self.debut = p if self.etat else None
        self.partiel = self.etat

    def lire(self, p, s):
        brut = self.btn.is_pressed
        if brut == self.etat:
            self.cpt = 0
            return False
        self.cpt += 1
        if self.cpt < ANTI_REBOND:
            return False
        self.etat, self.cpt = brut, 0
        bord = p - s * (ANTI_REBOND - 1)
        if brut:
            self.debut, self.partiel = bord, False
            return True
        if self.debut is not None:
            self.vus.append((min(self.debut, bord), max(self.debut, bord), not self.partiel))
        self.debut = None
        return False

    def finir(self, p):
        if self.etat and self.debut is not None:
            self.vus.append((min(self.debut, p), max(self.debut, p), False))
        self.debut = None

    def complets(self):
        return [(a, b) for a, b, ok in self.vus if ok]


AVANT   = Capteur(17, "AVANT")       # broche 11
ARRIERE = Capteur(22, "ARRIERE")     # broche 15
CAPTEURS = (AVANT, ARRIERE)


# --- Moteur ---
def pas(delai):
    STEP.on();  sleep(delai)
    STEP.off(); sleep(delai)


def delai_rampe(fait, restant):
    k = min(fait, restant, RAMPE) / RAMPE
    return DELAI_MAX - (DELAI_MAX - DELAI_MIN) * k


def aller_vers(cible, lent=False, stop=None):
    global pos
    n = abs(cible - pos)
    if n == 0:
        return
    s = 1 if cible > pos else -1
    DIR.value = SENS_PLUS if s > 0 else SENS_MOINS
    for c in CAPTEURS:
        c.demarrer(pos)
    for i in range(n):
        pas(DELAI_HOMING if lent else delai_rampe(i, n - i))
        pos += s
        for c in CAPTEURS:
            if c.lire(pos, s):
                print(f"   capteur {c.nom} : aimant détecté")
        if stop and stop():
            break
    for c in CAPTEURS:
        c.finir(pos)


# --- Recherche : allers-retours de plus en plus larges ---
def recherche():
    global pos
    for c in CAPTEURS:
        c.vus = []
    origine = pos
    print(f"   état capteurs : AVANT={AVANT.btn.is_pressed} ARRIERE={ARRIERE.btn.is_pressed}")
    trouve = lambda: len(AVANT.complets()) > 0
    for amp in RECHERCHE:
        print(f"   balayage ±{amp}°")
        for cible in (origine + deg(amp), origine - deg(amp)):
            aller_vers(cible, lent=True, stop=trouve)
            if trouve():
                a, b = AVANT.complets()[0]
                pos -= round((a + b) / 2)        # 0 = centre de l'aimant avant
                print(f"   ✅ avant trouvé (largeur {b - a} pas)")
                aller_vers(-PAS_ANGLE)           # se place à -45°
                return True
    return False


# --- Centrage précis (moyenne des 2 sens pour annuler le retard des capteurs) ---
def centrage_precis():
    global pos
    av_c, ar_c = [], []
    for cible, nom in ((+PAS_ANGLE, "→"), (-PAS_ANGLE, "←")):
        for c in CAPTEURS:
            c.vus = []
        aller_vers(cible, lent=True)
        av = AVANT.complets()
        ar = sorted(ARRIERE.complets())
        if av:
            ca = (av[0][0] + av[0][1]) / 2
            av_c.append(ca)
            print(f"   {nom} avant : centre {ca:+.1f} pas")
        if len(ar) == 3:
            cr = (ar[1][0] + ar[1][1]) / 2          # aimant arrière du milieu
            ar_c.append(cr)
            print(f"   {nom} arrière : centre {cr:+.1f} pas")
        else:
            print(f"   {nom} arrière : {len(ar)} aimant(s) vus, ignoré")
    if not av_c and not ar_c:
        return False
    moy_av = sum(av_c) / len(av_c) if av_c else None
    moy_ar = sum(ar_c) / len(ar_c) if ar_c else None
    centres = [m for m in (moy_av, moy_ar) if m is not None]
    c = sum(centres) / len(centres)
    if moy_av is not None and moy_ar is not None:
        ecart = abs(moy_av - moy_ar)
        print(f"   avant {moy_av:+.1f} | arrière {moy_ar:+.1f} | écart {ecart:.1f} pas ({ecart * 360 / PAS_PAR_TOUR:.1f}°)")
        if ecart > 8:
            print("   ⚠️ capteurs avant/arrière pas tout à fait alignés à 180°")
    print(f"   centre final {c:+.1f} pas")
    pos -= round(c)
    aller_vers(0, lent=True)
    return True


# --- Programme ---
EN.on()
try:
    print("Recherche de l'avant...")
    if not recherche():
        raise SystemExit("❌ Avant non trouvé")
    print("Centrage précis...")
    if not centrage_precis():
        raise SystemExit("❌ Centrage impossible")
    print("✅ Moteur centré et arrêté")

    if MAINTIEN:
        print("Position maintenue (Ctrl+C pour relâcher)")
        while True:
            sleep(1)

except KeyboardInterrupt:
    print("Arrêt")
finally:
    EN.off()

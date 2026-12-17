"""Module moteur : tête rotative NEMA 17 + TMC2209, calibrage sur les aimants.

Utilisé par moteur/centrage.py et agent/client.py.
Capteur AVANT sur GPIO17 (aimant seul), capteur ARRIERE sur GPIO22 (3 aimants).
"""
import threading
from time import sleep
from gpiozero import OutputDevice, Button

# --- Broches ---
PIN_STEP, PIN_DIR, PIN_EN = 27, 23, 24      # broches 13, 16, 18
PIN_AVANT, PIN_ARRIERE = 17, 22             # broches 11, 15

# --- Réglages ---
MICROPAS     = 8
PAS_PAR_TOUR = 200 * MICROPAS               # 1600
LIMITE_DEG   = 80                           # butée logicielle (la fente autorise ~±90°)
RECHERCHE    = [15, 30, 50, 70, 90]         # balayages de recherche (°)
DELAI_MIN    = 0.0006
DELAI_MAX    = 0.002
RAMPE        = 80
DELAI_HOMING = 0.002
ANTI_REBOND  = 3
SENS_PLUS    = True                         # inverse si "droite" tourne à gauche


def deg(a):
    return round(PAS_PAR_TOUR * a / 360)


PAS_ANGLE = deg(45)                         # passages de mesure du centrage (±45°)


class Capteur:
    def __init__(self, gpio, nom):
        self.btn = Button(gpio, pull_up=True)
        self.nom = nom
        self.vus = []                       # (début, fin, complet)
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


class Moteur:
    def __init__(self, log=print):
        self.log = log
        self.STEP = OutputDevice(PIN_STEP)
        self.DIR = OutputDevice(PIN_DIR)
        self.EN = OutputDevice(PIN_EN, active_high=False)
        self.avant = Capteur(PIN_AVANT, "AVANT")
        self.arriere = Capteur(PIN_ARRIERE, "ARRIERE")
        self.capteurs = (self.avant, self.arriere)
        self.pos = 0                         # en pas, 0 = centre avant une fois calibré
        self.calibre = False
        self.verrou = threading.Lock()

    # ---------- état ----------
    def angle(self):
        return self.pos * 360 / PAS_PAR_TOUR

    def occupe(self):
        return self.verrou.locked()

    def activer(self):
        self.EN.on()

    def desactiver(self):
        self.EN.off()

    # ---------- bas niveau ----------
    def _pas(self, delai):
        self.STEP.on();  sleep(delai)
        self.STEP.off(); sleep(delai)

    @staticmethod
    def _delai_rampe(fait, restant):
        k = min(fait, restant, RAMPE) / RAMPE
        return DELAI_MAX - (DELAI_MAX - DELAI_MIN) * k

    def _aller_vers(self, cible, lent=False, stop=None, verbeux=False):
        n = abs(cible - self.pos)
        if n == 0:
            return
        s = 1 if cible > self.pos else -1
        self.DIR.value = SENS_PLUS if s > 0 else not SENS_PLUS
        for c in self.capteurs:
            c.demarrer(self.pos)
        for i in range(n):
            self._pas(DELAI_HOMING if lent else self._delai_rampe(i, n - i))
            self.pos += s
            for c in self.capteurs:
                if c.lire(self.pos, s) and verbeux:
                    self.log(f"   capteur {c.nom} : aimant détecté")
            if stop and stop():
                break
        for c in self.capteurs:
            c.finir(self.pos)

    # ---------- calibrage ----------
    def _recherche(self):
        for c in self.capteurs:
            c.vus = []
        origine = self.pos
        trouve = lambda: len(self.avant.complets()) > 0
        for amp in RECHERCHE:
            self.log(f"   balayage ±{amp}°")
            for cible in (origine + deg(amp), origine - deg(amp)):
                self._aller_vers(cible, lent=True, stop=trouve, verbeux=True)
                if trouve():
                    a, b = self.avant.complets()[0]
                    self.pos -= round((a + b) / 2)
                    self.log(f"   avant trouvé (largeur {b - a} pas)")
                    self._aller_vers(-PAS_ANGLE)
                    return True
        return False

    def _centrage_precis(self):
        av_c, ar_c = [], []
        for cible, nom in ((+PAS_ANGLE, "→"), (-PAS_ANGLE, "←")):
            for c in self.capteurs:
                c.vus = []
            self._aller_vers(cible, lent=True)
            av = self.avant.complets()
            ar = sorted(self.arriere.complets())
            if av:
                av_c.append((av[0][0] + av[0][1]) / 2)
            if len(ar) == 3:
                ar_c.append((ar[1][0] + ar[1][1]) / 2)     # aimant arrière du milieu
            self.log(f"   {nom} avant : {len(av)} aimant | arrière : {len(ar)} aimant(s)")
        if not av_c and not ar_c:
            return False
        moy_av = sum(av_c) / len(av_c) if av_c else None
        moy_ar = sum(ar_c) / len(ar_c) if ar_c else None
        centres = [m for m in (moy_av, moy_ar) if m is not None]
        c = sum(centres) / len(centres)
        if moy_av is not None and moy_ar is not None:
            ecart = abs(moy_av - moy_ar)
            self.log(f"   écart avant/arrière : {ecart:.1f} pas ({ecart * 360 / PAS_PAR_TOUR:.1f}°)")
        self.pos -= round(c)
        self._aller_vers(0, lent=True)
        return True

    def calibrer(self):
        """Trouve l'avant, se centre précisément. Retourne True/False, ou None si occupé."""
        if not self.verrou.acquire(blocking=False):
            return None
        try:
            self.calibre = False
            self.activer()
            self.log("🧭 Calibrage : recherche de l'avant...")
            ok = self._recherche() and self._centrage_precis()
            self.calibre = ok
            self.log("✅ Moteur calibré et centré" if ok else "❌ Calibrage raté (aimant avant non trouvé)")
            return ok
        finally:
            self.verrou.release()

    # ---------- déplacement ----------
    def aller_angle(self, angle, doux=False):
        """Va à un angle (°) par rapport au centre, limité à ±LIMITE_DEG. False si occupé.
        doux=True : mouvement lent et régulier (gestes naturels)."""
        if not self.calibre:
            return False
        angle = max(-LIMITE_DEG, min(LIMITE_DEG, angle))
        if not self.verrou.acquire(blocking=False):
            return False
        try:
            self.activer()
            self._aller_vers(deg(angle), lent=doux)
            return True
        finally:
            self.verrou.release()

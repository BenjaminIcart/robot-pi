"""Client du robot : relie le Pi (micro, haut-parleur, caméra, moteur, yeux) à l'agent LiveKit.

Page web (port 8090) :
- caméra en direct
- bouton "maintenir pour parler" + bouton physique optionnel (GPIO25, broche 22, vers GND)
- interrupteur du haut-parleur (pour les tests)
- commande du moteur + recalibrage
- conversation écrite
Au démarrage, le moteur se calibre tout seul sur les aimants.

Lancement :  ./agent/lancer.sh
"""
import asyncio, io, json, math, os, queue, re, socket, sys, threading, time

import numpy as np

from aiohttp import web
from dotenv import load_dotenv
from gpiozero import Button, PWMLED
from livekit import api, rtc

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(BASE, "..", "moteur"))
from moteur import Moteur, LIMITE_DEG   # noqa: E402
import musique                          # noqa: E402
import voix as voix_robot               # noqa: E402  (préréglages de voix, partagés avec agent.py)

load_dotenv(os.path.join(BASE, ".env.local"))


# ---------- Console : messages du client et de l'agent, affichés en direct sur la page ----------
JOURNAL_AGENT = os.path.join(BASE, "agent.log")   # écrit par lancer.sh (sortie de agent.py)
JOURNAL_TAILLE = 1500                              # lignes gardées en mémoire
ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")


class Journal:
    def __init__(self):
        import collections
        self.lignes = collections.deque(maxlen=JOURNAL_TAILLE)
        self.verrou = threading.Lock()
        self.abonne = None                 # fonction appelée pour chaque nouvelle ligne

    def ajouter(self, source, texte):
        for l in texte.splitlines():
            l = ANSI.sub("", l).rstrip()
            if not l.strip():
                continue
            e = {"s": source, "t": time.strftime("%H:%M:%S"), "l": l[:2000]}
            with self.verrou:
                self.lignes.append(e)
            if self.abonne:
                try:
                    self.abonne(e)
                except Exception:
                    pass

    def tout(self):
        with self.verrou:
            return list(self.lignes)

    def suivre_agent(self):
        """Lit agent.log en continu (comme tail -f), y compris s'il est recréé."""
        pos, reste, ident = 0, "", None
        while True:
            try:
                st = os.stat(JOURNAL_AGENT)
                if ident != st.st_ino or st.st_size < pos:     # nouveau fichier ou vidé
                    pos, reste, ident = 0, "", st.st_ino
                if st.st_size > pos:
                    with open(JOURNAL_AGENT, "r", errors="replace") as f:
                        f.seek(pos)
                        morceau = f.read(1 << 20)
                        pos = f.tell()
                    reste += morceau
                    if "\n" in reste:
                        complet, reste = reste.rsplit("\n", 1)
                        self.ajouter("agent", complet)
            except FileNotFoundError:
                pass
            except Exception:
                pass
            time.sleep(0.3)


class Copie:
    """Remplace sys.stdout / sys.stderr : écrit normalement ET envoie les lignes au journal."""
    def __init__(self, orig, journal):
        self.orig, self.journal, self.reste, self.verrou = orig, journal, "", threading.Lock()

    def write(self, texte):
        try:
            self.orig.write(texte)
        except Exception:
            pass
        with self.verrou:
            self.reste += texte
            if "\n" not in self.reste:
                return len(texte)
            complet, self.reste = self.reste.rsplit("\n", 1)
        self.journal.ajouter("client", complet)
        return len(texte)

    def flush(self):
        try:
            self.orig.flush()
        except Exception:
            pass

    def __getattr__(self, nom):
        return getattr(self.orig, nom)


journal = Journal()

MICRO       = "plughw:CARD=Audio,DEV=0"
HP          = "plughw:CARD=MAX98357A,DEV=0"
SALLE       = "robot-pi"
AGENT_NOM   = "droide"      # doit correspondre à agent_name dans agent.py
PORT_WEB    = 8090
PORT_WEB_HTTPS = 8091       # même page en HTTPS : nécessaire pour utiliser le micro du PC
CERTIFICAT  = (os.path.join(BASE, "..", "talkie", "cert.pem"), os.path.join(BASE, "..", "talkie", "key.pem"))
GAIN_MICRO  = 6             # dB après compression (monte si l'indicateur micro reste bas)
COMPRESSION = True          # remonte la voix faible sans remonter le bruit de fond
GAIN_MATERIEL = "100%"      # gain du micro dans ALSA, réglé au démarrage (None = ne pas toucher)
FIN_DELAI   = 0.4           # s d'enregistrement en plus après avoir relâché (fin de phrase)

# --- Mot-clé : dire "C-3PO", attendre le bip, parler ; la fin est détectée au silence ---
MOT_CLE_ACTIF   = True
MOT_CLE_NOM     = "C-3PO"
# Vosk entend "cé trois pé o" : on lui donne les façons possibles de l'écrire...
MOT_CLE_MOTS    = ["c", "c'est", "ces", "ses", "ce", "se", "trois", "p", "paix", "pet", "pé",
                   "o", "oh", "au", "aux", "eau", "haut"]
# ...puis on vérifie que les sons arrivent dans l'ordre ("cé" facultatif, parfois mal entendu)
MOT_CLE_REGEX   = re.compile(r"(?:\b(?:c|c'est|ces|ses|ce|se)\s+)?\btrois\s+(?:p|paix|pet|pe)\s+(?:o|oh|au|aux|eau|haut)\b")
MODELE_VOSK     = os.path.join(BASE, "..", "robot", "model")
IGNORER_SI_PARLE = True       # ignore le mot-clé pendant que le robot parle (évite qu'il se déclenche seul)

# --- Fin de phrase : Silero VAD (reconnaît la voix humaine, pas seulement le volume) ---
VAD_SILENCE       = 0.5       # s de silence pour que Silero signale la fin de la voix...
ATTENTE_FIN       = 0.5       # ...puis attente en plus avant de valider (reprise possible)
ATTENTE_FIN_DEBUT = 1.2       # attente en plus si on a encore peu parlé ("euh, dis-moi...")
VAD_SEUIL         = 0.5       # sensibilité (0-1) : plus haut = moins sensible au bruit
# Réglages de secours (détection au volume) si Silero n'est pas installé :
SILENCE_FIN       = 1.3       # s de silence = fin de la question (après une vraie phrase)
SILENCE_FIN_DEBUT = 2.0       # s de silence toléré quand on a encore peu parlé ("euh... alors...")
PAROLE_MIN        = 0.8       # s de parole en dessous desquelles on attend plus longtemps (ATTENTE_FIN_DEBUT)
ATTENTE_PAROLE    = 6.0       # s sans parole après le bip = annulation
DUREE_MAX         = 25.0      # s max d'une question
SEUIL_PAROLE_DB   = 10        # dB au-dessus du bruit pour DÉMARRER/compter de la parole
SEUIL_MAINTIEN_DB = 5         # dB au-dessus du bruit qui suffisent à dire "on parle encore"
                              # (fins de mots, voix qui baisse en fin de phrase)
BOUTON_GPIO = 25            # broche 22 ; None pour désactiver
RATE        = 48000
FRAME       = RATE // 100   # 10 ms
CAM_RES     = (640, 480)
CAM_FPS     = 15
CAM_FLIP_H  = 1             # miroir horizontal (0/1)
CAM_FLIP_V  = 1             # retournement vertical (0/1) ; les deux à 1 = rotation 180°
PAS_BOUTON  = 15            # degrés par appui sur ◀ / ▶
VOLUME_MAX  = 150           # % (au-delà de 100 %, la voix peut saturer)
FICHIER_REGLAGES = os.path.join(BASE, "reglages.json")
SONS        = os.path.join(BASE, "..", "sons")   # sons personnalisés (importables depuis la page)
SONS_NOMS   = {"demarrage": "Démarrage", "debut_ecoute": "Début d'écoute",
               "fin_ecoute": "Fin d'écoute", "annulation": "Rien entendu"}
SONS_DUREE_MAX = {"demarrage": 15, "debut_ecoute": 3, "fin_ecoute": 3, "annulation": 3}   # secondes
SONS_EXT    = (".mp3", ".wav", ".ogg", ".m4a", ".flac", ".opus", ".webm", ".aac")
BIP_PTT     = True          # petit bip quand on appuie / relâche pour parler
DUCKING     = 0.2           # volume de la musique pendant que le robot parle
DUCKING_ECOUTE = 0.0        # volume de la musique pendant qu'il t'écoute (0 = coupée, pour bien t'entendre)
# Sécurité : si tu dis "arrête / coupe / stop..." pendant une musique, le client la coupe lui-même
STOP_MUSIQUE = re.compile(r"\b(arrete|arreter|stop|stoppe|coupe|couper|eteins|eteindre|pause|silence|tais toi|chut)\b")
MOTS_MUSIQUE = re.compile(r"\b(musique|son|radio|chanson|morceau|ca|tout|zik|youtube)\b")
LIEN_YOUTUBE = re.compile(r"https?://(www\.|m\.|music\.)?(youtube\.com|youtu\.be)/\S+")

# --- Détection et suivi des visages ---
DETECT_RES      = (320, 240)  # image basse résolution utilisée pour la détection
DETECT_HZ       = 8           # détections par seconde
CAM_FOV_H       = 62          # champ de vision horizontal de la caméra (°) : v2 ≈ 62, v3 ≈ 66
SUIVI_DEMARRAGE = True        # suivi actif au lancement
SUIVI_SENS      = -1          # inverse (1 ou -1) si la tête part du mauvais côté
SUIVI_GAIN      = 0.7         # fraction de l'écart corrigée à chaque fois (<1 = plus doux)
ZONE_MORTE      = 4           # écart (°) en dessous duquel on ne bouge pas
RETOUR_CENTRE_S = 8           # retour au centre après N s sans visage (0 = jamais)
MODELE_YUNET    = os.path.join(BASE, "..", "modeles", "face_detection_yunet_2023mar.onnx")

# --- Reconnaissance des visages (modèle SFace d'OpenCV, téléchargé au premier lancement) ---
MODELE_SFACE    = os.path.join(BASE, "..", "modeles", "face_recognition_sface_2021dec.onnx")
URL_SFACE       = ("https://github.com/opencv/opencv_zoo/raw/main/models/face_recognition_sface/"
                   "face_recognition_sface_2021dec.onnx")
FICHIER_VISAGES = os.path.join(BASE, "visages.json")   # visages enregistrés (prénom → empreintes)
SEUIL_RECO      = 0.40        # similarité minimale (0-1) pour reconnaître quelqu'un (0.363 = seuil d'OpenCV)
RECO_HZ         = 1.5         # reconnaissances par seconde
SALUT_APRES_S   = 30 * 60     # ne resalue pas la même personne avant 30 min
PRESENT_S       = 30          # « devant la caméra » si vu il y a moins de 30 s
ECHANTILLONS    = 6           # images prises pour enregistrer un visage

# --- Mouvements naturels de la tête ---
VIVANT_DEMARRAGE  = True      # mouvements naturels actifs au lancement (réglable sur la page)
PAROLE_AMPLITUDE  = 4         # ° de petits mouvements pendant qu'il parle
PAROLE_INTERVALLE = (1.2, 2.8)
REGARD_APRES_S    = 25        # s sans visage avant de regarder autour de lui
REGARD_INTERVALLE = (30, 75)  # s entre deux coups d'œil au repos
REGARD_AMPLITUDE  = 45        # ° max quand il regarde autour
NON_AMPLITUDE     = 10        # ° du « non » de la tête

# --- Mémoire et rappels ---
FICHIER_MEMOIRE = os.path.join(BASE, "memoire.json")   # partagée avec agent.py
FICHIER_RAPPELS = os.path.join(BASE, "rappels.json")
RAPPEL_RETARD_MAX = 3600      # s : un rappel manqué (robot éteint) depuis moins d'1 h sonne quand même
ALERTE_S          = 20        # s de clignotement des yeux quand ça sonne

YEUX = [
    {"pins": (5, 6),   "vitesse": 0.8, "sens": +1},  # broches 29, 31
    {"pins": (16, 26), "vitesse": 0.8, "sens": -1},  # broches 36, 37
]


# ---------- Yeux ----------
YEUX_LUM_BASSE   = 0.5      # oscillation au repos / musique : de 50 %...
YEUX_LUM_HAUTE   = 1.0      # ...à 100 %
YEUX_PERIODE     = 3.0      # s par respiration au repos
YEUX_PERIODE_MUS = 1.2      # s par oscillation pendant la musique


class Yeux:
    """3 modes : "parle" (rotation), "musique" (zones en opposition), "repos" (respiration)."""
    def __init__(self):
        for y in YEUX:
            y["leds"] = [PWMLED(p, frequency=400) for p in y["pins"]]
        self.parle = False          # le robot parle
        self.test = False           # rotation forcée depuis la page
        self.musique = False        # une musique joue
        self.alerte_fin = 0.0       # minuteur / rappel qui sonne : clignotement
        threading.Thread(target=self._boucle, daemon=True).start()

    def mode(self):
        if time.monotonic() < self.alerte_fin:
            return "alerte"
        if self.parle or self.test:
            return "parle"
        return "musique" if self.musique else "repos"

    def _boucle(self):
        t0 = time.monotonic()
        while True:
            t = time.monotonic() - t0
            mode = self.mode()
            for y in YEUX:
                if mode == "alerte":
                    v0 = v1 = 1.0 if int(t * 4) % 2 == 0 else 0.03
                elif mode == "parle":
                    a = 2 * math.pi * y["vitesse"] * t * y["sens"]
                    v0 = (0.5 + 0.5 * math.sin(a)) ** 2.2
                    v1 = (0.5 + 0.5 * math.sin(a + math.pi)) ** 2.2
                else:
                    periode = YEUX_PERIODE_MUS if mode == "musique" else YEUX_PERIODE
                    a = 2 * math.pi * t / periode
                    ecart = YEUX_LUM_HAUTE - YEUX_LUM_BASSE
                    v0 = YEUX_LUM_BASSE + ecart * (0.5 + 0.5 * math.sin(a))
                    # musique : la 2e zone en opposition ; repos : toutes les zones ensemble
                    v1 = YEUX_LUM_BASSE + ecart * (0.5 + 0.5 * math.sin(a + (math.pi if mode == "musique" else 0)))
                y["leds"][0].value = v0
                y["leds"][1].value = v1
            time.sleep(0.02)

    def regler(self, on):
        self.parle = on

    def tester(self, on):
        self.test = on

    def allumes(self):
        return True


# ---------- Dernier redémarrage ----------
FICHIER_VIE = os.path.join(BASE, "vie.json")     # signe de vie, pour diagnostiquer un arrêt brutal
MARQUES_ARRET_PROPRE = ("Reached target System Reboot", "Reached target System Power Off",
                        "Reached target reboot.target", "Reached target poweroff.target",
                        "systemd-shutdown", "Shutting down.", "reboot: Restarting system", "reboot: Power down")


def _commande(*args, timeout=5):
    import subprocess
    try:
        r = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
        return r.returncode, r.stdout.strip()
    except Exception:
        return -1, ""


def infos_redemarrage():
    """Diagnostic du dernier redémarrage (appelé une fois au lancement)."""
    info = {"type": "redemarrage", "boot": None, "arret": "inconnu", "detail": "",
            "sous_tension": None, "erreurs": [], "codes": [], "vie": None}
    try:
        with open("/proc/stat") as f:
            btime = next(int(l.split()[1]) for l in f if l.startswith("btime"))
        info["boot"] = time.strftime("%d/%m à %H:%M", time.localtime(btime))
    except Exception:
        pass
    # 1. journal du démarrage précédent
    code, fin = _commande("journalctl", "-b", "-1", "-n", "60", "--no-pager", "-o", "cat")
    if code == 0 and fin:
        if any(m in fin for m in MARQUES_ARRET_PROPRE):
            info["arret"] = "propre"
            info["detail"] = "redémarrage ou extinction normale"
        else:
            info["arret"] = "brutal"
            info["detail"] = "coupure de courant ou plantage"
        _, k = _commande("journalctl", "-b", "-1", "-k", "--no-pager", "-o", "cat")
        info["sous_tension"] = sum(1 for l in k.splitlines() if "nder-voltage" in l or "ndervoltage" in l)
        _, e = _commande("journalctl", "-b", "-1", "-p", "3", "-n", "3", "--no-pager", "-o", "cat")
        info["erreurs"] = [l[:140] for l in e.splitlines() if l.strip()][-3:]
    else:
        info["detail"] = "journal du démarrage précédent indisponible (voir README : journal persistant)"
    # 2. signe de vie laissé par le client
    try:
        with open(FICHIER_VIE) as f:
            vie = json.load(f)
        info["vie"] = {"heure": time.strftime("%d/%m à %H:%M:%S", time.localtime(vie["t"])),
                       "temp": vie.get("temp"), "alim": vie.get("alim"), "propre": vie.get("propre"),
                       "avant_boot": info["boot"] is not None and vie["t"] < btime}
        if info["arret"] == "inconnu" and info["vie"]["avant_boot"] and not vie.get("propre"):
            info["arret"] = "brutal ?"
            info["detail"] = "le client ne s'est pas arrêté normalement avant le redémarrage"
    except Exception:
        pass
    # 3. codes bruts de reset du Pi
    dossier = "/proc/device-tree/chosen/power"
    if os.path.isdir(dossier):
        for nom in sorted(os.listdir(dossier)):
            try:
                with open(os.path.join(dossier, nom), "rb") as f:
                    b = f.read()
                if 0 < len(b) <= 8:
                    info["codes"].append(f"{nom} = 0x{int.from_bytes(b, 'big'):X}")
            except Exception:
                pass
    code, rsts = _commande("vcgencmd", "get_rsts", timeout=2)
    if code == 0 and "=" in rsts:
        info["codes"].append(rsts)
    code, thr = _commande("vcgencmd", "get_throttled", timeout=2)
    if code == 0 and "=" in thr:
        info["codes"].append(thr)
    return info


def ecrire_vie(propre=False, stats=None):
    try:
        with open(FICHIER_VIE, "w") as f:
            json.dump({"t": time.time(), "propre": propre,
                       "temp": (stats or {}).get("temp"), "alim": (stats or {}).get("alim")}, f)
    except Exception:
        pass


# ---------- Infos système ----------
def stats_systeme():
    s = {}
    try:
        with open("/sys/class/thermal/thermal_zone0/temp") as f:
            s["temp"] = round(int(f.read()) / 1000, 1)
    except Exception:
        s["temp"] = None
    s["cpu"] = round(os.getloadavg()[0] / (os.cpu_count() or 1) * 100)
    try:
        mem = {}
        with open("/proc/meminfo") as f:
            for ligne in f:
                k, v = ligne.split(":")
                mem[k] = int(v.split()[0])
        s["ram"] = round((1 - mem["MemAvailable"] / mem["MemTotal"]) * 100)
    except Exception:
        s["ram"] = None
    try:
        with open("/proc/uptime") as f:
            sec = int(float(f.read().split()[0]))
        s["uptime"] = f"{sec // 3600} h {sec % 3600 // 60:02d} min"
    except Exception:
        s["uptime"] = "?"
    try:
        import subprocess
        out = subprocess.run(["vcgencmd", "get_throttled"], capture_output=True, text=True, timeout=1).stdout
        v = int(out.strip().split("=")[1], 16)
        if v & 0x1:
            s["alim"] = "⚠️ sous-tension !"
        elif v & 0x4:
            s["alim"] = "⚠️ ralenti (chauffe)"
        elif v & 0x10000:
            s["alim"] = "OK (sous-tension passée)"
        else:
            s["alim"] = "OK"
    except Exception:
        s["alim"] = "?"
    return s


# ---------- Mot-clé (Vosk, local) ----------
class MotCle:
    def __init__(self, mots, regex, rappel):
        self.ok, self.rappel, self.regex = False, rappel, regex
        self.q = queue.Queue(maxsize=100)
        try:
            from vosk import Model, KaldiRecognizer, SetLogLevel
        except ImportError:
            print("⚠️ Vosk absent : pas de mot-clé")
            return
        if not os.path.isdir(MODELE_VOSK):
            print("⚠️ Modèle Vosk absent (relance install.sh) : pas de mot-clé")
            return
        SetLogLevel(-1)
        self.KaldiRecognizer = KaldiRecognizer
        self.model = Model(MODELE_VOSK)
        self.grammaire = json.dumps(list(mots) + ["[unk]"], ensure_ascii=False)
        self.ok = True
        threading.Thread(target=self._boucle, daemon=True).start()
        print(f"👂 Mot-clé actif : {MOT_CLE_NOM}")

    def envoyer(self, data48k):
        if not self.ok:
            return
        x = np.frombuffer(data48k, np.int16).reshape(-1, 3).mean(axis=1)    # 48 kHz -> 16 kHz
        try:
            self.q.put_nowait(x.astype(np.int16).tobytes())
        except queue.Full:
            pass

    def vider(self):
        while not self.q.empty():
            try:
                self.q.get_nowait()
            except queue.Empty:
                break

    def _boucle(self):
        rec = self.KaldiRecognizer(self.model, 16000, self.grammaire)
        buf, dernier = b"", 0.0
        while True:
            buf += self.q.get()
            if len(buf) < 3200:                                # traite par blocs de 0,1 s
                continue
            fin = rec.AcceptWaveform(buf)
            buf = b""
            res = json.loads(rec.Result() if fin else rec.PartialResult())
            texte = musique.normaliser(res.get("text" if fin else "partial", ""))
            if texte and self.regex.search(texte) and time.monotonic() - dernier > 2:
                dernier = time.monotonic()
                rec.Reset()
                self.rappel()


# ---------- Détection de visages ----------
class Detecteur:
    def __init__(self, taille):
        self.ok, self.yunet, self.haar = False, None, None
        self.w, self.h = taille
        self.bruts = []             # visages YuNet complets (avec repères), pour la reconnaissance
        try:
            import cv2
        except ImportError:
            print("⚠️ OpenCV absent (sudo apt install python3-opencv) : pas de détection de visages")
            return
        self.cv2 = cv2
        if os.path.exists(MODELE_YUNET) and hasattr(cv2, "FaceDetectorYN"):
            try:
                self.yunet = cv2.FaceDetectorYN.create(MODELE_YUNET, "", (self.w, self.h), 0.7, 0.3, 5000)
                self.ok = True
                print("🙂 Détection de visages : YuNet")
                return
            except Exception as e:
                print("⚠️ Modèle YuNet illisible (relance install.sh) :", str(e).splitlines()[-1])
        dossiers = [getattr(getattr(cv2, "data", None), "haarcascades", ""),
                    "/usr/share/opencv4/haarcascades/", "/usr/share/opencv/haarcascades/"]
        for d in dossiers:
            f = os.path.join(d, "haarcascade_frontalface_default.xml") if d else ""
            if f and os.path.exists(f):
                self.haar = cv2.CascadeClassifier(f)
                self.ok = True
                print("🙂 Détection de visages : Haar (modèle YuNet absent, moins précis)")
                return
        print("⚠️ Aucun modèle de visage trouvé (relance install.sh)")

    def detecter(self, bgr):
        """Retourne les visages en coordonnées 0-1 : [[x, y, largeur, hauteur], ...]"""
        if not self.ok:
            return []
        cv2 = self.cv2
        if self.yunet is not None:
            _, faces = self.yunet.detect(bgr)
            self.bruts = [] if faces is None else [f.copy() for f in faces]
            res = [] if faces is None else [f[:4] for f in faces]
        else:
            gris = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
            res = self.haar.detectMultiScale(gris, 1.1, 5, minSize=(30, 30))
        return [[round(float(x) / self.w, 3), round(float(y) / self.h, 3),
                 round(float(w) / self.w, 3), round(float(h) / self.h, 3)] for x, y, w, h in res]


# ---------- Reconnaissance des visages ----------
class Reconnaissance:
    """Empreintes SFace (128 valeurs) comparées à celles enregistrées dans visages.json."""
    def __init__(self):
        self.ok, self.modele, self.verrou = False, None, threading.Lock()
        self.connus = self._charger()
        try:
            import cv2
            self.cv2 = cv2
        except ImportError:
            return
        if not hasattr(cv2, "FaceRecognizerSF"):
            print("⚠️ OpenCV trop ancien pour la reconnaissance des visages")
            return
        if os.path.exists(MODELE_SFACE) and os.path.getsize(MODELE_SFACE) > 5_000_000:
            self._ouvrir()
        else:
            threading.Thread(target=self._telecharger, daemon=True).start()

    def _ouvrir(self):
        try:
            self.modele = self.cv2.FaceRecognizerSF.create(MODELE_SFACE, "")
            self.ok = True
            print(f"🧑 Reconnaissance des visages prête ({len(self.connus)} personne(s) connue(s))")
        except Exception as e:
            print("⚠️ Modèle SFace illisible :", str(e).splitlines()[-1])

    def _telecharger(self):
        import urllib.request
        os.makedirs(os.path.dirname(MODELE_SFACE), exist_ok=True)
        tmp = MODELE_SFACE + ".part"
        for essai in range(3):
            try:
                print("⬇️ Téléchargement du modèle de reconnaissance des visages (~37 Mo)...")
                urllib.request.urlretrieve(URL_SFACE, tmp)
                if os.path.getsize(tmp) > 5_000_000:
                    os.replace(tmp, MODELE_SFACE)
                    self._ouvrir()
                    return
            except Exception as e:
                print("⚠️ Téléchargement SFace :", e)
            time.sleep(30 * (essai + 1))
        print("⚠️ Reconnaissance des visages indisponible (modèle non téléchargé, relance ./install.sh)")

    @staticmethod
    def _charger():
        try:
            with open(FICHIER_VISAGES) as f:
                return {nom: [np.array(v, dtype=np.float32) for v in vs] for nom, vs in json.load(f).items()}
        except Exception:
            return {}

    def _sauver(self):
        tmp = FICHIER_VISAGES + ".tmp"
        with open(tmp, "w") as f:
            json.dump({nom: [v.round(5).tolist() for v in vs] for nom, vs in self.connus.items()}, f)
        os.replace(tmp, FICHIER_VISAGES)

    def empreinte(self, image, brut, echelle):
        """image : image couleur pleine résolution ; brut : visage YuNet en coordonnées de détection."""
        f = np.array(brut, dtype=np.float32).copy()
        f[:14] *= echelle
        crop = self.modele.alignCrop(image, f)
        v = self.modele.feature(crop).flatten().astype(np.float32)
        return v / (np.linalg.norm(v) + 1e-9)

    def identifier(self, v):
        meilleur, score = None, 0.0
        with self.verrou:
            for nom, vs in self.connus.items():
                s = max(float(np.dot(v, e)) for e in vs)
                if s > score:
                    meilleur, score = nom, s
        return (meilleur, score) if score >= SEUIL_RECO else (None, score)

    def ajouter(self, nom, empreintes):
        with self.verrou:
            self.connus[nom] = (self.connus.get(nom, []) + list(empreintes))[-20:]
            self._sauver()

    def supprimer(self, nom):
        with self.verrou:
            self.connus.pop(nom, None)
            self._sauver()


# ---------- Caméra ----------
class Camera(io.BufferedIOBase):
    def __init__(self, sur_visages=None):
        self.frame, self.n, self.ok, self.cam = None, 0, False, None
        self.sur_visages = sur_visages
        self.detecteur = None
        try:
            from libcamera import Transform
            from picamera2 import Picamera2
            from picamera2.encoders import JpegEncoder
            from picamera2.outputs import FileOutput
            if not Picamera2.global_camera_info():
                print("⚠️ Aucune caméra détectée (nappe ?)")
                return
            self.cam = Picamera2()
            self.cam.configure(self.cam.create_video_configuration(
                main={"size": CAM_RES},
                lores={"size": DETECT_RES, "format": "YUV420"},
                controls={"FrameRate": CAM_FPS},
                transform=Transform(hflip=CAM_FLIP_H, vflip=CAM_FLIP_V)))
            self.cam.start_recording(JpegEncoder(), FileOutput(self))
            self.ok = True
            print("📷 Caméra démarrée")
        except Exception as e:
            print("⚠️ Caméra indisponible :", e)
            return
        self.detecteur = Detecteur(DETECT_RES)
        if self.detecteur.ok:
            threading.Thread(target=self._boucle_detection, daemon=True).start()

    def _boucle_detection(self):
        cv2 = self.detecteur.cv2
        w, h = DETECT_RES
        while self.ok:
            try:
                yuv = self.cam.capture_array("lores")
                bgr = cv2.cvtColor(yuv, cv2.COLOR_YUV420p2BGR)[:h, :w]
                boites = self.detecteur.detecter(bgr)
                if self.sur_visages:
                    self.sur_visages(boites)
            except Exception as e:
                print("⚠️ Détection :", e)
                time.sleep(1)
            time.sleep(1 / DETECT_HZ)

    def write(self, buf):
        self.frame = bytes(buf)
        self.n += 1
        return len(buf)

    def arreter(self):
        self.ok = False
        if self.cam:
            try:
                self.cam.stop_recording()
            except Exception:
                pass


# ---------- Page web ----------
PAGE = """<!DOCTYPE html>
<html lang="fr"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="theme-color" content="#0d0f14">
<title>C-3PO</title>
<style>
  :root {
    --bg:#0b0d12; --bg2:#11141b; --carte:#151922; --carte2:#1b202b; --bord:#252b38; --bord2:#323a4b;
    --texte:#e8ebf1; --doux:#8b93a7; --pale:#5d6578;
    --or:#e3b34c; --or2:#f5d488; --bleu:#5aa9ff; --vert:#3ddc84; --rouge:#ff5c5c; --orange:#ffa94d;
    --r:16px;
  }
  * { box-sizing:border-box; }
  html { scrollbar-color:#2b3242 transparent; }
  body { margin:0; min-height:100vh; color:var(--texte); font:14px/1.5 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;
         background:radial-gradient(1200px 600px at 10% -10%, #1d1a10 0%, transparent 60%),
                    radial-gradient(900px 500px at 110% 0%, #0f1a2b 0%, transparent 55%), var(--bg); }
  button, input { font:inherit; color:inherit; }
  a { color:var(--bleu); }

  /* ---------- barre du haut ---------- */
  header { position:sticky; top:0; z-index:10; display:flex; align-items:center; gap:14px; padding:12px 22px;
           background:rgba(11,13,18,.75); backdrop-filter:blur(14px); border-bottom:1px solid var(--bord); }
  .logo { display:flex; align-items:center; gap:10px; font-weight:700; letter-spacing:.5px; font-size:17px; }
  .logo .tete { width:30px; height:30px; border-radius:50%; position:relative;
                background:radial-gradient(circle at 35% 30%, var(--or2), var(--or) 55%, #9a7425); box-shadow:0 0 18px #e3b34c55; }
  .logo .tete::before, .logo .tete::after { content:""; position:absolute; top:11px; width:6px; height:6px; border-radius:50%;
                background:#fff6d8; box-shadow:0 0 6px #ffe9a8; }
  .logo .tete::before { left:7px; } .logo .tete::after { right:7px; }
  .logo small { color:var(--doux); font-weight:500; letter-spacing:0; }
  .pastille { display:flex; align-items:center; gap:8px; padding:6px 12px 6px 10px; border-radius:999px;
              background:var(--carte); border:1px solid var(--bord); font-size:13px; }
  .pastille .point { width:9px; height:9px; border-radius:50%; background:var(--pale); transition:.3s; }
  body[data-etat="listening"] .pastille .point { background:var(--vert); box-shadow:0 0 10px var(--vert); }
  body[data-etat="ecoute"] .pastille .point { background:var(--rouge); box-shadow:0 0 10px var(--rouge); animation:clignote 1s infinite; }
  body[data-etat="speaking"] .pastille .point { background:var(--or); box-shadow:0 0 10px var(--or); animation:clignote .6s infinite; }
  body[data-etat="thinking"] .pastille .point, body[data-etat="transcription"] .pastille .point,
  body[data-etat="initializing"] .pastille .point { background:var(--bleu); box-shadow:0 0 10px var(--bleu); animation:clignote 1.4s infinite; }
  body[data-etat="absent"] .pastille .point { background:var(--rouge); }
  @keyframes clignote { 50% { opacity:.35; } }
  .espace { flex:1; }
  .lien-haut { color:var(--doux); font-size:12px; text-decoration:none; padding:6px 10px; border-radius:8px; }
  .lien-haut:hover { background:var(--carte); color:var(--texte); }

  main { max-width:1320px; margin:0 auto; padding:22px; display:grid; gap:18px;
         grid-template-columns:minmax(0,1.6fr) minmax(300px,1fr); }
  @media (max-width:980px) {
    main { grid-template-columns:1fr; padding:14px; gap:14px; } header { padding:10px 14px; }
    .lien-haut, .logo small { display:none; }
    main .pile { display:contents; }
    .o1 { order:1; } .o2 { order:2; } .o3 { order:3; } .o4 { order:4; } .grille, .console { order:5; }
  }
  .logo { white-space:nowrap; }

  /* ---------- cartes ---------- */
  .carte { background:linear-gradient(180deg, var(--carte), var(--bg2)); border:1px solid var(--bord); border-radius:var(--r);
           padding:16px 18px; box-shadow:0 10px 30px -18px #000; min-width:0; }
  .carte > h2, .titre { display:flex; align-items:center; gap:8px; margin:0 0 12px; font-size:12px; font-weight:600;
           letter-spacing:.08em; text-transform:uppercase; color:var(--doux); }
  .titre .espace { flex:1; }
  .pile { display:flex; flex-direction:column; gap:18px; min-width:0; }
  .grille { grid-column:1 / -1; display:grid; gap:18px; grid-template-columns:repeat(auto-fill, minmax(260px, 1fr)); }
  .ligne { display:flex; align-items:center; gap:10px; min-height:34px; }
  .ligne .lib { flex:1; color:var(--doux); }
  .petit { color:var(--doux); font-size:12px; line-height:1.45; }
  .val { font-weight:600; font-variant-numeric:tabular-nums; }
  .chaud { color:var(--orange); } .brulant { color:var(--rouge); }
  .sep { height:1px; background:var(--bord); margin:12px 0; }

  /* boutons et champs */
  .b, .b2 { display:inline-flex; align-items:center; justify-content:center; gap:6px; padding:8px 13px; border-radius:10px;
            border:1px solid var(--bord2); background:var(--carte2); cursor:pointer; transition:.15s; white-space:nowrap; }
  .b:hover:not(:disabled), .b2:hover { border-color:var(--or); color:var(--or2); }
  .b:disabled { opacity:.35; cursor:default; }
  .b.or { background:linear-gradient(180deg, var(--or2), var(--or)); color:#241a05; border:0; font-weight:600; }
  .b.or:hover:not(:disabled) { color:#241a05; filter:brightness(1.08); }
  .b2 { padding:5px 10px; font-size:12px; border-radius:8px; }
  .b2.on { background:var(--or); color:#241a05; border-color:var(--or); }
  .champ { flex:1; min-width:0; padding:9px 12px; border-radius:10px; border:1px solid var(--bord2); background:var(--bg); outline:none; transition:.15s; }
  .champ:focus { border-color:var(--or); box-shadow:0 0 0 3px #e3b34c22; }
  input[type=range] { -webkit-appearance:none; appearance:none; width:100%; height:6px; border-radius:6px; background:var(--bord2); outline:none; }
  input[type=range]::-webkit-slider-thumb { -webkit-appearance:none; width:18px; height:18px; border-radius:50%; background:var(--or); border:3px solid var(--bg); box-shadow:0 0 0 1px var(--or); cursor:pointer; }
  input[type=range]::-moz-range-thumb { width:14px; height:14px; border-radius:50%; background:var(--or); border:3px solid var(--bg); cursor:pointer; }
  input[type=range]:disabled { opacity:.35; }
  .inter { position:relative; width:42px; height:24px; flex:none; background:var(--bord2); border-radius:12px; cursor:pointer; transition:background .2s; }
  .inter.on { background:var(--or); }
  .inter::after { content:""; position:absolute; top:3px; left:3px; width:18px; height:18px; border-radius:50%; background:#fff; transition:left .2s; box-shadow:0 1px 3px #0006; }
  .inter.on::after { left:21px; }
  .choix { display:inline-flex; padding:3px; gap:3px; border-radius:10px; background:var(--bg); border:1px solid var(--bord); }
  .choix button { border:0; background:transparent; color:var(--doux); padding:5px 12px; border-radius:7px; cursor:pointer; font-size:13px; }
  .choix button.on { background:var(--carte2); color:var(--texte); box-shadow:0 0 0 1px var(--bord2); }

  /* ---------- vidéo ---------- */
  .video { position:relative; width:100%; aspect-ratio:4/3; border-radius:12px; overflow:hidden; background:#000; }
  .video img { width:100%; height:100%; display:block; object-fit:cover; }
  .vide { display:none; position:absolute; inset:0; align-items:center; justify-content:center; color:var(--pale); flex-direction:column; gap:6px; }
  .boite { position:absolute; border:2px solid var(--vert); border-radius:8px; transition:all .12s linear; pointer-events:none; box-shadow:0 0 12px #3ddc8466; }
  .boite.cible { border-color:var(--or); box-shadow:0 0 16px #e3b34c88; }
  .surcouche { position:absolute; left:10px; right:10px; display:flex; gap:8px; align-items:center; pointer-events:none; }
  .surcouche.haut { top:10px; } .surcouche.bas { bottom:10px; }
  .puce { pointer-events:auto; display:inline-flex; align-items:center; gap:8px; padding:5px 10px; border-radius:999px; font-size:12px;
          background:rgba(8,10,14,.6); backdrop-filter:blur(8px); border:1px solid #ffffff1a; }
  .puce .inter { transform:scale(.85); }
  .rec { width:8px; height:8px; border-radius:50%; background:var(--rouge); box-shadow:0 0 8px var(--rouge); animation:clignote 2s infinite; }
  .flash { animation:flash .5s; }
  @keyframes flash { 0% { filter:brightness(3); } 100% { filter:none; } }
  .compo { display:flex; gap:8px; margin-top:12px; }
  #ph_msg { display:block; margin-top:6px; }

  /* ---------- parler ---------- */
  .parler { display:flex; flex-direction:column; align-items:center; gap:14px; }
  .anneau { position:relative; width:184px; height:184px; display:grid; place-items:center; margin:6px 0 2px; }
  .anneau::before { content:""; position:absolute; inset:-6px; border-radius:50%; border:2px dashed transparent; transition:.3s; }
  body[data-etat="thinking"] .anneau::before, body[data-etat="transcription"] .anneau::before { border-color:var(--bleu); animation:tourne 2.4s linear infinite; }
  body[data-etat="speaking"] .anneau::before { border:2px solid var(--or); animation:onde 1.1s ease-out infinite; }
  body[data-etat="ecoute"] .anneau::before { border:2px solid var(--rouge); animation:onde 1s ease-out infinite; }
  @keyframes tourne { to { transform:rotate(360deg); } }
  @keyframes onde { 0% { transform:scale(.95); opacity:1; } 100% { transform:scale(1.18); opacity:0; } }
  #parler { width:168px; height:168px; border-radius:50%; border:0; cursor:pointer; user-select:none; touch-action:none;
            font-size:15px; font-weight:600; line-height:1.35; color:#241a05;
            background:radial-gradient(circle at 35% 28%, var(--or2), var(--or) 55%, #a57a22);
            box-shadow:0 12px 40px -10px #e3b34c88, inset 0 -6px 18px #00000033, inset 0 4px 10px #ffffff55; transition:transform .12s, filter .2s; }
  #parler:hover:not(:disabled) { filter:brightness(1.06); }
  #parler.on, body[data-etat="ecoute"] #parler { color:#fff; transform:scale(.96);
            background:radial-gradient(circle at 35% 28%, #ff9a9a, var(--rouge) 55%, #a52a2a); box-shadow:0 12px 40px -8px #ff5c5c99; }
  #parler:disabled { filter:grayscale(1) brightness(.5); cursor:default; }
  #etat_txt { font-size:13px; color:var(--doux); min-height:20px; text-align:center; }
  .vu { flex:1; height:8px; background:var(--bg); border-radius:5px; overflow:hidden; border:1px solid var(--bord); }
  #vumic { height:100%; width:0; background:var(--vert); transition:width .1s; border-radius:5px; }
  .reglages { width:100%; display:flex; flex-direction:column; gap:2px; }

  /* ---------- tête ---------- */
  .cadran { display:block; width:100%; max-width:280px; margin:0 auto; }
  .cadran .piste { fill:none; stroke:var(--bord2); stroke-width:10; stroke-linecap:round; }
  .cadran .zone { fill:none; stroke:#e3b34c33; stroke-width:10; stroke-linecap:round; }
  .cadran .grad { stroke:var(--pale); stroke-width:2; }
  #aiguille { transition:transform .35s cubic-bezier(.3,1.4,.5,1); transform-origin:100px 105px; }
  #aiguille line { stroke:var(--or); stroke-width:4; stroke-linecap:round; filter:drop-shadow(0 0 4px #e3b34c); }
  #angle { text-align:center; font-size:28px; font-weight:700; font-variant-numeric:tabular-nums; margin-top:2px; }
  .boutons { display:flex; gap:8px; justify-content:center; margin:12px 0; }
  .boutons .b { flex:1; }
  #mmsg { text-align:center; min-height:18px; margin-top:6px; }
  .voyants { display:flex; gap:10px; }
  .voyants > div { flex:1; padding:8px 10px; border-radius:10px; background:var(--bg); border:1px solid var(--bord); font-size:13px; }
  .voyant { display:inline-block; width:10px; height:10px; border-radius:50%; background:var(--bord2); margin-right:6px; transition:.1s; }
  .voyant.on { background:var(--vert); box-shadow:0 0 10px var(--vert); }

  /* ---------- conversation ---------- */
  #chat { height:320px; overflow-y:auto; display:flex; flex-direction:column; gap:8px; padding-right:4px; }
  #chat:empty::before { content:"Dis « C-3PO » ou maintiens le bouton pour lui parler."; color:var(--pale); margin:auto; text-align:center; }
  .msg { padding:9px 13px; border-radius:14px; line-height:1.45; max-width:85%; animation:apparait .25s ease-out; }
  .user { align-self:flex-end; background:linear-gradient(180deg,#2a5d99,#21497a); border-bottom-right-radius:4px; }
  .assistant { align-self:flex-start; background:var(--carte2); border:1px solid var(--bord); border-bottom-left-radius:4px; }
  .assistant::before { content:"C-3PO"; display:block; font-size:10px; font-weight:700; letter-spacing:.08em; color:var(--or); margin-bottom:2px; }
  @keyframes apparait { from { opacity:0; transform:translateY(6px); } }

  /* ---------- tuiles ---------- */
  .info { display:flex; justify-content:space-between; gap:10px; padding:5px 0; border-bottom:1px dashed #ffffff0d; }
  .info:last-of-type { border-bottom:0; }
  .info span:first-child { color:var(--doux); }
  .lecteur { display:flex; align-items:center; gap:10px; padding:10px; border-radius:12px; background:var(--bg); border:1px solid var(--bord); margin-bottom:10px; }
  .disque { width:38px; height:38px; flex:none; border-radius:50%; background:conic-gradient(var(--or), #6b521b, var(--or2), #6b521b, var(--or));
            position:relative; }
  .disque::after { content:""; position:absolute; inset:14px; border-radius:50%; background:var(--bg); }
  .lecteur.joue .disque { animation:tourne 3s linear infinite; }
  #mu_titre { font-weight:600; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
  .vxl, .son { display:flex; justify-content:space-between; align-items:center; gap:8px; padding:6px 8px; margin:0 -8px; border-radius:10px; }
  .vxl:hover, .son:hover { background:#ffffff06; }
  .vxl.on { color:var(--or2); background:#e3b34c12; }
  .vxl > span:last-child, .son .actions { display:flex; gap:4px; flex:none; }
  .vxl button, .son button { border:1px solid var(--bord2); background:var(--carte2); border-radius:8px; padding:3px 9px; cursor:pointer; font-size:12px; }
  .vxl button:hover, .son button:hover { border-color:var(--or); }
  .son .n { flex:1; min-width:0; }
  .son .n small { display:block; color:var(--pale); font-size:11px; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
  .yeux { display:flex; gap:18px; justify-content:center; padding:12px; margin-bottom:8px; border-radius:12px; background:var(--bg); }
  .oeil { width:44px; height:44px; border-radius:50%; background:#0e1420; border:2px solid var(--bord2); }
  .oeil.parle { border-color:var(--bleu); animation:tourneOeil 1.25s linear infinite; }
  .oeil.d.parle { animation-direction:reverse; }
  .oeil.repos { border-color:var(--bleu); animation:respire 3s ease-in-out infinite; }
  .oeil.musique { border-color:var(--bleu); animation:respire 1.2s ease-in-out infinite; }
  .oeil.d.musique { animation-delay:-0.6s; }
  .oeil.alerte { border-color:var(--rouge); animation:alerteOeil .25s steps(1) infinite; }
  @keyframes alerteOeil { 0% { box-shadow:inset 0 0 22px var(--rouge), 0 0 18px var(--rouge); } 50% { box-shadow:none; } }
  .boite .etiquette { position:absolute; left:-2px; bottom:100%; margin-bottom:4px; padding:2px 8px; border-radius:6px;
          background:var(--or); color:#241a05; font-size:12px; font-weight:700; white-space:nowrap; }
  .coche { display:flex; gap:12px; align-items:flex-start; padding:10px 0; border-bottom:1px dashed #ffffff0d; cursor:pointer; }
  .coche input { width:20px; height:20px; margin:2px 0 0; accent-color:var(--or); cursor:pointer; flex:none; }
  .coche small { display:block; color:var(--doux); font-size:12px; margin-top:2px; }
  .ligne-liste { display:flex; align-items:center; gap:8px; padding:6px 8px; margin:0 -8px; border-radius:10px; }
  .ligne-liste:hover { background:#ffffff06; }
  .ligne-liste .txt { flex:1; min-width:0; }
  .ligne-liste .txt small { display:block; color:var(--pale); font-size:11px; }
  .ligne-liste button { border:1px solid var(--bord2); background:var(--carte2); border-radius:8px; padding:2px 8px; cursor:pointer; font-size:12px; }
  .ligne-liste button:hover { border-color:var(--rouge); color:var(--rouge); }
  .vide-liste { color:var(--pale); font-size:12px; padding:4px 0 8px; }
  .compte { font-variant-numeric:tabular-nums; font-weight:700; color:var(--or2); }
  #bandeau { display:none; position:fixed; left:50%; top:70px; transform:translateX(-50%); z-index:20; padding:12px 18px;
             border-radius:14px; background:linear-gradient(180deg,#ff7a7a,#d94141); color:#fff; font-weight:600;
             box-shadow:0 14px 40px -10px #ff5c5caa; align-items:center; gap:12px; animation:apparait .3s; }
  #bandeau button { background:#ffffff33; border:0; color:#fff; padding:5px 12px; border-radius:8px; cursor:pointer; }
  @keyframes respire { 0%,100% { box-shadow:inset 0 0 10px #5aa9ff88, 0 0 4px #5aa9ff88; } 50% { box-shadow:inset 0 0 20px #5aa9ff, 0 0 16px #5aa9ff; } }
  @keyframes tourneOeil { 0%,100% { box-shadow:inset 12px 0 14px #5aa9ff, 0 0 12px #5aa9ff; } 50% { box-shadow:inset -12px 0 14px #5aa9ff, 0 0 4px #5aa9ff; } }
  .wres { display:flex; align-items:center; gap:8px; padding:6px 8px; margin:0 -8px; border-radius:10px; cursor:pointer; }
  .wres:hover { background:#ffffff08; } .wres.choisi { background:#e3b34c14; color:var(--or2); }
  .wres .nom { flex:1; min-width:0; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
  .barres { display:inline-flex; align-items:flex-end; gap:2px; height:14px; }
  .barres i { width:3px; background:var(--bord2); border-radius:1px; }
  .barres i.on { background:var(--or); }
  .ok { color:var(--vert); }
  #r_codes { font-family:ui-monospace,Consolas,monospace; font-size:11px; color:var(--pale); word-break:break-all; }

  /* ---------- console ---------- */
  .console { grid-column:1 / -1; }
  .cbarre { display:flex; flex-wrap:wrap; gap:8px; align-items:center; margin-bottom:10px; }
  .cbarre .titre { margin:0 6px 0 0; }
  .cbarre .champ { padding:6px 10px; font-size:13px; min-width:140px; }
  #console { height:42vh; min-height:240px; overflow-y:auto; margin:0; padding:10px 12px; border-radius:10px; background:#07090d; border:1px solid var(--bord);
             font:12px/1.5 ui-monospace,"Cascadia Code",Consolas,monospace; color:#c9cfdb; white-space:pre-wrap; word-break:break-word; }
  #console .agent { color:#8ec5ff; }
  #console .warn { color:var(--orange); }
  #console .err { color:var(--rouge); }
  #console .h { color:#4b5366; }
  ::-webkit-scrollbar { width:8px; height:8px; } ::-webkit-scrollbar-thumb { background:#2b3242; border-radius:8px; }
</style></head><body data-etat="initializing">
  <header>
    <div class="logo"><div class="tete"></div>C-3PO <small>· droïde de protocole</small></div>
    <div class="pastille"><span class="point"></span><span id="etat">Connexion...</span></div>
    <div class="espace"></div>
    <a class="lien-haut" href="#t_wifi">Wi-Fi</a>
    <a class="lien-haut" href="#t_acces">Accès IA</a>
    <a class="lien-haut" href="#t_systeme">Système</a>
    <a class="lien-haut" href="#t_console">Console</a>
  </header>

  <div id="bandeau"><span id="bandeau_txt"></span><button id="bandeau_ok">OK</button></div>
  <main>
    <div class="pile">
      <section class="carte o1">
        <div class="video">
          <img id="video" src="/stream.mjpg" alt="Caméra" onerror="this.style.display='none';document.getElementById('vide').style.display='flex'">
          <div class="vide" id="vide"><div style="font-size:28px">📷</div>Caméra indisponible</div>
          <div id="boites"></div>
          <div class="surcouche haut"><span class="puce"><span class="rec"></span>En direct</span><span class="espace"></span><span class="puce" id="nbv_p">🙂 <span id="nbv">aucun visage</span></span></div>
          <div class="surcouche bas"><span class="puce">Suivi des visages <span class="inter" id="suivi"></span></span></div>
        </div>
        <div class="compo">
          <input class="champ" id="ph_texte" placeholder="Demande-lui ce qu'il voit (facultatif)...">
          <button class="b or" id="ph_envoyer">📷 Envoyer la photo</button>
        </div>
        <span class="petit" id="ph_msg"></span>
      </section>

      <section class="carte o3">
        <h2>💬 Conversation</h2>
        <div id="chat"></div>
      </section>
    </div>

    <div class="pile">
      <section class="carte parler o2">
        <div class="anneau"><button id="parler" disabled>Maintenir<br>pour parler</button></div>
        <div id="etat_txt"></div>
        <div class="reglages">
          <div class="ligne"><span class="lib">Micro</span><div class="choix"><button id="mic_robot" class="on">Robot</button><button id="mic_pc">PC</button></div></div>
          <div class="petit" id="micmsg"></div>
          <div class="ligne"><span>🎙️</span><div class="vu"><div id="vumic"></div></div></div>
          <div class="ligne"><span class="lib">Mot-clé « """ + MOT_CLE_NOM + """ »</span><div class="inter" id="motcle"></div></div>
          <div class="ligne"><span class="lib">Haut-parleur</span><div class="inter on" id="hp"></div></div>
          <div class="ligne"><span>🔈</span><input type="range" id="volume" min="0" max="__VOLMAX__" step="5" value="100"><span id="vval" class="val" style="min-width:46px;text-align:right">100 %</span></div>
        </div>
      </section>

      <section class="carte o4">
        <h2>🧭 Tête</h2>
        <svg class="cadran" viewBox="0 0 200 118">
          <path class="piste" d="M 20 105 A 80 80 0 0 1 180 105"/>
          <path class="zone" d="M 21.2 91.1 A 80 80 0 0 1 178.8 91.1"/>
          <line class="grad" x1="100" y1="17" x2="100" y2="29"/>
          <line class="grad" x1="21.2" y1="91.1" x2="31" y2="92.8"/>
          <line class="grad" x1="178.8" y1="91.1" x2="169" y2="92.8"/>
          <g id="aiguille"><line x1="100" y1="105" x2="100" y2="38"/><circle cx="100" cy="105" r="7" fill="#e3b34c"/></g>
        </svg>
        <div id="angle">--°</div>
        <div class="boutons">
          <button class="b m" data-a="gauche">◀ """ + str(PAS_BOUTON) + """°</button>
          <button class="b m" data-a="centre">Centre</button>
          <button class="b m" data-a="droite">""" + str(PAS_BOUTON) + """° ▶</button>
        </div>
        <input type="range" id="curseur" min="-""" + str(LIMITE_DEG) + """" max=\"""" + str(LIMITE_DEG) + """" step="5" value="0">
        <div class="sep"></div>
        <div class="voyants">
          <div><span class="voyant" id="v_avant"></span>Avant <div class="petit" id="vu_avant"></div></div>
          <div><span class="voyant" id="v_arriere"></span>Arrière <div class="petit" id="vu_arriere"></div></div>
        </div>
        <div class="sep"></div>
        <div class="info"><span>Alimenté</span><span class="val" id="m_actif">-</span></div>
        <div class="info"><span>Calibré</span><span class="val" id="m_calib">-</span></div>
        <div class="info"><span>Angle précis</span><span class="val" id="m_angle">-</span></div>
        <div class="ligne"><span class="lib">Mouvements naturels</span><div class="inter" id="vivant"></div></div>
        <div class="boutons" style="margin:6px 0 0"><button class="b" id="g_non">« Non »</button><button class="b" id="g_surpris">Surpris</button>
          <button class="b" id="calib">↻ Recalibrer</button></div>
        <div class="petit" id="mmsg"></div>
      </section>
    </div>

    <div class="grille">
      <section class="carte">
        <h2>🎵 Musique</h2>
        <div class="lecteur" id="lecteur"><div class="disque"></div><div style="min-width:0;flex:1"><div class="petit">En cours</div><div id="mu_titre">rien</div></div>
          <button class="b" id="mu_stop" title="Arrêter">■</button></div>
        <div style="display:flex;gap:8px">
          <input class="champ" id="mu_q" list="mu_liste" placeholder="Radio, genre, fichier, lien YouTube ou yt: titre">
          <datalist id="mu_liste"></datalist>
          <button class="b or" id="mu_jouer">▶</button>
        </div>
        <div class="ligne" style="margin-top:8px"><span class="lib">Volume</span><input type="range" id="mu_vol" min="0" max="100" step="5" style="flex:2"></div>
        <div class="petit" id="mu_msg"></div>
      </section>

      <section class="carte">
        <h2>🗣️ Voix</h2>
        <div id="vx_liste"></div>
        <input class="champ" id="vx_phrase" style="width:100%;margin-top:10px;font-size:13px" placeholder="Phrase de test">
        <div class="petit" id="vx_msg" style="margin-top:6px"></div>
      </section>

      <section class="carte">
        <h2>🔔 Sons</h2>
        <div id="sons"></div>
        <input type="file" id="son_fichier" accept="audio/*" style="display:none">
        <div class="petit" id="son_msg"></div>
      </section>

      <section class="carte">
        <h2>👀 Yeux</h2>
        <div class="yeux"><div class="oeil" id="o_g"></div><div class="oeil d" id="o_d"></div></div>
        <div class="info"><span>Mode</span><span class="val" id="yeuxmode">-</span></div>
        <div class="boutons" style="margin-bottom:0"><button class="b" id="testyeux">Tester la rotation</button></div>
      </section>

      <section class="carte" id="t_sansfil">
        <h2>📡 Bluetooth et AirPlay</h2>
        <label class="coche"><input type="checkbox" id="sf_bluetooth"><span><b>Bluetooth</b>
          <small id="sf_bluetooth_msg">-</small></span></label>
        <label class="coche"><input type="checkbox" id="sf_airplay"><span><b>AirPlay</b>
          <small id="sf_airplay_msg">-</small></span></label>
        <div class="petit" style="margin-top:6px">Le son du téléphone passe par le volume musique et baisse quand C-3PO écoute ou parle.</div>
      </section>

      <section class="carte" id="t_rappels">
        <h2>⏰ Minuteurs et rappels</h2>
        <div id="rp_liste"></div>
        <div style="display:flex;gap:8px;margin-top:6px">
          <input class="champ" id="rp_min" type="number" min="0.5" step="0.5" placeholder="min" style="flex:0 0 72px">
          <input class="champ" id="rp_txt" placeholder="Message (vide = minuteur)">
          <button class="b or" id="rp_go">+</button>
        </div>
        <div class="petit" id="rp_msg" style="margin-top:6px">À la voix : « C-3PO, rappelle-moi de sortir le linge dans 20 minutes »</div>
      </section>

      <section class="carte" id="t_visages">
        <h2>🧑 Visages connus</h2>
        <div id="vc_liste"></div>
        <div style="display:flex;gap:8px;margin-top:6px">
          <input class="champ" id="vc_nom" placeholder="Prénom de la personne devant la caméra">
          <button class="b or" id="vc_go">Enregistrer</button>
        </div>
        <div class="petit" id="vc_msg" style="margin-top:6px"></div>
      </section>

      <section class="carte" id="t_memoire">
        <h2>🧠 Mémoire</h2>
        <div id="me_liste" style="max-height:220px;overflow-y:auto"></div>
        <div style="display:flex;gap:8px;margin-top:6px">
          <input class="champ" id="me_txt" placeholder="Ajouter un souvenir...">
          <button class="b or" id="me_go">+</button>
        </div>
        <div class="petit" style="margin-top:6px">À la voix : « C-3PO, retiens que j'adore le jazz »</div>
      </section>

      <section class="carte" id="t_systeme">
        <h2>🖥️ Système</h2>
        <div class="info"><span>Température</span><span class="val" id="s_temp">-</span></div>
        <div class="info"><span>Processeur</span><span class="val" id="s_cpu">-</span></div>
        <div class="info"><span>Mémoire</span><span class="val" id="s_ram">-</span></div>
        <div class="info"><span>Alimentation</span><span class="val" id="s_alim">-</span></div>
        <div class="info"><span>Allumé depuis</span><span class="val" id="s_up">-</span></div>
        <div class="sep"></div>
        <div class="petit" id="s_version">-</div>
        <button class="b or" id="maj" style="width:100%;margin-top:10px">⬇️ Mettre à jour et redémarrer</button>
        <div class="petit" id="maj_msg" style="margin-top:6px"></div>
      </section>

      <section class="carte" id="t_wifi">
        <h2>📶 Wi-Fi</h2>
        <div class="info"><span>Réseau</span><span class="val" id="w_reseau">-</span></div>
        <div class="info"><span>Adresse</span><span class="val" id="w_ip">-</span></div>
        <div id="w_liste" style="margin-top:8px"></div>
        <div style="display:flex;gap:8px;margin-top:8px">
          <input class="champ" id="w_ssid" placeholder="Nom du réseau">
          <button class="b" id="w_scan" title="Chercher les réseaux">↻</button>
        </div>
        <label class="coche" style="padding:6px 0;border:0"><input type="checkbox" id="w_ent"><span>Réseau avec identifiant
          <small>école, entreprise, eduroam… (e-mail + mot de passe)</small></span></label>
        <input class="champ" id="w_id" type="email" autocomplete="username" placeholder="Adresse e-mail / identifiant"
               style="width:100%;margin-top:2px;display:none">
        <div style="display:flex;gap:8px;margin-top:8px">
          <input class="champ" id="w_mdp" type="password" placeholder="Mot de passe (vide si ouvert)">
          <button class="b or" id="w_go">Connecter</button>
        </div>
        <div class="petit" id="w_msg" style="margin-top:6px"></div>
      </section>

      <section class="carte" id="t_acces">
        <h2>🔑 Accès IA (LiveKit)</h2>
        <div class="info"><span>État</span><span class="val" id="a_etat">-</span></div>
        <div class="info"><span>Serveur</span><span class="val" id="a_url" style="overflow:hidden;text-overflow:ellipsis;max-width:60%">-</span></div>
        <div class="info"><span>Clé</span><span class="val" id="a_cle">-</span></div>
        <input class="champ" id="a_url_in" style="width:100%;margin-top:8px" placeholder="URL : wss://ton-projet.livekit.cloud">
        <input class="champ" id="a_cle_in" style="width:100%;margin-top:8px" placeholder="API key (vide = garder l'actuelle)">
        <input class="champ" id="a_secret_in" type="password" style="width:100%;margin-top:8px" placeholder="API secret (vide = garder l'actuel)">
        <div style="display:flex;gap:8px;margin-top:8px">
          <button class="b" id="a_tester" style="flex:1">Tester</button>
          <button class="b or" id="a_save" style="flex:2">Enregistrer et redémarrer</button>
        </div>
        <div class="petit" id="a_msg" style="margin-top:6px">Clés : cloud.livekit.io → Settings → API Keys</div>
      </section>

      <section class="carte">
        <h2>📷 Vision</h2>
        <div class="info"><span>Caméra</span><span class="val" id="c_fps">-</span></div>
        <div class="info"><span>Détecteur</span><span class="val" id="c_det">-</span></div>
        <div class="info"><span>Visages</span><span class="val" id="c_vis">0</span></div>
      </section>

      <section class="carte" id="t_reboot">
        <h2>🔁 Dernier redémarrage</h2>
        <div class="info"><span>Démarré le</span><span class="val" id="r_boot">-</span></div>
        <div class="info"><span>Arrêt précédent</span><span class="val" id="r_arret">-</span></div>
        <div class="petit" id="r_detail"></div>
        <div id="r_tension" style="margin-top:4px"></div>
        <div class="petit" id="r_vie"></div>
        <div class="petit" id="r_err" style="margin-top:4px"></div>
        <div id="r_codes" style="margin-top:6px"></div>
      </section>
    </div>

    <section class="carte console" id="t_console">
      <div class="cbarre"><div class="titre">⌨️ Console</div>
        <div class="choix" id="logsrc"><button data-s="tout" class="on">Tout</button><button data-s="client">Client</button><button data-s="agent">Agent</button></div>
        <input class="champ" id="logfiltre" placeholder="Filtrer...">
        <button class="b2" id="logpause">⏸ Pause</button>
        <button class="b2" id="logbas">⤓ Bas</button>
        <button class="b2" id="logeff">Effacer</button>
      </div>
      <pre id="console"></pre>
    </section>
  </main>
<script>
const $ = id => document.getElementById(id);
const ETATS = { absent:"Robot absent (agent.py lancé ?)", initializing:"Démarrage...",
  listening:"Prêt", thinking:"🤔 Réfléchit...", speaking:"🔊 Parle...", ecoute:"🎙️ Je t'écoute...",
  transcription:"⏳ Compris, je réfléchis..." };
let ws, appuye = false, glisse = false, reglageVol = false, reglageMus = false;
const envoyer = o => { if (ws && ws.readyState === 1) ws.send(JSON.stringify(o)); };

// ---------- console ----------
let logs = [], logSrc = "tout", logPause = false, logFiltre = "";
const ERR = /error|erreur|traceback|exception|❌|failed|échec/i, WARN = /warn|⚠️|attention/i;
function ligneLog(e) {
  const d = document.createElement("div");
  d.className = e.s + (ERR.test(e.l) ? " err" : WARN.test(e.l) ? " warn" : "");
  const h = document.createElement("span"); h.className = "h";
  h.textContent = e.t + (e.s === "agent" ? " [agent] " : " ");
  d.append(h, e.l);
  return d;
}
const logVisible = e => (logSrc === "tout" || e.s === logSrc) && (!logFiltre || e.l.toLowerCase().includes(logFiltre));
function redessinerLogs() {
  const c = $("console"), f = document.createDocumentFragment();
  logs.filter(logVisible).forEach(e => f.appendChild(ligneLog(e)));
  c.replaceChildren(f); c.scrollTop = c.scrollHeight;
}
function ajouterLogs(lst, init) {
  if (init) logs = [];
  logs.push(...lst);
  if (logs.length > 1500) logs.splice(0, logs.length - 1500);
  if (logPause) return;
  if (init) return redessinerLogs();
  const c = $("console"), enBas = c.scrollHeight - c.scrollTop - c.clientHeight < 40;
  lst.filter(logVisible).forEach(e => c.appendChild(ligneLog(e)));
  while (c.childNodes.length > 1500) c.removeChild(c.firstChild);
  if (enBas) c.scrollTop = c.scrollHeight;
}
document.querySelectorAll("#logsrc button").forEach(b => b.onclick = () => {
  logSrc = b.dataset.s;
  document.querySelectorAll("#logsrc button").forEach(x => x.classList.toggle("on", x === b));
  redessinerLogs();
});
$("logfiltre").oninput = e => { logFiltre = e.target.value.trim().toLowerCase(); redessinerLogs(); };
$("logpause").onclick = () => {
  logPause = !logPause;
  $("logpause").textContent = logPause ? "▶ Reprendre" : "⏸ Pause";
  $("logpause").classList.toggle("on", logPause);
  if (!logPause) redessinerLogs();
};
$("logbas").onclick = () => { const c = $("console"); c.scrollTop = c.scrollHeight; };
$("logeff").onclick = () => { logs = []; $("console").replaceChildren(); };

$("maj").onclick = () => {
  if (!confirm("Récupérer la dernière version (git pull) et redémarrer le robot ?")) return;
  $("maj").disabled = true; $("maj_msg").textContent = "⬇️ En cours...";
  envoyer({ type: "maj" });
};

// ---------- Wi-Fi ----------
let wifiListe = [];
const barres = s => [25, 50, 70, 85].map((m, i) => `<i class="${s >= m ? "on" : ""}" style="height:${4 + i * 3}px"></i>`).join("");
const echap = t => String(t).replace(/[&<>"']/g, c => ({ "&":"&amp;", "<":"&lt;", ">":"&gt;", '"':"&quot;", "'":"&#39;" }[c]));
function choisirWifi(i) {
  $("w_ssid").value = wifiListe[i].ssid; $("w_mdp").value = "";
  document.querySelectorAll(".wres").forEach((e, j) => e.classList.toggle("choisi", i === j));
  $("w_mdp").style.display = wifiListe[i].securise ? "" : "none";
  $("w_ent").checked = !!wifiListe[i].entreprise; majEnt();
  (wifiListe[i].entreprise ? $("w_id") : wifiListe[i].securise ? $("w_mdp") : $("w_go")).focus();
}
function majEnt() { $("w_id").style.display = $("w_ent").checked ? "" : "none"; if ($("w_ent").checked) $("w_mdp").style.display = ""; }
$("w_ent").onchange = majEnt;
function connecterWifi() {
  const ssid = $("w_ssid").value.trim();
  if (!ssid) { $("w_msg").textContent = "Choisis ou écris un réseau"; return; }
  const identite = $("w_ent").checked ? $("w_id").value.trim() : "";
  if ($("w_ent").checked && (!identite || !$("w_mdp").value)) { $("w_msg").textContent = "Il faut l'adresse e-mail et le mot de passe"; return; }
  envoyer({ type: "wifi", action: "connecter", ssid, mdp: $("w_mdp").value, identite });
  $("w_mdp").value = "";
}
$("w_scan").onclick = () => { $("w_msg").textContent = "Recherche des réseaux..."; envoyer({ type: "wifi", action: "scanner" }); };
$("w_go").onclick = connecterWifi;
$("w_mdp").onkeydown = e => { if (e.key === "Enter") connecterWifi(); };
$("w_ssid").oninput = () => { $("w_mdp").style.display = ""; };

// ---------- accès IA ----------
function acces(action) {
  if (action === "enregistrer" && !confirm("Enregistrer ces identifiants et redémarrer le robot ?")) return;
  envoyer({ type: "acces", action, url: $("a_url_in").value, cle: $("a_cle_in").value, secret: $("a_secret_in").value });
}
$("a_tester").onclick = () => acces("tester");
$("a_save").onclick = () => acces("enregistrer");

// ---------- Bluetooth / AirPlay ----------
["bluetooth", "airplay"].forEach(c => $("sf_" + c).onchange = e => envoyer({ type: "sansfil", cle: c, on: e.target.checked }));

// ---------- tête, visages, mémoire, rappels ----------
$("vivant").onclick = () => envoyer({ type: "vivant", on: !$("vivant").classList.contains("on") });
$("g_non").onclick = () => envoyer({ type: "geste", nom: "non" });
$("g_surpris").onclick = () => envoyer({ type: "geste", nom: "surpris" });
$("vc_go").onclick = () => envoyer({ type: "visage", action: "enregistrer", nom: $("vc_nom").value });
$("vc_nom").onkeydown = e => { if (e.key === "Enter") $("vc_go").click(); };
let connus = [];
function oublierVisage(i) { const nom = connus[i]; if (nom && confirm("Oublier le visage de " + nom + " ?")) envoyer({ type: "visage", action: "supprimer", nom }); }
function ajouterSouvenir() { const t = $("me_txt").value.trim(); if (t) envoyer({ type: "memoire", action: "ajouter", texte: t }); $("me_txt").value = ""; }
$("me_go").onclick = ajouterSouvenir;
$("me_txt").onkeydown = e => { if (e.key === "Enter") ajouterSouvenir(); };
function oublierSouvenir(i) { envoyer({ type: "memoire", action: "supprimer", index: i }); }
function ajouterRappel() {
  const m = parseFloat($("rp_min").value);
  if (!(m > 0)) { $("rp_msg").textContent = "Indique une durée en minutes"; return; }
  envoyer({ type: "rappel", action: "ajouter", minutes: m, texte: $("rp_txt").value.trim() });
  $("rp_min").value = ""; $("rp_txt").value = "";
}
$("rp_go").onclick = ajouterRappel;
$("rp_txt").onkeydown = e => { if (e.key === "Enter") ajouterRappel(); };
$("bandeau_ok").onclick = () => { $("bandeau").style.display = "none"; envoyer({ type: "rappel", action: "stop" }); };
let rappels = [], decalage = 0;
function duree(s) { s = Math.max(0, Math.round(s)); const h = Math.floor(s / 3600), m = Math.floor(s % 3600 / 60), x = s % 60;
  return h ? `${h} h ${String(m).padStart(2, "0")}` : `${m}:${String(x).padStart(2, "0")}`; }
function dessinerRappels() {
  const t = Date.now() / 1000 + decalage, ic = { minuteur: "⏱️", alarme: "🔔", rappel: "📝" };
  $("rp_liste").innerHTML = rappels.length ? rappels.map(r => `<div class="ligne-liste"><span>${ic[r.type] || "⏰"}</span>
    <div class="txt">${echap(r.texte || r.type)}<small>${new Date(r.quand * 1000).toLocaleTimeString("fr-FR", { hour: "2-digit", minute: "2-digit" })}</small></div>
    <span class="compte">${duree(r.quand - t)}</span><button title="Annuler" onclick="envoyer({type:'rappel',action:'annuler',id:${r.id}})">✕</button></div>`).join("")
    : '<div class="vide-liste">Aucun minuteur en cours</div>';
}
setInterval(() => { if (rappels.length) dessinerRappels(); }, 1000);

function envoyerPhoto() { envoyer({ type: "photo", texte: $("ph_texte").value }); $("ph_texte").value = ""; $("ph_msg").textContent = ""; }
$("ph_envoyer").onclick = envoyerPhoto;
$("ph_texte").onkeydown = e => { if (e.key === "Enter") envoyerPhoto(); };

function voixCmd(action, id) { envoyer({ type: "voix", action, id, phrase: $("vx_phrase").value }); }

function connecter() {
  ws = new WebSocket((location.protocol === "https:" ? "wss://" : "ws://") + location.host + "/ws");
  ws.onmessage = e => {
    const d = JSON.parse(e.data);
    if (d.type === "log") { ajouterLogs(d.lignes, d.init); return; }
    if (d.type === "etat") {
      $("etat").textContent = ETATS[d.etat] || d.etat; $("parler").disabled = d.etat === "absent";
      document.body.dataset.etat = d.etat;
      $("etat_txt").textContent = { listening:"Dis « C-3PO » ou maintiens le bouton", ecoute:"Parle, je t'écoute...",
        speaking:"C-3PO parle", thinking:"Il réfléchit...", transcription:"Il a compris, il réfléchit...",
        absent:"L'agent IA n'est pas dans la salle", initializing:"Démarrage..." }[d.etat] || "";
    }
    if (d.type === "hp") $("hp").classList.toggle("on", d.on);
    if (d.type === "suivi") $("suivi").classList.toggle("on", d.on);
    if (d.type === "motcle") $("motcle").classList.toggle("on", d.on);
    if (d.type === "micro_source") {
      $("mic_robot").classList.toggle("on", d.source === "robot"); $("mic_pc").classList.toggle("on", d.source === "pc");
      if (d.source === "robot" && micpc) arreterMicPc();
    }
    if (d.type === "micro") { $("vumic").style.width = d.niveau + "%";
      $("vumic").style.background = d.niveau > 92 ? "#e74c3c" : d.niveau > 35 ? "#2ecc71" : "#7f8c8d"; }
    if (d.type === "volume" && !reglageVol) { $("volume").value = d.valeur; $("vval").textContent = d.valeur + " %"; }
    if (d.type === "visages") {
      let grand = -1, aire = 0;
      d.boites.forEach((b, i) => { if (b[2] * b[3] > aire) { aire = b[2] * b[3]; grand = i; } });
      $("boites").innerHTML = d.boites.map((b, i) =>
        `<div class="boite${i === grand ? " cible" : ""}" style="left:${b[0]*100}%;top:${b[1]*100}%;width:${b[2]*100}%;height:${b[3]*100}%">${
          d.noms && d.noms[i] ? `<span class="etiquette">${echap(d.noms[i])}</span>` : ""}</div>`).join("");
      $("nbv").textContent = d.boites.length ? d.boites.length + " visage" + (d.boites.length > 1 ? "s" : "") : "aucun visage";
      $("c_vis").textContent = d.boites.length;
    }
    if (d.type === "musique") {
      $("mu_titre").textContent = d.titre || "rien";
      $("lecteur").classList.toggle("joue", !!d.titre);
      if (!reglageMus) $("mu_vol").value = d.volume;
      $("mu_liste").innerHTML = d.fichiers.map(f => `<option value="${f.replace(/"/g, "&quot;")}">`).join("");
    }
    if (d.type === "musique_msg") $("mu_msg").textContent = d.msg;
    if (d.type === "version") { $("s_version").textContent = "Version : " + d.texte; $("maj").disabled = false; }
    if (d.type === "maj") { $("maj_msg").textContent = d.msg; if (d.fin && !d.msg.startsWith("🔄")) $("maj").disabled = false; }
    if (d.type === "wifi") {
      $("w_reseau").innerHTML = !d.nm ? "NetworkManager absent" : d.ap ? '<span class="chaud">Point d’accès « C-3PO »</span>'
        : d.reseau ? '<span class="ok">' + echap(d.reseau) + "</span>" : d.filaire ? "Câble" : '<span class="brulant">aucun</span>';
      $("w_ip").textContent = (d.ip || []).join(" · ") || "-";
      if (d.reseaux) {
        wifiListe = d.reseaux;
        $("w_liste").innerHTML = d.reseaux.length ? d.reseaux.map((r, i) => `<div class="wres" onclick="choisirWifi(${i})">
          <span class="barres">${barres(r.signal)}</span><span class="nom">${r.actuel ? "✓ " : ""}${echap(r.ssid)}</span>
          <span class="petit">${r.entreprise ? "🔒 e-mail" : r.securise ? "🔒" : "ouvert"}</span></div>`).join("")
          : '<div class="petit">' + (d.ap ? "Pas de recherche possible en point d'accès : écris le nom du réseau." : "Aucun réseau trouvé.") + "</div>";
        if (d.msg === undefined) $("w_msg").textContent = "";
      }
      if (d.msg !== undefined) $("w_msg").textContent = d.msg;
    }
    if (d.type === "acces") {
      $("a_etat").innerHTML = d.ok ? '<span class="ok">connecté</span>' : '<span class="brulant">' + echap(d.etat) + "</span>";
      $("a_url").textContent = d.url || "-"; $("a_url").title = d.url || ""; $("a_cle").textContent = d.cle || "-";
      if (!$("a_url_in").value && d.url && !d.url.includes("ton-projet")) $("a_url_in").value = d.url;
      if (d.msg !== undefined) $("a_msg").textContent = d.msg;
      if (d.msg && d.msg.startsWith("✅ Enregistré")) { $("a_cle_in").value = ""; $("a_secret_in").value = ""; }
    }
    if (d.type === "vivant") $("vivant").classList.toggle("on", d.on);
    if (d.type === "sansfil") ["bluetooth", "airplay"].forEach(c => {
      $("sf_" + c).checked = d[c].on; $("sf_" + c + "_msg").textContent = d[c].msg; });
    if (d.type === "connus") {
      connus = d.noms;
      $("vc_liste").innerHTML = d.noms.length ? d.noms.map((n, i) => `<div class="ligne-liste"><span>${d.presents.includes(n) ? "🟢" : "⚪"}</span>
        <div class="txt">${echap(n)}</div><button title="Oublier" onclick="oublierVisage(${i})">✕</button></div>`).join("")
        : '<div class="vide-liste">Personne pour l’instant</div>';
      if (d.msg !== undefined) $("vc_msg").textContent = d.msg;
      else if (!d.ok) $("vc_msg").textContent = "Modèle de reconnaissance en préparation...";
      else if ($("vc_msg").textContent.startsWith("Modèle")) $("vc_msg").textContent = "";
      if (d.msg && d.msg.startsWith("✅")) $("vc_nom").value = "";
    }
    if (d.type === "memoire") {
      $("me_liste").innerHTML = d.souvenirs.length ? d.souvenirs.map((m, i) => `<div class="ligne-liste"><div class="txt">${echap(m.texte)}
        <small>${echap(m.date || "")}</small></div><button title="Oublier" onclick="oublierSouvenir(${i})">✕</button></div>`).join("")
        : '<div class="vide-liste">Rien en mémoire pour l’instant</div>';
    }
    if (d.type === "rappels") { rappels = d.liste; decalage = d.maintenant - Date.now() / 1000; dessinerRappels(); }
    if (d.type === "rappel_msg") $("rp_msg").textContent = d.msg;
    if (d.type === "alerte") { $("bandeau_txt").textContent = d.texte; $("bandeau").style.display = "flex";
      setTimeout(() => { $("bandeau").style.display = "none"; }, 30000); }
    if (d.type === "photo_msg") $("ph_msg").textContent = d.msg;
    if (d.type === "photo_flash") {
      const v = document.querySelector('img[src*="stream.mjpg"]');
      if (v) { v.classList.remove("flash"); void v.offsetWidth; v.classList.add("flash"); }
    }
    if (d.type === "voix") {
      if (!$("vx_phrase").value) $("vx_phrase").value = d.phrase;
      $("vx_liste").innerHTML = d.liste.map(v => `<div class="vxl${v.id === d.choisie ? " on" : ""}">
        <span>${v.id === d.choisie ? "✓ " : ""}${v.nom}</span>
        <span><button title="Écouter" onclick="voixCmd('tester','${v.id}')">▶</button>${v.id === d.choisie ? "" :
        `<button title="Garder cette voix" onclick="voixCmd('choisir','${v.id}')">Choisir</button>`}</span></div>`).join("");
      if (d.msg !== undefined) $("vx_msg").textContent = d.msg;
    }
    if (d.type === "sons") {
      $("sons").innerHTML = d.sons.map(x => `<div class="son"><div class="n">${x.nom}
        <small>${x.fichier ? "🎵 " + x.fichier.replace(/</g, "&lt;") : "par défaut"}</small></div><div class="actions">
        <button title="Écouter sur le robot" onclick="testerSon('${x.id}')">▶</button>
        <button title="Importer un fichier" onclick="importerSon('${x.id}')">📂</button>
        ${x.fichier ? `<button title="Revenir au son par défaut" onclick="resetSon('${x.id}')">↺</button>` : ""}</div></div>`).join("");
    }
    if (d.type === "redemarrage") {
      $("r_boot").textContent = d.boot || "?";
      const a = $("r_arret"); a.textContent = d.arret;
      a.className = d.arret.startsWith("brutal") ? "brulant" : d.arret === "propre" ? "" : "chaud";
      $("r_detail").textContent = d.detail;
      $("r_tension").innerHTML = d.sous_tension === null ? "" : d.sous_tension > 0
        ? `<span class="brulant">⚠️ ${d.sous_tension} alerte(s) de sous-tension avant l'arrêt</span>` : "Pas de sous-tension avant l'arrêt";
      $("r_vie").textContent = d.vie && d.vie.avant_boot ? `Dernier signe du robot : ${d.vie.heure}, ${d.vie.temp ?? "?"} °C, alim ${d.vie.alim ?? "?"}` : "";
      $("r_err").textContent = d.erreurs.length ? "Dernières erreurs : " + d.erreurs.join(" | ") : "";
      $("r_codes").textContent = d.codes.join("  ");
    }
    if (d.type === "aimants") {
      $("v_avant").classList.toggle("on", d.avant); $("v_arriere").classList.toggle("on", d.arriere);
      const deg = a => a === null || a === undefined ? "" : "(vu à " + (a > 0 ? "+" : "") + a + "°)";
      $("vu_avant").textContent = deg(d.vus.avant); $("vu_arriere").textContent = deg(d.vus.arriere);
    }
    if (d.type === "yeux") {
      ["o_g", "o_d"].forEach(id => { $(id).classList.remove("parle", "musique", "repos", "alerte"); $(id).classList.add(d.mode); });
      $("yeuxmode").textContent = { parle:"parle (rotation)", musique:"musique (zones opposées)", repos:"repos (respiration)", alerte:"alerte (clignote)" }[d.mode];
      $("testyeux").textContent = d.test ? "Arrêter le test" : "Tester la rotation";
      $("testyeux").dataset.test = d.test ? "1" : "";
    }
    if (d.type === "systeme") {
      const t = $("s_temp");
      t.textContent = d.temp === null ? "?" : d.temp + " °C";
      t.className = d.temp >= 75 ? "brulant" : d.temp >= 65 ? "chaud" : "";
      $("s_cpu").textContent = d.cpu + " %"; $("s_ram").textContent = d.ram === null ? "?" : d.ram + " %";
      $("s_alim").textContent = d.alim; $("s_up").textContent = d.uptime;
      $("c_fps").textContent = d.cam_ok ? d.fps + " img/s" : "absente"; $("c_det").textContent = d.detecteur;
    }
    if (d.type === "moteur") {
      $("angle").textContent = d.calibre ? (d.angle > 0 ? "+" : "") + Math.round(d.angle) + "°" : "non calibré";
      if (!glisse && d.calibre) { $("curseur").value = Math.round(d.angle); aiguille(d.angle); }
      document.querySelectorAll(".m").forEach(b => b.disabled = !d.calibre || d.occupe);
      $("curseur").disabled = !d.calibre || d.occupe;
      $("calib").disabled = d.occupe;
      if (d.msg !== null && d.msg !== undefined) $("mmsg").textContent = d.msg;
      $("m_actif").textContent = d.actif ? "oui" : "non";
      $("m_calib").textContent = d.calibre ? "oui" : (d.occupe ? "en cours..." : "non");
      $("m_angle").textContent = d.calibre ? (d.angle > 0 ? "+" : "") + d.angle + "°" : "-";
    }
    if (d.type === "chat") {
      const m = document.createElement("div");
      m.className = "msg " + d.role; m.textContent = d.texte;
      $("chat").appendChild(m); $("chat").scrollTop = $("chat").scrollHeight;
    }
  };
  ws.onclose = () => { $("etat").textContent = "Déconnecté du Pi"; $("parler").disabled = true;
    document.body.dataset.etat = "absent"; $("etat_txt").textContent = "Reconnexion..."; setTimeout(connecter, 2000); };
}
connecter();

function presser(on) { if (on === appuye) return; appuye = on; $("parler").classList.toggle("on", on); envoyer({ type:"ptt", on }); }
const b = $("parler");
b.addEventListener("pointerdown", () => presser(true));
["pointerup", "pointerleave", "pointercancel"].forEach(ev => b.addEventListener(ev, () => presser(false)));

$("hp").onclick = () => envoyer({ type:"hp", on: !$("hp").classList.contains("on") });
$("volume").oninput = () => { reglageVol = true; $("vval").textContent = $("volume").value + " %";
  envoyer({ type:"volume", valeur: +$("volume").value }); };
$("volume").onchange = () => { reglageVol = false; };
// --- micro du PC (debug) ---
let micpc = null;
function arreterMicPc() {
  if (!micpc) return;
  micpc.stream.getTracks().forEach(t => t.stop()); micpc.ctx.close(); micpc = null;
}
async function micPc() {
  $("micmsg").textContent = "";
  if (!window.isSecureContext) {
    $("micmsg").innerHTML = `Le navigateur exige HTTPS : <a style="color:#5dade2" href="https://${location.hostname}:""" + str(PORT_WEB_HTTPS) + """">ouvrir en HTTPS</a>`;
    return;
  }
  try {
    const stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true } });
    const ctx = new AudioContext();
    const src = ctx.createMediaStreamSource(stream);
    const proc = ctx.createScriptProcessor(2048, 1, 1);
    src.connect(proc); proc.connect(ctx.destination);
    proc.onaudioprocess = e => {
      const inp = e.inputBuffer.getChannelData(0), out = new Int16Array(inp.length);
      for (let i = 0; i < inp.length; i++) out[i] = Math.max(-1, Math.min(1, inp[i])) * 32767;
      e.outputBuffer.getChannelData(0).fill(0);
      if (ws && ws.readyState === 1) ws.send(out.buffer);
    };
    micpc = { stream, ctx };
    envoyer({ type:"micro_source", source:"pc", rate: ctx.sampleRate });
  } catch (err) { $("micmsg").textContent = "Micro du PC refusé : " + err.message; }
}
$("mic_pc").onclick = () => { if (!micpc) micPc(); };
$("mic_robot").onclick = () => { arreterMicPc(); $("micmsg").textContent = ""; envoyer({ type:"micro_source", source:"robot" }); };
// --- sons personnalisables ---
let sonCible = null;
function importerSon(id) { sonCible = id; $("son_fichier").value = ""; $("son_fichier").click(); }
$("son_fichier").onchange = async () => {
  const f = $("son_fichier").files[0];
  if (!f || !sonCible) return;
  if (f.size > 10 * 1024 * 1024) { $("son_msg").textContent = "Fichier trop gros (10 Mo max)"; return; }
  $("son_msg").textContent = "Envoi...";
  const fd = new FormData(); fd.append("fichier", f);
  try {
    const r = await fetch("/son/" + sonCible, { method: "POST", body: fd });
    const j = await r.json();
    $("son_msg").textContent = r.ok ? "Son remplacé ✅" : "Erreur : " + j.erreur;
  } catch (e) { $("son_msg").textContent = "Erreur d'envoi : " + e.message; }
};
async function resetSon(id) { $("son_msg").textContent = ""; await fetch("/son/" + id, { method: "DELETE" }); }
async function testerSon(id) { await fetch("/son/" + id + "/tester", { method: "POST" }); }
$("motcle").onclick = () => envoyer({ type:"motcle", on: !$("motcle").classList.contains("on") });
$("suivi").onclick = () => envoyer({ type:"suivi", on: !$("suivi").classList.contains("on") });
function jouer() {
  const q = $("mu_q").value.trim();
  if (!q) { $("mu_msg").textContent = "Écris une radio, un genre ou un nom de fichier"; return; }
  $("mu_msg").textContent = "Recherche...";
  envoyer({ type:"musique", action:"jouer", recherche:q });
}
$("mu_jouer").onclick = jouer;
$("mu_q").onkeydown = e => { if (e.key === "Enter") jouer(); };
$("mu_q").oninput = () => { $("mu_msg").textContent = ""; };
$("mu_stop").onclick = () => { $("mu_msg").textContent = ""; envoyer({ type:"musique", action:"stop" }); };
$("mu_vol").oninput = () => { reglageMus = true; envoyer({ type:"musique", action:"volume", valeur:+$("mu_vol").value }); };
$("mu_vol").onchange = () => { reglageMus = false; };
$("testyeux").onclick = () => envoyer({ type:"yeux", test: !$("testyeux").dataset.test });
document.querySelectorAll(".m").forEach(bt => bt.onclick = () => envoyer({ type:"moteur", action: bt.dataset.a }));
function aiguille(a) { $("aiguille").style.transform = `rotate(${a}deg)`; }
$("curseur").oninput = () => { glisse = true; $("angle").textContent = $("curseur").value + "°"; aiguille(+$("curseur").value); };
$("curseur").onchange = () => { glisse = false; envoyer({ type:"moteur", action:"angle", valeur: +$("curseur").value }); };
$("calib").onclick = () => envoyer({ type:"moteur", action:"calibrer" });
</script></body></html>"""
PAGE = PAGE.replace("__VOLMAX__", str(VOLUME_MAX))


# ---------- accès LiveKit ----------
FICHIER_ENV = os.path.join(BASE, ".env.local")
EXEMPLES_ENV = ("ton-projet", "APIxxxxxxxx", "xxxxxxxx")


async def verifier_livekit(url, cle, secret):
    """None si les identifiants marchent, sinon un message d'erreur lisible."""
    if not (url and cle and secret) or any(x in url + cle + secret for x in EXEMPLES_ENV):
        return "identifiants absents (à remplir dans la tuile Accès IA)"
    if not url.startswith(("wss://", "ws://", "https://", "http://")):
        return "l'URL doit commencer par wss://"
    lk = None
    try:
        lk = api.LiveKitAPI(url, cle, secret)
        await asyncio.wait_for(lk.room.list_rooms(api.ListRoomsRequest()), 10)
        return None
    except asyncio.TimeoutError:
        return "serveur injoignable (pas d'internet ?)"
    except Exception as e:
        t = str(e)
        if "401" in t or "unauthorized" in t.lower() or "invalid" in t.lower():
            return "clé ou secret refusés par LiveKit"
        if "Cannot connect" in t or "Name or service" in t or "resolve" in t.lower():
            return "serveur injoignable (pas d'internet ou URL fausse)"
        return t[:160]
    finally:
        if lk:
            try:
                await lk.aclose()
            except Exception:
                pass


def lire_env():
    vals = {}
    try:
        with open(FICHIER_ENV) as f:
            for l in f:
                if "=" in l and not l.lstrip().startswith("#"):
                    k, v = l.split("=", 1)
                    vals[k.strip()] = v.strip().strip('"').strip("'")
    except FileNotFoundError:
        pass
    return vals


def ecrire_env(url, cle, secret):
    """Remplace les 3 valeurs LiveKit dans .env.local en gardant le reste du fichier."""
    nouv = {"LIVEKIT_URL": url, "LIVEKIT_API_KEY": cle, "LIVEKIT_API_SECRET": secret}
    lignes = []
    try:
        with open(FICHIER_ENV) as f:
            lignes = f.read().splitlines()
    except FileNotFoundError:
        pass
    vus = set()
    for i, l in enumerate(lignes):
        k = l.split("=", 1)[0].strip()
        if k in nouv and "=" in l and not l.lstrip().startswith("#"):
            lignes[i] = f"{k}={nouv[k]}"
            vus.add(k)
    lignes += [f"{k}={v}" for k, v in nouv.items() if k not in vus]
    tmp = FICHIER_ENV + ".tmp"
    with open(tmp, "w") as f:
        f.write("\n".join(lignes) + "\n")
        f.flush()
        os.fsync(f.fileno())
    os.chmod(tmp, 0o600)
    os.replace(tmp, FICHIER_ENV)


def masquer(cle):
    return cle[:5] + "…" + cle[-3:] if len(cle) > 10 else ("•" * len(cle) if cle else "")


# ---------- Wi-Fi (NetworkManager) ----------
WIFI_AP = "robot-ap"                    # profil créé par wifi/wifi_secours.sh
WIFI_OCCUPE = "/tmp/robot-wifi-occupe"  # le script de secours n'intervient pas pendant une connexion


async def commande(*args, timeout=60):
    p = await asyncio.create_subprocess_exec(*args, stdin=asyncio.subprocess.DEVNULL,
                                             stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
    try:
        out, _ = await asyncio.wait_for(p.communicate(), timeout)
    except asyncio.TimeoutError:
        p.kill()
        return 124, "délai dépassé"
    return p.returncode, out.decode(errors="replace").strip()


def subprocess_absent(programme):
    import shutil
    return shutil.which(programme) is None


def champs_nmcli(ligne):
    """Découpe une ligne « nmcli -t » (les « : » des valeurs sont échappés en « \\: »)."""
    return [c.replace("\\:", ":") for c in re.split(r"(?<!\\):", ligne)]


# ---------- Bluetooth et AirPlay (installés par sansfil/installer.sh) ----------
NOM_SANS_FIL = "C-3PO"
PIN_BLUETOOTH = "2376"          # à changer aussi dans sansfil/installer.sh
AIDE_BT = "/usr/local/sbin/robot-bt"
SILENCE_FIN_S = 3.0             # s sans son reçu = le téléphone a arrêté de jouer


class SourceExterne:
    """Un programme qui sort du son 48 kHz mono s16 quand un téléphone joue (AirPlay, Bluetooth).
    Le son va dans le canal musique du mixeur."""
    def __init__(self, client, cle, titre, cmd):
        self.client, self.cle, self.titre, self.cmd = client, cle, titre, cmd
        self.proc, self.actif, self.muet, self.dernier = None, False, False, 0.0

    async def tourner(self):
        """Lance le programme et lit son son jusqu'à ce qu'il s'arrête."""
        try:
            self.proc = await asyncio.create_subprocess_exec(
                *self.cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                start_new_session=True)
        except FileNotFoundError as e:
            print(f"⚠️ {self.cle} : programme absent ({e.filename}) — lance ./sansfil/installer.sh")
            return
        surveillance = asyncio.ensure_future(self._surveiller())
        asyncio.ensure_future(self._erreurs())
        try:
            while True:
                data = await self.proc.stdout.read(4096)
                if not data:
                    break
                if len(data) >= 2 and np.abs(np.frombuffer(data[:len(data) // 2 * 2], np.int16)).max() > 40:
                    self.dernier = time.monotonic()        # vrai son (pas du silence)
                elif not self.actif:
                    continue
                if not self.actif:
                    self.actif = True
                    await self.client.externe_debut(self)
                c = self.client
                if not self.muet and len(c.mus) < RATE * 2 // 2:      # son en direct : max 0,5 s d'avance
                    c.mus += data
        finally:
            surveillance.cancel()
            self.arreter()
            if self.actif:
                self.actif = False
                await self.client.externe_fin(self)

    async def _erreurs(self):
        """Affiche dans la console ce que le programme écrit en cas de problème."""
        try:
            while True:
                l = await self.proc.stderr.readline()
                if not l:
                    return
                l = l.decode(errors="replace").strip()
                if l:
                    print(f"   [{self.cle.split(':')[0]}] {l[:200]}")
        except Exception:
            pass

    async def _surveiller(self):
        while True:
            await asyncio.sleep(0.5)
            if self.actif and time.monotonic() - self.dernier > SILENCE_FIN_S:
                self.actif, self.muet = False, False
                await self.client.externe_fin(self)

    def arreter(self):
        if self.proc and self.proc.returncode is None:
            try:
                os.killpg(self.proc.pid, 9)
            except Exception:
                pass


class Client:
    def __init__(self):
        self.room = None            # créée dans lancer(), une fois la boucle asyncio démarrée
        self.loop = None
        self.suivi = SUIVI_DEMARRAGE
        self.vu_le = 0.0
        self.retour_fait = True
        self.nb_visages = -1
        self.derniers_aimants = {"avant": None, "arriere": None}
        self.aimants = (False, False)
        self.systeme = None
        self.redemarrage = None
        self.yeux = Yeux()
        self.camera = Camera(sur_visages=self.sur_visages)
        self.mot_cle = MotCle(MOT_CLE_MOTS, MOT_CLE_REGEX, self.sur_mot_cle)
        self.vad, self.vad_flux, self.vad_parle = None, None, False
        try:
            from livekit.plugins import silero
            self.vad = silero.VAD.load(min_silence_duration=VAD_SILENCE, activation_threshold=VAD_SEUIL)
            print("🗣️ Fin de phrase : Silero VAD")
        except Exception as e:
            print("⚠️ Silero VAD indisponible (fin de phrase au volume) :", e)
        try:
            self.moteur = Moteur(log=print)
        except Exception as e:
            print("⚠️ Moteur indisponible :", e)
            self.moteur = None
        self.sockets = set()
        self.logs_attente = []           # lignes de console à envoyer à la page
        self.code_sortie = 0             # 42 = lancer.sh relance tout (mise à jour)
        self.livekit = {"ok": False, "msg": "connexion..."}
        self.sans_agent_depuis = None
        self.reco = Reconnaissance()
        self.reconnus = []               # [(centre_x, centre_y, nom, instant)] dernières reconnaissances
        self.vus = {}                    # prénom -> dernière fois vu
        self.salues = {}                 # prénom -> dernière salutation
        self.enregistrement = None       # prénom en cours d'enregistrement depuis la page
        self.derniers_visages = []
        self.vivant = self.charger_reglages().get("vivant", VIVANT_DEMARRAGE)
        self.tete_base = None            # angle autour duquel il bouge en parlant
        self.prochain_geste = 0.0
        self.prochain_regard = time.monotonic() + 40
        self.rappels = self.charger_rappels()
        r = self.charger_reglages()
        self.sans_fil = {"bluetooth": bool(r.get("bluetooth", False)), "airplay": bool(r.get("airplay", False))}
        self.sans_fil_msg = {"bluetooth": "", "airplay": ""}
        self.externes = {}               # clé -> SourceExterne en cours (airplay, bt:MAC)
        self.wifi_occupe = False
        self.maj_en_cours = False
        self.etat = "absent"
        self.appuye = False
        self.fin_en_attente = False
        self.mot_cle_actif = MOT_CLE_ACTIF
        self.tour = None              # question lancée par le mot-clé
        self.ecoute_suivante = 0.0    # heure à laquelle C-3PO a demandé à écouter la réponse
        self.bruit_db = -60.0         # bruit ambiant estimé
        from collections import deque
        self.historique_db = deque(maxlen=300)    # 3 s de niveaux micro (hors question)
        self.source_micro = "robot"   # "robot" ou "pc" (micro du navigateur, pour le debug)
        self.pc_buf, self.pc_rate, self.ws_micro_pc = bytearray(), RATE, None
        self.hp_actif = True
        reglages = self.charger_reglages()
        self.volume = reglages.get("volume", 100)
        self.volume_musique = reglages.get("volume_musique", 60)
        self.voix_choisie = reglages.get("voix", voix_robot.PAR_DEFAUT)
        if self.voix_choisie not in voix_robot.PREREGLAGES:
            self.voix_choisie = voix_robot.PAR_DEFAUT
        self.titre_musique = None
        self.voix, self.mus, self.effets = bytearray(), bytearray(), bytearray()
        self.mus_proc, self.mus_tache = None, None
        self.mus_annexes = []
        self.sons_perso = {}
        self.dernier_appel = 0.0
        self.moteur_msg = ""

    # --- réglages enregistrés ---
    @staticmethod
    def charger_reglages():
        try:
            with open(FICHIER_REGLAGES) as f:
                return json.load(f)
        except Exception:
            return {}

    def enregistrer_reglages(self):
        try:
            with open(FICHIER_REGLAGES, "w") as f:
                json.dump({"volume": self.volume, "volume_musique": self.volume_musique,
                           "voix": self.voix_choisie, "vivant": self.vivant,
                           "bluetooth": self.sans_fil["bluetooth"], "airplay": self.sans_fil["airplay"]}, f)
        except Exception as e:
            print("⚠️ Réglages non enregistrés :", e)

    # --- diffusion vers la page web ---
    async def diffuser(self, msg):
        for ws in list(self.sockets):
            try:
                await ws.send_json(msg)
            except Exception:
                self.sockets.discard(ws)

    def maj_etat(self, etat):
        self.etat = etat
        if etat == "listening" and self.ecoute_suivante:
            if time.monotonic() - self.ecoute_suivante < 60:   # demande récente : on ouvre le micro
                asyncio.ensure_future(self.ouvrir_tour_suite())
            self.ecoute_suivante = 0.0
        self.yeux.regler(etat == "speaking")
        asyncio.ensure_future(self.diffuser(self.etat_yeux()))
        asyncio.ensure_future(self.diffuser({"type": "etat", "etat": etat}))

    def etat_yeux(self):
        return {"type": "yeux", "mode": self.yeux.mode(), "test": self.yeux.test}

    def etat_aimants(self):
        return {"type": "aimants", "avant": self.aimants[0], "arriere": self.aimants[1],
                "vus": self.derniers_aimants}

    def nom_detecteur(self):
        d = self.camera.detecteur
        if not d or not d.ok:
            return "aucun"
        return "YuNet" if d.yunet is not None else "Haar"

    # --- surveillance des aimants (20 fois/s) et du système (toutes les 2 s) ---
    async def surveiller(self):
        n_prec, t_prec, tick = self.camera.n, time.monotonic(), 0
        while True:
            await asyncio.sleep(0.05)
            tick += 1
            self.yeux.musique = self.titre_musique is not None
            mode = self.yeux.mode()
            if mode != getattr(self, "mode_yeux", None):
                self.mode_yeux = mode
                await self.diffuser(self.etat_yeux())
            m = self.moteur
            if m:
                etat = (m.avant.btn.is_pressed, m.arriere.btn.is_pressed)
                if etat != self.aimants:
                    for i, nom in enumerate(("avant", "arriere")):
                        if etat[i] and not self.aimants[i]:
                            self.derniers_aimants[nom] = round(m.angle()) if m.calibre else None
                    self.aimants = etat
                    await self.diffuser(self.etat_aimants())
            if tick % 40 == 0:
                s = await asyncio.to_thread(stats_systeme)
                maintenant = time.monotonic()
                s["fps"] = round((self.camera.n - n_prec) / (maintenant - t_prec), 1)
                n_prec, t_prec = self.camera.n, maintenant
                s.update({"type": "systeme", "cam_ok": self.camera.ok, "detecteur": self.nom_detecteur()})
                self.systeme = s
                await self.diffuser(s)
                if tick % 400 == 0:                    # signe de vie toutes les 20 s
                    await asyncio.to_thread(ecrire_vie, False, s)
                if m:
                    await self.diffuser(self.etat_moteur())

    def etat_moteur(self, occupe=None):
        m = self.moteur
        if not m:
            return {"type": "moteur", "angle": 0, "calibre": False, "actif": False, "occupe": True, "msg": "Moteur indisponible"}
        return {"type": "moteur", "angle": round(m.angle(), 1), "calibre": m.calibre, "actif": bool(m.EN.value),
                "occupe": m.occupe() if occupe is None else occupe, "msg": self.moteur_msg}

    async def diffuser_moteur(self, msg=None, occupe=None):
        if msg is not None:
            self.moteur_msg = msg
        await self.diffuser(self.etat_moteur(occupe))

    # --- moteur ---
    async def calibrer(self):
        if not self.moteur or self.moteur.occupe():
            return
        await self.diffuser_moteur("🧭 Calibrage en cours...", occupe=True)
        ok = await asyncio.to_thread(self.moteur.calibrer)
        if ok is False:                                # un raté arrive (pas perdu) : on réessaie une fois
            print("🧭 Nouvel essai de calibrage...")
            ok = await asyncio.to_thread(self.moteur.calibrer)
        if ok is None:
            return
        await self.diffuser_moteur("✅ Calibré, tête centrée" if ok else "❌ Aimant avant non trouvé : tourne la tête vers l'avant et recalibre")

    async def commande_moteur(self, action, valeur=None):
        m = self.moteur
        if not m:
            return
        if action == "calibrer":
            await self.calibrer()
            return
        if m.occupe():
            await self.diffuser_moteur("Moteur occupé")
            return
        if not m.calibre:
            await self.diffuser_moteur("Calibre d'abord le moteur")
            return
        cibles = {"gauche": m.angle() - PAS_BOUTON, "droite": m.angle() + PAS_BOUTON, "centre": 0}
        try:
            cible = cibles[action] if action in cibles else float(valeur)
        except (TypeError, ValueError):
            return
        cible = max(-LIMITE_DEG, min(LIMITE_DEG, cible))
        await self.diffuser_moteur(f"→ {cible:+.0f}°", occupe=True)
        await asyncio.to_thread(m.aller_angle, cible)
        await self.diffuser_moteur("")

    # --- visages : affichage + suivi avec le moteur ---
    def sur_visages(self, boites):
        """Appelé depuis le thread de détection."""
        if self.loop:
            self.loop.call_soon_threadsafe(lambda: asyncio.ensure_future(self.traiter_visages(boites)))

    def nom_de(self, b):
        """Prénom reconnu pour cette boîte (reconnaissance récente au même endroit)."""
        cx, cy, t = b[0] + b[2] / 2, b[1] + b[3] / 2, time.monotonic()
        for x, y, nom, quand in self.reconnus:
            if t - quand < 2.5 and abs(x - cx) < 0.12 and abs(y - cy) < 0.15:
                return nom
        return None

    async def traiter_visages(self, boites):
        self.derniers_visages = boites
        if boites or self.nb_visages != 0:          # n'envoie pas en boucle quand il n'y a personne
            await self.diffuser({"type": "visages", "boites": boites, "noms": [self.nom_de(b) for b in boites]})
        self.nb_visages = len(boites)
        if boites:
            self.vu_le, self.retour_fait = time.monotonic(), False
        m = self.moteur
        if not (self.suivi and m and m.calibre) or m.occupe():
            return
        if boites:
            x, y, w, h = max(boites, key=lambda b: b[2] * b[3])     # le plus grand visage
            ecart = ((x + w / 2) - 0.5) * CAM_FOV_H * SUIVI_SENS
            if abs(ecart) > ZONE_MORTE:
                cible = max(-LIMITE_DEG, min(LIMITE_DEG, m.angle() + ecart * SUIVI_GAIN))
                if abs(cible - m.angle()) >= 1:
                    asyncio.ensure_future(self.bouger(cible))
        elif RETOUR_CENTRE_S and not self.retour_fait and time.monotonic() - self.vu_le > RETOUR_CENTRE_S:
            self.retour_fait = True
            asyncio.ensure_future(self.bouger(0))

    async def bouger(self, cible, doux=False):
        await asyncio.to_thread(self.moteur.aller_angle, cible, doux)
        await self.diffuser_moteur()

    # --- mouvements naturels de la tête ---
    def tete_libre(self):
        m = self.moteur
        return bool(self.vivant and m and m.calibre and not m.occupe())

    async def animer_tete(self):
        import random
        etat_prec = None
        while True:
            await asyncio.sleep(0.2)
            m, t = self.moteur, time.monotonic()
            if self.etat == "speaking" and etat_prec != "speaking" and m and m.calibre:
                self.tete_base, self.prochain_geste = m.angle(), t + 0.6
            if etat_prec == "speaking" and self.etat != "speaking" and self.tete_base is not None:
                if self.tete_libre() and not self.derniers_visages:
                    asyncio.ensure_future(self.bouger(self.tete_base, doux=True))
                self.tete_base = None
            etat_prec = self.etat
            if not self.tete_libre():
                continue
            if self.etat == "speaking" and self.tete_base is not None:
                if t >= self.prochain_geste:            # petits mouvements pendant qu'il parle
                    self.prochain_geste = t + random.uniform(*PAROLE_INTERVALLE)
                    if self.derniers_visages:           # suit quelqu'un : bouge autour de l'angle actuel
                        self.tete_base = m.angle()
                    cible = self.tete_base + random.uniform(-PAROLE_AMPLITUDE, PAROLE_AMPLITUDE)
                    asyncio.ensure_future(self.bouger(cible, doux=True))
            elif (self.etat == "listening" and not self.tour and not self.appuye
                  and t - self.vu_le > REGARD_APRES_S and t >= self.prochain_regard):
                self.prochain_regard = t + random.uniform(*REGARD_INTERVALLE)
                asyncio.ensure_future(self.regarder_autour())

    async def regarder_autour(self):
        """Au repos, sans personne : un ou deux coups d'œil, puis retour au centre."""
        import random
        for _ in range(random.choice((1, 1, 2))):
            if not self.tete_libre() or self.derniers_visages or self.etat != "listening":
                return
            await self.bouger(random.uniform(-REGARD_AMPLITUDE, REGARD_AMPLITUDE), doux=True)
            await asyncio.sleep(random.uniform(1.5, 3.5))
        if self.tete_libre() and not self.derniers_visages:
            await self.bouger(random.uniform(-5, 5), doux=True)

    async def attendre_tete(self, maxi=1.5):
        fin = time.monotonic() + maxi
        while self.moteur and self.moteur.occupe() and time.monotonic() < fin:
            await asyncio.sleep(0.05)
        return self.tete_libre()

    async def geste(self, nom):
        if not await self.attendre_tete():
            return "occupé"
        a = self.moteur.angle()
        if nom == "non":
            for d in (-NON_AMPLITUDE, NON_AMPLITUDE, -NON_AMPLITUDE * 0.6, NON_AMPLITUDE * 0.6, 0):
                await asyncio.to_thread(self.moteur.aller_angle, a + d)
        elif nom == "surpris":
            await asyncio.to_thread(self.moteur.aller_angle, a + (6 if a <= 0 else -6))
            await asyncio.sleep(0.25)
            await asyncio.to_thread(self.moteur.aller_angle, a, True)
        await self.diffuser_moteur()
        return "ok"

    async def se_tourner(self):
        """Mot-clé entendu : se tourne vers la personne (visage visible), ou la cherche du regard."""
        if not self.suivi or not self.tete_libre():
            return
        m = self.moteur
        if self.derniers_visages:
            x, y, w, h = max(self.derniers_visages, key=lambda b: b[2] * b[3])
            ecart = ((x + w / 2) - 0.5) * CAM_FOV_H * SUIVI_SENS
            if abs(ecart) > ZONE_MORTE:
                await self.bouger(m.angle() + ecart)           # correction complète d'un coup
            return
        depart = m.angle()
        for cible in (depart - 30, depart + 30):               # cherche quelqu'un, 2 coups d'œil max
            await self.bouger(cible, doux=True)
            await asyncio.sleep(0.6)
            if self.derniers_visages:
                return                                         # le suivi prend le relais
        await self.bouger(depart, doux=True)

    # --- reconnaissance des visages ---
    def boucle_reconnaissance(self):
        """Thread : identifie les visages ~1,5 fois par seconde."""
        cv2 = getattr(self.reco, "cv2", None)
        while True:
            time.sleep(1 / RECO_HZ)
            det = self.camera.detecteur
            if not (self.reco.ok and det and det.yunet is not None and self.camera.frame):
                continue
            bruts = list(det.bruts)
            if not bruts:
                continue
            try:
                img = cv2.imdecode(np.frombuffer(self.camera.frame, np.uint8), cv2.IMREAD_COLOR)
                echelle = img.shape[1] / DETECT_RES[0]
                bruts.sort(key=lambda f: -f[2] * f[3])
                trouves = []
                for f in bruts[:3]:
                    v = self.reco.empreinte(img, f, echelle)
                    if self.enregistrement and f is bruts[0]:
                        self.enregistrement["empreintes"].append(v)
                    nom, _ = self.reco.identifier(v)
                    if nom:
                        cx = (f[0] + f[2] / 2) / DETECT_RES[0]
                        cy = (f[1] + f[3] / 2) / DETECT_RES[1]
                        trouves.append((cx, cy, nom, time.monotonic()))
                self.reconnus = trouves
                if trouves and self.loop:
                    self.loop.call_soon_threadsafe(self.personnes_vues, [t[2] for t in trouves])
            except Exception as e:
                print("⚠️ Reconnaissance :", e)
                time.sleep(2)

    def personnes_vues(self, noms):
        t = time.monotonic()
        for nom in noms:
            nouveau = t - self.vus.get(nom, 0) > PRESENT_S
            self.vus[nom] = t
            if nouveau:
                print(f"🧑 Reconnu : {nom}")
            if (t - self.salues.get(nom, -1e9) > SALUT_APRES_S and t - self.debut > 15 and self.agent()
                    and self.etat == "listening" and not self.tour and not self.appuye):
                self.salues[nom] = t
                asyncio.ensure_future(self.rpc_agent("personne", nom))

    def presents(self):
        t = time.monotonic()
        return [n for n, quand in self.vus.items() if t - quand < PRESENT_S]

    async def rpc_agent(self, methode, payload=""):
        a = self.agent()
        if not a:
            return None
        try:
            return await self.room.local_participant.perform_rpc(
                destination_identity=a.identity, method=methode, payload=payload, response_timeout=10)
        except Exception as e:
            print(f"⚠️ RPC {methode} :", e)
            return None

    def etat_visages_connus(self, msg=None):
        return {"type": "connus", "noms": sorted(self.reco.connus), "ok": self.reco.ok,
                "presents": self.presents(), **({"msg": msg} if msg is not None else {})}

    async def enregistrer_visage(self, nom):
        nom = nom.strip()[:40]
        if not nom:
            return await self.diffuser(self.etat_visages_connus("Écris d'abord un prénom"))
        if not self.reco.ok:
            return await self.diffuser(self.etat_visages_connus("Reconnaissance pas prête (modèle en téléchargement ?)"))
        if self.enregistrement:
            return
        if len(self.derniers_visages) != 1:
            return await self.diffuser(self.etat_visages_connus(
                "Il faut exactement un visage devant la caméra" if self.derniers_visages else "Aucun visage détecté"))
        self.enregistrement = {"nom": nom, "empreintes": []}
        await self.diffuser(self.etat_visages_connus(f"📸 Regarde la caméra, {nom}... bouge un peu la tête"))
        fin = time.monotonic() + 10
        while len(self.enregistrement["empreintes"]) < ECHANTILLONS and time.monotonic() < fin:
            await asyncio.sleep(0.3)
        empreintes, self.enregistrement = self.enregistrement["empreintes"], None
        if len(empreintes) < 3:
            return await self.diffuser(self.etat_visages_connus("❌ Visage pas assez visible, réessaie"))
        self.reco.ajouter(nom, empreintes)
        self.salues[nom] = time.monotonic()           # pas de salutation juste après l'enregistrement
        print(f"🧑 Visage enregistré : {nom} ({len(empreintes)} images)")
        await self.diffuser(self.etat_visages_connus(f"✅ {nom} enregistré"))

    # --- mémoire (fichier partagé avec agent.py) ---
    @staticmethod
    def lire_memoire():
        try:
            with open(FICHIER_MEMOIRE) as f:
                return [m for m in json.load(f) if isinstance(m, dict) and m.get("texte")]
        except Exception:
            return []

    def etat_memoire(self):
        return {"type": "memoire", "souvenirs": self.lire_memoire()}

    async def commande_memoire(self, d):
        liste = self.lire_memoire()
        if d.get("action") == "ajouter" and str(d.get("texte", "")).strip():
            liste.append({"texte": str(d["texte"]).strip()[:300], "date": time.strftime("%d/%m/%Y")})
        elif d.get("action") == "supprimer":
            i = d.get("index")
            if isinstance(i, int) and 0 <= i < len(liste):
                liste.pop(i)
        else:
            return
        tmp = FICHIER_MEMOIRE + ".tmp"
        with open(tmp, "w") as f:
            json.dump(liste, f, ensure_ascii=False, indent=1)
        os.replace(tmp, FICHIER_MEMOIRE)
        await self.rpc_agent("memoire")
        await self.diffuser(self.etat_memoire())

    # --- minuteurs, rappels, alarmes ---
    @staticmethod
    def charger_rappels():
        try:
            with open(FICHIER_RAPPELS) as f:
                return [r for r in json.load(f) if "quand" in r]
        except Exception:
            return []

    def sauver_rappels(self):
        tmp = FICHIER_RAPPELS + ".tmp"
        with open(tmp, "w") as f:
            json.dump(self.rappels, f, ensure_ascii=False)
        os.replace(tmp, FICHIER_RAPPELS)

    @staticmethod
    def decrire_duree(s):
        s = int(round(s))
        h, m, sec = s // 3600, s % 3600 // 60, s % 60
        if h:
            return f"{h} h {m:02d}"
        if m:
            return f"{m} min" + (f" {sec} s" if sec and m < 10 else "")
        return f"{sec} s"

    def ajouter_rappel(self, d):
        import datetime as dt
        maintenant = time.time()
        type_ = d.get("type") if d.get("type") in ("minuteur", "rappel", "alarme") else "rappel"
        texte = str(d.get("texte") or "").strip()[:200]
        if d.get("dans"):
            quand = maintenant + max(1.0, float(d["dans"]))
        elif d.get("heure"):
            m = re.match(r"^\s*(\d{1,2})\s*[:hH]\s*(\d{2})?", str(d["heure"]))
            if not m:
                return "Heure illisible : donne-la au format HH:MM."
            h, mi = int(m.group(1)), int(m.group(2) or 0)
            if not (0 <= h < 24 and 0 <= mi < 60):
                return "Heure invalide."
            if d.get("date"):
                try:
                    jour = dt.date.fromisoformat(str(d["date"]))
                except ValueError:
                    return "Date illisible : donne-la au format AAAA-MM-JJ."
            else:
                jour = dt.date.today()
            cible = dt.datetime.combine(jour, dt.time(h, mi))
            if not d.get("date") and cible.timestamp() <= maintenant:
                cible += dt.timedelta(days=1)
            quand = cible.timestamp()
            if quand <= maintenant:
                return "Cette heure est déjà passée."
        else:
            return "Il faut une durée ou une heure."
        n = max([r["id"] for r in self.rappels] + [0]) + 1
        self.rappels.append({"id": n, "type": type_, "texte": texte, "quand": quand})
        self.rappels.sort(key=lambda r: r["quand"])
        self.sauver_rappels()
        heure = time.strftime("%H:%M", time.localtime(quand))
        jour = "" if time.strftime("%d", time.localtime(quand)) == time.strftime("%d") else \
            " demain" if quand - maintenant < 2 * 86400 else time.strftime(" le %d/%m", time.localtime(quand))
        print(f"⏰ {type_.capitalize()} n°{n} : {texte or '-'} à {heure}{jour}")
        asyncio.ensure_future(self.diffuser(self.etat_rappels()))
        dans = self.decrire_duree(quand - maintenant)
        if type_ == "minuteur":
            return f"Minuteur réglé : {dans}{' pour ' + texte if texte else ''} (sonnera à {heure})."
        if type_ == "alarme":
            return f"Alarme réglée à {heure}{jour}{' : ' + texte if texte else ''} (dans {dans})."
        return f"Rappel programmé à {heure}{jour} : {texte or 'rappel'} (dans {dans})."

    def lister_rappels(self):
        if not self.rappels:
            return "Aucun minuteur, rappel ou alarme en cours."
        maintenant = time.time()
        return " ; ".join(f"n°{r['id']} {r['type']}{' « ' + r['texte'] + ' »' if r['texte'] else ''} à "
                          f"{time.strftime('%H:%M', time.localtime(r['quand']))} "
                          f"(dans {self.decrire_duree(r['quand'] - maintenant)})" for r in self.rappels)

    def annuler_rappel(self, numero=None, texte=None):
        avant = len(self.rappels)
        if numero:
            self.rappels = [r for r in self.rappels if r["id"] != int(numero)]
        elif texte and texte.strip().lower() in ("tous", "tout", "toutes"):
            self.rappels = []
        elif texte:
            t = musique.normaliser(texte)
            self.rappels = [r for r in self.rappels if t not in musique.normaliser(r["texte"] + " " + r["type"])]
        n = avant - len(self.rappels)
        if not n:
            return "Rien à annuler avec ces indications. " + self.lister_rappels()
        self.sauver_rappels()
        asyncio.ensure_future(self.diffuser(self.etat_rappels()))
        return f"Annulé ({n})."

    async def rpc_rappel(self, d):
        a = d.get("action")
        if a == "ajouter":
            return self.ajouter_rappel(d)
        if a == "lister":
            return self.lister_rappels()
        if a == "annuler":
            return self.annuler_rappel(d.get("numero"), d.get("texte"))
        return "Action inconnue."

    def etat_rappels(self):
        return {"type": "rappels", "liste": self.rappels, "maintenant": time.time()}

    def son_alarme(self, type_):
        s = lambda ms: bytes(int(RATE * ms / 1000) * 2)
        if type_ == "minuteur":
            motif = self.ton(1320, 110, 0.3) + s(70) + self.ton(1320, 110, 0.3) + s(70) + self.ton(1760, 200, 0.3)
        elif type_ == "alarme":
            motif = b"".join(self.ton(f, 140, 0.35) + s(40) for f in (988, 1319, 988, 1319))
        else:
            motif = self.ton(784, 160, 0.25) + s(40) + self.ton(1047, 260, 0.25, 1175)
        repetitions = 4 if type_ == "alarme" else 2
        return (motif + s(450)) * repetitions

    async def surveiller_rappels(self):
        # rappels manqués pendant que le robot était éteint
        t = time.time()
        rates = [r for r in self.rappels if r["quand"] < t - RAPPEL_RETARD_MAX]
        if rates:
            print(f"⏰ {len(rates)} rappel(s) manqué(s) depuis longtemps, ignoré(s)")
            self.rappels = [r for r in self.rappels if r not in rates]
            self.sauver_rappels()
        while True:
            await asyncio.sleep(1)
            t = time.time()
            dus = [r for r in self.rappels if r["quand"] <= t]
            if not dus:
                continue
            self.rappels = [r for r in self.rappels if r["quand"] > t]
            self.sauver_rappels()
            await self.diffuser(self.etat_rappels())
            for r in dus:
                await self.sonner(r, retard=t - r["quand"] > 60)

    async def sonner(self, r, retard=False):
        print(f"⏰ Ça sonne : {r['type']} {r['texte'] or ''}")
        self.yeux.alerte_fin = time.monotonic() + ALERTE_S
        await self.diffuser(self.etat_yeux())
        await self.diffuser({"type": "alerte", "texte": f"⏰ {r['type'].capitalize()} {r['texte']}".strip()})
        self.effets += self.son_alarme(r["type"])
        attente = len(self.effets) / 2 / RATE
        await asyncio.sleep(attente + 0.3)
        fin = time.monotonic() + 20                       # laisse finir une question en cours
        while (self.tour or self.appuye) and time.monotonic() < fin:
            await asyncio.sleep(0.3)
        await self.rpc_agent("annonce", json.dumps({"type": r["type"], "texte": r["texte"], "retard": retard}))

    def arreter_alerte(self):
        if time.monotonic() < self.yeux.alerte_fin:
            self.yeux.alerte_fin = 0.0
            asyncio.ensure_future(self.diffuser(self.etat_yeux()))

    # --- mise à jour depuis la page (git pull + redémarrage) ---
    async def mettre_a_jour(self):
        if self.maj_en_cours:
            return
        self.maj_en_cours = True
        racine = os.path.dirname(BASE)

        async def cmd(*args):
            p = await asyncio.create_subprocess_exec(*args, cwd=racine, stdout=asyncio.subprocess.PIPE,
                                                     stderr=asyncio.subprocess.STDOUT)
            out, _ = await p.communicate()
            texte = out.decode(errors="replace").strip()
            if texte:
                print(texte)
            return p.returncode, texte

        async def msg(t, fin=False):
            print(t)
            await self.diffuser({"type": "maj", "msg": t, "fin": fin})

        try:
            await msg("⬇️ Mise à jour : git pull...")
            _, avant = await cmd("git", "rev-parse", "HEAD")
            code, sortie = await cmd("git", "pull", "--ff-only")
            await cmd("sync")
            if code != 0:
                return await msg("❌ git pull a échoué (voir la console). Rien n'est redémarré.", True)
            _, apres = await cmd("git", "rev-parse", "HEAD")
            if avant == apres:
                return await msg("✅ Déjà à jour, pas besoin de redémarrer.", True)
            _, changes = await cmd("git", "diff", "--name-only", avant, apres)
            code, _ = await cmd(sys.executable, "-m", "py_compile", "agent/agent.py", "agent/client.py",
                                "agent/voix.py", "agent/musique.py", "moteur/moteur.py")
            if code != 0:
                return await msg("❌ Le nouveau code contient une erreur (voir la console) : pas de redémarrage.", True)
            if "install.sh" in changes.split():
                await msg("⚠️ install.sh a changé : lance ./install.sh sur le Pi après le redémarrage.")
            await msg("🔄 Mis à jour, redémarrage du robot... (la page revient dans ~20 s)", True)
            await asyncio.sleep(1)
            self.code_sortie = 42
            os.kill(os.getpid(), __import__("signal").SIGTERM)
        finally:
            self.maj_en_cours = False

    def version(self):
        try:
            import subprocess
            r = subprocess.run(["git", "log", "-1", "--format=%h · %cd · %s", "--date=format:%d/%m %H:%M"],
                               cwd=os.path.dirname(BASE), capture_output=True, text=True, timeout=5)
            return r.stdout.strip()[:90] or "?"
        except Exception:
            return "?"

    # --- Bluetooth et AirPlay ---
    def etat_sans_fil(self):
        def info(cle):
            prefixe = "bt:" if cle == "bluetooth" else "airplay"
            actifs = [s for k, s in self.externes.items() if k.startswith(prefixe) and s.actif]
            if not self.sans_fil[cle]:
                txt = "désactivé"
            elif actifs:
                txt = "▶ en lecture" + (" : " + actifs[0].titre.split(" : ", 1)[1] if " : " in actifs[0].titre else "")
            elif self.sans_fil_msg[cle]:
                txt = self.sans_fil_msg[cle]
            elif cle == "bluetooth":
                txt = f"visible sous « {NOM_SANS_FIL} » · code {PIN_BLUETOOTH}"
            else:
                txt = f"visible sous « {NOM_SANS_FIL} » sur le Wi-Fi"
            return {"on": self.sans_fil[cle], "msg": txt}
        return {"type": "sansfil", "bluetooth": info("bluetooth"), "airplay": info("airplay")}

    async def regler_sans_fil(self, cle, on):
        self.sans_fil[cle] = bool(on)
        self.enregistrer_reglages()
        print(f"📡 {cle.capitalize()} {'activé' if on else 'désactivé'}")
        await self.appliquer_sans_fil(cle)

    async def appliquer_sans_fil(self, cle):
        self.sans_fil_msg[cle] = ""
        if cle == "bluetooth":
            code, sortie = await commande("sudo", "-n", AIDE_BT, "activer" if self.sans_fil[cle] else "desactiver",
                                          timeout=90)
            print(f"🔵 robot-bt : {sortie.strip()[-200:] or '(rien)'} (code {code})")
            if code != 0 and self.sans_fil[cle]:
                self.sans_fil_msg[cle] = ("⚠️ pas installé : lance ./sansfil/installer.sh sur le Pi"
                                          if "password" in sortie or "sudo" in sortie or code == 1 else f"⚠️ {sortie[-120:]}")
                print("⚠️ Bluetooth :", sortie[-200:])
            if not self.sans_fil[cle]:
                for k in [k for k in self.externes if k.startswith("bt:")]:
                    self.externes.pop(k).arreter()
        else:
            src = self.externes.pop("airplay", None)
            if src:
                src.arreter()
            if self.sans_fil[cle]:
                asyncio.ensure_future(self.boucle_airplay())
        await self.diffuser(self.etat_sans_fil())

    async def boucle_airplay(self):
        """shairport-sync sort le son AirPlay (44,1 kHz stéréo) ; sox le convertit pour le mixeur."""
        if "airplay" in self.externes:
            return
        cmd = ["sh", "-c", f"exec shairport-sync -a '{NOM_SANS_FIL}' -o stdout | "
               "sox -q --buffer 2048 -t raw -r 44100 -e signed -b 16 -c 2 - "
               f"-t raw -r {RATE} -e signed -b 16 -c 1 -"]
        while self.sans_fil["airplay"]:
            if subprocess_absent("shairport-sync"):
                self.sans_fil_msg["airplay"] = "⚠️ pas installé : lance ./sansfil/installer.sh sur le Pi"
                await self.diffuser(self.etat_sans_fil())
                return
            src = SourceExterne(self, "airplay", "📱 AirPlay", cmd)
            self.externes["airplay"] = src
            print(f"📱 AirPlay prêt (« {NOM_SANS_FIL} »)")
            await src.tourner()
            if self.externes.get("airplay") is not src:      # désactivé entre-temps
                return
            self.externes.pop("airplay", None)
            if self.sans_fil["airplay"]:
                print("⚠️ AirPlay arrêté, relance dans 5 s")
                await asyncio.sleep(5)

    async def boucle_bluetooth(self):
        """Repère les téléphones connectés en Bluetooth (bluez-alsa) et lit leur son."""
        derniere_confiance = 0.0
        while True:
            await asyncio.sleep(3)
            if not self.sans_fil["bluetooth"]:
                continue
            code, sortie = await commande("bluealsa-cli", "list-pcms", timeout=10)
            if code != 0:
                continue
            macs = {m.replace("_", ":") for m in re.findall(r"dev_([0-9A-Fa-f_]{17})/a2dpsnk/source", sortie)}
            for mac in macs:
                cle = "bt:" + mac
                if cle in self.externes:
                    continue
                _, info = await commande("bluetoothctl", "--timeout", "2", "info", mac, timeout=10)
                nom = re.search(r"^\s*(?:Alias|Name): (.+)$", info, re.M)
                titre = "🔵 Bluetooth : " + (nom.group(1).strip() if nom else mac)
                print(f"🔵 Connecté en Bluetooth : {titre.split(' : ', 1)[1]}")
                src = SourceExterne(self, cle, titre, [
                    "arecord", "-q", "-D", f"bluealsa:DEV={mac},PROFILE=a2dp", "-f", "S16_LE",
                    "-r", str(RATE), "-c", "1", "-t", "raw"])
                self.externes[cle] = src
                asyncio.ensure_future(self._bt_lire(cle, src))
            if time.monotonic() - derniere_confiance > 30:     # reconnexion automatique des appareils appairés
                derniere_confiance = time.monotonic()
                await commande("sudo", "-n", AIDE_BT, "confiance", timeout=30)

    async def _bt_lire(self, cle, src):
        await src.tourner()
        if self.externes.get(cle) is src:
            self.externes.pop(cle, None)
            print(f"🔵 Bluetooth déconnecté : {src.titre.split(' : ', 1)[1]}")
        await self.diffuser(self.etat_sans_fil())

    async def externe_debut(self, src):
        if self.mus_proc:                         # le téléphone remplace la musique en cours
            await self.arreter_musique(annoncer=False)
        self.titre_musique = src.titre
        print(f"▶️ {src.titre}")
        await self.diffuser(self.etat_musique())
        await self.diffuser(self.etat_sans_fil())

    async def externe_fin(self, src):
        if self.titre_musique == src.titre and not self.mus_proc:
            self.titre_musique = None
            self.mus.clear()
            await self.diffuser(self.etat_musique())
        await self.diffuser(self.etat_sans_fil())

    # --- accès IA (identifiants LiveKit) ---
    def etat_acces(self, msg=None):
        v = lire_env()
        return {"type": "acces", "ok": self.livekit["ok"], "etat": self.livekit["msg"],
                "url": v.get("LIVEKIT_URL", ""), "cle": masquer(v.get("LIVEKIT_API_KEY", "")),
                **({"msg": msg} if msg is not None else {})}

    async def commande_acces(self, d):
        url = str(d.get("url") or "").strip()
        cle = str(d.get("cle") or "").strip()
        secret = str(d.get("secret") or "").strip()
        actuel = lire_env()
        url = url or actuel.get("LIVEKIT_URL", "")
        cle = cle or actuel.get("LIVEKIT_API_KEY", "")
        secret = secret or actuel.get("LIVEKIT_API_SECRET", "")
        await self.diffuser(self.etat_acces("⏳ Test des identifiants..."))
        erreur = await verifier_livekit(url, cle, secret)
        if erreur:
            return await self.diffuser(self.etat_acces("❌ " + erreur))
        if d.get("action") != "enregistrer":
            return await self.diffuser(self.etat_acces("✅ Identifiants valides (pas encore enregistrés)"))
        try:
            await asyncio.to_thread(ecrire_env, url, cle, secret)
        except Exception as e:
            return await self.diffuser(self.etat_acces(f"❌ Écriture impossible : {e}"))
        print("🔑 Identifiants LiveKit modifiés depuis la page")
        await self.diffuser(self.etat_acces("✅ Enregistré, redémarrage du robot... (~20 s)"))
        await asyncio.sleep(1)
        self.code_sortie = 42
        os.kill(os.getpid(), __import__("signal").SIGTERM)

    # --- Wi-Fi ---
    async def etat_wifi(self, scanner=False, msg=None):
        code, actives = await commande("nmcli", "-t", "-f", "TYPE,NAME,DEVICE", "con", "show", "--active", timeout=10)
        etat = {"type": "wifi", "nm": code == 0, "ap": False, "reseau": None, "filaire": False, "ip": []}
        if code == 0:
            for l in actives.splitlines():
                t, nom, dev = (champs_nmcli(l) + ["", "", ""])[:3]
                if nom == WIFI_AP:
                    etat["ap"] = True
                elif t == "802-11-wireless":
                    etat["reseau"] = nom
                elif t == "802-3-ethernet":
                    etat["filaire"] = True
        _, ips = await commande("hostname", "-I", timeout=5)
        etat["ip"] = [i for i in ips.split() if ":" not in i]
        etat["nom"] = socket.gethostname()
        if scanner and etat["nm"]:
            if not etat["ap"]:                       # le scan ne marche pas en mode point d'accès
                await commande("sudo", "-n", "nmcli", "dev", "wifi", "rescan", timeout=15)
                await asyncio.sleep(3)
            _, liste = await commande("nmcli", "-t", "-f", "IN-USE,SSID,SIGNAL,SECURITY", "dev", "wifi", "list",
                                      "--rescan", "no", timeout=15)
            reseaux = {}
            for l in liste.splitlines():
                use, ssid, sig, secu = (champs_nmcli(l) + ["", "", "", ""])[:4]
                if not ssid or ssid == "C-3PO":
                    continue
                sig = int(sig) if sig.isdigit() else 0
                if ssid not in reseaux or sig > reseaux[ssid]["signal"]:
                    reseaux[ssid] = {"ssid": ssid, "signal": sig, "securise": bool(secu and secu != "--"),
                                     "entreprise": "802.1X" in secu,
                                     "actuel": use == "*"}
            etat["reseaux"] = sorted(reseaux.values(), key=lambda r: -r["signal"])[:25]
        if msg is not None:
            etat["msg"] = msg
        return etat

    async def connecter_entreprise(self, ssid, identite, mdp):
        """Réseau « entreprise / école » (WPA2-Enterprise, 802.1X) : identifiant (souvent l'e-mail) + mot de passe.
        Essaie PEAP/MSCHAPv2 (le plus courant), puis TTLS/PAP et TTLS/MSCHAPv2."""
        code, sortie = 1, ""
        for eap, phase2 in (("peap", "mschapv2"), ("ttls", "pap"), ("ttls", "mschapv2")):
            await commande("sudo", "-n", "nmcli", "con", "delete", "id", ssid, timeout=15)
            code, sortie = await commande(
                "sudo", "-n", "nmcli", "con", "add", "type", "wifi", "ifname", "wlan0", "con-name", ssid,
                "ssid", ssid, "wifi-sec.key-mgmt", "wpa-eap", "802-1x.eap", eap, "802-1x.phase2-auth", phase2,
                "802-1x.identity", identite, "802-1x.password", mdp, "connection.autoconnect", "yes", timeout=20)
            if code != 0:
                return code, sortie
            print(f"📶 Essai {eap.upper()}/{phase2.upper()}...")
            open(WIFI_OCCUPE, "w").close()
            code, sortie = await commande("sudo", "-n", "nmcli", "--wait", "40", "con", "up", "id", ssid, timeout=60)
            if code == 0:
                return code, sortie
        return code, sortie

    async def connecter_wifi(self, ssid, mdp, identite=""):
        if self.wifi_occupe or not ssid:
            return
        self.wifi_occupe = True
        marque = lambda: open(WIFI_OCCUPE, "w").close()
        try:
            marque()
            avant = await self.etat_wifi()
            await self.diffuser(await self.etat_wifi(msg=f"⏳ Connexion à « {ssid} »... Si tu es sur le Wi-Fi du robot, "
                                                     f"reconnecte-toi à « {ssid} » puis ouvre http://{socket.gethostname()}.local:{PORT_WEB}"))
            print(f"📶 Connexion au Wi-Fi « {ssid} »...")
            _, profils = await commande("nmcli", "-t", "-f", "NAME", "con", "show", timeout=10)
            existait = ssid in profils.splitlines()
            if avant["ap"]:
                await commande("sudo", "-n", "nmcli", "con", "down", WIFI_AP, timeout=20)
                await asyncio.sleep(2)
                await commande("sudo", "-n", "nmcli", "dev", "wifi", "rescan", timeout=15)
                await asyncio.sleep(5)
            marque()
            if identite:
                code, sortie = await self.connecter_entreprise(ssid, identite, mdp)
            else:
                args = ["sudo", "-n", "nmcli", "--wait", "40", "dev", "wifi", "connect", ssid]
                if mdp:
                    args += ["password", mdp]
                code, sortie = await commande(*args, timeout=60)
            marque()
            if code == 0:
                print(f"✅ Wi-Fi connecté à « {ssid} »")
                msg = f"✅ Connecté à « {ssid} »"
            else:
                sortie = sortie.replace(mdp, "•••") if mdp else sortie
                print(f"❌ Connexion Wi-Fi impossible : {sortie}")
                if "sudo" in sortie and "password" in sortie.lower():
                    msg = "❌ Droits manquants : lance ./wifi/installer.sh sur le Pi"
                else:
                    msg = "❌ Échec : " + (sortie.splitlines()[-1] if sortie else "erreur inconnue")
                if not existait or identite:            # ne garde pas un profil au mauvais mot de passe
                    await commande("sudo", "-n", "nmcli", "con", "delete", "id", ssid, timeout=15)
                if avant["ap"]:
                    print("📶 Retour au point d'accès du robot")
                    await commande("sudo", "-n", "nmcli", "con", "up", WIFI_AP, timeout=30)
            await self.diffuser(await self.etat_wifi(msg=msg))
        finally:
            self.wifi_occupe = False
            try:
                os.remove(WIFI_OCCUPE)
            except OSError:
                pass

    async def commande_wifi(self, d):
        action = d.get("action")
        if action == "scanner":
            await self.diffuser(await self.etat_wifi(scanner=True))
        elif action == "connecter":
            asyncio.ensure_future(self.connecter_wifi(str(d.get("ssid") or "").strip(), str(d.get("mdp") or ""),
                                                      str(d.get("identite") or "").strip()))

    # --- photo pour l'IA ---
    async def envoyer_photo(self, destinataire, texte=None):
        """Envoie l'image actuelle de la caméra à l'agent (flux d'octets, topic "photo")."""
        if not self.camera.ok or not self.camera.frame:
            return "caméra indisponible"
        attributs = {"mode": "page", "texte": texte[:500]} if texte is not None else {"mode": "demande"}
        try:
            await self.room.local_participant.send_bytes(
                bytes(self.camera.frame), topic="photo", name="photo.jpg", mime_type="image/jpeg",
                destination_identities=[destinataire], attributes=attributs)
        except Exception as e:
            return f"envoi impossible : {e}"
        print(f"📷 Photo envoyée à l'IA ({len(self.camera.frame) // 1024} Ko)")
        await self.diffuser({"type": "photo_flash"})
        return "ok"

    async def photo_depuis_page(self, texte):
        a = self.agent()
        if not a:
            r = "agent absent"
        else:
            r = await self.envoyer_photo(a.identity, texte)
        if r == "ok":
            await self.diffuser({"type": "chat", "role": "user", "texte": "📷 " + (texte.strip() or "(photo)")})
        else:
            await self.diffuser({"type": "photo_msg", "msg": "⚠️ " + r})

    # --- voix du robot (préréglages de voix.py) ---
    def etat_voix(self, msg=None):
        return {"type": "voix", "choisie": self.voix_choisie, "phrase": voix_robot.PHRASE_TEST,
                "liste": [{"id": k, "nom": v["nom"]} for k, v in voix_robot.PREREGLAGES.items()],
                **({"msg": msg} if msg is not None else {})}

    async def commande_voix(self, action, cle, phrase=""):
        if cle not in voix_robot.PREREGLAGES:
            return
        nom = voix_robot.PREREGLAGES[cle]["nom"]
        if action == "choisir":
            self.voix_choisie = cle
            self.enregistrer_reglages()
        a = self.agent()
        if not a:
            msg = "Choisie (appliquée quand l'agent sera là)" if action == "choisir" else "Agent absent"
        else:
            try:
                await self.room.local_participant.perform_rpc(
                    destination_identity=a.identity, method="voix", response_timeout=10,
                    payload=json.dumps({"id": cle, "tester": action == "tester", "phrase": phrase[:300]}))
                msg = f"▶ Essai : {nom}" if action == "tester" else f"✓ Voix choisie : {nom}"
            except Exception as e:
                msg = f"⚠️ {e}"
        print("🗣️", msg)
        await self.diffuser(self.etat_voix(msg))

    # --- faire venir l'agent dans la salle ---
    def agent(self):
        if not self.room:
            return None
        for p in self.room.remote_participants.values():
            if p.kind == rtc.ParticipantKind.PARTICIPANT_KIND_AGENT:
                return p
        return None

    async def appeler_agent(self):
        """Un seul agent dans la salle : en fait venir un s'il manque, retire les doublons
        (sinon C-3PO répond deux fois)."""
        if not self.room:
            return
        agents = [p for p in self.room.remote_participants.values()
                  if p.kind == rtc.ParticipantKind.PARTICIPANT_KIND_AGENT]
        t = time.monotonic()
        if agents:
            self.sans_agent_depuis = None
            if len(agents) > 1:
                garde = self.agent()
                lk = api.LiveKitAPI(os.environ["LIVEKIT_URL"], os.environ["LIVEKIT_API_KEY"],
                                    os.environ["LIVEKIT_API_SECRET"])
                try:
                    for a in agents:
                        if a is not garde:
                            await lk.room.remove_participant(api.RoomParticipantIdentity(room=SALLE, identity=a.identity))
                            print(f"🧹 Agent en double retiré ({a.identity})")
                except Exception as e:
                    print("⚠️ Retrait de l'agent en double impossible :", e)
                finally:
                    await lk.aclose()
            return
        if self.sans_agent_depuis is None:
            self.sans_agent_depuis = t
        if t - self.dernier_appel < 20:
            return
        lk = api.LiveKitAPI(os.environ["LIVEKIT_URL"], os.environ["LIVEKIT_API_KEY"],
                            os.environ["LIVEKIT_API_SECRET"])
        try:
            demandes = [d for d in await lk.agent_dispatch.list_dispatch(SALLE) if d.agent_name == AGENT_NOM]
            if demandes and t - self.sans_agent_depuis < 25:
                return                                  # une demande existe déjà : l'agent arrive
            for d in demandes:                          # demande restée sans réponse : on la remplace
                await lk.agent_dispatch.delete_dispatch(d.id, SALLE)
            self.dernier_appel = t
            await lk.agent_dispatch.create_dispatch(
                api.CreateAgentDispatchRequest(agent_name=AGENT_NOM, room=SALLE))
            print("📨 Agent appelé dans la salle")
        except Exception as e:
            self.dernier_appel = t
            print("⚠️ Appel de l'agent impossible :", e)
        finally:
            await lk.aclose()

    async def surveiller_agent(self):
        while True:
            await self.appeler_agent()
            await asyncio.sleep(5)

    # --- appuyer pour parler ---
    async def appuyer(self, on, auto=False):
        if on:
            self.arreter_alerte()
        if not auto:
            self.tour = None                           # le bouton reprend la main
        if on == self.appuye:
            return
        self.appuye = on
        if on:
            self.ecoute_suivante = 0.0                 # une écoute est déjà en cours
        if on and self.fin_en_attente:                 # rappuyé pendant le délai de fin : même tour
            self.fin_en_attente = False
            return
        a = self.agent()
        if not a:
            print("⚠️ Pas encore d'agent dans la salle (il arrive, ou agent.py n'est pas lancé)")
            return
        try:
            if not on and not auto:                    # bouton : laisse finir le dernier mot
                self.fin_en_attente = True
                await asyncio.sleep(FIN_DELAI)         # laisse finir le dernier mot
                if not self.fin_en_attente:            # rappuyé entre-temps : on continue
                    return
                self.fin_en_attente = False
            await self.room.local_participant.perform_rpc(
                destination_identity=a.identity, method="start_turn" if on else "end_turn", payload="")
            if BIP_PTT:                                # bip quand le micro est vraiment ouvert/fermé
                self.effets += self.son("debut_ecoute" if on else "fin_ecoute")
            await self.diffuser({"type": "etat", "etat": "ecoute" if on else "transcription"})
            print("🎙️ Appui" if on else "⏹️ Relâché")
        except Exception as e:
            print("⚠️ RPC :", e)

    # --- mot-clé + fin de phrase au silence ---
    def sur_mot_cle(self):
        """Appelé depuis le thread Vosk."""
        if self.loop:
            self.loop.call_soon_threadsafe(lambda: asyncio.ensure_future(self.declencher_mot_cle()))

    async def declencher_mot_cle(self):
        if not self.mot_cle_actif or self.appuye or self.tour or not self.agent():
            return
        if IGNORER_SI_PARLE and self.etat == "speaking":
            return
        print("🗣️ Mot-clé entendu")
        self.arreter_alerte()
        asyncio.ensure_future(self.se_tourner())
        await self.demarrer_tour()

    async def ouvrir_tour_suite(self):
        """C-3PO a posé une question : micro ouvert sans mot-clé, juste après sa phrase."""
        await asyncio.sleep(0.3)
        if self.appuye or self.tour or not self.agent() or self.etat == "speaking":
            return
        print("💬 Micro ouvert pour ta réponse")
        await self.demarrer_tour()

    async def demarrer_tour(self):
        await self.appuyer(True, auto=True)            # ouvre le micro de l'agent + bip
        t = time.monotonic()
        self.tour = {"debut": t, "parole": 0.0, "dernier_son": t, "voix": False, "fin": None}

    def suivre_tour(self, db):
        """Appelé toutes les 10 ms avec le niveau du micro (dB)."""
        if not self.tour:
            # bruit ambiant = 20e percentile des 3 dernières secondes : suit le bruit
            # dans les deux sens, sans être faussé par la voix, la musique ou un bip
            self.historique_db.append(db)
            if len(self.historique_db) >= 50 and len(self.historique_db) % 10 == 0:
                self.bruit_db = float(np.percentile(self.historique_db, 20))
            return
        t, tour = time.monotonic(), self.tour
        if self.vad_flux:                              # Silero décide de la fin (boucle_vad)
            if not tour["voix"] and not self.vad_parle and t - tour["debut"] > ATTENTE_PAROLE:
                self.tour = None
                asyncio.ensure_future(self.annuler_tour())
            elif t - tour["debut"] > DUREE_MAX:
                self.tour = None
                asyncio.ensure_future(self.appuyer(False, auto=True))
            return
        seuil_parole = max(self.bruit_db + SEUIL_PAROLE_DB, -50)
        seuil_maintien = max(self.bruit_db + SEUIL_MAINTIEN_DB, -55)
        if db > seuil_parole:
            tour["parole"] += 0.01                     # durée de parole cumulée
            tour["dernier_son"] = t
        elif tour["parole"] and db > seuil_maintien:   # voix qui baisse : on parle encore
            tour["dernier_son"] = t
        silence_requis = SILENCE_FIN if tour["parole"] >= PAROLE_MIN else SILENCE_FIN_DEBUT
        if tour["parole"] >= 0.15 and t - tour["dernier_son"] > silence_requis:
            self.tour = None
            asyncio.ensure_future(self.appuyer(False, auto=True))
        elif tour["parole"] < 0.15 and t - tour["debut"] > ATTENTE_PAROLE:
            self.tour = None
            asyncio.ensure_future(self.annuler_tour())
        elif t - tour["debut"] > DUREE_MAX:
            self.tour = None
            asyncio.ensure_future(self.appuyer(False, auto=True))

    async def boucle_vad(self):
        from livekit.agents.vad import VADEventType
        async for ev in self.vad_flux:
            tour = self.tour
            if ev.type == VADEventType.START_OF_SPEECH:
                self.vad_parle = True
                if tour:
                    tour["voix"] = True                # la question a commencé (ou reprend)
                    if tour["fin"]:
                        tour["fin"].cancel()           # reprise de parole : on annule la fin
                        tour["fin"] = None
            elif ev.type == VADEventType.END_OF_SPEECH:
                self.vad_parle = False
                if not tour:
                    continue
                if not tour["voix"] and time.monotonic() - tour["debut"] < 1.0:
                    continue                           # fin du mot-clé lui-même, juste après le bip
                tour["parole"] += ev.speech_duration
                attente = ATTENTE_FIN if tour["parole"] >= PAROLE_MIN else ATTENTE_FIN_DEBUT
                tour["fin"] = asyncio.ensure_future(self._fin_apres(tour, attente))

    async def _fin_apres(self, tour, attente):
        await asyncio.sleep(attente)
        if self.tour is tour:
            self.tour = None
            print(f"🔚 Fin de phrase ({tour['parole']:.1f} s de parole)")
            await self.appuyer(False, auto=True)

    async def annuler_tour(self):
        self.appuye = False
        a = self.agent()
        if a:
            try:
                await self.room.local_participant.perform_rpc(
                    destination_identity=a.identity, method="cancel_turn", payload="")
            except Exception:
                pass
        self.effets += self.son("annulation")
        print("↩️ Rien entendu, annulé")
        await self.diffuser({"type": "etat", "etat": "listening"})

    # --- volume demandé à la voix (outil de l'agent) ---
    async def regler_volume_agent(self, d):
        cible = "musique" if d.get("cible") == "musique" else "general"
        maxi = 100 if cible == "musique" else VOLUME_MAX
        actuel = self.volume_musique if cible == "musique" else self.volume
        action, valeur = d.get("action", "regler"), d.get("valeur")
        try:
            if action == "monter":
                nouveau = actuel + int(valeur or 15)
            elif action == "baisser":
                nouveau = actuel - int(valeur or 15)
            else:
                nouveau = int(valeur)
        except (TypeError, ValueError):
            return "Valeur de volume invalide."
        nouveau = max(0, min(maxi, nouveau))
        if cible == "musique":
            self.volume_musique = nouveau
            await self.diffuser(self.etat_musique())
        else:
            self.volume = nouveau
            await self.diffuser({"type": "volume", "valeur": self.volume})
        self.enregistrer_reglages()
        print(f"🔈 Volume {cible} : {actuel} → {nouveau} % (demandé à la voix)")
        return f"Volume général : {self.volume} %, volume musique : {self.volume_musique} %."

    def recevoir_micro_pc(self, octets):
        x = np.frombuffer(octets, np.int16)
        if self.pc_rate != RATE and len(x):            # rééchantillonnage vers 48 kHz
            n = int(round(len(x) * RATE / self.pc_rate))
            x = np.interp(np.linspace(0, len(x) - 1, n), np.arange(len(x)), x).astype(np.int16)
        self.pc_buf += x.tobytes()
        limite = RATE * 2 // 2                         # 0,5 s max de retard
        if len(self.pc_buf) > limite:
            del self.pc_buf[:len(self.pc_buf) - limite]

    # --- micro du Pi -> salle ---
    async def regler_gain_materiel(self):
        if not GAIN_MATERIEL:
            return
        carte = MICRO.split("CARD=")[1].split(",")[0] if "CARD=" in MICRO else "Audio"
        for controle in ("Mic", "Capture", "Mic Capture"):
            p = await asyncio.create_subprocess_exec(
                "amixer", "-q", "-c", carte, "sset", controle, GAIN_MATERIEL, "cap",
                stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
            if await p.wait() == 0:
                print(f"🎚️ Gain micro « {controle} » réglé à {GAIN_MATERIEL}")
                return

    async def micro(self):
        await self.regler_gain_materiel()
        source = rtc.AudioSource(RATE, 1)
        piste = rtc.LocalAudioTrack.create_audio_track("micro", source)
        await self.room.local_participant.publish_track(
            piste, rtc.TrackPublishOptions(source=rtc.TrackSource.SOURCE_MICROPHONE))
        proc = await asyncio.create_subprocess_exec(
            "sox", "-q", "-t", "alsa", MICRO, "-t", "raw", "-r", str(RATE), "-c", "1",
            "-b", "16", "-e", "signed-integer", "-", "highpass", "100",
            *(["compand", "0.01,0.25", "-90,-90,-60,-60,-40,-22,-10,-8,0,-4", "0", "-90", "0.05"] if COMPRESSION else []),
            "gain", "-l", str(GAIN_MICRO),
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        print("🎙️ Micro publié")
        if self.vad and not self.vad_flux:
            self.vad_flux = self.vad.stream()
            asyncio.ensure_future(self.boucle_vad())
        somme, compte = 0.0, 0
        try:
            while True:
                data = await proc.stdout.readexactly(FRAME * 2)   # cadence = micro du robot
                if self.source_micro == "pc":
                    data = self._prendre(self.pc_buf, FRAME * 2) or bytes(FRAME * 2)
                trame = rtc.AudioFrame(data, RATE, 1, FRAME)
                await source.capture_frame(trame)
                if self.vad_flux:
                    self.vad_flux.push_frame(trame)
                x = np.frombuffer(data, np.int16).astype(np.float32)
                p = float((x * x).mean())
                self.suivre_tour(10 * math.log10(p / 32768 ** 2 + 1e-10))
                if self.mot_cle_actif and not self.appuye:
                    self.mot_cle.envoyer(data)
                if self.sockets:                       # indicateur de niveau (10 fois/s)
                    somme += p
                    compte += 1
                    if compte == 10:
                        db = 10 * math.log10(somme / compte / 32768 ** 2 + 1e-10)
                        somme, compte = 0.0, 0
                        await self.diffuser({"type": "micro", "niveau": max(0, min(100, round((db + 60) / 60 * 100)))})
        finally:
            proc.kill()

    # --- sortie audio : mixeur voix + musique + effets -> haut-parleur ---
    async def demarrer_sortie(self):
        asyncio.ensure_future(self.boucle_sortie())

    @staticmethod
    def _prendre(buf, n):
        if not buf:
            return None
        morceau = bytes(buf[:n])
        del buf[:n]
        return morceau + bytes(n - len(morceau))

    async def boucle_sortie(self):
        n = FRAME * 2                                  # 10 ms en octets
        while True:
            proc = await asyncio.create_subprocess_exec(
                "aplay", "-q", "-D", HP, "-f", "S16_LE", "-r", str(RATE), "-c", "1",
                "-t", "raw", "--buffer-time=100000",
                stdin=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
            try:                                       # petits tampons = peu de retard
                import fcntl
                fcntl.fcntl(proc.stdin.transport.get_extra_info("pipe").fileno(), 1031, 4096)
            except Exception:
                pass
            proc.stdin.transport.set_write_buffer_limits(high=n * 4)
            print("🔊 Haut-parleur prêt")
            try:
                while True:
                    v = self._prendre(self.voix, n)
                    m = self._prendre(self.mus, n)
                    e = self._prendre(self.effets, n)
                    vol = self.volume / 100 if self.hp_actif else 0
                    if (v is None and m is None and e is None) or vol == 0:
                        data = bytes(n)
                    else:
                        mix = np.zeros(FRAME, np.float32)
                        if v is not None:
                            mix += np.frombuffer(v, np.int16)
                        if m is not None:
                            duck = DUCKING_ECOUTE if self.appuye else DUCKING if self.etat == "speaking" else 1.0
                            mix += np.frombuffer(m, np.int16) * (self.volume_musique / 100 * duck)
                        if e is not None:
                            mix += np.frombuffer(e, np.int16)
                        data = np.clip(mix * vol, -32768, 32767).astype(np.int16).tobytes()
                    proc.stdin.write(data)
                    await proc.stdin.drain()
            except (BrokenPipeError, ConnectionResetError):
                print("⚠️ aplay s'est arrêté, redémarrage...")
                await asyncio.sleep(1)
            finally:
                proc.kill()

    async def recevoir_voix(self, piste):
        print("🔊 Voix de l'agent branchée sur le haut-parleur")
        limite = RATE * 2 * 3 // 10                    # 0,3 s max de retard
        async for ev in rtc.AudioStream(piste, sample_rate=RATE, num_channels=1):
            self.voix += bytes(ev.frame.data)
            if len(self.voix) > limite:
                del self.voix[:len(self.voix) - limite]

    # --- effets sonores ---
    @staticmethod
    def ton(freq, ms, vol=0.3, freq_fin=None):
        t = np.arange(int(RATE * ms / 1000)) / RATE
        f = np.linspace(freq, freq_fin or freq, len(t))
        env = np.minimum(1, np.minimum(np.arange(len(t)), len(t) - np.arange(len(t))) / (RATE * 0.005))
        return (np.sin(2 * np.pi * np.cumsum(f) / RATE) * env * vol * 32767).astype(np.int16).tobytes()

    def son_demarrage_synthe(self):
        s = bytes(int(RATE * 0.05) * 2)
        sons = [self.ton(300, 180, 0.25, 900), s, self.ton(1200, 60), s, self.ton(1500, 60), s,
                self.ton(900, 90), self.ton(1800, 140, 0.25, 1400)]
        return b"".join(sons)

    # --- sons personnalisables ---
    def son_par_defaut(self, nom):
        if nom == "demarrage":
            return self.son_demarrage_synthe()
        if nom == "debut_ecoute":
            return self.ton(880, 70, 0.2)
        if nom == "fin_ecoute":
            return self.ton(660, 70, 0.2)
        return self.ton(500, 60, 0.15) + bytes(int(RATE * 0.06) * 2) + self.ton(400, 80, 0.15)

    @staticmethod
    def fichier_son(nom):
        if not os.path.isdir(SONS):
            return None
        return next((os.path.join(SONS, f) for f in sorted(os.listdir(SONS))
                     if os.path.splitext(f)[0] == nom and f.lower().endswith(SONS_EXT)), None)

    async def decoder(self, fichier, duree_max):
        p = await asyncio.create_subprocess_exec(
            "ffmpeg", "-nostdin", "-loglevel", "error", "-i", fichier, "-t", str(duree_max),
            "-f", "s16le", "-ac", "1", "-ar", str(RATE), "-",
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        data, _ = await p.communicate()
        return data or None

    async def charger_sons(self):
        for nom in SONS_NOMS:
            f = self.fichier_son(nom)
            self.sons_perso[nom] = await self.decoder(f, SONS_DUREE_MAX[nom]) if f else None
            if f and not self.sons_perso[nom]:
                print(f"⚠️ Son « {nom} » illisible : {os.path.basename(f)}")

    def son(self, nom):
        return self.sons_perso.get(nom) or self.son_par_defaut(nom)

    def etat_sons(self):
        return {"type": "sons", "sons": [
            {"id": nom, "nom": libelle, "fichier": os.path.basename(self.fichier_son(nom) or "")
             if self.sons_perso.get(nom) else ""} for nom, libelle in SONS_NOMS.items()]}

    async def jouer_son_demarrage(self):
        perso = bool(self.sons_perso.get("demarrage"))
        print("🎺 Son de démarrage :", os.path.basename(self.fichier_son("demarrage")) if perso else "synthétique")
        self.effets += self.son("demarrage")

    async def http_son(self, request):
        nom = request.match_info["nom"]
        if nom not in SONS_NOMS:
            return web.json_response({"erreur": "son inconnu"}, status=404)
        if request.method == "DELETE":                 # retour au son par défaut
            ancien = self.fichier_son(nom)
            if ancien:
                os.remove(ancien)
            self.sons_perso[nom] = None
            print(f"↺ Son « {SONS_NOMS[nom]} » : retour au son par défaut")
        else:                                          # import d'un fichier
            data = await request.post()
            champ = data.get("fichier")
            if champ is None or not hasattr(champ, "file"):
                return web.json_response({"erreur": "aucun fichier"}, status=400)
            ext = os.path.splitext(champ.filename or "")[1].lower()
            if ext not in SONS_EXT:
                return web.json_response({"erreur": f"format non géré ({ext or '?'})"}, status=400)
            os.makedirs(SONS, exist_ok=True)
            temp = os.path.join(SONS, f".import_{nom}{ext}")
            with open(temp, "wb") as f:
                f.write(champ.file.read())
            pcm = await self.decoder(temp, SONS_DUREE_MAX[nom])
            if not pcm:
                os.remove(temp)
                return web.json_response({"erreur": "fichier audio illisible"}, status=400)
            ancien = self.fichier_son(nom)
            if ancien:
                os.remove(ancien)
            os.replace(temp, os.path.join(SONS, nom + ext))
            self.sons_perso[nom] = pcm
            print(f"🎵 Son « {SONS_NOMS[nom]} » remplacé par {champ.filename}")
        await self.diffuser(self.etat_sons())
        return web.json_response({"ok": True})

    async def http_tester_son(self, request):
        nom = request.match_info["nom"]
        if nom not in SONS_NOMS:
            return web.json_response({"erreur": "son inconnu"}, status=404)
        self.effets += self.son(nom)
        return web.json_response({"ok": True})

    # --- musique ---
    async def jouer_youtube(self, lien):
        """Lecture YouTube : yt-dlp (audio seul) -> ffmpeg, sans fichier intermédiaire.
        `lien` est un lien YouTube ou une recherche "ytsearch1:titre artiste"."""
        await self.arreter_musique(annoncer=False)
        lecture, ecriture = os.pipe()
        yt = await asyncio.create_subprocess_exec(
            "yt-dlp", "-q", "--no-warnings", "--no-playlist", "-f", "bestaudio/best", "-o", "-", lien,
            stdout=ecriture, stderr=asyncio.subprocess.PIPE)
        self.mus_proc = await asyncio.create_subprocess_exec(
            "ffmpeg", "-nostdin", "-loglevel", "error", "-i", "pipe:0",
            "-f", "s16le", "-ac", "1", "-ar", str(RATE), "-",
            stdin=lecture, stdout=asyncio.subprocess.PIPE)
        os.close(lecture)
        os.close(ecriture)
        self.mus_annexes = [yt]
        self.titre_musique = "YouTube (chargement...)"
        self.mus_tache = asyncio.ensure_future(self._lire_musique(self.mus_proc))
        asyncio.ensure_future(self._titre_youtube(lien, self.mus_proc))
        asyncio.ensure_future(self._erreurs_youtube(yt, self.mus_proc))
        print(f"▶️ YouTube : {lien}")
        await self.diffuser(self.etat_musique())
        titre = await self._attendre_titre(self.mus_proc)
        return f"Lecture lancée : {titre}." if titre else "Lecture YouTube lancée."

    async def _attendre_titre(self, proc, delai=12):
        """Attend le vrai titre (pour que le robot puisse l'annoncer)."""
        fin = time.monotonic() + delai
        while time.monotonic() < fin and proc is self.mus_proc:
            if self.titre_musique and not self.titre_musique.endswith("(chargement...)"):
                return self.titre_musique
            await asyncio.sleep(0.2)
        return None

    async def _titre_youtube(self, lien, proc):
        try:
            p = await asyncio.create_subprocess_exec(
                "yt-dlp", "-q", "--no-warnings", "--no-playlist", "--skip-download", "--print", "title", lien,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
            out, _ = await asyncio.wait_for(p.communicate(), 30)
            titre = out.decode(errors="ignore").strip().splitlines()
            if titre and proc is self.mus_proc:
                self.titre_musique = "YouTube : " + titre[0]
                print(f"🎵 {self.titre_musique}")
                await self.diffuser(self.etat_musique())
        except Exception:
            pass

    async def _erreurs_youtube(self, yt, proc):
        _, err = await yt.communicate()
        if yt.returncode not in (0, None) and proc is self.mus_proc and not self.mus:
            msg = err.decode(errors="ignore").strip().splitlines()
            print("⚠️ yt-dlp :", msg[-1] if msg else yt.returncode)
            await self.diffuser({"type": "musique_msg",
                                 "msg": "YouTube a refusé la lecture (essaie : pip install -U yt-dlp --break-system-packages)"})

    async def jouer_musique(self, recherche):
        lien = LIEN_YOUTUBE.search(recherche)
        if lien:
            return await self.jouer_youtube(lien.group(0))
        q = recherche.strip()
        if q.lower().startswith(("yt:", "youtube:")):          # "yt: titre artiste" depuis la page
            return await self.jouer_youtube("ytsearch1:" + q.split(":", 1)[1].strip())
        res = await musique.trouver(recherche)
        if not res:                                            # rien en local ni en radio : YouTube
            return await self.jouer_youtube("ytsearch1:" + q)
        source, titre = res
        await self.arreter_musique(annoncer=False)
        reseau = ["-reconnect", "1", "-reconnect_streamed", "1"] if source.startswith("http") else []
        self.mus_proc = await asyncio.create_subprocess_exec(
            "ffmpeg", "-nostdin", "-loglevel", "error", *reseau, "-i", source,
            "-f", "s16le", "-ac", "1", "-ar", str(RATE), "-",
            stdout=asyncio.subprocess.PIPE)
        self.titre_musique = titre
        self.mus_tache = asyncio.ensure_future(self._lire_musique(self.mus_proc))
        print(f"🎵 Lecture : {titre}")
        await self.diffuser(self.etat_musique())
        return f"Lecture lancée : {titre}."

    async def _lire_musique(self, proc):
        seconde = RATE * 2
        try:
            while True:
                while len(self.mus) > seconde:
                    await asyncio.sleep(0.05)
                data = await proc.stdout.read(8192)
                if not data:
                    break
                self.mus += data
        except asyncio.CancelledError:
            return
        if proc is self.mus_proc:                      # fin naturelle du morceau
            self.titre_musique, self.mus_proc = None, None
            await self.diffuser(self.etat_musique())

    async def arreter_musique(self, annoncer=True):
        for src in self.externes.values():          # téléphone en cours : on coupe le son jusqu'à sa pause
            if src.actif:
                src.muet = True
        for p in self.mus_annexes:
            if p.returncode is None:
                p.kill()
        self.mus_annexes = []
        if self.mus_tache:
            self.mus_tache.cancel()
        if self.mus_proc and self.mus_proc.returncode is None:
            self.mus_proc.kill()
        self.mus_proc, self.mus_tache, self.titre_musique = None, None, None
        self.mus.clear()
        if annoncer:
            print("⏹️ Musique arrêtée")
            await self.diffuser(self.etat_musique())
        return "Musique arrêtée."

    def etat_musique(self):
        return {"type": "musique", "titre": self.titre_musique, "volume": self.volume_musique,
                "fichiers": [musique.titre_fichier(f) for f in musique.fichiers()][:50]}

    # --- serveur web ---
    async def page(self, request):
        return web.Response(text=PAGE, content_type="text/html")

    async def flux_camera(self, request):
        if not self.camera.ok:
            return web.Response(status=503, text="Pas de caméra")
        resp = web.StreamResponse(headers={
            "Content-Type": "multipart/x-mixed-replace; boundary=FRAME", "Cache-Control": "no-cache"})
        await resp.prepare(request)
        dernier = -1
        try:
            while True:
                if self.camera.n != dernier and self.camera.frame:
                    dernier, f = self.camera.n, self.camera.frame
                    await resp.write(b"--FRAME\r\nContent-Type: image/jpeg\r\nContent-Length: "
                                     + str(len(f)).encode() + b"\r\n\r\n" + f + b"\r\n")
                await asyncio.sleep(1 / (CAM_FPS * 2))
        except (ConnectionResetError, asyncio.CancelledError):
            pass
        return resp

    async def ws_handler(self, request):
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        self.sockets.add(ws)
        await ws.send_json({"type": "etat", "etat": self.etat})
        await ws.send_json({"type": "log", "init": True, "lignes": journal.tout()})
        await ws.send_json({"type": "hp", "on": self.hp_actif})
        await ws.send_json({"type": "volume", "valeur": self.volume})
        await ws.send_json(self.etat_musique())
        await ws.send_json(self.etat_sons())
        await ws.send_json(self.etat_voix())
        await ws.send_json({"type": "version", "texte": self.version_texte})
        await ws.send_json(self.etat_acces())
        await ws.send_json(self.etat_visages_connus())
        await ws.send_json(self.etat_memoire())
        await ws.send_json(self.etat_rappels())
        await ws.send_json({"type": "vivant", "on": self.vivant})
        await ws.send_json(self.etat_sans_fil())
        await ws.send_json(await self.etat_wifi())
        await ws.send_json({"type": "suivi", "on": self.suivi})
        await ws.send_json({"type": "motcle", "on": self.mot_cle_actif and self.mot_cle.ok})
        await ws.send_json({"type": "micro_source", "source": self.source_micro})
        await ws.send_json(self.etat_moteur())
        await ws.send_json(self.etat_yeux())
        await ws.send_json(self.etat_aimants())
        if self.systeme:
            await ws.send_json(self.systeme)
        if self.redemarrage:
            await ws.send_json(self.redemarrage)
        try:
            async for msg in ws:
                if msg.type == web.WSMsgType.BINARY:
                    if self.source_micro == "pc" and ws is self.ws_micro_pc:
                        self.recevoir_micro_pc(msg.data)
                    continue
                if msg.type != web.WSMsgType.TEXT:
                    continue
                try:
                    d = json.loads(msg.data)
                except ValueError:
                    continue
                if d.get("type") == "ptt":
                    await self.appuyer(bool(d.get("on")))
                elif d.get("type") == "hp":
                    self.hp_actif = bool(d.get("on"))
                    print("🔊 Haut-parleur", "activé" if self.hp_actif else "coupé")
                    await self.diffuser({"type": "hp", "on": self.hp_actif})
                elif d.get("type") == "volume":
                    try:
                        self.volume = max(0, min(VOLUME_MAX, int(d.get("valeur"))))
                    except (TypeError, ValueError):
                        continue
                    self.enregistrer_reglages()
                    await self.diffuser({"type": "volume", "valeur": self.volume})
                elif d.get("type") == "sansfil" and d.get("cle") in ("bluetooth", "airplay"):
                    asyncio.ensure_future(self.regler_sans_fil(d["cle"], bool(d.get("on"))))
                elif d.get("type") == "vivant":
                    self.vivant = bool(d.get("on"))
                    self.enregistrer_reglages()
                    print("🤖 Mouvements naturels", "activés" if self.vivant else "désactivés")
                    await self.diffuser({"type": "vivant", "on": self.vivant})
                elif d.get("type") == "geste":
                    asyncio.ensure_future(self.geste(str(d.get("nom"))))
                elif d.get("type") == "visage":
                    if d.get("action") == "enregistrer":
                        asyncio.ensure_future(self.enregistrer_visage(str(d.get("nom") or "")))
                    elif d.get("action") == "supprimer":
                        self.reco.supprimer(str(d.get("nom")))
                        await self.diffuser(self.etat_visages_connus(f"{d.get('nom')} oublié"))
                elif d.get("type") == "memoire":
                    asyncio.ensure_future(self.commande_memoire(d))
                elif d.get("type") == "rappel":
                    if d.get("action") == "annuler":
                        self.annuler_rappel(numero=d.get("id"))
                    elif d.get("action") == "ajouter":
                        r = self.ajouter_rappel({"type": "minuteur" if not d.get("texte") else "rappel",
                                                 "dans": float(d.get("minutes") or 0) * 60, "texte": d.get("texte")})
                        await self.diffuser({"type": "rappel_msg", "msg": r})
                    elif d.get("action") == "stop":
                        self.arreter_alerte()
                elif d.get("type") == "wifi":
                    asyncio.ensure_future(self.commande_wifi(d))
                elif d.get("type") == "acces":
                    asyncio.ensure_future(self.commande_acces(d))
                elif d.get("type") == "maj":
                    asyncio.ensure_future(self.mettre_a_jour())
                elif d.get("type") == "photo":
                    asyncio.ensure_future(self.photo_depuis_page(str(d.get("texte") or "")))
                elif d.get("type") == "voix":
                    asyncio.ensure_future(self.commande_voix(
                        d.get("action"), d.get("id"), str(d.get("phrase") or "")))
                elif d.get("type") == "musique":
                    action = d.get("action")
                    if action == "jouer" and str(d.get("recherche", "")).strip():
                        r = await self.jouer_musique(str(d["recherche"]))
                        await self.diffuser({"type": "musique_msg", "msg": r})
                    elif action == "stop":
                        await self.arreter_musique()
                    elif action == "volume":
                        try:
                            self.volume_musique = max(0, min(100, int(d.get("valeur"))))
                        except (TypeError, ValueError):
                            continue
                        self.enregistrer_reglages()
                        await self.diffuser(self.etat_musique())
                elif d.get("type") == "yeux":
                    self.yeux.tester(bool(d.get("test")))
                    await self.diffuser(self.etat_yeux())
                elif d.get("type") == "micro_source":
                    if d.get("source") == "pc":
                        self.source_micro, self.ws_micro_pc = "pc", ws
                        self.pc_rate = int(d.get("rate") or RATE)
                    else:
                        self.source_micro, self.ws_micro_pc = "robot", None
                    self.pc_buf.clear()
                    self.historique_db.clear()
                    print(f"🎙️ Micro utilisé : {'PC (navigateur)' if self.source_micro == 'pc' else 'robot'}")
                    await self.diffuser({"type": "micro_source", "source": self.source_micro})
                elif d.get("type") == "motcle":
                    self.mot_cle_actif = bool(d.get("on")) and self.mot_cle.ok
                    self.mot_cle.vider()
                    print("👂 Mot-clé", "activé" if self.mot_cle_actif else "désactivé")
                    await self.diffuser({"type": "motcle", "on": self.mot_cle_actif})
                elif d.get("type") == "suivi":
                    self.suivi = bool(d.get("on"))
                    print("🙂 Suivi des visages", "activé" if self.suivi else "désactivé")
                    await self.diffuser({"type": "suivi", "on": self.suivi})
                elif d.get("type") == "moteur":
                    asyncio.ensure_future(self.commande_moteur(d.get("action"), d.get("valeur")))
        finally:
            self.sockets.discard(ws)
            if ws is self.ws_micro_pc:                 # la page du PC est fermée : retour au robot
                self.source_micro, self.ws_micro_pc = "robot", None
                print("🎙️ Micro utilisé : robot (page du PC fermée)")
                await self.diffuser({"type": "micro_source", "source": "robot"})
            if self.appuye:
                await self.appuyer(False)
        return ws

    async def envoyer_logs(self):
        """Envoie les nouvelles lignes de console à la page, par paquets (5 fois/s)."""
        while True:
            await asyncio.sleep(0.2)
            if self.logs_attente:
                lot, self.logs_attente = self.logs_attente, []
                if self.sockets:
                    await self.diffuser({"type": "log", "lignes": lot})

    async def lancer(self):
        self.loop = asyncio.get_running_loop()
        self.version_texte = await asyncio.to_thread(self.version)
        print(f"📦 Version : {self.version_texte}")
        journal.abonne = lambda e: self.loop.call_soon_threadsafe(self.logs_attente.append, e)
        threading.Thread(target=journal.suivre_agent, daemon=True).start()
        asyncio.ensure_future(self.envoyer_logs())
        self.debut = time.monotonic()
        asyncio.ensure_future(self.animer_tete())
        asyncio.ensure_future(self.surveiller_rappels())
        asyncio.ensure_future(self.boucle_bluetooth())
        for cle in ("bluetooth", "airplay"):
            if self.sans_fil[cle]:
                asyncio.ensure_future(self.appliquer_sans_fil(cle))
        threading.Thread(target=self.boucle_reconnaissance, daemon=True).start()

        # serveur web en premier, pour suivre le calibrage
        app = web.Application(client_max_size=10 * 1024 ** 2)      # imports de sons jusqu'à 10 Mo
        app.add_routes([web.get("/", self.page), web.get("/ws", self.ws_handler),
                        web.get("/stream.mjpg", self.flux_camera),
                        web.post("/son/{nom}", self.http_son), web.delete("/son/{nom}", self.http_son),
                        web.post("/son/{nom}/tester", self.http_tester_son)])
        runner = web.AppRunner(app)
        await runner.setup()
        await web.TCPSite(runner, port=PORT_WEB).start()
        print(f"🌐 Ouvre http://{ip_locale()}:{PORT_WEB}")
        if all(os.path.exists(f) for f in CERTIFICAT):
            import ssl
            ctx_ssl = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
            ctx_ssl.load_cert_chain(*CERTIFICAT)
            await web.TCPSite(runner, port=PORT_WEB_HTTPS, ssl_context=ctx_ssl).start()
            print(f"🔒 Avec le micro du PC : https://{ip_locale()}:{PORT_WEB_HTTPS}")

        # diagnostic du dernier redémarrage (avant d'écrire le nouveau signe de vie)
        self.redemarrage = await asyncio.to_thread(infos_redemarrage)
        r = self.redemarrage
        print(f"🔁 Démarré le {r['boot']} | arrêt précédent : {r['arret']} ({r['detail']})"
              + (f" | ⚠️ {r['sous_tension']} sous-tension(s)" if r["sous_tension"] else ""))
        await asyncio.to_thread(ecrire_vie, False)

        # haut-parleur + son de démarrage
        await self.demarrer_sortie()
        await self.charger_sons()
        await self.jouer_son_demarrage()

        # calibrage du moteur en arrière-plan
        asyncio.ensure_future(self.calibrer())
        asyncio.ensure_future(self.surveiller())

        self.room = rtc.Room(loop=self.loop)
        room = self.room

        @room.on("track_subscribed")
        def _piste(track, publication, participant):
            if track.kind == rtc.TrackKind.KIND_AUDIO and participant.kind == rtc.ParticipantKind.PARTICIPANT_KIND_AGENT:
                asyncio.ensure_future(self.recevoir_voix(track))

        @room.on("participant_attributes_changed")
        def _attr(changed, participant):
            if "lk.agent.state" in changed:
                self.maj_etat(changed["lk.agent.state"])

        @room.on("participant_connected")
        def _arrivee(participant):
            if participant.kind == rtc.ParticipantKind.PARTICIPANT_KIND_AGENT:
                print("🤖 Agent connecté")
                self.maj_etat(participant.attributes.get("lk.agent.state", "initializing"))

        @room.on("participant_disconnected")
        def _depart(participant):
            if participant.kind == rtc.ParticipantKind.PARTICIPANT_KIND_AGENT:
                print("❌ Agent parti")
                self.maj_etat("absent")

        def _chat(reader, identity):
            async def lire():
                d = json.loads(await reader.read_all())
                print(("🧑 " if d["role"] == "user" else "🤖 ") + d["texte"])
                if d["role"] == "user" and self.titre_musique:
                    t = musique.normaliser(d["texte"]).replace("-", " ").replace("'", " ")
                    if STOP_MUSIQUE.search(t) and (MOTS_MUSIQUE.search(t) or len(t.split()) <= 3):
                        print("🛑 Sécurité : demande d'arrêt entendue, musique coupée")
                        await self.arreter_musique()
                await self.diffuser({"type": "chat", **d})
            asyncio.ensure_future(lire())
        room.register_text_stream_handler("robot-chat", _chat)

        # attend des identifiants LiveKit valides et internet : la page reste utilisable
        # pendant ce temps (Wi-Fi, accès IA...), on réessaie toutes les 15 s
        while True:
            url, cle, secret = (os.environ.get(k, "") for k in ("LIVEKIT_URL", "LIVEKIT_API_KEY", "LIVEKIT_API_SECRET"))
            erreur = await verifier_livekit(url, cle, secret)
            if not erreur:
                break
            if erreur != self.livekit.get("msg"):
                print(f"⚠️ LiveKit : {erreur} (nouvel essai toutes les 15 s ; identifiants modifiables sur la page)")
            self.livekit = {"ok": False, "msg": erreur}
            await self.diffuser(self.etat_acces())
            await asyncio.sleep(15)
        jeton = (api.AccessToken(cle, secret)
                 .with_identity("robot-pi").with_name("Robot Pi")
                 .with_grants(api.VideoGrants(room_join=True, room=SALLE))
                 .to_jwt())
        await room.connect(url, jeton)
        self.livekit = {"ok": True, "msg": "connecté"}
        await self.diffuser(self.etat_acces())
        print(f"✅ Connecté à la salle « {SALLE} »")

        # commandes de l'agent (outils musique)
        @room.local_participant.register_rpc_method("jouer")
        async def _rpc_jouer(data: rtc.RpcInvocationData) -> str:
            return await self.jouer_musique(data.payload)

        @room.local_participant.register_rpc_method("jouer_youtube")
        async def _rpc_youtube(data: rtc.RpcInvocationData) -> str:
            return await self.jouer_youtube("ytsearch1:" + data.payload.strip())

        @room.local_participant.register_rpc_method("stop_musique")
        async def _rpc_stop(data: rtc.RpcInvocationData) -> str:
            return await self.arreter_musique()

        @room.local_participant.register_rpc_method("ecouter_apres")
        async def _rpc_ecouter_apres(data: rtc.RpcInvocationData) -> str:
            self.ecoute_suivante = time.monotonic()
            if self.etat == "listening" and not self.appuye:   # il a déjà fini de parler
                self.ecoute_suivante = 0.0
                asyncio.ensure_future(self.ouvrir_tour_suite())
            return "ok"

        @room.local_participant.register_rpc_method("photo")
        async def _rpc_photo(data: rtc.RpcInvocationData) -> str:
            return await self.envoyer_photo(data.caller_identity)

        @room.local_participant.register_rpc_method("geste")
        async def _rpc_geste(data: rtc.RpcInvocationData) -> str:
            asyncio.ensure_future(self.geste(data.payload))
            return "ok"

        @room.local_participant.register_rpc_method("presents")
        async def _rpc_presents(data: rtc.RpcInvocationData) -> str:
            return ", ".join(self.presents())

        @room.local_participant.register_rpc_method("rappel")
        async def _rpc_rappel(data: rtc.RpcInvocationData) -> str:
            try:
                return await self.rpc_rappel(json.loads(data.payload or "{}"))
            except Exception as e:
                return f"Erreur : {e}"

        @room.local_participant.register_rpc_method("volume")
        async def _rpc_volume(data: rtc.RpcInvocationData) -> str:
            return await self.regler_volume_agent(json.loads(data.payload or "{}"))

        @room.local_participant.register_rpc_method("lister_musiques")
        async def _rpc_lister(data: rtc.RpcInvocationData) -> str:
            noms = [musique.titre_fichier(f) for f in musique.fichiers()]
            return ", ".join(noms[:40]) if noms else "Aucun fichier dans le dossier musique."
        if self.agent():
            self.maj_etat(self.agent().attributes.get("lk.agent.state", "listening"))
        asyncio.ensure_future(self.surveiller_agent())

        # bouton physique
        if BOUTON_GPIO is not None:
            self.bouton = Button(BOUTON_GPIO, pull_up=True, bounce_time=0.05)
            self.bouton.when_pressed = lambda: asyncio.run_coroutine_threadsafe(self.appuyer(True), self.loop)
            self.bouton.when_released = lambda: asyncio.run_coroutine_threadsafe(self.appuyer(False), self.loop)

        await self.micro()

    def fermer(self):
        for src in list(getattr(self, "externes", {}).values()):
            src.arreter()
        ecrire_vie(True, self.systeme)                 # arrêt propre du client
        self.camera.arreter()
        if self.moteur:
            self.moteur.desactiver()


def ip_locale():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("8.8.8.8", 80))
        return s.getsockname()[0]
    except Exception:
        return "raspberrypi"
    finally:
        s.close()


if __name__ == "__main__":
    import signal
    # systemd arrête le service avec SIGTERM : on le traite comme Ctrl+C pour arrêter proprement
    signal.signal(signal.SIGTERM, lambda *_: (_ for _ in ()).throw(KeyboardInterrupt()))
    sys.stdout = Copie(sys.stdout, journal)
    sys.stderr = Copie(sys.stderr, journal)
    client = Client()
    try:
        asyncio.run(client.lancer())
    except KeyboardInterrupt:
        print("Arrêt")
    finally:
        client.fermer()
    sys.exit(client.code_sortie)

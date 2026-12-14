"""Robot vocal : interface web -> micro du Pi transcrit en texte (Vosk),
puis lecture du texte avec une voix (Piper) sur le haut-parleur MAX98357A.
Les yeux LED s'animent pendant que le robot parle (ne pas lancer yeux/yeux.py en même temps)."""
import asyncio, json, math, os, socket, subprocess, threading, time, wave
from aiohttp import web
from gpiozero import PWMLED
from vosk import Model, KaldiRecognizer, SetLogLevel

try:
    from piper_tts import PiperVoice
except ImportError:
    from piper import PiperVoice

BASE       = os.path.dirname(os.path.abspath(__file__))
MICRO      = "plughw:CARD=Audio,DEV=0"       # micro USB du Pi
HP         = "plughw:CARD=MAX98357A,DEV=0"   # haut-parleur
MODELE     = os.path.join(BASE, "model")
FICHIERS_VOIX = {
    "homme": os.path.join(BASE, "fr_FR-tom-medium.onnx"),
    "femme": os.path.join(BASE, "fr_FR-siwis-medium.onnx"),
}
PORT       = 8080
GAIN_MICRO = 12              # amplification du micro en dB
VITESSE    = 0.95            # <1 = plus lent et plus clair

# --- Yeux (mêmes réglages que yeux/yeux.py) ---
YEUX = [
    {"pins": (5, 6),   "vitesse": 0.8, "sens": +1},  # œil gauche, broches 29, 31
    {"pins": (16, 26), "vitesse": 0.8, "sens": -1},  # œil droit, broches 36, 37
]
YEUX_FREQ_PWM = 400
YEUX_GAMMA    = 2.2

# Chaîne commune : coupe les basses, compresse, puis volume max sans saturer
FORT = ["highpass", "180", "contrast", "70", "gain", "-n", "-0.5"]

# effet -> (voix, chaîne sox)
EFFETS = {
    "droide":      ("homme", ["tempo", "1.05", "pitch", "220",
                              "echo", "0.8", "0.7", "3", "0.35",          # résonance métallique
                              "sinc", "250-6000"] + FORT),                 # voix "derrière un masque"
    "robot":       ("femme", ["tempo", str(VITESSE), "pitch", "-150", "flanger", "0", "1", "0", "50", "1", "sine", "50"] + FORT),
    "robot_grave": ("homme", ["tempo", str(VITESSE), "pitch", "-350", "echo", "0.9", "0.7", "12", "0.25"] + FORT),
    "clair":       ("femme", ["tempo", str(VITESSE)] + FORT),
}

SetLogLevel(-1)
print("⏳ Chargement de la reconnaissance vocale...")
modele = Model(MODELE)
print("⏳ Chargement des voix...")
voix = {nom: PiperVoice.load(f) for nom, f in FICHIERS_VOIX.items() if os.path.exists(f)}
if not voix:
    raise SystemExit("❌ Aucune voix trouvée : lance ./install.sh")
print("   voix disponibles :", ", ".join(voix))


class Yeux:
    """Fondu tournant sur les 2 yeux, uniquement pendant que le robot parle."""
    def __init__(self):
        for y in YEUX:
            y["leds"] = [PWMLED(p, frequency=YEUX_FREQ_PWM) for p in y["pins"]]
        self.actif = threading.Event()
        threading.Thread(target=self._boucle, daemon=True).start()

    def _boucle(self):
        while True:
            self.actif.wait()
            t0 = time.monotonic()
            while self.actif.is_set():
                t = time.monotonic() - t0
                for y in YEUX:
                    a = 2 * math.pi * y["vitesse"] * t * y["sens"]
                    y["leds"][0].value = (0.5 + 0.5 * math.sin(a)) ** YEUX_GAMMA
                    y["leds"][1].value = (0.5 + 0.5 * math.sin(a + math.pi)) ** YEUX_GAMMA
                time.sleep(0.01)
            for y in YEUX:
                for led in y["leds"]:
                    led.off()

    def allumer(self):
        self.actif.set()

    def eteindre(self):
        self.actif.clear()


yeux = Yeux()

PAGE = """<!DOCTYPE html>
<html lang="fr"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Robot Pi</title>
<style>
  body { margin:0; min-height:100vh; display:flex; flex-direction:column; align-items:center;
         justify-content:center; gap:16px; background:#1a1a1a; color:#eee; font-family:sans-serif; padding:20px; box-sizing:border-box; }
  h1 { font-size:22px; font-weight:500; margin:0; }
  textarea { width:min(600px,95vw); height:160px; background:#222; color:#eee; border:2px solid #444;
             border-radius:12px; padding:12px; font-size:16px; resize:vertical; box-sizing:border-box; }
  #partiel { width:min(600px,95vw); min-height:20px; color:#888; font-style:italic; font-size:14px; }
  .boutons { display:flex; gap:12px; flex-wrap:wrap; justify-content:center; }
  button, select { padding:14px 22px; border-radius:10px; border:2px solid #444; background:#2a2a2a;
                   color:#eee; font-size:16px; cursor:pointer; }
  button:disabled { opacity:.4; cursor:default; }
  #ecouter.on { background:#c0392b; border-color:#e74c3c; }
  #parler { background:#1e5a8a; border-color:#2e86c1; }
  #etat { font-size:14px; color:#aaa; }
  #erreur { font-size:13px; color:#e74c3c; min-height:16px; }
</style></head><body>
  <h1>Robot Raspberry Pi</h1>
  <textarea id="texte" placeholder="Le texte entendu apparaîtra ici... (modifiable)"></textarea>
  <div id="partiel"></div>
  <div class="boutons">
    <button id="ecouter">🎙️ Écouter</button>
    <button id="parler">🔊 Parler</button>
    <select id="effet">
      <option value="droide">Droïde majordome</option>
      <option value="robot">Robot</option>
      <option value="robot_grave">Robot grave</option>
      <option value="clair">Voix claire</option>
    </select>
    <button id="effacer">Effacer</button>
  </div>
  <div id="erreur"></div>
  <div id="etat">Connexion...</div>
<script>
const $ = id => document.getElementById(id);
let ecoute = false, prefixe = "";
const ws = new WebSocket("ws://" + location.host + "/ws");

ws.onopen  = () => $("etat").textContent = "Prêt";
ws.onclose = () => { $("etat").textContent = "Déconnecté du Pi"; $("ecouter").disabled = $("parler").disabled = true; };
ws.onmessage = e => {
  const d = JSON.parse(e.data);
  if (d.type === "partiel") $("partiel").textContent = d.texte;
  if (d.type === "texte" || d.type === "fin")
    $("texte").value = (prefixe ? prefixe + " " : "") + d.texte;
  if (d.type === "fin") {
    ecoute = false; $("partiel").textContent = "";
    $("ecouter").classList.remove("on"); $("ecouter").textContent = "🎙️ Écouter";
    $("parler").disabled = false; $("etat").textContent = "Prêt";
  }
  if (d.type === "etat") {
    $("etat").textContent = d.texte;
    $("parler").disabled = d.texte.startsWith("🔊");
    $("ecouter").disabled = d.texte.startsWith("🔊");
  }
};

$("ecouter").onclick = () => {
  $("erreur").textContent = "";
  if (!ecoute) {
    ecoute = true; prefixe = $("texte").value.trim();
    $("ecouter").classList.add("on"); $("ecouter").textContent = "⏹ Arrêter";
    $("parler").disabled = true;
    ws.send(JSON.stringify({ action: "ecouter" }));
  } else {
    ws.send(JSON.stringify({ action: "stop" }));
    $("etat").textContent = "Finalisation...";
  }
};

$("parler").onclick = () => {
  const t = $("texte").value.trim();
  if (!t) { $("erreur").textContent = "Écris ou dicte un texte d'abord"; return; }
  $("erreur").textContent = "";
  ws.send(JSON.stringify({ action: "parler", texte: t, effet: $("effet").value }));
};

$("texte").oninput = () => $("erreur").textContent = "";
$("effacer").onclick = () => { $("texte").value = ""; $("partiel").textContent = ""; };
</script></body></html>"""


class Ecoute:
    def __init__(self, ws, loop):
        self.ws, self.loop = ws, loop
        self.stop = threading.Event()
        self.textes = []
        self.thread = threading.Thread(target=self.run, daemon=True)

    def envoyer(self, data):
        asyncio.run_coroutine_threadsafe(self.ws.send_json(data), self.loop)

    def run(self):
        rec = KaldiRecognizer(modele, 16000)
        p = subprocess.Popen(
            ["sox", "-q", "-t", "alsa", MICRO, "-t", "raw", "-r", "16000", "-c", "1",
             "-b", "16", "-e", "signed-integer", "-", "highpass", "100", "gain", "-l", str(GAIN_MICRO)],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        try:
            while not self.stop.is_set():
                data = p.stdout.read(4000)
                if not data:
                    break
                if rec.AcceptWaveform(data):
                    t = json.loads(rec.Result()).get("text", "")
                    if t:
                        self.textes.append(t)
                        self.envoyer({"type": "texte", "texte": " ".join(self.textes)})
                        self.envoyer({"type": "partiel", "texte": ""})
                else:
                    self.envoyer({"type": "partiel", "texte": json.loads(rec.PartialResult()).get("partial", "")})
        finally:
            p.terminate()
            t = json.loads(rec.FinalResult()).get("text", "")
            if t:
                self.textes.append(t)
            print("📝", " ".join(self.textes))
            self.envoyer({"type": "fin", "texte": " ".join(self.textes)})


def synthese(texte, fichier, v):
    with wave.open(fichier, "wb") as wf:
        if hasattr(v, "synthesize_wav"):         # piper-tts récent
            v.synthesize_wav(texte, wf)
        else:                                    # ancienne version
            v.synthesize(texte, wf)


def dire(texte, effet):
    nom_voix, chaine = EFFETS.get(effet, EFFETS["droide"])
    v = voix.get(nom_voix) or next(iter(voix.values()))   # repli si la voix manque
    synthese(texte, "/tmp/tts.wav", v)
    subprocess.run(["sox", "/tmp/tts.wav", "/tmp/voix.wav"] + chaine, check=True)
    yeux.allumer()                               # les yeux s'animent pendant la parole
    try:
        subprocess.run(["aplay", "-q", "-D", HP, "/tmp/voix.wav"], check=True)
    finally:
        yeux.eteindre()


async def index(request):
    return web.Response(text=PAGE, content_type="text/html")


async def ws_handler(request):
    ws = web.WebSocketResponse()
    await ws.prepare(request)
    loop = asyncio.get_running_loop()
    ecoute = None
    try:
        async for msg in ws:
            if msg.type != web.WSMsgType.TEXT:
                continue
            d = json.loads(msg.data)
            if d.get("action") == "ecouter":
                if ecoute is None or not ecoute.thread.is_alive():
                    ecoute = Ecoute(ws, loop)
                    ecoute.thread.start()
                    await ws.send_json({"type": "etat", "texte": "🎙️ J'écoute..."})
            elif d.get("action") == "stop":
                if ecoute:
                    ecoute.stop.set()
            elif d.get("action") == "parler":
                t = d.get("texte", "").strip()
                if t:
                    print("🔊", t)
                    await ws.send_json({"type": "etat", "texte": "🔊 Je parle..."})
                    try:
                        await loop.run_in_executor(None, dire, t, d.get("effet", "droide"))
                        await ws.send_json({"type": "etat", "texte": "Prêt"})
                    except Exception as e:
                        await ws.send_json({"type": "etat", "texte": f"Erreur : {e}"})
    finally:
        if ecoute:
            ecoute.stop.set()
    return ws


def ip_locale():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("8.8.8.8", 80))
        return s.getsockname()[0]
    except Exception:
        return "raspberrypi"
    finally:
        s.close()


app = web.Application()
app.add_routes([web.get("/", index), web.get("/ws", ws_handler)])
print(f"🌐 Ouvre http://{ip_locale()}:{PORT}")
web.run_app(app, port=PORT, print=None)

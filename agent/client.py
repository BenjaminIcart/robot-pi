"""Client du robot : relie le micro et le haut-parleur du Pi à l'agent LiveKit.

- Page web (port 8090) avec un bouton "maintenir pour parler" + la conversation
- Bouton physique optionnel (GPIO25, broche 22, vers GND)
- Les yeux s'animent quand le robot parle

Lancement :  python3 agent/client.py   (l'agent agent/agent.py doit tourner aussi)
"""
import asyncio, json, math, os, socket, threading, time

from aiohttp import web
from dotenv import load_dotenv
from gpiozero import Button, PWMLED
from livekit import api, rtc

BASE = os.path.dirname(os.path.abspath(__file__))
load_dotenv(os.path.join(BASE, ".env.local"))

MICRO       = "plughw:CARD=Audio,DEV=0"
HP          = "plughw:CARD=MAX98357A,DEV=0"
SALLE       = "robot-pi"
AGENT_NOM   = "droide"      # doit correspondre à agent_name dans agent.py
PORT_WEB    = 8090
GAIN_MICRO  = 12            # dB
BOUTON_GPIO = 25            # broche 22 ; None pour désactiver
RATE        = 48000
FRAME       = RATE // 100   # 10 ms

YEUX = [
    {"pins": (5, 6),   "vitesse": 0.8, "sens": +1},  # broches 29, 31
    {"pins": (16, 26), "vitesse": 0.8, "sens": -1},  # broches 36, 37
]


# ---------- Yeux ----------
class Yeux:
    def __init__(self):
        for y in YEUX:
            y["leds"] = [PWMLED(p, frequency=400) for p in y["pins"]]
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
                    y["leds"][0].value = (0.5 + 0.5 * math.sin(a)) ** 2.2
                    y["leds"][1].value = (0.5 + 0.5 * math.sin(a + math.pi)) ** 2.2
                time.sleep(0.01)
            for y in YEUX:
                for led in y["leds"]:
                    led.off()

    def regler(self, on):
        (self.actif.set if on else self.actif.clear)()


# ---------- Page web ----------
PAGE = """<!DOCTYPE html>
<html lang="fr"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Droïde</title>
<style>
  body { margin:0; min-height:100vh; display:flex; flex-direction:column; align-items:center;
         justify-content:center; gap:18px; background:#1a1a1a; color:#eee; font-family:sans-serif; padding:20px; box-sizing:border-box; }
  h1 { font-size:22px; font-weight:500; margin:0; }
  #parler { width:190px; height:190px; border-radius:50%; border:4px solid #444; background:#2a2a2a;
            color:#eee; font-size:17px; cursor:pointer; user-select:none; touch-action:none; }
  #parler.on { background:#c0392b; border-color:#e74c3c; }
  #parler:disabled { opacity:.4; cursor:default; }
  #etat { font-size:14px; color:#aaa; }
  #chat { width:min(600px,95vw); max-height:40vh; overflow-y:auto; display:flex; flex-direction:column; gap:8px; }
  .msg { padding:10px 14px; border-radius:12px; font-size:15px; line-height:1.4; max-width:85%; }
  .user { align-self:flex-end; background:#1e5a8a; }
  .assistant { align-self:flex-start; background:#333; }
</style></head><body>
  <h1>Droïde majordome</h1>
  <div id="etat">Connexion...</div>
  <button id="parler" disabled>Maintenir<br>pour parler</button>
  <div id="chat"></div>
<script>
const $ = id => document.getElementById(id);
const ETATS = { absent:"Robot absent (agent.py lancé ?)", initializing:"Démarrage...",
  listening:"Prêt", thinking:"🤔 Réfléchit...", speaking:"🔊 Parle...", ecoute:"🎙️ Je t'écoute..." };
let ws, appuye = false;
function connecter() {
  ws = new WebSocket("ws://" + location.host + "/ws");
  ws.onmessage = e => {
    const d = JSON.parse(e.data);
    if (d.type === "etat") {
      $("etat").textContent = ETATS[d.etat] || d.etat;
      $("parler").disabled = d.etat === "absent";
    }
    if (d.type === "chat") {
      const m = document.createElement("div");
      m.className = "msg " + d.role; m.textContent = d.texte;
      $("chat").appendChild(m); $("chat").scrollTop = $("chat").scrollHeight;
    }
  };
  ws.onclose = () => { $("etat").textContent = "Déconnecté du Pi"; $("parler").disabled = true; setTimeout(connecter, 2000); };
}
connecter();
function presser(on) {
  if (on === appuye || !ws || ws.readyState !== 1) return;
  appuye = on;
  $("parler").classList.toggle("on", on);
  ws.send(on ? "appui" : "relache");
}
const b = $("parler");
b.addEventListener("pointerdown", () => presser(true));
["pointerup", "pointerleave", "pointercancel"].forEach(ev => b.addEventListener(ev, () => presser(false)));
</script></body></html>"""


class Client:
    def __init__(self):
        self.room = None            # créée dans lancer(), une fois la boucle asyncio démarrée
        self.yeux = Yeux()
        self.sockets = set()
        self.etat = "absent"
        self.appuye = False
        self.loop = None
        self.dernier_appel = 0.0

    # --- diffusion vers la page web ---
    async def diffuser(self, msg):
        for ws in list(self.sockets):
            try:
                await ws.send_json(msg)
            except Exception:
                self.sockets.discard(ws)

    def maj_etat(self, etat):
        self.etat = etat
        self.yeux.regler(etat == "speaking")
        asyncio.ensure_future(self.diffuser({"type": "etat", "etat": etat}))

    def agent(self):
        for p in self.room.remote_participants.values():
            if p.kind == rtc.ParticipantKind.PARTICIPANT_KIND_AGENT:
                return p
        return None

    # --- faire venir l'agent dans la salle ---
    async def appeler_agent(self):
        if self.agent() or time.monotonic() - self.dernier_appel < 20:
            return                      # déjà là, ou appel récent en attente
        self.dernier_appel = time.monotonic()
        lk = api.LiveKitAPI(os.environ["LIVEKIT_URL"], os.environ["LIVEKIT_API_KEY"],
                            os.environ["LIVEKIT_API_SECRET"])
        try:
            await lk.agent_dispatch.create_dispatch(
                api.CreateAgentDispatchRequest(agent_name=AGENT_NOM, room=SALLE))
            print("📨 Agent appelé dans la salle")
        except Exception as e:
            print("⚠️ Appel de l'agent impossible :", e)
        finally:
            await lk.aclose()

    async def surveiller_agent(self):
        while True:
            await self.appeler_agent()
            await asyncio.sleep(5)

    # --- appuyer pour parler ---
    async def appuyer(self, on):
        if on == self.appuye:
            return
        self.appuye = on
        a = self.agent()
        if not a:
            print("⚠️ Pas encore d'agent dans la salle (il arrive, ou agent.py n'est pas lancé)")
            return
        try:
            await self.room.local_participant.perform_rpc(
                destination_identity=a.identity, method="start_turn" if on else "end_turn", payload="")
            if on:
                await self.diffuser({"type": "etat", "etat": "ecoute"})
            print("🎙️ Appui" if on else "⏹️ Relâché")
        except Exception as e:
            print("⚠️ RPC :", e)

    # --- micro du Pi -> salle ---
    async def micro(self):
        source = rtc.AudioSource(RATE, 1)
        piste = rtc.LocalAudioTrack.create_audio_track("micro", source)
        await self.room.local_participant.publish_track(
            piste, rtc.TrackPublishOptions(source=rtc.TrackSource.SOURCE_MICROPHONE))
        proc = await asyncio.create_subprocess_exec(
            "sox", "-q", "-t", "alsa", MICRO, "-t", "raw", "-r", str(RATE), "-c", "1",
            "-b", "16", "-e", "signed-integer", "-", "highpass", "100", "gain", "-l", str(GAIN_MICRO),
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        print("🎙️ Micro publié")
        try:
            while True:
                data = await proc.stdout.readexactly(FRAME * 2)
                await source.capture_frame(rtc.AudioFrame(data, RATE, 1, FRAME))
        finally:
            proc.kill()

    # --- voix de l'agent -> haut-parleur ---
    async def haut_parleur(self, piste):
        proc = await asyncio.create_subprocess_exec(
            "aplay", "-q", "-D", HP, "-f", "S16_LE", "-r", str(RATE), "-c", "1",
            "-t", "raw", "--buffer-time=100000",
            stdin=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        print("🔊 Voix de l'agent branchée sur le haut-parleur")
        try:
            async for ev in rtc.AudioStream(piste, sample_rate=RATE, num_channels=1):
                proc.stdin.write(bytes(ev.frame.data))
                await proc.stdin.drain()
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            proc.kill()

    # --- page web ---
    async def page(self, request):
        return web.Response(text=PAGE, content_type="text/html")

    async def ws_handler(self, request):
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        self.sockets.add(ws)
        await ws.send_json({"type": "etat", "etat": self.etat})
        try:
            async for msg in ws:
                if msg.type == web.WSMsgType.TEXT:
                    await self.appuyer(msg.data == "appui")
        finally:
            self.sockets.discard(ws)
            if self.appuye:
                await self.appuyer(False)
        return ws

    async def lancer(self):
        self.loop = asyncio.get_running_loop()
        self.room = rtc.Room(loop=self.loop)
        room = self.room

        @room.on("track_subscribed")
        def _piste(track, publication, participant):
            if track.kind == rtc.TrackKind.KIND_AUDIO and participant.kind == rtc.ParticipantKind.PARTICIPANT_KIND_AGENT:
                asyncio.ensure_future(self.haut_parleur(track))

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
                await self.diffuser({"type": "chat", **d})
            asyncio.ensure_future(lire())
        room.register_text_stream_handler("robot-chat", _chat)

        jeton = (api.AccessToken(os.environ["LIVEKIT_API_KEY"], os.environ["LIVEKIT_API_SECRET"])
                 .with_identity("robot-pi").with_name("Robot Pi")
                 .with_grants(api.VideoGrants(room_join=True, room=SALLE))
                 .to_jwt())
        await room.connect(os.environ["LIVEKIT_URL"], jeton)
        print(f"✅ Connecté à la salle « {SALLE} »")
        if self.agent():
            self.maj_etat(self.agent().attributes.get("lk.agent.state", "listening"))
        asyncio.ensure_future(self.surveiller_agent())   # appelle l'agent et le rappelle s'il part

        # bouton physique
        if BOUTON_GPIO is not None:
            self.bouton = Button(BOUTON_GPIO, pull_up=True, bounce_time=0.05)
            self.bouton.when_pressed = lambda: asyncio.run_coroutine_threadsafe(self.appuyer(True), self.loop)
            self.bouton.when_released = lambda: asyncio.run_coroutine_threadsafe(self.appuyer(False), self.loop)

        # serveur web
        app = web.Application()
        app.add_routes([web.get("/", self.page), web.get("/ws", self.ws_handler)])
        runner = web.AppRunner(app)
        await runner.setup()
        await web.TCPSite(runner, port=PORT_WEB).start()
        print(f"🌐 Ouvre http://{ip_locale()}:{PORT_WEB}")

        await self.micro()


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
    try:
        asyncio.run(Client().lancer())
    except KeyboardInterrupt:
        print("Arrêt")

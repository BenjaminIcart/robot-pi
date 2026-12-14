"""Talkie : la page web capte le micro du PC/téléphone et le Pi le joue sur le haut-parleur.
Nécessite HTTPS (certificat auto-signé créé par install.sh)."""
import os, ssl, socket, subprocess
from aiohttp import web

BASE = os.path.dirname(os.path.abspath(__file__))
HP   = "plughw:CARD=MAX98357A,DEV=0"
PORT = 8443

PAGE = """<!DOCTYPE html>
<html lang="fr"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Talkie Pi</title>
<style>
  body { margin:0; min-height:100vh; display:flex; flex-direction:column; align-items:center;
         justify-content:center; gap:22px; background:#1a1a1a; color:#eee; font-family:sans-serif; }
  h1 { font-size:22px; font-weight:500; margin:0; }
  #parler { width:180px; height:180px; border-radius:50%; border:4px solid #444; background:#2a2a2a;
            color:#eee; font-size:17px; cursor:pointer; user-select:none; touch-action:none; }
  #parler.on { background:#c0392b; border-color:#e74c3c; }
  #parler:disabled { opacity:.4; cursor:default; }
  .ligne { display:flex; align-items:center; gap:12px; font-size:14px; }
  .vu { width:260px; height:10px; background:#333; border-radius:5px; overflow:hidden; }
  #niveau { height:100%; width:0; background:#2ecc71; transition:width .05s; }
  #etat { font-size:13px; color:#888; }
  button.petit { padding:10px 18px; border-radius:8px; border:1px solid #555; background:#2a2a2a; color:#eee; cursor:pointer; }
</style></head><body>
  <h1>Talkie Raspberry Pi</h1>
  <button class="petit" id="activer">Activer le micro</button>
  <button id="parler" disabled>Maintenir<br>pour parler</button>
  <label class="ligne"><input type="checkbox" id="continu"> Mode continu (sans maintenir)</label>
  <label class="ligne">Volume <input type="range" id="volume" min="0.5" max="8" step="0.5" value="3"> <span id="vval">x3</span></label>
  <div class="vu"><div id="niveau"></div></div>
  <div id="etat">Micro inactif</div>
<script>
let ctx, ws, gain, actif = false;
const $ = id => document.getElementById(id);

$("volume").oninput = e => { $("vval").textContent = "x" + e.target.value; if (gain) gain.gain.value = +e.target.value; };

$("activer").onclick = async () => {
  try {
    const stream = await navigator.mediaDevices.getUserMedia({ audio: {
      echoCancellation: true, noiseSuppression: true, autoGainControl: true } });
    ctx = new AudioContext();
    const src = ctx.createMediaStreamSource(stream);
    gain = ctx.createGain(); gain.gain.value = +$("volume").value;
    const proc = ctx.createScriptProcessor(2048, 1, 1);
    src.connect(gain).connect(proc); proc.connect(ctx.destination);
    proc.onaudioprocess = e => {
      const inp = e.inputBuffer.getChannelData(0);
      const out = new Int16Array(inp.length);
      let pic = 0;
      for (let i = 0; i < inp.length; i++) {
        const v = Math.max(-1, Math.min(1, inp[i]));
        out[i] = v * 32767; pic = Math.max(pic, Math.abs(v));
      }
      e.outputBuffer.getChannelData(0).fill(0);
      $("niveau").style.width = (pic * 100) + "%";
      $("niveau").style.background = pic > 0.95 ? "#e74c3c" : "#2ecc71";
      if (actif && ws && ws.readyState === 1) ws.send(out.buffer);
    };
    ws = new WebSocket("wss://" + location.host + "/ws");
    ws.binaryType = "arraybuffer";
    ws.onopen  = () => { $("etat").textContent = "Connecté au Pi"; $("parler").disabled = false; };
    ws.onclose = () => { $("etat").textContent = "Déconnecté"; $("parler").disabled = true; parler(false); };
    $("activer").style.display = "none";
  } catch (err) {
    $("etat").textContent = "Erreur micro : " + err.message;
  }
};

function parler(on) {
  if (on === actif) return;
  actif = on;
  if (ws && ws.readyState === 1) ws.send(on ? "start:" + ctx.sampleRate : "stop");
  $("parler").classList.toggle("on", on);
  $("parler").innerHTML = on ? "En direct" : ($("continu").checked ? "Cliquer<br>pour parler" : "Maintenir<br>pour parler");
  $("etat").textContent = on ? "🔴 Diffusion sur le haut-parleur" : "Connecté au Pi";
}

const b = $("parler");
b.addEventListener("pointerdown", e => { if ($("continu").checked) parler(!actif); else parler(true); });
["pointerup", "pointerleave", "pointercancel"].forEach(ev =>
  b.addEventListener(ev, () => { if (!$("continu").checked) parler(false); }));
$("continu").onchange = () => { parler(false); };
</script></body></html>"""


def lancer_aplay(rate):
    return subprocess.Popen(
        ["aplay", "-q", "-D", HP, "-f", "S16_LE", "-r", str(rate), "-c", "1",
         "-t", "raw", "--buffer-time=150000"],
        stdin=subprocess.PIPE)


def arreter(p):
    if p:
        try:
            p.stdin.close()
        except Exception:
            pass
        p.terminate()


async def index(request):
    return web.Response(text=PAGE, content_type="text/html")


async def ws_handler(request):
    ws = web.WebSocketResponse(max_msg_size=0)
    await ws.prepare(request)
    print(f"🔗 Connecté : {request.remote}")
    lecteur = None
    try:
        async for msg in ws:
            if msg.type == web.WSMsgType.TEXT:
                if msg.data.startswith("start:"):
                    arreter(lecteur)
                    lecteur = lancer_aplay(int(float(msg.data[6:])))
                    print("🔴 Diffusion")
                elif msg.data == "stop":
                    arreter(lecteur)
                    lecteur = None
                    print("⏹️ Stop")
            elif msg.type == web.WSMsgType.BINARY and lecteur:
                try:
                    lecteur.stdin.write(msg.data)
                    lecteur.stdin.flush()
                except BrokenPipeError:
                    lecteur = None
    finally:
        arreter(lecteur)
        print("❌ Déconnecté")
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

ssl_ctx = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
ssl_ctx.load_cert_chain(os.path.join(BASE, "cert.pem"), os.path.join(BASE, "key.pem"))

print(f"🌐 Ouvre https://{ip_locale()}:{PORT} sur ton PC")
web.run_app(app, port=PORT, ssl_context=ssl_ctx, print=None)

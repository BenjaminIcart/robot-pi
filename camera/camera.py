"""Détecte la caméra du Pi et diffuse le flux vidéo dans une page web (MJPEG)."""
import io, socket, socketserver
from http import server
from threading import Condition
from picamera2 import Picamera2
from picamera2.encoders import JpegEncoder
from picamera2.outputs import FileOutput

PORT = 8000
RESOLUTION = (1280, 720)
LARGEUR_CADRE = 640          # largeur du rectangle sur la page (px)

# --- 1. Détection ---
cams = Picamera2.global_camera_info()
if not cams:
    print("❌ Aucune caméra détectée")
    print("   → Pi éteint, vérifie le sens et l'enfoncement de la nappe aux 2 bouts")
    print("   → Pi 5 : il faut une nappe 22 broches (pas celle d'origine en 15)")
    print("   → Teste aussi : rpicam-hello --list-cameras")
    raise SystemExit
for i, c in enumerate(cams):
    print(f"✅ Caméra {i} détectée : {c.get('Model')} ({c.get('Location', '?')})")

# --- 2. Page web ---
PAGE = f"""<!DOCTYPE html>
<html lang="fr"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Caméra Pi</title>
<style>
  body {{ margin:0; min-height:100vh; display:flex; flex-direction:column;
         align-items:center; justify-content:center; gap:16px;
         background:#1a1a1a; font-family:sans-serif; color:#eee; }}
  h1 {{ font-size:20px; font-weight:500; margin:0; }}
  .cadre {{ width:{LARGEUR_CADRE}px; max-width:95vw; aspect-ratio:{RESOLUTION[0]}/{RESOLUTION[1]};
           border:3px solid #444; border-radius:12px; overflow:hidden; background:#000; }}
  .cadre img {{ width:100%; height:100%; object-fit:cover; display:block; }}
  .info {{ font-size:13px; color:#888; }}
</style></head>
<body>
  <h1>Caméra Raspberry Pi</h1>
  <div class="cadre"><img src="stream.mjpg" alt="Flux caméra"></div>
  <div class="info">{RESOLUTION[0]}×{RESOLUTION[1]} · flux en direct</div>
</body></html>"""


# --- 3. Flux vidéo ---
class Sortie(io.BufferedIOBase):
    def __init__(self):
        self.frame = None
        self.condition = Condition()

    def write(self, buf):
        with self.condition:
            self.frame = buf
            self.condition.notify_all()


class Handler(server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.path == "/":
            contenu = PAGE.encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", len(contenu))
            self.end_headers()
            self.wfile.write(contenu)
        elif self.path == "/stream.mjpg":
            self.send_response(200)
            self.send_header("Cache-Control", "no-cache, private")
            self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=FRAME")
            self.end_headers()
            try:
                while True:
                    with sortie.condition:
                        sortie.condition.wait()
                        frame = sortie.frame
                    self.wfile.write(b"--FRAME\r\n")
                    self.send_header("Content-Type", "image/jpeg")
                    self.send_header("Content-Length", len(frame))
                    self.end_headers()
                    self.wfile.write(frame)
                    self.wfile.write(b"\r\n")
            except Exception:
                pass
        else:
            self.send_error(404)


class Serveur(socketserver.ThreadingMixIn, server.HTTPServer):
    allow_reuse_address = True
    daemon_threads = True


def ip_locale():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("8.8.8.8", 80))
        return s.getsockname()[0]
    except Exception:
        return "raspberrypi"
    finally:
        s.close()


cam = Picamera2()
cam.configure(cam.create_video_configuration(main={"size": RESOLUTION}))
sortie = Sortie()
cam.start_recording(JpegEncoder(), FileOutput(sortie))

print(f"🎥 Flux en direct : http://{ip_locale()}:{PORT}")
print("   (Ctrl+C pour arrêter)")
try:
    Serveur(("", PORT), Handler).serve_forever()
except KeyboardInterrupt:
    print("Arrêt")
finally:
    cam.stop_recording()

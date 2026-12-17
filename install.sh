#!/bin/bash
# Installation complète du projet robot-pi sur Raspberry Pi OS (64 bits)
set -e
cd "$(dirname "$0")"

echo "=== Paquets système ==="
sudo apt update
sudo apt install -y python3-gpiozero python3-lgpio python3-serial python3-picamera2 \
  python3-aiohttp python3-opencv opencv-data ffmpeg sox libsox-fmt-alsa libsox-fmt-mp3 mpg123 unzip wget openssl

echo "=== Paquets Python ==="
pip install vosk piper-tts "livekit-agents~=1.9" livekit-api livekit-plugins-noise-cancellation livekit-plugins-silero python-dotenv ddgs --break-system-packages
pip install -U yt-dlp --break-system-packages     # YouTube change souvent : garder yt-dlp à jour

if [ ! -f agent/.env.local ]; then
  cp agent/.env.example agent/.env.local
  echo "ℹ️ Remplis tes identifiants LiveKit dans agent/.env.local"
fi

echo "=== Modèle de reconnaissance vocale (Vosk FR) ==="
if [ ! -d robot/model ]; then
  wget -c --tries=5 -O /tmp/vosk-fr.zip https://alphacephei.com/vosk/models/vosk-model-small-fr-0.22.zip
  unzip -q -o /tmp/vosk-fr.zip -d robot/
  mv robot/vosk-model-small-fr-0.22 robot/model
else
  echo "déjà présent"
fi

echo "=== Voix Piper (siwis + tom) ==="
URL=https://huggingface.co/rhasspy/piper-voices/resolve/main/fr/fr_FR
for v in siwis tom; do
  for ext in onnx onnx.json; do
    f="robot/fr_FR-$v-medium.$ext"
    if [ ! -s "$f" ]; then
      wget -c --tries=5 -O "$f" "$URL/$v/medium/fr_FR-$v-medium.$ext" || echo "⚠️ échec : $f (relance install.sh)"
    fi
  done
  taille=$(stat -c %s "robot/fr_FR-$v-medium.onnx" 2>/dev/null || echo 0)
  if [ "$taille" -lt 1000000 ]; then
    echo "⚠️ robot/fr_FR-$v-medium.onnx incomplet ($taille octets) : supprime-le et relance install.sh"
  fi
done

echo "=== Modèle de détection de visages (YuNet) ==="
mkdir -p modeles
f=modeles/face_detection_yunet_2023mar.onnx
if [ ! -s "$f" ]; then
  wget -c --tries=5 -O "$f" https://github.com/opencv/opencv_zoo/raw/main/models/face_detection_yunet/face_detection_yunet_2023mar.onnx \
    || echo "⚠️ échec : $f (relance install.sh)"
else
  echo "déjà présent"
fi
if [ "$(stat -c %s "$f" 2>/dev/null || echo 0)" -lt 100000 ]; then
  rm -f "$f"
  echo "⚠️ modèle de visages incomplet, supprimé : relance install.sh (sinon détection Haar, moins précise)"
fi

echo "=== Modèle de reconnaissance des visages (SFace) ==="
f=modeles/face_recognition_sface_2021dec.onnx
if [ "$(stat -c %s "$f" 2>/dev/null || echo 0)" -lt 5000000 ]; then
  rm -f "$f"
  wget --tries=5 -O "$f" https://github.com/opencv/opencv_zoo/raw/main/models/face_recognition_sface/face_recognition_sface_2021dec.onnx \
    || echo "⚠️ échec : $f (relance install.sh, ou le robot le téléchargera lui-même)"
  if [ "$(stat -c %s "$f" 2>/dev/null || echo 0)" -lt 5000000 ]; then rm -f "$f"; fi
else
  echo "déjà présent"
fi

echo "=== Dossiers musique et sons ==="
mkdir -p musique sons
[ -f sons/demarrage.mp3 ] || [ -f sons/demarrage.wav ] || \
  echo "ℹ️ Mets ton son de démarrage dans sons/demarrage.mp3 (sinon son synthétique) et tes musiques dans musique/"

echo "=== Journal système persistant (diagnostic des redémarrages) ==="
if [ ! -d /var/log/journal ]; then
  sudo mkdir -p /var/log/journal
  sudo systemd-tmpfiles --create --prefix /var/log/journal
  sudo systemctl restart systemd-journald
  echo "journal persistant activé (effectif à partir du prochain démarrage)"
else
  echo "déjà actif"
fi

echo "=== Certificat HTTPS pour le talkie ==="
if [ ! -f talkie/cert.pem ]; then
  openssl req -x509 -newkey rsa:2048 -nodes -keyout talkie/key.pem -out talkie/cert.pem \
    -days 3650 -subj "/CN=raspberrypi"
else
  echo "déjà présent"
fi

echo
echo "✅ Installation terminée."
echo "Pense à vérifier /boot/firmware/config.txt (voir README.md) puis à redémarrer."

# Wi-Fi de secours (point d'accès « C-3PO » si aucun réseau) + droits pour la page web
if command -v nmcli >/dev/null; then
  ./wifi/installer.sh
fi

#!/bin/bash
# Bluetooth (code PIN) et AirPlay vers le haut-parleur du robot.
#   ./sansfil/installer.sh
# Le son du téléphone passe par le mixeur de client.py (comme la musique) : volume musique,
# baisse automatique quand C-3PO écoute ou parle. Activation : cases à cocher de la page web.
set -e
cd "$(dirname "$0")"
PIN=2376

echo "=== Paquets ==="
sudo apt-get update -qq
sudo apt-get install -y bluez bluez-tools bluez-alsa-utils shairport-sync alsa-utils rfkill avahi-daemon avahi-utils
# AirPlay 2 a besoin de nqptp (horloge) ; sans lui shairport-sync refuse de démarrer
sudo apt-get install -y nqptp 2>/dev/null && sudo systemctl enable --now nqptp || echo "ℹ️ nqptp indisponible (AirPlay 1 seulement)"
sudo systemctl enable --now avahi-daemon

echo "=== AirPlay (shairport-sync, lancé par le robot lui-même) ==="
# le service système enverrait le son directement à l'ampli, que le robot utilise déjà
sudo systemctl disable --now shairport-sync 2>/dev/null || true
if ! shairport-sync -h 2>&1 | grep -q "stdout"; then
  echo "⚠️ cette version de shairport-sync n'a pas la sortie « stdout » : AirPlay ne pourra pas marcher"
fi

echo "=== Bluetooth (bluez-alsa en récepteur A2DP) ==="
# bluealsa-aplay jouerait le son sur l'ampli : c'est le robot qui le lit
sudo systemctl disable --now bluealsa-aplay 2>/dev/null || true
UNITE=$(systemctl list-unit-files 2>/dev/null | grep -oE '^bluealsad?\.service' | head -1)
BIN=$(command -v bluealsad || command -v bluealsa || true)
if [ -n "$UNITE" ] && [ -n "$BIN" ]; then
  sudo mkdir -p /etc/systemd/system/$UNITE.d
  printf '[Service]\nExecStart=\nExecStart=%s -S -p a2dp-sink\n' "$BIN" | sudo tee /etc/systemd/system/$UNITE.d/robot.conf > /dev/null
  sudo systemctl daemon-reload
  sudo systemctl enable "$UNITE"
  sudo systemctl restart "$UNITE"
else
  echo "⚠️ service bluez-alsa introuvable : Bluetooth indisponible"
fi
if pgrep -x wireplumber > /dev/null; then
  echo "⚠️ PipeWire/WirePlumber tourne aussi : il peut prendre le Bluetooth audio à la place de bluez-alsa"
fi

# code PIN demandé au téléphone
echo "* $PIN" | sudo tee /etc/bluetooth/robot-pin.conf > /dev/null
sudo chmod 600 /etc/bluetooth/robot-pin.conf
sudo tee /etc/systemd/system/robot-bt-agent.service > /dev/null <<UNIT
[Unit]
Description=Robot C-3PO : agent d'appairage Bluetooth (code PIN)
After=bluetooth.service
Requires=bluetooth.service

[Service]
ExecStart=$(command -v bt-agent) -c NoInputNoOutput -p /etc/bluetooth/robot-pin.conf
Restart=on-failure
UNIT

# aide root appelée par la page web
sudo install -o root -g root -m 755 robot-bt /usr/local/sbin/robot-bt
echo "$USER ALL=(root) NOPASSWD: /usr/local/sbin/robot-bt" | sudo tee /etc/sudoers.d/robot-pi-bt > /dev/null
sudo chmod 440 /etc/sudoers.d/robot-pi-bt
sudo visudo -cf /etc/sudoers.d/robot-pi-bt > /dev/null || { sudo rm -f /etc/sudoers.d/robot-pi-bt; echo "❌ règle sudo invalide"; exit 1; }
# accès au son Bluetooth (D-Bus de bluez-alsa) pour l'utilisateur du robot
sudo usermod -aG bluetooth,audio "$USER"
sudo systemctl daemon-reload

echo "✅ Installé. Redémarre le Pi une fois (sudo reboot), puis coche Bluetooth / AirPlay sur la page."
echo "   Bluetooth : appareil « C-3PO », code $PIN · AirPlay : « C-3PO » dans le menu AirPlay de l'iPhone"

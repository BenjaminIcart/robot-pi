#!/bin/bash
# Installe le Wi-Fi de secours et donne à la page web le droit de changer de réseau.
#   ./wifi/installer.sh
cd "$(dirname "$0")"
DIR="$(pwd)"
if ! command -v nmcli >/dev/null; then
  echo "❌ NetworkManager (nmcli) absent : le Wi-Fi de secours ne peut pas fonctionner sur ce système."
  exit 1
fi
chmod +x wifi_secours.sh
# la page web (utilisateur $USER) peut utiliser nmcli sans mot de passe
echo "$USER ALL=(root) NOPASSWD: $(command -v nmcli)" | sudo tee /etc/sudoers.d/robot-pi-wifi > /dev/null
sudo chmod 440 /etc/sudoers.d/robot-pi-wifi
if ! sudo visudo -cf /etc/sudoers.d/robot-pi-wifi > /dev/null; then
  sudo rm -f /etc/sudoers.d/robot-pi-wifi; echo "❌ règle sudo invalide, annulée"; exit 1
fi
sudo tee /etc/systemd/system/robot-wifi.service > /dev/null <<UNIT
[Unit]
Description=Robot C-3PO : point d'accès Wi-Fi de secours
After=NetworkManager.service
Wants=NetworkManager.service

[Service]
ExecStart=$DIR/wifi_secours.sh
Restart=always
RestartSec=10

[Install]
WantedBy=multi-user.target
UNIT
sudo systemctl daemon-reload
sudo systemctl enable --now robot-wifi
echo "✅ Wi-Fi de secours installé."
echo "   Sans réseau au démarrage, le robot crée le Wi-Fi « $(grep -m1 '^SSID_AP=' wifi_secours.sh | cut -d'"' -f2) »"
echo "   (mot de passe : $(grep -m1 '^MDP_AP=' wifi_secours.sh | cut -d'"' -f2)), puis ouvre http://10.42.0.1:8090"

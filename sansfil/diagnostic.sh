#!/bin/bash
# Diagnostic Bluetooth / AirPlay : ./sansfil/diagnostic.sh 2>&1 | tee /tmp/diag.txt
cd "$(dirname "$0")/.."
t() { echo; echo "===== $* ====="; }
t "Réglages de la page"; cat agent/reglages.json 2>/dev/null; echo
t "Paquets"; for p in bluez bluez-tools bluez-alsa-utils shairport-sync nqptp avahi-daemon pipewire wireplumber; do
  printf "%-18s %s\n" "$p" "$(dpkg-query -W -f='${Status} ${Version}' "$p" 2>/dev/null || echo absent)"; done
t "Services (activé au démarrage / en marche)"
for s in bluetooth bluealsa bluealsad bluealsa-aplay robot-bt-agent avahi-daemon nqptp shairport-sync; do
  printf "%-16s %-10s %s\n" "$s" "$(systemctl is-enabled $s 2>/dev/null || echo -)" "$(systemctl is-active $s 2>/dev/null)"; done
t "Utilisateur"; id
t "PipeWire / WirePlumber en marche ?"; pgrep -a -x wireplumber; pgrep -a -x pipewire; echo "(rien = bien)"
t "shairport-sync"; shairport-sync -V 2>&1 | head -3; pgrep -a shairport-sync || echo "pas en marche"
t "Test shairport-sync 6 s (autre port)"; timeout 6 shairport-sync -a test-diag --port=5099 -o stdout -v 2>&1 >/dev/null | tail -12
t "Annonces AirPlay sur le réseau (avahi)"; command -v avahi-browse >/dev/null && timeout 5 avahi-browse -rpt _raop._tcp 2>/dev/null | head -5 || echo "avahi-browse absent (sudo apt install avahi-utils)"
t "Adresse IP"; hostname -I
t "Bluetooth : matériel"; rfkill list bluetooth; timeout 5 bluetoothctl show 2>&1 | head -20
t "Bluetooth : mode appairage"; sudo btmgmt -i hci0 info 2>&1 | head -12
t "Aide robot-bt"; ls -l /usr/local/sbin/robot-bt /etc/sudoers.d/robot-pi-bt /etc/bluetooth/robot-pin.conf 2>&1; sudo -n /usr/local/sbin/robot-bt activer 2>&1
t "bluez-alsa"; bluealsa-cli list-services 2>&1; bluealsa-cli list-pcms 2>&1
t "Appareils appairés"; timeout 5 bluetoothctl devices Paired 2>&1
t "Journal Bluetooth / bluealsa / agent / nqptp (démarrage actuel)"
sudo journalctl -b --no-pager -n 40 -u bluetooth -u bluealsa -u bluealsad -u robot-bt-agent -u nqptp -u avahi-daemon 2>&1 | tail -40
t "Messages du robot"; sudo journalctl -b --no-pager -u robot-pi 2>/dev/null | grep -E "AirPlay|Bluetooth|airplay|bluetooth|📡|📱|🔵|shairport" | tail -20

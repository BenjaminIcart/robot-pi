#!/bin/bash
# Point d'accès Wi-Fi de secours (lancé en root par le service robot-wifi).
# Si le Pi n'a ni Wi-Fi ni câble réseau, il crée son propre Wi-Fi « C-3PO » :
# connecte-toi dessus puis ouvre http://10.42.0.1:8090 pour choisir un réseau (tuile Wi-Fi).
# Toutes les 5 min, s'il n'y a personne sur le point d'accès, il réessaie les réseaux connus.
SSID_AP="C-3PO"
MDP_AP="c3po-robot"          # 8 caractères minimum
CON=robot-ap
IF=wlan0
ATTENTE_DEMARRAGE=60         # s laissées au Pi pour se connecter tout seul au démarrage
VERIF=20                     # s entre deux vérifications
REESSAI=300                  # s en point d'accès avant de réessayer les réseaux connus
OCCUPE=/tmp/robot-wifi-occupe   # touché par la page pendant une connexion : on n'intervient pas

journal() { echo "[wifi] $*"; }
connecte() { nmcli -t -f TYPE,NAME con show --active 2>/dev/null | grep -v ":$CON$" | grep -qE "^(802-11-wireless|802-3-ethernet):"; }
ap_actif() { nmcli -t -f NAME con show --active 2>/dev/null | grep -qx "$CON"; }
occupe() { [ -f "$OCCUPE" ] && [ $(( $(date +%s) - $(stat -c %Y "$OCCUPE") )) -lt 120 ]; }
personne() { [ -z "$(iw dev $IF station dump 2>/dev/null)" ]; }

if ! command -v nmcli >/dev/null; then journal "NetworkManager (nmcli) absent : point d'accès impossible"; exit 1; fi

# crée le profil du point d'accès (une seule fois)
if ! nmcli con show "$CON" >/dev/null 2>&1; then
  nmcli con add type wifi ifname "$IF" con-name "$CON" autoconnect no ssid "$SSID_AP" \
    802-11-wireless.mode ap 802-11-wireless.band bg ipv4.method shared \
    wifi-sec.key-mgmt wpa-psk wifi-sec.psk "$MDP_AP" >/dev/null && journal "profil du point d'accès créé"
fi
nmcli con modify "$CON" 802-11-wireless.ssid "$SSID_AP" wifi-sec.psk "$MDP_AP" 2>/dev/null

sleep $ATTENTE_DEMARRAGE
debut_ap=0
while true; do
  if occupe; then
    :
  elif ap_actif; then
    if [ $(( $(date +%s) - debut_ap )) -ge $REESSAI ] && personne; then
      journal "personne sur le point d'accès : je réessaie les réseaux connus"
      nmcli con down "$CON" >/dev/null 2>&1
      nmcli --wait 40 dev connect "$IF" >/dev/null 2>&1
      sleep 5
      if connecte; then journal "reconnecté à un réseau connu"
      else nmcli con up "$CON" >/dev/null 2>&1; debut_ap=$(date +%s); journal "toujours rien : point d'accès relancé"; fi
    fi
  elif ! connecte; then
    sleep $VERIF
    if ! occupe && ! connecte && ! ap_actif; then
      journal "pas de réseau : création du Wi-Fi « $SSID_AP » (page : http://10.42.0.1:8090)"
      nmcli con up "$CON" >/dev/null 2>&1 && debut_ap=$(date +%s)
    fi
  fi
  sleep $VERIF
done

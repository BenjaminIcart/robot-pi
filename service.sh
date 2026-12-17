#!/bin/bash
# Lancement automatique du robot au démarrage (service systemd "robot-pi").
#   ./service.sh installer     active le lancement au démarrage et le démarre
#   ./service.sh desinstaller  désactive le lancement au démarrage
#   ./service.sh demarrer | arreter | redemarrer | etat
#   ./service.sh logs          affiche les messages en direct (Ctrl+C pour quitter)
cd "$(dirname "$0")"
DIR="$(pwd)"
NOM=robot-pi
case "$1" in
  installer)
    sed -e "s|__USER__|$USER|" -e "s|__DIR__|$DIR|g" robot-pi.service.modele \
      | sudo tee /etc/systemd/system/$NOM.service > /dev/null
    sudo systemctl daemon-reload
    sudo systemctl enable --now $NOM
    echo "✅ Le robot se lancera à chaque démarrage. Messages : ./service.sh logs"
    ;;
  desinstaller)
    sudo systemctl disable --now $NOM
    sudo rm -f /etc/systemd/system/$NOM.service
    sudo systemctl daemon-reload
    echo "Lancement automatique désactivé."
    ;;
  demarrer)   sudo systemctl start $NOM ;;
  arreter)    sudo systemctl stop $NOM ;;
  redemarrer) sudo systemctl restart $NOM ;;
  etat)       systemctl status $NOM --no-pager ;;
  logs)       journalctl -u $NOM -f -n 50 ;;
  *) echo "Usage : ./service.sh installer|desinstaller|demarrer|arreter|redemarrer|etat|logs" ;;
esac

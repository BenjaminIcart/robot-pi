#!/bin/bash
# Lance l'agent IA puis le client du robot. Ctrl+C arrête les deux.
cd "$(dirname "$0")"
if [ ! -f .env.local ]; then
  echo "❌ agent/.env.local manquant : copie .env.example en .env.local et remplis tes identifiants LiveKit"
  exit 1
fi
if grep -q "ton-projet\|APIxxxxxxxx" .env.local; then
  echo "❌ agent/.env.local contient encore les valeurs d'exemple : mets tes identifiants LiveKit (cloud.livekit.io → Settings → Keys)"
  exit 1
fi
export PYTHONUNBUFFERED=1
REDEMARRER=42     # code de sortie du client pour « relance tout » (bouton Mettre à jour de la page)
AGENT=
trap '[ -n "$AGENT" ] && kill $AGENT 2>/dev/null' EXIT
trap 'exit 0' TERM INT
while true; do
  # la sortie de l'agent va aussi dans agent.log, affiché dans la console de la page web
  python3 agent.py start > >(tee agent.log) 2>&1 &
  AGENT=$!
  sleep 3
  python3 client.py
  CODE=$?
  kill $AGENT 2>/dev/null; wait $AGENT 2>/dev/null; AGENT=
  [ $CODE -eq $REDEMARRER ] || exit $CODE
  echo "🔄 Redémarrage du robot..."
  sleep 1
done

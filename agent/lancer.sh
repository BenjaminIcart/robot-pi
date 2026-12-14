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
python3 agent.py start &
AGENT=$!
trap "kill $AGENT 2>/dev/null" EXIT
sleep 3
python3 client.py

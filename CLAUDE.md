# robot-pi : consignes pour Claude

Robot de bureau « C-3PO » sur Raspberry Pi : tête rotative (NEMA 17 + TMC2209) calibrée par aimants,
caméra avec suivi de visages, yeux LED, micro USB, ampli MAX98357A, IA vocale LiveKit.

**Lis d'abord `docs/CONTEXTE_PROJET.md`** : câblage, architecture, protocoles, réglages, historique des
bugs et de leurs causes, ce qui n'est pas encore vérifié sur le matériel.

## L'essentiel

- Système principal : `agent/agent.py` (agent LiveKit, IA C-3PO) + `agent/client.py` (tout le
  matériel, la page web 8090/8091, le mixeur audio, le mot-clé, la détection de fin de phrase).
  Lancement sur le Pi : `./agent/lancer.sh`. Les autres dossiers sont des scripts de test autonomes,
  à ne pas lancer en même temps (mêmes broches, micro, caméra, ampli).
- Tout tourne sur le Pi de l'utilisateur ; Claude n'y a pas accès. Teste avec des GPIO simulés et de
  faux binaires (`aplay`, `sox`, `yt-dlp`, `journalctl`) avant de pousser (méthode : section 18 du contexte).
- Dis clairement ce qui a été testé en simulation et ce qui reste à vérifier sur le matériel.

## Pièges connus (ne pas les réintroduire)

- `rtc.Room` doit être créée **dans** la boucle asyncio (`rtc.Room(loop=...)`), sinon aucun événement.
- Dispatch **explicite** de l'agent (`agent_name="droide"`) : le client le rappelle s'il est absent.
- `commit_user_turn(transcript_timeout=2.5, ...)` : un timeout long rend les réponses très lentes.
- Un outil LiveKit qui renvoie `None` ne relance pas le LLM (utilisé par `attendre_reponse`).
- L'ampli ne s'ouvre qu'une fois : tout son passe par le mixeur du client (`self.effets`, `self.mus`, `self.voix`).
- Périphériques ALSA par **nom** (`CARD=Audio`, `CARD=MAX98357A`), jamais par numéro.
- STEP sur GPIO27 (GPIO18 = I2S). Capteur AVANT = GPIO17, ARRIÈRE = GPIO22.
- `sox` en flux : pas de `gain -n` (il lit tout avant de sortir).
- Rotation physique limitée à ±90° (fente des câbles) ; butée logicielle ±80°.
- Vérifie les signatures LiveKit dans les sources (`livekit/agents`, `livekit/python-sdks`) : l'API évolue vite.

## Style

- Réponses en **français**, concises, avec du code complet et copiable.
- Commits en français ; l'utilisateur récupère avec `git pull`.

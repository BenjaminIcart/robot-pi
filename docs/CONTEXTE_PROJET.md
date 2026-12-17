# Contexte complet du projet robot-pi (C-3PO)

Ce document résume **tout** ce qui a été fait et décidé pendant les sessions de travail avec Claude
(9 → 16 décembre 2026), pour qu'une nouvelle session puisse reprendre le projet sans rien redemander.
Il complète le `README.md` (orienté utilisation) avec le *pourquoi*, l'architecture interne, les
protocoles, l'historique des bugs et ce qui reste à vérifier.

> État au 16/12/2026 : dernier commit `5f66bbc`. Tout fonctionne sur le Pi selon les retours de
> l'utilisateur, sauf les points listés en section 15 (non vérifiés sur le vrai matériel).

---

## Sommaire

1. [Le robot en bref](#1-le-robot-en-bref)
2. [Matériel et environnement](#2-matériel-et-environnement)
3. [Câblage complet](#3-câblage-complet)
4. [Mécanique : tête rotative et aimants](#4-mécanique--tête-rotative-et-aimants)
5. [Arborescence du dépôt](#5-arborescence-du-dépôt)
6. [Architecture du système principal (`agent/`)](#6-architecture-du-système-principal-agent)
7. [Protocoles entre les composants](#7-protocoles-entre-les-composants)
8. [Déroulé d'une conversation](#8-déroulé-dune-conversation)
9. [Audio](#9-audio)
10. [Vision : caméra, visages, suivi](#10-vision--caméra-visages-suivi)
11. [Moteur et calibrage](#11-moteur-et-calibrage)
12. [Yeux LED](#12-yeux-led)
13. [Page web et diagnostic](#13-page-web-et-diagnostic)
14. [Installation, lancement, fichiers locaux](#14-installation-lancement-fichiers-locaux)
15. [Non testé sur le vrai matériel / points de vigilance](#15-non-testé-sur-le-vrai-matériel--points-de-vigilance)
16. [Historique des problèmes et de leurs solutions](#16-historique-des-problèmes-et-de-leurs-solutions)
17. [Pistes et idées en suspens](#17-pistes-et-idées-en-suspens)
18. [Méthode de travail (tests sans matériel, git)](#18-méthode-de-travail-tests-sans-matériel-git)
19. [Préférences de l'utilisateur](#19-préférences-de-lutilisateur)

---

## 1. Le robot en bref

Un robot de bureau inspiré de C-3PO, piloté par un Raspberry Pi :

- **Tête rotative** (moteur pas à pas NEMA 17 + driver TMC2209), qui se **calibre seule** au
  démarrage grâce à 4 aimants fixes et 2 capteurs sur la partie mobile, et **suit les visages**.
- **Caméra** Raspberry Pi sur la tête, flux vidéo dans une page web, détection de visages.
- **Micro USB** + **haut-parleur** (ampli I2S MAX98357A).
- **Deux yeux** à 2 LED chacun (PWM), animés selon l'état (repos, musique, parole).
- **IA conversationnelle** via **LiveKit** (agent Python, modèles dans LiveKit Cloud) :
  il s'appelle C-3PO, droïde majordome poli, un peu guindé et anxieux, parle français, voix
  grave et métallique. On lui parle en appuyant sur un bouton ou en disant « C-3PO ».
- Il peut chercher sur le web, donner la météo, mettre de la musique (fichiers, radios, YouTube),
  régler son volume **uniquement sur demande**, et rouvrir le micro quand il pose une vraie question.
- Une **page web** (port 8090 / 8091 HTTPS) regroupe tout : vidéo, bouton parler, commandes de la
  tête, volumes, musique, sons, état des capteurs, diagnostic système et du dernier redémarrage.

## 2. Matériel et environnement

| Élément | Détail |
|---|---|
| Carte | Raspberry Pi, **64 bits (aarch64)**, modèle exact jamais précisé (Pi 4 ou 5) |
| Système | Raspberry Pi OS récent, **Python 3.13**, utilisateur `maker`, dépôt cloné dans `~/robot-pi` |
| Réseau | Souvent sur le **partage de connexion d'un iPhone** : IP du Pi `172.20.10.10`. Ce réseau a causé des échecs DNS (voir §16) |
| Moteur | NEMA 17 bipolaire 4 fils, 200 pas/tour, driver **TMC2209** en STEP/DIR, 1/8 de pas (MS1/MS2 non connectés) |
| Alim moteur | 12–24 V séparée sur VM du TMC2209 (masse commune avec le Pi) |
| Capteurs | 2 capteurs d'aimant (ILS ou Hall), entrée en pull-up, actifs à l'état bas |
| Ampli | **MAX98357A** en I2S, overlay `max98357a,no-sdmode`, GAIN non connecté (9 dB) |
| Micro | Adaptateur USB **« AB13X USB Audio »** (carte son USB avec jack, `lsusb` : `001f:0b21`) |
| Caméra | Module caméra Raspberry Pi sur nappe (version exacte non précisée ; `CAM_FOV_H = 62` = v2) |
| Yeux | 4 LED (2 par œil) avec résistances 220–330 Ω |
| Bouton | Bouton-poussoir optionnel GPIO25 → GND |
| Mécanique | Pièces imprimées en 3D (Fusion 360 + slicer type Orca/Creality) |

Le Pi tourne aussi d'autres projets de l'utilisateur ; ce dépôt ne concerne que ce robot.

## 3. Câblage complet

Broches physiques du connecteur 40 broches :

| Broche | Fonction | Branché à |
|---|---|---|
| 1 | 3,3 V | TMC2209 **VIO** |
| 2 | 5 V | MAX98357A **VIN** |
| 6 | GND | TMC2209 GND (côté logique) |
| 8 | GPIO14 (TX) | TMC2209 PDN_UART via **1 kΩ** (diagnostic UART, optionnel) |
| 9 | GND | capteur avant |
| 10 | GPIO15 (RX) | TMC2209 PDN_UART en direct (optionnel) |
| 11 | **GPIO17** | **capteur AVANT** (voit l'aimant seul) |
| 12 | GPIO18 | MAX98357A **BCLK** |
| 13 | **GPIO27** | TMC2209 **STEP** |
| 14 | GND | capteur arrière |
| 15 | **GPIO22** | **capteur ARRIÈRE** (voit les 3 aimants) |
| 16 | GPIO23 | TMC2209 **DIR** |
| 17 | 3,3 V | VCC des capteurs (seulement si capteurs Hall) |
| 18 | GPIO24 | TMC2209 **EN** (actif à l'état bas) |
| 22 | GPIO25 | bouton « parler » (autre patte au GND, ex. broche 20) |
| 29 / 31 | GPIO5 / GPIO6 | œil gauche, LED 1 / LED 2 |
| 30 | GND | GND œil gauche |
| 34 | GND | GND œil droit |
| 35 | GPIO19 | MAX98357A **LRC** |
| 36 / 37 | GPIO16 / GPIO26 | œil droit, LED 1 / LED 2 |
| 39 | GND | MAX98357A GND |
| 40 | GPIO21 | MAX98357A **DIN** |

Hors GPIO : TMC2209 `1A/1B` = bobine A, `2A/2B` = bobine B, `VM/GND` = alim 12–24 V (+ condo
100 µF) ; MAX98357A `+/−` = haut-parleur ; micro sur un port USB ; caméra sur le connecteur CAMERA
(CAM0/1 + nappe 22 broches sur Pi 5).

GPIO à éviter : 18–21 (I2S), 2–3 (I2C), 14–15 (UART). GPIO libres restants : 12, 13 (PWM matériel),
et 4 (l'overlay est en `no-sdmode`).

`/boot/firmware/config.txt` :

```
#dtparam=audio=on
dtoverlay=max98357a,no-sdmode
enable_uart=1
```

## 4. Mécanique : tête rotative et aimants

D'après le modèle 3D (capture du slicer) et les tests :

- **Aimants fixes** sur la base, sur un même cercle : **1 aimant à l'avant**, **3 aimants à
  l'arrière** à environ **−30°, 0° et +30°** (celui du milieu exactement à 180° de l'avant).
- **Capteurs sur la partie tournante**, à 180° l'un de l'autre. Tête centrée : le capteur AVANT
  (GPIO17) est sur l'aimant seul, le capteur ARRIÈRE (GPIO22) sur l'aimant arrière du milieu.
- Une **fente en arc d'~180°** centrée sur l'avant laisse passer les câbles : la rotation est
  physiquement limitée à **±90° autour de l'avant**. Butée logicielle : **±80°**
  (`LIMITE_DEG`). La tête ne peut donc jamais être « retournée » de 180°.
- Dans la plage accessible, le capteur AVANT ne peut voir **que** l'aimant avant : une traversée
  complète de cet aimant donne le centre sans ambiguïté.
- Largeur mesurée de l'aimant avant : ~50 pas (~11°). Écart mesuré entre centre avant et centre
  arrière du milieu : ~3,75 pas (< 1°), capteurs bien alignés.
- Les capteurs ont un retard de détection dans le sens du mouvement (~±6,75 pas) : on mesure donc
  dans les deux sens et on moyenne (voir §11).
- **Avant de lancer**, il faut tourner la tête à la main à peu près vers l'avant : au démarrage le
  code ne sait pas où il est dans la fente et un premier balayage peut aller en butée.

## 5. Arborescence du dépôt

```
robot-pi/
├── CLAUDE.md            # lu automatiquement par Claude Code : essentiel + pièges
├── README.md            # utilisation, câblage, scripts
├── docs/CONTEXTE_PROJET.md   # ce document
├── install.sh           # installation complète (apt, pip, modèles, voix, certificat, journal persistant)
├── agent/               # ⭐ SYSTÈME PRINCIPAL (robot IA LiveKit)
│   ├── agent.py         # agent LiveKit : IA C-3PO (STT/LLM/TTS cloud), outils, tours de parole
│   ├── client.py        # client sur le Pi : matériel + page web + mixeur audio + mot-clé + VAD
│   ├── musique.py       # recherche musique : fichiers locaux puis radios (radio-browser.info)
│   ├── lancer.sh        # lance agent.py (start) puis client.py
│   └── .env.example     # modèle des identifiants LiveKit (copié en .env.local)
├── moteur/
│   ├── moteur.py        # module : classe Moteur (calibrage, déplacements), classe Capteur
│   ├── centrage.py      # script : calibre puis maintient la tête au centre
│   ├── test_moteur.py   # test minimal : 1 tour dans chaque sens
│   └── test_driver.py   # diagnostic TMC2209 par UART (détection, erreurs, test des fils)
├── robot/robot.py       # ancien robot vocal 100 % local (Vosk + Piper), page port 8080
├── camera/camera.py     # flux caméra seul, page port 8000
├── talkie/talkie.py     # micro du PC → haut-parleur du Pi, HTTPS port 8443
├── audio/test_hp.py     # bips + enregistrement micro + relecture
├── audio/micro_hp.py    # micro du Pi → haut-parleur en direct (anti-Larsen)
└── yeux/yeux.py         # effet de rotation PWM seul
```

**Ne pas lancer en même temps** que `agent/` : `robot.py`, `yeux.py`, `camera.py`,
`centrage.py`, `micro_hp.py` (mêmes broches, même micro, même caméra, même ampli).
Le client tient la caméra, le moteur, les yeux, le micro et le haut-parleur.

Les scripts hors `agent/` sont des étapes intermédiaires conservées pour les tests matériels.

## 6. Architecture du système principal (`agent/`)

Deux processus Python tournent **sur le Pi**, reliés par une salle LiveKit Cloud :

```
            LiveKit Cloud (salle "robot-pi")
        ┌──────────────────────────────────────┐
        │  STT deepgram/nova-3 (fr)             │
        │  LLM openai/gpt-4.1-mini              │
        │  TTS cartesia/sonic-3 (voix Mathis)   │
        └───────▲───────────────────▲──────────┘
   audio micro  │  RPC / texte      │ voix de l'agent
        ┌───────┴──────┐     ┌──────┴────────┐
        │ client.py    │◄───►│  agent.py     │
        │ (participant │ RPC │ (worker,      │
        │  "robot-pi") │     │ agent "droide")│
        └──┬───────────┘     └───────────────┘
           │ GPIO, ALSA, caméra, page web :8090/:8091
```

### agent.py (worker LiveKit Agents 1.9.x)

- `AgentServer` + `@server.rtc_session(agent_name="droide")` : **dispatch explicite** (le client
  appelle l'agent dans la salle, voir §16 pourquoi).
- `AgentSession` avec `inference.STT("deepgram/nova-3", language="fr")`,
  `inference.LLM("openai/gpt-4.1-mini")`, `inference.TTS("cartesia/sonic-3", voice=TTS_VOIX, language="fr")`.
  `TTS_VOIX = 996ec149-…` (« Mathis », voix FR masculine, ID venant d'un catalogue tiers).
- `turn_handling=TurnHandlingOptions(turn_detection="manual")` : l'agent n'écoute que quand le
  client le demande (`session.input.set_audio_enabled`).
- **Krisp BVC** (`livekit-plugins-noise-cancellation`) sur l'entrée audio via
  `room_io.RoomOptions(audio_input=AudioInputOptions(noise_cancellation=BVC()))` : retire bruit,
  autres voix et la musique du robot.
- **Préréglages de voix** (17/12) : `agent/voix.py` (voix Cartesia + `speed` + chaîne sox). Choix enregistré dans `reglages.json` (`voix`), lu par l'agent au démarrage de session ; tuile « Voix » de la page → RPC client→agent `voix {id, tester, phrase}` (`tts.update_options(voice, extra_kwargs={speed})` + `droide.effet`; l'essai fait `session.say(..., add_to_chat_ctx=False)` puis revient à la voix choisie). Pas de clonage de la vraie voix de C-3PO (voix d'acteur réel) : on vise le style. Non vérifié sur le Pi (le paramètre `speed` via LiveKit Inference notamment).
- **Voix droïde** : `tts_node` surchargé, l'audio TTS passe **en flux** dans `sox`
  (`EFFET_DROIDE` : `pitch -300`, `echo 0.8 0.7 3 0.35`, `sinc 150-6000`, `contrast 50`,
  `gain -l 3`). Pas de `gain -n` (il bufferise tout le fichier).
- **Consignes** (`INSTRUCTIONS`) : tu es C-3PO, majordome poli/guindé/anxieux, français, phrases
  courtes sans markdown ; outils internet ; musique ; ne pose pas de question de relance ; après une
  action réussie confirme sans rien demander ; question seulement s'il manque une info indispensable
  (alors `attendre_reponse`) ; ne touche jamais au volume sans demande explicite.
- **Outils** (`@function_tool`) :
  - `recherche_web` (DuckDuckGo via `ddgs`, option actualités), `wikipedia` (API fr), `meteo`
    (Open-Meteo, 3 jours), `date_heure` (Europe/Paris) — sans clé API ;
  - `jouer_musique`, `jouer_youtube`, `arreter_musique`, `lister_musiques`, `volume` → RPC vers le client ;
  - `attendre_reponse` → RPC `ecouter_apres`, **renvoie `None`** (LiveKit ne relance alors pas le
    LLM : `reply_required = False`).
  - Les résultats d'actions réussies sont passés dans `CONFIRMER()` qui ajoute « Confirme en quelques
    mots, sans poser de question et sans appeler attendre_reponse » (très efficace contre les relances).
- **Vision** (17/12) : si la phrase contient un mot de `VOIR` (regarde, tu vois, c'est quoi ça, lis, couleur…), `on_user_turn_completed` demande une photo (RPC `photo` → flux d'octets topic `photo`) et l'ajoute en `ImageContent` au message. Bouton « 📷 Envoyer la photo » + question sur la page : flux `photo` avec `mode=page`, l'agent ajoute le message image au contexte puis `generate_reply()`. Les anciennes photos sont remplacées par « [photo] » dans l'historique. Non vérifié sur le Pi (images via LiveKit Inference / gpt-4.1-mini notamment).
- `SALUTATION = True` : `session.generate_reply(...)` annonce le réveil quand l'agent rejoint la salle.
- `conversation_item_added` → `send_text(json {role, texte}, topic="robot-chat")` vers le client.
- `end_turn` : `commit_user_turn(transcript_timeout=2.5, stt_flush_duration=1.0)` et log
  `⏱️ Transcription en X s : '…'`.

### client.py (participant `robot-pi`)

Une seule boucle asyncio, avec des threads pour la caméra/détection, Vosk et les yeux.

- **Connexion** : jeton signé localement (`api.AccessToken`, identité `robot-pi`, salle `robot-pi`),
  `rtc.Room(loop=...)` **créée dans la boucle** (voir §16), puis `surveiller_agent()` qui crée un
  dispatch (`CreateAgentDispatchRequest(agent_name="droide")`) si aucun agent n'est là (max 1 appel / 20 s).
- **Micro** : `sox -t alsa plughw:CARD=Audio,DEV=0` → `highpass 100` + `compand` (voix faible
  remontée, bruit pas remonté) + `gain -l 6` → trames de 10 ms (48 kHz mono) → `rtc.AudioSource`.
  Chaque trame alimente aussi : Silero VAD, Vosk (mot-clé), l'indicateur de niveau.
  Si la source est « PC », les trames viennent du navigateur (WebSocket) à la place, la cadence
  restant donnée par le micro du robot.
- **Sortie audio** : un **mixeur** (voix de l'agent + musique + effets) écrit des trames de 10 ms
  dans `aplay -D plughw:CARD=MAX98357A,DEV=0`, avec des tampons réduits (pipe 4 Ko via
  `F_SETPIPE_SZ`, `set_write_buffer_limits`) pour ~0,2 s de latence. L'ampli ne peut être ouvert que
  par **un seul** processus : toute lecture passe par ce mixeur.
- **Caméra** (picamera2), **détection de visages** (thread), **moteur** (thread via
  `asyncio.to_thread`), **yeux** (thread), **page web** (aiohttp), **diagnostic**.

## 7. Protocoles entre les composants

### RPC LiveKit

| Sens | Méthode | Payload | Effet |
|---|---|---|---|
| client → agent | `start_turn` | — | interrompt l'agent, efface le tour, active l'entrée audio |
| client → agent | `end_turn` | — | coupe l'entrée, `commit_user_turn` → réponse |
| client → agent | `cancel_turn` | — | coupe l'entrée, efface le tour (rien entendu) |
| agent → client | `jouer` | texte de recherche | fichier local / radio / YouTube (lien ou repli) → « Lecture lancée : … » |
| agent → client | `jouer_youtube` | « titre artiste » | `ytsearch1:` puis lecture, attend le titre (≤ 12 s) |
| agent → client | `stop_musique` | — | « Musique arrêtée. » |
| agent → client | `lister_musiques` | — | noms des fichiers du dossier `musique/` |
| agent → client | `volume` | JSON `{cible: general\|musique, action: monter\|baisser\|regler, valeur}` | règle, enregistre, renvoie les deux volumes |
| agent → client | `ecouter_apres` | — | ouvre le micro dès que l'agent repasse à `listening` |
| client → agent | `voix` | JSON `{id, tester, phrase}` | choisit ou essaie un préréglage de voix |
| client → agent | `personne` / `annonce` / `memoire` | prénom / JSON rappel / — | salutation, annonce d'un rappel, rechargement de la mémoire |
| agent → client | `geste` / `presents` / `rappel` | `non`\|`surpris` / — / JSON | geste de tête, prénoms visibles, gestion des rappels |
| agent → client | `photo` | — | le client envoie l'image caméra actuelle (flux d'octets topic `photo`, attribut `mode=demande`) |

`perform_rpc(..., response_timeout=15)` côté agent.

### Autres canaux

- Flux texte `topic="robot-chat"` (agent → client) : `{"role": "user"|"assistant", "texte": …}`.
  Le client l'affiche sur la page et y applique la **sécurité d'arrêt de la musique** (§9).
- Attribut LiveKit `lk.agent.state` de l'agent (`initializing`, `listening`, `thinking`,
  `speaking`) → état de la page, yeux, ouverture du micro de suite.

### Page web (client.py)

- HTTP : `GET /` (page), `GET /ws` (WebSocket), `GET /stream.mjpg` (vidéo MJPEG),
  `POST /son/{nom}` (import d'un son, multipart champ `fichier`), `DELETE /son/{nom}`
  (retour au son par défaut), `POST /son/{nom}/tester`. `client_max_size` = 10 Mo.
- Ports : **8090** (HTTP) et **8091** (HTTPS, certificat `talkie/cert.pem`, nécessaire pour le
  micro du navigateur).
- WebSocket, page → client : `ptt {on}`, `hp {on}`, `volume {valeur}`, `suivi {on}`,
  `motcle {on}`, `micro_source {source: robot|pc, rate}`, `moteur {action: gauche|droite|centre|angle|calibrer, valeur}`,
  `musique {action: jouer|stop|volume, recherche, valeur}`, `yeux {test}`, + trames **binaires**
  Int16 du micro PC.
- WebSocket, client → page : `etat`, `hp`, `volume`, `suivi`, `motcle`, `micro_source`, `micro`
  (niveau 0–100), `moteur`, `aimants`, `yeux`, `systeme`, `redemarrage`, `visages`, `musique`,
  `musique_msg`, `sons`, `chat`.
- États affichés : `absent`, `initializing`, `listening` (« Prêt »), `thinking`, `speaking`,
  `ecoute` (« Je t'écoute »), `transcription` (« Compris, je réfléchis… »).

## 8. Déroulé d'une conversation

Trois façons d'ouvrir un tour de parole, toutes via `Client.appuyer(on, auto)` :

1. **Bouton** (page ou GPIO25) : appui → RPC `start_turn` → **bip de début joué après l'accusé
   de réception** (attendre le bip pour parler) ; relâché → attente `FIN_DELAI` 0,4 s (fin du
   dernier mot ; un rappui pendant ce délai prolonge le même tour) → `end_turn` → bip de fin.
2. **Mot-clé « C-3PO »** (Vosk local, §9) → `demarrer_tour()` → fin détectée par **Silero VAD** :
   Silero signale la fin après `VAD_SILENCE` 0,5 s, puis attente `ATTENTE_FIN` 0,5 s
   (`ATTENTE_FIN_DEBUT` 1,2 s si moins de `PAROLE_MIN` 0,8 s de parole) ; une reprise de parole annule
   la fin. La fin du mot-clé lui-même (< 1 s après le bip, sans nouvelle voix) est ignorée.
   Pas de parole dans `ATTENTE_PAROLE` 6 s → `cancel_turn` + son « Rien entendu ». Max `DUREE_MAX` 25 s.
3. **Question de C-3PO** : l'agent appelle `attendre_reponse` → RPC `ecouter_apres` → le client
   retient l'heure ; quand `lk.agent.state` repasse à `listening` (demande < 60 s), il attend 0,3 s
   et ouvre un tour comme le mot-clé (sans le dire).

Pendant l'écoute, la musique est **coupée** (`DUCKING_ECOUTE = 0`) pour que STT et VAD n'entendent
pas les paroles des chansons ; pendant que C-3PO parle elle est à 20 % (`DUCKING`).
Le mot-clé est ignoré pendant que le robot parle (`IGNORER_SI_PARLE`).

Mesures en simulation (phrases `espeak-ng` + vrai Silero) : fin détectée 0,8 à 1,5 s après la
dernière syllabe ; une pause de 1 s après « euh, dis-moi » ne coupe pas.

## 9. Audio

- **Noms ALSA par carte, pas par numéro** : le numéro de carte du micro change (vu en 2 puis 3).
  Micro `plughw:CARD=Audio,DEV=0`, ampli `plughw:CARD=MAX98357A,DEV=0`.
- **Gain matériel du micro** mis à 100 % au démarrage via `amixer` (essaie `Mic`, `Capture`, `Mic Capture`).
- **Mot-clé** : Vosk (`robot/model` = vosk-model-small-fr-0.22) en mode grammaire avec
  `MOT_CLE_MOTS` (« c », « c'est », « trois », « p », « paix », « o », « au », « eau »…), puis
  `MOT_CLE_REGEX` exige « [cé] trois pé o » dans l'ordre (cé facultatif). Rééchantillonnage
  48 → 16 kHz par moyenne de 3, blocs de 0,1 s, anti-doublon 2 s. Testé sur des transcriptions
  plausibles, **pas encore sur la vraie voix** (§15).
- **Volumes** : général 0–150 % (`VOLUME_MAX`), musique 0–100 %, enregistrés dans
  `agent/reglages.json`. Interrupteur haut-parleur (silence total). Réglables à la voix via l'outil
  `volume` (uniquement sur demande explicite).
- **Musique** (`agent/musique.py` + client) : 1) fichiers de `musique/` (recherche par mots sans
  accents, « aléatoire »…), 2) radios **radio-browser.info** (par nom puis par tag/genre, 3 serveurs),
  3) **YouTube** via `yt-dlp -f bestaudio -o - | ffmpeg` (lien collé, `yt: titre` sur la page, outil
  `jouer_youtube`, ou repli si rien trouvé). Décodage `ffmpeg` → s16le 48 kHz mono, tampon ≤ 1 s.
  YouTube : l'utilisateur a été prévenu que c'est contraire aux CGU de YouTube et fragile (garder
  `yt-dlp` à jour : `pip install -U yt-dlp --break-system-packages`) et l'a choisi en connaissance de cause.
- **Sécurité arrêt musique** : si le texte utilisateur (flux `robot-chat`) contient un mot d'arrêt
  (`STOP_MUSIQUE` : arrête, stop, coupe, éteins, pause, chut…) et soit un mot musique
  (`MOTS_MUSIQUE`), soit ≤ 3 mots, le client coupe la musique lui-même, sans dépendre du LLM.
- **Sons personnalisables** (`SONS_NOMS`) : `demarrage` (≤ 15 s), `debut_ecoute`, `fin_ecoute`,
  `annulation` (≤ 3 s). Fichiers `sons/<nom>.<ext>`, importés depuis la page, vérifiés par `ffmpeg`,
  décodés en mémoire au démarrage ; sinon sons synthétiques. L'utilisateur utilise son propre
  `C3PO.mp3` comme son de démarrage (Claude n'a pas fourni d'extrait de C-3PO : contenu protégé).
- **Pas de clonage de la voix de C-3PO** : la voix est un style « droïde majordome » original
  (voix Cartesia + effets sox).

## 10. Vision : caméra, visages, suivi

- picamera2 : flux principal 640×480 à 15 i/s encodé en JPEG (encodeur picamera2) pour la page ;
  flux `lores` 320×240 YUV420 pour la détection (conversion `COLOR_YUV420p2BGR`).
- Image **retournée à 180°** : `Transform(hflip=1, vflip=1)` (`CAM_FLIP_H/V`), appliqué à la
  caméra, donc aussi à la détection.
- Détection : **YuNet** (`modeles/face_detection_yunet_2023mar.onnx`, téléchargé par `install.sh`
  depuis opencv_zoo, fichier LFS) via `cv2.FaceDetectorYN` ; repli **Haar** si le modèle manque ou est
  illisible (fichier vide = crash corrigé). 8 détections/s. Coordonnées normalisées 0–1 envoyées à la
  page, qui dessine les rectangles en surimpression (pas de ré-encodage vidéo).
- **Suivi** : plus grand visage ; écart horizontal × `CAM_FOV_H` (62°) × `SUIVI_SENS` (**−1**,
  inversé après test) × `SUIVI_GAIN` 0,7 ; zone morte 4° ; ignoré si moteur occupé ou non calibré ;
  retour au centre après 8 s sans visage. Hypothèse : **la caméra tourne avec la tête**.

## 11. Moteur et calibrage

`moteur/moteur.py`, classe `Moteur` (thread-safe via un verrou non bloquant) :

- 1/8 de pas → 1600 pas/tour. Rampes d'accélération (`DELAI_MAX` 2 ms → `DELAI_MIN` 0,6 ms sur 80 pas),
  recherche lente à 2 ms/pas. Démarrer directement vite fait décrocher le moteur (§16).
- `Capteur` : anti-rebond de 3 lectures, enregistre les intervalles (début, fin, complet) en
  coordonnées de pas, corrige le retard d'anti-rebond selon le sens.
- **Calibrage** (`calibrer()`) :
  1. `_recherche()` : allers-retours de plus en plus larges autour de la position de départ
     (±15, 30, 50, 70, 90°, lents), arrêt dès que le capteur AVANT a traversé **complètement** un
     aimant → son centre devient 0 ; puis va à −45°.
  2. `_centrage_precis()` : passage −45 → +45 puis +45 → −45, mesure du centre de l'aimant avant et de
     l'aimant arrière du milieu (si exactement 3 vus) dans chaque sens, **moyenne** (annule le retard des
     capteurs), puis va à 0.
- `aller_angle(angle)` : limité à ±80°, refuse si non calibré ou occupé.
- Le moteur reste alimenté (couple de maintien) ; `desactiver()` à la sortie.
- `SENS_PLUS` : à inverser si « droite » tourne à gauche (le suivi s'inverse alors aussi).
- Diagnostic : `moteur/test_driver.py` lit les registres du TMC2209 par UART (IOIN version 0x21,
  GSTAT, DRV_STATUS) et teste les fils EN/STEP/DIR en lisant leur état côté driver. VM doit être alimenté.

## 12. Yeux LED

Classe `Yeux` dans `client.py` (thread, 50 Hz, `PWMLED` logiciel à 400 Hz) :

| Mode | Quand | Effet |
|---|---|---|
| `parle` | l'agent est `speaking`, ou « Tester la rotation » | rotation : les 2 LED d'un œil en opposition sinusoïdale, gamma 2,2, yeux en miroir |
| `musique` | une musique joue | les 2 zones de chaque œil oscillent **en opposition** entre 50 et 100 %, période 1,2 s |
| `repos` | sinon | toutes les zones respirent **ensemble** entre 50 et 100 %, période 3 s |

Les yeux sont donc toujours allumés. Réglages `YEUX_LUM_BASSE/HAUTE`, `YEUX_PERIODE(_MUS)`.
Une vraie rotation demanderait plus de LED par œil (suggestion : anneaux WS2812, non faite).

## 13. Page web et diagnostic

Page unique servie par `client.py` (HTML/CSS/JS inline dans la constante `PAGE`) :

- **Vidéo** + rectangles de visages + interrupteur « Suivi des visages ».
- **Commande** : bouton « Maintenir pour parler », choix du micro **Robot / PC** (PC = micro du
  navigateur, HTTPS obligatoire, rééchantillonné vers 48 kHz, repasse sur Robot si la page se
  ferme), indicateur de niveau micro, interrupteur mot-clé « C-3PO », interrupteur haut-parleur,
  volume général, commande de la tête (◀ 15°, Centre, 15° ▶, curseur ±80°, Recalibrer).
- **Tuiles d'état** : Aimants (voyants en direct + angle de la dernière détection, lecture à 20 Hz),
  Musique (titre, recherche/lien/`yt:`, ▶ ■, volume musique), Sons (▶ tester, 📂 importer, ↺ défaut),
  Yeux (mode + bouton test), Moteur, Système (température, CPU, RAM, alimentation via
  `vcgencmd get_throttled`, uptime), **Dernier redémarrage**, Vision (i/s caméra, détecteur, visages).
- **Conversation** écrite.
- **Bluetooth / AirPlay** (17/12, `sansfil/`) : `installer.sh` installe bluez-alsa (service `bluealsa(d)` forcé en `-p a2dp-sink`, `bluealsa-aplay` désactivé), `bt-agent` (bluez-tools) avec `/etc/bluetooth/robot-pin.conf` (`* 2376`, service `robot-bt-agent`), shairport-sync (service système désactivé) et l'aide root `/usr/local/sbin/robot-bt` (activer : SSP coupé via `btmgmt` pour imposer le code PIN, nom « C-3PO », classe haut-parleur, visible/appairable ; desactiver ; confiance), autorisée par `/etc/sudoers.d/robot-pi-bt`. Côté client, `SourceExterne` lit un programme qui sort du 48 kHz mono s16 et l'injecte dans le canal musique (silence ignoré, fin après 3 s sans son) : AirPlay = `shairport-sync -o stdout | sox`, Bluetooth = `arecord -D bluealsa:DEV=MAC,PROFILE=a2dp` lancé quand `bluealsa-cli list-pcms` montre un `a2dpsnk/source`. Cases à cocher → `reglages.json` (`bluetooth`, `airplay`). Non vérifié sur le Pi (testé avec de faux programmes).
- **Tête vivante** (17/12, `Client.animer_tete`, interrupteur « Mouvements naturels » = `reglages.json` `vivant`) : petits mouvements ±4° (`aller_angle(..., doux=True)` = vitesse de homing) pendant `speaking`, coups d'œil au repos après 25 s sans visage, `se_tourner()` au mot-clé (correction complète vers le visage, sinon 2 coups d'œil ±30°). Gestes `non` / `surpris` : l'agent regarde le début du texte envoyé au TTS (`observer_debut`, regex `REFUS`/`SURPRISE`) et envoie la RPC `geste`.
- **Reconnaissance des visages** (17/12, classe `Reconnaissance`) : SFace (`modeles/face_recognition_sface_2021dec.onnx`, téléchargé par install.sh ou par le client), repères YuNet de l'image basse résolution ×2 sur le JPEG 640×480, cosinus ≥ `SEUIL_RECO` 0.40, ~1,5 fois/s, `agent/visages.json`. Enregistrement depuis la tuile « Visages connus » (6 images, un seul visage). Prénom affiché sur la boîte, RPC `personne` → l'agent salue (1 fois / 30 min), RPC `presents` interrogée par l'agent à chaque tour (« Devant ta caméra : … » ajouté au message).
- **Mémoire** (17/12) : `agent/memoire.json` (liste `{texte, date}`), outils `retenir` / `oublier`, injectée dans les consignes (`instructions_completes`, `update_instructions`) ; tuile « Mémoire » (ajout/suppression → RPC `memoire`).
- **Minuteurs, rappels, alarmes** (17/12) : outils agent `minuteur`, `rappel`, `alarme`, `lister_rappels`, `annuler_rappel` → RPC `rappel` ; stockés et déclenchés par le client (`agent/rappels.json`, survivent aux redémarrages, manqués < 1 h sonnent quand même). Déclenchement : son synthétique, yeux mode `alerte` (clignotement 20 s, arrêté par le bouton/mot-clé), bandeau sur la page, puis RPC `annonce` → l'agent l'annonce. Tuile avec compte à rebours.
- **Wi-Fi** (17/12) : service root `robot-wifi` (`wifi/wifi_secours.sh`, installé par `wifi/installer.sh`) : sans Wi-Fi ni câble 60 s après le boot, active le profil NetworkManager `robot-ap` (SSID « C-3PO », mdp `c3po-robot`, IP 10.42.0.1, `ipv4.method shared`) ; toutes les 5 min sans client (`iw station dump`) il réessaie les réseaux connus. La page (tuile Wi-Fi) scanne et se connecte via `sudo -n nmcli` (règle `/etc/sudoers.d/robot-pi-wifi`) ; en cas d'échec elle supprime le profil créé et relance le point d'accès. Réseaux « avec identifiant » (WPA2-Enterprise, 802.1X : e-mail + mot de passe, case à cocher ou détecté au scan) : profil `nmcli con add ... wifi-sec.key-mgmt wpa-eap` essayé en PEAP/MSCHAPv2, puis TTLS/PAP, puis TTLS/MSCHAPv2. `/tmp/robot-wifi-occupe` empêche le script d'intervenir pendant une connexion.
- **Accès IA** (17/12) : tuile pour tester (`LiveKitAPI.room.list_rooms`) et réécrire les 3 valeurs de `agent/.env.local` (chmod 600, secret jamais renvoyé à la page), puis redémarrage (code 42). Le client attend des identifiants valides (nouvel essai toutes les 15 s) au lieu de planter ; `lancer.sh` ne bloque plus si `.env.local` manque ou contient l'exemple.
- **Mettre à jour et redémarrer** (tuile Système, 17/12) : `git pull --ff-only` + `sync` + `py_compile` du nouveau code ; si OK, le client sort avec le code **42** et la boucle de `lancer.sh` relance agent + client (marche avec ou sans le service). Prévient si `install.sh` a changé. Version (commit) affichée dans la tuile.
- **Console** en direct (sous la conversation) : sortie du client (`sys.stdout/stderr` remplacés par `Copie`) et de l'agent (`lancer.sh` écrit `agent/agent.log` avec `tee`, lu en continu par `Journal.suivre_agent`). 1500 lignes gardées, message WS `log {lignes, init}`, filtres Tout/Client/Agent, recherche, pause.
- **Dernier redémarrage** (calculé une fois au lancement) : arrêt précédent « propre » / « brutal »
  d'après `journalctl -b -1` (marqueurs d'arrêt systemd), nombre d'alertes de sous-tension du noyau
  avant l'arrêt, 3 dernières erreurs, codes bruts (`/proc/device-tree/chosen/power/*`,
  `vcgencmd get_rsts`, `get_throttled`), et dernier « signe de vie » du client
  (`agent/vie.json`, écrit toutes les 20 s, `propre: true` à l'arrêt normal). `install.sh` active
  le journal persistant (`/var/log/journal`).
- Piste principale sur les redémarrages signalés par l'utilisateur : **alimentation** (moteur,
  ampli, caméra) — à confirmer avec la tuile.

## 14. Installation, lancement, fichiers locaux

```bash
git clone https://github.com/BenjaminIcart/robot-pi.git ~/robot-pi   # dépôt privé : token GitHub
cd ~/robot-pi && ./install.sh
nano agent/.env.local        # LIVEKIT_URL, LIVEKIT_API_KEY, LIVEKIT_API_SECRET (cloud.livekit.io)
./agent/lancer.sh            # agent.py start & + client.py
```

`install.sh` : paquets apt (gpiozero, lgpio, serial, picamera2, aiohttp, opencv + opencv-data,
ffmpeg, sox + formats, mpg123…), pip `--break-system-packages` (vosk, piper-tts,
livekit-agents~=1.9, livekit-api, livekit-plugins-noise-cancellation, livekit-plugins-silero,
python-dotenv, ddgs, yt-dlp à jour), modèle Vosk FR, voix Piper siwis + tom, modèle YuNet,
dossiers `musique/` et `sons/`, journal persistant, certificat HTTPS. Les téléchargements sont
réessayés et les fichiers incomplets détectés ; relancer le script suffit en cas d'échec réseau.

`lancer.sh` refuse de démarrer si `.env.local` manque ou contient les valeurs d'exemple.

Non versionnés (`.gitignore`) : `agent/.env.local` (secrets), `agent/reglages.json`,
`agent/vie.json`, `robot/model/`, `robot/*.onnx*`, `modeles/`, `musique/`, `sons/`,
`talkie/*.pem`, `*.wav`, `*.mp3`, `__pycache__/`.

Versions vérifiées pendant le développement : livekit-agents **1.9.2**, livekit (rtc) **1.2.1**,
livekit-api **2.0.1**.

## 15. Non testé sur le vrai matériel / points de vigilance

Tout a été testé en simulation (§18). Les retours de l'utilisateur confirment : moteur, calibrage,
capteurs, caméra, suivi (après inversion), haut-parleur, LiveKit, outils, mot-clé C-3PO
(« la détection de C3PO est bonne »). Restent **non confirmés** sur le Pi :

- Les derniers changements du 15/12 au soir : fin de tour rapide (timeout 2,5 s), Silero VAD,
  musique coupée pendant l'écoute, sécurité arrêt musique, modes des yeux, sons personnalisables,
  `attendre_reponse` et la réduction des questions.
- Recherche de radios et YouTube réels (bloqués dans l'environnement de Claude).
- Krisp sur le Pi (le paquet existe pour aarch64, les options sont acceptées).
- Effets `sox` de la voix à l'oreille (la réception d'un premier essai « droïde majordome » était
  « parfait »).
- Choix du micro PC dans un vrai navigateur.

Points de vigilance :

- Si un comportement de fin de phrase pose problème : regarder `⏱️ Transcription en X s` (agent) et
  `🔚 Fin de phrase` (client). Réglages `ATTENTE_FIN`, `VAD_SEUIL`.
- C-3PO peut encore poser trop de questions dans certains cas : ajouter l'exemple précis aux consignes.
- Charge CPU : agent + client + caméra + YuNet + Vosk + Silero sur le même Pi.

## 16. Historique des problèmes et de leurs solutions

Dans l'ordre chronologique (utile pour ne pas les réintroduire) :

1. **Brochage NEMA 17** : pas de code couleur universel ; identifier les bobines au multimètre.
2. **`GPIO18` occupé** (`lgpio.error: 'unexpected error'`) : réservé par l'I2S/l'audio → **STEP
   déplacé sur GPIO27**. GPIO18 sert ensuite au BCLK du MAX98357A.
3. **Moteur muet** après une modification : la recherche démarrait directement à pleine vitesse →
   décrochage. Solution : recherche lente + rampes. Puis un vrai souci de câblage, réglé en
   rebranchant (le test minimal ne faisait rien).
4. **Il fallait recentrer sur l'aimant à chaque passage**, puis **centrer ±45° autour de
   l'aimant**, puis **gérer 2 capteurs** et **les 3 aimants arrière**.
5. **Capteurs avant/arrière inversés** dans le code → le robot se centrait sur un aimant arrière.
   Solution : AVANT = GPIO17, ARRIÈRE = GPIO22.
6. **Fausse alerte d'écart de centrage** : due au retard des capteurs selon le sens → on compare les
   moyennes des deux sens.
7. **Recherche qui tournait sans fin** puis risque pour les câbles : recherche en allers-retours
   croissants limités à ±90° (la fente).
8. **Micro USB à volume très faible** : c'est une carte son avec prise jack (AB13X), le micro jack
   branché était peu adapté ; amplification logicielle, gain ALSA, puis compression `sox`.
9. **Numéro de carte ALSA qui change** (2 ↔ 3) → utilisation des noms `CARD=Audio` / `CARD=MAX98357A`.
10. **`scp` lancé sur le Pi au lieu du PC**, Bureau OneDrive : explications fournies.
11. **`mpg123` silencieux** : il fallait `-o alsa -a plughw:...`.
12. **Larsen** micro → haut-parleur : chaîne anti-Larsen (`micro_hp.py`), puis talkie depuis le PC.
13. **Voix `espeak-ng` incompréhensible** → **Piper** (voix siwis/tom), puis LiveKit/Cartesia.
14. **Téléchargement des voix Piper en échec** : DNS du partage de connexion iPhone ne résolvait
    pas `us.aws.cdn.hf.co` → `install.sh` réessaie et détecte les fichiers vides ; contournement
    via le PC + `scp`.
15. **`import piper` obsolète** → `from piper_tts import PiperVoice` avec repli.
16. **LiveKit 401 invalid token** : `.env.local` encore avec les valeurs d'exemple → contrôle dans `lancer.sh`.
17. **Le client ne voyait pas l'agent** (« Pas d'agent dans la salle », micro non publié) :
    `rtc.Room()` créée **avant** la boucle asyncio → plus aucun événement. Solution : créer la Room
    dans `lancer()` avec `loop=`.
18. **Agent non envoyé dans la salle** après relance rapide : le dispatch automatique n'a lieu qu'à
    la création de la salle (salle encore vivante) → **dispatch explicite** (`agent_name="droide"`)
    par le client, et rappel automatique si l'agent part.
19. **Suivi des visages du mauvais côté** → `SUIVI_SENS = -1`.
20. **Modèle YuNet vide/illisible faisait planter le client** → `try/except` + repli Haar + contrôle de taille.
21. **Mot-clé coupant trop tôt (version au volume)** : l'estimation du bruit de fond ne
    redescendait pas → percentile 20 sur 3 s, hystérésis.
22. **Fin de tour « hyper longue »** : avec le micro PC (AGC du navigateur) et le robot (compression),
    le bruit remontait après la phrase → jamais de silence → **Silero VAD** + attente adaptative.
23. **« On entend le bip de fin mais rien ne se passe »** : `commit_user_turn(transcript_timeout=10.0)`
    (copié d'un exemple) → jusqu'à 10 s d'attente → ramené à 2,5 s, état « Compris, je réfléchis… »
    sur la page, log du temps de transcription.
24. **Musique jamais détectée comme fin de phrase** (paroles des chansons prises pour de la voix) →
    musique coupée pendant l'écoute.
25. **Il refusait d'arrêter la musique** (« il a oublié qu'il y en avait ») → consigne + sécurité
    côté client sur le texte transcrit.
26. **Rappui rapide pendant `FIN_DELAI`** renvoyait `start_turn` et effaçait la phrase → drapeau
    `fin_en_attente`, le rappui prolonge le même tour.
28. **Deux agents dans la salle** (C-3PO répondait deux fois) : une demande d'agent (dispatch) restée d'un lancement précédent + une nouvelle → `appeler_agent` attend 25 s si une demande existe, remplace les demandes sans réponse, et retire les agents en double (`room.remove_participant`).
29. **Bluetooth « délai dépassé »** : `bluetoothctl` bloquait dans `robot-bt` → réglages faits avec `btmgmt` (délais courts).
27. **Trop de questions** (surtout après avoir lancé la musique) → consignes + `CONFIRMER()` sur les
    résultats d'actions.

## 17. Pistes et idées en suspens

- **Jamendo** (API gratuite, musique sous licence libre) : proposé, non fait (l'utilisateur a choisi YouTube).
- **Anneaux WS2812** pour de vraies rotations des yeux.
- **Ampli plus fort** : broche GAIN du MAX98357A au GND via 100 kΩ (15 dB) ; haut-parleur 4 Ω en boîte.
- **Alimentation** : vérifier `vcgencmd get_throttled` / la tuile « Dernier redémarrage » ; alim
  officielle (5 V 3 A Pi 4, 5 V 5 A Pi 5) ; moteur toujours sur alim séparée.
- Si la caméra n'est **pas** sur la tête : la logique de suivi doit devenir absolue.
- Ajuster `MOT_CLE_MOTS/REGEX` si Vosk entend « C-3PO » autrement chez l'utilisateur.
- ~~Service systemd~~ : fait le 17/12 (`service.sh` + `robot-pi.service.modele`, `Restart=always`, SIGTERM traité comme Ctrl+C dans `client.py`). Non vérifié sur le Pi.

## 18. Méthode de travail (tests sans matériel, git)

Claude n'a pas accès au Pi : tout est testé dans son conteneur avant de pousser.

- **GPIO simulés** : `from gpiozero.pins.mock import MockFactory, MockPWMPin` ;
  `Device.pin_factory = MockFactory(pin_class=MockPWMPin)` ; aimants simulés en pilotant
  `pin.drive_low()/drive_high()` selon une position réelle simulée (en remplaçant `Moteur._pas`),
  délais moteur mis à ~0.
- **Faux binaires** dans un dossier ajouté en tête du `PATH` : `aplay` (consomme au rythme réel de
  48 kHz et enregistre la sortie, pour mesurer les niveaux du mixeur), `sox` (silence au rythme réel =
  faux micro), `yt-dlp` (renvoie un MP3 local / un titre), `journalctl` (scénarios propre/brutal/absent).
- **Variables** `LIVEKIT_URL/API_KEY/API_SECRET` factices pour importer les modules.
- **LiveKit** : `room`, `local_participant`, `perform_rpc`, `AudioSource` remplacés par des
  `SimpleNamespace` / classes factices ; `aiohttp.test_utils.TestClient` pour la page et le WebSocket.
- **Voix réelles** pour Silero : phrases générées avec `espeak-ng -v fr` + bruit gaussien.
- **Vérification des API** : clonage *sparse* de `livekit/agents` et `livekit/python-sdks` pour lire
  les signatures exactes (ne pas deviner : l'API LiveKit évolue vite).
- Environnement réseau de Claude : radio-browser, YouTube, alphacephei (Vosk), le CDN LFS de
  GitHub sont bloqués → ces parties ne sont testées qu'avec des faux.
- **Git** : branche `main`, messages en français ; les commits de Claude se terminent par
  `Co-Authored-By: Claude …` et `Claude-Session: …`. Pousser depuis une session nécessite que
  l'application GitHub Claude ait accès au dépôt `robot-pi` (déjà fait par l'utilisateur).
- Après chaque changement, l'utilisateur fait `cd ~/robot-pi && git pull && ./agent/lancer.sh`
  (et `./install.sh` si de nouvelles dépendances).

## 19. Préférences de l'utilisateur

- Répondre **en français**, ton informel et direct ; il affine ses demandes au fil de l'eau.
- Réponses **concises et copiables** ; il demande souvent « le code complet ».
- Il colle les sorties de terminal (souvent en pièce jointe) : partir des logs pour diagnostiquer.
- Il est sur Windows (PowerShell) côté PC et se connecte au Pi en SSH.

# robot-pi

Robot sur Raspberry Pi : tête rotative (NEMA 17 + TMC2209) qui se centre grâce à des aimants, yeux LED, caméra, micro, haut-parleur et voix.

Contexte complet du projet (architecture, historique, points ouverts) : [`docs/CONTEXTE_PROJET.md`](docs/CONTEXTE_PROJET.md).

## Installation

```bash
git clone <url-du-depot> ~/robot-pi
cd ~/robot-pi
chmod +x install.sh
./install.sh
```

Le script installe les paquets, le modèle de reconnaissance vocale (Vosk FR), les voix Piper (siwis et tom) et le certificat HTTPS du talkie. Les gros fichiers ne sont pas dans le dépôt : ils sont téléchargés par `install.sh`. S'il affiche un échec (réseau), relance-le simplement.

### `/boot/firmware/config.txt`

```
#dtparam=audio=on
dtoverlay=max98357a,no-sdmode
enable_uart=1
```

Puis `sudo reboot`.

## Scripts

| Dossier | Script | Rôle |
|---|---|---|
| `agent/` | `lancer.sh` | Robot IA (LiveKit) : page web port 8090 avec caméra, appuyer pour parler (ou bouton GPIO25), interrupteur haut-parleur, commande de la tête ; calibrage auto sur les aimants au démarrage, détection et suivi des visages |
| `robot/` | `robot.py` | Interface web (port 8080) : écoute le micro du Pi, transcrit en texte, puis le dit avec une voix robot |
| `camera/` | `camera.py` | Détecte la caméra et diffuse le flux dans une page web (port 8000) |
| `moteur/` | `centrage.py` | Trouve l'avant grâce aux aimants, se centre et s'arrête (utilise `moteur.py`) |
| `moteur/` | `test_moteur.py` | Test minimal : un tour dans chaque sens |
| `moteur/` | `test_driver.py` | Diagnostic du TMC2209 par UART (détection, erreurs, test des fils) |
| `yeux/` | `yeux.py` | Effet de rotation fluide (PWM) sur les 2 yeux |
| `talkie/` | `talkie.py` | Micro du PC/téléphone vers le haut-parleur du Pi (HTTPS, port 8443) |
| `audio/` | `test_hp.py` | Bips + enregistrement micro + relecture |
| `audio/` | `micro_hp.py` | Micro du Pi vers le haut-parleur en direct, avec anti-Larsen |

Lancer un script : `python3 robot/robot.py` (l'adresse de la page web s'affiche dans le terminal).

### Robot IA (LiveKit)

1. Crée un compte gratuit sur [cloud.livekit.io](https://cloud.livekit.io), puis récupère l'URL, l'API key et l'API secret du projet (Settings → Keys).
2. Mets-les dans `agent/.env.local` (créé par `install.sh` à partir de `.env.example`).
3. Lance `./agent/lancer.sh` et ouvre l'adresse affichée (port 8090, ou **https port 8091** pour pouvoir choisir le micro du PC au lieu de celui du robot : pratique pour déboguer).
4. Maintiens le bouton (page web ou bouton physique entre la broche 22 et GND), parle, relâche : le droïde répond.
   Ou dis **« C-3PO »** (« cé trois pé o »), attends le bip, pose ta question : il détecte tout seul la fin de ta phrase au silence (réglages `MOT_CLE_*`, `SILENCE_FIN` dans `agent/client.py`). Le volume (général ou musique) se règle aussi à la voix, uniquement sur demande. Quand C-3PO pose une vraie question, il rouvre lui-même le micro après sa phrase (bip) : réponds sans redire son nom.

**Musique et sons** : dis « mets du jazz », « mets la radio FIP » ou « mets ma musique ». Le droïde joue tes fichiers du dossier `musique/` ou une radio internet ; la case Musique de la page fait pareil, et accepte aussi un lien YouTube ou `yt: titre`. Pour un morceau précis (« mets Get Lucky de Daft Punk »), le droïde cherche lui-même sur YouTube (via yt-dlp, à garder à jour). Les sons (démarrage, début et fin d'écoute, annulation) se remplacent depuis la case **Sons** de la page (enregistrés dans `sons/`). Les yeux respirent au repos, oscillent en opposition pendant la musique et tournent quand il parle.

**Dernier redémarrage** : la page indique si le Pi s'est arrêté proprement ou brutalement (coupure, plantage), les alertes de sous-tension et les dernières erreurs du démarrage précédent, et l'état du robot juste avant (température, alimentation). Nécessite le journal persistant (`install.sh` l'active).

Réglages en haut des fichiers : modèles et effet de voix dans `agent/agent.py`, gain micro et bouton dans `agent/client.py`. Ne pas lancer `robot.py` ou `yeux.py` en même temps (mêmes broches et même micro).

## Câblage

| Broche | Fonction | Branché à |
|---|---|---|
| 1 | 3,3 V | TMC2209 VIO |
| 2 | 5 V | MAX98357A VIN |
| 6 | GND | TMC2209 GND (côté logique) |
| 8 | GPIO14 (TX) | TMC2209 PDN_UART via 1 kΩ *(diagnostic, optionnel)* |
| 9 | GND | Capteur avant |
| 10 | GPIO15 (RX) | TMC2209 PDN_UART en direct *(diagnostic, optionnel)* |
| 11 | GPIO17 | Capteur avant (aimant seul) |
| 12 | GPIO18 | MAX98357A BCLK |
| 13 | GPIO27 | TMC2209 STEP |
| 14 | GND | Capteur arrière |
| 15 | GPIO22 | Capteur arrière (3 aimants) |
| 16 | GPIO23 | TMC2209 DIR |
| 17 | 3,3 V | VCC des capteurs *(si capteurs Hall)* |
| 18 | GPIO24 | TMC2209 EN |
| 22 | GPIO25 | Bouton « parler » (autre patte du bouton sur un GND, ex. broche 20) *(optionnel)* |
| 29 | GPIO5 | Œil gauche, LED 1 (+ 220–330 Ω) |
| 30 | GND | GND œil gauche |
| 31 | GPIO6 | Œil gauche, LED 2 (+ 220–330 Ω) |
| 34 | GND | GND œil droit |
| 35 | GPIO19 | MAX98357A LRC |
| 36 | GPIO16 | Œil droit, LED 1 (+ 220–330 Ω) |
| 37 | GPIO26 | Œil droit, LED 2 (+ 220–330 Ω) |
| 39 | GND | MAX98357A GND |
| 40 | GPIO21 | MAX98357A DIN |

### Hors GPIO

| Élément | Branchement |
|---|---|
| TMC2209 VM / GND | Alim 12–24 V (+ condo 100 µF), jamais sur le Pi |
| TMC2209 1A / 1B | Bobine A du moteur |
| TMC2209 2A / 2B | Bobine B du moteur |
| TMC2209 MS1, MS2, DIAG | Non connectés (1/8 de pas, adresse UART 0) |
| MAX98357A + / − | Haut-parleur |
| MAX98357A GAIN | Non connecté = 9 dB, au GND = 12 dB, au GND via 100 kΩ = 15 dB |
| Micro | Adaptateur USB AB13X |
| Caméra | Nappe sur le connecteur CAMERA (CAM0/1 sur Pi 5, nappe 22 broches) |

## Aimants

Fixes sur la base, capteurs sur la partie qui tourne (à 180° l'un de l'autre) :

- **Avant** : 1 aimant seul, vu par le capteur avant quand la tête est centrée.
- **Arrière** : 3 aimants à environ −30°, 0° et +30°, celui du milieu à 180° de l'aimant avant.
- La fente pour les câbles limite la rotation à environ ±90° autour de l'avant.

Avant de lancer `centrage.py`, tourne la tête à la main à peu près vers l'avant.

## Lancement automatique au démarrage

```bash
./service.sh installer      # le robot démarre à chaque allumage du Pi
./service.sh logs           # voir les messages en direct (aussi dans la Console de la page web)
./service.sh arreter        # l'arrêter (pour lancer ./agent/lancer.sh à la main)
./service.sh desinstaller   # ne plus le lancer au démarrage
```

Le service redémarre tout seul après 10 s s'il plante ou si le réseau n'est pas encore là.

## Wi-Fi de secours et accès IA

```bash
./wifi/installer.sh     # une seule fois (aussi lancé par install.sh)
```

- Si le Pi ne trouve aucun réseau au démarrage (après 1 min), il crée le Wi-Fi **« C-3PO »**
  (mot de passe `c3po-robot`, modifiable en haut de `wifi/wifi_secours.sh`). Connecte-toi dessus et ouvre
  **http://10.42.0.1:8090** : la tuile **Wi-Fi** liste les réseaux, choisis-en un et entre le mot de passe.
  Toutes les 5 min, si personne n'est connecté au point d'accès, il réessaie les réseaux connus.
- La tuile **Accès IA** permet de tester et remplacer l'URL, la clé et le secret LiveKit (`agent/.env.local`).
  Le robot démarre même sans identifiants valides : la page reste utilisable pour les corriger.

## Bluetooth et AirPlay

```bash
./sansfil/installer.sh && sudo reboot     # une seule fois
```

Puis coche **Bluetooth** et/ou **AirPlay** dans la tuile « Bluetooth et AirPlay » de la page (choix enregistré).

- **Bluetooth** : appareil « C-3PO », code **2376** (à changer dans `sansfil/installer.sh` et `PIN_BLUETOOTH` dans `agent/client.py`).
- **AirPlay** : « C-3PO » apparaît dans le menu AirPlay de l'iPhone quand il est sur le même Wi-Fi.
- Le son passe par le mixeur du robot (volume musique, baisse quand C-3PO écoute ou parle) ;
  « C-3PO, arrête la musique » coupe le son du téléphone jusqu'à sa prochaine pause.

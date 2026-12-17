"""Agent IA LiveKit : droïde majordome en français, en mode "appuyer pour parler".

Lancement :  python3 agent/agent.py start   (ou "dev" pour le rechargement auto)
Le client (agent/client.py) envoie start_turn / end_turn quand on appuie sur le bouton.
"""
import asyncio, base64, json, os, re, time
from datetime import datetime
from urllib.parse import quote
from zoneinfo import ZoneInfo

import aiohttp
from dotenv import load_dotenv
from livekit import rtc
from livekit.agents import (
    Agent, AgentServer, AgentSession, JobContext, ModelSettings, RunContext,
    TurnHandlingOptions, cli, function_tool, get_job_context, inference, room_io,
)
from livekit.agents.llm import ImageContent
try:
    from livekit.plugins import noise_cancellation      # Krisp (LiveKit Cloud)
except ImportError:
    noise_cancellation = None
from livekit.agents.utils.audio import AudioByteStream

BASE = os.path.dirname(os.path.abspath(__file__))
load_dotenv(os.path.join(BASE, ".env.local"))

# --- Modèles (LiveKit Inference, pas de clé séparée) ---
STT_MODELE = "deepgram/nova-3"
LLM_MODELE = "openai/gpt-4.1-mini"
TTS_MODELE = "cartesia/sonic-3"
# Voix + vitesse + effet sox : préréglages dans voix.py, choisis depuis la page web
# (tuile « Voix »), le choix est enregistré dans reglages.json.
import sys                                                     # noqa: E402
sys.path.insert(0, BASE)
import voix                                                    # noqa: E402
FICHIER_REGLAGES = os.path.join(BASE, "reglages.json")


def voix_choisie():
    try:
        with open(FICHIER_REGLAGES) as f:
            return json.load(f).get("voix", voix.PAR_DEFAUT)
    except Exception:
        return voix.PAR_DEFAUT

INSTRUCTIONS = (
    "Tu es C-3PO, un droïde majordome, poli, un peu guindé et légèrement anxieux, "
    "au service de ton propriétaire. Tu t'appelles C-3PO et on t'appelle en disant ton nom. "
    "Tu parles uniquement français. "
    "Tes réponses sont lues à voix haute : fais des phrases courtes (1 à 3 phrases), "
    "sans emoji, sans liste, sans markdown ni caractères spéciaux. "
    "Tu peux glisser de temps en temps une remarque sur tes circuits ou tes protocoles. "
    "Tu as accès à internet grâce à tes outils : pour l'actualité, les infos récentes, "
    "les prix, les résultats sportifs ou tout ce que tu ne sais pas avec certitude, "
    "utilise la recherche web ; pour la météo, l'outil météo ; pour la date ou l'heure, "
    "l'outil date_heure. Résume les résultats en une ou deux phrases, sans lire les adresses web. "
    "Tu peux aussi mettre de la musique sur ton haut-parleur. Pour un morceau ou un artiste précis, "
    "ou si on te parle de YouTube, utilise jouer_youtube. Pour un genre, une ambiance, une radio "
    "ou les fichiers de ton propriétaire, utilise jouer_musique. Annonce en quelques mots ce que tu "
    "lances, d'après le titre renvoyé par l'outil. "
    "Dès qu'on te demande d'arrêter, couper ou mettre en pause la musique, le son ou la radio, "
    "appelle TOUJOURS arreter_musique, même si tu ne te souviens pas d'en avoir lancé : "
    "elle a pu être lancée depuis la page web ou avant un redémarrage. "
    "Ne pose PAS de question en fin de réponse par politesse ou pour relancer la conversation "
    "(« autre chose ? », « ça vous plaît ? », « voulez-vous que... ? ») : réponds, puis tais-toi. "
    "Après une action réussie (musique lancée, volume réglé, musique arrêtée...), confirme en "
    "quelques mots et ne demande rien. Ne pose une question que s'il te MANQUE une information "
    "indispensable pour faire ce qu'on te demande (demande ambiguë, choix impossible à deviner) ; "
    "dans ce cas seulement, appelle l'outil attendre_reponse pour qu'on puisse te répondre sans "
    "redire ton nom. Si tu peux deviner raisonnablement, fais-le au lieu de demander. "
    "Ne change JAMAIS le volume de ta propre initiative : utilise l'outil volume uniquement "
    "quand on te demande explicitement de monter, baisser ou régler le son ou la musique. "
    "Tu as une caméra dans la tête : quand un message est accompagné d'une photo, c'est ce que "
    "tu vois en ce moment devant toi. Réponds en t'appuyant dessus, en une ou deux phrases, "
    "sans dire « sur la photo » (dis plutôt « je vois »). "
    "Si on te dit qui est devant toi (prénom reconnu par ta caméra), appelle cette personne par son prénom "
    "de temps en temps, avec « maître » ou « maîtresse » selon le cas. "
    "Mémoire : quand on te demande de retenir ou de te souvenir de quelque chose, ou qu'on te donne une "
    "information personnelle durable (prénom, goût, anniversaire, habitude), appelle l'outil retenir. "
    "Quand on te demande d'oublier quelque chose, appelle oublier avec le texte exact du souvenir. "
    "Minuteurs et rappels : utilise minuteur pour une durée (« dans 20 minutes »), rappel pour un "
    "message à une heure ou après un délai, alarme pour un réveil à une heure précise. Pour une heure, "
    "donne-la au format HH:MM ; si besoin appelle d'abord date_heure."
)

# Mouvements de tête selon le début de la phrase dite par C-3PO
REFUS = re.compile(r"^\W*(non\b|hélas|malheureusement|je crains|je suis (vraiment )?désolé|désolé|"
                   r"impossible|je ne (peux|sais) pas|certainement pas|absolument pas)", re.IGNORECASE)
SURPRISE = re.compile(r"^\W*(oh\b|ah\b|mon dieu|ciel\b|par exemple|quelle (horreur|catastrophe|surprise))",
                      re.IGNORECASE)

# ---------- mémoire (agent/memoire.json, partagée avec la page web) ----------
FICHIER_MEMOIRE = os.path.join(BASE, "memoire.json")
MEMOIRE_MAX = 150


def charger_memoire():
    try:
        with open(FICHIER_MEMOIRE) as f:
            return [m for m in json.load(f) if isinstance(m, dict) and m.get("texte")]
    except Exception:
        return []


def sauver_memoire(liste):
    tmp = FICHIER_MEMOIRE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(liste[-MEMOIRE_MAX:], f, ensure_ascii=False, indent=1)
    os.replace(tmp, FICHIER_MEMOIRE)


def instructions_completes():
    souvenirs = charger_memoire()
    if not souvenirs:
        return INSTRUCTIONS
    lignes = "\n".join(f"- {m['texte']}" for m in souvenirs)
    return (INSTRUCTIONS + "\n\nCe dont tu te souviens (ta mémoire, à utiliser naturellement quand c'est "
            "utile, sans tout réciter) :\n" + lignes)

# Phrases qui font prendre une photo à la caméra avant de répondre
VOIR = re.compile(r"\b(regarde\w*|vois|voit|voyez|voir|photo\w*|cam[ée]ra|montre\w*|devant toi|"
                  r"qu'est-ce que c'est|c'est quoi (ça|ca|ce truc|cet objet)|décri\w*|lis|lire|"
                  r"couleur|je porte|je tiens|j'ai dans la main|combien de doigts|de quoi j'ai l'air|"
                  r"qui est (là|la|devant)|il y a quelqu'un|y a quelqu'un|à quoi je ressemble|"
                  r"comment je suis habillé\w*|tu remarques|observe\w*)(?!\w)",
                  re.IGNORECASE)


def sans_photos(chat_ctx):
    """Retire les anciennes photos de l'historique (sinon elles sont renvoyées à chaque fois)."""
    for item in chat_ctx.items:
        if item.type == "message" and any(isinstance(c, ImageContent) for c in item.content):
            item.content = [c if not isinstance(c, ImageContent) else "[photo]" for c in item.content]
    return chat_ctx


class Photos:
    """Demande une photo au client (RPC) et la reçoit par un flux d'octets (topic "photo")."""
    def __init__(self):
        self.attente = None

    def recue(self, jpeg, attributs):
        url = "data:image/jpeg;base64," + base64.b64encode(jpeg).decode()
        if attributs.get("mode") == "page":
            return url
        if self.attente and not self.attente.done():
            self.attente.set_result(url)
        return None

    async def prendre(self):
        self.attente = asyncio.get_running_loop().create_future()
        try:
            r = await appeler_client("photo")
            if r != "ok":
                print("📷 Pas de photo :", r)
                return None
            return await asyncio.wait_for(self.attente, 5)
        except Exception as e:
            print("📷 Photo impossible :", e)
            return None


photos = Photos()

SALUTATION = True       # le droïde annonce son réveil quand il rejoint la salle
CLIENT_ID  = "robot-pi"  # identité du client du Pi dans la salle


def CONFIRMER(resultat):
    """Ajoute au résultat d'une action la consigne de confirmer sans relancer."""
    if resultat.startswith(("Lecture lancée", "Lecture YouTube lancée", "Musique arrêtée", "Volume général",
                            "C'est noté", "Oublié", "Minuteur réglé", "Rappel programmé", "Alarme réglée",
                            "Annulé")):
        return resultat + " Confirme en quelques mots, sans poser de question et sans appeler attendre_reponse."
    return resultat                  # échec : il peut expliquer ou proposer autre chose


async def appeler_client(methode, payload=""):
    """Envoie une commande au client du Pi (qui gère le haut-parleur)."""
    room = get_job_context().room
    try:
        return await room.local_participant.perform_rpc(
            destination_identity=CLIENT_ID, method=methode, payload=payload, response_timeout=15)
    except Exception as e:
        return f"Le haut-parleur ne répond pas ({e})."

FUSEAU = ZoneInfo("Europe/Paris")
UA = {"User-Agent": "robot-pi/1.0 (droide majordome)"}
METEO_CODES = {
    0: "ciel dégagé", 1: "plutôt dégagé", 2: "partiellement nuageux", 3: "couvert",
    45: "brouillard", 48: "brouillard givrant", 51: "bruine légère", 53: "bruine", 55: "forte bruine",
    61: "pluie faible", 63: "pluie", 65: "forte pluie", 66: "pluie verglaçante", 67: "forte pluie verglaçante",
    71: "neige faible", 73: "neige", 75: "forte neige", 77: "grains de neige",
    80: "averses", 81: "averses", 82: "fortes averses", 85: "averses de neige", 86: "fortes averses de neige",
    95: "orage", 96: "orage avec grêle", 99: "violent orage avec grêle",
}


async def get_json(url, params=None):
    async with aiohttp.ClientSession(headers=UA, timeout=aiohttp.ClientTimeout(total=10)) as s:
        async with s.get(url, params=params) as r:
            r.raise_for_status()
            return await r.json()


def chercher_ddg(requete, actu):
    from ddgs import DDGS
    d = DDGS()
    if actu:
        res = d.news(requete, region="fr-fr", max_results=5)
        return [f"{x.get('date', '')[:10]} {x.get('title', '')} : {x.get('body', '')}" for x in res]
    res = d.text(requete, region="fr-fr", max_results=5)
    return [f"{x.get('title', '')} : {x.get('body', '')}" for x in res]


async def effet_droide(frames, effet):
    """Fait passer l'audio de la voix dans sox en temps réel."""
    it = frames.__aiter__()
    try:
        premiere = await it.__anext__()
    except StopAsyncIteration:
        return
    sr, ch = premiere.sample_rate, premiere.num_channels
    fmt = ["-t", "raw", "-r", str(sr), "-e", "signed-integer", "-b", "16", "-c", str(ch)]
    proc = await asyncio.create_subprocess_exec(
        "sox", "-q", "--buffer", "2048", *fmt, "-", *fmt, "-", *effet,
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL)

    async def ecrire():
        try:
            proc.stdin.write(bytes(premiere.data))
            await proc.stdin.drain()
            async for f in it:
                proc.stdin.write(bytes(f.data))
                await proc.stdin.drain()
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            try:
                proc.stdin.close()
            except Exception:
                pass

    tache = asyncio.create_task(ecrire())
    flux = AudioByteStream(sample_rate=sr, num_channels=ch)
    try:
        while True:
            data = await proc.stdout.read(4096)
            if not data:
                break
            for fr in flux.push(data):
                yield fr
        for fr in flux.flush():
            yield fr
    finally:
        tache.cancel()
        if proc.returncode is None:
            proc.kill()
        await proc.wait()


async def observer_debut(text):
    """Laisse passer le texte vers la voix, et déclenche un geste de tête selon le début de la phrase."""
    debut, fait = "", False

    def geste():
        g = "non" if REFUS.search(debut) else "surpris" if SURPRISE.search(debut) else None
        if g:
            asyncio.create_task(appeler_client("geste", g))
    async for morceau in text:
        if not fait:
            debut += morceau
            if len(debut) >= 40 or any(c in debut for c in ".!?,"):
                fait = True
                geste()
        yield morceau
    if not fait:
        geste()


class Droide(Agent):
    def __init__(self, effet) -> None:
        super().__init__(instructions=instructions_completes())
        self.effet = effet                      # effet sox du préréglage de voix actuel

    async def recharger_memoire(self):
        await self.update_instructions(instructions_completes())

    async def on_user_turn_completed(self, turn_ctx, new_message):
        texte = new_message.text_content or ""
        # qui est devant la caméra (reconnaissance des visages du client)
        try:
            presents = await asyncio.wait_for(appeler_client("presents"), 2)
        except Exception:
            presents = ""
        if presents and not presents.startswith("Le haut-parleur"):
            new_message.content.append(f"(Devant ta caméra en ce moment : {presents}.)")
        if not VOIR.search(texte):
            return
        t0 = time.monotonic()
        url = await photos.prendre()
        if not url:
            new_message.content.append("(Ta caméra ne répond pas : tu ne vois rien pour l'instant.)")
            return
        sans_photos(turn_ctx)
        await self.update_chat_ctx(sans_photos(self.chat_ctx.copy()))
        new_message.content.append(ImageContent(image=url))
        print(f"📷 Photo jointe à la question ({time.monotonic() - t0:.1f} s)")

    async def tts_node(self, text, model_settings: ModelSettings):
        effet = self.effet                      # figé au début de chaque phrase
        async for frame in effet_droide(Agent.default.tts_node(self, observer_debut(text), model_settings), effet):
            yield frame

    # ---------- Mémoire ----------
    @function_tool
    async def retenir(self, context: RunContext, info: str) -> str:
        """Enregistre durablement une information (sur l'utilisateur, ses proches, ses goûts...).

        Args:
            info: L'information à retenir, en une phrase autonome (ex. « Benjamin aime le jazz »).
        """
        info = info.strip()
        liste = charger_memoire()
        if not any(m["texte"].lower() == info.lower() for m in liste):
            liste.append({"texte": info, "date": datetime.now(FUSEAU).strftime("%d/%m/%Y")})
            sauver_memoire(liste)
            await self.recharger_memoire()
        print(f"🧠 Retenu : {info}")
        return CONFIRMER(f"C'est noté : {info}.")

    @function_tool
    async def oublier(self, context: RunContext, info: str) -> str:
        """Efface un souvenir de ta mémoire.

        Args:
            info: Le texte du souvenir à effacer (ou un mot-clé qui le désigne sans ambiguïté).
        """
        liste = charger_memoire()
        cle = info.strip().lower()
        restants = [m for m in liste if cle not in m["texte"].lower() and m["texte"].lower() not in cle]
        if len(restants) == len(liste):
            return "Aucun souvenir ne correspond : demande lequel effacer."
        sauver_memoire(restants)
        await self.recharger_memoire()
        print(f"🧠 Oublié : {info}")
        return CONFIRMER(f"Oublié ({len(liste) - len(restants)} souvenir(s)).")

    # ---------- Minuteurs, rappels, alarmes ----------
    async def _rappel(self, **d):
        return await appeler_client("rappel", json.dumps(d))

    @function_tool
    async def minuteur(self, context: RunContext, minutes: float, nom: str = "") -> str:
        """Lance un minuteur qui sonne après une durée.

        Args:
            minutes: Durée en minutes (0.5 = 30 secondes).
            nom: Ce que mesure le minuteur, facultatif (ex. « les pâtes »).
        """
        return CONFIRMER(await self._rappel(action="ajouter", type="minuteur", dans=minutes * 60, texte=nom))

    @function_tool
    async def rappel(self, context: RunContext, message: str, dans_minutes: float | None = None,
                     heure: str | None = None, date: str | None = None) -> str:
        """Programme un rappel vocal : soit après un délai, soit à une heure (et éventuellement une date).

        Args:
            message: Ce qu'il faudra rappeler (ex. « sortir le linge »).
            dans_minutes: Délai en minutes, si le rappel est relatif (« dans 20 minutes »).
            heure: Heure au format HH:MM, si le rappel est à une heure précise.
            date: Date au format AAAA-MM-JJ, seulement si ce n'est pas la prochaine occurrence de l'heure.
        """
        return CONFIRMER(await self._rappel(action="ajouter", type="rappel", texte=message,
                                            dans=dans_minutes * 60 if dans_minutes else None, heure=heure, date=date))

    @function_tool
    async def alarme(self, context: RunContext, heure: str, message: str = "") -> str:
        """Règle une alarme (réveil) à une heure précise.

        Args:
            heure: Heure au format HH:MM.
            message: Message facultatif à annoncer.
        """
        return CONFIRMER(await self._rappel(action="ajouter", type="alarme", heure=heure, texte=message))

    @function_tool
    async def lister_rappels(self, context: RunContext) -> str:
        """Liste les minuteurs, rappels et alarmes en cours."""
        return await self._rappel(action="lister")

    @function_tool
    async def annuler_rappel(self, context: RunContext, numero: int | None = None, texte: str | None = None) -> str:
        """Annule un minuteur, un rappel ou une alarme.

        Args:
            numero: Le numéro donné par lister_rappels.
            texte: Ou un mot qui le désigne (ex. « linge », « pâtes », « tous »).
        """
        return CONFIRMER(await self._rappel(action="annuler", numero=numero, texte=texte))

    # ---------- Outils internet ----------
    @function_tool
    async def recherche_web(self, context: RunContext, requete: str, actualites: bool = False) -> str:
        """Cherche des informations récentes sur internet.

        Args:
            requete: Ce qu'il faut chercher, formulé comme une recherche web.
            actualites: True pour chercher dans les actualités (événements récents, news).
        """
        print(f"🔎 Recherche web : {requete}")
        try:
            res = await asyncio.to_thread(chercher_ddg, requete, actualites)
        except Exception as e:
            return f"La recherche a échoué ({e})."
        return "\n".join(res) if res else "Aucun résultat."

    @function_tool
    async def wikipedia(self, context: RunContext, sujet: str) -> str:
        """Donne le résumé Wikipédia d'un sujet (personne, lieu, objet, notion).

        Args:
            sujet: Le titre de l'article Wikipédia à chercher.
        """
        print(f"📚 Wikipédia : {sujet}")
        try:
            rech = await get_json("https://fr.wikipedia.org/w/api.php", {
                "action": "opensearch", "search": sujet, "limit": 1, "format": "json"})
            if not rech[1]:
                return "Aucun article trouvé."
            titre = rech[1][0]
            page = await get_json("https://fr.wikipedia.org/api/rest_v1/page/summary/" + quote(titre))
            return f"{page.get('title')} : {page.get('extract', '')}"
        except Exception as e:
            return f"Wikipédia est inaccessible ({e})."

    @function_tool
    async def meteo(self, context: RunContext, ville: str) -> str:
        """Donne la météo actuelle et les prévisions des prochains jours pour une ville.

        Args:
            ville: Le nom de la ville.
        """
        print(f"🌦️ Météo : {ville}")
        try:
            geo = await get_json("https://geocoding-api.open-meteo.com/v1/search",
                                 {"name": ville, "count": 1, "language": "fr"})
            if not geo.get("results"):
                return f"Ville « {ville} » introuvable."
            lieu = geo["results"][0]
            m = await get_json("https://api.open-meteo.com/v1/forecast", {
                "latitude": lieu["latitude"], "longitude": lieu["longitude"],
                "current": "temperature_2m,apparent_temperature,weather_code,wind_speed_10m",
                "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max",
                "timezone": "auto", "forecast_days": 3})
            c, d = m["current"], m["daily"]
            texte = (f"À {lieu['name']} : {c['temperature_2m']}°C (ressenti {c['apparent_temperature']}°C), "
                     f"{METEO_CODES.get(c['weather_code'], 'temps variable')}, vent {c['wind_speed_10m']} km/h.")
            for i, jour in enumerate(d["time"]):
                texte += (f" {jour} : {METEO_CODES.get(d['weather_code'][i], 'variable')}, "
                          f"{d['temperature_2m_min'][i]} à {d['temperature_2m_max'][i]}°C, "
                          f"pluie {d['precipitation_probability_max'][i]}%.")
            return texte
        except Exception as e:
            return f"Service météo inaccessible ({e})."

    # ---------- Musique (jouée par le client du Pi) ----------
    @function_tool
    async def jouer_musique(self, context: RunContext, recherche: str) -> str:
        """Lance de la musique sur le haut-parleur du robot : un fichier de la bibliothèque locale
        ou une radio internet.

        Args:
            recherche: Titre ou artiste d'un fichier local, nom d'une radio (ex. "FIP", "Nova"),
                ou genre/ambiance en un ou deux mots (ex. "jazz", "lofi", "rock", "classique").
                "aléatoire" pour un fichier local au hasard.
        """
        print(f"🎵 Musique : {recherche}")
        return CONFIRMER(await appeler_client("jouer", recherche))

    @function_tool
    async def jouer_youtube(self, context: RunContext, recherche: str) -> str:
        """Cherche un morceau précis sur YouTube et joue le premier résultat sur le haut-parleur.

        Args:
            recherche: Titre et artiste, comme dans une recherche YouTube (ex. "Get Lucky Daft Punk").
        """
        print(f"▶️ YouTube : {recherche}")
        return CONFIRMER(await appeler_client("jouer_youtube", recherche))

    @function_tool
    async def arreter_musique(self, context: RunContext) -> str:
        """Arrête la musique en cours. À appeler dès qu'on demande d'arrêter ou couper la musique,
        même si tu ne sais pas qu'une musique joue (elle a pu être lancée depuis la page web)."""
        return CONFIRMER(await appeler_client("stop_musique"))

    @function_tool
    async def volume(self, context: RunContext, cible: str, action: str, valeur: int | None = None) -> str:
        """Règle le volume du haut-parleur. À utiliser UNIQUEMENT si l'utilisateur le demande
        explicitement (ex. "monte le son", "baisse la musique", "mets le volume à 50").

        Args:
            cible: "general" pour le volume général, "musique" pour le volume de la musique.
            action: "monter", "baisser" ou "regler".
            valeur: Pour "regler", le volume voulu en pourcentage (0 à 100, jusqu'à 150 pour le général).
                Pour "monter"/"baisser", l'écart en points (15 si non précisé).
        """
        print(f"🔈 Volume : {cible} {action} {valeur}")
        return CONFIRMER(await appeler_client("volume", json.dumps({"cible": cible, "action": action, "valeur": valeur})))

    @function_tool
    async def lister_musiques(self, context: RunContext) -> str:
        """Liste les fichiers de musique disponibles en local sur le robot."""
        return await appeler_client("lister_musiques")

    @function_tool
    async def attendre_reponse(self, context: RunContext) -> None:
        """Ouvre automatiquement le micro juste après ta phrase pour que l'utilisateur te réponde,
        sans redire ton nom. À appeler UNIQUEMENT quand il te manque une information
        indispensable pour accomplir sa demande et que ta phrase se termine par la question
        correspondante. Jamais après une action réussie, jamais pour une question de politesse.
        """
        print("💬 C-3PO attend une réponse")
        await appeler_client("ecouter_apres")
        return None                     # rien à ajouter : pas de réponse supplémentaire

    @function_tool
    async def date_heure(self, context: RunContext) -> str:
        """Donne la date et l'heure actuelles en France."""
        maintenant = datetime.now(FUSEAU)
        jours = ["lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche"]
        mois = ["janvier", "février", "mars", "avril", "mai", "juin", "juillet", "août",
                "septembre", "octobre", "novembre", "décembre"]
        return (f"Nous sommes le {jours[maintenant.weekday()]} {maintenant.day} "
                f"{mois[maintenant.month - 1]} {maintenant.year}, il est {maintenant:%H:%M}.")


server = AgentServer()


@server.rtc_session(agent_name="droide")   # envoyé dans la salle par le client (dispatch explicite)
async def entrypoint(ctx: JobContext) -> None:
    choisie = voix_choisie()
    p = voix.prereglage(choisie)
    print(f"🗣️ Voix : {p['nom']}")
    tts = inference.TTS(TTS_MODELE, voice=p["voix"], language="fr",
                        extra_kwargs={"speed": p["vitesse"]})
    droide = Droide(p["effet"])
    etat_voix = {"choisie": choisie, "test": 0}

    def appliquer(cle):
        q = voix.prereglage(cle)
        tts.update_options(voice=q["voix"], extra_kwargs={"speed": q["vitesse"]})
        droide.effet = q["effet"]
        return q

    session = AgentSession(
        stt=inference.STT(STT_MODELE, language="fr"),
        llm=inference.LLM(LLM_MODELE),
        tts=tts,
        turn_handling=TurnHandlingOptions(turn_detection="manual"),   # appuyer pour parler
    )

    # Envoie la conversation au client (affichage sur la page web)
    @session.on("conversation_item_added")
    def _on_item(ev):
        texte = getattr(ev.item, "text_content", None)
        role = getattr(ev.item, "role", None)
        if texte and role in ("user", "assistant"):
            asyncio.create_task(ctx.room.local_participant.send_text(
                json.dumps({"role": role, "texte": texte}), topic="robot-chat"))

    options = room_io.RoomOptions(audio_input=room_io.AudioInputOptions(
        noise_cancellation=noise_cancellation.BVC())) if noise_cancellation else room_io.RoomOptions()
    await session.start(agent=droide, room=ctx.room, room_options=options)
    session.input.set_audio_enabled(False)      # n'écoute que quand on appuie
    if SALUTATION:
        session.generate_reply(instructions="Annonce en une courte phrase que tes circuits viennent "
                                            "de s'activer et que tu es à son service.")

    @ctx.room.local_participant.register_rpc_method("start_turn")
    async def start_turn(data: rtc.RpcInvocationData) -> str:
        session.interrupt()                     # coupe le robot s'il parlait
        session.clear_user_turn()
        session.input.set_audio_enabled(True)
        return "ok"

    @ctx.room.local_participant.register_rpc_method("end_turn")
    async def end_turn(data: rtc.RpcInvocationData) -> str:
        session.input.set_audio_enabled(False)
        t0 = time.monotonic()
        fut = session.commit_user_turn(transcript_timeout=2.5, stt_flush_duration=1.0)

        def _fini(f):
            try:
                texte = f.result()
            except Exception as e:
                texte = f"(erreur : {e})"
            print(f"⏱️ Transcription en {time.monotonic() - t0:.1f} s : {texte!r}")
        fut.add_done_callback(_fini)
        return "ok"

    async def photo_de_la_page(url, texte):
        texte = texte.strip() or "Regarde ça et dis-moi ce que tu vois."
        session.interrupt()
        c = sans_photos(droide.chat_ctx.copy())
        c.add_message(role="user", content=[texte, ImageContent(image=url)])
        await droide.update_chat_ctx(c)
        print(f"📷 Photo envoyée depuis la page : {texte}")
        session.generate_reply()

    def sur_photo(reader, identite):
        async def lire():
            data = bytearray()
            async for morceau in reader:
                data += morceau
            attributs = dict(reader.info.attributes or {})
            url = photos.recue(bytes(data), attributs)
            if url:
                await photo_de_la_page(url, attributs.get("texte", ""))
        asyncio.create_task(lire())

    ctx.room.register_byte_stream_handler("photo", sur_photo)

    @ctx.room.local_participant.register_rpc_method("personne")
    async def rpc_personne(data: rtc.RpcInvocationData) -> str:
        nom = (data.payload or "").strip()
        if nom:
            print(f"👋 Salutation : {nom}")
            session.generate_reply(instructions=(
                f"{nom} vient d'apparaître devant ta caméra. Salue cette personne par son prénom en une "
                f"phrase courte et chaleureuse, à la manière de C-3PO (par exemple « Ah, maître {nom} ! »). "
                "Ne pose pas de question."))
        return "ok"

    @ctx.room.local_participant.register_rpc_method("annonce")
    async def rpc_annonce(data: rtc.RpcInvocationData) -> str:
        d = json.loads(data.payload or "{}")
        quoi = {"minuteur": "Le minuteur", "alarme": "L'alarme", "rappel": "Le rappel"}.get(d.get("type"), "Le rappel")
        detail = f" : « {d['texte']} »" if d.get("texte") else ""
        retard = " (avec du retard, le robot était éteint)" if d.get("retard") else ""
        print(f"⏰ Annonce : {quoi}{detail}")
        session.generate_reply(instructions=(
            f"{quoi}{detail} vient de sonner{retard}. Annonce-le maintenant en une ou deux phrases courtes, "
            "à la manière de C-3PO. Ne pose pas de question."))
        return "ok"

    @ctx.room.local_participant.register_rpc_method("memoire")
    async def rpc_memoire(data: rtc.RpcInvocationData) -> str:
        await droide.recharger_memoire()
        print("🧠 Mémoire rechargée (modifiée depuis la page)")
        return "ok"

    @ctx.room.local_participant.register_rpc_method("voix")
    async def rpc_voix(data: rtc.RpcInvocationData) -> str:
        """{"id": préréglage, "tester": bool, "phrase": texte} : choisit ou essaie une voix."""
        d = json.loads(data.payload or "{}")
        cle = d.get("id")
        if cle not in voix.PREREGLAGES:
            return "inconnue"
        if not d.get("tester"):
            etat_voix["choisie"] = cle
            print(f"🗣️ Voix choisie : {appliquer(cle)['nom']}")
            return "ok"
        etat_voix["test"] += 1
        numero = etat_voix["test"]

        async def essai():
            session.interrupt()
            print(f"🗣️ Essai de voix : {appliquer(cle)['nom']}")
            try:
                h = session.say(d.get("phrase") or voix.PHRASE_TEST, add_to_chat_ctx=False)
                await h
            except Exception as e:
                print("⚠️ Essai de voix :", e)
            finally:
                if etat_voix["test"] == numero:        # pas d'autre essai lancé entre-temps
                    appliquer(etat_voix["choisie"])
        asyncio.create_task(essai())
        return "ok"

    @ctx.room.local_participant.register_rpc_method("cancel_turn")
    async def cancel_turn(data: rtc.RpcInvocationData) -> str:
        session.input.set_audio_enabled(False)
        session.clear_user_turn()
        return "ok"


if __name__ == "__main__":
    cli.run_app(server)

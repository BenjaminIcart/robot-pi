"""Recherche de musique : fichiers locaux (dossier musique/) puis radios internet (radio-browser.info)."""
import os, random, unicodedata

import aiohttp

BASE = os.path.dirname(os.path.abspath(__file__))
DOSSIER = os.path.join(BASE, "..", "musique")
EXTENSIONS = (".mp3", ".wav", ".ogg", ".flac", ".m4a", ".opus")
SERVEURS_RADIO = ["https://de1.api.radio-browser.info", "https://fi1.api.radio-browser.info",
                  "https://de2.api.radio-browser.info"]
UA = {"User-Agent": "robot-pi/1.0"}
ALEATOIRE = {"", "aleatoire", "au hasard", "n'importe", "n'importe quoi", "ma musique", "mes musiques", "musique"}


def normaliser(t):
    t = unicodedata.normalize("NFD", t.lower())
    return "".join(c for c in t if unicodedata.category(c) != "Mn").strip()


def fichiers():
    if not os.path.isdir(DOSSIER):
        return []
    res = []
    for racine, _, noms in os.walk(DOSSIER):
        res += [os.path.join(racine, n) for n in noms if n.lower().endswith(EXTENSIONS)]
    return sorted(res)


def titre_fichier(chemin):
    return os.path.splitext(os.path.basename(chemin))[0].replace("_", " ")


def chercher_local(recherche):
    liste = fichiers()
    if not liste:
        return None
    q = normaliser(recherche)
    if q in ALEATOIRE:
        f = random.choice(liste)
        return f, titre_fichier(f)
    mots = q.split()
    trouves = [f for f in liste if all(m in normaliser(titre_fichier(f)) for m in mots)]
    if trouves:
        f = random.choice(trouves)
        return f, titre_fichier(f)
    return None


async def chercher_radio(recherche):
    q = recherche.strip()
    if not q:
        return None
    async with aiohttp.ClientSession(headers=UA, timeout=aiohttp.ClientTimeout(total=8)) as s:
        for serveur in SERVEURS_RADIO:
            try:
                for champ in ("name", "tag"):
                    params = {champ: q.lower() if champ == "tag" else q, "limit": 5, "hidebroken": "true",
                              "order": "clickcount", "reverse": "true"}
                    async with s.get(serveur + "/json/stations/search", params=params) as r:
                        r.raise_for_status()
                        stations = await r.json(content_type=None)
                    for st in stations:
                        url = st.get("url_resolved") or st.get("url")
                        if url:
                            return url, "Radio " + st.get("name", q).strip()
                return None
            except Exception:
                continue          # serveur suivant
    return None


async def trouver(recherche):
    """Retourne (source, titre) ou None : fichier local en priorité, sinon radio internet."""
    return chercher_local(recherche) or await chercher_radio(recherche)

"""Préréglages de voix du robot (voix Cartesia + vitesse + effet sox).

Utilisé par agent.py (pour parler) et client.py (pour la tuile « Voix » de la page web).
Le préréglage choisi est enregistré dans reglages.json (clé "voix").
Pour en ajouter un : copie un bloc, change la clé, le nom et les réglages.

Voix françaises masculines de Cartesia (catalogue public) :
  Mathis 996ec149-…  Henri d9f4af15-…  Jules 8f1e9d27-…  (Paris)
  Étienne c6ccfe32-…  Félix f5e6c270-…  (québécois)
Voix anglaise qui parle français (accent anglais) : Quentin 5568a7df-…
Les effets sox doivent fonctionner en flux : pas de "gain -n", "norm", "reverse"…
"""

MATHIS  = "996ec149-0dca-4389-ad08-e2d6f906b4bf"
HENRI   = "d9f4af15-c402-4f50-bbda-d8823d028d6a"
JULES   = "8f1e9d27-96ff-405e-9213-7432a784ac0b"
ETIENNE = "c6ccfe32-6bee-484a-a8a2-7a51bee93f99"
QUENTIN = "5568a7df-e5ab-4442-9fae-2e9ba1b15ad8"   # anglais britannique, parle français avec l'accent

PAR_DEFAUT = "grave"

PHRASE_TEST = ("Oh, quelle catastrophe ! Je suis C-3PO, droïde de protocole, "
               "et je suis entièrement à votre service, bien entendu.")

PREREGLAGES = {
    "grave": {
        "nom": "Droïde grave (l'ancienne)",
        "voix": MATHIS, "vitesse": 1.0,
        "effet": ["pitch", "-300", "echo", "0.8", "0.7", "3", "0.35", "sinc", "150-6000",
                  "contrast", "50", "gain", "-l", "3"],
    },
    "majordome": {
        "nom": "Majordome (plus aigu, métal léger)",
        "voix": JULES, "vitesse": 1.1,
        "effet": ["pitch", "150", "highpass", "250", "equalizer", "1800", "1q", "5",
                  "echo", "0.8", "0.6", "2", "0.3", "gain", "-l", "8"],
    },
    "nasillard": {
        "nom": "Nasillard et pressé",
        "voix": HENRI, "vitesse": 1.15,
        "effet": ["pitch", "250", "gain", "-4", "sinc", "400-5000", "equalizer", "1500", "0.8q", "8",
                  "echo", "0.8", "0.5", "1.5", "0.3", "contrast", "30", "gain", "-l", "6"],
    },
    "tube": {
        "nom": "Métallique (voix dans un tube)",
        "voix": MATHIS, "vitesse": 1.1,
        "effet": ["pitch", "120", "highpass", "200",
                  "echo", "0.9", "0.6", "4", "0.45", "8", "0.25", "gain", "-l", "6"],
    },
    "anglais": {
        "nom": "Accent anglais distingué",
        "voix": QUENTIN, "vitesse": 1.05,
        "effet": ["pitch", "100", "highpass", "250", "equalizer", "2000", "1q", "4",
                  "echo", "0.8", "0.6", "2.5", "0.3", "gain", "-l", "9"],
    },
    "brut": {
        "nom": "Sans effet (voix Jules brute)",
        "voix": JULES, "vitesse": 1.1,
        "effet": ["gain", "-l", "2"],
    },
}


def prereglage(cle):
    return PREREGLAGES.get(cle) or PREREGLAGES[PAR_DEFAUT]

#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
fusion_index.py — Repose NOS dates sur l'index publié, sans effacer celles des autres.

LA PANNE (29/12/2026)
`cache/_fichiers.json` date les 1 100 fichiers du parc et il est écrit par TOUTES les
cadences. Chacune partait de la copie lue à son démarrage et republiait le fichier entier
à la fin : une cadence qui dure 45 minutes effaçait donc les dates posées entre-temps par
les autres. Les petits fichiers s'en remettaient (ils sont dans le clone, donc remesurés
à chaque passage). Les gros, publiés en pièces jointes, n'y sont pas : leur date restait
celle d'août, de septembre ou d'octobre, alors qu'ils étaient refaits chaque jour. Le site
compare cette date à celle de la copie du Mac et sert la plus récente : l'explorateur
d'actions a montré NVIDIA à 228 $ au lieu de 139 $ pendant cinq semaines, avec le bon
fichier à portée de main.

LA RÈGLE
  · un fichier écrit par CE passage prend la date que ce passage a mesurée ;
  · un fichier du clone resté identique à la version publiée est redaté sur son CONTENU
    quand il porte une date : même fichier, même date, quel que soit le poste ;
  · tout le reste garde la date publiée. On ne redate pas ce qu'on n'a pas produit.

Appelé par une_passe.sh après chaque `git reset origin/main`, donc à chaque essai de
publication : la version distante est toujours la dernière.
"""
import json
import os
import subprocess
import sys

ICI = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ICI)
import index_fraicheur  # noqa: E402

RACINE = os.path.join(ICI, "..")
NOM = "cache/_fichiers.json"
MIENS = ".index_miens"


def _git(*args):
    r = subprocess.run(["git", "-C", RACINE, *args], capture_output=True)
    return r.stdout.decode("utf-8", "replace") if r.returncode == 0 else None


def fusionner(publie, local, miens, mesures):
    """publie + mesures du contenu + nos propres dates, dans cet ordre."""
    index = dict(publie)
    index.update(mesures)
    for nom, date in local.items():
        if nom in miens or nom not in index:
            index[nom] = date
    return index


def _dict(texte):
    try:
        d = json.loads(texte or "")
    except ValueError:
        return None
    return {k: v for k, v in d.items() if isinstance(v, str)} if isinstance(d, dict) else None


def main():
    chemin = os.path.join(RACINE, NOM)
    local = _dict(open(chemin, encoding="utf-8").read()) if os.path.exists(chemin) else None
    publie = _dict(_git("show", "origin/main:" + NOM))
    if local is None or not publie:
        print("index : rien à fusionner (première publication ou index illisible)")
        return 0
    try:
        miens = {l.strip() for l in open(os.path.join(RACINE, MIENS), encoding="utf-8")} - {""}
    except OSError:
        miens = set()
    differents = _git("diff", "--name-only", "origin/main", "--", "cache")
    mesures = {}
    if differents is not None:
        autres = {os.path.basename(l) for l in differents.splitlines()}
        for nom in os.listdir(os.path.join(RACINE, "cache")):
            if (nom.endswith((".js", ".json")) and not nom.startswith("_")
                    and nom not in autres and nom not in miens):
                d = index_fraicheur.horodatage_contenu(os.path.join(RACINE, "cache", nom))
                if d:
                    mesures[nom] = d
    index = fusionner(publie, local, miens, mesures)
    with open(chemin, "w", encoding="utf-8") as f:
        json.dump(index, f, indent=0, sort_keys=True, ensure_ascii=False)
    print(f"index : {len(index)} fichiers datés, dont {len(miens & local.keys())} par ce passage")
    return 0


if __name__ == "__main__":
    sys.exit(main())

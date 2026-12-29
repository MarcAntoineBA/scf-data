#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Un téléchargement manqué ne doit plus jamais effacer un historique (panne du 15/12/2026).

    python tools/test_rappel_pieces_jointes.py
    python tools/test_rappel_pieces_jointes.py --mutants
"""
import io
import json
import os
import sys
import tempfile
import urllib.error

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import run_jobs as rj


class Reponse(io.BytesIO):
    headers = {"Last-Modified": "Tue, 15 Dec 2026 12:06:00 GMT"}


def scene(pannes):
    """Joue une restauration avec un réseau imaginaire. `pannes` : échecs avant succès."""
    base = tempfile.mkdtemp()
    for n in ("CACHE_DIR", "CACHE_OUT", "RELEASE_OUT", "SCRIPTS"):
        setattr(rj, n, os.path.join(base, n))
        os.makedirs(getattr(rj, n))
    rj.NON_RENDUS = os.path.join(base, ".non_rendus")
    rj.ATTENTES_S, rj.PAUSE_LISTE_S = (0, 0, 0), 0
    reste = dict(pannes)
    demandes = []

    def ouvrir(req, timeout=0):
        url = req if isinstance(req, str) else req.full_url
        if url == rj.RELEASE_API:
            return Reponse(json.dumps({"assets": [{"name": "histoire.json"}, {"name": "versionne.json"}]}).encode())
        nom = url.rsplit("/", 1)[1]
        demandes.append(nom)
        if nom == "jamais_produit.json":
            raise urllib.error.HTTPError(url, 404, "absent", {}, None)
        if reste.get(nom, 0) > 0:
            reste[nom] -= 1
            raise (urllib.error.HTTPError(url, 404, "en cours de renvoi", {}, None)
                   if reste[nom] % 2 else OSError("réseau"))
        return Reponse(b'{"rows": "90 jours"}')

    rj.urllib.request.urlopen = ouvrir
    open(os.path.join(rj.CACHE_OUT, "versionne.json"), "w").write("{}")
    return demandes, reste


NOMS = ["histoire.json", "jamais_produit.json", "versionne.json"]


def controle():
    fautes = []

    def verifie(ok, quoi):
        if not ok:
            fautes.append(quoi)

    demandes, _ = scene({"histoire.json": 2})
    rj.rapatrier_pieces_jointes(NOMS)
    verifie(os.path.exists(os.path.join(rj.RELEASE_OUT, "histoire.json")),
            "deux échecs passagers suffisent encore à perdre l'historique")
    verifie(rj.non_rendus() == set(), "un fichier rendu est noté comme perdu")
    verifie("versionne.json" not in demandes, "une pièce jointe périmée double un fichier versionné")
    verifie(demandes.count("jamais_produit.json") == 1, "on insiste sur un fichier qui n'existe pas")

    _, reste = scene({"histoire.json": 99})
    rj.rapatrier_pieces_jointes(NOMS)
    verifie(rj.non_rendus() == {"histoire.json"}, "un fichier hors d'atteinte n'est pas noté")
    # Son collecteur a quand même écrit une version amputée : elle ne doit pas sortir…
    pauvre = os.path.join(rj.CACHE_DIR, "histoire.json")
    open(pauvre, "w").write('{"rows": "8 jours"}')
    small, big = rj.collect(["histoire.json"])[:2]
    verifie(not small and not big, "un historique refait sans sa base est publié")
    # … et le passage suivant, réseau revenu, doit rendre l'original.
    reste["histoire.json"] = 0
    rj.rapatrier_pieces_jointes(NOMS)
    verifie(not os.path.exists(pauvre) and os.path.exists(os.path.join(rj.RELEASE_OUT, "histoire.json")),
            "la version amputée reste en place quand le réseau revient")
    verifie(rj.non_rendus() == set(), "le fichier reste noté perdu après son retour")
    return fautes


def mutants():
    rate, tel, nr, pj = 0, rj.telecharger, rj.non_rendus, rj.pieces_jointes_publiees

    def une_fois(url, attendu):
        try:
            with rj.urllib.request.urlopen(url, timeout=1) as r:
                return r.read(), None, True
        except Exception:
            return None, None, True

    for nom, poser in (("une seule tentative, échec = absent (l'ancien code)",
                        lambda: setattr(rj, "telecharger", une_fois)),
                       ("fichiers perdus jamais relus", lambda: setattr(rj, "non_rendus", set)),
                       ("liste des pièces jointes ignorée",
                        lambda: setattr(rj, "pieces_jointes_publiees", set))):
        poser()
        vu = bool(controle())
        rj.telecharger, rj.non_rendus, rj.pieces_jointes_publiees = tel, nr, pj
        print(("✓ attrapé : " if vu else "✗ PASSÉ : ") + nom)
        rate += not vu
    return rate


if __name__ == "__main__":
    f = controle()
    for x in f:
        print("✗", x)
    print("ÉCHEC" if f else "✓ un téléchargement manqué n'efface plus rien")
    sys.exit(1 if f or ("--mutants" in sys.argv and mutants()) else 0)

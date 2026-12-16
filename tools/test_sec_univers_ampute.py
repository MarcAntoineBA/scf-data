#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
test_sec_univers_ampute.py — Le collecteur SEC n'écrit RIEN sur un univers amputé.

CE QU'IL EMPÊCHE DE REVENIR (16/12/2026)

Le 08/12/2026, stockanalysis a changé le format de ses listes : le collecteur
d'univers a lu zéro titre et publié un `univers_actions.json` vide. Côté SEC,
l'univers de marché est tombé de 3 886 sociétés à 751, et la « réinjection des
sociétés déjà publiées » — faite pour deux sociétés sorties de la source
(Berkshire, AvalonBay) — a repris les 3 135 autres SANS AUCUNE donnée de marché.
Reconstruites ainsi pendant huit nuits, 1 121 sociétés (Apple, Meta, PNC…) ont
perdu toutes leurs capitalisations et 1 427 leur cours. Aucun job rouge.

Le contrôle : au-delà de `REINJECTION_MAX` réinjections, le collecteur sort en
code 3 et n'écrit aucun fichier ; à deux réinjections (le cas normal), il passe.

Sans réseau. Code de sortie 0 si tout tient, 1 sinon.
    python3 tools/test_sec_univers_ampute.py
"""
import os
import sys
import tempfile

RACINE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(RACINE, "scripts"))

import fetch_sec_fundamentals as S  # noqa: E402

échecs = []


class _PlusLoin(Exception):
    """Levée au premier appel réseau : la garde a laissé passer."""


def exige(quoi, condition, detail=""):
    print("  %-66s %s" % (quoi, "✓" if condition else "✗ " + str(detail)))
    if not condition:
        échecs.append(quoi)


def _passage(n_univers, n_anciens):
    """Lance `main()` sur un univers de `n_univers` sociétés et un index précédent
    qui en connaît `n_anciens` de plus. Rend (code, fichiers écrits, passé ?)."""
    origine = (S.univers_marche, S._index_precedent, S.charger_cik, sys.argv)
    sortie = tempfile.mkdtemp(prefix="sec_ampute_")
    S.univers_marche = lambda tranche=None: {
        "U%04d" % k: {"nom": "Société %d" % k, "mcap": 1e9, "cours_cotation": 10.0}
        for k in range(n_univers)}
    S._index_precedent = lambda: {"A%04d" % k: {"nom": "Ancienne %d" % k}
                                  for k in range(n_anciens)}

    def _cik():
        raise _PlusLoin()
    S.charger_cik = _cik
    sys.argv = ["fetch_sec_fundamentals.py", "--source", "marche", "--sortie", sortie]
    passe = False
    try:
        code = S.main()
    except _PlusLoin:
        code, passe = None, True
    finally:
        S.univers_marche, S._index_precedent, S.charger_cik, sys.argv = origine
    ecrits = [f for f in os.listdir(sortie) if f.endswith((".json", ".js"))]
    return code, ecrits, passe


def main():
    print("A. LA PANNE DU 08/12 — 751 sociétés dans l'univers, 3 135 à réinjecter")
    code, ecrits, passe = _passage(751, 3135)
    exige("A1 · sortie en code 3 (panne déclarée, job rouge)", code == 3, code)
    exige("A2 · aucun fichier écrit", not ecrits, ecrits[:3])
    exige("A3 · arrêt AVANT toute requête", not passe)

    print("B. LE CAS NORMAL — deux sociétés sorties de la source")
    code, ecrits, passe = _passage(3886, 2)
    exige("B1 · la garde laisse passer (le collecteur continue)", passe, code)

    print("C. LE SEUIL EST CELUI DU COLLECTEUR")
    code, _, passe = _passage(3886, S.REINJECTION_MAX)
    exige("C1 · exactement au seuil : passe", passe, code)
    code, _, passe = _passage(3886, S.REINJECTION_MAX + 1)
    exige("C2 · un de plus : refus", code == 3 and not passe, code)

    print()
    if échecs:
        print("ÉCHEC — %d contrôle(s) : %s" % (len(échecs), " ; ".join(échecs)))
        return 1
    print("VERT — un univers amputé ne vide plus aucune fiche")
    return 0


if __name__ == "__main__":
    sys.exit(main())

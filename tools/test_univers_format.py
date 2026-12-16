#!/usr/bin/env python3
"""Garde du collecteur d'univers contre les changements de forme de la source.

Le 08/12/2026, stockanalysis est passé d'une liste d'objets {s, n, …} à un
tableau `stockData = {columns, rows}`. Le collecteur a lu ZÉRO titre, a écrit un
univers vide, et marché, screener et secteurs ont refusé de publier huit jours.

Ce test rejoue, sans réseau :
  1. l'ancienne forme (liste d'objets) — toujours lue ;
  2. la nouvelle forme, colonnes dans un ordre quelconque ;
  3. des lignes PLUS COURTES que les colonnes (valeurs vides de queue retirées) ;
  4. une place NON PAGINÉE qui rend la même liste à chaque `?page=N` ;
  5. une source muette : rien n'est écrit, code 3 ;
  6. une lecture amputée par rapport au passage précédent : rien n'est écrit.

Lancer : python3 tools/test_univers_format.py   (rend 0 si tout passe)
"""
import importlib.util
import json
import os
import sys
import tempfile
from pathlib import Path

ICI = Path(__file__).resolve().parent.parent / "scripts" / "fetch_univers_actions.py"
echecs = []


def verifie(cond, quoi):
    print(("  ok    " if cond else "  ÉCHEC ") + quoi)
    if not cond:
        echecs.append(quoi)


def charger(home):
    os.environ["HOME"] = home
    spec = importlib.util.spec_from_file_location("fua_test", str(ICI))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    import signal
    signal.alarm(0)                 # le module arme un délai global de 20 min
    return m


def charge_devalue(valeur):
    """Encode `valeur` au format « devalue » de SvelteKit (chaque valeur = un indice)."""
    tab = []

    def enc(v):
        i = len(tab)
        tab.append(None)
        if isinstance(v, dict):
            tab[i] = {k: enc(x) for k, x in v.items()}
        elif isinstance(v, list):
            tab[i] = [enc(x) for x in v]
        else:
            tab[i] = v
        return i

    enc(valeur)
    return {"type": "data", "nodes": [{"type": "data", "data": [{"x": 1}, None]},
                                      {"type": "data", "data": tab}]}


def nouvelle(colonnes, lignes):
    return charge_devalue({"page": {"url_path": "x"},
                           "stockData": {"columns": colonnes, "rows": lignes, "noStart": 1}})


def main():
    with tempfile.TemporaryDirectory() as home:
        m = charger(home)

        print("1. ancienne forme")
        ancienne = charge_devalue({"data": [{"s": "AAA", "n": "A", "marketCap": 10, "price": 1},
                                            {"s": "BBB", "n": "B", "marketCap": 20, "price": 2}]})
        t = m._tableau(ancienne)
        verifie(t and [x["s"] for x in t] == ["AAA", "BBB"], "deux titres lus")

        print("2. nouvelle forme, colonnes dans le désordre")
        t = m._tableau(nouvelle(["s", "n", "price", "marketCap"],
                                [["AAA", "A", 1.5, 100], ["BBB", "B", 2.5, 200]]))
        verifie(t and t[1]["marketCap"] == 200 and t[1]["price"] == 2.5,
                "chaque valeur lue par le NOM de sa colonne")

        print("3. lignes plus courtes que les colonnes")
        t = m._tableau(nouvelle(["s", "n", "marketCap", "price", "revenue"],
                                [["AAA", "A", 100, 1.0, 5], ["BBB", "B", 200]]))
        verifie(t and len(t) == 2, "la ligne courte est GARDÉE")
        verifie(t and t[1]["price"] is None and t[1]["marketCap"] == 200,
                "le champ absent vaut null, les autres restent justes")

        print("4. place non paginée")
        pages_vues = []
        lignes = [["S%04d" % i, "Société %d" % i, 1000 + i, 1.0] for i in range(561)]

        def faux_get(url):
            pages_vues.append(url)
            return nouvelle(["s", "n", "marketCap", "price"], lignes)

        m._get = faux_get
        titres = m.collecter_place("six-swiss-exchange", "swx", "CHF", "SW", "SIX Suisse")
        verifie(len(titres) == 561, "561 titres, pas 8 × 561 (%d lus)" % len(titres))
        verifie(len(pages_vues) == 2, "arrêt à la page qui n'apporte rien de neuf (%d pages)"
                % len(pages_vues))

        print("5. source muette : rien n'est écrit")
        m._get = lambda url: None
        sortie = Path(m.OUT_DIR) / "univers_actions.json"
        rc = m.main()
        verifie(rc == 3, "code 3 (refus)")
        verifie(not sortie.exists(), "aucun fichier vide écrit")

        print("6. lecture amputée face au passage précédent")
        sortie.write_text(json.dumps({"exhaustivite": {"titres": 80000}}), encoding="utf-8")
        avant = sortie.read_text(encoding="utf-8")
        n = [0]

        def get_ampute(url):
            n[0] += 1
            if "?page=" in url:
                return None
            return nouvelle(["s", "n", "marketCap", "price"],
                            [["T%d_%d" % (n[0], i), "Nom %d %d" % (n[0], i), 10 + i, 1.0]
                             for i in range(400)])

        m._get = get_ampute
        rc = m.main()
        verifie(rc == 3, "code 3 : ≈ 38 000 titres contre 80 000 la veille")
        verifie(sortie.read_text(encoding="utf-8") == avant, "le fichier précédent est intact")

    print()
    if echecs:
        print("ROUGE : %d contrôle(s) en échec" % len(echecs))
        return 1
    print("VERT : tous les contrôles passent")
    return 0


if __name__ == "__main__":
    sys.exit(main())

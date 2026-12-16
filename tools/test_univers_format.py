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
  6. une lecture amputée par rapport au passage précédent : rien n'est écrit ;
  7. une page 1 servie COURTE (100 lignes sur 500) est redemandée et lue entière ;
  8. restée courte, la lecture CONTINUE jusqu'au total annoncé, la place est
     notée incomplète — l'ancienne règle s'arrêtait à 100 titres (16/12/2026) ;
  9. le screener américain rend à New York les sociétés que la page a perdues ;
 10. une grande place amputée face à la veille : rien n'est écrit ;
 11. une petite place, ou une place nouvelle, n'est pas jugée seule.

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


def liste_meta(lignes, total, n_page, taille=500):
    """Une page de liste telle que la source la rend depuis le 08/12/2026, avec
    ce qu'elle dit de son découpage (taille normale, total, taille de la page)."""
    return charge_devalue({"page": {"url_path": "x"},
                           "stockQuery": {"count": len(lignes), "page": n_page},
                           "defaultCount": taille, "resultsCount": total,
                           "stockData": {"columns": ["s", "n", "marketCap", "price"],
                                         "rows": lignes, "noStart": 1}})


def num_page(url):
    if "screener" in url:
        return None
    if "page=" not in url:
        return 1
    return int(url.split("page=")[1].split("&")[0])


NYSE = [["N%04d" % i, "Société de New York %d" % i, 10 ** 9 - i, 10.0] for i in range(1894)]


def monde(page1, pages_suivantes=True, screener=True, nyse_courte_toujours=True):
    """Trois places américaines ; New York sert une page 1 courte."""
    vus = []
    appels_p1 = [0]

    def get(url):
        vus.append(url)
        if "screener" in url:
            if not screener:
                return None
            d = {r[0]: {"name": r[1], "exchange": "NYSE", "marketCap": r[2], "price": r[3]}
                 for r in NYSE}
            d["TX1"] = {"name": "Texas Un", "exchange": "TXSE", "marketCap": 5e9, "price": 3}
            return {"data": {"data": d}}
        n = num_page(url)
        if "nyse-stocks" in url:
            if n == 1:
                appels_p1[0] += 1
                if nyse_courte_toujours or appels_p1[0] == 1:
                    return liste_meta(NYSE[:page1], 1894, 1)
                return liste_meta(NYSE[:500], 1894, 1)
            if not pages_suivantes:
                return None
            return liste_meta(NYSE[(n - 1) * 500: n * 500], 1894, n)
        if "nasdaq-stocks" in url:
            rows = [["Q%03d" % i, "Nasdaq %d" % i, 10 ** 8 + i, 5.0] for i in range(300)]
            return liste_meta(rows, 300, n) if n == 1 else liste_meta([], 300, n)
        return None
    return get, vus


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

        print("7. page 1 servie courte, puis entière quand on la redemande")
        get, vus = monde(100, nyse_courte_toujours=False)
        m._get = get
        t = m.collecter_place("nyse-stocks", "", "USD", "", "NYSE")
        lec = m.LECTURE_PLACES.get("NYSE", {})
        verifie(len(t) == 1894, "les 1 894 sociétés lues (%d)" % len(t))
        verifie(lec.get("pages_courtes") == 0 and lec.get("lus") == 1894,
                "aucune page restée courte (%s)" % lec)
        p4 = [u for u in vus if num_page(u) == 4]
        verifie(len(p4) == 1, "la dernière page (394 lignes) n'est PAS redemandée (%d)" % len(p4))

        print("8. page 1 restée courte : la lecture continue jusqu'au total annoncé")
        get, vus = monde(100)
        m._get = get
        t = m.collecter_place("nyse-stocks", "", "USD", "", "NYSE")
        lec = m.LECTURE_PLACES.get("NYSE", {})
        verifie(len(t) == 100 + 1394, "100 + 1 394 lus, pas 100 (%d)" % len(t))
        verifie(any(num_page(u) == 4 for u in vus), "les pages 2 à 4 sont demandées")
        verifie(lec.get("pages_courtes") == 1 and lec.get("attendus") == 1894,
                "la place est notée incomplète (%s)" % lec)
        p1 = [u for u in vus if num_page(u) == 1]
        verifie(len(p1) >= 3 and len(set(p1)) >= 3,
                "la page 1 est redemandée sous d'autres adresses (%s)" % p1)

        print("9. le screener rend à New York ce que la page a perdu")
        places_avant, min_avant = m.PLACES, m.UNIVERS_MIN_TITRES
        m.PLACES = [p for p in places_avant
                    if p[0] in ("nasdaq-stocks", "nyse-stocks", "nyseamerican-stocks")]
        m.UNIVERS_MIN_TITRES = 10
        try:
            sortie.unlink()
            get, vus = monde(100)
            m._get = get
            rc = m.main()
            verifie(rc == 0, "code 0 (%s)" % rc)
            d = json.loads(sortie.read_text(encoding="utf-8"))
            ny = [x for x in d["titres"] if x["place"] == "NYSE"]
            verifie(len(ny) == 1894 and len({x["sa"] for x in ny}) == 1894,
                    "1 894 sociétés à New York, aucune en double (%d)" % len(ny))
            compl = [x for x in ny if x.get("origine") == "screener"]
            verifie(len(compl) == 400 and {x["sa"] for x in compl} == {r[0] for r in NYSE[100:500]},
                    "les 400 manquantes (lignes 101 à 500) viennent du screener (%d)" % len(compl))
            verifie(d["par_place"].get("NYSE") == 1894 and d["par_place"].get("Bourse du Texas") == 1,
                    "par place : NYSE 1 894, Texas 1 (%s)" % d["par_place"])
            ex = d["exhaustivite"]
            verifie(ex.get("complement_screener_us") == {"Bourse du Texas": 1, "NYSE": 400},
                    "le complément est publié (%s)" % ex.get("complement_screener_us"))
            verifie("NYSE" in (ex.get("places_incompletes") or {}),
                    "la page restée courte est publiée")
            n1 = next(x for x in d["titres"] if x["sa"] == "N0150")
            verifie(n1.get("principal") is True, "une société complétée est cotation principale")

            print("10. une grande place amputée face à la veille : rien n'est écrit")
            sortie.write_text(json.dumps({"exhaustivite": {"titres": 2195},
                                          "par_place": {"NYSE": 1894, "NASDAQ": 300}}),
                              encoding="utf-8")
            avant = sortie.read_text(encoding="utf-8")
            get, vus = monde(100, pages_suivantes=False, screener=False)
            m._get = get
            m.UNIVERS_BAISSE_MAX = 0.0           # isole la garde PAR PLACE
            rc = m.main()
            verifie(rc == 3, "code 3 : New York 100 contre 1 894 la veille")
            verifie(sortie.read_text(encoding="utf-8") == avant, "le fichier précédent est intact")

            print("11. petite place ou place nouvelle : pas de refus")
            sortie.write_text(json.dumps({"exhaustivite": {"titres": 2195},
                                          "par_place": {"NYSE": 1894, "NASDAQ": 300,
                                                        "Petite": 150, "Bourse du Texas": 0}}),
                              encoding="utf-8")
            get, vus = monde(100)
            m._get = get
            rc = m.main()
            verifie(rc == 0, "code 0 : « Petite » (150 la veille, absente) n'est pas jugée")
        finally:
            m.PLACES, m.UNIVERS_MIN_TITRES = places_avant, min_avant
            m.UNIVERS_BAISSE_MAX = 0.85

    print()
    if echecs:
        print("ROUGE : %d contrôle(s) en échec" % len(echecs))
        return 1
    print("VERT : tous les contrôles passent")
    return 0


if __name__ == "__main__":
    sys.exit(main())

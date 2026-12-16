#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
test_sec_marche_us.py — Une société absente du relevé de marché garde ses
données de marché, et la Bourse du Texas entre dans l'univers.

CE QU'IL EMPÊCHE DE REVENIR (16/12/2026)

1. LA RÉINJECTION À VIDE. Une société absente des fichiers `marche` (sous le
   seuil de 200 M$, cotation secondaire, place inconnue de l'univers, ou perdue
   à la jointure) était réinjectée avec `cours_cotation: None`, sans mcap du
   jour ni variations, puis reconstruite. Elle perdait ses capitalisations, son
   cours et son coût du capital à chaque passage. C'est le mécanisme de la panne
   du 08/12, à petite échelle et tous les jours. Après la réparation du 16/12 :
   Ampco-Pittsburgh, Lennar, Berkshire sous ses quatre écritures, vides, alors
   que la source les cote. Désormais le screener américain COMPLÈTE ce qui
   manque, sans jamais remplacer une donnée du relevé.
2. LE POINT QUI DISAIT « ÉTRANGER ». `BRK.A` et `LEN.B` ont un point, comme
   `MC.PA` : ils n'étaient jamais réinjectés, et Lennar B gardait en décembre le
   cours du 27/08. Un symbole à point que le screener américain cote est
   américain.
3. LA BOURSE DU TEXAS. TXSE n'a pas de page de liste : Energy Transfer,
   Cullen/Frost, Sunoco, Dillard's… sortaient de l'univers. Le screener les
   rend avec leur place.

Sans réseau (la requête est interceptée). Code 0 si tout tient, 1 sinon.
    python3 tools/test_sec_marche_us.py
"""
import copy
import io
import json
import os
import sys
import tempfile

RACINE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(RACINE, "scripts"))

import fetch_sec_fundamentals as S  # noqa: E402
import fetch_univers_actions as U  # noqa: E402

échecs = []


def exige(quoi, condition, detail=""):
    print("  %-70s %s" % (quoi, "✓" if condition else "✗ " + str(detail)))
    if not condition:
        échecs.append(quoi)


REPONSE = {"status": 200, "data": {"data": {
    "AP":    {"marketCap": 121060000, "price": 5.86, "beta": 1.4, "ch1y": 59.4,
              "ch3y": 123.3, "ch5y": 23.2, "ch10y": -65.8, "exchange": "NYSE"},
    "BRK.B": {"marketCap": 1.1862e12, "price": 558.17, "beta": 0.55, "ch1y": 10.2,
              "ch3y": 56.6, "ch5y": 89.5, "ch10y": 236.8, "exchange": "NYSE"},
    "BRK.A": {"marketCap": 1.1873e12, "price": 838000, "beta": 0.55, "ch1y": 10.4,
              "ch3y": 53.9, "ch5y": 88.9, "ch10y": 237.5, "exchange": "NYSE"},
    "ET":    {"marketCap": 6.43e10, "price": 18.49, "beta": 0.7, "ch1y": 11.7,
              "ch3y": 34.4, "ch5y": 120.5, "ch10y": 5.5, "exchange": "TXSE"},
    "NEUF":  {"marketCap": None, "price": -1, "beta": None, "ch1y": None,
              "ch3y": None, "ch5y": None, "ch10y": None, "exchange": "NASDAQ"},
    "pse/AP": {"marketCap": 3e11, "price": 43.3, "exchange": "PSE"},
}}}


def main():
    mu = S.lire_marche_us(REPONSE)

    print("A. Lecture du screener américain")
    exige("A1 · les lignes américaines sont lues", {"AP", "BRK.B", "BRK.A", "ET"} <= set(mu))
    exige("A2 · une ligne étrangère (« pse/AP ») est écartée", "PSE/AP" not in mu)
    exige("A3 · capitalisation et cours absents ou négatifs = vides, jamais zéro",
          mu["NEUF"]["mcap"] is None and mu["NEUF"]["cours"] is None)
    exige("A4 · réponse illisible = rien", S.lire_marche_us(None) == {}
          and S.lire_marche_us({"data": "x"}) == {})
    exige("A5 · écriture SEC « BRK-B » retrouvée sous « BRK.B »",
          S._dans_marche_us("BRK-B", mu) is mu["BRK.B"])

    print("B. Qui est réinjecté")
    exige("B1 · cotation étrangère à point (MC.PA, 8306.T) : jamais",
          not S.reinjectable("MC.PA", {}, mu) and not S.reinjectable("8306.T", {}, mu))
    exige("B2 · chemin de source (« epa/MC ») : jamais", not S.reinjectable("epa/MC", {}, mu))
    exige("B3 · catégorie d'actions américaine (BRK.A) cotée au screener : oui",
          S.reinjectable("BRK.A", {}, mu))
    exige("B4 · sans screener, BRK.A reste écarté comme avant", not S.reinjectable("BRK.A", {}, {}))
    exige("B5 · société sans point (AP) : oui ; déjà dans l'univers : non",
          S.reinjectable("AP", {}, mu) and not S.reinjectable("AP", {"AP": {}}, mu))

    print("C. Ce que le complément change, et ce qu'il ne touche pas")
    jour = "2026-12-16"
    var_releve = {365: 99.0}
    univers = {
        # réinjectée : capitalisation de l'index précédent (un autre jour)
        "AP": {"nom": "Ampco", "mcap": 999.0, "cours_cotation": None},
        "BRK-B": {"nom": "Berkshire", "mcap": None, "cours_cotation": None},
        # venue du relevé de marché, complète : rien ne bouge
        "BRK.B": {"nom": "Berkshire", "mcap": 1.1e12, "cours_cotation": 550.0,
                  "variations": var_releve, "jour_marche": "2026-12-15", "beta": 0.5},
        # venue du relevé, sans ancres : on ajoute les ancres, pas la capitalisation
        "BRK.A": {"nom": "Berkshire", "mcap": 1.2e12, "cours_cotation": 830000.0,
                  "variations": None, "beta": 0.5},
        # inconnue du screener : intacte
        "ZZZ": {"nom": "Rien", "mcap": None, "cours_cotation": None},
    }
    copie = copy.deepcopy(univers)
    n = S.completer_par_marche_us(univers, mu, {"AP", "BRK-B"}, jour)
    ap = univers["AP"]
    exige("C1 · réinjectée : capitalisation du jour à la place de celle de l'index",
          ap["mcap"] == 121060000, ap["mcap"])
    exige("C2 · réinjectée : cours, date et origine posés",
          ap["cours_cotation"] == 5.86 and ap["cours_le"] == jour
          and ap["cours_origine"] == "screener")
    exige("C3 · réinjectée : ancres du jour, datées du jour",
          bool(ap.get("variations")) and ap.get("jour_marche") == jour)
    exige("C4 · réinjectée : bêta du screener", ap.get("beta") == 1.4)
    exige("C5 · « BRK-B » complétée par la ligne « BRK.B »",
          univers["BRK-B"]["cours_cotation"] == 558.17)
    exige("C6 · une ligne complète du relevé n'est PAS touchée",
          univers["BRK.B"] == copie["BRK.B"], univers["BRK.B"])
    exige("C7 · sans ancres : ancres ajoutées, capitalisation et cours du relevé gardés",
          univers["BRK.A"]["mcap"] == 1.2e12 and univers["BRK.A"]["cours_cotation"] == 830000.0
          and bool(univers["BRK.A"].get("variations")))
    exige("C8 · inconnue du screener : intacte", univers["ZZZ"] == copie["ZZZ"])
    exige("C9 · compte rendu exact (AP, BRK-B, BRK.A)", n == 3, n)
    exige("C10 · le cours de repli porte la date et l'origine posées par le complément",
          'meta.get("cours_le") or jour_univers' in open(S.__file__, encoding="utf-8").read()
          and 'meta.get("cours_origine") or "univers"' in open(S.__file__, encoding="utf-8").read())

    print("D. Dans le passage réel : réinjection puis complément, avant la collecte SEC")
    vu = {}
    origine = (S.univers_marche, S._index_precedent, S.charger_cik, sys.argv,
               S.charger_marche_us, S.completer_par_marche_us)

    class _Stop(Exception):
        pass

    def _espion(univ, m, reinj, j):
        r = origine[5](univ, m, reinj, j)
        vu["univers"], vu["reinj"] = {k: dict(v) for k, v in univ.items()}, set(reinj)
        return r

    def _cik():
        raise _Stop()
    S.univers_marche = lambda tranche=None: {
        "U%03d" % k: {"nom": "S%d" % k, "mcap": 1e9, "cours_cotation": 10.0} for k in range(40)}
    S._index_precedent = lambda: {"AP": {"nom": "Ampco", "mcap": None},
                                  "BRK.A": {"nom": "Berkshire"},
                                  "MC.PA": {"nom": "LVMH"}}
    S.charger_marche_us = lambda: mu
    S.completer_par_marche_us = _espion
    S.charger_cik = _cik
    sys.argv = ["fetch_sec_fundamentals.py", "--source", "marche",
                "--sortie", tempfile.mkdtemp(prefix="sec_mu_")]
    try:
        S.main()
    except _Stop:
        pass
    finally:
        (S.univers_marche, S._index_precedent, S.charger_cik, sys.argv,
         S.charger_marche_us, S.completer_par_marche_us) = origine
    u = vu.get("univers") or {}
    exige("D1 · AP et BRK.A réinjectées, MC.PA non", vu.get("reinj") == {"AP", "BRK.A"},
          vu.get("reinj"))
    exige("D2 · AP arrive à la collecte avec cours et capitalisation du jour",
          (u.get("AP") or {}).get("cours_cotation") == 5.86
          and (u.get("AP") or {}).get("mcap") == 121060000)

    print("E. La requête : la source publique, jamais le contact SEC")
    pris = {}

    class _Rep(io.BytesIO):
        headers = {}

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def _urlopen(req, timeout=None):
        pris["url"], pris["ua"] = req.full_url, req.get_header("User-agent")
        return _Rep(json.dumps(REPONSE).encode())
    vrai = S.urllib.request.urlopen
    S.urllib.request.urlopen = _urlopen
    try:
        lu = S.charger_marche_us()
    finally:
        S.urllib.request.urlopen = vrai
    ua = pris.get("ua") or ""
    exige("E1 · une seule requête, au screener américain de la source",
          pris.get("url", "").startswith("https://stockanalysis.com/_api/endpoints/screener/")
          and "c=US" in pris.get("url", ""))
    exige("E2 · en-tête de navigateur, pas l'identité déclarée à la SEC",
          bool(ua) and ua != S.UA and "@" not in ua, "en-tête inattendu")
    exige("E3 · la réponse est lue", "AP" in lu)

    def _panne(req, timeout=None):
        raise OSError("réseau coupé")
    S.urllib.request.urlopen = _panne
    try:
        rien = S.charger_marche_us()
    finally:
        S.urllib.request.urlopen = vrai
    exige("E4 · réseau coupé : rien, sans planter (comportement d'avant)", rien == {})

    print("F. La Bourse du Texas entre dans l'univers, New York est complété")
    tx = U.lire_screener_us({"data": {"data": {
        "ET":  {"name": "Energy Transfer LP", "exchange": "TXSE", "marketCap": 6.43e10,
                "price": 18.49, "change": 0.3, "revenue": 8e10},
        "CFR": {"name": "Cullen/Frost Bankers, Inc.", "exchange": "TXSE", "marketCap": 8e9,
                "price": 128.27, "change": -0.1, "revenue": 2e9},
        "AAPL": {"name": "Apple Inc.", "exchange": "NASDAQ", "marketCap": 4.7e12, "price": 324.7},
        "DDS": {"name": "Dillard's, Inc.", "exchange": "TXSE", "marketCap": 9e9, "price": 500},
        "SNOW": {"name": "Snowflake Inc.", "exchange": "NYSE", "marketCap": 9.99e10, "price": 297},
        "ZZZ": {"name": "Bourse inconnue", "exchange": "BATS", "marketCap": 1e9, "price": 1},
    }}}, deja={"DDS", "AAPL"})
    syms = [t["sa"] for t in tx]
    exige("F1 · Texas et New York manquants sont pris, pas les déjà lus ni BATS",
          syms == ["CFR", "ET", "SNOW"], syms)
    exige("F2 · une société déjà fournie par une page de liste n'est pas doublée",
          "DDS" not in syms and "AAPL" not in syms)
    et = next(t for t in tx if t["sa"] == "ET")
    exige("F3 · format d'une page de liste : symbole nu, dollars, place nommée",
          et["yahoo"] == "ET" and et["ticker"] == "ET" and et["devise"] == "USD"
          and et["place"] == "Bourse du Texas" and et["capi"] == 6.43e10 and et["cours"] == 18.49
          and et["origine"] == "screener")
    sn = next(t for t in tx if t["sa"] == "SNOW")
    exige("F3b · Snowflake rangé à New York, avec l'identifiant de la place",
          sn["place"] == "NYSE" and sn["place_id"] == "nyse-stocks" and sn["capi"] == 9.99e10)
    exige("F4 · réponse illisible = rien", U.lire_screener_us(None, set()) == [])
    vrai_get = U._get
    U._get = lambda url: None
    try:
        exige("F5 · screener muet : rien, sans planter", U.collecter_screener_us(set()) == [])
    finally:
        U._get = vrai_get
    exige("F6 · la place est reconnue américaine côté SEC", "TXSE" in S.PLACES_AMERICAINES)

    print()
    if échecs:
        print("ÉCHEC — %d contrôle(s)" % len(échecs))
        return 1
    print("VERT — aucune société cotée ne se reconstruit sans son marché")
    return 0


if __name__ == "__main__":
    sys.exit(main())

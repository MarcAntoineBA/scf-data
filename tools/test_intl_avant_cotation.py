#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
test_intl_avant_cotation.py — Pas de capitalisation INVENTÉE avant l'introduction
en Bourse.

CE QU'IL EMPÊCHE DE REVENIR (16/12/2026)

Anthropic, cotée au Nasdaq le 19/11/2026, a déposé ses exercices 2023 à 2025. Le
collecteur international donnait à l'exercice 2025 — clos onze mois AVANT la
cotation — la capitalisation de décembre 2026 (repli « capitalisation du
jour »). La fiche en tirait un cours/CA « médian historique » de 348×, un prix
juste de 2 019 $ (+1 631 %) et un rendement attendu de +94,6 % par an : trois
chiffres bâtis sur un prix qui n'existait pas à la date. SpaceX pareil, et 85
autres introductions récentes (mesuré sur les 512 paquets publiés).

Deux autres chemins fabriquaient la même chose, plus discrètement :
  · la reconstruction « cours × actions » prend le cours le plus proche à
    45 jours : pour une clôture juste avant la cotation, c'est le PREMIER cours
    d'après (Birkenstock : clôture 30/09/2023, cotée le 11/10) ;
  · les ancres transportent un rapport de cours à ±180 jours : même défaut
    (7 exercices publiés, Birkenstock, Fluence…).

CE QU'IL NE DOIT PAS CASSER

  · la capitalisation PUBLIÉE par la source avant la date d'introduction
    américaine est VRAIE : Kaspi, Super Hi, Public Policy cotaient à Londres ou
    à Hong Kong avant New York (36 exercices publiés) — elle reste ;
  · un cours réel du jour de la clôture ou d'avant (une société passée du gré à
    gré au Nasdaq) reste utilisable ;
  · une société cotée depuis longtemps, ou sans date connue (hors États-Unis :
    la source n'en publie aucune), garde exactement le comportement d'avant.

Les deux collecteurs portent la règle : l'international (Anthropic, SpaceX) et
celui de la SEC (NHP, OMSE, IREN).

Sans réseau. Code de sortie 0 si tout tient, 1 sinon.
    python3 tools/test_intl_avant_cotation.py
"""
import os
import sys
from datetime import datetime, timezone

RACINE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(RACINE, "scripts"))

import fetch_intl_fundamentals as F  # noqa: E402
import fetch_sec_fundamentals as S  # noqa: E402

échecs = []


def exige(quoi, condition, detail=""):
    print("  %-66s %s" % (quoi, "✓" if condition else "✗ " + str(detail)))
    if not condition:
        échecs.append("%s%s" % (quoi, (" — " + str(detail)) if detail else ""))


def _brut(fins, revenus, actions):
    """Les états d'une société, du plus récent au plus ancien, comme la source."""
    return {"resultat": {"datekey": list(reversed(fins)),
                         "revenue": list(reversed(revenus)),
                         "sharesDiluted": list(reversed(actions))},
            "contexte": {"currency": "USD"}}


def _ts(jour):
    return int(datetime.fromisoformat(jour).replace(tzinfo=timezone.utc).timestamp())


def _par_fin(bati):
    return {e["fin"]: e for e in bati["exercices"]}


def _construire(sym, brut, ipo, **kw):
    F.DATES_INTRODUCTION.clear()
    if ipo:
        F.DATES_INTRODUCTION[sym] = ipo
    try:
        return F.construire(brut, symbole=sym, **kw)
    finally:
        F.DATES_INTRODUCTION.clear()


def main():
    print("A. ANTHROPIC — trois exercices clos avant la cotation, aucun cours avant")
    b = _construire("ANT", _brut(["2023-12-31", "2024-12-31", "2025-12-31"],
                                 [41e6, 386e6, 4585e6], [12e9, 12.5e9, 13e9]),
                    "2026-11-19", mcap_usd=1.595e12)
    ex = _par_fin(b)
    exige("A1 · exercice 2025 : capitalisation VIDE (et non celle du jour)",
          ex["2025-12-31"]["mcap_estime"] is None, ex["2025-12-31"]["mcap_estime"])
    exige("A2 · la raison est écrite, avec la date d'introduction",
          ex["2025-12-31"].get("mcap_source") == F.MCAP_AVANT_COTATION % "2026-11-19",
          ex["2025-12-31"].get("mcap_source"))
    exige("A3 · aucun exercice capitalisé, donc aucun coût du capital inventé",
          all(e["mcap_estime"] is None and e.get("wacc") is None for e in b["exercices"]))

    print("B. COTÉE DEPUIS LONGTEMPS — rien ne change")
    b = _construire("AAPL", _brut(["2024-09-28", "2025-09-27"], [391e9, 416e9],
                                  [15.4e9, 15.0e9]),
                    "1980-12-12", mcap_usd=4.0e12)
    ex = _par_fin(b)
    exige("B1 · le dernier exercice garde la capitalisation du jour",
          ex["2025-09-27"]["mcap_estime"] == round(4.0e12), ex["2025-09-27"]["mcap_estime"])

    print("C. SANS DATE CONNUE (hors États-Unis) — rien ne change")
    b = _construire("MC.PA", _brut(["2024-12-31", "2025-12-31"], [84e9, 80e9],
                                   [0.5e9, 0.5e9]),
                    None, mcap_usd=3.0e11)
    ex = _par_fin(b)
    exige("C1 · le dernier exercice garde la capitalisation du jour",
          ex["2025-12-31"]["mcap_estime"] == round(3.0e11), ex["2025-12-31"]["mcap_estime"])

    print("D. BIRKENSTOCK — clôture 12 jours avant la cotation, cours seulement après")
    serie = [[_ts("2023-10-11"), 41.0], [_ts("2024-09-30"), 56.0], [_ts("2024-10-01"), 56.5]]
    b = _construire("BIRK", _brut(["2023-09-30", "2024-09-30"], [1.49e9, 1.8e9],
                                  [188e6, 188e6]),
                    "2023-10-11", cours=serie)
    ex = _par_fin(b)
    exige("D1 · exercice 2023 : pas de capitalisation au premier cours d'APRÈS",
          ex["2023-09-30"]["mcap_estime"] is None, ex["2023-09-30"]["mcap_estime"])
    exige("D2 · exercice 2024, coté : reconstruit au cours de clôture",
          ex["2024-09-30"]["mcap_estime"] == round(56.0 * 188e6), ex["2024-09-30"]["mcap_estime"])

    print("E. PASSÉE DU GRÉ À GRÉ AU NASDAQ — un vrai cours existait à la clôture")
    serie = [[_ts("2024-12-20"), 7.0], [_ts("2025-01-10"), 9.0]]
    b = _construire("UPL", _brut(["2024-12-31"], [50e6], [10e6]), "2025-01-08", cours=serie)
    ex = _par_fin(b)
    exige("E1 · reconstruit au cours du 20/12 (avant), pas à celui du 10/01",
          ex["2024-12-31"]["mcap_estime"] == round(7.0 * 10e6), ex["2024-12-31"]["mcap_estime"])

    print("F. KASPI — capitalisation publiée par la source avant New York (cotée à Londres)")
    origine = F.mcap_par_cloture
    F.mcap_par_cloture = lambda ratios, res: {"2022-12-31": (7.9e9, 8.5e9, None)}
    try:
        b = _construire("KSPI", _brut(["2022-12-31"], [2.2e9], [190e6]), "2024-01-19")
    finally:
        F.mcap_par_cloture = origine
    ex = _par_fin(b)
    exige("F1 · la capitalisation publiée reste (vraie, observée ailleurs)",
          ex["2022-12-31"]["mcap_estime"] == round(7.9e9), ex["2022-12-31"]["mcap_estime"])

    print("G. ANCRE — un rapport de cours lu après la cotation pour une clôture d'avant")
    # Cotée le 01/03/2025 ; exercices clos le 31/12/2024 (avant) et le
    # 31/12/2025 (après). Le dernier porte la capitalisation du jour ; l'ancre à
    # un an tomberait sur le 31/12/2024 et lui prêterait un cours de 2025.
    jour = "2026-01-15"
    b = _construire("NEW", _brut(["2024-12-31", "2025-12-31"], [10e6, 20e6], [5e6, 5e6]),
                    "2025-03-01", mcap_usd=1.0e9,
                    variations={365: 150.0}, jour_marche=jour)
    ex = _par_fin(b)
    exige("G1 · exercice 2024 : l'ancre est effacée",
          ex["2024-12-31"]["mcap_estime"] is None, ex["2024-12-31"]["mcap_estime"])
    exige("G2 · et l'exercice dit pourquoi",
          ex["2024-12-31"].get("mcap_source") == F.MCAP_AVANT_COTATION % "2025-03-01",
          ex["2024-12-31"].get("mcap_source"))
    b = _construire("NEW", _brut(["2024-12-31", "2025-12-31"], [10e6, 20e6], [5e6, 5e6]),
                    "2010-01-01", mcap_usd=1.0e9,
                    variations={365: 150.0}, jour_marche=jour)
    exige("G3 · cotée depuis 2010 : la même ancre reste posée",
          _par_fin(b)["2024-12-31"]["mcap_estime"] is not None)

    print("H. LE CHARGEUR DES DATES")
    origine = F._get
    try:
        F._get = lambda url, **k: {"status": 200, "data": {"data": {
            "ANT": {"ipoDate": "2026-11-19"}, "MSFT": {"ipoDate": "1986-03-13T00:00:00"},
            "X": {"ipoDate": None}, "Y": {}}}}
        d = F.charger_dates_introduction()
        exige("H1 · lit les dates, tronque à la journée, ignore les vides",
              d == {"ANT": "2026-11-19", "MSFT": "1986-03-13"}, d)
        F._get = lambda url, **k: None
        exige("H2 · source muette : aucune date, donc le comportement d'avant",
              F.charger_dates_introduction() == {})
    finally:
        F._get = origine

    controles_sec()

    print()
    if échecs:
        print("ÉCHEC — %d contrôle(s) :" % len(échecs))
        for e in échecs:
            print("  · " + e)
        return 1
    print("VERT — aucune capitalisation avant la cotation, rien d'autre ne bouge")
    return 0


def _faits_sec(annees):
    """Comptes annuels à la forme de `companyfacts` : un 10-K par exercice civil."""
    def pt(a, val):
        return {"start": "%d-01-01" % a, "end": "%d-12-31" % a, "val": val,
                "form": "10-K", "fp": "FY", "filed": "%d-03-01" % (a + 1),
                "accn": "0-%d" % a}
    return {"us-gaap": {
        "Revenues": {"units": {"USD": [pt(a, 1e8 * (a - 2020)) for a in annees]}},
        "NetIncomeLoss": {"units": {"USD": [pt(a, -1e7) for a in annees]}},
        "WeightedAverageNumberOfDilutedSharesOutstanding": {
            "units": {"shares": [pt(a, 1e7) for a in annees]}},
    }}


def _construire_sec(sym, ipo, **kw):
    S.DATES_INTRODUCTION.clear()
    if ipo:
        S.DATES_INTRODUCTION[sym] = ipo
    try:
        return S.construire(_faits_sec([2024, 2025]), symbole=sym, avec_trimestres=False, **kw)
    finally:
        S.DATES_INTRODUCTION.clear()


def controles_sec():
    print("I. COLLECTEUR SEC — même règle (NHP cotée le 22/04/2026, OMSE, IREN)")
    b = _construire_sec("NHP", "2026-04-22", mcap_usd=2.0e9)
    ex = _par_fin(b)
    exige("I1 · exercice 2025 clos avant la cotation : pas de capitalisation du jour",
          ex["2025-12-31"]["mcap_estime"] is None, ex["2025-12-31"]["mcap_estime"])
    exige("I2 · la raison est écrite",
          ex["2025-12-31"].get("mcap_source") == S.MCAP_AVANT_COTATION % "2026-04-22",
          ex["2025-12-31"].get("mcap_source"))
    b = _construire_sec("OLD", "1999-01-01", mcap_usd=2.0e9)
    exige("I3 · cotée depuis 1999 : capitalisation du jour inchangée",
          _par_fin(b)["2025-12-31"]["mcap_estime"] == round(2.0e9),
          _par_fin(b)["2025-12-31"]["mcap_estime"])
    serie = [[_ts("2026-02-10"), 30.0]]
    b = _construire_sec("OMS", "2026-02-01", cours=serie, mcap_usd=5.0e8)
    exige("I4 · clôture 31/12, cotée le 01/02 : pas le cours du 10/02",
          _par_fin(b)["2025-12-31"]["mcap_estime"] is None,
          _par_fin(b)["2025-12-31"]["mcap_estime"])
    b = _construire_sec("ANC", "2025-03-01", mcap_usd=1.0e9,
                        variations={365: 150.0}, jour_marche="2026-01-15")
    exige("I5 · ancre sur la clôture d'avant la cotation : effacée",
          _par_fin(b)["2024-12-31"]["mcap_estime"] is None,
          _par_fin(b)["2024-12-31"]["mcap_estime"])
    # La requête est INTERCEPTÉE : c'est l'en-tête réellement envoyé qu'on lit,
    # pas une constante qui pourrait ne servir à rien.
    vus = []

    class _Reponse:
        headers = {}

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return b'{"data": {"data": {"NHP": {"ipoDate": "2026-04-22"}}}}'

    def _ouvrir(req, timeout=None):
        vus.append((req.full_url, req.get_header("User-agent") or ""))
        return _Reponse()

    origine = S.urllib.request.urlopen
    S.urllib.request.urlopen = _ouvrir
    try:
        d = S.charger_dates_introduction()
    finally:
        S.urllib.request.urlopen = origine
    ua = vus[0][1] if vus else ""
    exige("I6 · le chargeur SEC n'envoie PAS le contact SEC à stockanalysis",
          bool(vus) and "stockanalysis.com" in vus[0][0] and ua and ua != S.UA
          and "@" not in ua, "l'en-tête de contact part chez un tiers")  # jamais sa valeur : journaux publics
    exige("I6b · et lit la réponse", d == {"NHP": "2026-04-22"}, d)
    d = S.lire_dates_introduction({"data": {"data": {"NHP": {"ipoDate": "2026-04-22"}}}})
    exige("I7 · lecture de la réponse du screener", d == {"NHP": "2026-04-22"}, d)


if __name__ == "__main__":
    sys.exit(main())

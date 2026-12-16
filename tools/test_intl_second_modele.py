#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
test_intl_second_modele.py — Le second modèle de noms de stockanalysis est lu,
et il ne déplace RIEN chez les sociétés servies dans le modèle habituel.

CE QU'IL EMPÊCHE DE REVENIR (16/12/2026)

Anthropic — seule sur 21 425 sociétés — est servie avec d'autres noms de champs :
`netIncome`, `netincCompany`, `epsDiluted`, `operatingIncome`,
`totalOperatingExpenses`, `balance_sheet_total_common_shareholders_equity`,
`balance_sheet_long_term_debt`, `cash_flow_statement_depreciation_and_amortization`…
Le collecteur ne connaissait que `netinccmn`, `epsdil`, `opinc`… La fiche montrait :
  · résultat net et BPA VIDES sur trois exercices (publiés : −41,97 Md$ en 2025) ;
  · un résultat d'exploitation RECALCULÉ à −6,56 Md$ au lieu des −8,06 Md$
    publiés (1,5 Md$ d'« autres charges » oubliés : marge −143 % au lieu de −176 %) ;
  · des capitaux propres à −20,7 Md$ au lieu de −50,5 Md$ part du groupe,
    le champ `equity` de ce modèle comptant 29,8 Md$ de minoritaires.

Rejoué le 16/12 sur Toyota, Kaspi, LVMH, Reddit et SpaceX : sorties identiques
au bit près avant et après. Ce test fige les deux propriétés sans réseau.
    python3 tools/test_intl_second_modele.py
"""
import os
import sys

RACINE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(RACINE, "scripts"))

import fetch_intl_fundamentals as F  # noqa: E402

échecs = []


def exige(quoi, condition, detail=""):
    print("  %-66s %s" % (quoi, "✓" if condition else "✗ " + str(detail)))
    if not condition:
        échecs.append(quoi)


FINS = ["2025-12-31", "2024-12-31"]          # du plus récent au plus ancien, comme la source


def _second_modele():
    """Les chiffres d'Anthropic, aux noms du second modèle (valeurs publiées)."""
    return {
        "contexte": {"currency": "USD"},
        "resultat": {
            "datekey": FINS,
            "revenue": [4585e6, 386e6], "grossProfit": [1812e6, -366e6],
            "totalOperatingExpenses": [9872e6, 2614e6], "rnd": [6338e6, 1800e6],
            "sgna": [2034e6, 814e6], "operatingIncome": [-8060e6, -2980e6],
            "netIncome": [-41965e6, -8309e6], "netincCompany": [-41965e6, -8309e6],
            "epsDiluted": [-23.04, -5.43], "sharesDiluted": [1821085000, 1528995000],
            "income_statement_provision_for_income_taxes": [20e6, 1e6],
        },
        "bilan": {
            "datekey": FINS,
            "assets": [24661e6, 9000e6], "equity": [-20736e6, -6927e6],
            "balance_sheet_total_common_shareholders_equity": [-50505e6, -9801e6],
            "minorityinterestbs": [29769e6, 2874e6],
            "balance_sheet_long_term_debt": [41677e6, 14116e6],
            "balance_sheet_goodwill": [154e6, 0.0],
            "balance_sheet_retained_earnings": [-52154e6, -10040e6],
            "cashneq": [17388e6, 3000e6],
        },
        "flux": {
            "datekey": FINS,
            "ncfo": [-2637e6, -5692e6], "capex": [-131e6, -15e6],
            "cash_flow_statement_depreciation_and_amortization": [40e6, 21e6],
            "commonrepurchased": [-149e6, 0.0], "commonissued": [111e6, 5e6],
        },
    }


def _par_fin(b):
    return {e["fin"]: e for e in b["exercices"]}


def main():
    print("A. ANTHROPIC — le second modèle est lu, valeurs publiées")
    ex = _par_fin(F.construire(_second_modele()))["2025-12-31"]
    exige("A1 · résultat net publié (−41,97 Md$)", ex.get("net_income") == -41965e6, ex.get("net_income"))
    exige("A2 · BPA dilué publié (−23,04 $)", ex.get("eps_diluted") == -23.04, ex.get("eps_diluted"))
    exige("A3 · résultat d'exploitation PUBLIÉ (−8,06 Md$), pas recalculé",
          ex.get("operating_income") == -8060e6, ex.get("operating_income"))
    exige("A4 · capitaux propres PART DU GROUPE (−50,5 Md$), pas avec les minoritaires",
          ex.get("equity") == -50505e6, ex.get("equity"))
    exige("A5 · dette à long terme lue (41,7 Md$)", ex.get("lt_debt") == 41677e6, ex.get("lt_debt"))
    exige("A6 · amortissements et rachats lus",
          ex.get("dna") == 40e6 and ex.get("buybacks") == 149e6, (ex.get("dna"), ex.get("buybacks")))

    print("B. MODÈLE HABITUEL — l'ancien nom gagne toujours s'il est présent")
    b = _second_modele()
    b["resultat"]["netinccmn"] = [-1e9, -2e9]
    b["resultat"]["opinc"] = [-5e9, -1e9]
    b["resultat"]["epsdil"] = [-1.0, -2.0]
    b["bilan"]["totalCommonEquity"] = [-3e9, -4e9]
    ex = _par_fin(F.construire(b))["2025-12-31"]
    exige("B1 · `netinccmn` avant `netincCompany`", ex.get("net_income") == -1e9, ex.get("net_income"))
    exige("B2 · `opinc` avant `operatingIncome`", ex.get("operating_income") == -5e9, ex.get("operating_income"))
    exige("B3 · `epsdil` avant `epsDiluted`", ex.get("eps_diluted") == -1.0, ex.get("eps_diluted"))
    exige("B4 · `totalCommonEquity` avant l'alias du second modèle",
          ex.get("equity") == -3e9, ex.get("equity"))
    print("C. LE SECOND MODÈLE NE PRÉCÈDE JAMAIS `equity` PAR ERREUR")
    noms = F.CHAMPS["equity"][1]
    exige("C1 · l'alias part du groupe est AVANT `equity` (sinon minoritaires comptés)",
          noms.index("balance_sheet_total_common_shareholders_equity") < noms.index("equity"))

    print()
    if échecs:
        print("ÉCHEC — %d contrôle(s) : %s" % (len(échecs), " ; ".join(échecs)))
        return 1
    print("VERT — second modèle lu, modèle habituel inchangé")
    return 0


if __name__ == "__main__":
    sys.exit(main())

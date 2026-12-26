#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
test_secteurs_publies.py — L'onglet Secteurs ne dépend plus d'un ordinateur allumé.

CE QU'IL EMPÊCHE DE REVENIR (26/12/2026, « données datées de 141,9 h, bloc secteurs »)
Le cloud calculait `secteurs_mondiaux.js` chaque jour et ne le publiait pas : le
fichier manquait au manifeste. Seul le Mac le mettait en ligne ; Mac arrêté du 22 au
26/12, l'onglet est resté au 20/12. Le passage du 21/12, lui, avait été annulé par
GitHub à 120 min : rien de publié, et la sentinelle l'avait compté comme un passage.

  A. le fichier est au manifeste, produit par un job public, et rangé dans `cache/`
     malgré son poids (contre-épreuve : un voisin aussi lourd part en pièce jointe) ;
  B. un index qui a perdu ou vieilli sa date la retrouve au passage suivant ;
  C. le budget d'un passage écourte les collecteurs au lieu de tout perdre, et les
     calculs rapides partent en tête ;
  D. un passage annulé n'empêche pas la relance ; un passage abouti, si.

Lancer : python3 tools/test_secteurs_publies.py   (aucun accès réseau)
"""
import json
import os
import sys
import tempfile
import time
from datetime import datetime, timezone

ICI = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ICI)
import index_fraicheur  # noqa: E402
import run_jobs as rj  # noqa: E402
import sentinelle_publique as sp  # noqa: E402

FICHIER = "secteurs_mondiaux.js"
echecs = []


def verifie(quoi, obtenu, attendu):
    ok = obtenu == attendu
    print("  %s %s" % ("✓" if ok else "✗", quoi) + ("" if ok else " : %r au lieu de %r" % (obtenu, attendu)))
    if not ok:
        echecs.append(quoi)


# ── A. publié, et au bon endroit ─────────────────────────────────────────────
manifeste = open(rj.MANIFEST, encoding="utf-8").read().split()
jobs = json.load(open(rj.JOBS, encoding="utf-8"))["jobs"]
verifie("A. au manifeste de publication", FICHIER in manifeste, True)
verifie("A. produit par un job public quotidien",
        [(j["category"], j["cadence"]) for j in jobs if FICHIER in (j.get("outputs") or [])],
        [("public", "daily")])
with tempfile.TemporaryDirectory() as tmp:
    rj.CACHE_DIR, rj.CACHE_OUT, rj.RELEASE_OUT = (os.path.join(tmp, d) for d in ("src", "cache", "release"))
    for d in (rj.CACHE_DIR, rj.CACHE_OUT, rj.RELEASE_OUT):
        os.makedirs(d)
    corps = '{"genere_le":"%s","x":"' + "a" * (rj.GIT_SIZE_LIMIT + 300_000) + '"};'
    for nom in (FICHIER, "voisin_lourd.js"):
        with open(os.path.join(rj.CACHE_DIR, nom), "w") as f:
            f.write("window.__X__=" + corps % "2026-12-25T12:23:47Z")
    petits, gros = rj.collect([FICHIER, "voisin_lourd.js"])[:2]
    verifie("A. versionné dans cache/ malgré 1,3 Mo", petits, [FICHIER])
    verifie("A. contre-épreuve : un voisin aussi lourd part en pièce jointe", gros, ["voisin_lourd.js"])

    # ── B. l'index se répare seul ────────────────────────────────────────────
    index = os.path.join(rj.CACHE_OUT, "_fichiers.json")
    for cas, ancien in (("date perdue", {}), ("date effacée par une autre cadence", {FICHIER: "2026-10-01T09:53:49Z"})):
        json.dump(ancien, open(index, "w"))
        # `seulement` = ce qu'a produit un passage de 5 minutes : pas les secteurs.
        index_fraicheur.ecrire(index, [rj.CACHE_OUT], "2026-12-26T09:00:00Z", {"autre.js"})
        verifie("B. " + cas + " → date du contenu", json.load(open(index)).get(FICHIER), "2026-12-25T12:23:47Z")

# ── C. le budget ─────────────────────────────────────────────────────────────
t = 1_000_000.0
verifie("C. loin de l'échéance : plafond entier", rj.temps_accorde(4200, t + 6000, t), 4200)
verifie("C. près de l'échéance : écourté", rj.temps_accorde(4200, t + 900, t), 900)
verifie("C. budget épuisé : pas lancé", rj.temps_accorde(4200, t + 5, t), 0)
verifie("C. cadence sans budget : inchangée", rj.temps_accorde(480, None, t), 480)
verifie("C. le budget laisse 20 min avant l'annulation à 120 min",
        {b: s <= 100 * 60 for b, s in rj.BUDGET_PASSAGE_S.items()}, {"6h": True, "daily": True, "weekly": True})
verifie("C. calculs rapides en tête, ordre des autres gardé",
        [j["id"] for j in rj.rapides_d_abord([{"id": i} for i in ("intlfunda", "secfunda", "secteursmondiaux", "b")])],
        ["secteursmondiaux", "intlfunda", "secfunda", "b"])
verifie("C. les noms rapides existent dans l'inventaire", set(rj.RAPIDES) <= {j["id"] for j in jobs}, True)

# ── D. la relance ────────────────────────────────────────────────────────────
maintenant = datetime(2026, 12, 21, 17, 0, tzinfo=timezone.utc).timestamp()


def relances(conclusion):
    envoyes = []

    def faux(methode, chemin, corps=None):
        if methode == "POST":
            envoyes.append(chemin)
            return {}
        return {"workflow_runs": [
            {"status": "completed", "conclusion": conclusion, "created_at": "2026-12-21T12:13:49Z"},
            {"status": "completed", "conclusion": "success", "created_at": "2026-12-20T10:20:41Z"}]}
    vrai, sp.github = sp.github, faux
    try:
        sp.rattraper({"daily"}, {}, maintenant)
    finally:
        sp.github = vrai
    return len(envoyes)


verifie("D. passage du jour annulé → relancé", relances("cancelled"), 1)
verifie("D. passage du jour abouti → pas de relance", relances("success"), 0)

print("\n%s" % ("TOUT EST BON" if not echecs else "%d ÉCHEC(S)" % len(echecs)))
sys.exit(1 if echecs else 0)

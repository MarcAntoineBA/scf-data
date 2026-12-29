#!/usr/bin/env python3
"""build_kalshi_snapshot.py — l'instantané Kalshi que lit l'onglet Prediction Markets.

POURQUOI CE FICHIER EXISTE
--------------------------
La page annonce deux places et n'en montrait qu'une : les 356 marchés du tableau
venaient tous de Polymarket. Kalshi était pourtant collecté, mais nulle part lu.

Ce script réduit la collecte Kalshi (8 800 marchés, 6,3 Mo) à ce que le tableau
peut réellement afficher (~340 lignes, ~480 Ko) et l'écrit au format que la page
attend déjà pour Polymarket — mêmes noms de champs, même forme d'historique.

IL EST LA SEULE SOURCE DE VÉRITÉ, ET IL VIT DÉSORMAIS DANS LE CLOUD (29/12/2026).
Il était rejoué toutes les heures par un script du Mac, ~/refresh_kalshi.sh. Ce
script a disparu et l'instantané est resté au 22 octobre pendant deux mois, sans une
alerte, pendant que la collecte continuait. Il est maintenant appelé par
fetch_kalshi.py à la fin de CHAQUE collecte : pas de données neuves sans instantané
neuf, et aucun ordinateur personnel dans la chaîne. Le rendu de la page l'appelle
encore ; sans données sous la main, il laisse l'instantané en place.

CE QUI EST RETENU — trois conditions déclarées, aucune approximation :
  1. un prix MILIEU DE CARNET existe (carnet à deux côtés) : sans les deux
     côtés il n'y a pas de probabilité, seulement un dernier échange ;
  2. au moins 50 000 contrats échangés (le 88ᵉ centile) : le seuil qui ramène
     8 800 marchés à ~340 ÉVÉNEMENTS, l'ordre de grandeur exact des 356 de
     Polymarket — aucune des deux places n'écrase l'autre dans le tableau ;
  3. plus de 24 h avant l'échéance : sous un jour, un prix converge
     MÉCANIQUEMENT vers 0 ou 1 et son mouvement n'apprend rien.

LE REGROUPEMENT. Kalshi publie chaque ISSUE comme un marché distinct portant le
titre de l'événement : « BTC price on Jan 1, 2027? » apparaît trois fois. On
regroupe donc par `event_ticker` — l'identifiant que Kalshi donne lui-même à
l'événement, plus sûr qu'un rapprochement par ressemblance de titre — puis on
retient l'issue la plus probable, comme le tableau le fait déjà pour Polymarket.

CE QU'ON NE FABRIQUE PAS
  · Δ 7 j et historique 30 jours : la collecte garde une fenêtre GLISSANTE de
    72 points horaires, soit trois jours. Au-delà, il n'y a rien à lire — et on
    ne reconstruit pas un passé qu'on n'a pas observé. Les champs restent nuls,
    la page affiche « — » et dit pourquoi.
  · le volume : il est en CONTRATS chez Kalshi, en DOLLARS chez Polymarket. On
    le transmet tel quel ; c'est la page qui écrit l'unité en toutes lettres
    pour que les deux colonnes ne se confondent jamais.

Sortie : prediction_markets_kalshi.js  →  window.__PM_KALSHI__
Code de sortie 0 même sans source (la page retombe alors sur Polymarket seul).
"""
import json
import os
import sys
from datetime import datetime, timezone

# Même dossier que tous les collecteurs : c'est là que l'orchestrateur du cloud vient
# prendre les fichiers à publier, et là que le Mac dépose ceux qu'il rapatrie.
CACHE = os.environ.get("SCF_CACHE_DIR") or os.path.expanduser(
    "~/Library/Caches/site_crypto_finance")
SORTIE = os.path.join(CACHE, "prediction_markets_kalshi.js")

# 50 000 contrats = le 88ᵉ centile des volumes Kalshi. Mesuré : ce seuil laisse
# passer 339 ÉVÉNEMENTS, l'ordre de grandeur exact des 356 de Polymarket. Le
# premier réglage (200 000) n'en gardait que 151 — Kalshi se retrouvait deux
# fois moins présent que sa voisine dans un tableau censé montrer les deux.
SEUIL_VOLUME = 50_000      # contrats échangés
JOURS_MINI = 1.0           # au-delà de la convergence mécanique
HIST_POINTS = 32           # points gardés par courbe (la collecte en tient 72)
ISSUES_MAX = 12            # issues détaillées dans le tiroir, comme Polymarket

# Kalshi range ses marchés dans SA taxonomie. On ne la traduit que là où la
# correspondance est certaine. « Politics » mêle législation intérieure et
# géopolitique, que la page sépare ; « Climate and Weather » et « Health » n'ont
# pas d'équivalent. Ces trois-là gardent donc leur propre pastille, déclarée
# côté page. Ranger « le SAVE Act devient-il loi ? » sous « Géopolitique » aurait
# été une étiquette inventée — précisément ce que cette page refuse ailleurs.
CATEGORIES = {
    "Elections": "elections",
    "Crypto": "crypto",
    "Economics": "macro",
    "Financials": "markets",
    "Commodities": "markets",
    "Companies": "markets",
    "Science and Technology": "tech",
    "World": "geo",
    "Politics": "politique",
    "Climate and Weather": "climat",
    "Health": "sante",
    "AI": "ai",                # 29/12/2026 : nouvelles catégories chez Kalshi
    "Business": "markets",     # une société, comme « Companies »
}

# « Yes »/« No » sur un contrat binaire ne nomment rien : la page masque déjà ces
# libellés-là côté Polymarket (où ils valent « Oui »/« Non »). On s'aligne, pour
# que la même règle d'affichage s'applique aux deux places.
LIBELLES = {"yes": "Oui", "no": "Non"}


def lire(nom):
    chemin = os.path.join(CACHE, nom)
    if not os.path.exists(chemin):
        return None
    try:
        with open(chemin, encoding="utf-8") as f:
            return json.load(f)
    except (ValueError, OSError):
        return None


def horodatage(txt):
    """ISO → secondes Unix. Les points de série sont écrits sans fuseau, en UTC."""
    if not txt:
        return None
    t = txt.replace("Z", "+00:00")
    try:
        d = datetime.fromisoformat(t)
    except ValueError:
        return None
    if d.tzinfo is None:
        d = d.replace(tzinfo=timezone.utc)
    return int(d.timestamp())


def courbe(series, ticker):
    """Historique d'un contrat, au FORMAT DE LA PAGE : [[unix, prob], …].

    Sous-échantillonné à HIST_POINTS points en gardant TOUJOURS le dernier :
    c'est celui que la vignette raccorde au pourcentage écrit à côté d'elle, et
    le perdre ferait finir la courbe ailleurs que sur le chiffre affiché."""
    pts = series.get(ticker) if series else None
    if not pts or len(pts) < 2:
        return None
    if len(pts) > HIST_POINTS:
        pas = len(pts) / float(HIST_POINTS)
        gardes = [pts[int(i * pas)] for i in range(HIST_POINTS - 1)]
        gardes.append(pts[-1])
        pts = gardes
    out = []
    for p in pts:
        ts = horodatage(p[0])
        if ts is not None and p[1] is not None:
            out.append([ts, round(float(p[1]), 4)])
    return out if len(out) >= 2 else None


def variation(hist, secondes, tolerance=10800):
    """Δ mesuré sur l'historique réel, jamais extrapolé.

    On cherche le point le plus proche de « il y a N secondes » ; s'il n'en
    existe aucun dans la tolérance (3 h), la fenêtre demandée n'est pas couverte
    et le Δ reste NUL. Un Δ 24 h calculé sur 9 h de données serait un chiffre
    faux portant une étiquette juste."""
    if not hist or len(hist) < 2:
        return None
    fin_t, fin_p = hist[-1]
    cible = fin_t - secondes
    if hist[0][0] > cible + tolerance:
        return None
    best, ecart = None, None
    for ts, p in hist:
        d = abs(ts - cible)
        if ecart is None or d < ecart:
            best, ecart = p, d
    if best is None or ecart is None or ecart > tolerance:
        return None
    return round(fin_p - best, 4)


def palier(ecart):
    """Palier de liquidité lu sur l'ÉCART DU CARNET.

    Kalshi ne publie pas de profondeur en dollars comme Polymarket : la mesure
    est différente, donc la page l'affiche différemment (elle écrit l'écart) —
    mais les trois paliers restent comparables d'une place à l'autre."""
    if ecart is None:
        return "low"
    if ecart <= 0.01:
        return "high"
    if ecart <= 0.03:
        return "mid"
    return "low"


def construire():
    plein = lire("kalshi_cache.json") or lire("kalshi_cache_light.json")
    if not plein or not plein.get("marches"):
        return None
    series = (lire("kalshi_series.json") or {}).get("series") or {}
    marches = plein["marches"]

    retenus = [
        m for m in marches
        if m.get("prob_mid") is not None
        and (m.get("volume_total") or 0) >= SEUIL_VOLUME
        and (m.get("jours_avant_echeance") or 0) >= JOURS_MINI
        and m.get("statut", "active") == "active"
    ]

    # Regroupement par événement. `event_ticker` est absent de l'instantané
    # allégé : on retombe alors sur le titre, qui joue le même rôle chez Kalshi.
    groupes = {}
    for m in retenus:
        cle = m.get("event_ticker") or m.get("titre")
        groupes.setdefault(cle, []).append(m)

    entrees = []
    for cle, g in groupes.items():
        g.sort(key=lambda x: -(x.get("prob_mid") or 0))
        tete = g[0]
        hist = courbe(series, tete.get("ticker"))
        serie = tete.get("serie") or str(tete.get("ticker", "")).split("-")[0]
        lab = str(tete.get("sous_titre") or "").strip()
        lab = LIBELLES.get(lab.lower(), lab) or None

        issues = []
        for m in g[:ISSUES_MAX]:
            sl = str(m.get("sous_titre") or "").strip()
            issues.append({
                "label": LIBELLES.get(sl.lower(), sl) or m.get("titre"),
                "prob": m.get("prob_mid"),
                "volume": m.get("volume_total"),
            })

        entrees.append({
            "id": "k:" + str(tete.get("ticker")),
            "ticker": tete.get("ticker"),
            "event_ticker": tete.get("event_ticker"),
            "question": tete.get("titre"),
            "url": "https://kalshi.com/markets/" + str(serie).lower(),
            "prob": tete.get("prob_mid"),
            "prob_label": lab,
            "delta_24h": variation(hist, 86400),
            "delta_7d": variation(hist, 7 * 86400),
            "delta_30d": None,
            "history": hist,
            "hist_points": len(hist) if hist else 0,
            "volume": sum((m.get("volume_total") or 0) for m in g),
            "volume_24h": sum((m.get("volume_24h") or 0) for m in g) or None,
            "ecart_carnet": tete.get("ecart_carnet"),
            "profondeur": (tete.get("profondeur_bid") or 0) + (tete.get("profondeur_ask") or 0) or None,
            "interet_ouvert": tete.get("interet_ouvert"),
            "sources_reglement": tete.get("sources_reglement") or None,
            "liquidity_tier": palier(tete.get("ecart_carnet")),
            "end_date": tete.get("echeance"),
            "category": CATEGORIES.get(tete.get("categorie")),
            "categorie_source": tete.get("categorie"),
            "markets": issues if len(g) > 1 else None,
            "n_markets": len(g),
            "is_multi": len(g) > 1,
            "source": "kalshi",
        })

    entrees.sort(key=lambda e: -(e["volume"] or 0))

    # Étendue RÉELLE de l'historique disponible, en heures. La page s'en sert
    # pour nommer la fenêtre de ses vignettes au lieu de laisser croire qu'elles
    # couvrent trente jours comme celles de Polymarket.
    etendue = 0
    for e in entrees:
        if e["history"]:
            etendue = max(etendue, (e["history"][-1][0] - e["history"][0][0]) / 3600.0)

    return {
        "generated_at": plein.get("generated_at"),
        "built_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "source": plein.get("source"),
        "seuil_volume": SEUIL_VOLUME,
        "n_source": len(marches),
        "hist_heures": round(etendue, 1),
        "entries": entrees,
    }


def main():
    out = construire()
    if out is None:
        print("kalshi: pas de source lisible, instantané inchangé", file=sys.stderr)
        return 0
    # Jamais du vide par-dessus du bon : aucun marché retenu = collecte abîmée.
    if not out["entries"]:
        print("kalshi: aucun marché retenu, instantané inchangé", file=sys.stderr)
        return 0
    txt = "window.__PM_KALSHI__=" + json.dumps(
        out, ensure_ascii=False, separators=(",", ":")) + ";\n"
    # Écriture atomique : la page peut être servie pendant qu'on écrit, et un
    # fichier à moitié écrit casserait le tableau au lieu de le laisser tel quel.
    tmp = SORTIE + ".part"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(txt)
    os.replace(tmp, SORTIE)
    n_hist = sum(1 for e in out["entries"] if e["history"])
    n_d24 = sum(1 for e in out["entries"] if e["delta_24h"] is not None)
    print("kalshi: %d marchés sur %d · %d avec historique (%.0f h) · %d avec Δ24h · %d Ko"
          % (len(out["entries"]), out["n_source"], n_hist, out["hist_heures"],
             n_d24, len(txt) // 1024))
    return 0


if __name__ == "__main__":
    sys.exit(main())

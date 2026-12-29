#!/usr/bin/env python3
"""PLACE PRINCIPALE des sociétés européennes de l'univers (2026-12-29).

POURQUOI. L'univers européen vient d'un tri de Yahoo où la même société sort sur dix
places. Le dédoublonnage par NOM gardait la première venue, souvent Vienne ou Varsovie :
88 des 100 bulles d'Europe suivaient une place secondaire presque sans échanges.
Constaté le 29/12/2026 : Siemens lu à Varsovie (dernier échange le 18/12), SAP à Varsovie
(23/12), Intesa à Zurich (03/12) ; Allianz à −0,02 % le jour où elle gagnait 0,70 % à
Francfort. La capitalisation restait juste, la variation du jour non.

RÈGLE. Parmi les lignes européennes de la MÊME société (même nombre total d'actions, à
3 % près), garder celle où il s'échange le plus d'argent. On ne change que si elle en
échange au moins 3 fois plus : jamais d'aller-retour entre deux places comparables.
Une ligne vérifiée n'est relue qu'après 90 jours (`pv`).

Appelé par fetch_new_listings.py. À la main :
  python3 places_principales.py            → montre, n'écrit rien
  python3 places_principales.py --ecrire   → écrit (sauvegarde avant)
Garde : scripts/test_places_principales.py --mutants
"""
import os
import json, os, re, shutil, sys, time, unicodedata, urllib.parse
from datetime import date, timedelta

PLACES = {"AS", "PA", "DE", "MI", "MC", "CO", "ST", "HE", "OL", "BR", "LS", "L", "SW", "VI", "WA", "IR", "PR", "AT"}
MAISON = {"Netherlands": "AS", "France": "PA", "Germany": "DE", "Switzerland": "SW", "United Kingdom": "L",
          "Spain": "MC", "Italy": "MI", "Sweden": "ST", "Denmark": "CO", "Finland": "HE", "Norway": "OL",
          "Belgium": "BR", "Portugal": "LS", "Austria": "VI", "Ireland": "IR", "Poland": "WA"}
MEME_SOCIETE = 0.03     # écart de nombre total d'actions
GAIN_MIN = 3.0          # argent échangé : ne changer que pour une place bien plus active
RELECTURE_J = 90
CENTIMES = ("GBp", "GBX")
SECONDE_LIGNE = re.compile(r"\b2\.\s*LINIE\b", re.I)


def suffixe(t):
    return t.rsplit(".", 1)[-1] if "." in t else ""


def choisir(actuelle, candidates):
    """Ligne à retenir. Chaque ligne : {t, total, echange (USD/jour), nom, ccy}."""
    ref = actuelle.get("total")
    if not ref:
        return actuelle
    # « 2. Linie » de Zurich : même titre, mais Yahoo lui prête un total un peu différent
    tol = 0.15 if SECONDE_LIGNE.search(actuelle.get("nom") or "") else MEME_SOCIETE
    bonnes = [c for c in candidates
              if suffixe(c["t"]) in PLACES and c.get("total") and c.get("echange")
              and not SECONDE_LIGNE.search(c.get("nom") or "")
              and abs(c["total"] / ref - 1) <= tol]
    if not bonnes:
        return actuelle
    m = max(bonnes, key=lambda c: c["echange"])
    if m["t"] == actuelle["t"] or m["echange"] < GAIN_MIN * (actuelle.get("echange") or 0):
        return actuelle
    return m


def ligne(q, fx):
    """Cotation Yahoo v7 → {t, total, echange, nom, ccy, prix}."""
    prix, capi, dev = q.get("regularMarketPrice"), q.get("marketCap"), q.get("currency")
    if not prix or not capi or not dev:
        return None
    u = prix / 100 if dev in CENTIMES else prix
    taux = fx.get("GBP" if dev in CENTIMES else dev)
    vol = max(q.get("averageDailyVolume3Month") or 0, q.get("averageDailyVolume10Day") or 0)
    return {"t": q["symbol"], "total": capi / u, "echange": vol * u * taux if taux else None,
            "nom": q.get("longName") or q.get("shortName") or "", "ccy": dev, "prix": prix}


def coter(session, crumb, tickers, fx):
    out = {}
    for i in range(0, len(tickers), 80):
        r = session.get("https://query1.finance.yahoo.com/v7/finance/quote?crumb=" + urllib.parse.quote(crumb)
                        + "&symbols=" + urllib.parse.quote(",".join(tickers[i:i + 80])), timeout=25)
        r.raise_for_status()
        for q in r.json()["quoteResponse"]["result"]:
            l = ligne(q, fx)
            if l:
                out[q["symbol"]] = l
        time.sleep(0.5)
    return out


def requetes(nom, ticker):
    """Du plus précis au plus court : Yahoo ne trouve rien pour « Banco Santander, S.A. »
    ni « Industria de Diseño Textil, S.A. », mais trouve « Banco Santander » et « ITX »."""
    n = re.sub(r"\b2\.\s*LINIE\b", "", nom, flags=re.I).strip()
    nu = unicodedata.normalize("NFKD", n).encode("ascii", "ignore").decode()
    nu = re.sub(r"\b(S\.?A\.?|N\.?V\.?|SE|AG|PLC|SPA|S\.p\.A\.?|Aktiengesellschaft|Societe anonyme)(?=\W|$)", " ", nu, flags=re.I)
    mots = re.sub(r"[^A-Za-z0-9& ]+", " ", nu).split()
    out = [n, " ".join(mots[:3]), " ".join(mots[:2]), ticker.split(".")[0]]
    return list(dict.fromkeys(x for x in out if len(x) > 1))


def chercher(session, nom):
    """Symboles européens que Yahoo propose pour ce nom."""
    r = session.get("https://query1.finance.yahoo.com/v1/finance/search?quotesCount=20&newsCount=0&q="
                    + urllib.parse.quote(nom), timeout=20)
    r.raise_for_status()
    return [q["symbol"] for q in r.json().get("quotes", [])
            if q.get("quoteType") == "EQUITY" and suffixe(q.get("symbol", "")) in PLACES]


def migrer(uni, fx, session, crumb, log, maxi=400):
    """Remplace les lignes secondaires de la zone Europe. Retourne {ancien: nouveau}."""
    pool = uni["eu"]["pool"]
    limite = (date.today() - timedelta(days=RELECTURE_J)).isoformat()
    a_voir = [r for r in pool if (r.get("pv") or "") < limite][:maxi]
    if not a_voir or session is None:
        return {}
    q = coter(session, crumb, [r["t"] for r in a_voir], fx)
    trouves, rates = {}, 0
    for r in a_voir:
        l = q.get(r["t"])
        if not l:
            continue
        syms = set()
        for n in requetes(l["nom"] or r.get("n") or r["t"], r["t"]):
            try:
                syms.update(chercher(session, n))
                rates = 0
            except Exception as e:
                rates += 1
                log(f"  places : {r['t']} {type(e).__name__}")
            time.sleep(0.35)
            if len({suffixe(x) for x in syms}) >= 5:      # assez de places vues
                break
        # Hermès : la recherche ne rend que RMS.VI ; même racine, place du pays → RMS.PA
        if r.get("pays") in MAISON:
            syms |= {x.rsplit(".", 1)[0] + "." + MAISON[r["pays"]] for x in syms | {r["t"]}}
        trouves[r["t"]] = syms
        if rates >= 5:
            log("  places : source refusée, suite au prochain passage")
            break
    q.update(coter(session, crumb, sorted({s for v in trouves.values() for s in v} - set(q)), fx))
    change = {}
    for r in a_voir:
        if r["t"] not in trouves:
            continue
        # les autres lignes déjà au vivier (même site) sont candidates aussi
        freres = {x["t"] for x in pool if x.get("d") and x.get("d") == r.get("d")}
        moi = dict(q[r["t"]], nom=r["n"] if SECONDE_LIGNE.search(r.get("n") or "") else q[r["t"]]["nom"])
        c = choisir(moi, [q[s] for s in trouves[r["t"]] | freres | {r["t"]} if s in q])
        r["pv"] = date.today().isoformat()
        if c["t"] != r["t"]:
            change[r["t"]] = c["t"]
            r["_vers"] = c
    vus, uniques = {}, []
    for r in pool:
        c = r.pop("_vers", None)
        if c:
            log(f"  places : {r['t']} → {c['t']} ({r.get('n')})")
            r["t"], r["ccy"] = c["t"], c["ccy"]
            if r.get("n") in change or SECONDE_LIGNE.search(r.get("n") or ""):   # « NESR.DE » en guise de nom
                r["n"] = c["nom"]
        if r["t"] in vus:                       # deux lignes ramenées à la même place
            autre = vus[r["t"]]
            for k, v in r.items():              # la fiche gardée complète ses cases vides
                if autre.get(k) in (None, "", "—") and v not in (None, "", "—"):
                    autre[k] = v
            log(f"  places : {r['t']} en double, une seule gardée")
            continue
        vus[r["t"]] = r
        uniques.append(r)
    uni["eu"]["pool"] = uniques
    return change


def reporter_logos(change, site=os.path.expanduser("~/Desktop/Site_Crypto_Finance"), log=print):
    """La même société garde son logo sous son nouveau symbole."""
    d = os.path.join(site, "stock_logos")
    man_p = os.path.join(site, "stock_logos_manifest.js")
    txt = open(man_p).read()
    man = json.loads(txt.split("=", 1)[1].strip().rstrip(";"))
    n = 0
    for a, b in change.items():
        pa, pb = (os.path.join(d, x.replace(".", "_") + ".png") for x in (a, b))
        if not os.path.exists(pb) and os.path.exists(pa):
            shutil.copyfile(pa, pb)
            n += 1
        if os.path.exists(pb):
            man[b] = 1
    with open(man_p + ".tmp", "w") as f:
        f.write("window.__STOCK_LOGOS__=" + json.dumps(man, separators=(",", ":")) + ";\n")
    os.replace(man_p + ".tmp", man_p)
    log(f"  places : {n} logos reportés")


if __name__ == "__main__":
    ici = os.path.dirname(os.path.abspath(__file__))
    sys.path.insert(0, ici)
    import fetch_new_listings as F
    p = os.path.join(ici, "stock_universe.json")
    uni = json.load(open(p))
    fx = F.fetch_fx() if hasattr(F, "fetch_fx") else F.load_fx()
    ch = migrer(uni, fx, *F.yahoo_session(), print)
    print(len(ch), "changements,", len(uni["eu"]["pool"]), "sociétés")
    if "--ecrire" in sys.argv and ch:
        F.write_universe(uni)
        reporter_logos(ch)

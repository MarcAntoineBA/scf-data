#!/usr/bin/env python3
"""NOMBRE D'ACTIONS DE L'UNIVERS — tenu à jour, avec deux preuves (2026-12-29).

POURQUOI. Les bulles d'actions calculent capi = nombre d'actions × prix en direct.
Le nombre d'actions (`so`, stock_universe.json) était écrit une fois, à l'entrée du
titre, puis plus jamais relu. Deux conséquences constatées le 29/12/2026 :
  • une division d'actions divise le prix mais pas `so` : KLA (÷10 le 12/06),
    CrowdStrike (÷4), Amphenol (÷2) et Sandisk (÷8) pesaient 2 à 10 fois trop peu
    et avaient DISPARU du Top 100 américain ;
  • Yahoo `sharesOutstanding` ne compte que la catégorie cotée : SpaceX à 1 170 Md$
    au lieu de 2 098, Anthropic à 1 192 au lieu de 2 061, Dell à 116 au lieu de 223.

LE TOTAL vient de capi ÷ prix (toutes catégories, une requête pour 80 titres). Mais
Yahoo se trompe aussi (LIC compté avant sa division, COSCO sans ses actions A, Lindt
avec ses bons de participation au prix de l'action) : au-delà de 4 % d'écart, on ne
change rien sans une DEUXIÈME preuve — le dernier bilan, corrigé des divisions
survenues depuis. Sans preuve : ancienne valeur gardée et « [À VÉRIFIER] » au journal.

Appelé par fetch_new_listings.py à chaque passage. À la main :
  python3 actions_circulation.py            → montre, n'écrit rien
  python3 actions_circulation.py --ecrire   → écrit (sauvegarde avant)
Garde : scripts/test_actions_circulation.py --mutants
"""
import sys, time, urllib.parse
from datetime import date

DERIVE = 0.04          # en dessous : rachats, stock-options → on suit Yahoo
ACCORD_BILAN = 0.10    # total Yahoo et bilan (corrigé) jugés d'accord
MAX_CATEGORIES = 5.0   # Symbotic : 4,7 fois la part cotée ; Lindt (8,1) est une erreur
MAX_EMISSION = 1.15    # augmentation de capital postérieure au dernier bilan
CENTIMES = ("GBp", "GBX", "ZAc", "ILA")   # prix en centièmes, capi en unités


def decider(ancien, total, cote=None, bilan=None, divisions=()):
    """(nombre retenu, raison).

    ancien    : `so` de l'univers        total : capi ÷ prix chez Yahoo
    cote      : actions de la seule catégorie cotée
    bilan     : (jour ISO, actions au dernier bilan) ou None
    divisions : [(jour ISO, rapport)], ex. ("2026-06-12", 10.0)"""
    if not total or total <= 0:
        return ancien, "source muette"
    if not ancien:
        return total, "premier relevé"
    r = total / ancien
    if abs(r - 1) <= DERIVE:
        return total, "dérive"
    b = None
    if bilan and bilan[1]:
        b = float(bilan[1])
        for jour, rapport in divisions:
            if jour > bilan[0]:
                b *= rapport
    if b:
        ecart_total, ecart_ancien = abs(total / b - 1), abs(ancien / b - 1)
        # Baisse que le bilan ne montre pas : l'ancien chiffre lui ressemble plus.
        if total < ancien and ecart_ancien < ecart_total and ecart_ancien <= ACCORD_BILAN:
            return ancien, "le bilan confirme l'ancien chiffre"
        if ecart_total <= ACCORD_BILAN:
            return total, "confirmé par le bilan"
        # Yahoo récrit parfois les anciens bilans après une division (Iluvatar, ×3 le 15/09).
        if total > ancien and abs(total / bilan[1] - 1) <= ACCORD_BILAN:
            return total, "confirmé par le bilan récrit"
        # Émissions successives : le bilan montait déjà, le total continue (IonQ, Archer).
        if 1.02 * ancien < b < total <= 1.25 * b and r <= 1.5:
            return total, "émissions successives"
        # Division ET actions gratuites le même jour (Bosch : 5 × 4 = 20) : Yahoo ne
        # publie que la division. On exige un multiple entier de celle-ci.
        n = total / bilan[1]
        for jour, rapport in divisions:
            if (jour > bilan[0] and rapport >= 2 and abs(n - round(n)) <= 0.005 * n
                    and round(n) % round(rapport) == 0):
                return total, "division et actions gratuites"
    if total > ancien:
        if cote and abs(cote / ancien - 1) <= 0.05 and r <= MAX_CATEGORIES:
            return total, "autres catégories d'actions"
        if r <= MAX_EMISSION:
            return total, "émission récente"
    return ancien, "à vérifier"


def lire_yahoo(session, crumb, tickers, log):
    """{ticker: {total, cote, prix, ccy}} — lots de 80, un lot raté est ignoré."""
    out = {}
    for i in range(0, len(tickers), 80):
        lot = tickers[i:i + 80]
        u = ("https://query1.finance.yahoo.com/v7/finance/quote?crumb="
             + urllib.parse.quote(crumb) + "&symbols=" + urllib.parse.quote(",".join(lot)))
        try:
            r = session.get(u, timeout=25)
            if r.status_code != 200:
                log(f"  actions : lot {i // 80 + 1} HTTP {r.status_code} — ignoré")
                continue
            for q in r.json()["quoteResponse"]["result"]:
                capi, prix = q.get("marketCap"), q.get("regularMarketPrice")
                if not capi or not prix:
                    continue
                total = capi / prix * (100 if q.get("currency") in CENTIMES else 1)
                out[q["symbol"]] = {"total": int(round(total)), "prix": prix,
                                    "cote": q.get("sharesOutstanding"), "ccy": q.get("currency")}
        except Exception as e:
            log(f"  actions : lot {i // 80 + 1} {type(e).__name__} — ignoré")
        time.sleep(0.5)
    return out


def lire_preuves(ticker, session):
    """(bilan, divisions) d'un titre dont le nombre d'actions a bougé."""
    import yfinance as yf
    t = yf.Ticker(ticker, session=session) if session is not None else yf.Ticker(ticker)
    bilan, divisions = None, []
    try:
        s = t.quarterly_balance_sheet.loc["Ordinary Shares Number"].dropna()
        bilan = (s.index[0].date().isoformat(), int(s.iloc[0]))
    except Exception:
        pass
    try:
        divisions = [(j.date().isoformat(), float(v)) for j, v in t.splits.items() if v and v > 0]
    except Exception:
        pass
    return bilan, divisions


def rafraichir(uni, fx, session, crumb, log, preuves=lire_preuves, lecture=lire_yahoo):
    """Met `so` et `mc0` à jour dans `uni`. Retourne le nombre de fiches changées."""
    if session is None or not crumb:
        log("  actions : session Yahoo indisponible — nombres d'actions inchangés")
        return 0
    fiches = [r for blk in uni.values() for r in blk.get("pool", [])]
    lus = lecture(session, crumb, [r["t"] for r in fiches], log)
    if len(lus) < 0.5 * len(fiches):
        log(f"  actions : {len(lus)}/{len(fiches)} titres lus — trop peu, rien n'est changé")
        return 0
    changees = 0
    for r in fiches:
        q = lus.get(r["t"])
        if not q:
            continue
        ancien, total = r.get("so"), q["total"]
        bilan, divisions = None, []
        if ancien and abs(total / ancien - 1) > DERIVE:
            # Écart déjà examiné et refusé : on ne redemande pas tant qu'il ne bouge pas.
            vu = r.get("so_ecart")
            if vu and abs(total / vu - 1) <= 0.01:
                retenu, raison = ancien, "déjà examiné"
            else:
                bilan, divisions = preuves(r["t"], session)
                retenu, raison = decider(ancien, total, q["cote"], bilan, divisions)
                time.sleep(0.4)
                if retenu == ancien:
                    r["so_ecart"] = total
                    changees += 1
                    marque = "[À VÉRIFIER] " if raison == "à vérifier" else ""
                    log(f"  actions : {marque}{r['t']} {r.get('n')} gardé à {ancien / 1e6:,.1f} M "
                        f"(Yahoo {total / 1e6:,.1f} M) — {raison}")
                else:
                    log(f"  actions : {r['t']} {r.get('n')} {ancien / 1e6:,.1f} → "
                        f"{retenu / 1e6:,.1f} M — {raison}")
        else:
            retenu, raison = decider(ancien, total)
        if retenu != ancien and (not ancien or abs(retenu / ancien - 1) > 0.005):
            r["so"] = int(retenu)
            r.pop("so_ecart", None)
            changees += 1
        # mc0 sert au tri quand on élague le vivier : une photo vieille de six mois
        # éjecterait la mauvaise société.
        f = fx.get(q["ccy"])
        if f and r.get("so"):
            mc = round(r["so"] * q["prix"] * f / 1e9, 1)
            if mc and abs(mc / (r.get("mc0") or 1e-9) - 1) > 0.10:
                r["mc0"] = mc
                changees += 1
    return changees


if __name__ == "__main__":
    import fetch_new_listings as F
    uni = F.load_universe()
    s, crumb = F.yahoo_session()
    n = rafraichir(uni, F.fetch_fx(), s, crumb, F.log)
    F.log(f"{n} changement(s) au {date.today():%d/%m/%Y}")
    if "--ecrire" in sys.argv and n:
        F.write_universe(uni)

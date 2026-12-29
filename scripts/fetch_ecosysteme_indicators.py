#!/usr/bin/env python3
"""Hourly refresh for Ecosysteme_Crypto indicators.

Sources:
  - CoinGecko /global  — crypto global market cap (no auth)
  - Yahoo (yfinance) — capitalisation des 16 sociétés cotées, toutes catégories d'actions
  - Yahoo /v8/finance/chart via curl_cffi — S&P 500, Bitcoin hebdomadaire, cours de repli
  - Aucune constante de secours : valeur précédente datée (10 jours au plus) ou vide

2026-08-20 — RUPTURE STOOQ : l'endpoint `stooq.com/q/l/` (cotation) rend 404 et
`q/d/l/` est passe derriere un challenge JavaScript proof-of-work. Les 16
pure-plays ET le SPX tombaient donc a 0/None a chaque run. Bascule sur Yahoo
avec curl_cffi (impersonate chrome120) — cf memoire project_yahoo_curl_cffi_required.

Output (symlinked into Site_Crypto_Finance/):
  - ~/Library/Caches/site_crypto_finance/ecosysteme_indicators_cache.js

Run: python3 fetch_ecosysteme_indicators.py [--force]
Scheduled: scf.ecosysteme.indicators (hourly).
"""
import json
import sys
import time
from pathlib import Path
from datetime import datetime, timezone
from urllib.request import urlopen, Request
from urllib.error import URLError, HTTPError

CACHE_DIR = Path.home() / "Library" / "Caches" / "site_crypto_finance"
CACHE_DIR.mkdir(parents=True, exist_ok=True)
OUT_JSON = CACHE_DIR / "ecosysteme_indicators_cache.json"
OUT_JS   = CACHE_DIR / "ecosysteme_indicators_cache.js"
CACHE_MAX_MIN = 50

# ──────────────────────────────────────────────────────────────
# Sociétés cotées — (symbole Yahoo, nombre d'actions en millions, libellé)
# La capitalisation vient de Yahoo (toutes catégories d'actions). Le nombre d'actions
# ci-dessous ne sert QUE si Yahoo rend le cours sans la capitalisation.
# Relevé chez Yahoo le 29/12/2026. Avant cette date, il servait à tout le calcul et
# datait d'avril : Strategy à 22,2 Md$ au lieu de 27,7, Galaxy à 2,1 au lieu de 4,1.
# Bitfarms s'appelle Keel Infrastructure et cote sous KEEL (BITF ne répond plus) ;
# la clé « bitfarms » est gardée pour la continuité des fichiers.
# ──────────────────────────────────────────────────────────────
PUREPLAYS = {
    "coinbase":        ("COIN",   264.8,   "Coinbase (COIN)"),
    "microstrategy":   ("MSTR",   435.6,   "Strategy (MSTR)"),
    "robinhood":       ("HOOD",   900.5,   "Robinhood (HOOD)"),
    "galaxy":          ("GLXY",   385.7,   "Galaxy Digital (GLXY)"),
    "marathon":        ("MARA",   387.4,   "MARA Holdings (MARA)"),
    "riot":            ("RIOT",   375.2,   "Riot Platforms (RIOT)"),
    "core_scientific": ("CORZ",   322.2,   "Core Scientific (CORZ)"),
    "cleanspark":      ("CLSK",   260.5,   "CleanSpark (CLSK)"),
    "hut8":            ("HUT",    120.0,   "Hut 8 (HUT)"),
    "terawulf":        ("WULF",   501.5,   "TeraWulf (WULF)"),
    "iris":            ("IREN",   424.4,   "IREN Ltd (IREN)"),
    "bitfarms":        ("KEEL",   617.9,   "Keel Infrastructure, ex-Bitfarms (KEEL)"),
    "cipher":          ("CIFR",   456.4,   "Cipher Digital (CIFR)"),
    "bitdeer":         ("BTDR",   276.2,   "Bitdeer (BTDR)"),
    "applied":         ("APLD",   302.4,   "Applied Digital (APLD)"),
    "block":           ("XYZ",    604.5,   "Block (XYZ)"),
}

SP500_DIVISOR_B = 8.35
UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_0) SiteCryptoFinance/1.0"

# Yahoo bloque `requests`/urllib (429). curl_cffi reproduit le TLS fingerprint
# Chrome et passe. Bascule defensive si le paquet manque sur l'interpreteur.
try:
    from curl_cffi import requests as _cffi
    _CFFI_KW = {"impersonate": "chrome120"}
except ImportError:  # pragma: no cover
    _cffi = None
    _CFFI_KW = {}


def http_get_text(url, timeout=15):
    req = Request(url, headers={"User-Agent": UA, "Accept": "*/*"})
    with urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", errors="ignore")


def http_get_json(url, timeout=15):
    # CoinGecko rend 429 sur urllib/requests stdlib ; curl_cffi (fingerprint TLS
    # Chrome) passe. Cf memoire project_yahoo_curl_cffi_required.
    if _cffi is not None:
        r = _cffi.get(url, timeout=timeout, **_CFFI_KW)
        if r.status_code != 200:
            raise RuntimeError(f"HTTP {r.status_code}")
        return r.json()
    req = Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
    with urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def fetch_crypto_global():
    """CoinGecko global crypto market cap in $B."""
    try:
        g = http_get_json("https://api.coingecko.com/api/v3/global")
        return round(g["data"]["total_market_cap"]["usd"] / 1e9, 1)
    except Exception as e:
        sys.stderr.write(f"[CE] CoinGecko /global: {e}\n")
        return None


def _yahoo_json(url, timeout=20):
    """GET Yahoo avec curl_cffi (obligatoire : urllib se prend un 429)."""
    if _cffi is None:
        return http_get_json(url, timeout=timeout)
    r = _cffi.get(url, timeout=timeout, **_CFFI_KW)
    if r.status_code != 200:
        raise RuntimeError(f"HTTP {r.status_code}")
    return r.json()


def fetch_last_close(symbol):
    """Dernier cours Yahoo (regularMarketPrice, sinon dernier close). float ou None."""
    try:
        q = symbol.replace("^", "%5E")
        d = _yahoo_json(f"https://query1.finance.yahoo.com/v8/finance/chart/{q}?range=5d&interval=1d")
        res = d.get("chart", {}).get("result") or []
        if not res:
            return None
        meta = res[0].get("meta", {})
        px = meta.get("regularMarketPrice")
        if px is None:
            closes = [c for c in (res[0].get("indicators", {}).get("quote", [{}])[0].get("close") or []) if c is not None]
            px = closes[-1] if closes else None
        return float(px) if px else None
    except Exception as e:
        sys.stderr.write(f"[CE] Yahoo {symbol}: {e}\n")
        return None


def fetch_capitalisation(symbol):
    """Capitalisation Yahoo en Md$ (toutes catégories d'actions), ou None."""
    try:
        import yfinance as yf
        mc = yf.Ticker(symbol).fast_info.get("marketCap")
        return round(float(mc) / 1e9, 2) if mc and float(mc) > 0 else None
    except Exception as e:
        sys.stderr.write(f"[CE] capitalisation {symbol}: {e}\n")
        return None


REPRISE_MAX_J = 10   # au-delà, une ancienne valeur ne vaut plus mieux que du vide


def lire_precedent():
    """Dernier relevé publié (.json, sinon le .js : seul présent dans le cloud)."""
    for f in (OUT_JSON, OUT_JS):
        try:
            t = f.read_text(encoding="utf-8")
            if f.suffix == ".js":
                t = t[t.index("{", t.index("var fresh=")):]
                return json.JSONDecoder().raw_decode(t)[0]
            return json.loads(t)
        except Exception:
            continue
    return {}


def reprendre(prec, cle, lire):
    """(valeur, date) du relevé précédent si elle est exploitable et récente."""
    v = lire(prec)
    du = (prec.get("repris") or {}).get(cle) or (prec.get("fetch_iso") or "")[:10]
    try:
        age = (datetime.now() - datetime.fromisoformat(du)).days
    except ValueError:
        return None, None
    ok = isinstance(v, (int, float)) and v > 0 and age <= REPRISE_MAX_J
    return (v, du) if ok else (None, None)


def fetch_btc_history_yahoo():
    """Bitcoin hebdomadaire sur 2 ans (Yahoo), au format [ms, prix]. [] si échec."""
    try:
        d = _yahoo_json("https://query1.finance.yahoo.com/v8/finance/chart/BTC-USD?interval=1wk&range=2y")
        x = d.get("chart", {}).get("result", [{}])[0]
        c = x.get("indicators", {}).get("quote", [{}])[0].get("close", [])
        return [[t * 1000, float(v)] for t, v in zip(x.get("timestamp", []), c) if v]
    except Exception as e:
        sys.stderr.write(f"[CE] Yahoo BTC history: {e}\n")
        return []


def fetch_btc_history_weekly():
    """CoinGecko /coins/bitcoin/market_chart for 2y weekly. Free tier limit: days=365 max."""
    try:
        url = "https://api.coingecko.com/api/v3/coins/bitcoin/market_chart?vs_currency=usd&days=365"
        d = http_get_json(url)
        prices = d.get("prices", [])
        # tous les jours : aligner_semaines retient le dernier cours de chaque semaine
        out = [[ts, val] for ts, val in prices if val]
        return out
    except Exception as e:
        sys.stderr.write(f"[CE] BTC history: {e}\n")
        return []


def fetch_spx_history_yahoo():
    """Yahoo chart endpoint (no auth needed for /v8/finance/chart/). Returns (dates, closes)."""
    try:
        url = "https://query1.finance.yahoo.com/v8/finance/chart/%5EGSPC?interval=1wk&range=2y"
        d = _yahoo_json(url)
        r = d.get("chart", {}).get("result", [{}])[0]
        timestamps = r.get("timestamp", [])
        closes = r.get("indicators", {}).get("quote", [{}])[0].get("close", [])
        if not timestamps:
            return [], []
        dates, vals = [], []
        for ts, c in zip(timestamps, closes):
            if c is None:
                continue
            dates.append(datetime.fromtimestamp(ts).strftime("%Y-%m-%d"))
            vals.append(float(c))
        return dates, vals
    except Exception as e:
        sys.stderr.write(f"[CE] Yahoo SPX history: {e}\n")
        return [], []


def aligner_semaines(btc_hist, spx_dates, spx_vals):
    """([dates], [btc], [spx]) : dernier cours connu de chaque semaine, semaines communes."""
    sem = lambda d: tuple(d.isocalendar())[:2]
    btc = {}
    for ts, v in sorted(btc_hist):
        btc[sem(datetime.fromtimestamp(ts / 1000, timezone.utc))] = v
    spx = {}
    for d, v in zip(spx_dates, spx_vals):
        spx[sem(datetime.fromisoformat(d))] = (d, v)
    com = [k for k in sorted(spx) if k in btc]
    return [spx[k][0] for k in com], [btc[k] for k in com], [spx[k][1] for k in com]


def is_fresh():
    if not OUT_JSON.exists():
        return False
    age_min = (time.time() - OUT_JSON.stat().st_mtime) / 60
    return age_min < CACHE_MAX_MIN


def main():
    force = "--force" in sys.argv
    if is_fresh() and not force:
        sys.stderr.write(f"[CE] Cache fresh (<{CACHE_MAX_MIN} min). Use --force.\n")
        return

    sys.stderr.write("[CE] Fetching indicators (CoinGecko + Yahoo via curl_cffi)...\n")

    # Aucune constante de secours : une source muette garde sa dernière valeur
    # réelle (10 jours au plus, datée dans « repris »), sinon rien n'est publié.
    prec = lire_precedent()
    repris = {}

    def ou_precedent(cle, valeur, lire):
        if valeur:
            return valeur
        v, du = reprendre(prec, cle, lire)
        if v:
            repris[cle] = du
        return v

    # ── 1) Capitalisation de toute la crypto ──
    crypto_global_B = ou_precedent("crypto_global_B", fetch_crypto_global(),
                                   lambda p: p.get("crypto_global_B"))

    # ── 2) S&P 500 ──
    spx_level = ou_precedent("sp500_level", fetch_last_close("^GSPC"),
                             lambda p: p.get("sp500_level"))
    sp500_total_B = round(spx_level * SP500_DIVISOR_B) if spx_level else None

    # ── 3) Sociétés cotées ──
    pureplays = {}
    for key, (sym, shares_M, _label) in PUREPLAYS.items():
        capi = fetch_capitalisation(sym)
        if not capi:
            price = fetch_last_close(sym)
            capi = round(price * shares_M / 1000, 2) if price else None
        pureplays[key] = ou_precedent(key, capi, lambda p: (p.get("pureplays") or {}).get(key))
        time.sleep(0.15)  # gentle for Yahoo

    companies_B = round(sum(v for v in pureplays.values() if v), 2) or None
    sector_total_B = round(crypto_global_B + companies_B, 2) if crypto_global_B and companies_B else None
    sector_weight_pct = round(sector_total_B / sp500_total_B * 100, 2) if sector_total_B and sp500_total_B else None

    # ── 4) Historical series (BTC + SPX, 2y weekly) ──
    btc_hist = fetch_btc_history_yahoo() or fetch_btc_history_weekly()
    time.sleep(0.3)
    spx_dates, spx_vals = fetch_spx_history_yahoo()

    # Les deux séries sont rapprochées par SEMAINE, pas par date : la barre en cours
    # du Bitcoin est datée d'aujourd'hui, celle du S&P 500 du dernier jour de Bourse.
    # Le rapprochement par date décalait le Bitcoin d'une semaine (−23,8 % sur un mois
    # affiché le 29/12/2026 pour +4,4 % en réalité).
    dates, btc_vals_aligned, spx_vals_aligned = aligner_semaines(btc_hist, spx_dates, spx_vals)

    history = {"dates": dates, "btc": btc_vals_aligned, "spx": spx_vals_aligned} if dates else {}
    ancien = prec.get("history") or {}
    if not history and ancien.get("dates"):
        history = ancien
        repris["history"] = ancien["dates"][-1]

    payload = {
        "crypto_global_B":     crypto_global_B,
        "crypto_companies_B":  companies_B,
        "pureplays":           pureplays,
        "sp500_level":         spx_level,
        "sp500_divisor_B":     SP500_DIVISOR_B,
        "sp500_total_B":       sp500_total_B,
        "sector_total_B":      sector_total_B,
        "sector_weight_pct":   sector_weight_pct,
        "fetch_timestamp":     datetime.now().astimezone().strftime("%Y-%m-%d %H:%M %Z"),
        "fetch_iso":           datetime.now().isoformat(),
        "history":             history,
        "repris":              repris,
        "sources": {
            "crypto_global": "CoinGecko /api/v3/global",
            "pureplays":     "Yahoo, capitalisation toutes catégories d'actions",
            "sp500":         "Yahoo ^GSPC close × divisor S&P DJI (8.35B)",
            "history":       "Yahoo BTC-USD et ^GSPC, hebdomadaire, 2 ans",
        },
    }

    OUT_JSON.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    sys.stderr.write(f"[CE] Wrote {OUT_JSON} ({OUT_JSON.stat().st_size // 1024} KB)\n")

    # Merge NON DEGRADANT dans window.__CE_INDICATORS__ (deja pose par le knit).
    #
    # Deux bugs corriges ici (2026-08-20) :
    #  1. CRASH — quand la collecte d'historique echouait, `history` valait {} et
    #     `fresh.history.dates.length` levait un TypeError : tout l'IIFE sautait,
    #     donc le cache horaire ne s'appliquait jamais (erreur visible en console).
    #  2. REGRESSION SILENCIEUSE — un Object.assign brut ecrasait de bonnes valeurs
    #     par des 0 / null des qu'une source tombait (cf. rupture Stooq). Le tableau
    #     « Poids secteur S&P 500 » affichait alors COIN 0,0 Md$, MSTR 0,0 Md$…
    #
    # Regle : une valeur fraiche ne remplace l'ancienne QUE si elle est exploitable
    # (> 0). Les agregats sont recalcules a partir du resultat fusionne, sinon on
    # publierait un total qui ne correspond pas aux lignes affichees.
    compact = json.dumps(payload, separators=(",", ":"), ensure_ascii=False)
    OUT_JS.write_text(
        "(function(){var fresh=" + compact + ";"
        "var prev=window.__CE_INDICATORS__||{};"
        "function ok(v){return typeof v==='number'&&isFinite(v)&&v>0;}"
        "function keep(a,b){return ok(a)?a:(ok(b)?b:(a==null?b:a));}"
        "var out=Object.assign({},prev,fresh);"
        # history : on garde la serie la plus longue des deux (le knit-time R
        # ramene 2 ans, CoinGecko free plafonne a 1 an)
        "var fh=(fresh.history&&fresh.history.dates)||[];"
        "var ph=(prev.history&&prev.history.dates)||[];"
        "out.history=(ph.length>fh.length)?prev.history:(fh.length?fresh.history:(prev.history||{}));"
        # pure-plays : fusion cle par cle
        "var pp=Object.assign({},prev.pureplays||{});"
        "var fp=fresh.pureplays||{};var nStale=0;"
        "Object.keys(fp).forEach(function(k){if(ok(fp[k]))pp[k]=fp[k];else if(ok(pp[k]))nStale++;else pp[k]=fp[k];});"
        "out.pureplays=pp;"
        "out.crypto_global_B=keep(fresh.crypto_global_B,prev.crypto_global_B);"
        "out.sp500_level=keep(fresh.sp500_level,prev.sp500_level);"
        "out.sp500_divisor_B=keep(fresh.sp500_divisor_B,prev.sp500_divisor_B);"
        # agregats recalcules sur les valeurs REELLEMENT retenues
        "var comp=0;Object.keys(pp).forEach(function(k){if(ok(pp[k]))comp+=pp[k];});"
        "out.crypto_companies_B=Math.round(comp*100)/100;"
        "out.sp500_total_B=ok(out.sp500_level)?Math.round(out.sp500_level*out.sp500_divisor_B):keep(fresh.sp500_total_B,prev.sp500_total_B);"
        "if(ok(out.crypto_global_B))out.sector_total_B=Math.round((out.crypto_global_B+out.crypto_companies_B)*100)/100;"
        "else out.sector_total_B=keep(fresh.sector_total_B,prev.sector_total_B);"
        "out.sector_weight_pct=ok(out.sp500_total_B)?Math.round(out.sector_total_B/out.sp500_total_B*10000)/100:out.sector_weight_pct;"
        # trace d'audit : combien de lignes viennent d'un fetch rate
        "out.stale_pureplays=nStale;"
        "window.__CE_INDICATORS__=out;"
        "})();",
        encoding="utf-8"
    )
    sys.stderr.write(f"[CE] Wrote {OUT_JS}\n")

    # On ne compte QUE les valeurs relevées à l'instant.
    n_ok = sum(1 for k, v in pureplays.items() if v and k not in repris)
    sys.stderr.write(f"[CE] {n_ok}/{len(PUREPLAYS)} pure-plays · SPX={spx_level} · crypto={crypto_global_B}B · weight={sector_weight_pct}%\n")
    if n_ok < len(PUREPLAYS) or not spx_level or not crypto_global_B:
        sys.stderr.write("[CE] ATTENTION : collecte partielle — valeurs précédentes gardées : " + (", ".join(repris) or "aucune") + "\n")


if __name__ == "__main__":
    main()

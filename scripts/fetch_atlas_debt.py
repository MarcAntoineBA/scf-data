#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""fetch_atlas_debt.py — « Dette souveraine » de l'Atlas Économique.
Donnée FRAÎCHE et généralisée sur la dynamique de la dette (là où la COFOG est en retard) :

  • Taux 10 ans — QUOTIDIEN US (FRED DGS10) + benchmark euro AAA (BCE, ≈ Bund) ;
                  MENSUEL ~25 pays (FRED/OCDE IRLTLT01…) → comparaison + tendance.
  • Spreads vs Bund (dérivés).
  • Coût MOYEN (intérêts/dette, FMI WEO) vs coût MARGINAL (taux 10 ans) → pression future.
  • Dette/PIB + charge d'intérêts + solde, trajectoires FMI WEO jusqu'à 2031.
  • Mur des échéances : maturité moyenne (curé DMO/OCDE, indicatif) → roulement annuel + besoin de financement brut.

Produit `atlas_debt_cache.{json,js}` (window.__ATLAS_DEBT__), chargé en lazy par la vue.
Copies : Desktop + public/ + ~/Library/Caches/site_crypto_finance/. Auto : launchd.

MODES (2026-07-28 — « taux live, actualisés automatiquement, sans bug ») :
  --full   run complet (WEO + séries mensuelles FRED + live TE)  ~2-3 min
  --live   run LÉGER : ne rafraîchit que ce qui bouge dans la journée (taux du jour TE,
           benchmarks quotidiens FRED/BCE) et REPREND la structure (WEO, maturités,
           dette/PIB) du cache existant → quelques dizaines de secondes, donc lançable
           toutes les 2 h sans marteler FRED/FMI.
  --auto   (défaut launchd) : --live si la partie structurelle a moins de STRUCT_MAX_H,
           sinon --full. Un seul job launchd suffit.
"""
import os
import sys, os, re, json, time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
try:
    from _fred_helpers import fetch_fred
except Exception:
    fetch_fred = None
try:
    from curl_cffi import requests as rq
    def _sess():
        return rq.Session(impersonate="chrome120", timeout=45)
except Exception:
    import requests as rq
    def _sess():
        s = rq.Session(); s.headers.update({"User-Agent": "Mozilla/5.0"}); return s

HOME = os.path.expanduser("~")
REPO = os.path.join(HOME, "Desktop", "Site_Crypto_Finance")
CACHES = [
    os.path.join(REPO, "atlas_debt_cache"),
    os.path.join(REPO, "public", "atlas_debt_cache"),
    os.path.join(HOME, "Library", "Caches", "site_crypto_finance", "atlas_debt_cache"),
]

# ISO3 -> (ISO2 FRED, nom FR, région courte). Taux 10 ans « long-term govt bond yield » OCDE.
COUNTRIES = {
    "USA": ("US", "États-Unis", "Amérique"),  "DEU": ("DE", "Allemagne", "Europe"),
    "FRA": ("FR", "France", "Europe"),         "ITA": ("IT", "Italie", "Europe"),
    "ESP": ("ES", "Espagne", "Europe"),        "GBR": ("GB", "Royaume-Uni", "Europe"),
    "JPN": ("JP", "Japon", "Asie"),            "NLD": ("NL", "Pays-Bas", "Europe"),
    "BEL": ("BE", "Belgique", "Europe"),       "AUT": ("AT", "Autriche", "Europe"),
    "PRT": ("PT", "Portugal", "Europe"),       "GRC": ("GR", "Grèce", "Europe"),
    "IRL": ("IE", "Irlande", "Europe"),        "FIN": ("FI", "Finlande", "Europe"),
    "CAN": ("CA", "Canada", "Amérique"),       "AUS": ("AU", "Australie", "Océanie"),
    "CHE": ("CH", "Suisse", "Europe"),         "SWE": ("SE", "Suède", "Europe"),
    "NOR": ("NO", "Norvège", "Europe"),        "DNK": ("DK", "Danemark", "Europe"),
    "POL": ("PL", "Pologne", "Europe"),        "CZE": ("CZ", "Tchéquie", "Europe"),
    "KOR": ("KR", "Corée du Sud", "Asie"),     "MEX": ("MX", "Mexique", "Amérique"),
    "NZL": ("NZ", "Nouvelle-Zélande", "Océanie"), "ISR": ("IL", "Israël", "Moyen-Orient"),
    "HUN": ("HU", "Hongrie", "Europe"),
    # Chine : 2e économie mondiale, et le cas le plus parlant du tableau (dette qui
    # grimpe, productivité de la dette au plancher, déficit large). Son 10 ans vient
    # de TradingEconomics ; l'OCDE ne publie pas de série longue comparable.
    "CHN": ("CN", "Chine", "Asie"),
}

# Maturité moyenne de la dette négociable (années) — sources DMO/OCDE, indicatif ~2024-2025.
# Sert au « mur des échéances » : roulement annuel ≈ dette / maturité. Best-effort, majors.
AVG_MATURITY = {
    "USA": 6.0, "DEU": 6.9, "FRA": 8.6, "ITA": 7.8, "ESP": 8.0, "GBR": 14.0, "JPN": 9.4,
    "NLD": 8.9, "BEL": 10.7, "AUT": 11.0, "PRT": 7.5, "GRC": 19.0, "IRL": 10.0, "FIN": 7.5,
    "CAN": 6.5, "AUS": 7.0, "SWE": 6.0, "POL": 5.0, "KOR": 9.5, "MEX": 8.0, "HUN": 5.5,
    "CHN": 7.5,
}

CUR_YEAR = 2026
FORECAST_FROM = 2026

# Âge max (heures) de la partie STRUCTURELLE (WEO, séries mensuelles) avant qu'un
# run --auto ne repasse en --full. Les taux du jour, eux, sont rafraîchis à chaque run.
STRUCT_MAX_H = 12.0

# Slugs TradingEconomics pour le taux 10 ans LIVE (valeur du jour)
TE_SLUG = {
    "USA": "united-states", "DEU": "germany", "FRA": "france", "ITA": "italy", "ESP": "spain",
    "GBR": "united-kingdom", "JPN": "japan", "NLD": "netherlands", "BEL": "belgium",
    "AUT": "austria", "PRT": "portugal", "GRC": "greece", "IRL": "ireland", "FIN": "finland",
    "CAN": "canada", "AUS": "australia", "CHE": "switzerland", "SWE": "sweden", "NOR": "norway",
    "DNK": "denmark", "POL": "poland", "CZE": "czech-republic", "KOR": "south-korea",
    "MEX": "mexico", "NZL": "new-zealand", "ISR": "israel", "HUN": "hungary",
    "CHN": "china",
}
_MONTHS = {m: i + 1 for i, m in enumerate(
    ["January", "February", "March", "April", "May", "June", "July",
     "August", "September", "October", "November", "December"])}


def te_yield(sess, slug, tries=2):
    """Taux 10 ans courant depuis TradingEconomics : (valeur, date ISO). (None,None) si échec.
    2 tentatives : le scraping TE échoue parfois ponctuellement en rafale, et un pays
    manquant ferait retomber son taux sur le mensuel OCDE (valeur visiblement différente)."""
    for i in range(tries):
        try:
            t = sess.get(f"https://tradingeconomics.com/{slug}/government-bond-yield", timeout=25).text
            m = re.search(r'"last"\s*:\s*(\d+\.\d+)', t) or re.search(r'<td id="p">\s*(\d+\.\d+)', t)
            if m:
                val = round(float(m.group(1)), 2)
                dm = re.search(r'on ([A-Z][a-z]+) (\d{1,2}), (\d{4})', t)
                date = (f"{dm.group(3)}-{_MONTHS.get(dm.group(1), 1):02d}-{int(dm.group(2)):02d}"
                        if dm else None)
                return val, date
        except Exception:
            pass
        if i + 1 < tries:
            time.sleep(1.5)
    return None, None


def fetch_live_all():
    """Taux du jour TE pour les 27 pays -> {a3: (val, date_iso)}. Pacing 0,4 s."""
    sess_te = _sess()
    live = {}
    for a3, slug in TE_SLUG.items():
        v, dt = te_yield(sess_te, slug)
        if v is not None:
            live[a3] = (v, dt or time.strftime("%Y-%m-%d"))
        time.sleep(0.4)
    return live


def merge_live_point(hist, date, val):
    """Insère le point LIVE dans la série mensuelle.
    PIÈGE CORRIGÉ (2026-07-28) : l'ancienne règle n'ajoutait le point que si le mois
    différait → pour les US (mensuel dérivé du quotidien, donc toujours le mois courant)
    le graphe et le Δ3M restaient sur la valeur mensuelle (4,69) alors que l'entête
    affichait la valeur du jour (4,63). On REMPLACE désormais le point du mois courant."""
    h = [list(p) for p in (hist or [])]
    if h and h[-1][0][:7] == date[:7]:
        h[-1] = [date, val]
    else:
        h.append([date, val])
    return h


def apply_live(entry, val, date, fresh, de_v):
    """Applique un taux du jour à une fiche pays : série, deltas, coût marginal, spread."""
    y = entry.setdefault("y10", {})
    y["hist"] = merge_live_point(y.get("hist"), date, val)[-84:]
    y["v"] = val
    y["date"] = date
    y["live"] = True
    y["fresh"] = bool(fresh)          # False = repli sur la dernière valeur connue
    y["src"] = "TradingEconomics" if fresh else "TradingEconomics (dernière valeur connue)"
    y["c1m"] = chg(y["hist"], 1)
    y["c3m"] = chg(y["hist"], 3)
    y["c12m"] = chg(y["hist"], 12)
    entry["cost_marg"] = val
    entry["spread_bund"] = round((val - de_v) * 100) if de_v is not None else None


def load_prev():
    """Cache existant (1re copie lisible) — sert de repli par pays et de base au mode --live."""
    for base in CACHES:
        try:
            with open(base + ".json", encoding="utf-8") as f:
                d = json.load(f)
            if isinstance(d, dict) and d.get("countries"):
                return d
        except Exception:
            pass
    return None


def r2(x):
    if x is None:
        return None
    r = round(float(x), 2)
    return int(r) if r == int(r) else r


def r1(x):
    if x is None:
        return None
    r = round(float(x), 1)
    return int(r) if r == int(r) else r


def pack_daily(dates, vals, keep_days=900):
    """Séries quotidiennes -> [[YYYY-MM-DD, val]] (dernières keep_days, trous retirés)."""
    out = []
    for d, v in zip(dates, vals):
        if v is not None:
            out.append([d, r2(v)])
    return out[-keep_days:]


def chg(series_pairs, months):
    """Variation (pb) entre la dernière valeur et ~`months` mois avant (séries [date,val])."""
    if not series_pairs:
        return None
    last_d, last_v = series_pairs[-1]
    ly, lm = int(last_d[:4]), int(last_d[5:7])
    tgt = (ly * 12 + lm - months)
    best = None
    for d, v in series_pairs:
        ym = int(d[:4]) * 12 + int(d[5:7])
        if ym <= tgt:
            best = v
    return round((last_v - best) * 100) if best is not None else None   # points de base


def fred_series(sid, start="2019-01-01"):
    if not fetch_fred:
        return None
    try:
        o = fetch_fred(sid, start=start)
        return list(zip(o["dates"], o["values"]))
    except Exception as e:
        sys.stderr.write(f"[WARN] FRED {sid}: {e}\n")
        return None


def ecb_daily(key, start="2023-01-01"):
    """Série quotidienne BCE (CSV). -> [[date,val]]."""
    import csv, io
    s = _sess()
    u = f"https://data-api.ecb.europa.eu/service/data/{key}?startPeriod={start}&format=csvdata"
    try:
        r = s.get(u, timeout=60)
        rows = list(csv.DictReader(io.StringIO(r.text)))
        out = []
        for row in rows:
            d = row.get("TIME_PERIOD"); v = row.get("OBS_VALUE")
            if d and v not in (None, ""):
                try:
                    out.append([d, r2(float(v))])
                except ValueError:
                    pass
        out.sort()
        return out
    except Exception as e:
        sys.stderr.write(f"[WARN] BCE {key}: {e}\n")
        return None


def imf_weo(code):
    """DataMapper WEO {a3: {année: val}}."""
    s = _sess()
    fix = {"UVK": "XKX", "WBG": "PSE"}
    try:
        d = s.get(f"https://www.imf.org/external/datamapper/api/v1/{code}", timeout=90).json()
        vals = (d or {}).get("values", {}).get(code, {})
        out = {}
        for k, years in vals.items():
            a3 = fix.get(k, k)
            ym = {}
            for ys, v in years.items():
                try:
                    ym[int(ys)] = float(v)
                except (TypeError, ValueError):
                    pass
            if ym:
                out[a3] = ym
        return out
    except Exception as e:
        sys.stderr.write(f"[WARN] WEO {code}: {e}\n")
        return {}


def last_le(ym, cap):
    """Dernière valeur d'année <= cap (réel, pas prévision)."""
    if not ym:
        return None, None
    ys = [y for y in ym if y <= cap]
    if not ys:
        return None, None
    y = max(ys)
    return y, ym[y]


def pack_years(ym, rnd=r2):
    if not ym:
        return None
    y0, y1 = min(ym), max(ym)
    v = [rnd(ym[y]) if y in ym and ym[y] is not None else None for y in range(y0, y1 + 1)]
    return {"s": y0, "v": v}


# ── Marge de manœuvre de l'État : prélèvements obligatoires & productivité de la dette ──
# Ces deux séries existent DÉJÀ dans atlas_detail_cache.json (fetch_atlas_detail.py), avec
# une couverture 27/27 (taxrev) et 26/27 (mpd). On les LIT plutôt que de les recollecter :
#   - pas d'appel réseau de plus, donc pas de nouveau point de panne dans ce fetcher ;
#   - une seule définition sur tout le site (le même chiffre dans la carte et ici).
# taxrev = impôts + cotisations sociales, TOUTES administrations (UNU-WIDER) — surtout PAS
# les recettes de l'État central, qui rendent les pays fédéraux incomparables aux unitaires.
DETAIL_CACHES = [
    os.path.join(REPO, "atlas_detail_cache.json"),
    os.path.join(HOME, "Library", "Caches", "site_crypto_finance", "atlas_detail_cache.json"),
]


# Âge maximal admis pour une série ANNUELLE avant de la déclarer « n.d. » plutôt que de
# la faire passer pour actuelle. La Banque mondiale a cessé de publier le crédit privé de
# plusieurs pays : sans cette règle, la Grèce afficherait une productivité de la dette de
# 2018 et la Suisse de 2016, au milieu de chiffres du jour. Même règle que la vue carte.
MAX_AGE = {"mpd": 6, "taxrev": 5}


def _serie_last(h, key, cap=None, max_age=None):
    """Dernière valeur non nulle d'une série {s, v} du cache détail -> (année, valeur).
    Renvoie (None, None) si la dernière valeur connue est plus vieille que max_age."""
    s = (h or {}).get(key)
    if not isinstance(s, dict) or not s.get("v"):
        return None, None
    y0, v = s.get("s"), s["v"]
    if y0 is None:
        return None, None
    for i in range(len(v) - 1, -1, -1):
        if v[i] is None:
            continue
        y = y0 + i
        if cap is not None and y > cap:
            continue
        if max_age is not None and (CUR_YEAR - y) > max_age:
            return None, None
        return y, float(v[i])
    return None, None


def _serie_avg3(h, key, cur=None):
    """Moyenne des 3 dernières années (jusqu'à `cur` inclus) d'une série du cache détail.
    Une croissance ou une inflation lue sur UNE année saute au gré des révisions du FMI ;
    sur trois ans, le verdict d'un pays ne bascule pas pour un dixième de point."""
    cur = CUR_YEAR if cur is None else cur
    s = (h or {}).get(key)
    if not isinstance(s, dict) or not s.get("v"):
        return None
    y0, v = s["s"], s["v"]
    out = []
    for y in range(cur - 2, cur + 1):
        i = y - y0
        if 0 <= i < len(v) and v[i] is not None:
            out.append(float(v[i]))
    return round(sum(out) / len(out), 2) if out else None


def lire_detail():
    """{a3: {"taxrev": (an, val), "mpd": (an, val)}} depuis le cache détail. {} si absent."""
    for p in DETAIL_CACHES:
        try:
            with open(p, encoding="utf-8") as f:
                d = json.load(f)
        except Exception:
            continue
        cs = (d or {}).get("countries") or {}
        if not cs:
            continue
        out = {}
        for a3, e in cs.items():
            h = (e or {}).get("hist") or {}
            tr_y, tr_v = _serie_last(h, "taxrev", max_age=MAX_AGE["taxrev"])
            mp_y, mp_v = _serie_last(h, "mpd", max_age=MAX_AGE["mpd"])
            # ⚠ `deflator` du cache détail est DÉJÀ un taux de variation annuel (%),
            # pas un indice base 100 — contrairement à la série WEO NGDP_D. Le traiter
            # comme un indice donnait des r−g absurdes (Finlande −111, Irlande +75).
            out[a3] = {"taxrev": (tr_y, tr_v), "mpd": (mp_y, mp_v),
                       "growth3": _serie_avg3(h, "growth"),
                       "infl3": _serie_avg3(h, "deflator")}
        if out:
            print(f"   cache détail lu : {len(out)} pays (prélèvements / productivité de la dette)")
            return out
    sys.stderr.write("[WARN] atlas_detail_cache.json illisible — prélèvements obligatoires "
                     "et productivité marginale de la dette absents de ce run\n")
    return {}


def wb_serie(indic, pays, depuis=1995):
    """Série Banque mondiale {a3: {année: valeur}} pour une liste de pays.

    Un seul appel pour tous les pays (l'API accepte les codes séparés par « ; »),
    donc un seul point de panne au lieu de 28. Renvoie {} en cas d'échec : l'appelant
    reprendra la valeur du cache précédent plutôt que d'écrire du vide (même règle que
    _reprendre_weo — le DataMapper comme la Banque mondiale tombent régulièrement).
    """
    url = ("https://api.worldbank.org/v2/country/" + ";".join(pays) +
           f"/indicator/{indic}?format=json&per_page=20000&date={depuis}:{CUR_YEAR}")
    try:
        r = _sess().get(url, timeout=90)
        d = r.json()
        rows = d[1] if (isinstance(d, list) and len(d) > 1) else None
        if not rows:
            sys.stderr.write(f"[WARN] Banque mondiale {indic} : réponse vide\n")
            return {}
        out = {}
        for row in rows:
            a3 = row.get("countryiso3code")
            v = row.get("value")
            if not a3 or v is None:
                continue
            try:
                out.setdefault(a3, {})[int(row["date"])] = float(v)
            except (TypeError, ValueError):
                pass
        return out
    except Exception as e:
        sys.stderr.write(f"[WARN] Banque mondiale {indic}: {e}\n")
        return {}


def fetch_bench():
    """Benchmarks quotidiens (US FRED DGS10, courbe AAA BCE) -> (bench, us_daily).
    bench=None si les DEUX sources échouent (l'appelant garde alors le bench précédent)."""
    us_daily = fred_series("DGS10", start="2019-01-01") or []
    euro_daily = ecb_daily("YC/B.U2.EUR.4F.G_N_A.SV_C_YM.SR_10Y") or []
    if not us_daily and not euro_daily:
        return None, []
    us_pairs = pack_daily([d for d, _ in us_daily], [v for _, v in us_daily])
    bench = {
        "us": {"d": us_pairs, "last": us_pairs[-1] if us_pairs else None,
               "c1m": chg(us_pairs, 1), "c3m": chg(us_pairs, 3), "c12m": chg(us_pairs, 12)},
        "euro_aaa": {"d": euro_daily[-900:], "last": euro_daily[-1] if euro_daily else None,
                     "c1m": chg(euro_daily, 1), "c3m": chg(euro_daily, 3), "c12m": chg(euro_daily, 12)},
    }
    return bench, us_daily


def _weo_vide(x):
    """Un champ WEO reduit a du vide (le fetcher ecrit des null quand le FMI ne repond pas)."""
    if x is None:
        return True
    if isinstance(x, dict):
        return x.get("v") is None and x.get("hist") is None
    return False


def _reprendre_weo(countries, prev):
    """SAFEGUARD WEO — meme famille que les deux garde-fous de write_out et build_live.

    Le DataMapper du FMI tombe regulierement (503 « under maintenance »), et imf_weo()
    avale l'erreur en renvoyant {} : le run continue et ecrit des null partout.

    Mesure le 2026-08-27 : le run de 09:41 a remplace dette/PIB, charge d'interets,
    solde, cout moyen, roulement et besoin de financement des 27 pays par des null,
    alors que le cache de 00:41 les avait tous (France : 118,4 % du PIB). Meme
    effacement les 24/08 a 10:17 et 18:05, repare tout seul au run suivant.

    Vu du site : le panneau d'un pays perd 6 de ses 8 chiffres et son graphe de dette
    devient un cadre muet — l'utilisateur croit le site casse, alors que la donnee
    etait la une heure plus tot. On reprend donc la derniere valeur connue au lieu
    d'ecrire du vide, exactement comme le mode live le fait deja pour un taux non
    rafraichi.
    """
    prev_c = (prev or {}).get("countries") or {}
    if not prev_c:
        return 0
    champs = ("debt_gdp", "int_gdp", "cost_avg", "fiscal", "rollover_pct", "gfn_gdp",
              "prim_bal", "growth", "taxrev", "mpd", "rmg", "gov_exp", "cons")
    repris, pays = 0, set()
    for a3, e in countries.items():
        p = prev_c.get(a3)
        if not p:
            continue
        for f in champs:
            if not _weo_vide(e.get(f)) or _weo_vide(p.get(f)):
                continue
            e[f] = json.loads(json.dumps(p[f]))
            repris += 1
            pays.add(a3)
    if repris:
        sys.stderr.write(
            "[WARN] WEO indisponible (FMI) : {} champ(s) sur {} pays repris du cache "
            "precedent plutot qu'ecrases par des null{}".format(repris, len(pays), chr(10)))
    return repris


def build_full(prev):
    print("→ Taux 10 ans quotidiens (US FRED, euro BCE)…")
    bench, us_daily = fetch_bench()
    if bench is None:
        bench = (prev or {}).get("bench") or {}
        sys.stderr.write("[WARN] benchmarks FRED+BCE indisponibles — benchmarks précédents conservés\n")

    print("→ Taux 10 ans mensuels ~25 pays (FRED/OCDE)…")
    y10 = {}   # a3 -> [[date,val]] mensuel
    for a3, (iso2, _, _) in COUNTRIES.items():
        if a3 == "USA":
            # mensualiser le quotidien US (dernier point de chaque mois) pour comparabilité
            mo = {}
            for d, v in us_daily:
                if v is not None:
                    mo[d[:7]] = v
            y10[a3] = sorted([[k + "-01", r2(v)] for k, v in mo.items()])
        else:
            sr = fred_series(f"IRLTLT01{iso2}M156N", start="2019-01-01")
            if sr:
                y10[a3] = [[d, r2(v)] for d, v in sr if v is not None]
        time.sleep(0.2)

    print("→ Prélèvements obligatoires & productivité de la dette (cache détail)…")
    detail = lire_detail()

    print("→ Trajectoires FMI WEO (dette, intérêts, solde, croissance)…")
    weo_debt = imf_weo("GGXWDG_NGDP")       # dette brute %PIB
    weo_ie = imf_weo("ie")                    # intérêts %PIB (histoire)
    weo_fisc = imf_weo("GGXCNL_NGDP")        # solde global %PIB (→2031)
    weo_prim = imf_weo("GGXONLB_G01_GDP_PT") # solde primaire %PIB (→2031)
    weo_g = imf_weo("NGDP_RPCH")             # croissance réelle %
    weo_defl = imf_weo("NGDP_D")             # déflateur (pour croissance nominale) — best-effort
    # Dépenses publiques totales en % du PIB. Code WEO « G_X_G01_GDP_PT » : c'est le
    # pendant exact des recettes (GGR_G01_GDP_PT) et du solde (GGXCNL_NGDP) déjà
    # utilisés — vérifié, recettes − dépenses redonne le solde au dixième près.
    # ⚠ NE PAS prendre « exp » (même libellé côté FMI) : il s'arrête à l'année révolue,
    # sans projection, donc la colonne serait vide pour l'année en cours.
    weo_dep = imf_weo("G_X_G01_GDP_PT")      # dépenses publiques %PIB (→2031)

    print("→ Consommation finale (Banque mondiale)…")
    pays_l = list(COUNTRIES.keys())
    wb_cons = wb_serie("NE.CON.TOTL.ZS", pays_l)   # ménages + administrations
    wb_cons_m = wb_serie("NE.CON.PRVT.ZS", pays_l) # ménages seuls

    # Bund de référence pour les spreads (dernier mensuel commun)
    def latest_pair(a3):
        return y10[a3][-1] if y10.get(a3) else None
    de = latest_pair("DEU")
    de_v = de[1] if de else None

    # ── Taux 10 ans LIVE (valeur du jour) via TradingEconomics ──
    print("→ Taux 10 ans LIVE (TradingEconomics)…")
    live = fetch_live_all()
    fresh = set(live)
    # Repli par pays sur la DERNIÈRE VALEUR LIVE CONNUE (cache précédent) plutôt que sur
    # le mensuel OCDE : sinon un pays raté par TE affiche brutalement un taux vieux de
    # 6 semaines (FRA 3,68 au lieu de 3,93) et le compteur « N/27 pays » chute.
    for a3, pe in ((prev or {}).get("countries") or {}).items():
        if a3 in live or a3 not in TE_SLUG:
            continue
        py = pe.get("y10") or {}
        if py.get("live") and py.get("v") is not None and py.get("date"):
            live[a3] = (py["v"], py["date"])
    print(f"   {len(fresh)}/{len(TE_SLUG)} pays rafraîchis ({len(live)} live avec repli)")
    de_live = live.get("DEU")
    de_v = de_live[0] if de_live else de_v   # spreads calculés sur le Bund LIVE

    prev_c = (prev or {}).get("countries") or {}
    countries = {}
    for a3, (iso2, nm, region) in COUNTRIES.items():
        yr = y10.get(a3)
        if not yr:
            # FRED muet pour ce pays (panne transitoire vécue le 2026-07-19) : on repart
            # de la série du cache précédent au lieu de perdre le pays.
            pyr = ((prev_c.get(a3) or {}).get("y10") or {}).get("hist")
            if pyr:
                yr = [list(p) for p in pyr]
            elif live.get(a3):
                # Pays SANS série longue publiée (Chine : l'OCDE ne fournit pas
                # d'IRLTLT01…), mais dont on a le taux du jour. On l'amorce avec ce
                # seul point plutôt que de le jeter en silence — c'était le cas de la
                # Chine, dont le taux était récupéré puis perdu (« 27 pays · 28 taux
                # rafraîchis »). L'historique se construira run après run via
                # merge_live_point ; d'ici là les variations restent à « — », ce qui
                # est honnête, plutôt qu'inventées.
                lv0 = live[a3]
                yr = [[lv0[1] or time.strftime("%Y-%m-%d"), lv0[0]]]
            else:
                continue
        mcur = yr[-1]
        lv = live.get(a3)
        is_live = bool(lv)
        cur_v = lv[0] if is_live else mcur[1]
        cur_d = (lv[1] or mcur[0]) if is_live else mcur[0]
        if is_live:
            yr = merge_live_point(yr, cur_d, cur_v)
        cur = [cur_d, cur_v]
        # dette/intérêts/solde
        dy, dv = last_le(weo_debt.get(a3, {}), CUR_YEAR)
        iy, iv = last_le(weo_ie.get(a3, {}), CUR_YEAR)
        # coût moyen = intérêts / dette * 100
        cost_avg = round(iv / dv * 100, 2) if (iv is not None and dv) else None
        cost_marg = cur[1]
        # solde primaire & global (pour besoin de financement)
        fy, fv = last_le(weo_fisc.get(a3, {}), CUR_YEAR)   # solde global (négatif = déficit)
        deficit = -fv if fv is not None else None
        # ── Le « cocktail » : ce qui rend une dette explosive au-delà de son niveau ──
        # Solde PRIMAIRE = solde global + charge d'intérêts : ce que l'État encaisse moins
        # ce qu'il dépense HORS service de la dette. C'est la seule part qu'il pilote
        # vraiment ; le solde global, lui, subit les taux hérités. Même définition que le
        # composite `prim_bal` de la vue carte, pour ne pas publier deux chiffres
        # différents sous le même nom sur un même site.
        py, pv = last_le(weo_prim.get(a3, {}), CUR_YEAR)
        if pv is None and fv is not None and iv is not None:
            py, pv = fy, fv + iv
        dd = detail.get(a3) or {}
        tr_y, tr_v = dd.get("taxrev", (None, None))
        mp_y, mp_v = dd.get("mpd", (None, None))
        # Croissance et inflation en MOYENNE 3 ANS (cache détail, déjà en taux annuels).
        gy, gv = last_le(weo_g.get(a3, {}), CUR_YEAR)
        g_avg = dd.get("growth3")
        if g_avg is None and gv is not None:
            g_avg = r2(gv)
        infl = dd.get("infl3")
        # r − g : le taux auquel le pays emprunte AUJOURD'HUI moins sa croissance
        # NOMINALE (réelle + inflation). Positif = la dette grossit toute seule, même à
        # budget primaire équilibré. La croissance doit être nominale parce que la dette
        # l'est : comparer un taux nominal à une croissance réelle surestimerait le
        # danger pour tout le monde.
        g_nom = round(g_avg + infl, 2) if (g_avg is not None and infl is not None) else None
        rmg = round(cost_marg - g_nom, 2) if (cost_marg is not None and g_nom is not None) else None

        # ── Poids de l'État et de la consommation dans l'économie ──
        # Deux ratios que le lecteur attend à côté de la dette : combien l'État dépense,
        # et quelle part du PIB part en consommation (le reste étant investissement et
        # solde extérieur). Ni l'un ni l'autre n'est un « voyant » — ce sont des repères
        # de structure, pas des seuils de danger : un État qui dépense 57 % du PIB n'est
        # pas en soi en difficulté (Norvège, Danemark), c'est le CUMUL qui compte.
        dpy, dpv = last_le(weo_dep.get(a3, {}), CUR_YEAR)
        cy_, cv_ = last_le(wb_cons.get(a3, {}), CUR_YEAR)
        cmy, cmv = last_le(wb_cons_m.get(a3, {}), CUR_YEAR)

        # maturité & roulement
        mat = AVG_MATURITY.get(a3)
        rollover = round(dv / mat, 1) if (mat and dv) else None
        gfn = round((rollover or 0) + max(0.0, deficit or 0.0), 1) if (rollover is not None or deficit is not None) else None
        # spread vs Bund
        spread = round((cur[1] - de_v) * 100) if de_v is not None else None
        entry = {
            "nm": nm, "region": region,
            "y10": {"v": cur[1], "date": cur[0], "live": is_live, "fresh": a3 in fresh,
                    "src": ("TradingEconomics" if a3 in fresh else
                            ("TradingEconomics (dernière valeur connue)" if is_live else "OCDE (mensuel)")),
                    "hist": yr[-84:], "c1m": chg(yr, 1), "c3m": chg(yr, 3), "c12m": chg(yr, 12)},
            "spread_bund": spread,
            "debt_gdp": {"v": r1(dv), "year": dy, "hist": pack_years(weo_debt.get(a3, {}), r1)},
            "int_gdp": {"v": r2(iv), "year": iy},
            "cost_avg": cost_avg, "cost_marg": cost_marg,
            "fiscal": {"v": r1(fv), "year": fy, "hist": pack_years(weo_fisc.get(a3, {}), r1)},
            "avg_maturity": mat, "rollover_pct": rollover, "gfn_gdp": gfn,
            "prim_bal": {"v": r1(pv), "year": py, "hist": pack_years(weo_prim.get(a3, {}), r1)},
            "growth": {"v": r1(gv), "year": gy, "avg3": g_avg, "nom": g_nom,
                       "infl3": infl, "hist": pack_years(weo_g.get(a3, {}), r1)},
            "rmg": rmg,
            "gov_exp": {"v": r1(dpv), "year": dpy, "hist": pack_years(weo_dep.get(a3, {}), r1)},
            "cons": {"v": r1(cv_), "year": cy_, "menages": r1(cmv), "menages_year": cmy,
                     "hist": pack_years(wb_cons.get(a3, {}), r1)},
            "taxrev": {"v": r1(tr_v), "year": tr_y},
            "mpd": {"v": r2(mp_v), "year": mp_y},
        }
        countries[a3] = entry
        print(f"  {a3} {nm}: 10a {cur[1]}% ({cur[0]}) spread {spread}pb · dette {r1(dv)}%PIB · coût moy {cost_avg} vs marg {cost_marg}")

    # Le FMI peut avoir refuse de repondre pendant tout le run : on ne publie pas
    # du vide a la place de chiffres qu'on avait deja (voir _reprendre_weo).
    _reprendre_weo(countries, prev)

    out = {
        "meta": stamp_meta(countries, len(fresh), "full", int(time.time())),
        "bench": bench,
        "countries": countries,
    }
    return out, len(fresh)


SOURCES_TXT = ("Taux 10 ans : TradingEconomics (valeur du jour, LIVE) — repli OCDE/FRED (mensuel). "
               "Benchmarks quotidiens : FRED (US) · BCE (courbe AAA). Trajectoires : FMI · WEO. "
               "Maturité : DMO/OCDE (indicatif). Dépenses publiques : FMI · WEO. "
               "Consommation finale : Banque mondiale.")


def stamp_meta(countries, n_fresh, mode, struct_ts):
    """Méta HORODATÉE : le front s'en sert pour afficher « màj il y a X min » et pour
    basculer la pastille en « valeurs figées » si le cache décroche (au lieu d'afficher
    un point vert « taux du jour » sur des chiffres vieux de 3 jours)."""
    ld = ""
    for c in countries.values():
        y = c.get("y10") or {}
        if y.get("live") and (y.get("date") or "") > ld:
            ld = y.get("date") or ""
    return {
        "sources": SOURCES_TXT,
        "cur_year": CUR_YEAR,
        "n_countries": len(countries),
        "n_live": sum(1 for c in countries.values() if (c.get("y10") or {}).get("live")),
        "n_fresh": n_fresh,
        "live_date": ld,
        "built_at": time.strftime("%Y-%m-%d %H:%M"),   # heure LOCALE (lisible dans les logs)
        "built_ts": int(time.time()),                   # epoch → « il y a X min » côté front
        "struct_ts": struct_ts,                         # dernier run COMPLET (WEO/mensuel)
        "mode": mode,
        "refresh_min": 120,                             # cadence launchd annoncée au front
        "bench_note": "Taux pays = valeur du jour (TradingEconomics) quand dispo, sinon dernier point mensuel.",
    }


def build_live(prev):
    """Run léger : taux du jour + benchmarks quotidiens, structure WEO reprise du cache."""
    print("→ Benchmarks quotidiens (US FRED, euro BCE)…")
    bench, _ = fetch_bench()
    if bench is None:
        bench = prev.get("bench") or {}
        sys.stderr.write("[WARN] benchmarks indisponibles — benchmarks précédents conservés\n")

    print("→ Taux 10 ans LIVE (TradingEconomics)…")
    live = fetch_live_all()
    fresh = set(live)
    print(f"   {len(fresh)}/{len(TE_SLUG)} pays rafraîchis")

    # ── SAFEGUARD : un run live qui ne rafraîchit (presque) rien ne doit RIEN écrire.
    # Sinon on republierait les mêmes chiffres avec un horodatage neuf = mensonge de
    # fraîcheur (le mtime redevient frais et le watchdog croit le job réparé).
    min_fresh = max(10, int(0.4 * len(TE_SLUG)))
    if len(fresh) < min_fresh:
        sys.stderr.write(f"[ABORT] live : {len(fresh)}/{len(TE_SLUG)} pays rafraîchis "
                         f"(< {min_fresh}) — TradingEconomics probablement bloqué. "
                         "Cache existant CONSERVÉ, aucune écriture.\n")
        sys.exit(1)

    countries = json.loads(json.dumps(prev.get("countries") or {}))   # copie profonde
    de_v = live["DEU"][0] if "DEU" in live else (countries.get("DEU", {}).get("y10") or {}).get("v")
    n_kept = 0
    for a3, e in countries.items():
        lv = live.get(a3)
        if lv:
            apply_live(e, lv[0], lv[1], True, de_v)
        else:
            # pays raté ce coup-ci : on garde sa dernière valeur connue (et on recalcule
            # juste son spread sur le Bund du jour pour rester cohérent avec le tableau)
            y = e.get("y10") or {}
            if y.get("v") is not None:
                y["fresh"] = False
                y["src"] = "TradingEconomics (dernière valeur connue)"
                e["spread_bund"] = round((y["v"] - de_v) * 100) if de_v is not None else None
            n_kept += 1
    if n_kept:
        print(f"   {n_kept} pays sur dernière valeur connue")
    return ({"meta": stamp_meta(countries, len(fresh), "live",
                                int((prev.get("meta") or {}).get("struct_ts") or 0)),
             "bench": bench, "countries": countries},
            len(fresh))


# ── Colonnes STRUCTURELLES du tableau : ce que la vue affiche pour TOUS les pays.
# avg_maturity, rollover_pct et gfn_gdp en sont exclus : curés (DMO/OCDE) pour ~22 pays
# seulement, une couverture partielle y est NORMALE et ne doit pas déclencher d'alerte.
REQUIS_STRUCT = ("debt_gdp", "cost_avg", "cost_marg", "growth", "prim_bal", "gov_exp", "cons")


def _couverture(countries, champ):
    """Nombre de pays où ce champ porte une valeur."""
    return sum(1 for e in (countries or {}).values() if not _weo_vide(e.get(champ)))


def champs_structurels_manquants(countries):
    """Colonnes structurelles vides pour plus de la moitié des pays."""
    n = len(countries or {})
    if not n:
        return []
    return [c for c in REQUIS_STRUCT if _couverture(countries, c) * 2 < n]


def write_out(out, prev=None):
    countries = out["countries"]
    # ── SAFEGUARD anti-régression : ne JAMAIS écraser un cache valide par un run vide ──
    # (2026-07-19 : FRED a échoué transitoirement → cache 0 pays écrasé → vue « 0/0 pays ».)
    MIN_COUNTRIES = 10
    if len(countries) < MIN_COUNTRIES:
        sys.stderr.write(
            f"[ABORT] {len(countries)} pays (< {MIN_COUNTRIES}) — sources probablement en panne "
            "(FRED/OCDE/TE). Cache existant CONSERVÉ, aucune écriture.\n")
        sys.exit(1)

    # ── SAFEGUARD COLONNE (2026-09-12) : une colonne qui EXISTAIT ne doit jamais
    # disparaître en silence. Ce jour-là, la copie du collecteur lancée par launchd
    # datait du 29/08 et ignorait growth/prim_bal/gov_exp/cons : le tableau affichait
    # « n.d. » sur quatre colonnes et vingt-sept pays, et rien ne le signalait — ni le
    # journal, ni la page, qui se contente d'écrire « n.d. » quand la valeur manque.
    prev_c = (prev or {}).get("countries") or {}
    if prev_c:
        seuil = max(10, len(prev_c) // 2)
        perdus = [c for c in REQUIS_STRUCT
                  if _couverture(prev_c, c) >= seuil and _couverture(countries, c) == 0]
        if perdus:
            sys.stderr.write(
                "[ABORT] colonne(s) perdue(s) : " + ", ".join(perdus) +
                " — présentes dans le cache précédent, vides partout ici. Cache existant "
                "CONSERVÉ, aucune écriture (script périmé, ou source structurellement en panne).\n")
            sys.exit(1)

    blob = json.dumps(out, ensure_ascii=False, separators=(",", ":"))
    hdr = "/* atlas_debt_cache.js — Dette souveraine (FRED/BCE/FMI) */"
    for base in CACHES:
        try:
            os.makedirs(os.path.dirname(base), exist_ok=True)
            # écriture ATOMIQUE : un lecteur (site local, deploy) ne doit jamais tomber
            # sur un JSON à moitié écrit → JSON.parse cassé côté page.
            for ext, txt in ((".json", blob),
                             (".js", hdr + "\nwindow.__ATLAS_DEBT__ = " + blob + ";\n")):
                tmp = base + ext + ".tmp"
                with open(tmp, "w", encoding="utf-8") as f:
                    f.write(txt)
                os.replace(tmp, base + ext)
            print(f"écrit {base}.json ({len(blob)//1024} Ko)")
        except Exception as e:
            sys.stderr.write(f"[WARN] écriture {base}: {e}\n")


def main():
    mode = "auto"
    for a in sys.argv[1:]:
        if a in ("--full", "--live", "--auto"):
            mode = a[2:]
    prev = load_prev()
    # Une structure AMPUTÉE ne doit pas se perpétuer : le mode live RECOPIE la structure
    # du cache précédent, donc un cache écrit par un script périmé resterait troué à
    # chaque passage (12/09 : quatre colonnes « n.d. » toutes les deux heures). On repasse
    # en full, le seul mode qui reconstruise ces colonnes.
    manquants = champs_structurels_manquants((prev or {}).get("countries") or {})
    if mode != "full" and prev and manquants:
        sys.stderr.write("[WARN] structure incomplète dans le cache ({}) — run FULL forcé\n"
                         .format(", ".join(manquants)))
        mode = "full"
    if mode == "auto":
        st = int(((prev or {}).get("meta") or {}).get("struct_ts") or 0)
        age_h = (time.time() - st) / 3600.0 if st else 1e9
        n_prev = len((prev or {}).get("countries") or {})
        mode = "live" if (prev and n_prev >= 10 and age_h < STRUCT_MAX_H) else "full"
        print(f"→ mode {mode} (structure vieille de "
              f"{'∞' if age_h > 1e6 else round(age_h, 1)} h, {n_prev} pays en cache)")
    if mode == "live" and not prev:
        mode = "full"

    out, n_fresh = build_live(prev) if mode == "live" else build_full(prev)
    write_out(out)
    m = out["meta"]
    print(f"OK — {m['n_countries']} pays · {n_fresh} taux rafraîchis · "
          f"{m['n_live']} live · mode {m['mode']} · {m['built_at']}.")


if __name__ == "__main__":
    main()

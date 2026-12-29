#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Cache « Atlas — HAUTE FRÉQUENCE » : séries MENSUELLES pour la carte.

Pourquoi ce fichier existe
--------------------------
La carte colorait l'inflation avec la projection ANNUELLE du FMI (WEO) : un chiffre
2026 qui n'est pas une observation. Le FMI publie pourtant l'IPC MENSUEL, observé,
pour ~168 pays. À couverture presque égale on remplace une prévision par un fait,
et on gagne la possibilité de comparer les pays AU MÊME MOIS.

Source : api.imf.org (SDMX 2.1). L'ancien endpoint `dataservices.imf.org` ne résout
plus (retiré) ; l'API `data.imf.org` l'a remplacé.

⚠ LA CLÉ SDMX EST L'OBSTACLE (3 h perdues à tâtonner le 2026-08-09). Elle ne suit PAS
la convention habituelle `FREQ.REF_AREA.INDICATOR`. L'ordre réel se lit dans la DSD :

    CPI (DSD_CPI 5.0.0) : COUNTRY . INDEX_TYPE . COICOP_1999 . TYPE_OF_TRANSFORMATION . FREQUENCY
    ER  (DSD_ER_PUB 4.0.0) : COUNTRY . INDICATOR . TYPE_OF_TRANSFORMATION . FREQUENCY

  - COUNTRY est en **ISO3** (FRA), pas en ISO2.
  - 5 dimensions = **4 points** dans l'URL. Un point de trop et l'API répond
    HTTP 200 avec une enveloppe VIDE — aucune erreur, aucun message. C'est le piège.
  - Pour retrouver l'ordre si la version change :
      GET /dataflow/IMF.STA/CPI                     → réf. de la DSD
      GET /datastructure/IMF.STA/DSD_CPI/5.0.0      → <str:Dimension id=… position=…>
      GET /codelist/IMF/CL_COUNTRY/1.6.0            → les codes pays

Sortie : atlas_hf_cache.json (+ jumeau .js pour le repli file://), 5ᵉ cache paresseux
de l'Atlas, sur le modèle des caches hydrocarbures et trimestriel. N'écrit RIEN dans
atlas_detail_cache.json : ce collecteur est volontairement indépendant.
"""
import json
import os
import sys
import time
import re
from datetime import datetime, timezone

try:
    from curl_cffi import requests as rq
    GET = lambda u, t=180: rq.get(u, impersonate="chrome120", timeout=t)
except ImportError:
    import requests as _rq
    GET = lambda u, t=180: _rq.get(u, timeout=t, headers={"User-Agent": "Mozilla/5.0"})

BASE = "https://api.imf.org/external/sdmx/2.1/data/"
NOW = datetime.now(timezone.utc)
OUT_DIRS = [
    os.path.expanduser("~/Library/Caches/site_crypto_finance"),
    os.path.expanduser("~/Desktop/Site_Crypto_Finance"),
]
MIN_PAYS = 80          # en dessous, on considère la collecte ratée et on garde l'ancien cache


def http_xml(url, tries=4):
    for i in range(tries):
        try:
            r = GET(url, 300)
            if r.status_code == 200 and len(r.text) > 400:
                return r.text
            sys.stderr.write(f"[HF] HTTP {r.status_code} ({len(r.text)} o) — essai {i+1}\n")
        except Exception as e:
            sys.stderr.write(f"[HF] {str(e)[:90]} — essai {i+1}\n")
        time.sleep(2 + 3 * i)
    return None


MAX_PER = f"{NOW.year}-{NOW.month:02d}"   # borne : un mois d'observation ne peut pas être futur


def parse_series(xml):
    """{iso3: {'YYYY-MM': valeur}} depuis une réponse StructureSpecificData.
    Écarte les périodes FUTURES : la série ER du Zimbabwe portait un point 2027-03
    à 0,0 (millésime aberrant côté FMI) qui serait devenu le « dernier mois »
    et aurait vidé la carte."""
    out = {}
    for attrs, body in re.findall(r"<Series ([^>]*)>(.*?)</Series>", xml, re.S):
        m = re.search(r'COUNTRY="([^"]+)"', attrs)
        if not m:
            continue
        a3 = m.group(1)
        d = out.setdefault(a3, {})
        for obs in re.findall(r"<Obs ([^>]*?)/?>", body):
            tp = re.search(r'TIME_PERIOD="([^"]+)"', obs)
            v = re.search(r'OBS_VALUE="([^"]+)"', obs)
            if not (tp and v):
                continue
            per = tp.group(1).replace("-M", "-")        # 2026-M06 → 2026-06
            if per > MAX_PER:
                continue
            try:
                d[per] = float(v.group(1))
            except ValueError:
                pass
    return out


def pack(month_map, rnd=1):
    """{'YYYY-MM': v} → {s:'YYYY-MM', v:[...]} dense, trous à null."""
    if not month_map:
        return None
    def idx(p):
        y, m = p.split("-")
        return int(y) * 12 + int(m) - 1
    ks = sorted(month_map)
    i0, i1 = idx(ks[0]), idx(ks[-1])
    vals = [None] * (i1 - i0 + 1)
    for p, v in month_map.items():
        vals[idx(p) - i0] = round(v, rnd)
    return {"s": ks[0], "v": vals}


def fetch_cpi_yoy():
    """IPC total, variation sur un an, mensuel, tous pays. ~168 pays."""
    xml = http_xml(BASE + "IMF.STA,CPI/.._T.YOY_PCH_PA_PT.M?startPeriod=2000-01")
    if not xml:
        return {}
    raw = parse_series(xml)
    print(f"[HF] IPC mensuel : {len(raw)} pays")
    return {a3: pack(d, 1) for a3, d in raw.items() if d}


# Zone euro : le FMI ne publie PAS de XDC_USD pour les membres (leur monnaie n'est plus
# nationale) — la France, l'Allemagne, l'Italie… seraient hachurées sur la carte. Le taux
# euro/dollar est disponible sous USA.EUR_XDC : on le recopie sur les 20 membres, ce que
# fait aussi la Banque mondiale pour sa série annuelle.
EURO = ["AUT", "BEL", "HRV", "CYP", "EST", "FIN", "FRA", "DEU", "GRC", "IRL",
        "ITA", "LVA", "LTU", "LUX", "MLT", "NLD", "PRT", "SVK", "SVN", "ESP"]


def yoy(d):
    """{mois: niveau} → {mois: variation sur un an en %}."""
    out = {}
    for p, v in d.items():
        y, m = p.split("-")
        prev = d.get(f"{int(y)-1}-{m}")
        if prev and v and prev > 0:
            out[p] = (v / prev - 1.0) * 100.0
    return out


def fetch_fx_dep():
    """Taux de change LCU/USD mensuel → dépréciation sur un an, en %.
    Signe : POSITIF = la monnaie perd de la valeur face au dollar (le taux LCU/USD monte).
    ⚠ PA_RT (moyenne de période) et NON EOP_RT (fin de période) : c'est la convention de
    la série annuelle déjà servie par l'Atlas (Banque mondiale PA.NUS.FCRF). Sans ce
    filtre, les deux variantes reviennent et la dernière écrase l'autre au hasard."""
    xml = http_xml(BASE + "IMF.STA,ER/.XDC_USD.PA_RT.M?startPeriod=2000-01")
    if not xml:
        return {}
    raw = parse_series(xml)
    eur = http_xml(BASE + "IMF.STA,ER/USA.EUR_XDC.PA_RT.M?startPeriod=2000-01")
    if eur:
        e = parse_series(eur).get("USA")
        if e:
            for a3 in EURO:
                raw[a3] = dict(e)      # remplace toute série pré-euro résiduelle
            print(f"[HF] zone euro : {len(EURO)} membres alimentés par le taux euro/dollar")
    out = {}
    for a3, d in raw.items():
        dep = yoy(d)
        if dep:
            out[a3] = pack(dep, 1)
    print(f"[HF] Dépréciation mensuelle : {len(out)} pays")
    return out


def coverage(series_by_country):
    """{mois: nb de pays} — sert au journal ET au contrôle de non-régression."""
    cov = {}
    for a3, s in series_by_country.items():
        if not s:
            continue
        y, m = s["s"].split("-")
        base = int(y) * 12 + int(m) - 1
        for i, v in enumerate(s["v"]):
            if v is None:
                continue
            t = base + i
            per = f"{t//12}-{t%12+1:02d}"
            cov[per] = cov.get(per, 0) + 1
    return cov


def precedent():
    """Les séries du passage d'avant : {"infl_m": {iso3: série}, "fx_dep_m": {…}}."""
    for d in OUT_DIRS:
        try:
            with open(os.path.join(d, "atlas_hf_cache.json"), encoding="utf-8") as f:
                pays = json.load(f)["countries"]
        except (OSError, ValueError, KeyError):
            continue
        return {k: {a3: s[k] for a3, s in pays.items() if s.get(k)}
                for k in ("infl_m", "fx_dep_m")}
    return {"infl_m": {}, "fx_dep_m": {}}


def reprendre(neuf, ancien, lab):
    """Jamais du vide par-dessus du bon. Une des deux requêtes en échec vidait la
    moitié de l'Atlas ; un pays que le FMI ne renvoie pas ce jour-là disparaissait."""
    if len(neuf) < MIN_PAYS:
        sys.stderr.write(f"[HF] {lab} : {len(neuf)} pays seulement, passage précédent conservé\n")
        return dict(ancien)
    perdus = sorted(set(ancien) - set(neuf))
    if perdus:
        print(f"[HF] {lab} : {len(perdus)} pays absents, série précédente gardée : {' '.join(perdus)}")
    return {**{a: ancien[a] for a in perdus}, **neuf}


def main():
    cpi = fetch_cpi_yoy()
    fx = fetch_fx_dep()
    if len(cpi) < MIN_PAYS and len(fx) < MIN_PAYS:
        sys.stderr.write("[HF] ÉCHEC : trop peu de pays, cache PRÉCÉDENT conservé\n")
        return 1
    avant = precedent()
    cpi = reprendre(cpi, avant["infl_m"], "IPC")
    fx = reprendre(fx, avant["fx_dep_m"], "change")

    countries = {}
    for a3, s in cpi.items():
        if s:
            countries.setdefault(a3, {})["infl_m"] = s
    for a3, s in fx.items():
        if s:
            countries.setdefault(a3, {})["fx_dep_m"] = s

    cov_i, cov_f = coverage(cpi), coverage(fx)
    for lab, cov in (("IPC", cov_i), ("change", cov_f)):
        derniers = sorted(cov)[-6:]
        print(f"[HF] couverture {lab} : " + " · ".join(f"{m}:{cov[m]}" for m in derniers))

    payload = {
        "meta": {
            "updated_at": NOW.isoformat(timespec="seconds"),
            "updated_at_unix": int(time.time()),
            "source": "FMI · api.imf.org (SDMX 2.1) — CPI et ER, séries mensuelles observées",
            "n_countries": len(countries),
            # Couverture mois par mois : le front s'en sert pour choisir le mois de
            # référence (le plus récent assez couvert) sans avoir à balayer les séries.
            "coverage": {"infl_m": cov_i, "fx_dep_m": cov_f},
        },
        "countries": countries,
    }
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    for d in OUT_DIRS:
        if not os.path.isdir(d):
            continue
        for name, txt in (("atlas_hf_cache.json", body),
                          ("atlas_hf_cache.js",
                           f"/* atlas_hf_cache.js — généré {NOW.isoformat(timespec='seconds')} */\n"
                           f"window.__ATLAS_HF__ = {body};")):
            p = os.path.join(d, name)
            tmp = p + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                f.write(txt)
            os.replace(tmp, p)          # écriture atomique : jamais de fichier à moitié écrit
        print(f"[HF] écrit {d}/atlas_hf_cache.json ({len(body)/1e6:.2f} Mo)")
    print(f"[HF] OK · {len(countries)} pays")
    return 0


if __name__ == "__main__":
    sys.exit(main())

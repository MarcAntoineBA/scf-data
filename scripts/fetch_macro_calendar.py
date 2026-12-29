#!/usr/bin/env python3
"""Fetch calendar macro 3-étoiles via Investing.com.

Source : POST https://www.investing.com/economic-calendar/Service/getCalendarFilteredData
Filtres : importance[]=3 (High Volatility uniquement) + multi-pays G7+APAC
Couverture : 60 jours glissants (today → today+60).

Injecte un bloc JS `window.__MACRO_CAL_LIVE__` dans News_Crypto.html.
"""
import fcntl
import html as html_lib
import json
import os
import re
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

# Fuseau dans lequel Investing.com (parametre timeZone=8) ET Nasdaq servent leurs heures.
# ZoneInfo applique la vraie regle de changement d'heure des Etats-Unis, qui ne
# tombe PAS aux memes dates qu'en Europe : figer l'offset decale tout le
# calendrier une partie de l'annee.
ET = ZoneInfo("America/New_York")

CACHE_DIR = Path.home() / "Library" / "Caches" / "site_crypto_finance"
CACHE_DIR.mkdir(parents=True, exist_ok=True)
CACHE_FILE = CACHE_DIR / "macro_calendar_cache.json"
JS_CACHE = CACHE_DIR / "macro_cal_live.js"
HTML_FILE = Path.home() / "Desktop/Site_Crypto_Finance/News_Crypto.html"
CACHE_MAX_HOURS = 1

# ── Planification calée sur les releases (mode --auto, lancé par launchd) ──
# En dehors des fenêtres de publication : réveil launchd toutes les 10 min mais
# sortie immédiate SANS réseau. À l'approche d'un event 3★ : rafale (poll 60 s)
# jusqu'à capter la valeur publiée, puis propagation snapshot + deploy.
POLL_SEC           = 60          # intervalle de poll pendant une rafale
ARM_LOOKAHEAD      = 16 * 60     # arme la rafale si une release 3★ est < 16 min devant
BURST_WINDOW       = 25 * 60     # reste en éveil jusqu'à 25 min après la release tant que l'actual est vide
MAX_BURST          = 30 * 60     # plafond dur de durée d'une rafale
BASELINE_REFRESH_H = 6           # refetch réseau au moins toutes les 6h (schedule/prévisions) même sans release
LOCK_FILE          = CACHE_DIR / "macro_calendar.lock"
SNAPSHOT_LABEL     = "scf.snapshot"   # CACHE_DIR → racine repo + origin/main (vue locale)
DEPLOY_LABEL       = "scf.cfdeploy"    # build_public : racine → public/ → pages.dev

API = "https://www.investing.com/economic-calendar/Service/getCalendarFilteredData"
UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120 Safari/537.36"

# Investing.com country IDs (G7 + APAC majors)
COUNTRY_IDS = {
    5: "USA",
    72: "Zone Euro",
    17: "Allemagne",
    4: "Royaume-Uni",
    35: "Japon",
    37: "Chine",
    12: "Suisse",
    6: "Canada",
    25: "Australie",
}

# data-img_key (flag) → label FR pour l'event
COUNTRY_LABEL = {
    "United_States": "USA",
    "Euro_Zone": "Zone Euro",
    "Europe": "Zone Euro",
    "Germany": "Allemagne",
    "United_Kingdom": "Royaume-Uni",
    "Japan": "Japon",
    "China": "Chine",
    "Switzerland": "Suisse",
    "Canada": "Canada",
    "Australia": "Australie",
}

# Mots-clés event → impact crypto historique + biais directionnel
# (parcouru dans l'ordre, premier match gagne)
EVENT_RULES = [
    # FOMC / Fed
    (r"federal funds rate|fomc statement|fomc economic projections|fomc press conference",
     "±4.2%", "neut", "Surveiller le dot plot et le ton du discours."),
    (r"fomc minutes",                  "±2.0%", "neut", "Détails des dissents et bilan des risques."),
    (r"\bfed (chair|chairman) [a-z]+ speaks", "±2.5%", "neut",
     "Tout commentaire sur l'inflation ou le rythme de baisse des taux est market-moving."),
    # ECB / BCE
    (r"ecb (interest|main refinancing) rate|ecb monetary policy", "±1.5%", "neut",
     "Impact indirect sur BTC via EUR/USD et appétit pour le risque."),
    (r"ecb press conference", "±1.3%", "neut", ""),
    # BoE / BoJ
    (r"\bboe (interest )?rate|official bank rate", "±0.8%", "neut", ""),
    (r"\bboj (interest )?rate|monetary policy statement.*jpy|boj policy rate", "±1.0%", "neut",
     "Impact yen / carry trade global."),
    # CPI
    (r"core cpi.*y/y|core cpi.*yoy",   "±3.5%", "bull", "Core CPI = mesure préférée Fed pour l'inflation tendancielle."),
    (r"\bcpi\b.*y/y|\bcpi\b.*yoy",     "±3.8%", "bull",
     "CPI < consensus = favorable crypto. CPI > consensus = pression baissière."),
    (r"\bcpi\b.*m/m|\bcpi\b.*mom",     "±3.0%", "bull", ""),
    (r"\bcpi\b",                       "±3.5%", "bull", ""),
    # PCE
    (r"core pce",                      "±2.9%", "bull", "Indicateur d'inflation préféré de la Fed."),
    (r"\bpce\b",                       "±2.5%", "bull", ""),
    # NFP / Employment
    (r"nonfarm payrolls",              "±1.8%", "neut",
     "Bon NFP = risque hawkishness Fed = légèrement négatif crypto."),
    (r"adp nonfarm",                   "±0.9%", "neut", "Indicateur avancé du NFP officiel."),
    (r"unemployment rate",             "±1.2%", "neut",
     "Hausse du chômage = Fed plus dovish = haussier risk-on."),
    (r"average hourly earnings",       "±1.0%", "neut",
     "Pression salariale = inflation collante."),
    (r"initial jobless claims",        "±0.6%", "neut", "Indicateur hebdomadaire."),
    # GDP
    (r"\bgdp\b.*q/q|\bgdp\b.*qoq",     "±2.1%", "neut", "PIB < 2% = Fed plus dovish = haussier crypto."),
    (r"\bgdp\b.*y/y|\bgdp\b.*yoy",     "±1.8%", "neut", ""),
    (r"\bgdp\b.*m/m|\bgdp\b.*mom",     "±1.0%", "neut", ""),
    (r"\bgdp\b",                       "±1.6%", "neut", ""),
    # PPI
    (r"core ppi",                      "±1.5%", "neut", "Précurseur du Core CPI."),
    (r"\bppi\b",                       "±1.5%", "neut", "Précurseur du CPI."),
    # ISM / PMI
    (r"ism manufacturing pmi|ism manufacturing prices", "±1.3%", "neut", "PMI < 50 = contraction industrielle."),
    (r"ism non.manufacturing|ism services", "±1.2%", "neut", ""),
    (r"s&p global (manufacturing|services|composite) pmi", "±0.8%", "neut", ""),
    # Retail
    (r"retail sales|core retail sales", "±1.4%", "neut", "Ventes faibles = consommateur affaibli = Fed dovish."),
    # Confidence
    (r"cb consumer confidence|consumer confidence", "±0.8%", "neut", ""),
    (r"\bum consumer sentiment|michigan", "±0.7%", "neut", ""),
    # Real estate
    (r"existing home sales|new home sales|building permits|housing starts", "±0.4%", "neut", ""),
    # JOLTS
    (r"jolts job openings",            "±0.7%", "neut", "Job openings = mesure tension marché du travail."),
    # Crude oil inventories
    (r"crude oil inventories",         "±0.3%", "neut", ""),
    # RBA / BoC
    (r"rba (interest )?rate|reserve bank of australia", "±0.6%", "neut", ""),
    (r"boc (interest )?rate|bank of canada", "±0.6%", "neut", ""),
]


def fetch_window(date_from, date_to):
    """POST vers Investing.com filtré 3-étoiles, date range custom."""
    body = []
    for cid in COUNTRY_IDS.keys():
        body.append(("country[]", str(cid)))
    body.append(("importance[]", "3"))
    body.append(("timeZone", "8"))  # 8 = ET (US Eastern)
    body.append(("timeFilter", "timeOnly"))
    body.append(("dateFrom", date_from))
    body.append(("dateTo", date_to))
    body.append(("submitFilters", "1"))
    body.append(("limit_from", "0"))
    data = urllib.parse.urlencode(body).encode("utf-8")
    req = urllib.request.Request(API, data=data, headers={
        "User-Agent": UA,
        "X-Requested-With": "XMLHttpRequest",
        "Content-Type": "application/x-www-form-urlencoded",
        "Accept": "application/json",
        "Origin": "https://www.investing.com",
        "Referer": "https://www.investing.com/economic-calendar/",
    })
    try:
        raw = urllib.request.urlopen(req, timeout=20).read()
        return json.loads(raw)
    except Exception as e:
        sys.stderr.write(f"[Macro] fetch err: {e}\n")
        return None


NASDAQ_CAL = "https://api.nasdaq.com/api/calendar/economicevents?date={}"

# Nasdaq nomme les pays en anglais ; on retrouve les libellés déjà utilisés par le site.
# Un pays absent de cette table est ignoré : le calendrier ne suit que ces économies,
# et laisser passer le reste noierait les publications qui comptent.
NASDAQ_PAYS = {
    "United States": "USA", "Euro Zone": "Zone Euro", "Germany": "Allemagne",
    "United Kingdom": "Royaume-Uni", "Japan": "Japon", "China": "Chine",
    "Switzerland": "Suisse", "Canada": "Canada", "France": "France",
    "Italy": "Italie", "Spain": "Espagne", "Australia": "Australie",
}


# ── Adresses réelles des indicateurs (récoltées sur Investing.com) ──────────
# L'API Nasdaq ne renvoie aucune adresse par événement : le repli mettait donc la
# même page d'accueil du calendrier sur toutes les lignes, et cliquer menait à un
# site où la donnée était introuvable. Elle ne dit pas non plus la période, d'où
# quatre lignes « GDP » indiscernables pour le Royaume-Uni.
# `investing_event_urls.json` est produit par `harvest_investing_urls.py`, lancé
# depuis une machine à IP résidentielle (Investing renvoie 403 depuis Actions).
TABLE_URLS = Path(__file__).resolve().parent / "investing_event_urls.json"
_urls_cache = None


def _table_urls():
    global _urls_cache
    if _urls_cache is None:
        try:
            _urls_cache = json.loads(TABLE_URLS.read_text(encoding="utf-8"))["entrees"]
        except Exception as e:
            # Absente ou illisible : on dégrade proprement vers l'ancien lien générique.
            sys.stderr.write(f"[Macro] table d'URLs indisponible ({e}) — liens génériques\n")
            _urls_cache = {}
    return _urls_cache


def resoudre_investing(pays, nom, prev, cons):
    """(url, période) de l'indicateur chez Investing. ('', '') s'il est inconnu."""
    variantes = _table_urls().get(f"{pays}|{nom.lower()}") or []
    if not variantes:
        return "", ""
    if len(variantes) == 1:
        return variantes[0]["url"], variantes[0].get("periode", "")
    # Homonymes : Nasdaq tait la période, mais les valeurs sont les mêmes des deux
    # côtés — le précédent d'abord (publié, donc stable), le consensus ensuite.
    for champ, valeur in (("prev", prev), ("cons", cons)):
        if not valeur:
            continue
        trouves = [v for v in variantes if v.get(champ) and v[champ] == valeur]
        if len(trouves) == 1:
            return trouves[0]["url"], trouves[0].get("periode", "")
    # Départage impossible (table vieillie, valeurs décalées) : on renvoie la
    # première variante. C'est la page du BON indicateur, seul l'onglet de période
    # peut être à côté — sans commune mesure avec le lien générique d'avant.
    return variantes[0]["url"], ""


def _get_nasdaq(j):
    req = urllib.request.Request(NASDAQ_CAL.format(j), headers={
        "User-Agent": UA, "Accept": "application/json"})
    return json.loads(urllib.request.urlopen(req, timeout=25).read())


def fetch_window_nasdaq(date_from, date_to):
    """Repli quand Investing.com refuse l'adresse IP (403 depuis un datacenter).

    DIFFÉRENCE ASSUMÉE : Investing était filtré sur les publications « 3 étoiles ».
    Nasdaq ne note pas l'importance — on ne peut donc pas reproduire ce filtre, et
    inventer une note d'importance reviendrait à décider soi-même de ce qui compte.
    On retient à la place les événements que le site sait déjà interpréter (ceux qui
    correspondent à une règle de `classify`), ce qui est un critère explicite et
    vérifiable. Les autres sont écartés.
    """
    events, jour = [], datetime.strptime(date_from, "%Y-%m-%d")
    fin = datetime.strptime(date_to, "%Y-%m-%d")
    maintenant = datetime.now(timezone.utc)
    masques = 0
    while jour <= fin:
        j = jour.strftime("%Y-%m-%d")
        try:
            rows = (_get_nasdaq(j).get("data") or {}).get("rows") or []
        except Exception as e:
            sys.stderr.write(f"[Macro] repli Nasdaq {j} err: {e}\n")
            jour += timedelta(days=1)
            continue

        for r in rows:
            pays = NASDAQ_PAYS.get((r.get("country") or "").strip())
            if not pays:
                continue
            nom = (r.get("eventName") or "").strip()

            def propre(v):
                """Nasdaq remplit les valeurs absentes par une espace insécable HTML.
                Sans décodage, « &nbsp; » s'afficherait tel quel dans le calendrier —
                et pire, passerait pour une valeur PUBLIÉE, donc pour un événement déjà
                sorti alors qu'il est à venir."""
                v = html_lib.unescape((v or "").strip()).replace("\xa0", " ").strip()
                return "" if v in ("", "-", "--", "—") else v

            actual, cons, prev = (propre(r.get("actual")), propre(r.get("consensus")),
                                  propre(r.get("previous")))

            # Lien réel + période, récupérés sur Investing (cf. resoudre_investing).
            url, periode = resoudre_investing(pays, nom, prev, cons)
            # « GDP » + « QoQ » → « GDP (QoQ) ». Sans ça, le Royaume-Uni aligne
            # quatre lignes « GDP » identiques dont rien ne distingue la période.
            nom_affiche = f"{nom} ({periode})" if periode else nom

            # La période enrichit aussi la classification : la règle `\bgdp\b.*qoq`
            # (±2.1%) ne pouvait jamais matcher un nom Nasdaq nu. On retombe sur le
            # nom brut si le nom enrichi ne déclenche aucune règle.
            btc, direction, note = classify(nom_affiche)
            if not btc and not note:
                btc, direction, note = classify(nom)
            if not btc and not note:
                continue                      # publication que le site ne sait pas lire
            # Le filtre de rétention porte sur la CLASSIFICATION (le site sait lire
            # un CPI) ; l'attribution de la réaction, elle, porte sur le PAYS. Les
            # inverser retirerait du calendrier toutes les publications étrangères.
            btc, direction, note = reaction_btc(nom_affiche, pays, btc, direction, note)

            # ── HEURE : le champ Nasdaq s'appelle « gmt » mais porte l'heure de
            # NEW YORK. Vérifié le 2026-08-13 : le CPI US y figure à 08:30, son
            # heure de publication à New York (14:30 à Paris) ; le CPI allemand à
            # 02:00, soit 08:00 à Berlin, l'heure réelle. Le lire comme de l'UTC
            # décalait TOUT le calendrier de 4 à 6 heures selon la saison.
            hh, mm = 12, 0
            gmt = (r.get("gmt") or "").strip()
            if ":" in gmt:
                try:
                    hh, mm = (int(x) for x in gmt.split(":")[:2])
                except ValueError:
                    hh, mm = 12, 0
            quand = datetime(jour.year, jour.month, jour.day, hh, mm, tzinfo=ET)
            iso = quand.isoformat()

            # ── VALEUR PUBLIÉE : Nasdaq sert parfois un « actual » pour un
            # événement qui n'a pas encore eu lieu (constaté le 2026-08-13 : le PPI
            # US et les Jobless Claims du 14 étaient déjà chiffrés le 13 au soir).
            # Une valeur que personne n'a publiée ne doit pas s'afficher comme
            # publiée : tant que l'heure prévue est devant nous, on l'ignore.
            if actual and quand > maintenant:
                actual = ""
                masques += 1

            sub = [pays] + ([f"prév. {cons}"] if cons else []) + \
                  ([f"préc. {prev}"] if prev else []) + ["source Nasdaq"]
            events.append({
                "date": iso, "name": nom_affiche, "sub": " · ".join(sub), "region": pays,
                "actual": actual, "forecast": cons, "previous": prev,
                "impact": "high", "cat": "macro",
                "btcHist": btc, "btcDir": direction, "note": note,
                "url": url or "https://www.nasdaq.com/market-activity/economic-calendar",
                "source": "nasdaq",
            })
        jour += timedelta(days=1)

    if masques:
        sys.stderr.write(f"[Macro] {masques} valeur(s) Nasdaq ignorée(s) : "
                         f"événement encore à venir\n")
    events.sort(key=lambda x: x["date"])
    return events


def classify(name):
    """Mappe le nom de l'event vers (btcHist, btcDir, note).

    ⚠ Ne lit QUE le nom : « CPI » matche aussi bien le CPI américain que le CPI
    français. C'est voulu — cette fonction dit « le site sait lire ce type de
    publication », elle ne dit pas à qui la réaction appartient. Voir
    `reaction_btc()`, qui tranche ça, et sans qui le calendrier ment.
    """
    n = name.lower()
    for rgx, btc, direction, note in EVENT_RULES:
        if re.search(rgx, n, re.IGNORECASE):
            return btc, direction, note
    return "", "neut", ""


# ──────────────────────────────────────────────────────────────────────────────
#  À QUI APPARTIENT LA RÉACTION DU BITCOIN
# ──────────────────────────────────────────────────────────────────────────────
#  DÉFAUT PAYÉ LE 28/08/2026. Les amplitudes d'EVENT_RULES sont mesurées sur les
#  publications AMÉRICAINES. Or `classify()` ne lit que le nom : « French CPI »,
#  « Tokyo CPI » et « French PPI » héritaient de l'amplitude du CPI américain
#  (±3,8 %, « bull »). Le rapport public du matin en a tiré, en toutes lettres,
#  que le CPI français était une publication « à réaction potentielle sur le
#  bitcoin » — ce qui est faux : le bitcoin ne réagit pas à l'inflation française.
#
#  Une amplitude n'appartient qu'à la publication sur laquelle elle a été mesurée :
#  les statistiques américaines, et les décisions des banques centrales que la
#  règle NOMME (BCE, BoE, BoJ — dont la note dit déjà « impact indirect »).
#  Partout ailleurs le champ reste VIDE, et l'événement reste au calendrier : il a
#  sa place, il n'a simplement pas de réaction bitcoin attribuée. Vide se lit « on
#  ne sait pas » ; un chiffre emprunté se lit « on sait », et c'est un mensonge.
#
#  SECOND DÉFAUT, AUDIT DU 24/09/2026 : la règle contenait « interest rate
#  decision » et « monetary policy », qui NE NOMMENT AUCUNE BANQUE. La RBA
#  (Australie), la BoC (Canada) et la BNS (Suisse) passaient donc le filtre, et
#  la décision australienne recevait ±0,6 % de réaction bitcoin. La règle exige
#  désormais le NOM de la banque (Fed/FOMC, BCE, BoE, BoJ) ou un terme qui
#  n'appartient qu'à l'une d'elles (« main refinancing » = BCE, « official bank
#  rate » = BoE, « federal funds » = Fed). Garde : `selftest_banques_centrales()`.
PAYS_REACTION_BTC = {"USA"}
NOMME_UNE_BANQUE_CENTRALE = re.compile(
    r"\b(fed|fomc|federal reserve|federal funds|"
    r"ecb|bce|european central bank|main refinancing|"
    r"boe|bank of england|official bank rate|"
    r"boj|bank of japan)\b", re.IGNORECASE)


def reaction_btc(nom, pays, btc, direction, note):
    """Ne laisse l'amplitude qu'à la publication qui l'a réellement produite."""
    if pays in PAYS_REACTION_BTC or NOMME_UNE_BANQUE_CENTRALE.search(nom or ""):
        return btc, direction, note
    return "", "neut", ""


def parse_rows(html):
    """Extrait events 3-étoiles du HTML inline."""
    out = []
    seen = set()
    for m in re.finditer(
        r'<tr id="eventRowId_(\d+)"[^>]+data-event-datetime="([^"]+)"[^>]*>(.*?)</tr>',
        html, re.DOTALL,
    ):
        rid, dt_str, inner = m.groups()
        # Vérifie 3 étoiles (3x grayFullBullishIcon)
        bulls = inner.count("grayFullBullishIcon")
        if bulls < 3:
            continue
        # Pays / devise
        flag_m = re.search(r'class="ceFlags ([A-Za-z_]+)"', inner)
        country = flag_m.group(1) if flag_m else ""
        country_lbl = COUNTRY_LABEL.get(country, country.replace("_", " ") or "?")
        cur_m = re.search(r'class="left flagCur[^"]*"[^>]*>.*?\s+([A-Z]{3})', inner, re.DOTALL)
        currency = cur_m.group(1) if cur_m else ""
        # Nom de l'event + href réel (slug-id) vers la page Investing.com
        name_m = re.search(r'<a\s+([^>]*)>([^<]+)</a>', inner)
        href = ""
        name = ""
        if name_m:
            attrs, name = name_m.group(1), name_m.group(2).strip()
            href_m = re.search(r'href="([^"]+)"', attrs)
            if href_m:
                href = href_m.group(1)
        if not name:
            continue
        # URL de l'event : utilise le href réel (slug-id), fallback sur event-id
        if href.startswith("/"):
            event_url = "https://www.investing.com" + href
        elif href.startswith("http"):
            event_url = href
        else:
            event_url = f"https://www.investing.com/economic-calendar/event-{rid}"
        # Actuel / Prévision / Précédent. Les cellules Investing.com portent un id
        # (eventActual_/eventForecast_/eventPrevious_) et parfois un <span> de
        # couleur (redFont/greenFont) à l'intérieur -> on nettoie le contenu.
        def cell(pattern):
            m = re.search(pattern, inner, re.DOTALL)
            if not m:
                return ""
            raw = re.sub(r"<[^>]+>", "", m.group(1))
            return raw.replace("&nbsp;", "").strip()
        actual = cell(r'<td[^>]*id="eventActual_\d+"[^>]*>(.*?)</td>')
        forecast = cell(r'<td[^>]*id="eventForecast_\d+"[^>]*>(.*?)</td>')
        previous = cell(r'<td[^>]*id="eventPrevious_\d+"[^>]*>(.*?)</td>')
        # Fallback sur les classes si les id ne matchent pas (variantes de markup)
        if not forecast:
            forecast = cell(r'<td class="[^"]*forecast[^"]*"[^>]*>(.*?)</td>')
        if not previous:
            previous = cell(r'<td class="[^"]*prev[^"]*"[^>]*>(.*?)</td>')
        # Date : Investing renvoie l'heure SANS fuseau, dans celui demande par la
        # requete (timeZone=8 = US Eastern). On la localise avec la vraie regle
        # America/New_York, qui donne -04:00 l'ete et -05:00 l'hiver.
        # BUG CORRIGE 2026-08-10 : l'offset etait ecrit « -04:00 » en dur. Correct
        # de mars a octobre, FAUX D'UNE HEURE de novembre a mars — chaque CPI, NFP
        # ou decision Fed aurait ete annonce une heure trop tot pendant 4 mois,
        # sans aucun signal d'erreur. Voir selftest_timezone().
        try:
            dt = datetime.strptime(dt_str, "%Y/%m/%d %H:%M:%S")
        except ValueError:
            continue
        iso = dt.replace(tzinfo=ET).isoformat(timespec="seconds")
        key = (name, dt.strftime("%Y-%m-%d"))
        if key in seen:
            continue
        seen.add(key)

        btc, direction, note = classify(name)
        btc, direction, note = reaction_btc(name, country_lbl, btc, direction, note)
        sub_parts = [country_lbl]
        if forecast:
            sub_parts.append(f"prév. {forecast}")
        if previous:
            sub_parts.append(f"préc. {previous}")
        sub = " · ".join(sub_parts)

        out.append({
            "date": iso,
            "name": name,
            "sub": sub,
            "region": country_lbl,       # label pays FR (widget: colonne région)
            "actual": actual,            # valeur publiée (vide tant que non sortie)
            "forecast": forecast,        # consensus / prévision
            "previous": previous,        # publication précédente
            "impact": "high",  # toujours high (filtré 3 étoiles)
            "cat": "macro",
            "btcHist": btc,
            "btcDir": direction,
            "note": note,
            "url": event_url,
        })
    out.sort(key=lambda x: x["date"])
    return out


def inject_into_html(events):
    if not HTML_FILE.exists():
        sys.stderr.write(f"[Macro] {HTML_FILE} not found\n")
        return
    try:
        html = HTML_FILE.read_text()
    except PermissionError as e:
        sys.stderr.write(f"[Macro] HTML read blocked by TCC (ok from launchd): {e}\n")
        return
    block = (
        "// __MACRO_CAL_LIVE_START__\n"
        "  window.__MACRO_CAL_LIVE__ = " +
        json.dumps(events, ensure_ascii=False, separators=(",", ":")) + ";\n"
        "  window.__MACRO_CAL_UPDATED__ = " +
        json.dumps(datetime.now().strftime("%d/%m/%Y %H:%M")) + ";\n"
        "  // __MACRO_CAL_LIVE_END__"
    )
    bad_html = re.compile(
        r"\s*<!-- __MACRO_CAL_LIVE_START__ -->.*?<!-- __MACRO_CAL_LIVE_END__ -->",
        re.DOTALL,
    )
    if bad_html.search(html):
        html = bad_html.sub("", html)
    js_pattern = re.compile(
        r"// __MACRO_CAL_LIVE_START__.*?// __MACRO_CAL_LIVE_END__",
        re.DOTALL,
    )
    if js_pattern.search(html):
        html2 = js_pattern.sub(block, html)
        sys.stderr.write("[Macro] Replacing JS block\n")
    else:
        marker_match = re.search(r"(\s*)var\s+MACRO_EVENTS\s*=\s*", html)
        if not marker_match:
            sys.stderr.write("[Macro] Cannot find MACRO_EVENTS, abort\n")
            return
        idx = marker_match.start()
        html2 = html[:idx] + "\n  " + block + "\n" + html[idx:]
        sys.stderr.write("[Macro] First-time JS injection before MACRO_EVENTS\n")
    try:
        HTML_FILE.write_text(html2)
        sys.stderr.write(f"[Macro] Injected {len(events)} events\n")
    except PermissionError as e:
        sys.stderr.write(f"[Macro] HTML write blocked by TCC (ok from launchd): {e}\n")


# ──────────────────────────────────────────────────────────────────────────────
#  ARCHIVE DES VALEURS PUBLIÉES (ajout du 24/09/2026)
# ──────────────────────────────────────────────────────────────────────────────
#  Le cache ne couvre que « aujourd'hui → +60 j » : à 08h (Paris), le résultat
#  publié la veille au soir (décision FOMC à 20h, CPI à 14h30) en a DÉJÀ disparu,
#  et le rapport du matin ne pouvait plus citer le chiffre sorti. On garde donc à
#  part, en ajout seul, tout événement dont la valeur publiée (`actual`) est
#  connue. Le format du cache existant ne change pas (la page le lit).
#  Format : {"updated": iso, "events": [...]}, `updated` = dernière écriture
#  (le fichier n'est réécrit que si son contenu change). Lu par build_context.py.
ARCHIVE_FILE = CACHE_DIR / "macro_calendar_publie.json"
ARCHIVE_JOURS = 21
ARCHIVE_CHAMPS = ("date", "name", "region", "actual", "forecast", "previous",
                  "impact", "url")


def _cle_archive(e):
    """Clé = adresse + date. Le repli Nasdaq met la MÊME page générique du
    calendrier sur toutes ses lignes : l'adresse ne distingue alors plus rien
    (CPI m/m et a/a à la même minute), le nom s'ajoute à la clé."""
    url = (e.get("url") or "").strip()
    cle = f"{url}|{e.get('date') or ''}"
    if not url or url.rstrip("/").endswith("economic-calendar"):
        cle += "|" + (e.get("name") or "").strip()
    return cle


def _date_evt(e):
    try:
        dt = datetime.fromisoformat(e.get("date") or "")
    except (TypeError, ValueError):
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=ET)


def fusion_archive(archive, events, now):
    """Fusion PURE (testable) : renvoie la nouvelle liste d'archive.
    Ajoute/met à jour les événements dont `actual` est non vide, retire ceux de
    plus de ARCHIVE_JOURS jours. Un événement déjà archivé dont l'actual
    redevient vide dans la source n'est PAS effacé : la valeur a été publiée."""
    idx = {}
    for a in archive or []:
        if isinstance(a, dict):
            idx[_cle_archive(a)] = a
    for e in events or []:
        if not (e.get("actual") or "").strip():
            continue
        rec = {k: (e.get(k) or "") for k in ARCHIVE_CHAMPS}
        idx[_cle_archive(rec)] = rec
    limite = now - timedelta(days=ARCHIVE_JOURS)
    garde = [a for a in idx.values() if (_date_evt(a) or limite) > limite]
    garde.sort(key=lambda a: (_date_evt(a) or limite, a.get("name") or ""))
    return garde


def archive_publies(events, now=None, fichier=None):
    """Fusionne `events` dans l'archive ; écriture atomique (tmp + os.replace)."""
    fichier = fichier or ARCHIVE_FILE
    now = now or datetime.now(timezone.utc)
    ancien = []
    if fichier.exists():
        try:
            ancien = json.loads(fichier.read_text(encoding="utf-8")).get("events") or []
        except Exception as e:
            # Illisible : on met l'ancien de côté plutôt que de l'écraser en silence.
            cote = fichier.with_suffix(f".corrompu_{int(time.time())}.json")
            sys.stderr.write(f"[Macro] archive illisible ({e}) → {cote.name}\n")
            try:
                os.replace(fichier, cote)
            except OSError:
                return
            ancien = []
    nouveau = fusion_archive(ancien, events, now)
    if fichier.exists() and nouveau == ancien:
        return
    tmp = fichier.with_suffix(".json.tmp")
    try:
        tmp.write_text(json.dumps({"updated": datetime.now(timezone.utc).isoformat(
            timespec="seconds"), "events": nouveau}, ensure_ascii=False, indent=1),
            encoding="utf-8")
        os.replace(tmp, fichier)
        sys.stderr.write(f"[Macro] archive publiés : {len(nouveau)} événement(s)\n")
    except Exception as e:
        sys.stderr.write(f"[Macro] archive publiés err: {e}\n")


def selftest_archive(verbose=False):
    """Fusion : ajout, mise à jour de l'actual, pas d'effacement, rétention 21 j,
    clé distincte pour deux lignes Nasdaq à la même minute."""
    now = datetime(2026, 9, 24, 12, 0, tzinfo=timezone.utc)
    u = "https://www.investing.com/economic-calendar/x-1"
    g = "https://www.nasdaq.com/market-activity/economic-calendar"
    e1 = {"date": "2026-09-23T14:00:00-04:00", "name": "Fed", "url": u, "actual": "4.00%"}
    vieux = {"date": "2026-08-01T08:30:00-04:00", "name": "NFP", "url": u, "actual": "1"}
    a = fusion_archive([vieux], [e1, {**e1, "date": "2026-09-25T08:30:00-04:00",
                                      "actual": ""}], now)
    ok = len(a) == 1 and a[0]["actual"] == "4.00%"
    a = fusion_archive(a, [{**e1, "actual": "4.25%"}], now)
    ok = ok and len(a) == 1 and a[0]["actual"] == "4.25%"
    a = fusion_archive(a, [{**e1, "actual": ""}], now)
    ok = ok and len(a) == 1 and a[0]["actual"] == "4.25%"
    n1 = {"date": "2026-09-23T12:30:00+00:00", "name": "CPI (MoM)", "url": g, "actual": "0.3%"}
    n2 = {**n1, "name": "CPI (YoY)", "actual": "2.9%"}
    ok = ok and len(fusion_archive([], [n1, n2], now)) == 2
    if not ok:
        sys.stderr.write("[Macro][SELFTEST] ECHEC fusion de l'archive des publiés\n")
    elif verbose:
        sys.stderr.write("[Macro][SELFTEST] archive des publiés OK\n")
    return ok


def fetch_and_save():
    """Fetch Investing.com, écrit cache JSON + wrapper JS + inject HTML. Retourne events (ou None)."""
    today = datetime.now()
    date_from = today.strftime("%Y-%m-%d")
    date_to = (today + timedelta(days=60)).strftime("%Y-%m-%d")
    sys.stderr.write(f"[Macro] Investing.com 3-stars {date_from} → {date_to}\n")
    raw = fetch_window(date_from, date_to)
    if raw:
        events = parse_rows(raw.get("data", ""))
        sys.stderr.write(f"[Macro] {len(events)} events 3-stars extracted\n")
    else:
        # Investing refuse les IP de datacenter (403). Le repli couvre une fenêtre plus
        # courte à dessein : il interroge un jour à la fois, et 60 appels à chaque
        # exécution feraient de nous exactement le robot que ces sources filtrent.
        # Deux semaines suffisent au calendrier affiché ; le reste se remplira aux
        # exécutions suivantes.
        court = (today + timedelta(days=14)).strftime("%Y-%m-%d")
        sys.stderr.write(f"[Macro] Investing indisponible → repli Nasdaq {date_from} → {court}\n")
        events = fetch_window_nasdaq(date_from, court)
        if not events:
            return None
        sys.stderr.write(f"[Macro] {len(events)} events via Nasdaq\n")

    payload = {"events": events, "updated": datetime.now().isoformat()}
    with open(CACHE_FILE, "w") as f:
        json.dump(payload, f, ensure_ascii=False)
    archive_publies(events)
    # Wrapper JS loadable via <script src> (resilient au blocage TCC sur News_Crypto.html)
    updated_str = datetime.now().strftime("%d/%m/%Y %H:%M")
    with open(JS_CACHE, "w") as f:
        f.write(
            "window.__MACRO_CAL_LIVE__=" + json.dumps(events, ensure_ascii=False, separators=(",", ":")) + ";\n"
            "window.__MACRO_CAL_UPDATED__=" + json.dumps(updated_str) + ";\n"
        )
    inject_into_html(events)
    return events


def load_cached_events():
    if CACHE_FILE.exists():
        try:
            return json.load(open(CACHE_FILE)).get("events", [])
        except Exception:
            return []
    return []


def actual_map(events):
    """(nom, jour) → valeur actuelle nettoyée."""
    return {(e["name"], e["date"][:10]): (e.get("actual") or "").strip() for e in events}


def newly_filled(old_map, events):
    """Clés dont l'actual vient de passer de vide → non-vide."""
    out = []
    for e in events:
        key = (e["name"], e["date"][:10])
        if (e.get("actual") or "").strip() and not old_map.get(key):
            out.append(key)
    return out


def pending_releases(events, now):
    """Events 3★ dans [now-BURST_WINDOW, now+ARM_LOOKAHEAD] dont l'actual est encore vide."""
    out = []
    for e in events:
        try:
            dt = datetime.fromisoformat(e["date"])
        except Exception:
            continue
        delta = (dt - now).total_seconds()
        if -BURST_WINDOW <= delta <= ARM_LOOKAHEAD and not (e.get("actual") or "").strip():
            out.append(e)
    return out


def _kick(label):
    """Déclenche un job launchd maintenant (réutilise le job existant et ses garde-fous)."""
    try:
        r = subprocess.run(
            ["launchctl", "kickstart", f"gui/{os.getuid()}/{label}"],
            capture_output=True, text=True, timeout=20,
        )
        sys.stderr.write(f"[Macro] kick {label}: rc={r.returncode} {r.stderr.strip()}\n")
    except Exception as e:
        sys.stderr.write(f"[Macro] kick {label} err: {e}\n")


def propagate(newly):
    names = ", ".join(sorted({n for n, _ in newly}))
    sys.stderr.write(f"[Macro] NOUVEL ACTUAL → propagation: {names}\n")
    _kick(SNAPSHOT_LABEL)   # CACHE_DIR → racine repo + origin/main (vue locale fraîche)
    time.sleep(90)          # laisse snapshot copier la donnée fraîche vers la racine
    _kick(DEPLOY_LABEL)     # build_public : racine → public/ → pages.dev (vue en ligne)


def selftest_banques_centrales(verbose=False):
    """Garde de la règle de réaction bitcoin (audit du 24/09/2026).

    Le NOM seul doit suffire (pays inconnu « ? ») : on vérifie la regex, pas le
    raccourci par pays. Renvoie True si tout passe."""
    cas = [
        ("RBA Interest Rate Decision", "Australie", False),
        ("BoC Interest Rate Decision", "Canada", False),
        ("SNB Interest Rate Decision", "Suisse", False),
        ("SNB Monetary Policy Assessment", "Suisse", False),
        ("RBA Monetary Policy Statement", "Australie", False),
        ("PBoC Loan Prime Rate", "Chine", False),
        ("French CPI (YoY)", "France", False),
        ("ECB Interest Rate Decision", "?", True),
        ("BoE Interest Rate Decision", "?", True),
        ("BoJ Interest Rate Decision", "?", True),
        ("Fed Interest Rate Decision", "?", True),
        ("FOMC Statement", "?", True),
        ("CPI (YoY)", "USA", True),
    ]
    ok = True
    for nom, pays, attendu in cas:
        garde = reaction_btc(nom, pays, "±1%", "neut", "x")[0] != ""
        if garde is not attendu:
            ok = False
            sys.stderr.write(f"[Macro][SELFTEST] ECHEC réaction BTC {pays} · {nom} : "
                             f"{'gardée' if garde else 'retirée'}, attendu "
                             f"{'gardée' if attendu else 'retirée'}\n")
    if ok and verbose:
        sys.stderr.write("[Macro][SELFTEST] banques centrales OK "
                         "(RBA/BoC/BNS retirées, Fed/BCE/BoE/BoJ gardées)\n")
    return ok


def selftest_timezone(verbose=False):
    """Garde-fou du bug d'offset fige (2026-08-10).

    Verifie sur des dates connues que l'heure Investing (fuseau New York) ressort
    avec le BON decalage des deux cotes du changement d'heure americain. Un offset
    reecrit en dur repasserait ici en echec au lieu de decaler silencieusement
    toutes les publications d'une heure pendant l'hiver.

    Renvoie True si tout passe. Lance par `--selftest` et a chaque run (silencieux
    tant que tout va bien : le script tourne toutes les 10 min, on ne veut du bruit
    dans les logs que le jour ou ca casse).
    """
    cas = [
        # (heure locale New York,        ISO attendu,                    UTC attendu)
        ("2026/08/11 10:00:00", "2026-08-11T10:00:00-04:00", "2026-08-11 14:00"),  # ete  (EDT)
        ("2026/01/13 08:30:00", "2026-01-13T08:30:00-05:00", "2026-01-13 13:30"),  # hiver (EST)
        ("2026/11/03 14:00:00", "2026-11-03T14:00:00-05:00", "2026-11-03 19:00"),  # apres bascule US
        ("2026/10/28 14:00:00", "2026-10-28T14:00:00-04:00", "2026-10-28 18:00"),  # UE deja bascule, US non
    ]
    ok = True
    for src, iso_attendu, utc_attendu in cas:
        dt = datetime.strptime(src, "%Y/%m/%d %H:%M:%S").replace(tzinfo=ET)
        iso = dt.isoformat(timespec="seconds")
        utc = dt.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M")
        if iso != iso_attendu or utc != utc_attendu:
            ok = False
            sys.stderr.write(
                f"[Macro][SELFTEST] ECHEC {src} -> {iso} ({utc} UTC), "
                f"attendu {iso_attendu} ({utc_attendu} UTC)\n")
    if ok and verbose:
        sys.stderr.write("[Macro][SELFTEST] fuseau ET OK (ete, hiver, bascules)\n")
    return ok


def selftest_nasdaq(verbose=False):
    """Garde du 29/12/2026 : le Mac et le cloud avaient chacun une moitié juste. Le repli
    Nasdaq doit dater à l'heure de New York, taire une valeur « publiée » avant l'heure et
    ne pas prêter au bitcoin une réaction à l'inflation allemande."""
    global _get_nasdaq
    vrai = _get_nasdaq
    demain = datetime.now(ET) + timedelta(days=1)
    j = demain.strftime("%Y-%m-%d")
    _get_nasdaq = lambda _j: {"data": {"rows": [
        {"country": "Germany", "eventName": "CPI", "gmt": "02:00", "actual": "2.1%", "consensus": "", "previous": "2.0%"},
        {"country": "United States", "eventName": "CPI", "gmt": "08:30", "actual": "", "consensus": "", "previous": "3.0%"}]}}
    try:
        ev = {e["region"]: e for e in fetch_window_nasdaq(j, j)}
    finally:
        _get_nasdaq = vrai
    de, us = ev.get("Allemagne") or {}, ev.get("USA") or {}
    ok = (de.get("date") == datetime(demain.year, demain.month, demain.day, 2, 0, tzinfo=ET).isoformat()
          and de.get("actual") == "" and de.get("btcHist") == "" and us.get("btcHist") not in ("", None))
    if not ok:
        sys.stderr.write(f"[Macro][SELFTEST] ECHEC repli Nasdaq : {de} / {us}\n")
    elif verbose:
        sys.stderr.write("[Macro][SELFTEST] repli Nasdaq OK (heure de New York, valeur à venir tue)\n")
    return ok


def main():
    force = "--force" in sys.argv
    auto = "--auto" in sys.argv

    if "--selftest" in sys.argv:
        ok_tz = selftest_timezone(verbose=True)
        ok_bc = selftest_banques_centrales(verbose=True)
        ok_ar = selftest_archive(verbose=True)
        ok_nq = selftest_nasdaq(verbose=True)
        sys.exit(0 if (ok_tz and ok_bc and ok_ar and ok_nq) else 1)
    # Un fuseau casse produit des heures fausses SANS erreur visible : on refuse
    # d'ecrire le cache plutot que de publier un calendrier decale.
    if not selftest_timezone():
        sys.stderr.write("[Macro] ABANDON : conversion de fuseau incorrecte\n")
        return
    # Même logique pour la réaction bitcoin : une règle qui prête l'amplitude à
    # une banque qu'elle ne nomme pas ne doit rien écrire.
    if not selftest_banques_centrales():
        sys.stderr.write("[Macro] ABANDON : règle de réaction BTC incorrecte\n")
        return

    # Verrou anti-chevauchement : une rafale peut durer plusieurs minutes, le
    # réveil launchd suivant ne doit pas lancer une 2e instance en parallèle.
    lockf = open(LOCK_FILE, "w")
    try:
        fcntl.flock(lockf, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        sys.stderr.write("[Macro] déjà en cours (lock) — skip\n")
        return

    # Archive des valeurs publiées : à chaque réveil, sans réseau, depuis le cache
    # déjà écrit (n'écrit le fichier que si son contenu change).
    archive_publies(load_cached_events())

    old_map = actual_map(load_cached_events())
    cache_age_h = ((datetime.now().timestamp() - CACHE_FILE.stat().st_mtime) / 3600) if CACHE_FILE.exists() else 999.0

    # Appel manuel simple (ni --force ni --auto) : comportement historique.
    if not (force or auto):
        if cache_age_h < CACHE_MAX_HOURS:
            sys.stderr.write(f"[Macro] cache frais ({cache_age_h:.1f}h)\n")
            return
        fetch_and_save()
        return

    if force:
        events = fetch_and_save()
        if events is not None:
            nf = newly_filled(old_map, events)
            if nf:
                propagate(nf)
        return

    # ── mode --auto (launchd, calé sur les releases) ──
    now = datetime.now(timezone.utc)
    hot = bool(pending_releases(load_cached_events(), now))
    stale = cache_age_h >= BASELINE_REFRESH_H
    if not (hot or stale):
        sys.stderr.write(f"[Macro] idle (aucune release imminente, cache {cache_age_h:.1f}h) — no-op\n")
        return

    any_new = []
    events = fetch_and_save()
    if events is not None:
        any_new += newly_filled(old_map, events)
        old_map = actual_map(events)

    # Rafale calée sur la release tant qu'un actual reste vide dans la fenêtre.
    if events is not None and pending_releases(events, datetime.now(timezone.utc)):
        sys.stderr.write("[Macro] rafale calée release: poll 60s\n")
        t0 = time.time()
        while time.time() - t0 < MAX_BURST:
            time.sleep(POLL_SEC)
            events = fetch_and_save()
            if events is None:
                continue
            any_new += newly_filled(old_map, events)
            old_map = actual_map(events)
            if not pending_releases(events, datetime.now(timezone.utc)):
                break

    if any_new:
        propagate(any_new)
    else:
        sys.stderr.write("[Macro] run terminé, aucun nouvel actual\n")


if __name__ == "__main__":
    main()

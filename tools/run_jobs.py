#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
run_jobs.py — Exécute les collecteurs dus pour une cadence donnée. Remplace launchd.

CE QUI CHANGE PAR RAPPORT À launchd, ET POURQUOI
launchd déclenchait un job par créneau, sur une machine qui pouvait dormir : un créneau
manqué n'était jamais rejoué, et rien ne le signalait. Ici, un workflow par cadence
appelle ce script, qui lance TOUS les collecteurs de la cadence. Un runner ne dort pas ;
s'il échoue, la tentative suivante arrive à l'heure dite.

TROIS PRINCIPES
1. Un collecteur qui échoue n'empêche jamais les autres de publier. Chacun est isolé,
   borné dans le temps, et son échec est une ligne du bilan — pas l'arrêt du lot.
2. On ne publie que ce qui a VRAIMENT changé, comparé par contenu. Un horodatage frais
   sur une donnée identique est un mensonge, et c'est exactement ce que faisait l'ancienne
   chaîne quand elle republiait un dépôt à moitié synchronisé.
3. Le bilan (`cache/_fleet_status.json`) est écrit à CHAQUE passage, succès ou échec.
   Une panne muette est pire qu'une panne visible : c'est ce qui a laissé un collecteur
   mort pendant 109 heures sans que personne ne le voie.
"""

import argparse
import concurrent.futures as cf
import email.utils
import filecmp
import glob
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request

import index_fraicheur

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.normpath(os.path.join(HERE, ".."))
SCRIPTS = os.path.join(ROOT, "scripts")
CACHE_OUT = os.path.join(ROOT, "cache")

# Seuil de séparation entre les deux régimes de publication. 12 fichiers pèsent
# 93 des 114 Mo du parc : versionner ceux-là à chaque passage ferait grossir le dépôt
# sans fin, pour une donnée dont personne ne relira jamais la version d'avant-hier.
# En dessous, l'historique git est au contraire précieux — on voit quelle valeur a
# changé, et quand.
GIT_SIZE_LIMIT = 1_000_000

# ── LES FICHIERS QUI NE PARTENT JAMAIS EN PIÈCE JOINTE ────────────────────
#
# Le seuil ci-dessus vise les caches MONOLITHIQUES : douze fichiers qui pèsent
# 93 des 114 Mo, réécrits en entier à chaque collecte, et dont personne ne
# relira la version d'avant-hier.
#
# Les paquets DÉCOUPÉS sont l'exact contraire : chacun est l'unité que le site
# va chercher pour ouvrir UNE fiche. S'il part en pièce jointe, il quitte le
# dépôt — `release/` est dans le `.gitignore` — et la route `/data/` rend 404.
#
# Mesuré le 30/08/2026 en production : `intl_detail_237.json` renvoyait 404 et
# soixante-cinq sociétés n'avaient aucune fiche. Six autres paquets venaient de
# franchir le seuil, une dizaine étaient à 0,98 Mo.
#
# Et le poids n'est pas l'argument qu'on croit : Cloudflare sert ces fichiers
# compressés — 749 Ko deviennent 114 Ko sur le réseau.
# ⚠ UN MOTIF EXACT, PAS UN PRÉFIXE. « actionnariat_ » attraperait
# `actionnariat_cache.json` (2,3 Mo) et « univers_ » attraperait
# `univers_actions.json` — deux caches monolithiques que le seuil doit
# justement continuer d'écarter. On ne reconnaît donc que les NOMS DE PAQUET :
# trois chiffres pour les fiches, une ou deux lettres ou chiffres pour les
# fragments de recherche.
TOUJOURS_VERSIONNES = re.compile(
    r"^(?:sec_detail|intl_detail|actionnariat)_\d{3}\.(?:json|js)$"
    r"|^univers_[0-9A-Z]{1,2}\.(?:json|js)$"
    # L'ONGLET SECTEURS (26/12/2026). Le cloud le calculait chaque jour et le JETAIT :
    # absent du manifeste, il n'était publié que par le Mac. Mac en panne du 22 au
    # 26/12 → « données datées de 141,9 h ». Il pèse 1,3 Mo ; en pièce jointe, sa date
    # d'index serait effacée par les cadences rapides (elles republient leur propre
    # copie de `_fichiers.json` et ne redatent que ce qui est dans `cache/`), et le
    # site resterait sur la copie du Mac. Versionné, chaque passage le redate d'après
    # son contenu. Environ 0,3 Mo compressé par jour.
    r"|^secteurs_mondiaux\.js$")


def _toujours_versionne(nom):
    return bool(TOUJOURS_VERSIONNES.match(nom))
RELEASE_OUT = os.path.join(ROOT, "release")
MANIFEST = os.path.join(ROOT, "cache_manifest.txt")

# ── QUAND CHAQUE CACHE A ÉTÉ ÉCRIT POUR LA DERNIÈRE FOIS ─────────────────────
# POURQUOI CE REGISTRE EXISTE — LA PANNE DU 2026-08-04, VUE LE 2026-08-20
# Un clone est neuf : tous ses fichiers portent la date du clone. Or la moitié des
# collecteurs décident de travailler en regardant l'âge de leur cache précédent
# (« moins de 4 h : rien à faire »). Depuis qu'on leur restitue ce cache — ce qui
# leur rendait leur base de fusion, et c'était juste — ils le reçoivent daté de
# MAINTENANT : la garde se referme toujours, le collecteur sort en SUCCÈS sans
# avoir rien écrit, et le fichier publié se fige. Mesuré : 17 caches gelés pendant
# seize jours, dont la valorisation L1 et les news, avec un bilan à 26/26 OK.
#
# Une date d'écriture ne peut venir ni du clone (superficiel : `git log` n'a qu'un
# commit), ni du contenu (la moitié du parc n'y met pas de date lisible). On la
# TRANSPORTE donc : chaque passage note ce qu'il a réellement écrit, le registre
# voyage avec les données, et le passage suivant rend aux caches restitués leur âge
# véritable. Un fichier inconnu du registre garde la date de sa copie — un nouveau
# cache est réellement neuf.
#
# Un fichier par cadence, pour la même raison que les bilans : sept cadences qui
# réécriraient le même fichier s'annuleraient l'une l'autre au moment de publier.
ECRITS_PREFIXE = "_ecrits_"

# Durée nominale de chaque cadence, en secondes. Sert à juger si un collecteur qui
# n'a rien écrit est en panne ou simplement en avance : dans une cadence de 5 min
# rejouée trois fois dans la même exécution, un collecteur qui a écrit il y a
# quatre minutes et dont la source n'a rien publié depuis est parfaitement sain.
# Ne signaler que ce qui dépasse DEUX tours : une alerte permanente n'est plus une
# alerte, c'est un décor — et c'est exactement ce qui a laissé passer seize jours.
PERIODES = {"5min": 300, "10min": 600, "1h": 3600,
            "6h": 21600, "daily": 86400, "weekly": 604800}
JOBS = os.path.join(ROOT, "jobs.json")

# Les pièces jointes de la release, telles que le site les lit lui aussi. `release/`
# est ignoré par git : sur un runner fraîchement cloné, ce dossier est TOUJOURS vide.
# Sans cette adresse, prepare_env() ne pouvait restaurer que les petits fichiers
# versionnés, et tout collecteur dont la base de fusion pèse plus d'un mégaoctet
# repartait de zéro à chaque exécution — en perdant l'historique qu'il accumule.
RELEASE_URL = "https://github.com/{}/releases/download/data/".format(
    os.environ.get("GITHUB_REPOSITORY") or "MarcAntoineBA/scf-data")

# Là où les collecteurs écrivent, tel qu'ils l'ont toujours fait. Sous Linux, ces
# chemins n'ont rien de spécial : ce sont de simples dossiers qu'on crée.
CACHE_DIR = os.path.expanduser("~/Library/Caches/site_crypto_finance")
SITE_DIR = os.path.expanduser("~/Desktop/Site_Crypto_Finance")

# Cadences. Un job tombe dans le PREMIER seau dont le seuil est atteint.
# Le plafond est dimensionné sur le collecteur le PLUS LENT du seau, avec une marge.
# Mesuré : tradfi met ~50 min, et le plafond valait exactement 50 — il l'aurait tué
# pile à la limite, un jour sur deux, en laissant croire à une panne de source.
# C'est la même erreur que celle qui avait fait perdre des heures de réparation au
# gardien de fraîcheur : un plafond sans marge ne protège pas, il sabote.
#
# NB : ce plafond REMPLACE l'enveloppe anti-zombie qui entourait tradfi sur la machine
# d'origine. Elle apportait deux choses — empêcher la veille (sans objet ici) et borner
# la durée (assuré ici). Rien n'est perdu.
BUCKETS = [
    ("5min", 288, 4),      # cotations en séance + guetteurs de publication (rafale)
    ("10min", 96, 8),      # publications guettées (résultats, macro, news)
    ("1h", 12, 45),        # marchés et dérivés
    ("6h", 2, 75),         # lourd, ou source qui ne publie pas plus vite
    ("daily", 0.9, 70),
    ("weekly", 0.0, 70),
]
PARALLEL = 6

# ── LE BUDGET D'UN PASSAGE ENTIER (26/12/2026) ───────────────────────────────
# Les plafonds ci-dessus bornent UN collecteur. Or les niveaux s'enchaînent
# (univers → marche → fiches → actionnariat) : trois collecteurs lents, chacun sous
# son plafond, dépassent ensemble les 120 min du workflow. GitHub annule alors
# l'exécution, et comme la publication vient APRÈS la collecte, tout est perdu.
# Vécu le 21/12/2026 : passage quotidien annulé à 120 min, aucun fichier du jour.
# On borne donc le total : passé ce budget on ne lance plus rien, les collecteurs en
# cours sont écourtés, et ce qui a abouti EST publié. Les 20 min restantes couvrent
# l'installation avant et l'envoi après. Les cadences en boucle (5min, 10min, 1h)
# ont des plafonds courts : elles ne sont pas concernées.
BUDGET_PASSAGE_S = {"6h": 100 * 60, "daily": 100 * 60, "weekly": 100 * 60}
RESTE_MIN_S = 30          # en dessous, lancer un collecteur ne sert à rien

# Les calculs qui relisent la collecte de marché durent quelques secondes et ne
# demandent aucun réseau. Ils passent en TÊTE de leur niveau : derrière six
# collecteurs d'une heure, ils attendraient leur tour et sauteraient les premiers
# le jour où le budget manque.
RAPIDES = ("secteursmondiaux", "secteursmonde", "medianesind", "screener")


def temps_accorde(plafond, echeance, maintenant):
    """Secondes accordées à un collecteur ; 0 s'il ne faut plus le lancer."""
    if echeance is None:
        return plafond
    reste = echeance - maintenant
    return min(plafond, reste) if reste >= RESTE_MIN_S else 0


def rapides_d_abord(vague):
    """Même niveau, calculs rapides en tête ; l'ordre des autres ne bouge pas."""
    return sorted(vague, key=lambda j: j["id"] not in RAPIDES)

# Un collecteur peut lire la SORTIE d'un autre. Lancés en parallèle dans la même
# cadence, l'ordre n'est pas garanti : mesuré, l'historique tradfi mourait sur
# « fichier introuvable » parce qu'il démarrait avant le collecteur qui le produit.
# Deux vagues suffisent — ce qui est attendu par quelqu'un d'abord, le reste ensuite.
# Une file de dépendances complète serait disproportionnée pour un seul cas connu, et
# masquerait le vrai sujet : ces deux-là ne devraient pas partager une cadence.
DEPENDANCES = {
    "tradfihist": ["tradfifund"],       # lit tradfi_fundamentals_cache.json
    "appariepredictifs": ["kalshi"],    # lit kalshi_cache.json et ses règles
    # Depuis le 27/08/2026 le collecteur d'états prend son univers dans la
    # collecte de marché (`--source marche`) : il lit marche_*.json pour savoir
    # QUELLES sociétés approfondir et par quel chemin les atteindre. Sans cette
    # ligne il partait en même temps qu'elle et travaillait sur la veille.
    "intlfunda": ["marche"],
    # Les médianes par industrie sont calculées EN RELISANT la collecte de
    # marché : aucune requête réseau, cinq secondes — mais rien du tout si
    # elle n'a pas encore écrit.
    "medianesind": ["marche"],
    # Le screener relit la collecte de marché ET l'univers — le second
    # pour savoir quelle cotation est la principale, sans quoi il
    # listerait Apple cinq fois. Aucune requête réseau, trois secondes.
    "screener": ["marche", "univers"],
    # Depuis le 27/08/2026, le collecteur SEC prend son univers dans la
    # collecte de marché : les cotations américaines PRINCIPALES, soit
    # 3 790 sociétés avec un CIK contre 315 auparavant.
    "secfunda": ["marche", "univers"],
    # L'axe métier se DÉRIVE de la collecte de marché et de l'univers :
    # aucune requête réseau, trois secondes et demie, mais rien du tout
    # si l'un des deux n'a pas encore écrit.
    "secteursmonde": ["marche", "univers"],
    # ⚠ LE CACHE QUE LA PAGE AFFICHE VRAIMENT, `secteurs_mondiaux.js` (avec le X),
    # n'était déclaré nulle part : seul le filet du PC le relançait, et l'onglet
    # « Secteurs » vieillissait dès que le PC était éteint (32 h mesurées le
    # 04/09/2026, 22 h le 17/09). Il se DÉRIVE des fragments de marché, sans
    # réseau, en trois secondes : sa place est ici, derrière eux.
    "secteursmondiaux": ["marche", "univers"],
    # La collecte de marché lit `univers_actions.json` pour savoir rattacher
    # « epa/MC » à « MC.PA ». Ce lien n'était pas déclaré : les deux partaient
    # ensemble dans la même vague, et la lecture arrivait avant l'écriture.
    "marche": ["univers"],
    # L'actionnariat lit l'index des états pour savoir QUELLES sociétés
    # interroger — il sortait sur « sec_fundamentals_index.json absent ».
    "actionnariat": ["secfunda"],
    # Les deux cents fiches d'actifs crypto sont bâties À PARTIR de la capture :
    # `fetch_crypto_fiches.py` relit `crypto_capture_cache.json` pour la
    # captation, l'âge et l'histoire. Lancés ensemble, la fiche décrirait le
    # passage précédent.
    "crypto.fiches": ["crypto.capture"],
    # Le calendrier de déverrouillage se greffe sur l'univers des FICHES : il y
    # lit quels jetons suivre, leur cours et leur capitalisation. Une part de
    # capitalisation est un rapport — prendre le cours d'un passage et la
    # capitalisation d'un autre en ferait un rapport faux. Lancés ensemble, il
    # daterait ses 141,9 % de Monad d'un cours de la veille.
    "crypto.vesting": ["crypto.fiches"],
}

# ── RAFALE INTERNE ────────────────────────────────────────────────────────────
# Le planning de la plateforme ne descend pas sous 5 minutes. Or pour un chiffre macro
# ou une dépêche, l'intérêt est à l'instant de la publication : cinq minutes de retard
# sur un CPI, c'est le mouvement déjà passé. La machine d'origine le savait — son
# calendrier macro interrogeait la source toutes les 60 s autour d'une publication.
#
# On reproduit ce comportement là où il compte : ces collecteurs sont rejoués plusieurs
# fois DANS la même exécution, espacés, jusqu'à une échéance qui reste sous la cadence.
# Le délai réel tombe ainsi à ~80 s au lieu de 5 min, sans monopoliser un serveur.
#
# Volontairement limité à quatre collecteurs : appliquer ça partout occuperait un
# runner en continu pour des sources qui ne publient pas plus vite, et transformerait
# un usage légitime en gaspillage.
REPETITIONS = {
    "macrocal": 80,      # secondes entre deux passages
    "fjnews": 80,
    "earningscal": 80,
}
# POURQUOI « news » N'EST PLUS DANS CETTE LISTE (21/08/2026)
# La rafale n'a jamais rien apporte a ce collecteur : sa garde de fraicheur se
# refermait derriere le premier passage, les deux suivants sortaient aussitot — mais
# la boucle, elle, dormait quand meme 80 s entre chacun. Deux minutes et demie de
# serveur immobilise a chaque execution, toutes les cinq minutes, pour zero depeche
# supplementaire. Le besoin reel est de quelques rafraichissements par heure, pas
# d'un delai de 80 s : c'est la garde du collecteur qui le regle desormais, et un
# seul passage par execution suffit a l'ouvrir.
# Échéance volontairement basse : au-delà, le temps de mise en place du serveur
# (~60 s) ferait déborder la fenêtre de 5 min et deux exécutions se mettraient en
# file d'attente au lieu de se suivre.
RAFALE_ECHEANCE = 175


def bucket_of(job):
    """Cadence DÉCLARÉE dans l'inventaire, classée selon la vitesse de la source.

    L'ancienne version déduisait la cadence du planning de la machine d'origine — donc
    d'un arbitrage batterie/veille/processeur qui n'a plus lieu d'être. Un job non
    classé retombe sur cette déduction, mais il est signalé : le silence produirait
    exactement le défaut qu'on corrige ici, une donnée rafraîchie trop lentement sans
    que personne ne sache pourquoi.
    """
    declaree = job.get("cadence")
    if declaree:
        return declaree
    per_day = job.get("per_day", 0)
    for name, threshold, _ in BUCKETS:
        if per_day >= threshold:
            return name
    return "weekly"


def timeout_of(bucket):
    return next(t for n, _, t in BUCKETS if n == bucket) * 60


def rapatrier_pieces_jointes(noms):
    """Redescend dans `release/` les gros caches précédents que git ne versionne pas.

    POURQUOI CETTE FONCTION EXISTE
    `release/` est ignoré par git. Sur un runner, le clone ne le contient donc jamais,
    et la restauration d'en dessous n'avait plus rien à restaurer pour les fichiers
    lourds. Un collecteur qui relit son cache précédent pour préserver ce qu'il n'a pas
    pu récupérer cette fois-ci repartait alors d'une page blanche, à chaque exécution.
    Constaté sur l'historique fondamental TradFi : 138 valeurs publiées au lieu de 781,
    zéro ligne préservée, 162 échecs perdus — et aucune reconstitution possible d'un
    passage à l'autre, puisque chacun recommençait de zéro. Les graphes du site
    perdaient les quatre cinquièmes de leur profondeur sans qu'aucune erreur ne le dise.

    On ne rapatrie QUE ce que les collecteurs de cette cadence vont réécrire : tirer les
    93 Mo du parc à chaque passage de cinq minutes coûterait plus que ça ne rapporte.
    Un fichier absent de la release (jamais produit) répond 404 : on passe, sans bruit.

    ⚠ MAIS UN TÉLÉCHARGEMENT RATÉ N'EST PAS UN FICHIER ABSENT (29/12/2026). Il n'y avait
    qu'une tentative, et tout échec valait « repartir de zéro ». Le 15/12, un seul
    téléchargement manqué a remplacé 90 jours d'historique horaire du financement par
    les 8 derniers, sans un mot : la garde « ce fichier fond » compare à la copie
    précédente, et c'est justement elle qui manquait. On insiste donc, et si le fichier
    reste hors d'atteinte on le NOTE dans `.non_rendus` : ses collecteurs ne partent pas
    et rien n'est publié à sa place. Mieux vaut une donnée d'il y a une heure qu'un
    historique perdu.
    """
    os.makedirs(RELEASE_OUT, exist_ok=True)
    repris = 0
    avant = non_rendus()
    publies = None            # la liste des pièces jointes, demandée une seule fois
    manquants = set()
    for name in sorted(noms):
        if name in avant:
            # Un passage précédent n'a pas pu le rendre : ce qui traîne ici a été
            # fabriqué sans base, il ne doit pas passer pour l'original.
            for d in (CACHE_DIR, SCRIPTS):
                try:
                    os.remove(os.path.join(d, name))
                except OSError:
                    pass
        elif os.path.exists(os.path.join(CACHE_DIR, name)):
            continue          # déjà là (machine d'origine, ou passage précédent)
        if os.path.exists(os.path.join(CACHE_OUT, name)):
            continue          # versionné : le clone l'a apporté, une vieille pièce
                              # jointe du même nom ne doit pas passer devant
        if publies is None:
            publies = pieces_jointes_publiees()
        contenu, envoi, sur = telecharger(RELEASE_URL + name, name in publies)
        if not contenu:
            if not sur:
                manquants.add(name)
            continue          # jamais produit : le collecteur part d'une page blanche
        destination = os.path.join(RELEASE_OUT, name)
        with open(destination, "wb") as f:
            f.write(contenu)
        if envoi:
            try:
                quand = email.utils.parsedate_to_datetime(envoi).timestamp()
                os.utime(destination, (quand, quand))
            except (TypeError, ValueError, OverflowError, OSError):
                pass          # en-tête illisible : on garde la date de téléchargement
        repris += 1
    with open(NON_RENDUS, "w", encoding="utf-8") as f:
        f.write("".join(n + "\n" for n in sorted(manquants)))
    if manquants:
        print(f"  ! {len(manquants)} gros cache(s) hors d'atteinte, leurs collecteurs "
              "ne partent pas : " + ", ".join(sorted(manquants)))
    return repris


# Gros fichiers que ce passage n'a pas pu rendre. Un fichier sur disque et non une
# variable : une exécution enchaîne plusieurs passages, et le suivant doit le savoir.
NON_RENDUS = os.path.join(ROOT, ".non_rendus")
RELEASE_API = "https://api.github.com/repos/{}/releases/tags/data".format(
    RELEASE_URL.split("github.com/")[1].split("/releases/")[0])
ATTENTES_S = (3, 10, 25)


def pieces_jointes_publiees():
    """Les noms des pièces jointes qui existent. Vide si la liste est illisible : un 404
    redevient alors une absence, comme avant — on dégrade, on ne bloque pas le parc.

    Deux lectures à vingt secondes d'écart : pendant un renvoi, GitHub supprime la pièce
    jointe avant de poser la nouvelle, et une seule lecture la croirait disparue."""
    noms = set()
    for tour in range(2):
        try:
            req = urllib.request.Request(RELEASE_API, headers={"User-Agent": "scf-data"})
            jeton = os.environ.get("GH_TOKEN")
            if jeton:
                req.add_header("Authorization", "Bearer " + jeton)
            with urllib.request.urlopen(req, timeout=30) as r:
                noms |= {a["name"] for a in json.load(r).get("assets", [])}
        except Exception as e:
            print(f"  ! liste des pièces jointes illisible ({type(e).__name__})")
        if tour == 0:
            time.sleep(PAUSE_LISTE_S)
    return noms


PAUSE_LISTE_S = 20


def non_rendus():
    try:
        with open(NON_RENDUS, encoding="utf-8") as f:
            return {l.strip() for l in f} - {""}
    except OSError:
        return set()


def telecharger(url, attendu):
    """(contenu, date d'envoi, sûr). `sûr` = l'absence est établie, pas supposée.

    Un 404 ne prouve l'absence que si le fichier n'est pas `attendu`, c'est-à-dire
    s'il ne figure pas dans la liste des pièces jointes publiées."""
    for attente in ATTENTES_S + (None,):
        try:
            with urllib.request.urlopen(url, timeout=120) as r:
                contenu = r.read()
                # La date d'envoi de la pièce jointe est la seule trace de son âge
                # réel : sans elle, le fichier redescend daté de maintenant et fait
                # croire à son collecteur qu'il vient de travailler.
                if contenu:
                    return contenu, r.headers.get("Last-Modified"), True
        except urllib.error.HTTPError as e:
            if e.code == 404 and not attendu:
                return None, None, True
        except Exception:
            pass              # réseau : on insiste
        if attente is not None:
            time.sleep(attente)
    return None, None, False


def lire_ecrits():
    """Fusionne les registres de toutes les cadences : { nom : epoch }.

    On prend la date la PLUS RÉCENTE quand deux cadences ont écrit le même fichier :
    c'est l'âge que le collecteur aurait constaté sur la machine d'origine, où les
    deux écritures tombent dans le même dossier.
    """
    fusion = {}
    for chemin in sorted(glob.glob(os.path.join(CACHE_OUT, ECRITS_PREFIXE + "*.json"))):
        try:
            with open(chemin, encoding="utf-8") as f:
                lot = json.load(f)
        except (OSError, ValueError):
            continue          # registre illisible : on s'en passe, jamais on ne casse
        if not isinstance(lot, dict):
            continue
        for nom, quand in lot.items():
            if isinstance(quand, (int, float)) and quand > 0:
                fusion[nom] = max(fusion.get(nom, 0), float(quand))
    return fusion


def ecrits_de(bucket):
    """Le registre d'UNE cadence : { nom : epoch }, vide s'il est illisible."""
    try:
        with open(os.path.join(CACHE_OUT, f"{ECRITS_PREFIXE}{bucket}.json"),
                  encoding="utf-8") as f:
            d = json.load(f)
    except (OSError, ValueError):
        return {}
    return {n: q for n, q in d.items() if isinstance(q, (int, float))} if isinstance(d, dict) else {}


def ecrire_ecrits(bucket, noms, quand):
    """Note ce que CE passage a écrit, sans effacer ce qu'il n'a pas mesuré."""
    chemin = os.path.join(CACHE_OUT, f"{ECRITS_PREFIXE}{bucket}.json")
    registre = {}
    try:
        with open(chemin, encoding="utf-8") as f:
            charge = json.load(f)
        if isinstance(charge, dict):
            registre = {k: v for k, v in charge.items()
                        if isinstance(v, (int, float))}
    except (OSError, ValueError):
        registre = {}
    for nom in noms:
        registre[nom] = round(quand)
    with open(chemin, "w", encoding="utf-8") as f:
        json.dump(registre, f, indent=0, sort_keys=True)
    return os.path.basename(chemin)


def age_des_sorties(noms):
    """Âge, en secondes, de la sortie la PLUS RÉCENTE. None si aucune n'existe."""
    ages = []
    for nom in noms:
        try:
            ages.append(time.time() - os.path.getmtime(os.path.join(CACHE_DIR, nom)))
        except OSError:
            continue
    return min(ages) if ages else None


def collecteurs_muets(jobs, aboutis, ecrits, seuil_gel):
    """Les collecteurs sortis en succès dont le cache se fige, avec son âge.

    Trois cas ne sont PAS des pannes et ne doivent pas encombrer le bilan :
    un collecteur qui a écrit ; un collecteur en échec (il est déjà nommé
    ailleurs) ; un collecteur dont la sortie est récente — sa garde de fraîcheur a
    joué son rôle, la source n'a rien publié depuis. Reste ce qui compte : un
    succès, aucune écriture, et une donnée plus vieille que deux tours de cadence.
    """
    muets = []
    for j in jobs:
        if j["id"] not in aboutis or not (j.get("outputs") or []):
            continue
        if set(j["outputs"]) & ecrits:
            continue
        age = age_des_sorties(j["outputs"])
        if age is None:
            continue                      # rien sur le disque : c'est « absents »
        if age > seuil_gel:
            muets.append(f"{j['id']} ({age / 3600:.1f} h)")
    return muets


def ecrits_depuis(instant, noms):
    """Les fichiers de `noms` que quelqu'un a RÉELLEMENT écrits depuis `instant`.

    C'est la seule question qui distingue un collecteur qui a travaillé d'un
    collecteur qui a répondu. Un fichier réécrit à l'identique compte comme écrit :
    la donnée est vérifiée fraîche, elle n'a simplement pas changé.
    """
    faits = set()
    for nom in noms:
        chemin = os.path.join(CACHE_DIR, nom)
        try:
            if os.path.getmtime(chemin) >= instant - 1:
                faits.add(nom)
        except OSError:
            continue
    return faits


def prepare_env(attendus=()):
    """Recrée l'arborescence que les collecteurs attendent."""
    for d in (CACHE_DIR, SITE_DIR, CACHE_OUT):
        os.makedirs(d, exist_ok=True)

    # Les enveloppes shell se placent d'abord dans le dossier où elles vivent sur la
    # machine d'origine. Ce chemin n'existe pas ici : quatre collecteurs mouraient sur
    # « cd: … No such file or directory » avant d'avoir rien fait. On y pointe le
    # dossier des scripts, et leur `cd` retombe sur leurs voisins comme prévu.
    maison = os.path.expanduser("~/Library/Application Support/SiteCryptoFinance")
    if not os.path.exists(maison):
        os.makedirs(os.path.dirname(maison), exist_ok=True)
        try:
            os.symlink(SCRIPTS, maison)
        except OSError:
            shutil.copytree(SCRIPTS, maison)   # si les liens sont refusés
    # Les gros caches d'abord : ils ne sont pas dans le clone, il faut aller les chercher
    # à la source. Sinon la boucle suivante ne trouve dans `release/` que du vide.
    repris = rapatrier_pieces_jointes(attendus)

    # Les collecteurs relisent souvent leur propre cache précédent (fusion, historique,
    # préservation en cas d'échec partiel). Sans cette copie, chaque exécution repartirait
    # de zéro et perdrait l'historique accumulé — et un collecteur dont la source est
    # momentanément muette écraserait ses données au lieu de les conserver.
    # ── RENDRE LEUR ÂGE AUX FICHIERS DU DÉPÔT, AVANT TOUTE COPIE ─────────────
    # Un clone donne à tout le monde la date du clone. Deux mécanismes s'y trompent,
    # pas un seul : la garde de fraîcheur des collecteurs (via la copie qu'on leur
    # rend) ET l'index qui dit au site quelle origine est la plus fraîche — celui-ci
    # lit les fichiers du DÉPÔT et remesure tout fichier dont la date de fichier
    # dépasse celle qu'il avait notée, ce qui est vrai de tous après un clone. C'est
    # pourquoi le premier correctif n'avait pas suffi : l1_valuation_cache.js restait
    # daté « il y a 4 minutes » avec un contenu du 4 août.
    # On date donc la SOURCE ; les copies suivantes héritent (copy2 conserve la date).
    ecrits = lire_ecrits()
    redates = 0
    for dossier in (CACHE_OUT, RELEASE_OUT):
        if not os.path.isdir(dossier):
            continue
        for name in os.listdir(dossier):
            quand = ecrits.get(name)
            chemin = os.path.join(dossier, name)
            if not quand or not os.path.isfile(chemin):
                continue
            try:
                if abs(os.path.getmtime(chemin) - quand) > 2:
                    os.utime(chemin, (quand, quand))
                    redates += 1
            except OSError:
                pass

    restored = 0
    for source in (CACHE_OUT, RELEASE_OUT):
        if not os.path.isdir(source):
            continue
        for name in os.listdir(source):
            src = os.path.join(source, name)
            if not os.path.isfile(src):
                continue
            if not os.path.exists(os.path.join(CACHE_DIR, name)):
                shutil.copy2(src, os.path.join(CACHE_DIR, name))
                restored += 1
            # Sur la machine d'origine, plusieurs collecteurs relisent leur cache
            # précédent À CÔTÉ D'EUX, pas dans le dossier des caches (les deux copies
            # y cohabitent depuis toujours). On reproduit cette disposition, sinon ces
            # collecteurs repartiraient de zéro à chaque exécution — en perdant
            # l'historique qu'ils accumulent, sans que rien ne le signale.
            jumeau = os.path.join(SCRIPTS, name)
            # ⚠ LA COPIE PUBLIÉE GAGNE SUR UNE COPIE VERSIONNÉE PÉRIMÉE.
            # Le 05/09/2026, 1 309 fichiers de données ont été versionnés par erreur
            # dans `scripts/` (marche_NN, univers_NN, intl_detail_NNN, medianes_ind_NN…)
            # et n'en ont plus bougé. « Seulement s'il manque » les gardait donc à
            # jamais : `fetch_secteurs_mondiaux` lisait des fragments de marché du
            # 05/09 et refusait chaque nuit de publier (« vieux de 1 027 h »). La copie
            # de `cache/` est la dernière publication : elle passe devant. Les
            # registres de l'orchestrateur (`_ecrits_*`, `_fleet_status_*`…) ne sont
            # pas des données de collecteur : on n'y touche pas.
            if not os.path.exists(jumeau) or not name.startswith("_"):
                shutil.copy2(src, jumeau)
    return restored, repris, redates


def _sans_chemin_perso(msg):
    """Retire le dossier personnel des messages d'erreur avant publication.

    Le bilan est publié dans un dépôt PUBLIC, et un message d'échec cite volontiers
    le chemin complet du fichier fautif — donc le nom du compte de la machine. C'est
    arrivé au premier essai réel : « univers introuvable (/Users/<compte>/…) ».
    Le message reste lisible, il perd juste ce qu'il n'avait pas à dire.
    """
    return (msg or "").replace(os.path.expanduser("~"), "~")


def _executer(cmd, timeout):
    """Un passage. Renvoie le même dictionnaire que run_one, sans l'identifiant."""
    t0 = time.time()
    try:
        p = subprocess.run(cmd, cwd=SCRIPTS, capture_output=True, text=True,
                           timeout=timeout, env=os.environ.copy())
        ok = p.returncode == 0
        why = "" if ok else (p.stderr or p.stdout or "").strip().splitlines()[-1:] or [""]
        return dict(job="", ok=ok, secs=round(time.time() - t0, 1), code=p.returncode,
                    why="" if ok else _sans_chemin_perso(str(why[0]))[:200])
    except subprocess.TimeoutExpired:
        return dict(job="", ok=False, secs=round(time.time() - t0, 1), code=None,
                    why=f"dépassement du plafond ({timeout/60:.0f} min)")
    except Exception as e:
        return dict(job="", ok=False, secs=round(time.time() - t0, 1), code=None,
                    why=_sans_chemin_perso(f"{type(e).__name__}: {e}")[:200])


def run_one(job, timeout):
    script = os.path.join(SCRIPTS, job["script"])
    if not os.path.exists(script):
        return dict(job=job["id"], ok=False, secs=0, code=None, why="script absent")

    # Les arguments de lancement font partie de la commande, au même titre que le nom
    # du script : `--force` traverse une garde de fraîcheur qui, sans lui, fait sortir
    # le collecteur sans rien collecter ; `--resume` lui fait relire son cache précédent
    # au lieu de repartir d'une page blanche. Les ignorer revenait à lancer une AUTRE
    # commande que celle qui tourne sur la machine d'origine, sans que rien ne le dise.
    cmd = (["bash", script] if script.endswith(".sh")
           else [sys.executable, script]) + list(job.get("args") or [])
    t0 = time.time()

    # Guetteurs de publication : on repasse plusieurs fois dans la même exécution.
    # Le dernier passage fait foi ; les précédents servent à attraper un chiffre qui
    # tombe entre deux cadences. On s'arrête à l'échéance, jamais au milieu d'un passage.
    espacement = REPETITIONS.get(job["id"])
    if espacement:
        # Chaque passage est borné à l'espacement : un passage qui traîne mangerait
        # la rafale entière et on n'aurait gagné qu'un appel sur trois.
        plafond_passage = min(timeout, espacement + 40)
        dernier, passages = None, 0
        while True:
            dernier = _executer(cmd, plafond_passage)
            passages += 1
            reste = RAFALE_ECHEANCE - (time.time() - t0)
            if reste < espacement + 20:
                break
            time.sleep(espacement)
        dernier["secs"] = round(time.time() - t0, 1)
        dernier["job"] = job["id"]
        dernier["passages"] = passages
        return dernier

    try:
        p = subprocess.run(cmd, cwd=SCRIPTS, capture_output=True, text=True,
                           timeout=timeout, env=os.environ.copy())
        secs = round(time.time() - t0, 1)
        ok = p.returncode == 0
        why = "" if ok else (p.stderr or p.stdout or "").strip().splitlines()[-1:] or [""]
        return dict(job=job["id"], ok=ok, secs=secs, code=p.returncode,
                    why="" if ok else _sans_chemin_perso(str(why[0]))[:200])
    except subprocess.TimeoutExpired:
        return dict(job=job["id"], ok=False, secs=round(time.time() - t0, 1),
                    code=None, why=f"dépassement du plafond ({timeout/60:.0f} min)")
    except Exception as e:
        return dict(job=job["id"], ok=False, secs=round(time.time() - t0, 1),
                    code=None, why=_sans_chemin_perso(f"{type(e).__name__}: {e}")[:200])


_CLES_DATE = ("updated", "generated_at", "genere_le", "last_update", "updated_at")



# ══════════════════════════════════════════════════════════════════════════
# LES TÉMOINS — la garde qui regarde DEDANS
# ══════════════════════════════════════════════════════════════════════════
# Les deux gardes ci-dessous regardent l'enveloppe : le poids et la date.
# Mesuré le 30/08/2026, elles ont laissé passer un cache qui perdait 66 cours
# sur 690 — NVIDIA, Oracle, Qualcomm, Samsung — parce qu'il gardait 93 % de son
# poids et portait un horodatage plus récent.
#
# ⚠ ON NE COMPARE PAS « LA RICHESSE ». Un compte de champs non nuls ou un taux
# de remplissage protège aussi la donnée fausse : un fichier entièrement rempli
# de zéros passerait haut la main. On compare des VALEURS NOMMÉES dont on sait
# ce qu'elles doivent valoir.
#
# Pour ajouter un cache : une entrée ici, avec une fonction qui rend
# {nom_du_témoin: valeur} — et rien d'autre à faire.

def _t_tradfi_fund(d):
    """Le cours de quelques poids lourds, et le compte global de cours."""
    out = {}
    tous = []
    for sec in (d.get("sectors") or []):
        tous.extend(sec.get("stocks") or [])
    par = {}
    for x in tous:
        if x.get("symbol") and x["symbol"] not in par:
            par[x["symbol"]] = x
    for sym in ("NVDA", "MSFT", "AAPL", "JPM", "MC.PA", "7203.T"):
        x = par.get(sym)
        if x and isinstance(x.get("price_usd"), (int, float)):
            out["cours " + sym] = True
    n = sum(1 for x in tous if isinstance(x.get("price_usd"), (int, float)))
    if n:
        out["_compte:cours"] = n
    return out


def _t_marche(d):
    """Le jeu de marché : un cours pour les mêmes témoins."""
    out = {}
    lignes = d.get("lignes") or d.get("rows") or []
    if isinstance(d, list):
        lignes = d
    n = 0
    for l in lignes:
        if isinstance(l, dict) and isinstance(l.get("price"), (int, float)):
            n += 1
    if n:
        out["_compte:cours"] = n
    return out


# {motif de nom de fichier: (extracteur, libellé lisible)}
TEMOINS = {
    "tradfi_fundamentals_cache": (_t_tradfi_fund, "fondamentaux TradFi"),
}


def _temoins_de(chemin):
    """Les témoins d'un fichier, ou None si on ne sait pas le lire.

    None n'est PAS un échec : c'est « on ne sait pas », et la garde s'abstient.
    Refuser ce qu'on ne sait pas lire bloquerait toute la publication au premier
    format inattendu."""
    nom = os.path.basename(chemin)
    fn = None
    for motif, (f, _lib) in TEMOINS.items():
        if motif in nom:
            fn = f
            break
    if not fn:
        return None
    try:
        with open(chemin, encoding="utf-8", errors="replace") as h:
            brut = h.read()
        # Les caches existent en .json (machine) et en .js (window.__X__ = {...}).
        # On accepte les deux : c'est le même contenu, et refuser le .js
        # laisserait sans garde exactement le fichier que la page lit.
        i = brut.find("{")
        j = brut.rfind("}")
        if i < 0 or j <= i:
            return None
        d = json.loads(brut[i:j + 1])
        return fn(d)
    except Exception:
        return None


def _temoins_perdus(src, ancien):
    """Ce qui était là avant et ne l'est plus. Liste vide = rien à signaler.

    ⚠ Un témoin absent des DEUX côtés ne compte pas : on ne reproche pas à une
    collecte de ne pas réparer un trou qu'elle n'a pas creusé."""
    neuf = _temoins_de(src)
    vieux = _temoins_de(ancien)
    if neuf is None or vieux is None:
        return []
    perdus = []
    for cle, avant in vieux.items():
        if cle.startswith("_compte:"):
            # Un compte : on tolère le bruit normal d'une collecte, on refuse
            # l'effondrement. Le seuil est haut (5 %) parce qu'un cours qui
            # manque est un cours qu'on n'affiche pas — pas un arrondi.
            apres = neuf.get(cle, 0)
            if isinstance(avant, int) and avant >= 50 and apres < avant * 0.95:
                perdus.append("%s %d → %d" % (cle.split(":", 1)[1], avant, apres))
        elif avant and cle not in neuf:
            perdus.append(cle)
    return perdus


def _json_relisible(chemin):
    """Le fichier se relit-il ? Pour un `.json` seulement.

    Une écriture interrompue laisse un fichier syntaxiquement mort que ni la
    garde de poids ni celle de fraîcheur ne voient : le début est intact — donc
    l'horodatage aussi — et la perte peut rester sous le tiers. Mesuré le
    28/08/2026 : 245 908 octets sur 307 151, soit 80 %, après un
    « Input/output error » sur le dossier partagé.

    On ne valide pas les jumeaux `.js` : ce n'est pas du JSON, et un analyseur
    maison pour du JavaScript coûterait plus qu'il ne protège.
    """
    if not chemin.endswith(".json"):
        return True
    try:
        with open(chemin, encoding="utf-8") as fh:
            json.load(fh)
        return True
    except (OSError, ValueError):
        return False


def _comparable(h):
    """Rend deux horodatages comparables quel que soit leur séparateur.

    « 2026-08-28 11:29 UTC » et « 2026-08-28T16:00:00Z » désignent le même jour,
    mais l'espace se classe AVANT le « T ». Sans cette normalisation, le premier
    paraîtrait toujours plus ancien que le second.
    """
    return (h or "").replace("T", " ", 1)


def _horodatage_interne(chemin):
    """La date que le fichier se donne à lui-même, ou None.

    On lit le DÉBUT du fichier : ces caches portent leur horodatage dans leurs
    premières lignes, et un cache de plusieurs mégaoctets n'a pas à être chargé
    en entier pour être daté.
    """
    try:
        with open(chemin, encoding="utf-8", errors="replace") as fh:
            debut = fh.read(3000)
    except OSError:
        return None
    for cle in _CLES_DATE:
        m = re.search(r'"%s"\s*:\s*"(\d{4}-\d{2}-\d{2}[^"]*)"' % cle, debut)
        if m:
            return m.group(1)
    return None


def collect(manifest):
    """Range les fichiers du manifeste qui ont RÉELLEMENT changé, selon leur poids.

    La comparaison se fait par CONTENU, jamais par date : un collecteur réécrit
    souvent un fichier identique (données inchangées depuis la veille), et se fier
    à la date de modification produirait une publication à chaque passage — du bruit
    qui noie les vrais changements dans l'historique.

    Petits fichiers → `cache/`, versionnés par git.
    Gros fichiers   → `release/`, publiés en pièces jointes remplacées sur place.
    Le comparant reste le même dans les deux cas : la copie précédente, où qu'elle soit.
    """
    os.makedirs(RELEASE_OUT, exist_ok=True)
    small, big, absent, retires, fondus, perimes, casses, vides = [], [], [], [], [], [], [], []
    perdus = non_rendus()
    for name in manifest:
        src = os.path.join(CACHE_DIR, name)
        if not os.path.exists(src):
            absent.append(name)
            continue
        if name in perdus:
            continue          # fabriqué sans sa base : on garde ce qui est publié
        taille = os.path.getsize(src)
        # Un paquet de fiches reste versionné quelle que soit sa taille : la
        # pièce jointe est un canal que la route `/data/` du site ne lit pas.
        heavy = taille >= GIT_SIZE_LIMIT and not _toujours_versionne(name)
        dst = os.path.join(RELEASE_OUT if heavy else CACHE_OUT, name)

        # Un fichier qui FOND est le signe qu'un collecteur a perdu sa base de fusion :
        # il republie ce qu'il a réussi à récupérer aujourd'hui, sans ce qu'il avait
        # accumulé avant. C'est passé inaperçu pendant des semaines sur l'historique
        # fondamental TradFi — 2,17 Mo devenus 741 Ko, 781 valeurs devenues 138, et
        # rien pour le dire : la publication réussissait, le collecteur sortait en
        # succès, seule la profondeur des graphes du site avait disparu. Un tiers de
        # perte n'arrive pas par le jeu normal de la donnée ; on le nomme.
        #
        # ⚠ ET ON REFUSE, on ne se contente plus de NOMMER. Mesuré le 28/08/2026 :
        # un acheminement lancé depuis le PC a écrasé 93 caches du dépôt par des
        # versions plus pauvres — l'archive d'open interest passée de 135 à 67 Ko,
        # le calendrier macro de 53 à 12 Ko. L'avertissement était bien imprimé,
        # au milieu de cinq cents lignes de journal, et la publication a réussi.
        #
        # La cause : ce poste ne collecte qu'une partie du parc. Plusieurs
        # sources lui sont fermées — la cotation Yahoo bride son adresse — et ses
        # collecteurs à cadence rapide réécrivent donc des fichiers appauvris
        # toutes les cinq minutes. Comparer les CONTENUS, comme le faisait cette
        # fonction, ne peut pas distinguer « plus frais » de « plus pauvre ».
        #
        # Un refus est visible et se corrige ; un appauvrissement silencieux, non.
        # AVANT les autres gardes : un fichier qui ne se relit pas n'a pas de
        # taille comparable ni d'horodatage fiable. On ne le publie pas, quelle
        # que soit sa fraîcheur apparente.
        if not _json_relisible(src):
            casses.append("%s (%d Ko, illisible)" % (name, taille // 1024))
            continue

        ancien = next((p for p in (os.path.join(CACHE_OUT, name),
                                   os.path.join(RELEASE_OUT, name)) if os.path.exists(p)), None)
        if ancien:
            avant = os.path.getsize(ancien)
            if avant > 50_000 and taille < avant * 0.66:
                fondus.append(f"{name} ({avant//1024} Ko → {taille//1024} Ko)")
                continue          # ← on NE PUBLIE PAS : la copie du dépôt reste

            # ── ET LA FRAÎCHEUR, PAS SEULEMENT LE POIDS ──
            # La garde ci-dessus ne voit qu'un appauvrissement. Un fichier PÉRIMÉ
            # de même taille passait donc en silence. Mesuré le 28/08/2026 : trois
            # collecteurs SEC — initiés, rachats, gérants 13F — publiaient une
            # donnée du 16 août, douze jours de retard, alors que le runner les
            # produit chaque nuit. La cause était un acheminement lancé depuis le
            # PC, dont le cache local datait du 16 et pesait exactement pareil.
            #
            # Ce poste ne fait pas tourner tous les collecteurs : ses caches
            # vieillissent pendant que ceux du runner avancent, et chaque
            # acheminement risque de remonter le temps.
            #
            # On ne refuse que si les DEUX versions se datent elles-mêmes : sans
            # horodatage, la garde de poids reste seule juge, comme avant.
            h_neuf = _horodatage_interne(src)
            h_vieux = _horodatage_interne(ancien)
            if h_neuf and h_vieux and _comparable(h_neuf) < _comparable(h_vieux):
                perimes.append(f"{name} ({h_vieux[:16]} → {h_neuf[:16]})")
                continue          # ← on NE PUBLIE PAS : le dépôt est plus frais

            # ── ET LE CONTENU, PAS SEULEMENT L'ENVELOPPE ──
            # Les deux gardes ci-dessus regardent le poids et la date. Mesuré le
            # 30/08/2026, elles ont laissé passer un cache qui perdait 66 cours
            # sur 690 — NVIDIA, Oracle, Qualcomm, Samsung — en gardant 93 % de
            # son poids et un horodatage plus récent. Une collecte qui échoue à
            # moitié publie exactement par ce trou-là.
            manque = _temoins_perdus(src, ancien)
            if manque:
                vides.append("%s (%s)" % (name, ", ".join(manque[:4])))
                continue          # ← on NE PUBLIE PAS : le dépôt est plus complet

        # Un fichier peut changer de camp (il grossit avec l'historique qu'il accumule) :
        # on nettoie l'ancienne place, sinon le site continuerait de lire une copie
        # figée pendant que la nouvelle est publiée ailleurs.
        stale = os.path.join(CACHE_OUT if heavy else RELEASE_OUT, name)
        if os.path.exists(stale):
            os.remove(stale)
            if heavy:
                retires.append(name)     # la copie versionnée doit disparaître aussi

        if os.path.exists(dst) and filecmp.cmp(src, dst, shallow=False):
            continue
        shutil.copy2(src, dst)
        (big if heavy else small).append(name)
    return small, big, absent, retires, fondus, perimes, casses, vides


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--bucket", required=True, choices=[b[0] for b in BUCKETS])
    ap.add_argument("--only", help="un seul job, pour tester (étiquette exacte)")
    ap.add_argument("--list", action="store_true", help="affiche la répartition et sort")
    args = ap.parse_args()

    jobs = [j for j in json.load(open(JOBS))["jobs"] if j["category"] == "public"]

    if args.list:
        for name, _, mins in BUCKETS:
            sel = [j for j in jobs if bucket_of(j) == name]
            print(f"{name:7} {len(sel):3} collecteurs  (plafond {mins} min)")
            for j in sorted(sel, key=lambda j: -j["per_day"]):
                print(f"          {j['per_day']:6.1f}/j  {j['id']:26} {j['script']}")
        return 0

    due = [j for j in jobs if bucket_of(j) == args.bucket]
    orphelins = [j["id"] for j in jobs if not j.get("cadence")]
    if orphelins:
        print(f"  ! {len(orphelins)} collecteur(s) sans cadence déclarée : "
              + ", ".join(orphelins[:6]))
    if args.only:
        due = [j for j in jobs if j["id"] == args.only]
        if not due:
            print(f"Aucun job « {args.only} »", file=sys.stderr)
            return 1

    manifest = [l.strip() for l in open(MANIFEST) if l.strip()] if os.path.exists(MANIFEST) else []
    # Ce que les collecteurs de cette cadence vont réécrire : ce sont exactement les
    # fichiers dont ils relisent la version précédente pour la fusionner.
    # Plus ce que cette cadence a écrit récemment sans le déclarer (dix gros fichiers
    # dans ce cas le 29/12/2026 : jamais rendus, donc jamais protégés).
    attendus = ({n for j in due for n in j.get("outputs", [])}
                | {n for n, q in ecrits_de(args.bucket).items()
                   if time.time() - q < 30 * 86400}) & set(manifest)
    restored, repris, redates = prepare_env(attendus)
    timeout = timeout_of(args.bucket)

    print(f"cadence « {args.bucket} » · {len(due)} collecteurs · plafond {timeout//60} min "
          f"· {restored} cache(s) restauré(s) dont {repris} pièce(s) jointe(s), "
          f"{redates} rendu(s) à leur âge réel\n")

    # ── L'ORDRE SUIT LA CHAÎNE, ET NON DEUX VAGUES ───────────────────────────
    #
    # Deux vagues ne savent exprimer qu'une seule profondeur : « ce dont un autre
    # dépend », puis « le reste ». La chaîne des états financiers en compte
    # trois — `univers` → `marche` → `secfunda`/`intlfunda`/`screener`/… →
    # `actionnariat`. `marche` étant lui-même attendu par d'autres, il partait
    # dans la MÊME vague que `univers` et lisait un fichier pas encore écrit.
    #
    # Ce n'est pas une hypothèse : mesuré le 05/09/2026, le job `marche` sortait
    # en erreur chaque nuit depuis le 29/08 et `actionnariat` avec lui. Sept
    # jours de retard sur l'univers dont dépendent six collecteurs, sous un
    # bilan qui affichait « 32/38 OK » — la panne la plus discrète qui soit.
    #
    # On calcule donc des NIVEAUX : un collecteur part quand tous ceux dont il
    # dépend, ET QUI SONT DE CETTE CADENCE, sont finis. Une dépendance qui n'est
    # pas de la cadence courante n'est pas attendue : elle ne viendra jamais.
    par_id = {j["id"]: j for j in due}
    restants = dict(par_id)
    faits = set()
    niveaux = []
    while restants:
        prets = [j for i, j in restants.items()
                 if all(d in faits or d not in par_id
                        for d in DEPENDANCES.get(i, ()))]
        if not prets:
            # Un cycle ne doit pas immobiliser la collecte : on le NOMME et on
            # lance le reste ensemble, ce qui est exactement l'ancien
            # comportement — dégrader, jamais bloquer.
            print("  ! dépendances circulaires, lancées ensemble : "
                  + ", ".join(sorted(restants)))
            prets = list(restants.values())
        niveaux.append(prets)
        for j in prets:
            faits.add(j["id"])
            restants.pop(j["id"])

    if len(niveaux) > 1:
        print("ordre : " + " → ".join(
            "[" + ", ".join(sorted(j["id"] for j in n)) + "]" for n in niveaux))

    t0 = time.time()
    results = []
    budget = BUDGET_PASSAGE_S.get(args.bucket)
    echeance = t0 + budget if budget else None

    perdus = non_rendus()

    def lancer_borne(j):
        sans_base = perdus & set(j.get("outputs") or [])
        if sans_base:
            return dict(job=j["id"], ok=False, secs=0, code=None,
                        why="non lancé : cache précédent hors d'atteinte ("
                            + ", ".join(sorted(sans_base)[:3]) + "), il serait reparti de zéro")
        accorde = temps_accorde(timeout, echeance, time.time())
        if not accorde:
            return dict(job=j["id"], ok=False, secs=0, code=None,
                        why=f"non lancé : budget du passage ({budget // 60} min) épuisé")
        return run_one(j, accorde)

    for vague in niveaux:
        if not vague:
            continue
        with cf.ThreadPoolExecutor(max_workers=PARALLEL) as ex:
            results += list(ex.map(lancer_borne, rapides_d_abord(vague)))
    elapsed = round(time.time() - t0, 1)

    small, big, absent, retires, fondus, perimes, casses, vides = collect(manifest)
    changed = small + big

    # ── QUI A TRAVAILLÉ, QUI S'EST CONTENTÉ DE RÉPONDRE ───────────────────────
    # « Succès » veut dire « sorti sans erreur », pas « a collecté ». Un collecteur
    # dont la garde de fraîcheur se referme sort en succès sans rien écrire — et
    # c'est ainsi que 17 caches sont restés figés seize jours derrière un bilan à
    # 26/26 OK. On mesure donc l'écriture elle-même, et on NOMME les muets.
    surveilles = {n for j in due for n in j.get("outputs", [])} | set(manifest)
    ecrits = ecrits_depuis(t0, surveilles)
    aboutis = {r["job"] for r in results if r["ok"]}
    # Deux tours de cadence, avec un plancher de deux heures : plusieurs collecteurs
    # portent une garde interne PLUS LONGUE que la cadence qui les appelle (les news
    # sont réveillées toutes les 5 min mais ne se réécrivent qu'à l'heure). Sans ce
    # plancher, la sonde les nommerait 55 minutes sur 60 — et une alerte permanente
    # n'alerte plus personne. Un gel de seize jours, lui, reste vu au premier passage.
    muets = collecteurs_muets(due, aboutis, ecrits,
                              max(2 * PERIODES.get(args.bucket, 3600), 7200))

    ko = [r for r in results if not r["ok"]]
    for r in sorted(results, key=lambda r: (r["ok"], -r["secs"])):
        mark = "✓" if r["ok"] else "✗"
        print(f"{mark} {r['secs']:6.1f}s  {r['job']:28} {r['why']}")

    print(f"\n{len(results)-len(ko)}/{len(results)} collecteurs OK en {elapsed}s "
          f"· {len(changed)} fichier(s) modifié(s) : {len(small)} versionné(s), "
          f"{len(big)} en pièce jointe")
    if changed:
        print("  " + ", ".join(changed[:12]) + (" …" if len(changed) > 12 else ""))
    if absent:
        # Un fichier attendu par le site que personne ne produit : ni erreur bruyante
        # ni silence — la page servirait une donnée figée sans que rien ne l'indique.
        print(f"  {len(absent)} fichier(s) du manifeste jamais produit(s) : "
              + ", ".join(absent[:8]) + (" …" if len(absent) > 8 else ""))
    if fondus:
        print(f"  ! {len(fondus)} fichier(s) ont FONDU d'un tiers ou plus et n'ont "
              f"PAS été publiés — la copie du dépôt reste en place : "
              + ", ".join(fondus[:6]) + (" …" if len(fondus) > 6 else ""))
        print("    (soit le collecteur a perdu sa base de fusion, soit ce poste "
              "n'a pas accès à toute la source ; dans les deux cas la version "
              "du dépôt est la plus riche, et c'est elle qu'on garde)")
    if casses:
        # Le plus grave des trois refus : celui-ci veut dire qu'un fichier du
        # cache est MORT, pas seulement périmé ou amaigri. Il faut le
        # reconstruire, pas attendre le passage suivant.
        print(f"  !! {len(casses)} fichier(s) ILLISIBLES, non publiés — "
              f"le cache local est à réparer : " + ", ".join(casses[:6]))

    if perimes:
        # Un fichier PÉRIMÉ de même poids passait sous la garde de taille. Ce
        # refus-là doit se voir autant que l'autre : c'est celui qui a laissé
        # trois collecteurs SEC publier douze jours de retard.
        print(f"  ! {len(perimes)} fichier(s) PLUS ANCIENS que la copie du dépôt, "
              f"non publiés : " + ", ".join(perimes[:6])
              + (" …" if len(perimes) > 6 else ""))
        print("    (ce poste ne fait pas tourner tous les collecteurs ; ses caches "
              "vieillissent pendant que ceux du runner avancent)")

    if vides:
        # Le refus qui manquait. Les trois ci-dessus regardent l'ENVELOPPE — le
        # poids, la date, la relisibilité. Celui-ci regarde le CONTENU, et c'est
        # le seul qui aurait vu passer le cache du 30/08/2026 : 66 cours perdus
        # sur 690, 93 % du poids conservé, horodatage plus récent. NVIDIA,
        # Oracle, Qualcomm et Samsung sans cotation, et les deux gardes d'accord.
        print(f"  !! {len(vides)} fichier(s) ont PERDU des valeurs témoins et "
              f"n'ont PAS été publiés : " + ", ".join(vides[:6])
              + (" …" if len(vides) > 6 else ""))
        print("    (la collecte a réussi mais rendu moins que la fois d'avant — "
              "un repli plus pauvre, une source bridée, un lot en échec avalé ; "
              "la version du dépôt est la plus complète, et c'est elle qu'on garde)")

    if muets:
        # Sorti en succès, n'a rien écrit. Ni erreur ni collecte : exactement la
        # forme que prend une panne quand personne ne la regarde.
        print(f"  ! {len(muets)} collecteur(s) MUETS — succès sans écriture depuis "
              f"plus de deux tours, leur cache publié se fige : " + ", ".join(muets[:8])
              + (" …" if len(muets) > 8 else ""))

    # Bilan cumulatif : on garde l'état des cadences qui n'ont pas tourné cette fois-ci,
    # sinon chaque passage effacerait la vue d'ensemble du parc.
    # Un fichier par cadence : c'était le SEUL fichier écrit par les sept, donc le
    # seul point de conflit quand plusieurs publient en même temps. Séparer supprime
    # le conflit à la racine, au lieu de le rattraper au rebase.
    status_path = os.path.join(CACHE_OUT, f"_fleet_status_{args.bucket}.json")
    status = dict(bucket=args.bucket)
    status["run"] = dict(
        ts=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        total=len(results), ok=len(results) - len(ko), secs=elapsed,
        changed=len(changed), versionnes=len(small), pieces_jointes=len(big),
        absents=len(absent), muets=muets,
        failed=[dict(job=r["job"], why=r["why"]) for r in ko])
    status["updated"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    with open(status_path, "w") as f:
        json.dump(status, f, indent=1, ensure_ascii=False)

    # ── ÂGE DE CHAQUE FICHIER, UN PAR UN (ajouté 2026-08-07) ──────────────────
    # Le bilan ci-dessus dit si la CADENCE a tourné ; il ne dit rien de l'âge d'un
    # fichier donné. C'est cette confusion qui a laissé le Narrative Tracker et le
    # TradFi Tracker servir 6 h de retard pendant que le battement affichait 21 min :
    # un seul chiffre répondait pour 139 fichiers. On publie donc la date de chacun,
    # que la fonction /data/ compare à celle de la copie déployée — fichier par
    # fichier. Voir tools/index_fraicheur.py pour la règle d'extraction, qui doit
    # rester identique des deux côtés.
    # On ne redate QUE les sorties des collecteurs qui ont abouti : un collecteur en
    # échec laisse son cache précédent en place, et le redater le ferait passer pour
    # frais — la panne muette que cet index existe pour rendre visible.
    # Un collecteur qui aboutit sans écrire ne date rien : c'est le mensonge que
    # l'index existe pour supprimer, et il se rejouait ici sous une autre forme —
    # « frais parce que le collecteur est sorti en succès ». On croise donc la
    # réussite avec l'écriture réelle, mesurée sur le disque.
    produits = {n for j in due for n in j.get("outputs", [])
                if any(r["job"] == j["id"] and r["ok"] for r in results)
                and n in ecrits}
    index_path = os.path.join(CACHE_OUT, "_fichiers.json")
    datés = index_fraicheur.ecrire(index_path, [CACHE_OUT, RELEASE_OUT],
                                   status["updated"], produits)
    print(f"  index de fraîcheur : {datés} fichier(s) datés "
          f"({len(produits)} redaté(s) par ce passage)")

    # Les fichiers que CE passage a le droit de redater. L'index est partagé par toutes
    # les cadences : sans cette liste, publier le nôtre effaçait les dates posées
    # entre-temps par les autres (voir tools/fusion_index.py).
    with open(os.path.join(ROOT, ".index_miens"), "w") as f:
        for nom in sorted(produits | set(small) | set(big)):
            f.write(nom + "\n")

    # Le registre voyage avec les données : c'est lui qui rendra leur âge véritable
    # aux caches restitués au passage suivant, sur une machine qui n'a aucun moyen
    # de le deviner autrement.
    registre_nom = ecrire_ecrits(args.bucket, ecrits, time.time())
    print(f"  registre d'écriture : {len(ecrits)} fichier(s) écrits ce passage")

    # Liste EXACTE des fichiers à publier. Sans elle, la publication stockait tout
    # le dossier : les fichiers qu'une autre cadence venait d'ajouter étaient absents
    # de CE poste de travail, donc enregistrés comme des suppressions. Résultat mesuré :
    # sur sept bilans publiés, un seul survivait — chaque cadence annulait les autres.
    with open(os.path.join(ROOT, ".publish_list"), "w") as f:
        for nom in small + [os.path.basename(status_path),
                            os.path.basename(index_path), registre_nom]:
            f.write(f"cache/{nom}\n")
        for nom in retires:
            f.write(f"cache/{nom}\n")

    # Même raisonnement pour les pièces jointes : la liste EXACTE de celles qui ont
    # changé. La publication renvoyait tout le dossier `release/`, ce qui était sans
    # conséquence à un envoi par heure. Depuis que la cadence fine se joue en dix
    # passages dans une même exécution, renvoyer l'inchangé coûterait dix fois le
    # poids du parc. Et on ne peut pas vider `release/` après envoi : c'est la base
    # de comparaison du passage suivant.
    with open(os.path.join(ROOT, ".upload_list"), "w") as f:
        for nom in big:
            f.write(f"{nom}\n")

    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a") as f:
            f.write(f"### {args.bucket} — {len(results)-len(ko)}/{len(results)} OK · "
                    f"{len(changed)} fichier(s) modifié(s) · {elapsed}s\n\n")
            if ko:
                f.write("| Collecteur en échec | Raison |\n|---|---|\n")
                for r in ko:
                    f.write(f"| {r["job"]} | {r['why'][:120]} |\n")

    # Toujours 0 : l'échec d'un collecteur ne doit pas empêcher la publication des
    # autres. Les échecs se lisent dans le bilan, qui est fait pour ça.
    return 0


if __name__ == "__main__":
    sys.exit(main())

# migration : declencheur temporaire (rejoue une collecte reelle apres correction)
# relance apres correction du verrou
# verification de la migration

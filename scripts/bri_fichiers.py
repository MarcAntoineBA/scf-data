"""BRI — LECTEUR DE SECOURS PAR LES FICHIERS OFFICIELS COMPLETS (2026-12-29).

L'interface de données de la BRI (stats.bis.org/api) répond « 503, tous les services sont
arrêtés » depuis le 22/12/2026 : monnaies, crédit total, prix des logements et taux directeurs
du site restaient figés à cette date. La BRI publie les mêmes séries en fichiers complets, à
télécharger librement (https://data.bis.org/bulkdownload), et ceux-là sont à jour.

    lignes("WS_CBPOL", "M.")                          → toutes les zones, en mensuel
    lignes("WS_TC", "Q..H+N+G.A..770.A")              → même clé que l'interface
    lignes("WS_XRU", "D.JP..A", debut="2026-11-01")

rend les mêmes lignes que le CSV de l'interface : {dimension: code, …, TIME_PERIOD, OBS_VALUE}.
Les colonnes du fichier portent « CODE: libellé » ; on ne garde que le code. Les valeurs
absentes ou « NaN » ne sont pas rendues. Aucune donnée → liste vide, jamais d'exception.

Garde : scripts/test_bri_fichiers.py
"""
import os
import csv, io, math, os, sys, time, zipfile
from pathlib import Path
from urllib.request import Request, urlopen

DOSSIER = Path.home() / "Library" / "Caches" / "site_crypto_finance" / "bri_fichiers"
ADRESSE = "https://data.bis.org/static/bulk/{flux}_csv_flat.zip"
FRAICHEUR_H = 12
# Dette internationale (148 Mo) et banques transfrontières (366 Mo, 18 Go une fois ouvert) :
# trimestriels et trop lourds pour un secours ; l'appelant garde son dernier relevé.
TAILLE_MAX = 40_000_000
UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36"
_index: dict = {}


def _dire(m):
    sys.stderr.write(f"[BRI fichiers] {m}\n"); sys.stderr.flush()


def telecharger(flux):
    """Chemin du fichier du flux (repris du disque s'il a moins de 12 h) ou None."""
    DOSSIER.mkdir(parents=True, exist_ok=True)
    f = DOSSIER / f"{flux}.zip"
    if f.exists() and time.time() - f.stat().st_mtime < FRAICHEUR_H * 3600:
        return f
    try:
        with urlopen(Request(ADRESSE.format(flux=flux), headers={"User-Agent": UA}), timeout=120) as r:
            taille = int(r.headers.get("Content-Length") or 0)
            if taille > TAILLE_MAX:
                _dire(f"{flux} : {taille // 10**6} Mo, trop lourd pour un secours — ignoré")
                return None
            contenu = r.read()
        zipfile.ZipFile(io.BytesIO(contenu)).namelist()[0]      # archive lisible, sinon exception
        tmp = f.with_suffix(".tmp")
        tmp.write_bytes(contenu)
        os.replace(tmp, f)
        return f
    except Exception as e:                                       # noqa: BLE001
        _dire(f"{flux} : {type(e).__name__} {str(e)[:80]}")
        return f if f.exists() else None       # le fichier d'hier vaut mieux que rien


def indexer(flux):
    """(dimensions, {codes: [(période, valeur)]}) — le fichier n'est lu qu'une fois."""
    if flux in _index:
        return _index[flux]
    dims, series = [], {}
    f = telecharger(flux)
    if f:
        try:
            z = zipfile.ZipFile(f)
            r = csv.reader(io.TextIOWrapper(z.open(z.namelist()[0]), "utf-8"))
            tete = [c.split(":", 1)[0] for c in next(r)]
            i0, it, iv = tete.index("ACTION") + 1, tete.index("TIME_PERIOD"), tete.index("OBS_VALUE")
            dims = tete[i0:it]
            for l in r:
                if not l[iv] or not l[it] or not l[i0]:
                    continue
                try:
                    if not math.isfinite(float(l[iv])):
                        continue
                except ValueError:
                    continue
                k = tuple(c.split(":", 1)[0] for c in l[i0:it])
                series.setdefault(k, []).append((l[it], l[iv]))
            _dire(f"{flux} : {len(series)} séries")
        except Exception as e:                                   # noqa: BLE001
            _dire(f"{flux} illisible : {type(e).__name__} {str(e)[:80]}")
            dims, series = [], {}
    _index[flux] = (dims, series)
    return _index[flux]


def lignes(flux, cle, debut=None):
    dims, series = indexer(flux)
    if not dims:
        return []
    voulus = [set(p.split("+")) - {""} for p in cle.split(".")]
    voulus += [set()] * (len(dims) - len(voulus))
    if len(voulus) != len(dims):
        _dire(f"{flux} : la clé « {cle} » a {len(voulus)} dimensions, le fichier {len(dims)}")
        return []
    out = []
    for k, pts in series.items():
        if all(not v or c in v for c, v in zip(k, voulus)):
            base = dict(zip(dims, k))
            for t, v in pts:
                if not debut or t >= debut[:len(t)]:
                    out.append({**base, "TIME_PERIOD": t, "OBS_VALUE": v})
    return out

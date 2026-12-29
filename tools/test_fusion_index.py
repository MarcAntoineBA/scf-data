#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Rejoue la panne du 29/12/2026 : une cadence longue et une courte qui publient en même
temps le même index de dates. Deux vrais clones d'un vrai dépôt, dans un dossier jetable.

    python tools/test_fusion_index.py            doit réussir
    python tools/test_fusion_index.py --mutant   sans la fusion : doit échouer
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile

OUTILS = os.path.dirname(os.path.abspath(__file__))
MUTANT = "--mutant" in sys.argv


def sh(cmd, cwd):
    r = subprocess.run(cmd, cwd=cwd, shell=True, capture_output=True, text=True)
    if r.returncode:
        raise SystemExit(f"{cmd}\n{r.stdout}{r.stderr}")
    return r.stdout


def ecrire(chemin, obj):
    os.makedirs(os.path.dirname(chemin), exist_ok=True)
    with open(chemin, "w", encoding="utf-8") as f:
        f.write(obj if isinstance(obj, str) else json.dumps(obj))


def publier(clone, miens, dates, petits=()):
    """La fin d'un passage : index local, liste des siens, puis la boucle de publication."""
    p = os.path.join(clone, "cache", "_fichiers.json")
    index = json.load(open(p))
    index.update(dates)
    ecrire(p, index)
    ecrire(os.path.join(clone, ".index_miens"), "\n".join(miens) + "\n")
    ecrire(os.path.join(clone, ".publish_list"),
           "".join(f"cache/{n}\n" for n in (*petits, "_fichiers.json")))
    sh("git fetch -q origin main && git reset -q origin/main", clone)
    if not MUTANT:
        sh(f'"{sys.executable}" tools/fusion_index.py', clone)
    sh("git add --pathspec-from-file=.publish_list && git commit -q -m x && git push -q origin HEAD:main", clone)


def main():
    base = tempfile.mkdtemp()
    try:
        src = os.path.join(base, "src")
        os.makedirs(os.path.join(src, "tools"))
        for n in ("fusion_index.py", "index_fraicheur.py"):
            shutil.copy(os.path.join(OUTILS, n), os.path.join(src, "tools", n))
        ecrire(src + "/cache/petit.json", {"updated_at": "2026-12-01T00:00:00Z"})
        ecrire(src + "/cache/muet.json", {"x": 1})
        # `petit` porte une date d'index mensongère (trop fraîche) : son contenu doit la corriger.
        ecrire(src + "/cache/_fichiers.json", {"gros.json": "2026-09-04T09:11:15Z",
                                               "petit.json": "2026-12-20T00:00:00Z",
                                               "muet.json": "2026-11-11T00:00:00Z"})
        sh("git init -q -b main . && git config user.name t && git config user.email t@t"
           " && git add . && git commit -q -m init", src)
        sh("git clone -q --bare src depot.git", base)
        for c in ("longue", "courte"):
            sh(f"git clone -q depot.git {c} && cd {c} && git config user.name t && git config user.email t@t", base)
        longue, courte = base + "/longue", base + "/courte"
        # La courte démarre AVANT que la longue publie, et publie APRÈS : c'est la panne.
        publier(longue, ["gros.json"], {"gros.json": "2026-12-28T15:03:00Z"})
        ecrire(courte + "/cache/vif.json", {"v": 2})
        publier(courte, ["vif.json"], {"vif.json": "2026-12-28T15:05:00Z",
                                       "muet.json": "2026-12-28T15:05:00Z"}, ["vif.json"])
        fin = json.loads(sh("git show main:cache/_fichiers.json", base + "/depot.git"))
        attendu = {"gros.json": "2026-12-28T15:03:00Z",    # la date de l'autre survit
                   "vif.json": "2026-12-28T15:05:00Z",     # la nôtre est posée
                   "petit.json": "2026-12-01T00:00:00Z",   # le contenu corrige l'index
                   "muet.json": "2026-11-11T00:00:00Z"}    # pas produit : pas redaté
        ecarts = {n: (fin.get(n), d) for n, d in attendu.items() if fin.get(n) != d}
        for n, (vu, d) in ecarts.items():
            print(f"✗ {n} : {vu} au lieu de {d}")
        print("ÉCHEC" if ecarts else "✓ les dates des autres cadences survivent")
        return 1 if ecarts else 0
    finally:
        shutil.rmtree(base, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())

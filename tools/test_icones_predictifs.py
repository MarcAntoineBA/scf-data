#!/usr/bin/env python3
"""Garde du 29/12/2026 : les icônes des marchés de prédiction ne s'accumulent plus.

Le fichier grossissait chaque jour, a passé 1 Mo le 30/10 et a quitté l'adresse que lisent
les pages : plus aucune icône pendant deux mois.
"""
import json, os, re, sys, tempfile
from pathlib import Path

ICI = os.path.dirname(os.path.abspath(__file__))
src = open(os.path.join(ICI, "..", "scripts", "fetch_predmarkets_extras.py"), encoding="utf-8").read()
src = re.sub(r"(?m)^    _signal\..*$", "    pass", src)


def joue(balayage, veille, affiches, par_numero=()):
    m = {"__name__": "essai"}
    exec(compile(src, "essai", "exec"), m)
    d = Path(tempfile.mkdtemp())
    for k in ("VOL_JSON", "VOL_JS", "ICO_JSON", "ICO_JS"):
        m[k] = d / k
    m["AFFICHES_JSON"] = d / "affiches"
    if affiches is not None:
        m["AFFICHES_JSON"].write_text(json.dumps({"entries": [{"id": k} for k in affiches]}))
    m["ICO_JSON"].write_text(json.dumps({**veille, "meta": {}}))
    m["time"].sleep = lambda s: None
    m["build_volume_payload"] = lambda *a: None
    def get_json(url, timeout=25, params=None):
        if isinstance(params, list):
            voulu = {v for k, v in params if k == "id"}
            return [{"id": k, "icon": "n" + k} for k in par_numero if k in voulu]
        if params["offset"] or balayage is None:
            raise RuntimeError("422")
        return [{"id": k, "icon": "b" + k} for k in balayage] + [{"id": None}] * (100 - len(balayage))
    m["get_json"] = get_json
    m["main"]()
    r = json.loads(m["ICO_JSON"].read_text()); r.pop("meta")
    return r


clos = {str(k): "v" for k in range(1000, 9000)}
defauts = []
def ok(c, t):
    print(("OK   " if c else "ÉCHEC ") + t)
    if not c: defauts.append(t)

r = joue(["1", "2"], {**clos, "3": "v3", "1": "v1"}, ["1", "3", "4"], ["4"])
ok(r == {"1": "b1", "2": "b2", "3": "v3", "4": "n4"}, "marchés clos oubliés, affichés gardés, manquants demandés")
r = joue(None, {**clos, "3": "v3"}, ["3", "4"])
ok(r == {"3": "v3"}, "source muette : les icônes affichées restent")
r = joue(None, {"3": "v3", "5": "v5"}, None)
ok(r == {"3": "v3", "5": "v5"}, "liste des marchés illisible : rien n'est effacé")
sys.exit(1 if defauts else 0)

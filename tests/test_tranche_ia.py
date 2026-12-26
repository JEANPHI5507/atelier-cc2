"""« Tranchage IA », the check of the finished G-code, and the ways out when OrcaSlicer refuses a plate."""

import time

import numpy as np
import pytest
import trimesh
from fastapi.testclient import TestClient

from elegoo_lab import controle, printprep, settings, slicer, threemf, tranche_ia, visioncoupe

GOOD = """; printer_model = Elegoo Centauri Carbon 2
; nozzle_diameter = 0.4
M190 S{bed}
M109 S220
BED_MESH_CALIBRATE
;LAYER_CHANGE
;Z:0.2
G1 X{x} Y100 E.5
G1 X120 Y120 E.5
;===== CC2_END_GCODE =====
M140 S0
M104 S0
; nozzle_temperature = 220
; nozzle_temperature_range_low = 190
; nozzle_temperature_range_high = 240
; filament_max_volumetric_speed = 21
; enable_pressure_advance = 1
; pressure_advance = 0.04
; enable_filament_ramming = 0
; filament_settings_id = "Elegoo PLA @ECC2"
"""


def _states(**kw):
    raw = GOOD.format(**{"bed": 60, "x": 100, **kw}).encode()
    return {c["cle"]: c["etat"] for c in controle.verifier(raw)}


def test_the_check_reads_the_gcode_not_the_settings():
    assert set(_states().values()) == {"ok"}
    assert (
        _states(bed=0)["plateau"] == "bad"
    )  # the cold plate OrcaSlicer's command line lets through
    assert _states(x=270)["limites"] == "bad"
    assert _states(x=255)["limites"] == "ok"
    report = controle.resume(controle.verifier(GOOD.format(bed=0, x=100).encode()))
    assert report["etat"] == "bad" and report["ok"] == report["total"] - 1


@pytest.mark.slicing
def test_a_filament_the_plate_is_not_made_for_is_refused():
    with pytest.raises(ValueError, match="resterait froid"):
        settings.check_materials(["PLA"], "ingenierie")
    assert settings.check_materials(["PLA"], "ingenierie", {"temp_plateau": 60}) == []
    assert settings.check_materials(["PLA"]) == []
    assert "TPU" in settings.check_materials(["PLA", "TPU 95A"])[0]


def test_split_vertices_are_welded_and_closed_meshes_left_alone():
    ball = trimesh.creation.icosphere(subdivisions=2, radius=10)
    v, f = np.asarray(ball.vertices), np.asarray(ball.faces)
    loose, idx = v[f].reshape(-1, 3), np.arange(3 * len(f)).reshape(-1, 3)
    wv, wf = threemf._welded(loose, idx)
    assert len(wv) == len(v) and len(wf) == len(f)
    assert np.allclose(
        wv[wf], v[f]
    )  # same triangles in the same order: the painted colours still match
    same_v, same_f = threemf._welded(v, f)
    assert same_v is v and same_f is f


@pytest.mark.slicing
def test_a_colour_mesh_with_split_vertices_slices(tmp_path):
    """Every glTF with a texture has them; OrcaSlicer answered « -100 » until they were welded."""
    ball = trimesh.creation.icosphere(subdivisions=3, radius=12)
    cols = np.tile(np.uint8([230, 60, 50, 255]), (len(ball.faces), 1))
    cols[ball.triangles_center[:, 2] > 0] = [30, 120, 220, 255]
    ball.unmerge_vertices()
    ball.visual = trimesh.visual.ColorVisuals(ball, face_colors=cols)
    ball.export(tmp_path / "balle.glb")
    r = printprep.prepare_and_slice(
        tmp_path / "balle.glb",
        filaments=["PLA", "PLA"],
        supports="arbre",
        out_dir=tmp_path / "out",
        screen_thumbnail=False,
    )
    assert r["colour_changes"] > 0
    assert r["controle"]["etat"] == "ok"


def test_path_conflict_drops_the_tower_then_the_support_style(tmp_path, monkeypatch):
    tried = []

    def fake(target, out_dir, overrides, **kw):
        tried.append(overrides)
        if "support_style" in overrides:
            raise slicer.PathConflictError("conflit")
        return "tranché"

    monkeypatch.setattr(slicer, "slice_model", fake)
    monkeypatch.setattr(printprep, "_objects", lambda p: 2)
    notes: list[str] = []
    out = printprep._slice_sure(
        tmp_path / "a.3mf",
        tmp_path,
        notes,
        filament=["PLA", "PLA"],
        overrides={"support_style": "tree_slim"},
    )
    assert out == "tranché" and len(tried) == 3 and len(notes) == 1
    assert tried[-1]["enable_prime_tower"] == "0"
    assert all(
        t["exclude_object"] == "1" for t in tried
    )  # two objects: a failed one can be dropped

    def refuse(*a, **k):
        raise slicer.PathConflictError("conflit")

    monkeypatch.setattr(slicer, "slice_model", refuse)
    with pytest.raises(slicer.PathConflictError):  # nothing left to give up: the user sees it
        printprep._slice_sure(tmp_path / "a.3mf", tmp_path, [], filament=["PLA"])


def _mesures(**kw):
    return {
        "taille_mm": [40, 40, 40],
        "contact_mm2": 900,
        "points": [],
        "cles": set(),
        "pentes_douces": 0,
        "changements": 0,
        "matieres": ["PLA"],
        "corrections_bilan": {},
        "reglages_utilisateur": {},
        **kw,
    }


def _plan(**kw):
    return {
        "usage": "decoratif",
        "qualite": "0.20mm Standard",
        "remplissage": None,
        "supports": "aucun",
        "reglages": {},
        "rotate": [0, 0, 0],
        "hauteur": None,
        **kw,
    }


@pytest.mark.slicing
def test_guards_correct_what_the_measures_contradict():
    p, why = tranche_ia.garde_fous(_plan(), _mesures(cles={"surplombs"}))
    assert p["supports"] == "arbre" and len(why) == 1
    p, _ = tranche_ia.garde_fous(_plan(supports="arbre"), _mesures())
    assert p["supports"] == "aucun"
    p, why = tranche_ia.garde_fous(_plan(), _mesures(matieres=["ABS"]))
    assert p["reglages"]["bordure"] == "exterieure" and "rétracte" in why[0]
    p, _ = tranche_ia.garde_fous(
        _plan(usage="fonctionnel", remplissage=5, reglages={"motif": "eclair", "parois": 2}),
        _mesures(),
    )
    assert (p["remplissage"], p["reglages"]["motif"], p["reglages"]["parois"]) == (15, "gyroide", 3)
    p, _ = tranche_ia.garde_fous(
        _plan(reglages={"temp_buse": 300, "avance_pression": 0.1, "debit": 1.1}), _mesures()
    )
    assert p["reglages"] == {}
    p, _ = tranche_ia.garde_fous(_plan(qualite="0.12mm Fine"), _mesures(changements=400))
    assert p["qualite"] == slicer.DEFAULT_QUALITY
    assert tranche_ia.garde_fous(_plan(), _mesures()) == (_plan(), [])


def _row(cle, secondes=1000, etat="ok", **kw):
    return {
        "cle": cle,
        "plan": _plan(**kw),
        "secondes": secondes,
        "controle": {"etat": etat},
    }


def test_the_choice_needs_a_slice_that_passes():
    choose = tranche_ia.choisir
    assert choose([_row("ia"), _row("regles"), _row("actuel")])[0] == "ia"
    assert choose([_row("ia", etat="bad"), _row("regles")])[0] == "regles"
    assert choose([{"cle": "ia", "erreur": "x"}, _row("actuel")])[0] == "actuel"
    assert choose([{"cle": "ia", "erreur": "x"}])[0] is None
    slow = _row("ia", secondes=2000)
    assert choose([slow, _row("regles")])[0] == "regles"  # twice as long for the same layers
    assert choose([_row("ia", 2000, qualite="0.12mm Fine"), _row("regles")])[0] == "ia"


@pytest.fixture
def atelier(tmp_path, monkeypatch, fake_printer_env):
    from elegoo_lab import config
    from elegoo_lab.app import create_app

    lib = tmp_path / "models"
    lib.mkdir()
    monkeypatch.setattr(config, "MODELS_DIR", lib)
    return TestClient(create_app(enable_control=True)), lib


def _finish(client, cid):
    for _ in range(300):
        j = client.get(f"/lab/api/tranche-ia/{cid}").json()
        if j["state"] != "running":
            return j
        time.sleep(0.2)
    raise AssertionError("tranchage IA jamais fini")


@pytest.mark.slicing
def test_the_whole_run_with_and_without_the_vision_model(atelier, monkeypatch):
    client, lib = atelier
    trimesh.creation.box((20, 20, 20)).export(lib / "cube.stl")
    seen = {}

    def ask(text, folder):
        seen["pics"] = sorted(p.name for p in folder.glob("*.png"))
        return {
            "objet": "un cube",
            "usage": "fonctionnel",
            "qualite": "0.24mm Draft",
            "supports": "colonnes",  # nothing hangs: corrected
            "reglages": {"couture": "arriere", "inconnu": 1},
            "explication": "Pièce simple.",
        }, ""

    monkeypatch.setattr(visioncoupe, "ask", ask)
    r = client.post("/lab/api/models/cube.stl/tranche-ia", json={"quality": "0.20mm Standard"})
    assert r.status_code == 200
    j = _finish(client, r.json()["id"])
    assert j["state"] == "done", j
    assert seen["pics"] == ["dessous.png", "piece.png"]
    ia = j["propositions"][0]
    assert j["choix"] == "ia" and j["objet"] == "un cube"
    assert ia["plan"]["supports"] == "aucun" and ia["corrections"]
    assert ia["plan"]["reglages"] == {"couture": "arriere"}
    assert ia["secondes"] > 0 and ia["controle"]["etat"] == "ok"
    assert not list(lib.glob("*.gcode"))  # tries stay out of the library

    monkeypatch.setattr(visioncoupe, "ask", lambda *a: (None, "vibe absent"))
    r = client.post("/lab/api/models/cube.stl/tranche-ia", json={"quality": "0.20mm Standard"})
    j = _finish(client, r.json()["id"])
    assert j["choix"] == "regles" and j["ia_absente"] == "vibe absent"

    assert client.get("/lab/api/tranche-ia/rien").status_code == 404
    (lib / "a.gcode").write_text("G1")
    assert client.post("/lab/api/models/a.gcode/tranche-ia", json={}).status_code == 400

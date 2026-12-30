"""Advice before and after slicing: colour changes, heavy supports, the AI's supports."""

from pathlib import Path

import numpy as np
import trimesh

from elegoo_lab import advisor, assistant, printprep


def _mesh(*boxes):
    v, f, s, off = [], [], [], 0
    for slot, box in boxes:
        v.append(box.vertices)
        f.append(box.faces + off)
        s.append(np.full(len(box.faces), slot))
        off += len(box.vertices)
    vv = np.vstack(v)
    return vv - vv.min(0), np.vstack(f), np.concatenate(s)


def _box(ext, at):
    b = trimesh.creation.box(ext)
    b.apply_translation(at)
    return b


def test_stacked_colours_cost_few_changes():
    # two colour bands one above the other: one change, whatever the height
    v, f, s = _mesh((1, _box((20, 20, 40), (0, 0, 20))), (2, _box((20, 20, 40), (0, 0, 60))))
    changes, mixed = advisor.colour_changes(v, f, s)
    assert changes <= 2 and mixed <= 2


def test_side_by_side_colours_cost_a_change_per_layer():
    # two colours side by side over 40 mm: every 0.2 mm layer holds both
    v, f, s = _mesh((1, _box((10, 20, 40), (0, 0, 20))), (2, _box((10, 20, 40), (10, 0, 20))))
    changes, mixed = advisor.colour_changes(v, f, s)
    assert 190 <= changes <= 205 and mixed > 95


def test_one_colour_costs_nothing():
    v, f, s = _mesh((1, _box((20, 20, 40), (0, 0, 20))))
    assert advisor.colour_changes(v, f, s) == (0, 0)


def test_supports_share_from_gcode(tmp_path):
    g = tmp_path / "x.gcode"
    g.write_text(
        ";TYPE:Outer wall\nG1 X1 Y1 E2.0\nG1 X2 Y1 E2.0\n"
        ";TYPE:Sparse infill\nG1 X3 Y1 E4.0\n"
        ";TYPE:Support\nG1 X4 Y1 E3.0\n;TYPE:Support interface\nG1 X5 Y1 E1.0\n"
        ";TYPE:Prime tower\nG1 X6 Y1 E9.0\n"
    )
    assert (
        abs(printprep.supports_share(g) - 0.5) < 1e-9
    )  # 4 of supports for 8 of part, tower left out
    g.write_text(";TYPE:Outer wall\nG1 X1 Y1 E2.0\n")
    assert printprep.supports_share(g) == 0.0
    assert printprep.supports_share(Path(tmp_path / "absent.gcode")) == 0.0


def test_ai_supports_follow_the_advisor():
    out = assistant.supports_guard({"supports": "arbre_fin"}, [{"key": "elance"}])
    assert out["supports"] == "aucun" and "Supports retirés" in out["explication"]
    kept = assistant.supports_guard({"supports": "arbre"}, [{"key": "surplombs"}])
    assert kept["supports"] == "arbre"
    turned = assistant.supports_guard({"supports": "arbre", "rotate": [90, 0, 0]}, [])
    assert turned["supports"] == "arbre"  # a new pose was not measured

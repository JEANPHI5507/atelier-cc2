"""A flat foot for a part standing on a curve: shaved on a copy, laid as chosen, colours kept."""

import numpy as np
import pytest
import trimesh

from elegoo_lab import advisor, config, footing


@pytest.fixture
def lib(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "MODELS_DIR", tmp_path)
    return tmp_path


def test_a_capsule_on_its_tip_gets_a_flat_foot(lib):
    cap = trimesh.creation.capsule(height=40, radius=10)  # stands on a point
    cap.export(lib / "capsule.stl")
    before = advisor.analyze(lib / "capsule.stl")
    assert any(w["key"] == "adherence" for w in before["warnings"])
    flat = next(w for w in before["warnings"] if w["key"] == "adherence")
    assert flat["also"][0]["action"] == "flatten"
    r = footing.flatten(lib / "capsule.stl")
    assert 0 < r["depth_mm"] <= 3  # at most 5 % of the 60 mm height
    assert r["foot_mm2"] >= footing.MIN_FOOT_MM2
    after = advisor.analyze(lib / r["name"])
    assert not any(w["key"] == "adherence" for w in after["warnings"])
    assert (lib / "capsule.stl").exists()  # the original is kept


def test_the_copy_is_laid_as_chosen_and_keeps_its_colours(lib):
    cap = trimesh.creation.capsule(height=40, radius=10)
    cap.apply_transform(
        trimesh.transformations.rotation_matrix(np.pi / 2, [0, 1, 0])
    )  # lying along X
    cap.visual = trimesh.visual.ColorVisuals(
        cap, vertex_colors=np.tile([200, 30, 30, 255], (len(cap.vertices), 1))
    )
    cap.export(lib / "couchee.glb")
    r = footing.flatten(lib / "couchee.glb", rotate=(0, 90, 0), height_mm=60)  # stood up on its end
    assert r["name"].endswith(".glb") and r["height_mm"] == pytest.approx(
        60 - r["depth_mm"], abs=0.2
    )
    a = advisor.analyze(lib / r["name"])  # no rotation needed any more
    assert a["contact_mm2"] >= footing.MIN_FOOT_MM2
    m = trimesh.load(lib / r["name"], force="mesh")
    assert m.visual.kind == "vertex" and np.allclose(m.visual.vertex_colors[:, 0], 200, atol=2)


def test_a_part_on_a_flat_base_is_left_alone(lib):
    trimesh.creation.box((20, 20, 20)).export(lib / "cube.stl")
    assert footing.plan(lib / "cube.stl")["possible"] is False
    with pytest.raises(ValueError, match="bordure"):
        footing.flatten(lib / "cube.stl")

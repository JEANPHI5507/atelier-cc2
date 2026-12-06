"""The wiping tower only where it pays: a few colour bands print without it, mixed layers keep it."""

from pathlib import Path

import numpy as np
import pytest
import trimesh

from elegoo_lab import printprep, slicer

pytestmark = [
    pytest.mark.slicing,
    pytest.mark.skipif(
        not (slicer.TOOLS / "squashfs-root" / "AppRun").exists(),
        reason="slicer non installé (make slicer)",
    ),
]


def _cube(path: Path, split_axis: int) -> Path:
    """A 20 mm cube cut in two along ``split_axis`` (2: two bands, one change; 0: two colours on every layer)."""
    m = trimesh.creation.box((20, 20, 20))
    m.apply_translation([0, 0, 10])
    m = m.subdivide_to_size(1.0)
    c = m.triangles_center[:, split_axis] > (10 if split_axis == 2 else 0)
    fc = np.where(c[:, None], [30, 60, 200, 255], [210, 40, 40, 255])
    m.visual = trimesh.visual.ColorVisuals(m, face_colors=fc)
    m.apply_transform(
        trimesh.transformations.rotation_matrix(-np.pi / 2, [1, 0, 0])
    )  # glTF is Y-up
    m.export(path)
    return path


def _tower(gcode: Path) -> int:
    return sum(1 for ln in open(gcode, errors="ignore") if ln.startswith(";TYPE:Prime tower"))


def test_two_bands_print_without_a_tower(tmp_path):
    r = printprep.prepare_and_slice(_cube(tmp_path / "bandes.glb", 2), out_dir=tmp_path / "o")
    assert 0 < r["colour_changes"] <= printprep.FEW_CHANGES
    assert _tower(tmp_path / "o" / r["gcode"][0]) == 0
    assert any("pas de tour d'essuyage" in w for w in r["warnings"])


def test_two_colours_on_every_layer_keep_the_tower(tmp_path):
    r = printprep.prepare_and_slice(_cube(tmp_path / "moities.glb", 0), out_dir=tmp_path / "o")
    assert r["colour_changes"] > printprep.FEW_CHANGES
    assert _tower(tmp_path / "o" / r["gcode"][0]) > 0

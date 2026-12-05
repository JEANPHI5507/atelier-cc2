"""The same model twice in the library: offered in the clean-up, never one with its own work."""

import json

import trimesh

from elegoo_lab import config, library


def test_identical_copies_are_offered_in_the_cleanup(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "MODELS_DIR", tmp_path)
    trimesh.creation.box((20, 20, 20)).export(tmp_path / "cube.stl")
    data = (tmp_path / "cube.stl").read_bytes()
    (tmp_path / "cube (2).stl").write_bytes(data)
    (tmp_path / "cube (3).stl").write_bytes(data)
    (tmp_path / ".retouches").mkdir()
    (tmp_path / ".retouches" / "cube (3).stl.json").write_text(json.dumps({}))  # repainted by hand
    trimesh.creation.box((10, 10, 10)).export(tmp_path / "petit.stl")  # another model
    clean = {c["name"]: c["raison"] for c in library.cleanup()}
    assert set(clean) == {"cube (2).stl"}
    assert "cube.stl" in clean["cube (2).stl"]

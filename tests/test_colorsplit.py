"""Each colour printed on its own: the volume shared out between the colours, pieces to glue."""

import numpy as np
import pytest
import trimesh

from elegoo_lab import colorsplit


def _painted_box(side_of):
    """A 30 x 20 x 40 mm box subdivided, each face painted by ``side_of(centre)`` (1-based slot)."""
    b = trimesh.creation.box((30, 20, 40))
    b.apply_translation((15, 10, 20))
    v, f = trimesh.remesh.subdivide_to_size(b.vertices, b.faces, max_edge=2.0)
    slots = np.array([side_of(c) for c in v[f].mean(axis=1)])
    return v, f, slots


def test_two_halves_give_two_pieces_that_fill_the_model():
    v, f, s = _painted_box(lambda c: 1 if c[0] < 15 else 2)
    res = colorsplit.split(v, f, s, name="bloc")
    assert sorted(p.slot for p in res.pieces) == [1, 2]
    total = sum(p.volume_mm3 for p in res.pieces)
    assert total == pytest.approx(30 * 20 * 40, rel=0.01)  # nothing lost, nothing doubled
    for p in res.pieces:
        assert p.volume_mm3 == pytest.approx(total / 2, rel=0.08)  # the seam falls halfway
        assert trimesh.Trimesh(p.vertices, p.faces, process=False).is_watertight


def test_a_speck_melts_into_its_neighbour():
    # a 2 mm dot of colour 2 on a colour 1 box: too small to print and glue on its own
    def side(c):
        return 2 if abs(c[0] - 15) < 2 and abs(c[2] - 20) < 2 and c[1] < 0.1 else 1

    v, f, s = _painted_box(side)
    assert (s == 2).any()
    with pytest.raises(ValueError, match="trop petites"):
        colorsplit.split(v, f, s)


def test_stripes_of_one_colour_are_separate_pieces():
    # three bands bottom to top: 1, 2, 1 -> two pieces of colour 1, one of colour 2
    v, f, s = _painted_box(lambda c: 2 if 15 < c[2] < 25 else 1)
    res = colorsplit.split(v, f, s, name="bloc", colour_names=["rose", "blanc"])
    assert sorted(p.slot for p in res.pieces) == [1, 1, 2]
    assert {p.name for p in res.pieces} == {"bloc - rose 1", "bloc - rose 2", "bloc - blanc"}


def test_one_colour_is_refused():
    v, f, s = _painted_box(lambda c: 1)
    with pytest.raises(ValueError, match="une seule couleur"):
        colorsplit.split(v, f, s)


def test_only_inside_voxels_are_looked_up(monkeypatch):
    # the colour of a voxel outside the model is never read: searching for it only costs time
    from scipy import spatial

    asked = []

    class Tree(spatial.cKDTree):
        def query(self, x, *a, **k):
            asked.append(len(x))
            return super().query(x, *a, **k)

    monkeypatch.setattr(spatial, "cKDTree", Tree)
    v, f, s = _painted_box(lambda c: 1 if c[0] < 15 else 2)
    _, inside, labels = colorsplit._labels(v, f, s, 1.0, pad=3)
    assert asked == [inside.sum()]
    assert inside.sum() < inside.size
    assert set(np.unique(labels[inside])) == {1, 2}
    assert not labels[~inside].any()

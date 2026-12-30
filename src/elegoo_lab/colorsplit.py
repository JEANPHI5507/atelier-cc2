"""Print each colour on its own: the model's volume is shared out between its colours, one solid piece per
colour region, to glue together afterwards.

A multicolour model printed in one go changes filament at nearly every layer where two colours sit side by
side (a twisted ice lolly: ~2000 changes, 30 h, half a kilo of purge). Printed as single-colour pieces it
needs no change at all: each colour's pieces share one plate and one spool.

How the volume is shared: on a voxel grid, every voxel takes the colour of the nearest painted surface, so
the seams fall halfway between colour boundaries, deep inside. Colour regions too small to print and glue
(an eye, a speck) melt into the neighbouring colour first. Each colour's indicator is smoothed and turned
back into a surface; since the smoothed indicators add up to one, two neighbouring colours share the same
seam. Intersected with the original solid, the outer surface stays exactly the model's.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

import manifold3d as mf
import numpy as np
import trimesh

if TYPE_CHECKING:
    from collections.abc import Sequence

GRID_VOXELS = 220  # voxels along the longest side (a 140 mm lolly: 0.64 mm)
MIN_PITCH_MM = 0.35  # small models: no finer than this
MIN_PATCH_MM2 = 30.0  # a painted detail smaller than this (an eye, a dot) cannot be printed and glued on its own
MIN_PIECE_MM3 = 40.0  # a colour region smaller than this cannot be printed and glued: it takes its neighbour's colour
MIN_PIECE_SHARE = 0.004  # ... nor one under 0.4 % of the model
SURFACE_SAMPLES = 400_000  # points on the painted surface (colour of the nearest one)


@dataclass
class ColourPiece:
    name: str
    slot: int  # 1-based filament slot
    vertices: np.ndarray
    faces: np.ndarray
    volume_mm3: float


@dataclass
class ColourSplit:
    pieces: list[ColourPiece]
    merged: int = 0  # colour regions too small to print alone, given to their neighbour
    merged_slots: list[int] = field(default_factory=list)  # colours that lost such regions


def _manifold(v: np.ndarray, f: np.ndarray) -> mf.Manifold:
    m = mf.Manifold(mf.Mesh(np.asarray(v, np.float32), np.asarray(f, np.uint32)))
    if m.status() != mf.Error.NoError or m.is_empty():
        raise ValueError(
            "le modèle n'est pas un volume fermé : répare-le avant de le découper par couleur"
        )
    return m


def _melt_patches(
    v: np.ndarray, f: np.ndarray, slots: np.ndarray
) -> tuple[np.ndarray, int, list[int]]:
    """Painted patches under ``MIN_PATCH_MM2`` take the colour of the nearest larger patch. Seen from the
    volume a small dot is no speck: every voxel nearer to it than to any other surface takes its colour,
    a column as deep as the model is thick."""
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components
    from scipy.spatial import cKDTree

    m = trimesh.Trimesh(v, f, process=False)
    adj = m.face_adjacency
    same = adj[slots[adj[:, 0]] == slots[adj[:, 1]]]
    n = len(f)
    graph = coo_matrix((np.ones(len(same)), (same[:, 0], same[:, 1])), shape=(n, n))
    _, comp = connected_components(graph, directed=False)
    area = np.bincount(comp, weights=m.area_faces)
    small = area[comp] < MIN_PATCH_MM2
    if not small.any() or small.all():
        return slots, 0, []
    centres = m.triangles_center
    _, near = cKDTree(centres[~small]).query(centres[small], workers=-1)
    out = slots.copy()
    out[small] = slots[~small][near]
    lost = sorted({int(x) for x in slots[small]})
    return out, int(len(np.unique(comp[small]))), lost


def _labels(
    v: np.ndarray, f: np.ndarray, slots: np.ndarray, pitch: float, pad: int
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Grid origin, inside mask and nearest-surface colour of every inside voxel centre (0 outside: that
    colour is never read, and looking it up took up to two thirds of the time)."""
    from scipy.spatial import cKDTree

    lo = v.min(0) - pad * pitch
    shape = np.ceil((v.max(0) + pad * pitch - lo) / pitch).astype(int) + 1
    m = trimesh.Trimesh(v, f, process=False)
    pts, fid = trimesh.sample.sample_surface(m, SURFACE_SAMPLES, seed=1)
    pts = np.vstack([pts, v[f].mean(axis=1)])  # every face counts, even a tiny one
    lab = np.concatenate([slots[fid], slots])
    vox = m.voxelized(pitch).fill()  # inside, on its own grid: carried over to ours
    inside = np.zeros(shape, bool)
    idx = np.round((vox.points - lo) / pitch).astype(int)
    ok = ((idx >= 0) & (idx < shape)).all(1)
    inside[tuple(idx[ok].T)] = True
    _, near = cKDTree(pts).query(lo + pitch * np.argwhere(inside), workers=-1)
    labels = np.zeros(shape, lab.dtype)
    labels[inside] = lab[near]
    return lo, inside, labels


def _melt_small(
    inside: np.ndarray, labels: np.ndarray, min_vox: int
) -> tuple[np.ndarray, int, list[int]]:
    """Colour regions of fewer than ``min_vox`` inside voxels take the colour of the nearest kept region;
    every voxel (inside or not) then carries the colour of the nearest kept inside voxel."""
    from scipy import ndimage

    keep = np.zeros_like(inside)
    merged, lost = 0, set()
    for s in np.unique(labels[inside]):
        comp, n = ndimage.label(inside & (labels == s))
        if not n:
            continue
        sizes = ndimage.sum(np.ones_like(comp), comp, index=np.arange(1, n + 1))
        big = 1 + np.flatnonzero(sizes >= min_vox)
        keep |= np.isin(comp, big)
        if len(big) < n:
            merged += n - len(big)
            lost.add(int(s))
    if not keep.any():  # the whole model is specks: keep it as it is
        keep = inside
    _, idx = ndimage.distance_transform_edt(~keep, return_indices=True)
    return labels[tuple(idx)], merged, sorted(lost)


def _region(field_: np.ndarray, lo: np.ndarray, pitch: float) -> mf.Manifold | None:
    from skimage.measure import marching_cubes

    padded = np.pad(field_, 1)  # closed at the grid's edge
    if padded.max() <= 0.5:
        return None
    mv, mfaces, _, _ = marching_cubes(padded, level=0.5)
    verts = (mv - 1) * pitch + lo
    reg = mf.Manifold(mf.Mesh(verts.astype(np.float32), mfaces[:, ::-1].astype(np.uint32)))
    if reg.status() != mf.Error.NoError:
        return None
    if reg.volume() < 0:
        return None
    return reg


def split(
    v: np.ndarray,
    f: np.ndarray,
    slots: np.ndarray,
    *,
    name: str = "piece",
    colour_names: Sequence[str] | None = None,
) -> ColourSplit:
    """Share a closed, painted model (``slots``: 1-based filament per face) out into single-colour solids.
    Each connected region becomes its own piece, biggest first, named after its colour."""
    from scipy import ndimage

    v, f, slots = np.asarray(v, float), np.asarray(f), np.asarray(slots, int)
    # a coloured file often repeats each corner once per colour: the volume needs them shared
    welded = trimesh.Trimesh(v, f, process=False)
    welded.merge_vertices(merge_tex=True, merge_norm=True)
    if len(welded.faces) == len(f):  # merging keeps every face, in order: the paint still matches
        v, f = np.asarray(welded.vertices, float), np.asarray(welded.faces)
    solid = _manifold(v, f)
    if len(np.unique(slots)) < 2:
        raise ValueError("une seule couleur sur ce modèle : rien à séparer")
    slots, patches, lost_patches = _melt_patches(v, f, slots)
    pitch = max(MIN_PITCH_MM, float(np.ptp(v, axis=0).max()) / GRID_VOXELS)
    lo, inside, labels = _labels(v, f, slots, pitch, pad=3)
    total = solid.volume()
    min_vox = max(1, int(max(MIN_PIECE_MM3, MIN_PIECE_SHARE * total) / pitch**3))
    labels, merged, lost = _melt_small(inside, labels, min_vox)
    merged, lost = merged + patches, sorted({*lost, *lost_patches})
    pieces: list[ColourPiece] = []
    for s in np.unique(labels[inside]):
        # a lightly smoothed indicator: neighbouring colours (summing to 1) meet on the same seam
        ind = ndimage.gaussian_filter((labels == s).astype(np.float32), sigma=0.8)
        reg = _region(ind, lo, pitch)
        if reg is None:
            continue
        part = solid ^ reg
        label = (
            colour_names[s - 1] if colour_names and s - 1 < len(colour_names) else f"couleur {s}"
        )
        comps = sorted(
            (c for c in part.decompose() if c.volume() >= 1.0), key=lambda c: -c.volume()
        )
        for k, c in enumerate(comps, 1):
            mesh_ = c.to_mesh()
            pieces.append(
                ColourPiece(
                    f"{name} - {label}" + (f" {k}" if len(comps) > 1 else ""),
                    int(s),
                    np.asarray(mesh_.vert_properties[:, :3], float),
                    np.asarray(mesh_.tri_verts, np.int64),
                    float(c.volume()),
                )
            )
    if len({p.slot for p in pieces}) < 2:
        raise ValueError(
            "les autres couleurs sont trop petites pour être imprimées à part (moins de "
            f"{MIN_PIECE_MM3:.0f} mm³) : imprime le modèle d'un seul tenant"
        )
    pieces.sort(key=lambda p: (p.slot, -p.volume_mm3))
    return ColourSplit(pieces, merged, lost)

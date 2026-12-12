"""A flat foot for a part that stands on a point or a rounded edge.

Scanned or generated models often rest on a curve (the rounded end of an ice lolly, a bead): a few mm²
touch the plate and the part comes loose. Shaving the lowest millimetres off, as the part will be laid,
gives it a flat footprint. This removes a little of the model, so it is never done behind the user's back:
the advisor offers it, the depth is the smallest that gives a real footing (at most ``MAX_DEPTH_MM`` or
``MAX_SHARE`` of the height), and the result is a copy with the original's colours, the original kept.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import manifold3d as mf
import numpy as np
import trimesh

from . import colors, config, mesh, repair

if TYPE_CHECKING:
    from pathlib import Path

MESH_FORMATS = {
    ".glb",
    ".gltf",
    ".obj",
    ".ply",
    ".stl",
}  # what can be written back with its colours
MAX_DEPTH_MM = 5.0  # never shave more than this...
MAX_SHARE = 0.05  # ... nor more than 5 % of the height
STEP_MM = 0.2  # one layer
MIN_FOOT_MM2 = 50.0  # a footing worth the name
FOOT_SHARE = 0.2  # ... or a fifth of the part's widest section, when that is less (capped below)
MAX_FOOT_MM2 = 300.0


def _frame(
    path: Path, rotate: tuple[float, ...] | None, height_mm: float | None
) -> tuple[np.ndarray, np.ndarray, np.ndarray | None, float, float]:
    """The model as it will print, in the same frame as the advisor (colors.solid): vertices (mm, resting
    on Z=0), faces, colours, plus the rotation, scale and lift that undo it."""
    v, f, rgba = repair._load(path)
    r = colors.rotation(rotate)
    r = r if r is not None else np.eye(3)
    if path.suffix.lower() in {".glb", ".gltf"}:  # Y-up file, read Z-up by the workshop
        r = r @ trimesh.transformations.rotation_matrix(np.pi / 2, [1, 0, 0])[:3, :3]
    vr = v @ r.T
    if not height_mm and mesh.info(path).get("unitless"):
        height_mm = mesh.DEFAULT_AI_HEIGHT_MM
    k = height_mm / (float(np.ptp(vr[:, 2])) or 1.0) if height_mm else 1.0
    z0 = float(vr[:, 2].min())
    out = vr * k
    out[:, 2] -= z0 * k
    if r is not None and np.linalg.det(r) < 0:
        f = np.asarray(f)[:, ::-1]
    return out, np.asarray(f), rgba, k, z0


def _solid(v: np.ndarray, f: np.ndarray, rgba: np.ndarray | None) -> mf.Manifold:
    first, inverse, faces = repair._weld_points(v, f)
    props = v[first]
    if rgba is not None:
        col = np.zeros((len(first), 4))
        np.add.at(col, inverse, rgba)
        col /= np.bincount(inverse, minlength=len(first))[:, None]
        props = np.c_[props, col]
    m = mf.Manifold(mf.Mesh(np.asarray(props, np.float32), np.asarray(faces, np.uint32)))
    if m.status() != mf.Error.NoError or m.is_empty():
        raise ValueError("le modèle n'est pas un volume fermé : répare-le d'abord")
    return m


def plan(
    path: Path, *, rotate: tuple[float, ...] | None = None, height_mm: float | None = None
) -> dict[str, Any]:
    """How deep to shave for a real footing, and what it gives: depth, contact before and after."""
    v, f, rgba, *_ = _frame(path, rotate, height_mm)
    solid = _solid(v, f, None)
    height = float(np.ptp(v[:, 2]))
    limit = min(MAX_DEPTH_MM, MAX_SHARE * height)
    zs = np.arange(0.0, height, max(STEP_MM, height / 200))
    widest = max(solid.slice(float(z)).area() for z in zs[1:]) if len(zs) > 1 else 0.0
    target = min(MAX_FOOT_MM2, max(MIN_FOOT_MM2, FOOT_SHARE * widest))
    target = min(target, 0.9 * widest)
    before = solid.slice(0.05).area()
    if before >= target:  # already standing on a real footing
        return {"possible": False, "contact_mm2": round(before), "max_depth_mm": round(limit, 1)}
    best = None
    for d in np.arange(STEP_MM, limit + 1e-6, STEP_MM):
        a = solid.slice(float(d)).area()
        best = (float(d), a)
        if a >= target:
            break
    if best is None or best[1] <= before * 1.2 or best[1] < 0.5 * MIN_FOOT_MM2:
        return {"possible": False, "contact_mm2": round(before), "max_depth_mm": round(limit, 1)}
    return {
        "possible": True,
        "depth_mm": round(best[0], 1),
        "contact_mm2": round(before),
        "foot_mm2": round(best[1]),
        "max_depth_mm": round(limit, 1),
    }


def flatten(
    path: Path,
    *,
    rotate: tuple[float, ...] | None = None,
    height_mm: float | None = None,
    depth_mm: float | None = None,
) -> dict[str, Any]:
    """Write a copy of ``path`` with its lowest ``depth_mm`` (as it will be laid) shaved flat."""
    if path.suffix.lower() not in MESH_FORMATS:
        raise ValueError(
            "aplatir le pied marche sur les maillages (STL, GLB, OBJ, PLY), pas sur un projet 3MF"
        )
    p = plan(path, rotate=rotate, height_mm=height_mm)
    if depth_mm is None:
        if not p["possible"]:
            raise ValueError(
                f"même en retirant {p['max_depth_mm']:g} mm, le pied ne gagne presque rien : ajoute "
                "plutôt une bordure, ou pose la pièce sur une autre face"
            )
        depth_mm = p["depth_mm"]
    v, f, rgba, k, z0 = _frame(path, rotate, height_mm)
    solid = _solid(v, f, rgba)
    lo, hi = np.asarray(solid.bounding_box()[:3]), np.asarray(solid.bounding_box()[3:])
    keep = mf.Manifold.cube(
        (hi - lo + 2) * [1, 1, 1] - [0, 0, depth_mm + 1], center=False
    ).translate([lo[0] - 1, lo[1] - 1, depth_mm])
    cut = solid ^ keep
    if cut.is_empty():
        raise ValueError("rien ne reste après l'aplatissement")
    out_mesh = cut.to_mesh()
    props = np.asarray(out_mesh.vert_properties, float)
    vv = props[:, :3].copy()
    vv[:, 2] += z0 * k
    vv = vv / k  # the file's own units, laid as chosen: the copy opens standing on its new foot
    if path.suffix.lower() in {".glb", ".gltf"}:  # written back Y-up, as the workshop reads glTF
        vv = vv @ trimesh.transformations.rotation_matrix(np.pi / 2, [1, 0, 0])[:3, :3]
    m = trimesh.Trimesh(vv, np.asarray(out_mesh.tri_verts), process=False)
    if rgba is not None and props.shape[1] >= 7:
        col = props[:, 3:7]
        blank = (
            col[:, 3] < 1
        )  # the new flat face's corners carry no colour: the nearest coloured one
        if blank.any() and (~blank).any():
            from scipy.spatial import cKDTree

            _, near = cKDTree(props[~blank, :3]).query(props[blank, :3])
            col[blank] = col[~blank][near]
        m.visual = trimesh.visual.ColorVisuals(
            m, vertex_colors=np.clip(col, 0, 255).astype(np.uint8)
        )
    stem = path.stem.removesuffix(" (pied plat)")
    suffix = path.suffix.lower() if path.suffix.lower() != ".gltf" else ".glb"
    if rgba is not None and suffix == ".stl":
        suffix = ".glb"
    out = config.MODELS_DIR / f"{stem} (pied plat){suffix}"
    n = 1
    while out.exists():
        n += 1
        out = config.MODELS_DIR / f"{stem} (pied plat {n}){suffix}"
    m.export(out)
    return {
        "name": out.name,
        "height_mm": round(float(np.ptp(v[:, 2])) - float(depth_mm), 1) if height_mm else None,
        "depth_mm": round(float(depth_mm), 1),
        "contact_mm2": p["contact_mm2"],
        "foot_mm2": round(cut.slice(float(depth_mm) + 0.05).area()),
    }

"""What a made-to-measure part was made from: its kind and its sizes, kept so that it can be opened again and changed.
Every change is a new file; the versions of one part share the same ``base``."""

from __future__ import annotations

import hashlib
import re
from typing import Any

from . import config, library, parametric

PHOTO = re.compile(r"@([0-9a-f]{40})")


def _dir():
    return config.MODELS_DIR / ".recettes"  # looked up each time: tests swap the library


def _pack(key: str, values: dict[str, Any]) -> dict[str, Any]:
    """Photos go to their own file: the library index is read at every listing and must stay small."""
    out = {}
    for p in parametric.KINDS[key].params:
        v = values.get(p.name, p.default)
        if p.kind == "image" and v and not PHOTO.fullmatch(str(v)):
            sha = hashlib.sha1(str(v).encode(), usedforsecurity=False).hexdigest()
            config.write_atomic(_dir() / sha, str(v))
            v = "@" + sha
        out[p.name] = v
    return out


def values_of(rec: dict[str, Any]) -> dict[str, Any]:
    out = dict(rec["values"])
    for k, v in out.items():
        if isinstance(v, str) and (m := PHOTO.fullmatch(v)):
            f = _dir() / m[1]
            out[k] = f.read_text() if f.is_file() else ""
    return out


def create(
    key: str, values: dict[str, Any], base: str | None = None, name: str | None = None
) -> dict[str, Any]:
    """Makes the part and remembers its recipe. ``base``: the model it is a new version of."""
    out = parametric.create(key, values, name)
    idx = library.load_index()
    old = (idx.get(base) or {}).get("recette") if base else None
    family = old["base"] if old and old["key"] == key else out.name
    version = 1 + max(
        (r["version"] for e in idx.values() if (r := e.get("recette")) and r["base"] == family),
        default=0,
    )
    library.annotate(
        out.name,
        recette={"key": key, "values": _pack(key, values), "base": family, "version": version},
    )
    return {"name": out.name, "version": version}


def of(name: str) -> dict[str, Any] | None:
    """The recipe of a library model with its settings and its other versions; None for any other model."""
    idx = library.load_index()
    rec = (idx.get(name) or {}).get("recette")
    kind = parametric.KINDS.get(rec["key"]) if rec else None
    if not rec or kind is None:
        return None
    return {
        "key": kind.key,
        "title": kind.title,
        "params": [p.__dict__ for p in kind.params],
        "values": values_of(rec),
        "version": rec["version"],
        "versions": sorted(
            (
                {"name": n, "version": r["version"]}
                for n, e in idx.items()
                if (r := e.get("recette"))
                and r["base"] == rec["base"]
                and (config.MODELS_DIR / n).is_file()
            ),
            key=lambda x: x["version"],
        ),
    }

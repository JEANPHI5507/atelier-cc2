"""Durée réelle d'une impression : l'estimation d'OrcaSlicer, corrigée d'après les impressions passées.

L'écart entre l'estimation et le temps réel varie d'une impression à l'autre (de -20 % à +5 % sur
l'historique de cet atelier) sans qu'une cause simple l'explique (le nombre de changements de couleur ne
le prédit pas mieux). On ne donne donc pas un chiffre « corrigé » mais une fourchette : les 10e et
90e centiles du rapport réel / estimé des impressions terminées. Le temps réel compte la chauffe et le
nivellement (la galerie note le début dès que l'imprimante quitte le repos).

Le mode silencieux (vitesse 50 %) a sa propre fourchette, mesurée de la même façon : le veilleur note
dans la galerie combien de secondes chaque impression a passé à chaque vitesse (``vitesse_s``). Une
impression compte pour la vitesse où elle a passé au moins 70 % de son temps ; les anciennes, sans ce
relevé, comptent comme normales (100 %).
"""

from __future__ import annotations

import re
import time
from pathlib import Path
from typing import Any

from . import config

MIN_ESTIM_S = 1800  # under half an hour, heating and levelling weigh too much in the ratio
RATIO_MIN, RATIO_MAX = 0.4, 2.0  # outside: a wrong record (file re-sliced under its name...)
DERNIERES = 60  # the most recent prints: printer, settings and profiles change
MIN_N = 8  # below: the default range
DEFAUT = {"bas": 0.85, "mediane": 1.0, "haut": 1.10}
NORMAL, SILENCIEUX = 100, 50
DOMINANTE = 0.7  # share of the printing time at one speed for the print to count for it
# silent: half speed, but accelerations and heating do not slow down as much. Until measured, a wide guess.
SILENCE_MIN_N = 3
SILENCE_RATIO = (0.8, 4.0)
SILENCE_DEFAUT = {"bas": 1.4, "mediane": 1.7, "haut": 2.0}
CACHE_S = 300

_cache: tuple[float, list[dict[str, Any]]] | None = None


def secondes(texte: str | None) -> int | None:
    """« 7h 40m 29s » / « 1d 2h 3m » (OrcaSlicer) -> secondes ; None si illisible."""
    s = sum(
        int(n) * {"d": 86400, "h": 3600, "m": 60, "s": 1}[u]
        for n, u in re.findall(r"(\d+)\s*([dhms])", texte or "")
    )
    return s or None


def estimation(nom: str | None) -> int | None:
    """L'estimation qu'OrcaSlicer a écrite dans un G-code de la bibliothèque, en secondes."""
    if not nom:
        return None
    p = config.MODELS_DIR / Path(nom).name
    if p.suffix.lower() != ".gcode" or not p.is_file():
        return None
    from . import library

    try:
        return secondes(library._header_meta(p).get("temps"))
    except OSError:
        return None


def _quantile(xs: list[float], q: float) -> float:
    xs = sorted(xs)
    k = (len(xs) - 1) * q
    i = int(k)
    return xs[i] + (xs[min(i + 1, len(xs) - 1)] - xs[i]) * (k - i)


def vitesse(m: dict[str, Any]) -> int | None:
    """The speed (%) a print ran at for most of its time; 100 for an old one without the record; None if mixed."""
    v = {int(k): s for k, s in (m.get("vitesse_s") or {}).items() if s > 0}
    total = sum(v.values())
    if not total:
        return NORMAL
    pct, s = max(v.items(), key=lambda kv: kv[1])
    return pct if s >= DOMINANTE * total else None


def fourchette(entries: list[dict[str, Any]] | None = None, mode: int = NORMAL) -> dict[str, Any]:
    """{bas, mediane, haut} : facteurs à appliquer à une estimation ; n : impressions comparées.
    mode : la vitesse (100 normal, 50 silencieux)."""
    global _cache
    if entries is None:
        if not (_cache and time.time() - _cache[0] < CACHE_S):
            from . import gallery

            _cache = (time.time(), gallery.entries())
        return fourchette(_cache[1], mode)
    silence = mode == SILENCIEUX
    rmin, rmax = SILENCE_RATIO if silence else (RATIO_MIN, RATIO_MAX)
    min_n = SILENCE_MIN_N if silence else MIN_N
    defaut = SILENCE_DEFAUT if silence else DEFAUT
    ratios = []
    for m in sorted(entries, key=lambda m: m.get("debut") or 0, reverse=True):
        if m.get("issue") != "terminee" or not m.get("duree_s") or vitesse(m) != mode:
            continue
        estim = m.get("estim_s") or estimation(m.get("fichier"))
        if not estim or estim < MIN_ESTIM_S:
            continue
        r = m["duree_s"] / estim
        if rmin <= r <= rmax:
            ratios.append(r)
        if len(ratios) >= DERNIERES:
            break
    if len(ratios) < min_n:
        return {**defaut, "n": len(ratios), "defaut": True}
    return {
        "bas": round(_quantile(ratios, 0.1), 3),
        "mediane": round(_quantile(ratios, 0.5), 3),
        "haut": round(_quantile(ratios, 0.9), 3),
        "n": len(ratios),
        "defaut": False,
    }


def oublier() -> None:
    """Recompute at the next call (a print just ended)."""
    global _cache
    _cache = None

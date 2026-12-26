"""The last look before printing: reads the finished G-code and checks it against what the CC2 needs.

The settings can be right and the file still wrong (a plate the filament has no temperature for gave ``M190 S0``
without a word from OrcaSlicer's command line). So the G-code itself is read, never the settings asked for.
Each check is ``{"cle", "titre", "etat": ok|warn|bad, "detail"}``; ``bad`` = this print would very likely fail.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any

from . import config

if TYPE_CHECKING:
    from pathlib import Path

BED = 256.0
CHUTE = (246.0, 20.0)  # x above, y below: the corner the CC2 profile excludes (bed_exclude_area)
MARGE = 0.3  # half a line width: OrcaSlicer's coordinates are line centres
_CONF = re.compile(rb"^; ([a-z_0-9]+) = (.*?)\r?$", re.M)
_EXTRUDE = re.compile(rb"^G1 X(-?[\d.]+) Y(-?[\d.]+) E\.?\d", re.M)
_TOOL = re.compile(rb"^M6211 [^\n]*?\bT(\d+)", re.M)


def _split(value: str) -> list[str]:
    """OrcaSlicer's lists: numbers joined with commas, names with semicolons."""
    return [x.strip().strip('"') for x in re.split(r"[;,]", value) if x.strip()]


def _nums(value: str) -> list[float]:
    out = []
    for x in _split(value):
        try:
            out.append(float(x.rstrip("%")))
        except ValueError:
            continue
    return out


def verifier(gcode: Path | bytes) -> list[dict[str, str]]:
    raw = gcode if isinstance(gcode, bytes) else gcode.read_bytes()
    conf = {k.decode(): v.decode("utf-8", "ignore") for k, v in _CONF.findall(raw)}
    out: list[dict[str, str]] = []

    def add(cle: str, titre: str, etat: str, detail: str) -> None:
        out.append({"cle": cle, "titre": titre, "etat": etat, "detail": detail})

    # --- the machine this file was made for
    model = conf.get("printer_model", "")
    add(
        "machine",
        "Profil Centauri Carbon 2",
        "ok" if model == "Elegoo Centauri Carbon 2" else "bad",
        f"Tranché pour « {model or 'imprimante inconnue'} », buse {conf.get('nozzle_diameter', '?')} mm.",
    )

    # --- temperatures, as the printer will receive them
    used = sorted({int(t) for t in _TOOL.findall(raw)}) or [0]
    beds = [int(x) for x in re.findall(rb"^M190 S(\d+)", raw, re.M)]
    nozzle = [int(x) for x in re.findall(rb"^M109 S(\d+)", raw, re.M)]
    if not beds or beds[0] <= 0:
        add(
            "plateau",
            "Plateau chauffé",
            "bad",
            "Le plateau resterait froid : cette matière n'est pas prévue pour le plateau choisi, "
            "la première couche ne collerait pas.",
        )
    else:
        add("plateau", "Plateau chauffé", "ok", f"{beds[0]} °C dès la première couche.")
    lo, hi = _nums(conf.get("nozzle_temperature_range_low", "")), _nums(
        conf.get("nozzle_temperature_range_high", "")
    )
    asked = _nums(conf.get("nozzle_temperature", ""))
    off = [
        f"bobine {i + 1} : {asked[i]:.0f} °C (prévu {lo[i]:.0f} à {hi[i]:.0f})"
        for i in used
        if i < min(len(asked), len(lo), len(hi)) and not lo[i] <= asked[i] <= hi[i]
    ]
    add(
        "buse",
        "Température de buse",
        "warn" if off or not nozzle else "ok",
        (
            "Hors de la plage de la matière — " + " ; ".join(off) + "."
            if off
            else " / ".join(f"{asked[i]:.0f}" for i in used if i < len(asked))
            + " °C, dans la plage de la matière."
        ),
    )

    # --- flow limits and pressure advance of every spool used
    flow, pa_on, pa = (
        _nums(conf.get("filament_max_volumetric_speed", "")),
        _nums(conf.get("enable_pressure_advance", "")),
        _nums(conf.get("pressure_advance", "")),
    )
    capped = all(i < len(flow) and flow[i] > 0 for i in used)
    add(
        "debit",
        "Débit limité par la matière",
        "ok" if capped else "warn",
        (
            "Au plus " + " / ".join(f"{flow[i]:g}" for i in used) + " mm³/s."
            if capped
            else "Aucune limite de débit dans le profil : risque de sous-extrusion à grande vitesse."
        ),
    )
    adv = all(i < len(pa_on) and pa_on[i] for i in used)
    add(
        "pression",
        "Avance de pression",
        "ok" if adv else "warn",
        (
            "Active (" + " / ".join(f"{pa[i]:g}" for i in used if i < len(pa)) + ") : angles nets."
            if adv
            else "Désactivée : les angles seront gonflés."
        ),
    )

    # --- levelling
    mesh_on = re.search(rb"^BED_MESH_CALIBRATE", raw, re.M) is not None
    add(
        "nivellement",
        "Nivellement sous la pièce",
        "ok" if mesh_on or not config.level_each_print() else "warn",
        (
            "Le plateau est palpé juste sous la pièce avant l'impression."
            if mesh_on
            else "Retiré du fichier : l'imprimante nivelle tout le plateau elle-même."
        ),
    )

    # --- everything extruded stays on the plate, clear of the purge chute's corner
    start = raw.find(b";LAYER_CHANGE")
    xs, ys, chute = [], [], False
    for m in _EXTRUDE.finditer(raw, max(start, 0)):
        x, y = float(m[1]), float(m[2])
        xs.append(x)
        ys.append(y)
        chute = chute or (x > CHUTE[0] and y < CHUTE[1])
    top = max((float(z) for z in re.findall(rb"^;Z:([\d.]+)", raw, re.M)), default=0.0)
    if xs:
        inside = (
            min(xs) >= -MARGE
            and min(ys) >= -MARGE
            and max(xs) <= BED + MARGE
            and max(ys) <= BED + MARGE
            and top <= BED
        )
        add(
            "limites",
            "Dans les limites du plateau",
            "ok" if inside and not chute else "bad",
            (
                f"X {min(xs):.0f} à {max(xs):.0f}, Y {min(ys):.0f} à {max(ys):.0f}, {top:.1f} mm de haut."
                if inside and not chute
                else (
                    "La pièce déborde sur le coin avant droit, réservé à la machine."
                    if inside
                    else f"La pièce sort du volume de {BED:.0f} mm."
                )
            ),
        )

    # --- colour changes
    ram = conf.get("enable_filament_ramming", "0").split(",")[0]
    if len(used) > 1 or ram != "0":
        ok = ram == "0" and max(used) < 4
        add(
            "canvas",
            "Changements de couleur CANVAS",
            "ok" if ok else "bad",
            (
                f"{len(used)} bobines, purge dans la goulotte, sans poussée forcée (évite l'erreur 1243)."
                if ok
                else "Réglage incompatible avec le CANVAS : la CC2 s'arrêterait en erreur 1243."
            ),
        )
    names = _split(conf.get("filament_settings_id", ""))
    known = bool(names) and all(n.startswith("Elegoo ") and n.endswith("@ECC2") for n in names)
    add(
        "profils",
        "Profils reconnus par l'imprimante",
        "ok" if known else "bad",
        (
            ", ".join(dict.fromkeys(n[7:-6].strip() for n in names)) + "."
            if known
            else "Nom de filament inconnu de la CC2 : elle refuserait le fichier."
        ),
    )

    # --- the end of the print
    end = re.search(
        rb"^;=+ CC2_END_GCODE", raw, re.M
    )  # the header's copy of the profile does not start the line
    tail = raw[end.start() :] if end else b""
    cooled = b"M140 S0" in tail and re.search(rb"^M104 S0", tail, re.M) is not None
    add(
        "fin",
        "Arrêt propre",
        "ok" if cooled else "warn",
        (
            "Chauffes coupées à la fin."
            if cooled
            else "Les chauffes ne sont pas coupées en fin de fichier."
        ),
    )
    return out


def bilan(points: list[dict[str, str]]) -> str:
    etats = {p["etat"] for p in points}
    return "bad" if "bad" in etats else "warn" if "warn" in etats else "ok"


def resume(points: list[dict[str, str]]) -> dict[str, Any]:
    return {
        "etat": bilan(points),
        "ok": sum(p["etat"] == "ok" for p in points),
        "total": len(points),
        "points": points,
    }

"""Headless slicing with OrcaSlicer's CLI and its built-in Centauri Carbon 2 profiles.

OrcaSlicer's CLI takes exactly one machine and one process file and cannot
resolve ``inherits`` for files it is handed, so the process profile is
flattened here (parent chain merged) before user overrides are applied.
"""

from __future__ import annotations

import json
import re
import subprocess
import tempfile
import threading
import unicodedata
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

from . import catalog, config, controle

TOOLS = config.ROOT / "tools" / "orcaslicer"
DEFAULT_NOZZLE = "0.4"
DEFAULT_QUALITY = "0.20mm Standard"
DEFAULT_FILAMENT = "PLA"
MESH_INPUT = {".stl", ".3mf", ".obj", ".step", ".stp"}


class SliceError(RuntimeError):
    pass


class PathConflictError(SliceError):
    """OrcaSlicer's command line found two toolpaths in each other's way (-101, code 155): most often the wiping
    tower, which has no room left beside a wide part. Worth one retry without it."""


class SupportNeededError(SliceError):
    """OrcaSlicer's command line refused a part sliced without supports (return -100): worth one retry with them."""


def binary() -> Path:
    cfg = config.slicer_path()
    for cand in (cfg, TOOLS / "squashfs-root" / "AppRun"):
        if cand and Path(cand).is_file():
            return Path(cand)
    raise SliceError(
        "Slicer introuvable. Lance: make slicer   (ou renseigne [slicer] path dans config.toml)"
    )


def profiles_dir() -> Path:
    d = binary().parent / "resources" / "profiles" / "Elegoo"
    if not d.is_dir():
        raise SliceError(f"profils Elegoo introuvables dans {d}")
    return d


@lru_cache(maxsize=1)
def _index() -> dict[str, dict[str, Any]]:
    idx: dict[str, dict[str, Any]] = {}
    for p in profiles_dir().rglob("*.json"):
        try:
            d = json.loads(p.read_text())
        except (OSError, ValueError):
            continue
        if isinstance(d, dict) and "name" in d:
            d["_path"] = str(p)
            idx[d["name"]] = d
    return idx


def _flat(name: str) -> dict[str, Any]:
    d = _index()[name]
    base = _flat(d["inherits"]) if d.get("inherits") else {}
    return {**base, **{k: v for k, v in d.items() if k not in ("inherits", "_path")}}


# a per-object raft spreads past its piece and, on a full plate, onto the next one: OrcaSlicer's command line
# then refuses the whole plate ("gcode path conflicts", -101) where Bambu Studio only warns
_SLICES = threading.BoundedSemaphore(
    2
)  # OrcaSlicer takes every core and up to a GB: two at once, no more
_NOT_PER_OBJECT = {"raft_layers"}


def object_settings(settings: dict[str, str]) -> dict[str, str]:
    """The per-object settings of a 3MF that OrcaSlicer takes: Bambu Studio's own keys (skin_infill_density...)
    make it fail. All of them when OrcaSlicer is missing here: nothing slices then, the file just keeps them.
    """
    try:
        known = _flat(f"{DEFAULT_QUALITY} @Elegoo CC2 {DEFAULT_NOZZLE} nozzle")
    except (SliceError, KeyError, OSError):
        return dict(settings)
    return {k: v for k, v in settings.items() if k in known and k not in _NOT_PER_OBJECT}


def machine_profile(nozzle: str) -> Path:
    name = f"Elegoo Centauri Carbon 2 {nozzle} nozzle"
    if name not in _index():
        raise SliceError(
            f"pas de profil machine pour une buse de {nozzle} mm (disponibles: {nozzles()})"
        )
    return Path(_index()[name]["_path"])


def nozzles() -> list[str]:
    return sorted(
        n.split()[-2]
        for n in _index()
        if re.fullmatch(r"Elegoo Centauri Carbon 2 [\d.]+ nozzle", n)
    )


def qualities(nozzle: str = DEFAULT_NOZZLE) -> list[str]:
    suffix = f" @Elegoo CC2 {nozzle} nozzle"
    return sorted(n[: -len(suffix)] for n in _index() if n.endswith(suffix) and n[0].isdigit())


def clearances(nozzle: str = DEFAULT_NOZZLE) -> tuple[float, float]:
    """The CC2's own clearances for printing one piece at a time (Orca ``by object``): how far
    another finished piece must stand (extruder_clearance_radius) and how tall a piece may be
    (extruder_clearance_height_to_rod, the X carriage passing over it). OrcaSlicer's command
    line never checks them, so we do."""
    m = _flat(f"Elegoo Centauri Carbon 2 {nozzle} nozzle")
    return (
        float(m.get("extruder_clearance_radius", 50)),
        float(m.get("extruder_clearance_height_to_rod", 35)),
    )


def filaments() -> list[str]:
    """Elegoo's CC2 filaments, then the user's own profiles (catalog) built on one of them."""
    elegoo = sorted(
        n[len("Elegoo ") : -len(" @ECC2")]
        for n in _index()
        if n.startswith("Elegoo ") and n.endswith(" @ECC2")
    )
    return elegoo + sorted(
        k for k, v in catalog.profiles().items() if v["base"] in elegoo and k not in elegoo
    )


def _filament_path(short: str) -> Path:
    name = f"Elegoo {short} @ECC2"
    if name not in _index():
        raise SliceError(f"filament '{short}' inconnu. Disponibles: {', '.join(filaments())}")
    return Path(_index()[name]["_path"])


def filament_values(short: str) -> dict[str, Any]:
    """The flattened profile of a filament, the user's own limits applied on top."""
    own = catalog.profiles().get(short)
    base = own["base"] if own else short
    _filament_path(base)  # validates the name
    f = _flat(f"Elegoo {base} @ECC2")
    f.update(
        {
            k: v if isinstance(v, list) else [str(v)]
            for k, v in (own or {}).get("reglages", {}).items()
        }
    )
    return f


PALETTE = ["#E53935", "#1E88E5", "#43A047", "#FDD835"]


def _user_filament(
    short: str, colour: str, dest: Path, overrides: dict[str, Any] | None = None
) -> Path:
    """Flattened copy of an Elegoo filament with its own colour: the slicer only registers
    several filaments when each one is a self-contained file with a distinct colour."""
    f = filament_values(short)
    f.update(
        {
            "type": "filament",
            "from": "User",
            "name": f"cc2lab {short} {colour}",
            "filament_colour": [colour],
        }
    )
    f.update(overrides or {})
    f.pop("setting_id", None)
    p = dest / f"fil_{len(list(dest.glob('fil_*.json')))}.json"
    p.write_text(json.dumps(f))
    return p


def _official_names(gcode: bytes, names: list[str], process_name: str) -> bytes:
    """Put Elegoo's own profile names back in the G-code: our per-colour copies are named
    "cc2lab PLA #RRGGBB" (the slicer needs distinct files), but the CC2 refuses a print whose
    filament profile names it does not know."""
    own = (
        catalog.profiles()
    )  # the user's own profiles go out under the Elegoo filament they build on
    fil = ";".join(f'"Elegoo {own[n]["base"] if n in own else n} @ECC2"' for n in names).encode()
    gcode = re.sub(
        rb"^; filament_settings_id = .*$", b"; filament_settings_id = " + fil, gcode, flags=re.M
    )
    return re.sub(
        rb"^; print_settings_id = .*$",
        b"; print_settings_id = " + process_name.encode(),
        gcode,
        flags=re.M,
    )


_MESH = re.compile(rb"^BED_MESH_CALIBRATE\b[^\n]*$", re.M)


def without_bed_mesh(gcode: bytes) -> bytes:
    """Comment out Elegoo's start-up bed levelling (the profile runs it before every single print)."""
    return _MESH.sub(lambda m: b"; (niveau du plateau retire) " + m.group(0), gcode)


# What the CC2 really pushes at each colour change (Elegoo's firmware, ``Canvas::CMD_M6211``): a fixed
# e_flush_dist = 23 mm, then up to the requested length L, then e_flush_ex_dist = 6 mm. So a change
# asked for L < 23 mm still costs 23 mm; OrcaSlicer's own purge figure ignores that floor.
FLUSH_FLOOR_MM, FLUSH_EXTRA_MM = 23.0, 6.0
_M6211 = re.compile(rb"^M6211 [^\n]*", re.M)


def without_purge(gcode: bytes) -> bytes:
    """Colour changes with no flush at all: ``M6211`` (whose 23 + 6 mm push cannot be asked away) becomes the bare
    CANVAS switch. The first load (``A1``) and same-tool changes keep their original line.

    The nozzle still holds the old colour, so the first millimetres after each change are a blend.
    """

    def swap(m: re.Match[bytes]) -> bytes:
        line = m.group(0)
        t, length = re.search(rb"\bT(\d+)", line), re.search(rb"\bL([\d.]+)", line)
        if not t or b" A1" in line or not length or float(length.group(1)) <= 0:
            return line
        return b"CANVAS_SWITCH_FILAMENT T=" + t.group(1) + b" ; (purge retiree) " + line

    return _M6211.sub(swap, gcode)


# M6211 ends with the new filament pulled back 6/7 of its D length (2 mm by default): put just that back
REPRIME_MM = b"1.7"


def without_toolchange_reprime(gcode: bytes) -> bytes:
    """Drop OrcaSlicer's re-push after a CANVAS colour change.

    Around each change OrcaSlicer retracts ``retract_length_toolchange`` (10 mm in Elegoo's CC2 profile), lets
    ``M6211`` run, then pushes the same 10 mm back on the spot where printing resumes. But ``M6211`` unloads,
    reloads and flushes the nozzle itself, so that push lands as a ~24 mm³ blob: on the part without a tower, in the
    tower's corner with one (seen on the real CC2, 2026-11-13). The push becomes the 1.7 mm M6211 itself pulled
    back; the retract before the change is kept."""
    lines = gcode.split(b"\n")
    pending: bytes | None = (
        None  # the length retracted before the last M6211, waiting for its push back
    )
    retracted: bytes | None = None
    for i, line in enumerate(lines):
        m = re.match(rb"G1 E-([\d.]+)( F\d+)? *$", line)
        if m:
            retracted = m.group(1)
        elif line.startswith(b"M6211 ") and b" A1" not in line:
            # L0 = the same spool: M6211 returns at once without reloading, so the retract must be undone in full
            reloads = (n := re.search(rb"\bL([\d.]+)", line)) is not None and float(n.group(1)) > 0
            pending, retracted = (retracted if reloads else None), None
        elif pending is not None:
            m = re.match(rb"G1 E([\d.]+) F\d+ *$", line)
            if m and float(m.group(1)) == float(pending):
                lines[i] = (
                    b"G1 E"
                    + REPRIME_MM
                    + m.group(0)[len(b"G1 E") + len(m.group(1)) :]
                    + b" ; (au lieu de "
                    + line
                    + b" : re-poussee apres changement de couleur)"
                )
                pending = None
            elif re.match(
                rb"G1 .*[XY][-\d.].* E", line
            ):  # printing resumed without the push: nothing to drop
                pending = None
    return b"\n".join(lines)


def firmware_purge_m(gcode: bytes, n_fil: int) -> list[float]:
    """Metres of filament purged per filament, counted the way the CC2 firmware does it.

    A change to the tool that is already loaded (``L0``) does nothing and costs nothing."""
    out = [0.0] * n_fil
    for m in _M6211.finditer(gcode):
        line = m.group(0).decode("ascii", "ignore")
        t, length = re.search(r"\bT(\d+)", line), re.search(r"\bL([\d.]+)", line)
        if not t or not length or float(length.group(1)) <= 0 or int(t.group(1)) >= n_fil:
            continue
        out[int(t.group(1))] += (
            max(float(length.group(1)), FLUSH_FLOOR_MM) + FLUSH_EXTRA_MM
        ) / 1000
    return out


_FR = [
    (
        "floating regions",
        "Des zones de la pièce sont dans le vide (surplombs) : active les supports ou change l'orientation.",
    ),
    (
        "empty layer",
        "Une couche vide a été détectée : la pièce a peut-être une partie détachée ou trop fine.",
    ),
    ("too small", "Certains détails sont trop fins pour la buse et ne seront pas imprimés."),
]


def _fr(message: str) -> str:
    """OrcaSlicer warnings come in English: French for the common ones, original otherwise."""
    low = message.lower()
    return next((fr for key, fr in _FR if key in low), message)


@dataclass
class Result:
    gcode: list[Path] = field(default_factory=list)
    layers: int | None = None
    time: str | None = None
    filament_m: float | None = None
    per_filament_m: list[float] = field(default_factory=list)
    colour_changes: int = 0
    purge_m: list[float] = field(
        default_factory=list
    )  # firmware purge per filament (not in Orca's totals)
    temps: dict[str, Any] = field(
        default_factory=dict
    )  # nozzle per tool and bed, from the sliced profile
    warnings: list[str] = field(default_factory=list)
    controle: dict[str, Any] = field(default_factory=dict)  # what controle.py read in the G-code

    def as_dict(self) -> dict[str, Any]:
        return {
            "gcode": [p.name for p in self.gcode],
            "layers": self.layers,
            "time": self.time,
            "filament_m": self.filament_m,
            "per_filament_m": self.per_filament_m,
            "colour_changes": self.colour_changes,
            "purge_m": self.purge_m,
            "temps": self.temps,
            "total_m": round((self.filament_m or 0) + sum(self.purge_m), 2),
            "warnings": self.warnings,
            "controle": self.controle,
        }


def _header(gcode: Path) -> dict[str, str]:
    """Pull the summary lines OrcaSlicer writes into the G-code comments."""
    changes = 0
    purge: dict[int, float] = {}
    first_load = True
    want = re.compile(
        r"; (total layer number|estimated printing time \(normal mode\)|total filament used \[mm\]|filament used \[mm\]"
        r"|nozzle_temperature|first_layer_bed_temperature)\s*[:=]\s*(.+)"
    )
    out: dict[str, str] = {}
    with gcode.open("rb") as f:
        for raw in f:
            if raw.startswith(b"CANVAS_SWITCH_FILAMENT T="):  # a change made by without_purge
                changes += 1
            elif raw.startswith(b"M6211 ") and b" T" in raw:  # CC2 filament change macro
                changes += 1
                m = re.search(rb" T(\d+).* L([\d.]+)", raw)
                if m and not first_load:  # the start load is not a colour change purge
                    purge[int(m.group(1))] = purge.get(int(m.group(1)), 0.0) + float(m.group(2))
                first_load = False
            elif raw.startswith(b"; "):
                ms = want.match(raw.decode("utf-8", "ignore"))
                if ms:
                    out.setdefault(ms.group(1), ms.group(2).strip())
    out["colour changes"] = str(max(0, changes - 1))  # the first one loads the starting filament
    out["purge"] = json.dumps(purge)
    return out


def slice_model(
    model: Path,
    out_dir: Path,
    *,
    nozzle: str = DEFAULT_NOZZLE,
    quality: str = DEFAULT_QUALITY,
    filament: list[str] | None = None,
    infill: int | None = None,
    walls: int | None = None,
    supports: bool = False,
    colours: list[str] | None = None,
    overrides: dict[str, str] | None = None,
    filament_overrides: dict[str, Any] | None = None,
    cli_args: list[str] | None = None,
    no_purge: bool = False,
    timeout: float = 600.0,
) -> Result:
    if model.suffix.lower() not in MESH_INPUT:
        raise SliceError(f"{model.name}: format non tranchable (accepté: {sorted(MESH_INPUT)})")
    process_name = f"{quality} @Elegoo CC2 {nozzle} nozzle"
    if process_name not in _index():
        raise SliceError(
            f"qualité '{quality}' inconnue pour une buse de {nozzle} mm. Disponibles: {qualities(nozzle)}"
        )
    names = filament or [DEFAULT_FILAMENT]
    if len(names) > 4:
        raise SliceError("le CANVAS gère 4 filaments au maximum")
    if model.suffix.lower() == ".3mf":
        from .colorize import filament_count

        declared = filament_count(model)
        if declared and declared != len(names):
            raise SliceError(
                f"{model.name} prévoit {declared} filament(s) mais {len(names)} fourni(s): "
                f"répète --filament {declared} fois"
            )

    proc = _flat(process_name)
    proc.update({"type": "process", "name": f"cc2lab {quality}", "from": "User"})
    proc.pop("setting_id", None)
    if infill is not None:
        proc["sparse_infill_density"] = f"{infill}%"
    if walls is not None:
        proc["wall_loops"] = str(walls)
    if supports:
        proc["enable_support"] = "1"
    proc.setdefault(
        "curr_bed_type", "Textured PEI Plate"
    )  # the CC2 ships with a textured PEI plate (60 °C for PLA)
    proc.update(overrides or {})
    # ElegooSlicer ships the CC2 with ramming off: on, the CC2 stops with error 1243 "extrusion failed"
    proc["enable_filament_ramming"] = "0"

    out_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        cols = (colours or []) + PALETTE[len(colours or []) :]
        fil = [
            _user_filament(n, cols[i], Path(tmp), filament_overrides) for i, n in enumerate(names)
        ]
        pf = Path(tmp) / "process.json"
        pf.write_text(json.dumps(proc))
        work = Path(tmp) / "out"
        # --allow-newer-file: projects saved by newer Bambu Studio / OrcaSlicer (most MakerWorld files)
        # are otherwise refused with "Unsupported 3MF version" (-24)
        cmd = [
            str(binary()),
            "--slice",
            "0",
            "--allow-newer-file",
            *(cli_args or []),
            "--outputdir",
            str(work),
            "--load-settings",
            f"{machine_profile(nozzle)};{pf}",
            "--load-filaments",
            ";".join(str(p) for p in fil),
            str(model.resolve()),
        ]  # cwd is tmp
        try:
            with _SLICES:  # the waiting time does not count in the timeout
                run = subprocess.run(  # noqa: S603 — OrcaSlicer binary from the local config
                    cmd, capture_output=True, text=True, timeout=timeout, cwd=tmp
                )  # its log lands in tmp
        except subprocess.TimeoutExpired as err:
            raise SliceError(f"tranchage trop long (> {timeout:.0f}s)") from err
        report: dict[str, Any] = {}
        if (work / "result.json").exists():
            report = json.loads((work / "result.json").read_text())
        gcodes = sorted(work.glob("plate_*.gcode")) if work.exists() else []
        if run.returncode != 0 or report.get("return_code", 0) != 0 or not gcodes:
            # without supports, OrcaSlicer's command line fails (return -100, code 156) on parts that would hang
            # in the air instead of warning; its log only says so at --debug 3, so the caller retries with supports
            if (
                not supports
                and report.get("return_code", run.returncode) in (156, -100)
                and "return -100" in run.stdout + run.stderr
            ):
                raise SupportNeededError("une partie flotterait sans support")
            log = run.stdout + run.stderr
            if "return -101" in log or report.get("return_code", run.returncode) in (155, -101):
                raise PathConflictError(
                    "OrcaSlicer refuse ce plateau (-101) : deux trajets se gênent. Réduis la pièce ou écarte-la "
                    "du bord, ou change de type de supports."
                )
            if "nozzle temperatures are incompatible" in log:
                raise SliceError(
                    "matières incompatibles dans la même impression : leurs températures de buse ne se recouvrent "
                    "pas (la tête se boucherait). Garde une seule famille, par exemple tout en PLA."
                )
            detail = (
                (report.get("error_string") or "") + " " + (run.stdout + run.stderr).strip()[-400:]
            )
            raise SliceError(
                f"OrcaSlicer a échoué (code {report.get('return_code', run.returncode)}): {detail.strip()}"
            )

        tag = quality.split()[0] + (f"_{'-'.join(names)}" if filament else "")
        # plain ASCII file names for the printer: "Noël" -> "Noel"
        tag = re.sub(
            r"[^\w.-]+",
            "_",
            unicodedata.normalize("NFKD", tag).encode("ascii", "ignore").decode(),
            flags=re.A,
        )
        res = Result(
            warnings=[
                _fr(w["warning_message"])
                for p in report.get("sliced_plates", [])
                if (w := p).get("warning_message")
            ]
        )
        for i, g in enumerate(gcodes):
            dest = out_dir / f"{model.stem}_{tag}{'' if len(gcodes) == 1 else f'_p{i + 1}'}.gcode"
            data = _official_names(g.read_bytes(), names, process_name)
            if not config.level_each_print():
                data = without_bed_mesh(data)
            if no_purge:
                data = without_purge(data)
            data = without_toolchange_reprime(data)
            dest.write_bytes(data)
            res.gcode.append(dest)
            points = controle.verifier(data)
            if (
                not res.controle or controle.bilan(points) == "bad"
            ):  # several plates: the worst one is shown
                res.controle = controle.resume(points)
            if i == 0:
                fw_purge = firmware_purge_m(data, len(names))
        h = _header(res.gcode[0])
        res.layers = int(h["total layer number"]) if "total layer number" in h else None
        res.time = h.get("estimated printing time (normal mode)")
        res.colour_changes = int(h.get("colour changes", 0))
        purge = {int(k): v for k, v in json.loads(h.get("purge", "{}")).items()}
        n_fil = len(names)
        if h.get("nozzle_temperature") or h.get("first_layer_bed_temperature"):
            bed = re.match(r"[\d.]+", h.get("first_layer_bed_temperature") or "")
            res.temps = {
                "nozzle": [
                    int(float(x)) for x in re.findall(r"[\d.]+", h.get("nozzle_temperature", ""))
                ][:n_fil],
                "bed": int(float(bed.group())) if bed else None,
            }
        res.purge_m = [round(purge.get(i, 0.0) / 1000, 2) for i in range(n_fil)] if purge else []
        if any(
            fw_purge
        ):  # the firmware's own count: higher than OrcaSlicer's whenever changes ask for under 23 mm
            res.purge_m = [round(x, 2) for x in fw_purge]
        if res.colour_changes > 150:
            res.warnings.append(
                f"{res.colour_changes} changements de couleur (≈ 1 min chacun) : pour gagner du temps, "
                "passe en couches de 0,28 mm ou regroupe une couleur peu utilisée avec une autre."
            )
        fm = h.get("total filament used [mm]") or h.get("filament used [mm]")
        if fm:
            try:
                per = [float(x) / 1000 for x in re.findall(r"[\d.]+", fm)]
                res.per_filament_m = [round(x, 2) for x in per]
                res.filament_m = round(sum(per), 2)
            except ValueError:
                pass
        return res

"""Web app: pycentauri's printer dashboard (/ui/) + our workshop (/lab/)."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import re
import secrets
import shutil
import threading
import time
import uuid
from pathlib import Path
from typing import Any, cast
from urllib.parse import urlsplit

import httpx
from fastapi import APIRouter, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import (
    FileResponse,
    JSONResponse,
    RedirectResponse,
    Response,
    StreamingResponse,
)
from fastapi.staticfiles import StaticFiles
from pycentauri.server import create_app as create_printer_app
from pydantic import BaseModel

from . import (
    assistant,
    calibration,
    colorize,
    colors,
    comfy,
    config,
    connexion,
    firmware,
    gcode_preview,
    launch,
    library,
    mesh,
    parametric,
    printprep,
    sante,
    settings,
    slicer,
    spools,
    stock,
    threemf,
)

WEB = Path(__file__).parent / "web"
JOBS_FILE = config.MODELS_DIR / ".jobs.json"
ALLOWED = mesh.MODEL_EXT | {".gcode", ".zip"}


def _pal(values: list[str | None] | None) -> tuple[str | None, ...] | None:
    """Spool colours to repaint a model with (slot 1 first); anything that is not #RRGGBB is an empty slot."""
    if not values:
        return None
    pal = tuple(
        v.upper() if isinstance(v, str) and spools.HEX.fullmatch(v) else None for v in values[:4]
    )
    return pal if any(pal) else None


def _new_model_path(name: str) -> Path:
    """Where a new model goes: never overwrite one silently ("dragon (2).stl")."""
    config.MODELS_DIR.mkdir(exist_ok=True)
    dest, k = config.MODELS_DIR / name, 1
    while dest.exists():
        k += 1
        dest = config.MODELS_DIR / f"{Path(name).stem} ({k}){Path(name).suffix}"
    return dest


def _same_model(name: str, data: bytes) -> Path | None:
    """A file of the library with exactly these bytes and this kind (the same model imported again)."""
    suffix, digest = Path(name).suffix.lower(), None
    if not config.MODELS_DIR.is_dir():
        return None
    for p in config.MODELS_DIR.iterdir():
        if p.name.startswith(".") or p.suffix.lower() != suffix or not p.is_file():
            continue
        if p.stat().st_size != len(data):
            continue
        digest = digest or hashlib.sha256(data).digest()
        if hashlib.sha256(p.read_bytes()).digest() == digest:
            return p
    return None


def _base_args(body: Any) -> dict[str, Any]:
    """The slicing choices of a request, as prepare_and_slice takes them (comparisons and estimates)."""
    return {
        "mapping": body.mapping,
        "filaments": body.filaments,
        "quality": body.quality,
        "infill": body.infill,
        "supports": body.supports,
        "plate_only": body.plate_only,
        "height_mm": body.height_mm,
        "mode": body.mode,
        "slot_colours": body.slot_colours,
        "plate": body.plate,
        "advanced": body.advanced,
        "rotate": tuple(body.rotate),
        "copies": body.copies,
        "orient": body.orient,
        "usage": body.usage,
        "palette": _pal(body.palette),
        "moves": _moves(body),
        "scales": _scales(body),
        "shift": tuple(body.shift[:2]) if body.shift else None,
    }


def _scales(body: Any) -> dict[int, float] | None:
    out = {int(k): float(v) for k, v in body.scales.items() if v and float(v) != 1}
    if any(not 0.1 <= v <= 5 for v in out.values()):
        raise HTTPException(422, "taille d'une pièce : de 10 % à 500 %")
    return out or None


def _moves(body: Any) -> dict[int, tuple[float, float, float]] | None:
    return {int(k): (v + [0, 0, 0])[:3] for k, v in body.moves.items() if any(v)} or None


def _split_plates(dest: Path) -> dict[str, list[str]]:
    """A multi-plate project (Bambu Studio) becomes one model per plate: on one bed the plates overlap."""
    if dest.suffix.lower() != ".3mf":
        return {"plates": []}
    from . import threemf

    try:
        return {"plates": [p.name for p in threemf.split_plates(dest)]}
    except Exception:  # noqa: BLE001 — an odd file stays as uploaded
        return {"plates": []}


def _model_path(name: str) -> Path:
    p = config.MODELS_DIR / launch.library_name(
        name
    )  # a printer's ASCII name finds its library file
    if not p.is_file():
        raise HTTPException(404, f"modèle introuvable: {name}")
    return p


class RetouchIn(BaseModel):
    paint: dict[str, list[int]] = {}
    erase: list[int] = []
    clear: bool = False


class MarksIn(BaseModel):
    add: dict[str, list[int]] = {}
    erase: list[int] = []
    clear: bool = False


class FormeIn(BaseModel):
    forme: str = "cylindre"
    operation: str = "percer"
    taille: list[float] = [5, 5, 30]
    position: list[float] = [0, 0, 0]
    axe: str = "z"
    couleur: int = 1


class TextIn(BaseModel):
    texte: str
    police: str = "manuscrite"
    angle: float = 0.0
    taille: float | None = None  # capital height in mm, automatic when None


class AssistantIn(BaseModel):
    message: str
    history: list[dict[str, str]] = []
    conversation: str = ""  # browser-side chat id: keeps the CLI session warm between messages
    zone: dict[str, Any] | None = (
        None  # the spot the user picked in the 3D view: {point: [x, y, z] mm (file axes), rayon}
    )
    photo: str | None = None  # a photo the user joined (name in the library's .croquis folder)


class PartIn(BaseModel):
    name: str
    slot: int


class MulticolorIn(BaseModel):
    name: str = "multicolore"
    parts: list[PartIn]
    filaments: list[str]
    colours: list[str] | None = None  # the loaded spools' colours, slot 1 first
    quality: str = slicer.DEFAULT_QUALITY
    infill: int | None = None


class ComposeIn(BaseModel):
    names: list[str]  # library models to put side by side on one plate


class PieceIn(BaseModel):
    index: int  # object leaving the plate, as the viewer knows it
    moves: dict[str, list[float]] = {}  # viewer placements: object index -> x, y, z in mm
    scales: dict[str, float] = {}  # object index -> size factor


class LangIn(BaseModel):
    lang: str


class ModeIn(BaseModel):
    mode: str


class BackupAutoIn(BaseModel):
    activer: bool
    vers: str | None = None


class GrandFormatIn(BaseModel):
    hauteur: float
    interdites: list[dict[str, Any]] = []  # zones where no cut may pass (grandformat.parse_zones)
    biais: bool = True  # slanted cut planes too
    vision: bool = False  # let the vision model choose among the candidate cuts
    usage: str = "decoratif"
    supports: bool | str = False
    quality: str = slicer.DEFAULT_QUALITY
    infill: int | None = None


class PrepareIn(BaseModel):
    mapping: dict[int, int] = {}  # source colour index -> CANVAS slot (1..4)
    filaments: list[str] = ["PLA"]  # filament per slot
    quality: str = slicer.DEFAULT_QUALITY
    infill: int | None = None
    supports: bool | str = False
    plate_only: bool = False
    height_mm: float | None = None
    mode: str = printprep.DEFAULT_MODE
    split: bool = True
    by_colour: bool = False  # each colour printed on its own plate, the pieces glued afterwards
    slot_colours: dict[int, str] | None = None  # colours of the spools really loaded
    palette: list[str | None] | None = (
        None  # repaint the model with these spool colours (slot 1 first)
    )
    plate: str = settings.DEFAULT_PLATE
    advanced: dict[str, Any] = {}
    rotate: list[float] = [0, 0, 0]
    copies: int = 1
    orient: bool = False
    usage: str = "profil"
    pauses_mm: list[float] = []  # stop at these model heights (magnet, nut, colour swap)
    moves: dict[int, list[float]] = (
        {}
    )  # object index -> [dx, dy, dz] (pieces dragged apart in the viewer)
    scales: dict[int, float] = {}  # object index -> size factor (one piece resized on the plate)
    shift: list[float] | None = (
        None  # where the middle of the arrangement sits, from the plate centre
    )
    simplify_colours: bool | str = (
        "leger"  # non / leger (3 %) / fort (10 %): specks of a layer take its main colour
    )


class PrinterIn(BaseModel):
    host: str
    access_code: str
    serial: str | None = None


class FreshStatic(StaticFiles):
    """The workshop's pages, styles and scripts: browsers must check for a newer version every time
    (a cheap 304 when nothing changed). Without it a phone or tablet keeps showing the old interface
    after an update, since nothing tells it the files changed."""

    def file_response(self, *args: Any, **kwargs: Any) -> Response:
        resp = super().file_response(*args, **kwargs)
        resp.headers["Cache-Control"] = "no-cache"
        return resp


class LaunchIn(BaseModel):
    filename: str
    bedlevel_force: bool | None = None
    printer_check: bool | None = None
    print_layout: str | None = None
    delay_video: bool | None = None
    slot_map: list[dict[str, int]] | None = None
    remember: bool = False


async def canvas_of(app: FastAPI) -> dict[str, Any] | None:
    """The CANVAS payload now, or None when the printer does not answer."""
    try:
        return cast(
            "dict[str, Any]",
            (await asyncio.wait_for(app.state.manager.printer.canvas_status(), 15)).raw,
        )
    except (OSError, RuntimeError, TimeoutError, httpx.HTTPError):
        return None


async def plate_photo(app: FastAPI) -> bytes:
    """A camera photo with the chamber light on (switched on for it, then back as it was)."""
    from . import bedcheck, vision

    mgr = app.state.manager
    jpeg = await vision.grab(mgr)
    if not bedcheck.dark(jpeg) or not getattr(mgr, "enable_control", False):
        return jpeg
    await asyncio.wait_for(mgr.printer.set_light(True), 10)
    try:
        await asyncio.sleep(2.5)  # the camera adjusts to the light
        return await vision.grab(mgr)
    finally:
        with contextlib.suppress(Exception):
            await asyncio.wait_for(mgr.printer.set_light(False), 10)


async def demarrer(app: FastAPI, body: LaunchIn) -> dict[str, Any]:
    """Start a file already on the printer (the start dialog, and a scheduled start: programme.py)."""
    if not getattr(app.state.manager, "enable_control", False):
        raise HTTPException(403, "lecture seule : relance avec --control")
    from . import alerts

    w = getattr(app.state, "watcher", None)
    if w is not None and w.prev is not None and w.prev not in alerts.IDLE:
        raise HTTPException(
            409, "l'imprimante imprime déjà : ajoute ce fichier à la file d'attente"
        )
    opts = {k: v for k, v in body.model_dump().items() if k in launch.DEFAULTS and v is not None}
    try:
        if body.remember:
            launch.save_options(**opts)
        canvas = await canvas_of(app)
        unit = (canvas or {}).get("canvas_info", canvas or {}).get("canvas_list", [{}])
        loaded = {int(t["tray_id"]) for t in spools.loaded(canvas or {})}
        for m in body.slot_map or []:
            if canvas is not None and int(m["tray_id"]) not in loaded:
                raise ValueError(f"la bobine {m['tray_id']} n'est pas chargée dans le CANVAS")
        payload = launch.params(
            launch.printer_name(body.filename),
            opts,
            body.slot_map,
            canvas_id=int(unit[0].get("canvas_id", 0)) if unit else 0,
        )
    except (ValueError, KeyError, TypeError) as err:
        raise HTTPException(422, str(err)) from err
    from pycentauri.client import PrinterError, RequestTimeoutError

    try:
        await app.state.manager.printer._cc2_request(1020, payload, timeout=30)
    except RequestTimeoutError as err:
        raise HTTPException(
            504, "l'imprimante n'a pas confirmé le lancement : regarde son écran"
        ) from err
    except PrinterError as err:  # a refusal carries the printer's error code
        code = re.search(r"error_code=(\d+)", str(err))
        raise HTTPException(
            409,
            f"l'imprimante refuse le lancement (code {code.group(1) if code else '?'}) : impression "
            "déjà en cours, fichier absent ou bobine choisie vide",
        ) from err
    pos = {int(t["tray_id"]): int(t.get("pos", t["tray_id"])) for t in spools.loaded(canvas or {})}
    stock.record_route(
        Path(body.filename).name,
        {int(m["t"]): pos.get(int(m["tray_id"]), int(m["tray_id"])) for m in body.slot_map or []},
    )
    return {"ok": True, "sent": payload}


class ProgrammeIn(BaseModel):
    at: float
    launch: LaunchIn
    silencieux: bool = False  # silent speed (50 %) once it really prints
    lumiere_eteinte: bool = False  # light off, and the watcher leaves it off for this print


class RenameIn(BaseModel):
    name: str


class NamesIn(BaseModel):
    names: list[str]


class LaunchOptionsIn(BaseModel):
    bedlevel_force: bool | None = None
    printer_check: bool | None = None
    print_layout: str | None = None
    delay_video: bool | None = None


class TrayIn(BaseModel):
    restant_g: float | None = None
    poids_g: float | None = None
    prix_kg: float | None = None
    nouvelle: bool = False


class ReviewIn(BaseModel):
    issues: list[str] = []
    note: str = ""
    notes: dict[str, int] = {}  # question -> mark 0..5 (aftercare.QUESTIONS)


class ShortIn(BaseModel):
    textes: dict[str, str] = (
        {}
    )  # titre, accroche, demande, fin, voix (short.TEXTS): empty keeps the default
    voix: str | None = (
        None  # the Voxtral voice of the voice-over (slug), None: the one kept or [short] voix
    )
    sous_titres: bool = True


class QueueIn(BaseModel):
    name: str


class QueueMoveIn(BaseModel):
    index: int
    to: int


class LinkIn(BaseModel):
    url: str


class PhoneAlertIn(BaseModel):
    action: str  # "on" (new private topic), "off", "test"


class SurvIn(BaseModel):
    ia: bool | None = None
    pause_auto: bool | None = None
    sensibilite: float | None = None
    timelapse: bool | None = None


class TestIn(BaseModel):
    filaments: list[str] = []


PREVIEW_BYTES = 200 * 2**20  # previews kept in memory: an AI model weighs up to 40 MB


def lab_router(cfg: config.Config) -> APIRouter:
    r = APIRouter(prefix="/lab/api", tags=["lab"])
    jobs: dict[str, dict[str, Any]] = {}

    @r.get("/models")
    async def models() -> list[dict[str, Any]]:
        """The library: models, G-codes with their facts (source, time, grams, colours), technical files."""
        return await asyncio.to_thread(library.listing)

    @r.get("/models/{name}/thumb.png")
    async def model_thumb(name: str) -> Response:
        _model_path(name)
        try:
            png = await asyncio.to_thread(library.thumbnail, name)
        # a mesh that cannot be read still lists, just without a picture
        except Exception:  # noqa: BLE001
            png = None
        if not png:
            raise HTTPException(404, "pas de vignette")
        return Response(png, media_type="image/png", headers={"Cache-Control": "max-age=86400"})

    @r.post("/models/{name}/rename")
    def model_rename(name: str, body: RenameIn) -> dict[str, str]:
        _model_path(name)
        try:
            return {"name": library.rename(name, body.name)}
        except ValueError as err:
            raise HTTPException(422, str(err)) from err

    @r.post("/library/delete")
    def library_delete(body: NamesIn) -> dict[str, Any]:
        return {"deleted": library.delete(body.names)}

    @r.get("/library/cleanup")
    def library_cleanup() -> list[dict[str, Any]]:
        return library.cleanup()

    @r.get("/models/{name}")
    def model_file(name: str) -> FileResponse:
        return FileResponse(_model_path(name))

    @r.post("/models")
    async def upload_model(file: UploadFile = File(...)) -> dict[str, Any]:
        name = Path(file.filename or "model.stl").name
        if Path(name).suffix.lower() not in ALLOWED:
            raise HTTPException(400, f"format non supporté (accepté: {', '.join(sorted(ALLOWED))})")
        data = await file.read()
        if (
            name.lower().endswith(".zip")
            or data[:4] == b"PK\x03\x04"
            and not name.lower().endswith(".3mf")
        ):
            from . import importlink

            got = importlink._from_zip(data)  # a zip of models unpacks, same as from a link
            names, existing = [], []
            for n, d in got:
                if same := _same_model(n, d):  # already in the library: no second copy
                    names.append(same.name)
                    existing.append(same.name)
                    continue
                dest = _new_model_path(n)
                config.write_atomic(dest, d, mode=0o644)
                names.append(dest.name)
                names += _split_plates(dest)["plates"]
            if not names:
                raise HTTPException(400, "l'archive ne contient aucun modèle")
            if len(names) == 1:
                return {"name": names[0], "names": names, "plates": [], "existing": existing}
            return {"name": names[0], "names": names, "existing": existing}
        if same := _same_model(
            name, data
        ):  # the same file imported again: open the one already there
            return {"name": same.name, "names": [same.name], "plates": [], "existing": [same.name]}
        dest = _new_model_path(name)
        with dest.open("wb") as out:
            out.write(data)
        if (
            dest.suffix.lower() in mesh.CAD_EXT
        ):  # a STEP becomes a plain GLB (trimesh cannot read CAD)
            try:
                converted = await asyncio.to_thread(mesh.step_to_glb, dest)
            except ValueError as err:
                dest.unlink(missing_ok=True)
                raise HTTPException(422, str(err)) from None
            dest.unlink(missing_ok=True)
            dest = converted
        return {"name": dest.name, "names": [dest.name], **_split_plates(dest)}

    # --- print queue: G-codes to print one after the other; the next one starts by hand (the bed must be cleared)
    def _queue() -> list[str]:
        q = config.read_json(config.MODELS_DIR / ".queue.json", [])
        return [
            n for n in q if isinstance(n, str) and (config.MODELS_DIR / n).exists()
        ]  # deleted files drop out

    def _queue_save(q: list[str]) -> list[str]:
        config.write_atomic(config.MODELS_DIR / ".queue.json", json.dumps(q, ensure_ascii=False))
        return q

    @r.get("/queue")
    def queue_get() -> list[str]:
        return _queue()

    @r.get("/queue/estimations")
    def queue_estimations() -> list[int | None]:
        """OrcaSlicer's estimate of each queued file, in seconds (None: unreadable), in queue order."""
        from . import durees

        return [durees.estimation(n) for n in _queue()]

    @r.get("/durees")
    def durees_reelles() -> dict[str, Any]:
        """How far real print times strayed from the estimates: factors {bas, mediane, haut}, n prints."""
        from . import durees

        return {**durees.fourchette(), "silencieux": durees.fourchette(mode=durees.SILENCIEUX)}

    @r.post("/queue")
    def queue_add(body: QueueIn) -> list[str]:
        p = _model_path(body.name)
        if p.suffix.lower() != ".gcode":
            raise HTTPException(422, "seul un fichier tranché (G-code) peut aller dans la file")
        return _queue_save(_queue() + [p.name])

    @r.post("/queue/move")
    def queue_move(body: QueueMoveIn) -> list[str]:
        q = _queue()
        if not (0 <= body.index < len(q) and 0 <= body.to < len(q)):
            raise HTTPException(422, "position hors de la file")
        q.insert(body.to, q.pop(body.index))
        return _queue_save(q)

    @r.delete("/queue/{index}")
    def queue_remove(index: int) -> list[str]:
        q = _queue()
        if not 0 <= index < len(q):
            raise HTTPException(404, "position hors de la file")
        q.pop(index)
        return _queue_save(q)

    @r.post("/models/from-url")
    async def import_from_url(body: LinkIn) -> dict[str, list[str]]:
        from . import importlink

        try:
            got = await importlink.fetch(body.url)
        except importlink.LinkError as e:
            raise HTTPException(422, str(e)) from None
        except (OSError, httpx.HTTPError) as e:  # network trouble: say it plainly
            raise HTTPException(502, f"Téléchargement impossible : {type(e).__name__}") from None
        names, existing = [], []
        for name, data in got:
            if same := _same_model(name, data):  # already in the library: no second copy
                names.append(same.name)
                existing.append(same.name)
                continue
            dest = _new_model_path(name)
            config.write_atomic(dest, data, mode=0o644)
            if (
                dest.suffix.lower() in mesh.CAD_EXT
            ):  # a STEP is read by none of trimesh's loaders: GLB at once
                try:
                    converted = await asyncio.to_thread(mesh.step_to_glb, dest)
                except ValueError as err:
                    dest.unlink(missing_ok=True)
                    raise HTTPException(422, str(err)) from None
                dest.unlink(missing_ok=True)
                dest = converted
            names.append(dest.name)
            names += _split_plates(dest)["plates"]
        return {"names": names, "existing": existing}

    @r.delete("/models/{name}")
    def delete_model(name: str) -> dict[str, bool]:
        library.delete([_model_path(name).name])
        return {"ok": True}

    @r.get("/models/{name}/workflow")
    def workflow(name: str) -> dict[str, Any]:
        """R2.5 guided workflow: the model must exist; report a G-code already sliced for it (step done)."""
        p = _model_path(name)
        if p.suffix.lower() == ".gcode":
            raise HTTPException(400, "déjà tranché : ouvre le G-code")
        gcode = next((q.name for q in sorted(config.MODELS_DIR.glob(f"{p.stem}*.gcode"))), None)
        return {"model": p.name, "gcode": gcode}

    @r.get("/models/{name}/info")
    def model_info(name: str) -> dict[str, Any]:
        p = _model_path(name)
        if p.suffix.lower() == ".gcode":
            return {"file": p.name, "note": "G-code déjà tranché"}
        try:
            return {
                **mesh.info(p),
                "usage": printprep.suggest_usage(p),
                "retour": library.load_index().get(p.name, {}).get("retour"),
            }
        except Exception as err:  # noqa: BLE001
            raise HTTPException(422, str(err)) from err

    @r.get("/slicer")
    def slicer_profiles() -> dict[str, Any]:
        try:
            return {
                "available": True,
                "nozzles": slicer.nozzles(),
                "qualities": slicer.qualities(),
                "filaments": slicer.filaments(),
                "default_quality": slicer.DEFAULT_QUALITY,
                "advanced": settings.spec(),
                # one piece at a time: the CC2's limits, shown before slicing rather than as a refusal
                "by_object": dict(zip(("gap_mm", "height_mm"), slicer.clearances(), strict=True)),
                "usages": [
                    {"value": k, "label": u["label"], "hint": u["hint"], "quality": u["quality"]}
                    for k, u in printprep.USAGES.items()
                ],
            }
        except slicer.SliceError as err:
            return {"available": False, "error": str(err)}

    @r.get("/models/{name}/colors")
    def model_colors(name: str) -> dict[str, Any]:
        try:
            return colors.analyze(_model_path(name))
        except Exception as err:  # noqa: BLE001
            raise HTTPException(422, f"analyse des couleurs impossible: {err}") from err

    @r.get("/models/{name}/marks")
    def marks_get(name: str) -> dict[str, list[int]]:
        """Supports and seam painted by hand: kind -> faces (same numbering as preview.glb)."""
        return colors.load_marks(_model_path(name))

    @r.post("/models/{name}/marks")
    async def marks_set(name: str, body: MarksIn) -> dict[str, int]:
        """Paint where supports must go or never go, and where the seam goes; kept beside the model."""
        path = _model_path(name)
        if path.suffix.lower() == ".gcode":
            raise HTTPException(400, "déjà tranché")
        try:
            return await asyncio.to_thread(
                colors.save_marks, path, body.add, body.erase, body.clear
            )
        except (ValueError, OSError) as err:
            raise HTTPException(422, str(err)) from err

    @r.post("/models/{name}/retouch")
    async def retouch(name: str, body: RetouchIn) -> dict[str, int]:
        """Repaint faces with one of the model's colours, kept beside it (the model file is never changed)."""
        path = _model_path(name)
        if path.suffix.lower() == ".gcode":
            raise HTTPException(400, "déjà tranché : choisis un modèle")
        try:
            return {
                "retouched": await asyncio.to_thread(
                    colors.save_retouch, path, body.paint, body.erase, body.clear
                )
            }
        except (ValueError, OSError) as err:
            raise HTTPException(422, str(err)) from err

    preview_cache: dict[tuple, bytes] = {}
    sante.a_vider(preview_cache.clear)

    @r.get("/models/{name}/pieces")
    async def model_pieces(name: str) -> list[dict[str, Any]]:
        """The objects of a model and the face range of each in preview.glb (to move them one by one)."""
        try:
            return await asyncio.to_thread(colors.piece_ranges, _model_path(name))
        except Exception as err:  # noqa: BLE001
            raise HTTPException(422, f"lecture impossible: {err}") from err

    @r.post("/composer")
    async def compose_plate(body: ComposeIn) -> dict[str, Any]:
        """Several library models side by side in a new model, one piece each (moved and resized in the viewer)."""
        from . import compose

        paths = [_model_path(n) for n in body.names]
        if any(p.suffix.lower() == ".gcode" for p in paths):
            raise HTTPException(422, "un G-code est déjà tranché : choisis des modèles")
        try:
            return await asyncio.to_thread(compose.combine, paths)
        except ValueError as err:
            raise HTTPException(422, str(err)) from err

    @r.post("/models/{name}/retirer")
    async def remove_piece(name: str, body: PieceIn) -> dict[str, Any]:
        """One piece leaves the plate: a new model holds the others, keeping their places and sizes."""
        from . import compose

        path = _model_path(name)
        if path.suffix.lower() == ".gcode":
            raise HTTPException(422, "déjà tranché : choisis un modèle")
        moves = {
            int(k): (float(v[0]), float(v[1]), float(v[2])) for k, v in (body.moves or {}).items()
        }
        scales = {int(k): float(v) for k, v in (body.scales or {}).items()}
        try:
            return await asyncio.to_thread(
                compose.remove, path, body.index, moves=moves, scales=scales
            )
        except ValueError as err:
            raise HTTPException(422, str(err)) from err

    @r.get("/models/{name}/preview.glb")
    async def model_preview(
        name: str, request: Request, map: str | None = None, pal: str | None = None
    ) -> Response:
        """Any library model as a GLB coloured by CANVAS slot (``map`` = "colour:slot,...",
        ``pal`` = spool colours "#RRGGBB,,#RRGGBB" to repaint it with)."""
        src = _model_path(name)
        mapping = (
            {int(a): int(b) for a, b in (x.split(":") for x in map.split(",") if x)}
            if map
            else None
        )
        palette = _pal(pal.split(",") if pal else None)
        key = (src.name, src.stat().st_mtime, map or "", palette, threemf.READER_VERSION)
        # an AI model's preview weighs several MB: the browser keeps it and only asks whether it changed
        etag = '"' + hashlib.sha256(repr(key).encode()).hexdigest()[:20] + '"'
        cache = {"ETag": etag, "Cache-Control": "private, no-cache"}
        if request.headers.get("if-none-match") == etag:
            return Response(status_code=304, headers=cache)
        glb = preview_cache.get(
            key
        )  # read once: a clean-up (sante) may empty the cache at any time
        if glb is None:
            try:
                glb = await asyncio.to_thread(colors.preview_glb_bytes, src, mapping, palette)
            except Exception as err:  # noqa: BLE001
                raise HTTPException(422, f"aperçu impossible: {err}") from err
            while (
                preview_cache
                and sum(len(x) for x in preview_cache.values()) + len(glb) > PREVIEW_BYTES
            ):
                preview_cache.pop(next(iter(preview_cache)), None)
            preview_cache[key] = glb
        return Response(glb, media_type="model/gltf-binary", headers=cache)

    # --- first-day setup ------------------------------------------------------------
    @r.get("/setup")
    def setup_state() -> dict[str, Any]:
        cur = config.load().printer
        return {
            "printer": {"host": cur.host, "code_set": bool(cur.access_code), "serial": cur.serial},
            "pc_ip": connexion.resolve_hint(),
            "dowel_play": config.dowel_play(),
            "plays": calibration.DOWEL_PLAYS,
            "tests": [
                {
                    "key": t.key,
                    "title": t.title,
                    "purpose": t.purpose,
                    "look_for": t.look_for,
                    "colours": t.colours,
                    "file": t.file,
                }
                for t in calibration.TESTS
            ],
        }

    @r.post("/setup/check")
    async def setup_check(body: PrinterIn) -> dict[str, Any]:
        return await connexion.check(body.host, body.access_code)

    @r.post("/setup/printer")
    def setup_save_printer(body: PrinterIn) -> dict[str, bool]:
        values = {"host": body.host.strip(), "access_code": body.access_code.strip()}
        if body.serial:
            values["serial"] = body.serial
        config.save("printer", **values)
        return {"ok": True}

    @r.post("/setup/dowel")
    def setup_dowel(play: float = Form(...)) -> dict[str, float]:
        if not 0.0 <= play <= 0.6:
            raise HTTPException(400, "jeu entre 0 et 0,6 mm")
        config.save("assemblage", jeu_mm=round(play, 3))
        return {"dowel_play": config.dowel_play()}

    @r.post("/setup/tests/{key}")
    async def setup_test(key: str, body: TestIn) -> dict[str, Any]:
        test = calibration.BY_KEY.get(key)
        if test is None:
            raise HTTPException(404, f"test inconnu: {key}")

        def work() -> dict[str, Any]:
            src = calibration.ensure(test)
            res = printprep.prepare_and_slice(
                src, filaments=body.filaments or ["PLA"] * test.colours, **test.slice_opts
            )
            if test.bands:
                res["bands"] = calibration.tune(
                    config.MODELS_DIR / Path(res["gcode"][0]).name, test
                )
            return res

        try:
            return await asyncio.to_thread(work)
        except (ValueError, slicer.SliceError) as err:
            raise HTTPException(422, str(err)) from err

    @r.get("/parametric")
    def parametric_catalogue() -> list[dict[str, Any]]:
        return parametric.catalogue()

    @r.post("/models/{name}/texte")
    async def add_text(name: str, body: TextIn) -> dict[str, Any]:
        """A name added to a flat model (second colour, tied to its strokes), as a new 3MF."""
        from . import addtext

        src = _model_path(name)
        try:
            return await asyncio.to_thread(
                addtext.add,
                src,
                body.texte,
                font=body.police,
                angle=body.angle,
                size_mm=body.taille,
            )
        except (ValueError, OSError) as err:
            raise HTTPException(422, str(err)) from err

    @r.post("/models/{name}/forme")
    async def add_shape(name: str, body: FormeIn) -> dict[str, Any]:
        """Drill a shape through the model, add it, or keep only what both share: a new file, the original kept."""
        from . import forme

        src = _model_path(name)
        if src.suffix.lower() == ".gcode":
            raise HTTPException(400, "déjà tranché")
        if len(body.taille) != 3 or len(body.position) != 3:
            raise HTTPException(422, "taille et position : trois nombres (mm)")
        try:
            return await asyncio.to_thread(
                forme.apply,
                src,
                shape=body.forme,
                op=body.operation,
                size=(float(body.taille[0]), float(body.taille[1]), float(body.taille[2])),
                at=(float(body.position[0]), float(body.position[1]), float(body.position[2])),
                axis=body.axe,
                colour=body.couleur,
            )
        except (ValueError, OSError) as err:
            raise HTTPException(422, str(err)) from err

    @r.post("/parametric/{key}/preview")
    async def parametric_preview(key: str, values: dict[str, Any]) -> Response:
        """Live preview while the sizes are being set: a coloured GLB, nothing saved."""
        try:
            glb, size = await asyncio.to_thread(parametric.preview, key, values)
        except ValueError as err:
            raise HTTPException(422, str(err)) from err
        return Response(
            glb, media_type="model/gltf-binary", headers={"X-Size": ",".join(map(str, size))}
        )

    @r.post("/parametric/{key}")
    async def parametric_create(
        key: str, values: dict[str, Any], base: str | None = None
    ) -> dict[str, Any]:
        from . import recettes

        try:
            return await asyncio.to_thread(recettes.create, key, values, base)
        except ValueError as err:
            raise HTTPException(422, str(err)) from err

    @r.get("/models/{name}/recette")
    def model_recipe(name: str) -> dict[str, Any]:
        """The settings a made-to-measure part was made with, to change them ({} for any other model)."""
        from . import recettes

        _model_path(name)
        return recettes.of(name) or {}

    @r.get("/models/{name}/match-spools")
    async def match_spools(name: str, request: Request) -> dict[str, Any]:
        """Pair the model's colours with the spools loaded in the CANVAS right now."""
        src = _model_path(name)
        try:
            canvas = await request.app.state.manager.printer.canvas_status()
        except Exception as err:  # noqa: BLE001
            raise HTTPException(
                503, f"CANVAS illisible (imprimante injoignable ?) : {str(err)[:120]}"
            ) from err
        trays = spools.loaded(canvas.raw)
        try:
            a = await asyncio.to_thread(colors.analyze, src)
            if (
                len(a["colours"]) == 1
            ):  # one colour: any loaded spool can print it, no need to slice another tool
                active = canvas.raw.get("canvas_info", canvas.raw).get("active_tray_id")
                res = spools.single(
                    a["colours"][0], trays, coloured=a["source"] != "sans couleur", active=active
                )
            else:
                res = spools.match(a["colours"], trays)
                # repaint the model with the spools themselves: every face takes the closest spool colour
                palette = tuple(
                    next((t["color"] for t in trays if t["pos"] == k), None) for k in range(4)
                )
                lost = spools.merged(a["colours"], trays)
                if (
                    lost
                ):  # repainting would fuse two distinct colours on one spool: keep the model's own
                    res["warnings"] = spools.merged_warnings(lost) + res["warnings"]
                p = (
                    {"palette": None}
                    if lost
                    else await asyncio.to_thread(colors.analyze, src, palette)
                )
                if p["palette"]:
                    far = spools.far_colours(a["colours"], trays)
                    res = spools.match(
                        p["colours"], trays
                    )  # spool colours: each one lands on its own spool
                    res.update(
                        colours=p["colours"], palette=list(palette), warnings=far + res["warnings"]
                    )
        except ValueError as err:
            raise HTTPException(422, str(err)) from err
        res["to_load"] = (
            spools.to_load(a["colours"], trays) if a["source"] != "sans couleur" else []
        )
        cols = res.get("colours") or a["colours"]
        vol = (await asyncio.to_thread(mesh.info, src)).get("volume_cm3")
        res["needs"] = spools.needs(
            vol,
            cols,
            usage=request.query_params.get("usage") or "decoratif",
            mapping=res.get("mapping"),
            filaments=res.get("filaments"),
        )
        res["trays"] = [
            {
                "slot": t["pos"] + 1,
                "hex": t["color"],
                "name": t.get("filament_name") or t.get("type"),
                "type": t.get("type"),
                "filament": spools.filament_for(t),
            }
            for t in trays
        ]
        return res

    @r.get("/models/{name}/paths")
    async def gcode_paths(name: str, leger: int = 0) -> dict[str, Any]:
        """Printed paths of a G-code (layer by layer, supports flagged) for the slicing preview. ``leger``: a whole-print
        overview (the review), with at most about this many segments."""
        src = _model_path(name)
        if src.suffix.lower() != ".gcode":
            raise HTTPException(400, "seulement pour un G-code")
        return await asyncio.to_thread(gcode_preview.cached, src, max(0, leger))

    @r.post("/langue")
    def set_language(body: LangIn) -> dict[str, str]:
        """The interface language, so what leaves the page (phone notifications) follows it."""
        if body.lang not in ("fr", "en"):
            raise HTTPException(422, "fr ou en")
        config.save("interface", langue=body.lang)
        return {"langue": body.lang}

    @r.get("/mode")
    def get_mode() -> dict[str, str]:
        """Display mode: 'debutant' hides the advanced options, 'avance' shows everything."""
        return {"mode": config.ui_mode()}

    @r.post("/mode")
    def set_mode(body: ModeIn) -> dict[str, str]:
        if body.mode not in ("debutant", "avance"):
            raise HTTPException(422, "debutant ou avance")
        config.save("interface", mode=body.mode)
        return {"mode": body.mode}

    @r.get("/couleurs")
    async def colour_plan(request: Request) -> dict[str, Any]:
        """The print in progress: the spool engaged now and the next colour changes, with their spools."""
        from . import suivi_couleurs

        mgr = request.app.state.manager
        st = await asyncio.wait_for(mgr.printer.status(), 10)
        name = launch.library_name(st.filename or "")
        src = config.MODELS_DIR / name
        if not name or not src.exists():
            raise HTTPException(404, "impression lancée hors de l'atelier : pas de G-code à lire")
        route = {
            int(k): int(v)
            for k, v in (stock.load()["prints"].get(name, {}).get("route") or {}).items()
        }
        trays, active = {}, None
        with contextlib.suppress(
            Exception
        ):  # CANVAS unread: the G-code alone says where the print is
            raw = (await asyncio.wait_for(mgr.printer.canvas_status(), 10)).raw
            trays = {t["pos"]: t for t in spools.loaded(raw)}
            tray = raw.get("canvas_info", raw).get("active_tray_id")
            active = next(
                (tool for tool, pos in route.items() if pos == tray), tray if not route else None
            )
        layer = st.print_info.current_layer if st.print_info else 1
        res = await asyncio.to_thread(suivi_couleurs.plan, src, layer or 1, active)

        def spool(tool: int) -> dict[str, Any]:
            pos = route.get(tool, tool)
            t = trays.get(pos) or {}
            hexa = t.get("color") or (
                res["colours"][tool] if tool < len(res["colours"]) else "#d7dbe2"
            )
            return {
                "tool": tool,
                "bobine": pos + 1,
                "hex": hexa,
                "nom": t.get("name") or t.get("filament_name") or f"bobine {pos + 1}",
            }

        kind = lambda t: res["types"][t] if t < len(res["types"]) else "PLA"  # noqa: E731
        return {
            "couche": layer,
            "maintenant": spool(res["tool"]),
            "restants": res["left"],
            "total": res["total"],
            "suivants": [
                {**spool(n["tool"]), "couche": n["layer"], "min": n["min"]} for n in res["next"]
            ],
            "purge": [
                {
                    **spool(p["tool"]),
                    "reste": p["left"],
                    "total": p["count"],
                    "reste_g": round(stock.grams(p["left_m"], kind(p["tool"])), 1),
                }
                for p in res["purge"]
            ],
        }

    @r.get("/models/{name}/coupe")
    async def gcode_section(name: str, couche: int = 1, face: bool = True) -> dict[str, Any]:
        """For the tablet: the print seen from the front and the layer ``couche`` seen from above, in 2D."""
        from . import coupe

        src = _model_path(name)
        if src.suffix.lower() != ".gcode":
            raise HTTPException(400, "seulement pour un G-code")
        return await asyncio.to_thread(coupe.coupe, src, couche, face)

    cut_cache: dict[tuple, tuple[dict[str, Any], bytes]] = {}
    sante.a_vider(cut_cache.clear)

    def _cut(
        name: str, height: float | None, map: str | None, pal: str | None = None
    ) -> tuple[dict[str, Any], bytes]:
        src = _model_path(name)
        palette = _pal(pal.split(",") if pal else None)
        key = (src.name, src.stat().st_mtime, height, map or "", config.dowel_play(), palette)
        got = cut_cache.get(key)
        if got is None:
            mapping = (
                {int(a): int(b) for a, b in (x.split(":") for x in map.split(",") if x)}
                if map
                else None
            )
            summary, view = printprep.cut_preview(
                src, mapping=mapping, height_mm=height, palette=palette
            )
            cut_cache.clear() if len(cut_cache) > 8 else None
            got = cut_cache[key] = (summary, cast("bytes", view.export(file_type="glb")))
        return got

    @r.get("/models/{name}/cut-plan")
    async def cut_plan(
        name: str, height: float | None = None, map: str | None = None, pal: str | None = None
    ) -> dict[str, Any]:
        try:
            return (await asyncio.to_thread(_cut, name, height, map, pal))[0]
        except ValueError as err:
            raise HTTPException(422, str(err)) from err

    def _zones_arg(interdites: str | None) -> list[dict[str, Any]]:
        try:
            z = json.loads(interdites) if interdites else []
        except ValueError as err:
            raise HTTPException(422, "interdites : JSON illisible") from err
        if not isinstance(z, list):
            raise HTTPException(422, "interdites : une liste de zones")
        return z

    @r.get("/models/{name}/grand-format")
    async def grand_format_plan(
        name: str,
        hauteur: float,
        interdites: str | None = None,
        biais: bool = True,
        vision: bool = False,
    ) -> dict[str, Any]:
        """Large format, step 1: pieces, cut planes, positions and alerts for this final height."""
        from . import grandformat

        try:
            return await asyncio.to_thread(
                grandformat.plan, _model_path(name), hauteur, _zones_arg(interdites), biais, vision
            )
        except ValueError as err:
            raise HTTPException(422, str(err)) from err

    @r.get("/models/{name}/grand-format.glb")
    async def grand_format_glb(
        name: str,
        hauteur: float,
        interdites: str | None = None,
        biais: bool = True,
        vision: bool = False,
    ) -> Response:
        """The same plan as a 3D view: one colour per piece, a translucent quad on each cut plane."""
        from . import grandformat

        try:
            _, glb = await asyncio.to_thread(
                grandformat.preview,
                _model_path(name),
                hauteur,
                _zones_arg(interdites),
                biais,
                vision,
            )
        except ValueError as err:
            raise HTTPException(422, str(err)) from err
        return Response(glb, media_type="model/gltf-binary")

    @r.post("/models/{name}/grand-format/trancher")
    async def grand_format_slice(name: str, body: GrandFormatIn) -> dict[str, Any]:
        """Large format, step 2 (after the plan was seen): slice every piece, return the balance."""
        from . import grandformat

        try:
            return await asyncio.to_thread(
                grandformat.executer,
                _model_path(name),
                body.hauteur,
                body.interdites,
                body.biais,
                body.vision,
                usage=body.usage,
                supports=body.supports,
                quality=body.quality,
                infill=body.infill,
            )
        except (ValueError, slicer.SliceError) as err:
            raise HTTPException(422, str(err)) from err

    orient_cache: dict[tuple, list[dict[str, Any]]] = {}

    @r.get("/models/{name}/orientations")
    async def orientations(
        name: str, height: float | None = None, rz: int = 0
    ) -> list[dict[str, Any]]:
        """Six ways to lay the part on the plate, each with a thumbnail; the best one marked."""
        from . import orient

        path = _model_path(name)
        if path.suffix.lower() == ".gcode":
            raise HTTPException(400, "déjà tranché")
        st = path.stat()
        key = (
            name,
            st.st_mtime_ns,
            st.st_size,
            height,
            rz % 360,
        )  # ~2 s on an AI model: computed once
        if key not in orient_cache:
            try:
                orient_cache[key] = await asyncio.to_thread(
                    orient.orientations, path, height, rz % 360
                )
            except (ValueError, OSError) as err:
                raise HTTPException(422, f"positions impossibles à calculer : {err}") from err
            while len(orient_cache) > 32:
                orient_cache.pop(next(iter(orient_cache)))
        return orient_cache[key]

    advice_cache: dict[tuple, dict[str, Any]] = {}

    @r.get("/models/{name}/advice")
    async def advice(
        name: str,
        height: float | None = None,
        rx: float = 0,
        ry: float = 0,
        rz: float = 0,
        supports: bool = False,
        brim: bool = False,
        split: bool = False,
    ) -> dict[str, Any]:
        """Print advisor: what could go wrong at this size/orientation, with one-click fixes."""
        from . import advisor

        path = _model_path(name)
        st = path.stat()
        key = (name, st.st_mtime_ns, st.st_size, height, rx, ry, rz, supports, brim, split)
        if key not in advice_cache:
            try:
                advice_cache[key] = await asyncio.to_thread(
                    advisor.analyze,
                    path,
                    height_mm=height,
                    rotate=(rx, ry, rz),
                    supports=supports,
                    brim=brim,
                    split=split,
                )
            except (ValueError, OSError) as err:
                raise HTTPException(422, f"analyse impossible : {err}") from err
            while len(advice_cache) > 64:
                advice_cache.pop(next(iter(advice_cache)))
        return advice_cache[key]

    @r.post("/models/{name}/slice-brain")
    async def slice_brain_ep(name: str, body: PrepareIn) -> dict[str, Any]:
        """The AI slices: it reads the file (fiche) and the advisor's analysis, then picks quality,
        infill, supports, fine settings and the pose, and justifies. Choices come back validated —
        the page applies them before slicing."""
        from . import advisor

        path = _model_path(name)
        if path.suffix.lower() == ".gcode":
            raise HTTPException(400, "déjà tranché : l'IA tranche un modèle, pas un G-code")
        analyse: dict[str, Any] = {}
        try:
            key = (
                name,
                path.stat().st_mtime_ns,
                path.stat().st_size,
                body.height_mm,
                tuple(body.rotate),
                False,  # the brain sees the overhangs as they are, supports or not in the panel
                body.advanced.get("bordure") in ("exterieure", "oreilles"),
                body.split,
            )
            if key not in advice_cache:
                advice_cache[key] = await asyncio.to_thread(
                    advisor.analyze,
                    path,
                    height_mm=body.height_mm,
                    rotate=tuple(body.rotate),
                    supports=False,
                    brim=body.advanced.get("bordure") in ("exterieure", "oreilles"),
                    split=body.split,
                )
            analyse = advice_cache[key]
        except (ValueError, OSError):
            analyse = {}  # no analysis: the brain still reads the fiche
        try:
            res = await asyncio.to_thread(
                assistant.slice_brain,
                path.name,
                {
                    "filaments": body.filaments,
                    "usage": body.usage,
                    "rotate": body.rotate,
                    "height_mm": body.height_mm,
                    "split": body.split,
                    "verdict": analyse.get("verdict"),
                    "warnings": analyse.get("warnings"),
                    "actuel": {
                        "qualite": body.quality,
                        "remplissage": body.infill,
                        "supports": body.supports,
                        "reglages": body.advanced,
                        "usage": body.usage,
                        "rotate": body.rotate,
                    },
                },
                qualities=slicer.qualities(),
                spec=settings.spec(body.quality),
            )
        except ValueError as err:
            raise HTTPException(422, str(err)) from err
        return res

    @r.get("/bilan/{entry}")
    def print_review_get(entry: str) -> dict[str, Any]:
        """After a print: what to do with the part now, and the defects one can report."""
        from . import aftercare, gallery

        meta = next((m for m in gallery.entries() if m["id"] == entry), None)
        if meta is None:
            raise HTTPException(404, "impression inconnue")
        plan = aftercare.supports_plan(config.MODELS_DIR / meta["fichier"])
        return {
            "tips": aftercare.tips(meta),
            "issues": aftercare.catalogue(),
            "bilan": meta.get("bilan"),
            "questions": aftercare.questions(meta),
            "carte": plan["map"] if plan else None,
        }

    @r.post("/bilan/{entry}")
    def print_review_set(entry: str, body: ReviewIn) -> dict[str, Any]:
        """The user's review: kept on the print, its corrections kept on the source model for next time."""
        from . import aftercare, gallery

        meta = next((m for m in gallery.entries() if m["id"] == entry), None)
        if meta is None:
            raise HTTPException(404, "impression inconnue")
        res = aftercare.review(meta, body.issues, body.note, body.notes)
        gallery.update(
            entry,
            bilan={
                "date": int(time.time()),
                "issues": res["issues"],
                "note": body.note[:300],
                "notes": res["notes"],
                "titres": [aftercare.ISSUES[k][0] for k in res["issues"]],
            },
        )
        return res

    # --- the camera, one whole picture at a time (see camfeed) --------------------------------------
    @r.get("/camera")
    async def camera_frame(request: Request, after: int = -1) -> Response:
        """The next picture: newer than ``after`` (the X-Seq of the one the page shows), by default
        newer than the one already there when asked."""
        from . import camfeed

        st = request.app.state
        if getattr(st, "camfeed", None) is None:
            st.camfeed = camfeed.CameraFeed(st.manager.camera)
        feed = st.camfeed
        got = await feed.next(feed.seq if after < 0 else after)
        if not got:  # nothing new came: restart the stream once, then answer
            await feed.restart()
            got = await feed.next(feed.seq if after < 0 else after)
        w = getattr(st, "watcher", None)
        if w is not None:
            if got:
                w.camera_ok()
            else:
                w.camera_frozen()
        if not got:
            raise HTTPException(503, "caméra indisponible")
        return Response(
            got[1],
            media_type="image/jpeg",
            headers={"Cache-Control": "no-store", "X-Seq": str(got[0])},
        )

    # --- is the plate empty? the camera compared with a photo of the empty plate ---------------------
    async def _plate_photo(request: Request) -> bytes:
        return await plate_photo(request.app)

    @r.get("/plateau")
    async def plate_check(request: Request) -> dict[str, Any]:
        """Before a print: "vide", "occupe" or "inconnu", with the photo it is based on."""
        import base64

        from . import bedcheck

        try:
            jpeg = await _plate_photo(request)
        # printer or camera away: the check is only advice
        except Exception as err:  # noqa: BLE001
            return {"etat": "inconnu", "raison": f"caméra indisponible ({type(err).__name__})"}
        return {
            **bedcheck.check(jpeg),
            "photo": "data:image/jpeg;base64," + base64.b64encode(jpeg).decode(),
        }

    @r.post("/plateau/vide")
    async def plate_empty(request: Request) -> dict[str, Any]:
        """The user says the plate is empty: this photo becomes the reference."""
        from . import bedcheck

        try:
            return bedcheck.save_reference(await _plate_photo(request))
        except ValueError as err:
            raise HTTPException(422, str(err)) from err
        except Exception as err:  # noqa: BLE001
            raise HTTPException(503, f"caméra indisponible ({type(err).__name__})") from err

    @r.post("/models/{name}/optimize")
    async def optimize_model(name: str, height: float | None = None, rz: int = 0) -> dict[str, Any]:
        """« Optimiser pour la CC2 » : repair, size, best face, then the advisor's fixes; a plan for the page."""
        from . import optimize

        path = _model_path(name)
        if path.suffix.lower() == ".gcode":
            raise HTTPException(400, "déjà tranché")
        try:
            return await asyncio.to_thread(optimize.plan, path, height_mm=height, rz=rz % 360)
        except (ValueError, OSError) as err:
            raise HTTPException(422, str(err)) from err

    @r.post("/models/{name}/repair")
    async def repair_model(name: str) -> dict[str, Any]:
        """Closed copy of an open mesh (colours kept, original untouched)."""
        from . import repair

        path = _model_path(name)
        if path.suffix.lower() not in mesh.MESH_EXT:
            raise HTTPException(400, "réparation possible pour GLB, OBJ, PLY, STL, OFF et DAE")
        try:
            return await asyncio.to_thread(repair.repair, path)
        except (ValueError, OSError) as err:
            raise HTTPException(422, str(err)) from err

    @r.post("/models/{name}/flatten")
    async def flatten_model(
        name: str,
        rx: float = 0,
        ry: float = 0,
        rz: float = 0,
        height: float | None = None,
        depth: float | None = None,
    ) -> dict[str, Any]:
        """Copy laid as chosen, its lowest millimetres shaved flat for a real footing (original untouched)."""
        from . import footing

        try:
            return await asyncio.to_thread(
                footing.flatten,
                _model_path(name),
                rotate=(rx, ry, rz),
                height_mm=height,
                depth_mm=depth,
            )
        except (ValueError, OSError) as err:
            raise HTTPException(422, str(err)) from err

    def _assistant_msg(body: AssistantIn) -> str:
        """The message plus, when the user picked a spot in the 3D view, that spot spelled out in the
        model file's own axes as heard from a sighted helper (x, y, z left as loaded, rayon in mm).
        """
        from . import contour

        if body.photo:
            ph = contour.photos_dir() / Path(body.photo).name
            if ph.is_file():
                body = body.model_copy(
                    update={
                        "message": body.message[:2000]
                        + f"\n[PHOTO jointe par l'utilisateur : « {ph.name} », chemin {ph} — regarde-la "
                        "(read_file). Pour en faire une pièce plate : piece_depuis_photo avec photo = "
                        f"« {ph.name} » et la taille réelle du plus grand côté.]",
                        "photo": None,
                    }
                )
        pt, z = (body.zone or {}).get("point"), body.zone or {}
        if not (
            isinstance(pt, list) and len(pt) == 3 and all(isinstance(v, (int, float)) for v in pt)
        ):
            return body.message
        try:
            rad = max(2.0, min(80.0, float(z.get("rayon") or 10)))
        except (TypeError, ValueError):
            rad = 10.0
        return (
            body.message + f"\n[ZONE CIBLÉE par l'utilisateur sur la vue 3D : centre "
            f"({float(pt[0]):.1f}, {float(pt[1]):.1f}, {float(pt[2]):.1f}) mm — coordonnées du FICHIER "
            f"du modèle (Z = hauteur), rayon {rad:.0f} mm. C'est là qu'il faut intervenir précisément ; "
            f"avec « percer_ou_ajouter », recopie ces trois nombres telles quelles dans l'argument "
            f"« zone », sans les recalculer.]"
        )

    @r.post("/models/{name}/assistant")
    async def assistant_chat(name: str, body: AssistantIn, _request: Request) -> dict[str, Any]:
        """The workshop's assistant: the local CLI brain (MCP Blender included) or Mistral, acting through the workshop's own tools."""
        path = _model_path(name)
        if path.suffix.lower() == ".gcode":
            raise HTTPException(400, "déjà tranché : l'assistant travaille sur un modèle")
        try:
            return await asyncio.to_thread(
                assistant.chat, path.name, _assistant_msg(body), body.history, body.conversation
            )
        except ValueError as err:
            raise HTTPException(422, str(err)) from err
        except httpx.HTTPError as err:
            raise HTTPException(
                503, f"Mistral injoignable ({type(err).__name__}) : réessaie"
            ) from err

    @r.post("/croquis")
    async def croquis_upload(file: UploadFile = File(...)) -> dict[str, str]:
        """A photo for the assistant (a flat object to copy, a sketch): kept in the library's .croquis."""
        from . import contour

        try:
            out = await asyncio.to_thread(
                contour.save_photo, await file.read(), file.filename or "photo.jpg"
            )
        except ValueError as err:
            raise HTTPException(400, str(err)) from err
        return {"name": out.name}

    @r.get("/croquis/{name}")
    def croquis_file(name: str) -> FileResponse:
        from . import contour

        p = contour.photos_dir() / Path(name).name
        if not p.is_file() or p.suffix.lower() not in {".jpg", ".png"}:
            raise HTTPException(404, "photo introuvable")
        return FileResponse(p)

    @r.post("/assistant")
    async def assistant_free(body: AssistantIn) -> dict[str, Any]:
        """The assistant with no model open: it can make one (made-to-measure parts, Blender)."""
        try:
            return await asyncio.to_thread(
                assistant.chat, "", _assistant_msg(body), body.history, body.conversation
            )
        except ValueError as err:
            raise HTTPException(422, str(err)) from err
        except httpx.HTTPError as err:
            raise HTTPException(
                503, f"Mistral injoignable ({type(err).__name__}) : réessaie"
            ) from err

    @r.post("/assistant/stream")
    async def assistant_free_stream(body: AssistantIn) -> StreamingResponse:
        """The same, as a live journal (server-sent events)."""

        def journal():
            try:
                for ev in assistant.chat_events(
                    "", _assistant_msg(body), body.history, body.conversation
                ):
                    yield f"data: {json.dumps(ev, ensure_ascii=False)}\n\n"
            except ValueError as err:
                yield f"data: {json.dumps({'type': 'erreur', 'texte': str(err)}, ensure_ascii=False)}\n\n"

        return StreamingResponse(
            journal(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @r.post("/models/{name}/assistant/stream")
    async def assistant_stream(
        name: str, body: AssistantIn, _request: Request
    ) -> StreamingResponse:
        """The same turn as a live journal (server-sent events): the brain's tool calls as they happen,
        then the ordinary result in the last ``data:`` line."""
        path = _model_path(name)
        if path.suffix.lower() == ".gcode":
            raise HTTPException(400, "déjà tranché : l'assistant travaille sur un modèle")

        def journal():
            try:
                for ev in assistant.chat_events(
                    path.name, _assistant_msg(body), body.history, body.conversation
                ):
                    yield f"data: {json.dumps(ev, ensure_ascii=False)}\n\n"
            except ValueError as err:  # configuration mistake, before the CLI even ran
                yield f"data: {json.dumps({'type': 'erreur', 'texte': str(err)}, ensure_ascii=False)}\n\n"

        return StreamingResponse(
            journal(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    defects_cache: dict[tuple, dict[str, Any]] = {}
    sante.a_vider(defects_cache.clear)

    @r.get("/models/{name}/defects")
    async def defects(name: str) -> dict[str, Any]:
        """Where a model is open or wrongly shared: counts and line segments to draw on it."""
        from . import repair

        path = _model_path(name)
        if path.suffix.lower() not in mesh.MESH_EXT:
            raise HTTPException(400, "diagnostic possible pour GLB, OBJ, PLY, STL, OFF et DAE")
        st = path.stat()
        key = (name, st.st_mtime_ns, st.st_size)
        got = defects_cache.get(key)
        if got is None:
            try:
                got = defects_cache[key] = await asyncio.to_thread(repair.diagnose, path)
            except (ValueError, OSError) as err:
                raise HTTPException(422, f"diagnostic impossible : {err}") from err
            while len(defects_cache) > 8:
                defects_cache.pop(next(iter(defects_cache)))
        return got

    @r.get("/models/{name}/cut-preview.glb")
    async def cut_glb(
        name: str, height: float | None = None, map: str | None = None, pal: str | None = None
    ) -> Response:
        try:
            return Response(
                (await asyncio.to_thread(_cut, name, height, map, pal))[1],
                media_type="model/gltf-binary",
            )
        except ValueError as err:
            raise HTTPException(422, str(err)) from err

    @r.post("/models/{name}/prepare-print")
    async def prepare_print(name: str, body: PrepareIn) -> dict[str, Any]:
        """One step from any model to G-code: colours -> CANVAS slots, scale, slice."""
        src = _model_path(name)
        if src.suffix.lower() == ".gcode":
            raise HTTPException(400, "déjà tranché: envoie-le directement")
        try:
            res = await asyncio.to_thread(
                printprep.prepare_and_slice,
                src,
                mapping=body.mapping,
                filaments=body.filaments,
                quality=body.quality,
                infill=body.infill,
                supports=body.supports,
                plate_only=body.plate_only,
                height_mm=body.height_mm,
                mode=body.mode,
                split=body.split,
                by_colour=body.by_colour,
                slot_colours=body.slot_colours,
                plate=body.plate,
                advanced=body.advanced,
                rotate=tuple(body.rotate),
                copies=body.copies,
                orient=body.orient,
                usage=body.usage,
                palette=_pal(body.palette),
                pauses_mm=[h for h in body.pauses_mm if h > 0] or None,
                simplify_colours=body.simplify_colours,
                moves=_moves(body),
                scales=_scales(body),
                shift=(float(body.shift[0]), float(body.shift[1])) if body.shift else None,
            )
        except (ValueError, slicer.SliceError) as err:
            raise HTTPException(422, str(err)) from err
        # grams and cost per spool, remembered for the check before printing and the count at the end
        items = (
            (res["pieces"] + ([res["pins"]] if res.get("pins") else []))
            if res.get("split")
            else [res]
        )
        g = eur = 0.0
        for it in items:
            if it.get("gcode") and it.get("per_filament_m"):
                it["usage"] = stock.record_slice(
                    Path(it["gcode"][0]).name, it["per_filament_m"], it.get("purge_m")
                )
                g, eur = g + it["usage"]["g"], eur + it["usage"]["eur"]
                library.record(
                    Path(it["gcode"][0]).name,
                    source=name,
                    usage=body.usage,
                    qualite=body.quality.split(" @")[0],
                    temps=it.get("time"),
                    couches=it.get("layers"),
                    g=it["usage"]["g"],
                    eur=it["usage"]["eur"],
                    couleurs=[s["colour"] for s in it.get("slots", []) if s.get("metres", 0) > 0]
                    or None,
                    piece=it.get("name") if res.get("split") else None,
                )
        if res.get("split"):
            res["usage"] = {
                "g": round(g, 1),
                "eur": round(eur, 2),
                "manques": [
                    t for it in items for t in it.get("usage", {}).get("trays", []) if t["manque"]
                ],
            }
        elif "usage" in res:
            res["usage"]["manques"] = [t for t in res["usage"]["trays"] if t["manque"]]
        return res

    async def _canvas(request: Request) -> dict[str, Any] | None:
        return await canvas_of(request.app)

    @r.get("/entretien")
    def entretien() -> list[dict[str, Any]]:
        from . import maintenance

        return maintenance.status()

    @r.post("/entretien/{task}")
    def entretien_fait(task: str) -> list[dict[str, Any]]:
        from . import maintenance

        try:
            return maintenance.done(task)
        except ValueError as err:
            raise HTTPException(404, str(err)) from err

    @r.get("/sauvegarde")
    def backup_status() -> dict[str, Any]:
        """Backup state: last success/error, whether a USB disk is plugged, overdue warning, auto timer on."""
        from . import sauvegarde

        s = sauvegarde.status()
        return {
            **s,
            "disque": sauvegarde.usb_disk() is not None,
            "en_retard": sauvegarde.overdue(),
            "auto": (sauvegarde.UNIT_DIR / "cc2-sauvegarde.timer").exists(),
        }

    @r.post("/sauvegarde/faire")
    async def backup_now(request: Request) -> dict[str, Any]:
        """One backup right now, to the plugged USB disk."""
        from . import sauvegarde

        mgr = getattr(request.app.state, "manager", None)
        if not getattr(mgr, "enable_control", False):
            raise HTTPException(403, "lecture seule : relance avec --control")
        try:
            msg = await asyncio.to_thread(sauvegarde.run, None)
        except RuntimeError as err:
            raise HTTPException(409, str(err)) from err
        return {"ok": True, "message": msg}

    @r.post("/sauvegarde/auto")
    async def backup_auto_set(request: Request, body: BackupAutoIn) -> dict[str, Any]:
        """Install or remove the hourly automatic backup (systemd user timer)."""
        from . import sauvegarde

        mgr = getattr(request.app.state, "manager", None)
        if not getattr(mgr, "enable_control", False):
            raise HTTPException(403, "lecture seule : relance avec --control")
        if body.activer:
            msg = await asyncio.to_thread(sauvegarde.install_auto, body.vers)
        else:
            msg = await asyncio.to_thread(sauvegarde.remove_auto)
        return {"ok": True, "message": msg}

    @r.get("/lancement")
    def launch_options() -> dict[str, Any]:
        return launch.options()

    @r.post("/lancement")
    def launch_options_set(body: LaunchOptionsIn) -> dict[str, Any]:
        try:
            return launch.save_options(**body.model_dump())
        except ValueError as err:
            raise HTTPException(422, str(err)) from err

    @r.get("/print/plan/{name}")
    async def print_plan(name: str, request: Request) -> dict[str, Any]:
        """Start dialog: the file's colours, the loaded spools, the suggested colour -> spool map."""
        path = config.MODELS_DIR / Path(name).name
        out = await asyncio.to_thread(
            launch.plan, path if path.suffix == ".gcode" else None, await _canvas(request)
        )
        pos = {t["tray_id"]: t.get("pos", t["tray_id"]) for t in out.get("trays", [])}
        out["stock"] = stock.check(
            Path(name).name,
            {m["t"]: pos.get(m["tray_id"], m["tray_id"]) for m in out.get("slot_map", [])},
        )
        from . import durees

        out["estim_s"] = durees.estimation(name)
        return out

    @r.post("/print/start")
    async def print_start(body: LaunchIn, request: Request) -> dict[str, Any]:
        """Start a file already on the printer, with the CC2's options and the spool map."""
        return await demarrer(request.app, body)

    @r.get("/programme")
    def programme_get() -> dict[str, Any]:
        """The scheduled start, if any ("prevu"), and how the last one ended ("dernier")."""
        from . import programme

        return programme.lire()

    @r.post("/programme")
    def programme_set(body: ProgrammeIn, request: Request) -> dict[str, Any]:
        """Start ``launch.filename`` at ``at`` (epoch s): checked again (printer, plate, file) at that time."""
        from . import programme

        if not getattr(request.app.state, "control", False):
            raise HTTPException(403, "lecture seule : relance avec --control")
        try:
            launch_body = body.launch.model_dump(exclude_none=True)
            options = {"silencieux": body.silencieux, "lumiere_eteinte": body.lumiere_eteinte}
            prevu = programme.programmer(
                body.launch.filename, body.at, launch_body, options=options
            )
            return {"prevu": prevu}
        except ValueError as err:
            raise HTTPException(422, str(err)) from err

    @r.delete("/programme")
    def programme_delete() -> dict[str, Any]:
        from . import programme

        return {"annule": programme.annuler("annulé depuis l'atelier")}

    @r.get("/canvas/bobines")
    async def loaded_spools(request: Request) -> list[dict[str, Any]]:
        """The spools in the CANVAS now, as the workshop sees them (own spools recognised), slot order."""
        return [
            {
                "slot": t["pos"] + 1,
                "hex": t["color"],
                "name": t.get("filament_name") or t.get("type"),
                "type": t.get("type"),
                "filament": spools.filament_for(t),
            }
            for t in sorted(spools.loaded(await _canvas(request) or {}), key=lambda t: t["pos"])
        ]

    @r.get("/bobines")
    def bobines() -> dict[str, Any]:
        """Stock of each CANVAS spool, prints taken off it, this month's total."""
        return stock.summary()

    @r.post("/bobines/{tray}")
    def bobine_set(tray: int, body: TrayIn) -> dict[str, Any]:
        try:
            return stock.set_tray(
                tray,
                restant_g=body.restant_g,
                poids_g=body.poids_g,
                prix_kg=body.prix_kg,
                nouvelle=body.nouvelle,
            )
        except ValueError as err:
            raise HTTPException(422, str(err)) from err

    @r.get("/bobines/check/{name}")
    def bobines_check(name: str) -> dict[str, Any]:
        """Before printing this file: does every spool hold enough?"""
        return stock.check(Path(name).name) or {"known": False}

    compares: dict[str, dict[str, Any]] = {}

    @r.post("/models/{name}/compare")
    def compare_start(name: str, body: PrepareIn) -> dict[str, Any]:
        """Slice several variants in the background; poll GET /compare/{id}."""
        src = _model_path(name)
        if src.suffix.lower() == ".gcode":
            raise HTTPException(400, "déjà tranché")
        if any(c["state"] == "running" for c in compares.values()):
            raise HTTPException(409, "une comparaison est déjà en cours")
        cid = uuid.uuid4().hex[:10]
        job = compares[cid] = {"id": cid, "state": "running", "rows": [], "model": name}
        base = _base_args(body)

        def work() -> None:
            try:
                printprep.compare(src, base, on_row=lambda rows: job.update(rows=list(rows)))
                job["state"] = "done"
            except Exception as err:  # noqa: BLE001
                job.update(state="error", error=str(err)[:200])
            while len(compares) > 10:
                compares.pop(next(iter(compares)))

        threading.Thread(target=work, daemon=True).start()
        return job

    ia_jobs: dict[str, dict[str, Any]] = {}

    @r.post("/models/{name}/tranche-ia")
    def tranche_ia_start(name: str, body: PrepareIn) -> dict[str, Any]:
        """« Tranchage IA » in the background (measure, look, try, choose); poll GET /tranche-ia/{id}."""
        from . import tranche_ia

        src = _model_path(name)
        if src.suffix.lower() == ".gcode":
            raise HTTPException(400, "déjà tranché : l'IA tranche un modèle, pas un G-code")
        if any(j["state"] == "running" for j in ia_jobs.values()):
            raise HTTPException(409, "un tranchage IA est déjà en cours : attends qu'il finisse")
        cid = uuid.uuid4().hex[:10]
        job = ia_jobs[cid] = {"id": cid, "state": "running", "model": name, "etapes": []}
        base = _base_args(body)

        def work() -> None:
            try:
                job.update(tranche_ia.lancer(src, base, job.update))
                job["state"] = "done"
            except Exception as err:  # noqa: BLE001 - the page shows it, the server lives on
                job.update(state="error", error=str(err)[:300])
            while len(ia_jobs) > 10:
                ia_jobs.pop(next(iter(ia_jobs)))

        threading.Thread(target=work, daemon=True).start()
        return job

    @r.get("/tranche-ia/{cid}")
    def tranche_ia_get(cid: str) -> dict[str, Any]:
        if cid not in ia_jobs:
            raise HTTPException(404, "tranchage IA inconnu")
        return ia_jobs[cid]

    estimate_lock = asyncio.Lock()  # one slice at a time: a quick succession of clicks queues up

    @r.post("/models/{name}/estimate")
    async def estimate(name: str, body: PrepareIn) -> dict[str, Any]:
        """Filament, cost and time of the current choices (the figures shown under the usage buttons)."""
        src = _model_path(name)
        if src.suffix.lower() == ".gcode":
            raise HTTPException(400, "déjà tranché")
        async with estimate_lock:
            rows = await asyncio.to_thread(printprep.compare, src, _base_args(body), None, True)
        return rows[0]

    @r.get("/compare/{cid}")
    def compare_get(cid: str) -> dict[str, Any]:
        if cid not in compares:
            raise HTTPException(404, "comparaison inconnue")
        return compares[cid]

    @r.post("/multicolor")
    async def multicolor(body: MulticolorIn) -> dict[str, Any]:
        stem = (
            "".join(c if c.isalnum() or c in "-_" else "_" for c in Path(body.name).stem)
            or "multicolore"
        )
        parts = [(_model_path(p.name), p.slot) for p in body.parts]

        def work() -> dict[str, Any]:
            out = config.MODELS_DIR / f"{stem}.3mf"
            n = max(len(body.filaments), max(s for _, s in parts))
            # the spools' own colours (purge sized to each change), else the workshop's fixed palette
            cols = [
                c.upper() if c and spools.HEX.fullmatch(c) else colorize.PALETTE[i % 4]
                for i, c in enumerate(((body.colours or []) + [""] * n)[:n])
            ]
            info = colorize.build_3mf(
                parts,
                out,
                filaments=len(body.filaments),
                name=stem,
                colours=cols,
                flush=colors.flush_matrix(cols) if body.colours else None,
            )
            res = slicer.slice_model(
                out,
                config.MODELS_DIR,
                quality=body.quality,
                filament=body.filaments,
                infill=body.infill,
                colours=cols,
            )
            return {
                **res.as_dict(),
                "project": out.name,
                "size_mm": info["size_mm"],
                "load": [f"bobine {i + 1} = {n}" for i, n in enumerate(body.filaments)],
            }

        try:
            return await asyncio.to_thread(work)
        except (ValueError, slicer.SliceError) as err:
            raise HTTPException(422, str(err)) from err

    @r.get("/comfy")
    def comfy_status() -> dict[str, Any]:
        wf = sorted(
            p.stem
            for p in comfy.WORKFLOWS.glob("*.json")
            if not p.stem.endswith(".map")
            and (config.hunyuan_allowed() or not p.stem.startswith("hunyuan"))
        )
        try:
            s = comfy.Comfy(cfg.comfyui_url, timeout=3).stats()
            gpus = [d.get("name") for d in s.get("devices", [])]
            return {"url": cfg.comfyui_url, "online": True, "devices": gpus, "workflows": wf}
        except comfy.ComfyError as err:
            return {"url": cfg.comfyui_url, "online": False, "error": str(err), "workflows": wf}

    @r.post("/generate")
    async def generate(
        workflow: str = Form(...),
        prompt: str | None = Form(None),
        image: UploadFile | None = File(None),
    ) -> dict[str, str]:
        tmp: Path | None = None
        if image is not None and image.filename:
            tmp = config.ROOT / "models" / f".upload_{uuid.uuid4().hex}_{Path(image.filename).name}"
            with tmp.open("wb") as out:
                shutil.copyfileobj(image.file, out)
        jid = uuid.uuid4().hex[:8]
        jobs[jid] = {"id": jid, "state": "running", "workflow": workflow, "started": time.time()}
        save_jobs()

        def work() -> None:
            try:
                files = comfy.generate(
                    comfy.Comfy(cfg.comfyui_url),
                    workflow,
                    config.MODELS_DIR,
                    image=tmp,
                    prompt=prompt or None,
                    on_queued=queued(jid),
                )
                finished(jid, files)
            except Exception as err:  # noqa: BLE001 — — surfaced to the UI
                jobs[jid].update(state="error", error=str(err))
                save_jobs()
            finally:
                if tmp:
                    tmp.unlink(missing_ok=True)

        asyncio.get_running_loop().run_in_executor(None, work)
        return {"job": jid}

    # generations survive a restart of the workshop: ComfyUI keeps computing, we pick the result up
    def save_jobs() -> None:
        recent = sorted(jobs.values(), key=lambda j: -j["started"])[:30]
        config.write_atomic(JOBS_FILE, json.dumps(recent))

    def queued(jid: str) -> Any:
        def mark(workflow: str, pid: str) -> None:
            jobs[jid]["stage"] = {"workflow": workflow, "prompt_id": pid}
            save_jobs()

        return mark

    def finished(jid: str, files: list[Path]) -> None:
        jobs[jid].update(
            state="done",
            files=[f.name for f in files if f.parent == config.MODELS_DIR],
            images=[f.name for f in files if f.parent != config.MODELS_DIR],
        )
        save_jobs()

    def resume_all() -> None:
        try:
            saved = json.loads(JOBS_FILE.read_text()) if JOBS_FILE.exists() else []
        except ValueError:
            saved = []
        for j in saved:
            jobs[j["id"]] = j
            if j.get("state") != "running":
                continue
            stage = j.get("stage")
            if not stage:
                j.update(state="error", error="interrompue avant d'atteindre ComfyUI : relance-la")
                continue

            def work(j: dict = j, stage: dict = stage) -> None:
                try:
                    files = comfy.resume(
                        comfy.Comfy(cfg.comfyui_url),
                        stage["workflow"],
                        stage["prompt_id"],
                        config.MODELS_DIR,
                        on_queued=queued(j["id"]),
                    )
                    finished(j["id"], files)
                except Exception as err:  # noqa: BLE001
                    j.update(state="error", error=str(err))
                    save_jobs()

            threading.Thread(target=work, daemon=True, name=f"resume-{j['id']}").start()
        save_jobs()

    resume_all()

    @r.get("/references/{name}")
    def reference(name: str) -> FileResponse:
        p = config.MODELS_DIR / "references" / Path(name).name
        if not p.is_file():
            raise HTTPException(404, "image introuvable")
        return FileResponse(p)

    @r.get("/jobs")
    def list_jobs() -> list[dict[str, Any]]:
        return sorted(jobs.values(), key=lambda j: -j["started"])

    @r.get("/firmware/limits")
    def firmware_limits() -> dict[str, Any]:
        """Return information about CC2 firmware limitations and blocked commands."""
        return {
            "supported_versions": firmware.SUPPORTED_FIRMWARE_VERSIONS,
            "problematic_versions": firmware.PROBLEMATIC_FIRMWARE,
            "blocked_commands": firmware.BLOCKED_COMMANDS_IN_SAFE_MODE,
            "safe_commands": firmware.SAFE_COMMANDS,
            "note": "Commands blocked in safe mode must be executed manually on the printer's screen.",
        }

    @r.get("/firmware/status")
    def firmware_status() -> dict[str, Any]:
        """Return current firmware detection status and safe mode information."""
        manager = firmware.firmware_manager
        return {
            "detected_version": str(manager.detected_version) if manager.detected_version else None,
            "is_supported": manager.is_supported,
            "safe_mode": manager.safe_mode,
            "known_issues": manager.get_known_issues() if manager.detected_version else [],  # type: ignore[attr-defined]
            "warning": manager.get_warning_message(),
        }

    return r


class CommandLog:
    """Each order sent to the printer (pause, speed, temperature...) shows in the live terminal with its answer."""

    LABELS = {
        "/print/start": "Lancement de l'impression",
        "/print/pause": "Pause",
        "/print/resume": "Reprise",
        "/print/stop": "Arrêt de l'impression",
        "/print/speed": "Vitesse",
        "/print/fan": "Ventilateur",
        "/print/temperature": "Température",
        "/canvas/refill": "Recharge auto CANVAS",
        "/light": "Lumière",
        "/files/upload": "Envoi d'un fichier",
        "/files/delete": "Suppression d'un fichier",
    }

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: dict, receive: Any, send: Any) -> None:
        path = scope.get("path", "")
        label = (
            self.LABELS.get(path.removeprefix("/lab/api"))
            if scope["type"] == "http" and scope["method"] == "POST"
            else None
        )
        if not label:
            await self.app(scope, receive, send)
            return None
        body, status = b"", 0

        async def rec() -> dict:
            nonlocal body
            m = await receive()
            if len(body) < 2000:
                body += m.get("body", b"")
            return cast("dict[str, Any]", m)

        async def snd(m: dict) -> None:
            nonlocal status
            if m["type"] == "http.response.start":
                status = m["status"]
            await send(m)

        try:
            await self.app(scope, rec, snd)
        finally:
            w = getattr(scope["app"].state, "watcher", None) if scope.get("app") else None
            if w is not None:
                args = ""
                with contextlib.suppress(ValueError, AttributeError):
                    d = json.loads(body or b"{}")
                    args = " ".join(
                        f"{k}={({True: 'oui', False: 'non'}.get(v, v) if isinstance(v, bool) else v)}"
                        for k, v in d.items()
                        if not isinstance(v, (dict, list))
                    )[:120]
                if not args:  # pycentauri takes most of its parameters in the query string
                    args = scope.get("query_string", b"").decode()[:120].replace("&", " ")
                ok = 200 <= status < 300
                w.say(
                    f"→ {label}{' (' + args + ')' if args else ''} : {'OK' if ok else f'refusé ({status})'}",
                    "cmd" if ok else "bad",
                )


class SameOriginGuard:
    """Refuse state-changing requests that a browser sends on behalf of another site (CSRF).

    Without it any web page open on this PC could upload and start a print, pause or stop it:
    form posts and body-less POSTs are not blocked by the browser's CORS checks. Requests without
    Origin/Referer/Sec-Fetch-Site (CLI, scripts) are not browser-driven and pass.
    """

    SAFE = {"GET", "HEAD", "OPTIONS"}

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: dict, receive: Any, send: Any) -> None:
        if scope["type"] == "http" and scope["method"] not in self.SAFE:
            h = {k.decode().lower(): v.decode() for k, v in scope.get("headers", [])}
            host = h.get("host", "")
            site = h.get("sec-fetch-site")
            source = h.get("origin") or h.get("referer") or ""
            foreign = site in ("cross-site", "same-site") or (
                bool(source) and urlsplit(source).netloc != host
            )
            if foreign:
                body = json.dumps(
                    {"detail": "Requête refusée : elle ne vient pas de l'atelier."}
                ).encode()
                await send(
                    {
                        "type": "http.response.start",
                        "status": 403,
                        "headers": [
                            (b"content-type", b"application/json"),
                            (b"content-length", str(len(body)).encode()),
                        ],
                    }
                )
                await send({"type": "http.response.body", "body": body})
                return
        await self.app(scope, receive, send)


class StartToken:
    """Starting a print needs the X-CC2-Jeton header: a token drawn when the server starts, that the
    workshop's pages read from /lab/api/context.

    It stops a blind ``curl -X POST …/print/start`` (a script, an agent following its rules), on the
    workshop's route and on pycentauri's bare one. It is a speed bump, not a lock: a program of this PC
    can read the token as the page does. Pause, stop and the rest stay free: stopping must never wait.
    """

    PATHS = {"/print/start", "/lab/api/print/start", "/lab/api/programme"}
    HEADER = "x-cc2-jeton"

    def __init__(self, app: Any, token: str) -> None:
        self.app, self.token = app, token.encode()

    async def __call__(self, scope: dict, receive: Any, send: Any) -> None:
        if (
            scope["type"] == "http"
            and scope["method"] == "POST"
            and scope["path"].rstrip("/") in self.PATHS
        ):
            got = dict(scope.get("headers", [])).get(self.HEADER.encode(), b"")
            if not secrets.compare_digest(got, self.token):
                body = json.dumps(
                    {
                        "detail": "Lancement refusé : jeton absent ou périmé (recharge la page de l'atelier)."
                    }
                ).encode()
                await send(
                    {
                        "type": "http.response.start",
                        "status": 403,
                        "headers": [
                            (b"content-type", b"application/json"),
                            (b"content-length", str(len(body)).encode()),
                        ],
                    }
                )
                await send({"type": "http.response.body", "body": body})
                return
        await self.app(scope, receive, send)


def _add_alerts(app: FastAPI) -> None:
    """Start the print watcher with the printer connection, and expose its events."""
    from contextlib import asynccontextmanager

    from fastapi.responses import FileResponse
    from sse_starlette.sse import EventSourceResponse

    from . import alerts

    inner = app.router.lifespan_context
    start = len(app.router.routes)

    @asynccontextmanager
    async def lifespan(a: FastAPI):
        async with inner(a):
            mgr = a.state.manager
            from . import vision

            w = alerts.Watcher(
                lambda: mgr.printer.status(),
                lambda: vision.grab(mgr),
                lambda: mgr.printer.canvas_status(),
                lambda: mgr.printer.pause(),
                lambda: mgr.printer.set_light(True),
                lambda: mgr.printer.print_history(),
            )
            a.state.watcher = w
            import logging

            term = alerts.TermHandler(w)
            for name in ("elegoo_lab", "pycentauri"):
                logging.getLogger(name).addHandler(term)
            w.say("Atelier démarré : je surveille l'imprimante.", "dim")
            task = asyncio.create_task(w.run(), name="cc2-alerts")
            from . import programme

            prog = asyncio.create_task(programme.boucle(a), name="cc2-programme")
            soin = asyncio.create_task(sante.boucle(), name="cc2-sante")
            try:
                yield
            finally:
                for name in ("elegoo_lab", "pycentauri"):
                    logging.getLogger(name).removeHandler(term)
                for t in (task, prog, soin):
                    t.cancel()
                    with contextlib.suppress(asyncio.CancelledError, Exception):
                        await t

    app.router.lifespan_context = lifespan

    def watcher(request: Request) -> alerts.Watcher:
        w = getattr(request.app.state, "watcher", None)
        if w is None:
            raise HTTPException(503, "Suivi pas encore démarré")
        return cast("alerts.Watcher", w)

    @app.get("/lab/api/events", include_in_schema=False)
    def events(request: Request) -> list[dict[str, Any]]:
        return list(reversed(watcher(request).events[-50:]))

    @app.get("/lab/api/events/historique", include_in_schema=False)
    def events_history() -> list[dict[str, Any]]:
        """The persisted alert log (the events file, up to 200 entries), most recent first — the dialog's
        history view, beyond the 50 kept in memory."""
        from . import alerts

        try:
            data = json.loads(alerts.events_file().read_text())
        except (OSError, ValueError):
            return []
        return list(reversed(data[-200:]))

    @app.get("/lab/api/events/stream", include_in_schema=False)
    async def events_stream(request: Request) -> EventSourceResponse:
        w = watcher(request)

        async def gen():
            async for ev in w.stream():
                if await request.is_disconnected():
                    break
                yield {
                    "event": "ligne" if ev.get("ligne") else "alerte",
                    "data": json.dumps(ev, ensure_ascii=False),
                }

        return EventSourceResponse(gen(), ping=20)

    @app.get("/lab/api/terminal", include_in_schema=False)
    def terminal(request: Request) -> list[dict[str, Any]]:
        """The live terminal's lines so far (oldest first); new ones come on the events stream as "ligne"."""
        return list(watcher(request).term)

    @app.get("/lab/api/galerie", include_in_schema=False)
    def galerie() -> list[dict[str, Any]]:
        from . import gallery

        lib = {p.name for p in config.MODELS_DIR.glob("*.gcode")}
        return [{**e, "dans_bibliotheque": e.get("fichier") in lib} for e in gallery.entries()]

    @app.get("/lab/api/galerie/{entry}/{name}", include_in_schema=False)
    def galerie_file(entry: str, name: str) -> FileResponse:
        from . import gallery

        try:
            p = gallery.file(entry, name)
        except FileNotFoundError as err:
            raise HTTPException(404, "Introuvable") from err
        return FileResponse(p, media_type="video/mp4" if p.suffix == ".mp4" else "image/jpeg")

    # --- a YouTube Short from a print (see short.py) ------------------------------------------------

    @app.get("/lab/api/galerie/{entry}/short/etat", include_in_schema=False)
    def galerie_short_state(entry: str) -> dict[str, Any]:
        from . import short

        try:
            return short.state(entry)
        except FileNotFoundError as err:
            raise HTTPException(404, "Introuvable") from err

    @app.post("/lab/api/galerie/{entry}/short", include_in_schema=False)
    def galerie_short(entry: str, body: ShortIn) -> dict[str, Any]:
        """Blocking (ffmpeg, a few seconds): a plain def, run in FastAPI's thread pool."""
        from . import short

        try:
            res = short.build(entry, body.textes, body.voix, body.sous_titres)
        except FileNotFoundError as err:
            raise HTTPException(404, "Introuvable") from err
        except short.ShortError as err:
            raise HTTPException(422, str(err)) from err
        res.pop("entree", None)
        return res

    @app.get("/lab/api/short/voix", include_in_schema=False)
    def short_voices() -> list[dict[str, Any]]:
        """Mistral's French voices, through vibe's sign-in (see voixoff.py)."""
        from . import voixoff

        try:
            return voixoff.voices()
        except voixoff.VoixError as err:
            raise HTTPException(503, str(err)) from err

    @app.post("/lab/api/galerie/{entry}/short/ecrire", include_in_schema=False)
    def galerie_short_write(entry: str) -> dict[str, Any]:
        """The vibe CLI (Mistral) looks at the part and writes the texts (about 10 s, thread pool)."""
        from . import short

        try:
            return short.ecrire(entry)
        except FileNotFoundError as err:
            raise HTTPException(404, "Introuvable") from err
        except short.ShortError as err:
            raise HTTPException(503, str(err)) from err

    @app.post("/lab/api/galerie/{entry}/clip/{which}", include_in_schema=False)
    async def galerie_clip(entry: str, which: str, file: UploadFile = File(...)) -> dict[str, Any]:
        from . import short

        try:
            return await asyncio.to_thread(short.save_clip, entry, which, file.file)
        except FileNotFoundError as err:
            raise HTTPException(404, "Introuvable") from err
        except short.ShortError as err:
            raise HTTPException(422, str(err)) from err

    @app.delete("/lab/api/galerie/{entry}/clip/{which}", include_in_schema=False)
    def galerie_clip_drop(entry: str, which: str) -> dict[str, bool]:
        from . import short

        try:
            short.drop_clip(entry, which)
        except FileNotFoundError as err:
            raise HTTPException(404, "Introuvable") from err
        except short.ShortError as err:
            raise HTTPException(422, str(err)) from err
        return {"ok": True}

    @app.delete("/lab/api/galerie/{entry}", include_in_schema=False)
    def galerie_delete(entry: str) -> dict[str, bool]:
        from . import gallery

        try:
            gallery.delete(entry)
        except FileNotFoundError as err:
            raise HTTPException(404, "Introuvable") from err
        return {"ok": True}

    model_dl: dict[str, Any] = {"state": "idle"}

    @app.get("/lab/api/surveillance", include_in_schema=False)
    def surveillance_get(request: Request) -> dict[str, Any]:
        from . import vision

        w = getattr(request.app.state, "watcher", None)
        live = None
        if w is not None:
            p = w.pred
            live = {
                "frames": p.frames,
                "score": round(p.ewm - p.long, 3),
                "history": p.history[-60:],
                "etat": (
                    "pause"
                    if w.ai_paused
                    else "suspect" if p.failing(w.settings["sensibilite"]) else "ok"
                ),
                "en_cours": w.prev not in alerts.IDLE if w.prev is not None else False,
            }
        return {
            **alerts.surveillance(),
            "modele": vision.model_ready(),
            "telechargement": model_dl,
            "live": live,
        }

    @app.post("/lab/api/surveillance", include_in_schema=False)
    def surveillance_set(body: SurvIn) -> dict[str, Any]:
        cur = alerts.surveillance()
        vals = {k: v for k, v in body.model_dump().items() if v is not None}
        if "sensibilite" in vals and not 0.5 <= vals["sensibilite"] <= 2:
            raise HTTPException(422, "sensibilité entre 0,5 et 2")
        config.save("surveillance", **{**cur, **vals})
        return alerts.surveillance()

    @app.get("/lab/api/alertes/telephone", include_in_schema=False)
    def phone_alerts_get() -> dict[str, Any]:
        return {"ntfy": alerts.ntfy_url()}

    @app.post("/lab/api/alertes/telephone", include_in_schema=False)
    async def phone_alerts_set(body: PhoneAlertIn) -> dict[str, Any]:
        """Phone alerts that work with the app closed, through the ntfy app (opt-in: leaves the house network).
        "on" makes an unguessable topic: anyone who knows it reads the alerts, so it is never reused.
        """
        if body.action == "on":
            config.save("alertes", ntfy=f"https://ntfy.sh/cc2-{uuid.uuid4().hex[:20]}")
        elif body.action == "off":
            config.save("alertes", ntfy="")
        elif body.action == "test":
            if not alerts.ntfy_url():
                raise HTTPException(409, "alertes téléphone désactivées")
            ok = await alerts.send_ntfy(
                {
                    "title": "Test de l'atelier",
                    "detail": "Les alertes arrivent bien sur ce téléphone.",
                    "level": "ok",
                }
            )
            if not ok:
                raise HTTPException(502, "ntfy injoignable : vérifie la connexion internet du PC")
        else:
            raise HTTPException(422, "action inconnue")
        return {"ntfy": alerts.ntfy_url()}

    @app.post("/lab/api/surveillance/modele", include_in_schema=False)
    def surveillance_model() -> dict[str, Any]:
        from . import vision

        if vision.model_ready() or model_dl["state"] == "running":
            return model_dl
        model_dl.update(state="running", done=0, total=0, error=None)

        def work() -> None:
            try:
                vision.download_model(lambda d, t: model_dl.update(done=d, total=t))
                model_dl["state"] = "done"
            except Exception as err:  # noqa: BLE001
                model_dl.update(state="error", error=str(err)[:200])

        threading.Thread(target=work, daemon=True).start()
        return model_dl

    @app.get("/lab/api/photos/{name}", include_in_schema=False)
    def photo(name: str) -> FileResponse:
        p = alerts.photos_dir() / Path(name).name
        if not p.is_file() or p.suffix != ".jpg":
            raise HTTPException(404, "Photo introuvable")
        return FileResponse(p, media_type="image/jpeg")

    added = app.router.routes[start:]  # ahead of the /lab static mount
    del app.router.routes[start:]
    app.router.routes[0:0] = added


def _install_ascii_upload(cls: Any) -> None:
    """Wrap ``cls.upload_file`` so the printer always gets an ASCII file name (launch.printer_name)."""
    _upload_file = cls.upload_file

    async def _upload_ascii(
        self: Any, path: str | Path, *, remote_name: str | None = None, **kwargs: Any
    ) -> str:
        sent: str = await _upload_file(
            self,
            path,
            remote_name=launch.printer_name(remote_name or Path(path).name),
            **kwargs,
        )
        return sent

    _upload_ascii._ascii_name = True  # type: ignore[attr-defined]
    cls.upload_file = _upload_ascii


def create_app(
    *,
    enable_control: bool = False,
    lan: bool = False,
    port: int = 0,
    https: bool = False,
    http_port: int = 0,
) -> FastAPI:
    cfg = config.load()
    p = cfg.printer
    import pycentauri.server as printer_server

    printer_server.RECONNECT_BACKOFF_MAX = (
        8.0  # printer switched on: found within seconds, not up to 30 s
    )
    # the printer's upload sends the file name in an HTTP header, which letters like 洋葱头宝宝 cannot
    # ride: every upload leaves with an ASCII name (launch.printer_name), never a pycentauri crash.
    # On the class, so a reconnection's fresh Printer keeps the fix.
    # CC2Printer has its own upload_file (it overrides Printer's): both are wrapped, each around its own.
    from pycentauri.cc2 import CC2Printer as _CC2Printer, Printer as _Printer

    for _cls in (_Printer, _CC2Printer):
        if "upload_file" in vars(_cls) and not getattr(_cls.upload_file, "_ascii_name", False):
            _install_ascii_upload(_cls)
    if not p.host or not p.access_code:
        raise SystemExit(
            "Imprimante non configurée: copie config.example.toml en config.toml "
            "(host + access_code)."
        )
    app = create_printer_app(
        p.host, enable_control=enable_control, mainboard_id=p.serial, access_code=p.access_code
    )
    config.MODELS_DIR.mkdir(exist_ok=True)
    from fastapi.middleware.gzip import GZipMiddleware

    app.add_middleware(CommandLog)
    app.add_middleware(
        GZipMiddleware, minimum_size=4096
    )  # G-code paths and previews compress ~2.5x
    app.add_middleware(SameOriginGuard)
    start_token = secrets.token_urlsafe(24)
    app.state.control = enable_control  # read before the printer connection exists (programme_set)
    app.add_middleware(StartToken, token=start_token)
    if lan:
        from . import access

        app.add_middleware(
            access.Gate, https_port=port if https else 0
        )  # outermost: nothing runs before the access check
    app.include_router(lab_router(cfg))
    app.mount("/lab", FreshStatic(directory=WEB, html=True), name="lab")

    # a model renamed or deleted while it was being read (the page asks for its colours, positions...
    # on opening it): "not found", not a server error nor "impossible to compute"
    from fastapi.exception_handlers import http_exception_handler
    from starlette.exceptions import HTTPException as StarletteHTTPException

    def _gone(request: Request, err: BaseException) -> bool:
        name = request.path_params.get("name")
        return (
            isinstance(err, FileNotFoundError)
            and bool(name)
            and not (config.MODELS_DIR / Path(name).name).exists()
        )

    @app.exception_handler(FileNotFoundError)
    async def model_gone(request: Request, err: FileNotFoundError) -> Response:
        if _gone(request, err):
            return JSONResponse(
                {"detail": f"modèle introuvable: {request.path_params['name']}"}, status_code=404
            )
        raise err

    @app.exception_handler(StarletteHTTPException)
    async def model_gone_422(request: Request, err: StarletteHTTPException) -> Response:
        if err.status_code == 422 and _gone(request, err.__cause__):
            return JSONResponse(
                {"detail": f"modèle introuvable: {request.path_params['name']}"}, status_code=404
            )
        return await http_exception_handler(request, err)

    # our shell replaces pycentauri's "/" -> "/ui/" redirect
    @app.get("/", include_in_schema=False)
    def home() -> RedirectResponse:
        return RedirectResponse("/lab/", status_code=307)

    home_route = app.router.routes.pop()
    app.router.routes.insert(0, home_route)

    @app.get("/lab/api/context", include_in_schema=False)
    def context(request: Request) -> dict[str, Any]:
        from .access import is_local

        return {
            "control": enable_control,
            "jeton": start_token,  # for X-CC2-Jeton on /print/start (see StartToken)
            "host": p.host,
            "lan": lan,
            "local": is_local(request.client.host if request.client else None),
        }

    app.router.routes.insert(0, app.router.routes.pop())
    _add_alerts(app)
    if lan:  # alerts can link back to the workshop (ntfy "Faire le bilan")
        from . import alerts

        alerts.APP.update(https=https, port=port)

    @app.get("/lab/api/phone", include_in_schema=False)
    def phone() -> dict[str, Any]:
        """Address to open on the phone, with a QR code (only when the workshop is open to the network)."""
        if not lan:
            return {"lan": False}
        import io

        import qrcode
        import qrcode.image.svg

        from . import access

        def qr(text: str) -> str:
            buf = io.BytesIO()
            qrcode.make(text, image_factory=qrcode.image.svg.SvgPathImage, border=2).save(buf)
            return buf.getvalue().decode()

        ip = access.lan_ip()
        local = f"{'https' if https else 'http'}://{ip}:{port}/lab/"
        # with Tailscale the phone installs the app from this PC's Tailscale name: the same app at home and away
        ts = access.tailscale()
        host = (ts["name"] or ts["ip"]) if ts else ip
        url = f"{'https' if https else 'http'}://{host}:{port}/lab/"
        out: dict[str, Any] = {
            "lan": True,
            "url": url,
            "qr": qr(url),
            "https": https,
            "tailscale": bool(ts),
            "local_url": local,
        }
        if https:
            out["ca_url"] = f"http://{host}:{http_port}/lab/ca.crt"
            out["ca_qr"] = qr(out["ca_url"])
        return out

    app.router.routes.insert(0, app.router.routes.pop())

    @app.get("/lab/ca.crt", include_in_schema=False)
    def ca_cert() -> Response:
        """Public certificate of the workshop's local authority, to install once on the phone."""
        if not https:
            raise HTTPException(404, "HTTPS non activé")
        from . import certs

        return Response(
            certs.ca_pem(),
            media_type="application/x-x509-ca-cert",
            headers={"Content-Disposition": 'attachment; filename="atelier-cc2.crt"'},
        )

    app.router.routes.insert(0, app.router.routes.pop())
    return app

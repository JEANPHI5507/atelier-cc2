"""Atelier commands for the terminal (and for Jarvis): the print queue, start a file on chosen spools, start the next one.

    cc2 file                          the queue
    cc2 file ajoute <fichier>...      add at the end (or --position N)
    cc2 file retire <n|nom>           remove
    cc2 file deplace <n> <position>   move
    cc2 --control lancer <fichier> [--bobine 3 | --bobine 0:3,1:2] [--essai]
    cc2 --control suivant [--bobine ...] [--essai]

A file is a G-code of models/: its full name, or a piece of it that names one file only
("demi-cuve"). Spools are the CANVAS tray numbers `cc2 canvas` prints.
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from typing import Annotated, Any, cast

import typer

from . import config, launch, spools

QUEUE = "queue.json"

file_app = typer.Typer(
    help="File d'attente de l'atelier (models/.queue.json).", invoke_without_command=True
)


# --- queue -----------------------------------------------------------------------------------


def _qpath() -> Path:
    return config.MODELS_DIR / f".{QUEUE}"


def queue() -> list[str]:
    try:
        q = json.loads(_qpath().read_text())
    except (OSError, ValueError):
        return []
    return [str(f) for f in q] if isinstance(q, list) else []


def save_queue(q: list[str]) -> None:
    config.write_atomic(_qpath(), json.dumps(q, ensure_ascii=False))


def find(ref: str, among: list[str] | None = None) -> str:
    """The G-code a reference names: an exact name or path, else the only file whose name contains it."""
    p = Path(ref)
    if p.suffix == ".gcode" and p.is_file() and p.parent.resolve() == config.MODELS_DIR.resolve():
        return p.name
    if (config.MODELS_DIR / p.name).is_file():
        return p.name
    names = (
        among if among is not None else sorted(f.name for f in config.MODELS_DIR.glob("*.gcode"))
    )
    hits = [n for n in names if ref.lower() in n.lower()]
    if len(hits) == 1:
        return hits[0]
    if not hits:
        raise typer.BadParameter(f"aucun G-code ne correspond à « {ref} »")
    raise typer.BadParameter(
        f"« {ref} » correspond à {len(hits)} fichiers : " + " | ".join(hits[:8])
    )


def _show(q: list[str]) -> None:
    if not q:
        typer.echo("file d'attente vide")
        return
    for i, f in enumerate(q, 1):
        cols = (
            launch.gcode_colours(config.MODELS_DIR / f) if (config.MODELS_DIR / f).is_file() else []
        )
        c = " + ".join(f"T{t['t']} {t['colour']}" for t in cols) or "fichier absent !"
        typer.echo(f"{i:2d}. {f}   [{c}]")


@file_app.callback()
def file_voir(ctx: typer.Context) -> None:
    """Sans sous-commande : affiche la file."""
    if ctx.invoked_subcommand is None:
        _show(queue())


@file_app.command("ajoute")
def file_ajoute(
    fichiers: list[str],
    position: Annotated[
        int, typer.Option(help="Place dans la file (1 = en tête). 0 = à la fin.")
    ] = 0,
) -> None:
    """Ajoute des G-code de models/ à la file."""
    q = queue()
    new = [find(f) for f in fichiers]
    new = [n for n in new if n not in q]
    at = len(q) if position <= 0 else min(position - 1, len(q))
    q[at:at] = new
    save_queue(q)
    _show(q)


def _index(q: list[str], ref: str) -> int:
    if ref.isdigit():
        i = int(ref) - 1
        if not 0 <= i < len(q):
            raise typer.BadParameter(f"la file a {len(q)} fichiers")
        return i
    return q.index(find(ref, q))


@file_app.command("retire")
def file_retire(ref: str) -> None:
    """Retire un fichier de la file (numéro ou morceau du nom)."""
    q = queue()
    q.pop(_index(q, ref))
    save_queue(q)
    _show(q)


@file_app.command("deplace")
def file_deplace(ref: str, position: int) -> None:
    """Déplace un fichier à une autre place de la file (1 = en tête)."""
    q = queue()
    f = q.pop(_index(q, ref))
    q.insert(max(0, min(position - 1, len(q))), f)
    save_queue(q)
    _show(q)


# --- start a print ---------------------------------------------------------------------------


def _slot_map(arg: str | None, tools: list[dict[str, Any]]) -> list[dict[str, int]] | None:
    """--bobine 3 (one colour) or 0:3,1:2 (tool:tray)."""
    if not arg:
        return None
    out = []
    for part in arg.split(","):
        part = part.strip()
        t, _, tray = part.rpartition(":")
        if not t:
            if len(tools) > 1:
                raise typer.BadParameter(
                    "fichier à plusieurs couleurs : donne --bobine T:bobine,… (ex. 0:3,1:2)"
                )
            t = "0"
        out.append({"t": int(t), "tray_id": int(tray)})
    return out


# ⚠ ~/jarvis/bin/lancer-sur (la porte de Jarvis : PLA/PETG direct, le reste confirmé sur le téléphone) appelle
# _start et _slot_map directement. Changer leur signature casse lancer-sur : le test
# test_lancer_sur_depend_de_start la surveille, mets lancer_sur.py à jour en même temps.
async def _start(name: str, bobine: str | None, essai: bool) -> None:
    from pycentauri.connect import connect_auto

    path = config.MODELS_DIR / name
    p = await connect_auto(
        os.environ["PYCENTAURI_HOST"],
        enable_control=True,
        access_code=os.environ.get("PYCENTAURI_ACCESS_CODE"),
    )
    try:
        from .alerts import IDLE

        st = None
        for essai_n in range(3):  # l'imprimante se tait parfois quelques secondes : on réessaie
            try:
                st = await asyncio.wait_for(p.status(), 20)
                break
            except Exception as err:  # noqa: BLE001
                if essai_n == 2:
                    raise typer.BadParameter(
                        "l'imprimante ne répond pas (elle est peut-être occupée à charger un filament) : "
                        "rien lancé, réessaie dans une minute"
                    ) from err
        assert st is not None
        if (st.print_status or 0) not in IDLE:
            occ = (
                f"l'imprimante est occupée (print_status={st.print_status}, "
                f"{st.print_info.filename if st.print_info else '?'})"
            )
            if not essai:
                raise typer.BadParameter(occ + " : rien lancé")
            typer.echo(f"⚠ {occ}")
        canvas = None
        for essai_n in range(3):
            try:
                canvas = (await asyncio.wait_for(p.canvas_status(), 20)).raw
                break
            except Exception as err:  # noqa: BLE001
                if essai_n == 2:
                    raise typer.BadParameter(
                        "le CANVAS ne répond pas : rien lancé, réessaie dans une minute"
                    ) from err
        pl = launch.plan(path, canvas)
        trays = {t["tray_id"]: t for t in pl["trays"]}
        smap = _slot_map(bobine, pl["tools"])
        if smap is None:
            if any(m["far"] for m in pl["slot_map"]) or len(pl["slot_map"]) < len(pl["tools"]):
                raise typer.BadParameter(
                    "aucune bobine chargée n'a la couleur du fichier : choisis avec --bobine"
                )
            smap = [{"t": m["t"], "tray_id": m["tray_id"]} for m in pl["slot_map"]]
        loaded = {int(t["tray_id"]) for t in spools.loaded(canvas)}
        for m in smap:
            if m["tray_id"] not in loaded:
                raise typer.BadParameter(
                    f"la bobine {m['tray_id']} n'est pas chargée dans le CANVAS"
                )
        typer.echo(f"fichier : {name}")
        for m in smap:
            tool: dict[str, Any] = next((t for t in pl["tools"] if t["t"] == m["t"]), {})
            tr = trays.get(m["tray_id"], {})
            typer.echo(
                f"  T{m['t']} {tool.get('colour', '?')} ({tool.get('m', '?')} m)  →  bobine {m['tray_id']} "
                f"{tr.get('colour', '?')} {tr.get('name') or ''}"
            )
        for w in pl.get("warnings", []):
            typer.echo(f"  ⚠ {w}")
        if essai:
            typer.echo("essai : rien envoyé")
            return
        remote = launch.printer_name(name)
        await p.upload_file(path, remote_name=remote)
        typer.echo(f"✔ envoyé : {remote}")
        payload = launch.params(remote, {}, smap, canvas_id=pl["canvas_id"])
        await cast("Any", p)._cc2_request(1020, payload, timeout=30)
        typer.echo("✔ impression lancée")
    finally:
        await p.close()
    q = queue()
    if name in q:
        q.remove(name)
        save_queue(q)
        typer.echo(f"retiré de la file ({len(q)} restants)")


def _need_control() -> None:
    if not os.environ.get("PYCENTAURI_ENABLE_CONTROL"):
        raise typer.BadParameter("commande qui modifie l'imprimante : tape cc2 --control …")


Bobine = Annotated[
    str | None,
    typer.Option(help="Bobine(s) du CANVAS : 3, ou 0:3,1:2 pour un multicolore (outil:bobine)."),
]
Essai = Annotated[
    bool, typer.Option("--essai", help="Montre ce qui serait lancé, sans rien envoyer.")
]


def lancer(fichier: str, bobine: Bobine = None, essai: Essai = False) -> None:
    """Envoie un G-code de models/ et lance l'impression sur les bobines choisies."""
    if not essai:
        _need_control()
    asyncio.run(_start(find(fichier), bobine, essai))


def suivant(bobine: Bobine = None, essai: Essai = False) -> None:
    """Lance le premier fichier de la file d'attente."""
    q = queue()
    if not q:
        raise typer.BadParameter("file d'attente vide")
    if not essai:
        _need_control()
    asyncio.run(_start(q[0], bobine, essai))


def register(app: typer.Typer) -> None:
    app.add_typer(file_app, name="file")
    app.command("lancer")(lancer)
    app.command("suivant")(suivant)

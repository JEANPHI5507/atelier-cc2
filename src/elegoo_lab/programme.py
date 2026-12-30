"""« Lancer à… » : une impression programmée, démarrée par l'atelier à l'heure dite.

Un seul lancement programmé à la fois (la CC2 n'imprime qu'une pièce). Il est gardé dans
``models/.programme.json`` : il tient si le service redémarre. À l'heure dite, l'atelier vérifie avant de
lancer, et ne lance pas (en prévenant, téléphone compris) si :

- l'heure est passée depuis plus de ``RETARD_MAX_S`` (service arrêté entre-temps : la pièce finirait trop tard),
- l'imprimante n'est pas au repos ou ne répond pas,
- le fichier a disparu ou changé depuis la programmation,
- la caméra ne voit pas un plateau vide (« occupé » ou « inconnu » : dans le doute, on ne lance pas).

Options de nuit : mode silencieux (la CC2 ne prend un mode de vitesse que pendant l'impression : envoyé quand
elle imprime vraiment, après chauffe et nivellement) et lumière éteinte (éteinte au départ et quand
l'impression commence ; le veilleur ne la rallume pas pour la caméra, voir ``lumiere_eteinte``).

Puis il envoie le fichier et le lance par le même chemin que la fenêtre de lancement (``app.demarrer``).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import secrets
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

from . import config

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

log = logging.getLogger(__name__)

TICK_S = 15.0
OPTIONS = ("silencieux", "lumiere_eteinte")
NUIT_DELAI_S = 45 * 60  # heating, levelling, colour loading: the print really starts within this
NUIT_PAS_S = 20.0
IMPRESSION = 13  # print_status while it prints (the CC2 takes a speed mode only then)
RETARD_MAX_S = 30 * 60
AVANCE_MAX_S = 7 * 86400
FICHIER = ".programme.json"


def _path() -> Path:
    return config.MODELS_DIR / FICHIER


def _empreinte(path: Path) -> str:
    st = path.stat()
    return f"{st.st_size}-{st.st_mtime_ns}"


def lire() -> dict[str, Any]:
    """{"prevu": {...} | None, "dernier": {...} | None}."""
    d = config.read_json(_path(), {})
    return {"prevu": d.get("prevu"), "dernier": d.get("dernier")}


def _ecrire(d: dict[str, Any]) -> None:
    config.write_atomic(_path(), json.dumps(d, ensure_ascii=False))


def programmer(
    filename: str,
    at: float,
    launch: dict[str, Any],
    now: float | None = None,
    options: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Programme ``filename`` (un G-code de la bibliothèque) pour ``at`` (époque, s). Remplace l'éventuel précédent."""
    now = time.time() if now is None else now
    name = Path(filename).name
    path = config.MODELS_DIR / name
    if path.suffix.lower() != ".gcode" or not path.is_file():
        raise ValueError("seul un fichier tranché (G-code) de la bibliothèque peut être programmé")
    if at < now + 60:
        raise ValueError("l'heure de départ doit être dans plus d'une minute")
    if at > now + AVANCE_MAX_S:
        raise ValueError("7 jours au plus à l'avance")
    prevu = {
        "id": secrets.token_hex(5),
        "filename": name,
        "at": int(at),
        "cree": int(now),
        "empreinte": _empreinte(path),
        "launch": {**launch, "filename": name, "remember": False},
        # night settings, applied once it really prints (reglages_nuit)
        "options": {k: bool((options or {}).get(k)) for k in OPTIONS},
    }
    d = lire()
    d["prevu"] = prevu
    _ecrire(d)
    return prevu


def annuler(raison: str = "annulé") -> dict[str, Any] | None:
    d = lire()
    prevu: dict[str, Any] | None = d.get("prevu")
    if prevu:
        d["prevu"] = None
        d["dernier"] = {**prevu, "etat": "annule", "raison": raison, "t": int(time.time())}
        _ecrire(d)
    return prevu


def _fin(prevu: dict[str, Any], etat: str, raison: str) -> None:
    d = lire()
    if (d.get("prevu") or {}).get("id") == prevu["id"]:
        d["prevu"] = None
    d["dernier"] = {**prevu, "etat": etat, "raison": raison, "t": int(time.time())}
    _ecrire(d)


async def tenter(
    prevu: dict[str, Any],
    *,
    au_repos: Callable[[], Awaitable[bool]],
    plateau: Callable[[], Awaitable[str]],
    envoyer: Callable[[Path], Awaitable[Any]],
    lancer: Callable[[dict[str, Any]], Awaitable[Any]],
    prevenir: Callable[[str, str], Any],
    apres: Callable[[dict[str, Any]], Any] | None = None,
    now: float | None = None,
) -> str:
    """One attempt at the scheduled start; returns "lance" or the reason it was not started."""
    now = time.time() if now is None else now
    nom = prevu["filename"]

    def refus(raison: str) -> str:
        _fin(prevu, "refuse", raison)
        prevenir("refus", f"{nom} : pas lancé, {raison}.")
        return raison

    if now - prevu["at"] > RETARD_MAX_S:
        return refus(
            f"l'heure prévue ({time.strftime('%H:%M', time.localtime(prevu['at']))}) est passée depuis plus de 30 min"
        )
    path = config.MODELS_DIR / nom
    if not path.is_file():
        return refus("le fichier n'est plus dans la bibliothèque")
    if _empreinte(path) != prevu.get("empreinte"):
        return refus("le fichier a changé depuis la programmation (retranché ?)")
    try:
        if not await au_repos():
            return refus("l'imprimante n'est pas au repos")
    except Exception as err:  # noqa: BLE001
        return refus(f"l'imprimante ne répond pas ({type(err).__name__})")
    try:
        etat = await plateau()
    except Exception as err:  # noqa: BLE001
        etat = f"inconnu ({type(err).__name__})"
    if etat != "vide":
        return refus(
            "il semble rester quelque chose sur le plateau"
            if etat == "occupe"
            else "la caméra n'a pas pu confirmer que le plateau est vide"
        )
    try:
        await envoyer(path)
        await lancer(prevu["launch"])
    except Exception as err:  # noqa: BLE001
        # HTTPException from demarrer carries the printer's words
        detail = getattr(err, "detail", None) or str(err) or type(err).__name__
        return refus(f"le lancement a échoué : {detail}")
    _fin(prevu, "lance", "lancé à l'heure prévue")
    opts = prevu.get("options") or {}
    en_plus = [
        m
        for k, m in (("silencieux", "mode silencieux"), ("lumiere_eteinte", "lumière éteinte"))
        if opts.get(k)
    ]
    prevenir(
        "lance",
        f"{nom} lancé à {time.strftime('%H:%M', time.localtime(now))} comme prévu"
        + (f" ({' et '.join(en_plus)} dès que l'impression commence)" if en_plus else "")
        + ".",
    )
    if apres is not None and en_plus:
        apres(opts)
    return "lance"


def lumiere_eteinte(filename: str | None, now: float | None = None) -> bool:
    """The print in progress was started by « Lancer à… » with the light off: the watcher leaves it off."""
    now = time.time() if now is None else now
    d = lire().get("dernier") or {}
    return bool(
        filename
        and d.get("etat") == "lance"
        and (d.get("options") or {}).get("lumiere_eteinte")
        and Path(filename).name == d.get("filename")
        and now - d.get("t", 0) < 3 * 86400
    )


async def reglages_nuit(
    opts: dict[str, Any],
    *,
    statut: Callable[[], Awaitable[int]],
    vitesse: Callable[[str], Awaitable[Any]],
    lumiere: Callable[[bool], Awaitable[Any]],
    dire: Callable[[str], Any],
    delai: float = NUIT_DELAI_S,
    pas: float = NUIT_PAS_S,
) -> bool:
    """Once the scheduled print really prints: silent speed, light off. True when everything asked was applied."""
    from .alerts import IDLE

    if opts.get("lumiere_eteinte"):  # at once too: no light while it heats and levels
        with contextlib.suppress(Exception):
            await lumiere(False)
    t0 = time.monotonic()
    while time.monotonic() - t0 < delai:
        await asyncio.sleep(pas)
        try:
            ps = await statut()
        except Exception as e:  # noqa: BLE001 - the printer is busy loading filament: next time
            log.debug("réglages de nuit : statut indisponible (%s)", e)
            continue
        if ps in IDLE and time.monotonic() - t0 > 180:
            dire("Réglages de nuit abandonnés : l'impression s'est arrêtée avant de commencer.")
            return False
        if ps != IMPRESSION:
            continue
        try:
            if opts.get("silencieux"):
                await vitesse("silent")
            if opts.get("lumiere_eteinte"):
                await lumiere(False)
        except Exception as e:  # noqa: BLE001 - refused: try again at the next step
            log.debug("réglages de nuit : refusés (%s), nouvel essai", e)
            continue
        dire(
            "Réglages de nuit appliqués : "
            + " et ".join(
                m
                for k, m in (
                    ("silencieux", "mode silencieux"),
                    ("lumiere_eteinte", "lumière éteinte"),
                )
                if opts.get(k)
            )
            + "."
        )
        return True
    dire("Réglages de nuit non appliqués : l'impression n'a pas commencé dans les 45 min.")
    return False


async def boucle(app: Any) -> None:
    """Background task (app lifespan): start the scheduled print when its time comes."""
    from . import alerts, bedcheck
    from .app import LaunchIn, demarrer, plate_photo

    mgr = app.state.manager

    async def au_repos() -> bool:
        w = getattr(app.state, "watcher", None)
        if w is not None and w.prev is not None:
            return bool(w.prev in alerts.IDLE)
        st = await asyncio.wait_for(mgr.printer.status(), 20)
        return (st.print_status or 0) in alerts.IDLE

    async def plateau() -> str:
        return str(bedcheck.check(await plate_photo(app)).get("etat", "inconnu"))

    async def envoyer(path: Path) -> None:
        from . import launch

        await mgr.printer.upload_file(path, remote_name=launch.printer_name(path.name))

    async def lancer(body: dict[str, Any]) -> None:
        await demarrer(app, LaunchIn(**body))
        with contextlib.suppress(Exception):  # it was waiting in the queue: it is printing now
            q = json.loads((config.MODELS_DIR / ".queue.json").read_text())
            if body["filename"] in q:
                q.remove(body["filename"])
                config.write_atomic(
                    config.MODELS_DIR / ".queue.json", json.dumps(q, ensure_ascii=False)
                )

    def prevenir(kind: str, detail: str) -> None:
        w = getattr(app.state, "watcher", None)
        if w is not None:
            w.emit("programme_lance" if kind == "lance" else "programme_refus", detail)
        else:
            log.warning(detail)

    async def statut() -> int:
        st = await asyncio.wait_for(mgr.printer.status(), 20)
        return int(st.print_status or 0)

    def dire(texte: str) -> None:
        w = getattr(app.state, "watcher", None)
        if w is not None:
            w.say(texte, "alerte")
        log.info(texte)

    def apres(opts: dict[str, Any]) -> None:
        app.state.reglages_nuit = asyncio.create_task(  # kept: a bare task may be collected
            reglages_nuit(
                opts,
                statut=statut,
                vitesse=lambda mode: asyncio.wait_for(mgr.printer.set_print_speed(mode), 20),
                lumiere=lambda on: asyncio.wait_for(mgr.printer.set_light(on), 20),
                dire=dire,
            ),
            name="cc2-reglages-nuit",
        )

    while True:
        await asyncio.sleep(TICK_S)
        prevu = lire().get("prevu")
        if not prevu or time.time() < prevu["at"]:
            continue
        if not getattr(mgr, "enable_control", False):
            _fin(prevu, "refuse", "atelier en lecture seule")
            prevenir("refus", f"{prevu['filename']} : pas lancé, l'atelier est en lecture seule.")
            continue
        try:
            await tenter(
                prevu,
                au_repos=au_repos,
                plateau=plateau,
                envoyer=envoyer,
                lancer=lancer,
                prevenir=prevenir,
                apres=apres,
            )
        except Exception:  # noqa: BLE001 - the loop must survive anything
            log.exception("lancement programmé")

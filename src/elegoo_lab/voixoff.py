"""A voice-over and captions for the Shorts, from Mistral's Voxtral through the vibe CLI's sign-in.

The workshop holds no Mistral key: ``vibe_audio_helper.py`` runs with vibe's own Python (found from
the ``vibe`` launcher's first line), takes the credential vibe keeps, and hands back only audio or
JSON. The voice is billed on the Mistral account like vibe's own voice mode; a voice already made
for the same text is reused (see short.py).
"""

from __future__ import annotations

import json
import re
import subprocess
import time
from pathlib import Path
from typing import Any

HELPER = Path(__file__).with_name("vibe_audio_helper.py")
VOIX = "fr_marie_excited"  # [short] voix in config.toml
TIMEOUT_S = 120
_voices: dict[str, Any] = {}  # {"at": time, "list": [...]}


class VoixError(RuntimeError):
    pass


def vibe_python() -> str | None:
    """The Python vibe runs on: the interpreter named on its launcher's first line (uv tool install)."""
    from . import assistant

    binary = assistant.cli_bin()
    if not binary:
        return None
    try:
        with open(binary, "rb") as f:
            first = f.readline(300).decode(errors="ignore")
    except OSError:
        return None
    m = re.match(r"#!\s*(\S+python[\d.]*)\s*$", first.strip())
    return m.group(1) if m and Path(m.group(1)).is_file() else None


def _run(args: list[str], stdin: str | None = None) -> str:
    py = vibe_python()
    if not py:
        raise VoixError("le CLI vibe est introuvable (il faut vibe installé avec uv)")
    try:
        r = subprocess.run(  # noqa: S603 — vibe's own interpreter, our own script
            [py, str(HELPER), *args], input=stdin, capture_output=True, text=True, timeout=TIMEOUT_S
        )
    except subprocess.TimeoutExpired as err:
        raise VoixError("l'API audio de Mistral n'a pas répondu à temps") from err
    if r.returncode:
        lines = [x for x in r.stderr.strip().splitlines() if x.strip()]
        raise VoixError(lines[-1][:300] if lines else f"erreur {r.returncode}")
    return r.stdout


def voices() -> list[dict[str, Any]]:
    """The French voices (slug, nom, genre, tons), asked once an hour."""
    if _voices.get("list") and time.time() - _voices["at"] < 3600:
        return list(_voices["list"])
    got = json.loads(_run(["voix"]) or "[]")
    _voices.update(at=time.time(), list=got)
    return list(got)


def parler(text: str, voice: str, dest: Path) -> None:
    _run(["parler", voice, str(dest)], stdin=text)
    if not dest.is_file() or dest.stat().st_size < 500:
        raise VoixError("la voix off est revenue vide")


def transcrire(audio: Path) -> list[dict[str, Any]]:
    """The words said in an audio file, each with its start and end in seconds."""
    return list(json.loads(_run(["transcrire", str(audio)]) or "[]"))


def captions(
    words: list[dict[str, Any]], offset: float = 0.0, until: float | None = None
) -> list[tuple[str, float, float]]:
    """Words grouped as a Short shows them: three at most, a pause or punctuation starts a new group.
    Each group stays until the next one starts (not past ``until``)."""
    groups: list[list[dict[str, Any]]] = []
    for w in words:
        g = groups[-1] if groups else None
        if (
            g is None
            or len(g) >= 3
            or len(" ".join(x["t"] for x in g) + " " + w["t"]) > 18
            or re.search(r"[.,!?;:…]$", g[-1]["t"])
            or w["a"] - g[-1]["b"] > 0.6
        ):
            groups.append([w])
        else:
            g.append(w)
    out = []
    for i, g in enumerate(groups):
        a = g[0]["a"] + offset
        b = g[-1]["b"] + offset + 0.35
        if i + 1 < len(groups):
            b = min(b, groups[i + 1][0]["a"] + offset)
        if until is not None:
            b = min(b, until)
        b = max(b, a + 0.3)
        text = " ".join(x["t"] for x in g).strip()
        if text:
            out.append((text, round(a, 3), round(b, 3)))
    return out

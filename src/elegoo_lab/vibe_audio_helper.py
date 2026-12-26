# mypy: ignore-errors
"""Mistral's voice (Voxtral) through the vibe CLI's own sign-in: run with VIBE's Python, never imported.

The workshop has no Mistral key: vibe keeps it (or its sign-in token) in the system keyring. This script runs
inside vibe's environment, asks vibe for the request headers, and calls the audio API; the workshop only
gets the result (an audio file, JSON on stdout), never the credential.

    python vibe_audio_helper.py voix                              -> JSON list of the French voices
    python vibe_audio_helper.py parler VOICE OUT.mp3 < text       -> OUT.mp3
    python vibe_audio_helper.py transcrire AUDIO                  -> JSON words [{"t": text, "a": start, "b": end}]

Errors: one French line on stderr, exit code 2 (no sign-in) or 1 (the API refused).
"""

from __future__ import annotations

import asyncio
import base64
import json
import sys

BASE = "https://api.mistral.ai"
TTS_MODEL = "voxtral-mini-tts-latest"
STT_MODEL = "voxtral-mini-latest"


async def _headers() -> dict[str, str]:
    try:
        from vibe.app_server._credential_selection import cli_process_credentials
        from vibe.core.platform_auth import PlatformCredentialRequired
        from vibe.core.platform_auth._mistral import resolve_snapshot
    except ImportError as err:  # vibe changed its insides
        print(f"cette version de vibe n'expose plus ses identifiants ({err.name})", file=sys.stderr)
        sys.exit(2)
    snap = await resolve_snapshot(cli_process_credentials("MISTRAL_API_KEY"), BASE)
    if isinstance(snap, PlatformCredentialRequired):
        print("vibe n'est pas connecté : lance « vibe » une fois dans un terminal", file=sys.stderr)
        sys.exit(2)
    return dict(snap.headers)


def _fail(r) -> None:
    if r.status_code >= 400:
        print(f"l'API audio de Mistral refuse ({r.status_code}) : {r.text[:200]}", file=sys.stderr)
        sys.exit(1)


async def main(argv: list[str]) -> None:
    import httpx

    h = await _headers()
    async with httpx.AsyncClient(timeout=120) as c:
        if argv[0] == "voix":
            out = []
            for page in range(20):
                r = await c.get(
                    BASE + "/v1/audio/voices",
                    headers=h,
                    params={"limit": 100, "offset": page * 100},
                )
                _fail(r)
                items = r.json().get("items", [])
                out += [
                    {
                        "slug": v.get("slug"),
                        "nom": v.get("name"),
                        "genre": v.get("gender"),
                        "tons": v.get("tags") or [],
                    }
                    for v in items
                    if any(str(lang).lower().startswith("fr") for lang in v.get("languages") or [])
                ]
                if len(items) < 100:
                    break
            print(json.dumps(out, ensure_ascii=False))
        elif argv[0] == "parler":
            voice, dest = argv[1], argv[2]
            text = sys.stdin.read().strip()
            r = await c.post(
                BASE + "/v1/audio/speech",
                headers=h,
                json={
                    "model": TTS_MODEL,
                    "input": text,
                    "voice_id": voice,
                    "response_format": "mp3",
                },
            )
            _fail(r)
            with open(dest, "wb") as f:
                f.write(base64.b64decode(r.json()["audio_data"]))
        elif argv[0] == "transcrire":
            with open(argv[1], "rb") as f:
                r = await c.post(
                    BASE + "/v1/audio/transcriptions",
                    headers=h,
                    files={"file": ("audio.mp3", f, "audio/mpeg")},
                    data={"model": STT_MODEL, "language": "fr", "timestamp_granularities": "word"},
                )
            _fail(r)
            words = [
                {"t": s["text"].strip(), "a": float(s["start"]), "b": float(s["end"])}
                for s in r.json().get("segments", [])
                if str(s.get("text", "")).strip()
            ]
            print(json.dumps(words, ensure_ascii=False))
        else:
            print(f"commande inconnue : {argv[0]}", file=sys.stderr)
            sys.exit(1)


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1:]))

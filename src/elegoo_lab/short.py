"""A YouTube Short from a gallery entry: vertical 1080x1920, about 20 s, ready to post.

The printer's camera films in 16:9 and a timelapse may last half a second: each picture is set in the
middle of a blurred copy of itself (the usual vertical framing), the timelapse is slowed or sped up to
last between TL_MIN and TL_MAX seconds, and the texts go above and below the picture, clear of the
buttons YouTube draws on the right and at the bottom.

    the finished part (hook) -> [your clip: the request] -> the timelapse -> [your clip: the part in hand] -> end card

The two clips are optional: filmed on a phone, they are sent from the gallery and kept in the entry's
folder (clip_debut.mp4, clip_fin.mp4); their sound is kept, the rest is silent (YouTube adds music).
"""

from __future__ import annotations

import contextlib
import json
import re
import shutil
import subprocess
import tempfile
import textwrap
from pathlib import Path
from typing import Any

from . import config, gallery

W, H, FPS = 1080, 1920, 30
HOOK, END = 2.5, 3.0  # seconds on the finished part, at the start and at the end
TL_MIN, TL_MAX = 6.0, 14.0  # the timelapse is stretched or squeezed into this
CLIP_MAX = 15.0  # a clip of yours is cut beyond this
CLIPS = ("debut", "fin")
OUT = "short.mp4"
DARK = 30  # mean grey (0-255) under which a picture reads as black on a phone
TEXTS = (
    "titre",
    "accroche",
    "demande",
    "fin",
    "voix",
)  # what the user may rewrite ("voix": the voice-over, "" = none)
MODELE = "mistral-5-flash"  # the vibe model that writes the texts ([short] modele in config.toml): fast, sees pictures


class ShortError(RuntimeError):
    pass


def titre(fichier: str) -> str:
    """ "baby+shower+toppers_plateau1_canvas_0.20mm_PLA.gcode" -> "baby shower toppers" (as nice() in core.js, no layer height)."""
    import re

    m = re.match(r"^(.*?)(?:_canvas)?_\d+(?:\.\d+)?mm_.*\.gcode$", fichier, re.I)
    base = m.group(1) if m else Path(fichier).stem
    base = re.sub(r"^\d{8}-\d{6}_", "", base)
    base = re.sub(r"_plateau\d+$", "", base)
    return " ".join(base.replace("_", " ").replace("+", " ").split()) or "Impression"


def duree(s: float) -> str:
    """4397 -> "1 h 13 min", 3600 -> "1 h", 2520 -> "42 min", 40 -> "40 s"."""
    s = int(round(s))
    if s < 60:
        return f"{s} s"
    h, m = divmod(s // 60, 60)
    return (f"{h} h {m:02d} min" if m else f"{h} h") if h else f"{m} min"


def _num(x: float, digits: int = 1) -> str:
    return f"{x:.{digits}f}".rstrip("0").rstrip(".").replace(".", ",")


def defaults(meta: dict[str, Any]) -> dict[str, str]:
    t = titre(meta.get("fichier", ""))
    d = meta.get("duree_s")
    return {
        "titre": t[:1].upper() + t[1:],
        "accroche": f"Imprimé en {duree(d)}" if d else "Imprimé en 3D",
        "demande": "Le projet",
        "fin": "Imprimé sur mon Elegoo CC2\nTu en penses quoi ?",
        "voix": "",  # no voice-over until one is written (by you or by « Écrire avec l'IA »)
    }


def fabrication(fichier: str) -> dict[str, str]:
    """What the sliced file's name tells: "…_0.20mm_PLA_Silk_Noel-PLA.gcode" -> 0,20 mm, PLA Silk."""
    m = re.search(r"_(\d+(?:\.\d+)?)mm_([A-Za-z]+)(?:_([A-Za-z]+))?", fichier)
    if not m:
        return {}
    out = {"couche": m.group(1).replace(".", ",") + " mm"}
    mat = m.group(2).upper()
    if mat in ("PLA", "PETG", "ABS", "ASA", "TPU", "PA", "PC"):
        extra = m.group(3) or ""
        out["matiere"] = mat + (
            f" {extra}"
            if extra.lower() in ("silk", "matte", "mat", "cf", "hf", "wood", "glow")
            else ""
        )
    return out


def youtube(meta: dict[str, Any], textes: dict[str, str]) -> dict[str, str]:
    """A title (under 100 characters) and a description to paste when posting."""
    ia = meta.get("short_youtube")
    if isinstance(ia, dict) and ia.get("titre") and ia.get("description"):
        return {"titre": str(ia["titre"])[:100], "description": str(ia["description"])[:4000]}
    t = textes["titre"]
    d = meta.get("duree_s")
    title = f"{t} imprimé en 3D" + (f" en {duree(d)}" if d else "")
    f = fabrication(meta.get("fichier", ""))
    lines = [
        f"{t}, imprimé sur une Elegoo Centauri Carbon 2"
        + (f" en {f['matiere']}" if f.get("matiere") else "")
        + (f", couches de {f['couche']}" if f.get("couche") else "")
        + "."
    ]
    if d:
        lines.append(f"⏱ {duree(d)} d'impression")
    if meta.get("g"):
        lines.append(
            f"🧵 {_num(meta['g'])} g de filament"
            + (f" · {_num(meta['eur'], 2)} €" if meta.get("eur") else "")
        )
    lines += ["", "#Shorts #impression3d #3Dprinting #Elegoo #CentauriCarbon2"]
    return {"titre": title[:100], "description": "\n".join(lines)}


# --- ffmpeg ------------------------------------------------------------------------------------


def _font() -> str:
    for p in (
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/dejavu/DejaVuSans-Bold.ttf",
        "/Library/Fonts/Arial Bold.ttf",
    ):
        if Path(p).is_file():
            return p
    fc = shutil.which("fc-match")
    if fc:
        r = subprocess.run(  # noqa: S603
            [fc, "-f", "%{file}", "sans:bold"], capture_output=True, text=True
        )
        if r.returncode == 0 and Path(r.stdout).is_file():
            return r.stdout
    raise ShortError("aucune police trouvée pour les textes")


def probe(path: Path) -> dict[str, Any]:
    """Width and height as shown (a phone's rotation applied), duration, and whether there is sound."""
    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        raise ShortError("ffprobe manquant (paquet ffmpeg)")
    r = subprocess.run(  # noqa: S603
        [ffprobe, "-v", "error", "-show_streams", "-show_format", "-of", "json", str(path)],
        capture_output=True,
        text=True,
        timeout=60,
    )
    if r.returncode:
        raise ShortError(f"{path.name} illisible : {r.stderr.strip()[:200]}")
    j = json.loads(r.stdout)
    v = next((s for s in j.get("streams", []) if s.get("codec_type") == "video"), None)
    if v is None:
        raise ShortError(f"{path.name} : pas d'image")
    w, h = int(v["width"]), int(v["height"])
    rot = int(v.get("tags", {}).get("rotate", 0) or 0)
    for sd in v.get("side_data_list", []):
        rot = int(sd.get("rotation", rot) or rot)
    if abs(rot) % 180 == 90:
        w, h = h, w
    dur = float(j.get("format", {}).get("duration") or v.get("duration") or 0)
    son = any(s.get("codec_type") == "audio" for s in j.get("streams", []))
    return {"w": w, "h": h, "duree": dur, "son": son}


def _fit(w: int, h: int, mw: int = W, mh: int = H) -> tuple[int, int]:
    k = min(mw / w, mh / h)
    return int(w * k) // 2 * 2, int(h * k) // 2 * 2


class _Texts:
    """drawtext reads its text from a file: no escaping of the user's words in the filter."""

    def __init__(self, tmp: Path) -> None:
        self.tmp, self.n, self.font = tmp, 0, _font()

    def draw(self, text: str, y: int, size: int, width: int = 22, start: float = 0.0) -> str:
        """Centred lines from y down; a fade-in at `start`."""
        out, lines = [], []
        for para in text.split("\n"):
            lines += textwrap.wrap(para, width) or [""]
        for i, line in enumerate(lines):
            if not line.strip():
                continue
            self.n += 1
            f = self.tmp / f"t{self.n}.txt"
            f.write_text(line, encoding="utf-8")
            alpha = f"if(lt(t,{start}),0,min(1,(t-{start})/0.35))"
            out.append(
                f"drawtext=fontfile={self.font}:textfile={f}:expansion=none:fontsize={size}"
                f":fontcolor=white:borderw={max(3, size // 14)}:bordercolor=black@0.75"
                f":shadowcolor=black@0.5:shadowx=0:shadowy={size // 18}"
                f":x=(w-text_w)/2:y={y + i * int(size * 1.22)}:alpha='{alpha}'"
            )
        return ",".join(out)

    def caption(self, text: str, a: float, b: float) -> str:
        """A caption as Shorts show them: big, yellow, low on the picture, only between a and b."""
        self.n += 1
        f = self.tmp / f"c{self.n}.txt"
        f.write_text(_plain(text, 40), encoding="utf-8")
        return (
            f"drawtext=fontfile={self.font}:textfile={f}:expansion=none:fontsize=82"
            ":fontcolor=0xFFE14D:borderw=8:bordercolor=black:x=(w-text_w)/2:y=1150"
            f":enable='between(t,{a:.3f},{b:.3f})'"
        )


def _brightness(jpeg: Path) -> float:
    from PIL import Image, ImageStat

    with Image.open(jpeg) as im:
        return float(ImageStat.Stat(im.convert("L").resize((64, 36))).mean[0])


def _still(photo: Path | None, video: Path | None, tmp: Path, ffmpeg: str) -> Path:
    """The picture that opens and closes the Short: the final photo, unless the printer's light was off
    by then (a black opening loses the viewer): then the latest bright enough frame of the timelapse.
    """
    if photo and (not video or _brightness(photo) >= DARK):
        return photo
    assert video is not None
    dur = probe(video)["duree"]
    best: tuple[float, Path] | None = None
    for k, at in enumerate((0.98, 0.93, 0.85, 0.7, 0.5)):
        f = tmp / f"still{k}.jpg"
        r = subprocess.run(  # noqa: S603
            [
                ffmpeg,
                "-v",
                "error",
                "-y",
                "-ss",
                f"{dur * at:.3f}",
                "-i",
                str(video),
                "-frames:v",
                "1",
                "-q:v",
                "2",
                str(f),
            ],
            capture_output=True,
            timeout=60,
        )
        if r.returncode or not f.is_file():
            continue
        b = _brightness(f)
        if b >= DARK:
            return f
        if best is None or b > best[0]:
            best = (b, f)
    return best[1] if best else (photo or video)


def build(
    entry_id: str,
    textes: dict[str, str] | None = None,
    voix: str | None = None,
    sous_titres: bool = True,
) -> dict[str, Any]:
    """Write short.mp4 in the entry's folder (blocking, a few seconds; with a new voice-over, a few more:
    run in a thread). ``voix``: the Voxtral voice; ``sous_titres``: captions of the voice-over and of
    what is said in your clips. What could not be done (no vibe sign-in...) comes back as warnings.
    """
    d = gallery._safe(entry_id)
    meta = json.loads((d / "meta.json").read_text())
    if meta.get("issue") == "en cours":
        raise ShortError("l'impression n'est pas finie")
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise ShortError("ffmpeg manquant")
    photo = d / meta["photo"] if meta.get("photo") and (d / meta["photo"]).is_file() else None
    video = d / meta["video"] if meta.get("video") and (d / meta["video"]).is_file() else None
    if not photo and not video:
        raise ShortError("ni photo ni vidéo pour cette impression")
    t = defaults(meta) | (
        meta.get("short_textes") or {}
    )  # the texts kept last time (yours, or the AI's)
    for k, v in (textes or {}).items():
        if k == "voix":
            t["voix"] = _parle(v)  # empty: no voice-over
        elif k in TEXTS and _plain(v, 160):
            t[k] = _plain(v, 160)
    from . import voixoff

    voice = voix or meta.get("short_voix") or voix_defaut()
    warnings: list[str] = []
    vo_path: Path | None = None
    vo_words: list[dict[str, Any]] = []
    if t["voix"]:
        try:
            vo_path, vo_words = _voice_over(d, t["voix"], voice, sous_titres, warnings)
        except voixoff.VoixError as err:
            warnings.append(f"voix off non faite : {err}")

    with tempfile.TemporaryDirectory(prefix="short-") as tmp_s:
        tmp = Path(tmp_s)
        tx = _Texts(tmp)
        args: list[str] = []
        graph: list[str] = []
        segs: list[str] = []

        inputs: list[Path] = []
        clock = [0.0]  # where the next segment starts in the Short
        spoken: list[tuple[str, Path, float, float]] = (
            []
        )  # your clips with sound: (name, file, start, length)

        def add_input(path: Path, extra: list[str]) -> int:
            args.extend([*extra, "-i", str(path)])
            inputs.append(path)
            return len(inputs) - 1

        def segment(
            idx: int,
            info: dict[str, Any],
            dur: float,
            pre: str,
            texts: str,
            zoom: bool,
            sound: bool,
            camera: bool = True,
        ) -> float:
            n = len(segs)
            start = clock[0]
            clock[0] += dur
            if (
                camera and info["w"] > info["h"] * 1.4
            ):  # the printer's 16:9 camera: 4:3 from its middle, a third bigger on a phone
                pre += "crop=trunc(ih*4/6)*2:ih,"
                info = {**info, "w": info["h"] * 4 // 3}
            fw, fh = _fit(info["w"], info["h"])
            fg = (  # the picture, whole, slowly pushing in when it is a still
                f"zoompan=z='1+0.05*on/{FPS * dur}':x='iw/2-iw/zoom/2':y='ih/2-ih/zoom/2':d=1:s={fw}x{fh}:fps={FPS}"
                if zoom
                else f"scale={fw}:{fh}"
            )
            graph.append(
                f"[{idx}:v]{pre}fps={FPS},tpad=stop_mode=clone:stop_duration={dur:.3f},setsar=1,split[s{n}a][s{n}b];"
                f"[s{n}a]scale=270:480:force_original_aspect_ratio=increase,crop=270:480,boxblur=12:2,"
                f"scale={W}:{H},eq=brightness=-0.18:saturation=1.2[s{n}bg];"
                f"[s{n}b]{fg},setsar=1[s{n}fg];"
                f"[s{n}bg][s{n}fg]overlay=(W-w)/2:(H-h)/2:shortest=1"
                + (f",{texts}" if texts else "")
                + f",setsar=1,trim=duration={dur:.3f},setpts=PTS-STARTPTS,format=yuv420p,"
                f"fade=t=in:st=0:d=0.25,fade=t=out:st={max(0.0, dur - 0.25):.3f}:d=0.25[v{n}]"
            )
            if sound:
                graph.append(
                    f"[{idx}:a]atrim=duration={dur:.3f},asetpts=PTS-STARTPTS,"
                    f"aformat=sample_rates=48000:channel_layouts=stereo[a{n}]"
                )
            else:
                graph.append(f"anullsrc=r=48000:cl=stereo,atrim=duration={dur:.3f}[a{n}]")
            segs.append(f"[v{n}][a{n}]")
            return start

        top, low = 230, 1430  # text zones above and below the 4:3 picture (y 555 to 1365)
        still = _still(photo, video, tmp, ffmpeg)
        still_info = probe(still)

        # 1. the hook: the finished part, the title, the time it took
        i = add_input(
            still,
            ["-loop", "1", "-framerate", str(FPS), "-t", str(HOOK)],
        )
        segment(
            i,
            still_info,
            HOOK,
            "",
            tx.draw(t["titre"], top, 88, 18) + "," + tx.draw(t["accroche"], low, 62, 28, 0.6),
            True,
            False,
        )

        # 2. your request, filmed (a screen recording, you talking)
        clip = d / "clip_debut.mp4"
        if clip.is_file():
            info = probe(clip)
            dur = min(CLIP_MAX, info["duree"] or CLIP_MAX)
            i = add_input(clip, ["-t", f"{dur:.3f}"])
            at = segment(
                i,
                info,
                dur,
                "",
                tx.draw(t["demande"], 120, 64, 24),
                False,
                info["son"],
                camera=False,
            )
            if info["son"]:
                spoken.append(("debut", clip, at, dur))

        # 3. the timelapse, slowed or sped up to TL_MIN..TL_MAX seconds
        if video:
            info = probe(video)
            src = max(info["duree"], 1 / 24)
            dur = min(TL_MAX, max(TL_MIN, src))
            i = add_input(video, [])
            cap = (
                f"{duree(meta['duree_s'])} d'impression\nen {round(dur)} secondes"
                if meta.get("duree_s")
                else "L'impression en accéléré"
            )
            facts = []
            if meta.get("g"):
                facts.append(f"{_num(meta['g'])} g de filament")
            if meta.get("eur"):
                facts.append(f"{_num(meta['eur'], 2)} €")
            segment(
                i,
                info,
                dur,
                f"setpts={dur / src:.5f}*PTS,",
                tx.draw(cap, top, 70, 24)
                + ("," + tx.draw(" · ".join(facts), low, 58, 30) if facts else ""),
                False,
                False,
            )

        # 4. the part in your hand
        clip = d / "clip_fin.mp4"
        if clip.is_file():
            info = probe(clip)
            dur = min(CLIP_MAX, info["duree"] or CLIP_MAX)
            i = add_input(clip, ["-t", f"{dur:.3f}"])
            at = segment(i, info, dur, "", "", False, info["son"], camera=False)
            if info["son"]:
                spoken.append(("fin", clip, at, dur))

        # 5. the end card: the part again, who made it, the mark it got
        note = (meta.get("bilan") or {}).get("notes", {}).get("global")
        end_txt = tx.draw(t["fin"], top, 58, 30, 0.2)
        if isinstance(note, int) and note > 0:
            end_txt += "," + tx.draw("★" * note + "☆" * (5 - note), low, 80, 30, 0.6)
        # the voice starts after your own words of the request, if you speak in it; the end card waits for it
        v0 = next((a + n for c, _, a, n in spoken if c == "debut"), 0.3)
        end = END
        if vo_path:
            end = min(20.0, max(END, v0 + _audio_len(vo_path) + 0.6 - clock[0]))
        i = add_input(
            still,
            ["-loop", "1", "-framerate", str(FPS), "-t", f"{end:.3f}"],
        )
        segment(i, still_info, end, "", end_txt, True, False)
        total = clock[0]

        caps = voixoff.captions(vo_words, v0, total) if sous_titres else []
        if sous_titres:
            for name, clip, at, n in spoken:
                try:
                    caps += voixoff.captions(_clip_words(d, name, clip, n, tmp, ffmpeg), at, at + n)
                except voixoff.VoixError as err:
                    warnings.append(f"sous-titres de ton clip non faits : {err}")
                    break
        graph.append("".join(segs) + f"concat=n={len(segs)}:v=1:a=1[vcat][acat]")
        graph.append(
            "[vcat]" + (",".join(tx.caption(c, a, b) for c, a, b in caps) or "null") + "[vout]"
        )
        if vo_path:
            i = add_input(vo_path, [])
            ms = int(v0 * 1000)
            graph.append(
                f"[{i}:a]aformat=sample_rates=48000:channel_layouts=stereo,adelay={ms}|{ms},volume=1.4[vo];"
                "[acat][vo]amix=inputs=2:duration=first:normalize=0[aout]"
            )
        else:
            graph.append("[acat]anull[aout]")
        out = d / OUT
        part = d / (OUT + ".part.mp4")
        cmd = [
            ffmpeg,
            "-y",
            "-loglevel",
            "error",
            *args,
            "-filter_complex",
            ";".join(graph),
            "-map",
            "[vout]",
            "-map",
            "[aout]",
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "20",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-b:a",
            "160k",
            "-movflags",
            "+faststart",
            str(part),
        ]
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=900)  # noqa: S603
        if r.returncode:
            part.unlink(missing_ok=True)
            raise ShortError("le montage a échoué : " + r.stderr.strip()[-1500:])
        part.replace(out)

    yt = youtube(meta, t)
    meta = gallery.update(
        entry_id, short=OUT, short_textes=t, short_voix=voice, short_sous_titres=sous_titres
    )
    return {
        "short": OUT,
        "duree": round(probe(out)["duree"], 1),
        "textes": t,
        "youtube": yt,
        "avertissements": warnings,
        "entree": meta,
    }


def _audio_len(path: Path) -> float:
    ffprobe = shutil.which("ffprobe") or "ffprobe"
    r = subprocess.run(  # noqa: S603
        [ffprobe, "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
        capture_output=True,
        text=True,
        timeout=60,
    )
    try:
        return float(r.stdout.strip())
    except ValueError:
        return 0.0


def _voice_over(
    d: Path, text: str, voice: str, words: bool, warnings: list[str]
) -> tuple[Path, list[dict[str, Any]]]:
    """voix.mp3 for this text and voice, and its words timed (for the captions). Kept in the entry with
    voix.json: the same text again is not paid for twice."""
    from . import voixoff

    mp3, info = d / "voix.mp3", d / "voix.json"
    old: dict[str, Any] = {}
    with contextlib.suppress(OSError, ValueError):
        old = json.loads(info.read_text())
    if not (mp3.is_file() and old.get("texte") == text and old.get("voix") == voice):
        voixoff.parler(text, voice, mp3)
        old = {"texte": text, "voix": voice}
    if words and not old.get("mots"):
        try:
            old["mots"] = voixoff.transcrire(mp3)
        except voixoff.VoixError as err:
            warnings.append(f"sous-titres de la voix off non faits : {err}")
    config.write_atomic(info, json.dumps(old, ensure_ascii=False))
    return mp3, list(old.get("mots") or []) if words else []


def _clip_words(
    d: Path, name: str, clip: Path, n: float, tmp: Path, ffmpeg: str
) -> list[dict[str, Any]]:
    """What you say in a clip, timed; kept per clip file (its size and date) to transcribe it once."""
    from . import voixoff

    st = clip.stat()
    key = f"{st.st_size}-{st.st_mtime_ns}-{n:.2f}"
    cache = d / f"clip_{name}.mots.json"
    with contextlib.suppress(OSError, ValueError):
        old = json.loads(cache.read_text())
        if old.get("cle") == key:
            return list(old["mots"])
    audio = tmp / f"clip_{name}.mp3"
    r = subprocess.run(  # noqa: S603
        [
            ffmpeg,
            "-v",
            "error",
            "-y",
            "-t",
            f"{n:.3f}",
            "-i",
            str(clip),
            "-vn",
            "-ac",
            "1",
            "-ar",
            "16000",
            "-b:a",
            "64k",
            str(audio),
        ],
        capture_output=True,
        timeout=120,
    )
    if r.returncode or not audio.is_file():
        return []
    words = voixoff.transcrire(audio)
    cache.write_text(json.dumps({"cle": key, "mots": words}, ensure_ascii=False))
    return words


def voix_defaut() -> str:
    from . import config, voixoff

    if config.CONFIG_FILE.exists():
        import tomllib

        v = tomllib.loads(config.CONFIG_FILE.read_text()).get("short", {}).get("voix")
        if v:
            return str(v)
    return voixoff.VOIX


def save_clip(entry_id: str, which: str, src: Any) -> dict[str, Any]:
    """Keep a clip of yours (a file object) as clip_<which>.mp4; checked readable by ffprobe."""
    if which not in CLIPS:
        raise ShortError("clip inconnu")
    d = gallery._safe(entry_id)
    dest = d / f"clip_{which}.mp4"
    part = d / f"clip_{which}.part"
    with part.open("wb") as f:
        shutil.copyfileobj(src, f, 1 << 20)
    try:
        info = probe(part)
    except ShortError:
        part.unlink(missing_ok=True)
        raise ShortError("ce fichier n'est pas une vidéo lisible") from None
    part.replace(dest)
    return info


def drop_clip(entry_id: str, which: str) -> None:
    if which not in CLIPS:
        raise ShortError("clip inconnu")
    (gallery._safe(entry_id) / f"clip_{which}.mp4").unlink(missing_ok=True)


def state(entry_id: str) -> dict[str, Any]:
    d = gallery._safe(entry_id)
    meta = json.loads((d / "meta.json").read_text())
    t = defaults(meta) | (meta.get("short_textes") or {})
    return {
        "textes": t,
        "clips": {c: (d / f"clip_{c}.mp4").is_file() for c in CLIPS},
        "short": OUT if (d / OUT).is_file() else None,
        "youtube": youtube(meta, t),
        "voix": meta.get("short_voix") or voix_defaut(),
        "sous_titres": meta.get("short_sous_titres", True),
    }


# --- the texts written by the vibe CLI (Mistral), looking at the part -----------------------------


def _plain(s: Any, n: int) -> str:
    """Text for the video: the font has no emoji (they would show as boxes), stars excepted."""
    import unicodedata

    s = "".join(
        c for c in str(s or "") if c in "★☆" or unicodedata.category(c) not in ("So", "Cs", "Co")
    )
    return "\n".join(
        " ".join(line.split()) for line in s.replace("\\n", "\n").split("\n")[:2]
    ).strip()[:n]


def _parle(s: Any) -> str:
    """The voice-over's text: one paragraph, no emoji (the voice would spell them out)."""
    return " ".join(_plain(str(s or "").replace("\n", " "), 700).split())


def modele() -> str:
    from . import config

    if config.CONFIG_FILE.exists():
        import tomllib

        m = tomllib.loads(config.CONFIG_FILE.read_text()).get("short", {}).get("modele")
        if m:
            return str(m)
    return MODELE


def ecrire(entry_id: str) -> dict[str, Any]:
    """Ask the vibe CLI to look at the part and write the Short's texts and its YouTube title and
    description (blocking, about 10 s: run in a thread). Kept on the entry; the montage uses them.
    """
    from . import visioncoupe

    d = gallery._safe(entry_id)
    meta = json.loads((d / "meta.json").read_text())
    ffmpeg = shutil.which("ffmpeg")
    photo = d / meta["photo"] if meta.get("photo") and (d / meta["photo"]).is_file() else None
    video = d / meta["video"] if meta.get("video") and (d / meta["video"]).is_file() else None
    base = defaults(meta)
    faits = [f"fichier : {meta.get('fichier', '?')}"]
    fab = fabrication(meta.get("fichier", ""))
    if fab.get("matiere"):
        faits.append(f"matière : {fab['matiere']}")
    if fab.get("couche"):
        faits.append(f"hauteur de couche : {fab['couche']}")
    if meta.get("duree_s"):
        faits.append(f"durée d'impression : {duree(meta['duree_s'])}")
    if meta.get("g"):
        faits.append(
            f"filament : {_num(meta['g'])} g"
            + (f", coût {_num(meta['eur'], 2)} €" if meta.get("eur") else "")
        )
    bilan = meta.get("bilan") or {}
    if (bilan.get("notes") or {}).get("global") is not None:
        faits.append(f"note donnée par le maker : {bilan['notes']['global']}/5")
    if bilan.get("titres"):
        faits.append("défauts relevés : " + ", ".join(bilan["titres"]))
    if bilan.get("note"):
        faits.append(f"sa note : {bilan['note']}")
    clips = [c for c in CLIPS if (d / f"clip_{c}.mp4").is_file()]
    with tempfile.TemporaryDirectory(prefix="short-ia-") as tmp_s:
        tmp = Path(tmp_s)
        img = ""
        if (photo or video) and ffmpeg:
            pic = tmp / "piece.jpg"
            shutil.copy(_still(photo, video, tmp, ffmpeg), pic)
            img = (
                f"Regarde d'abord l'image {pic} : la pièce dans l'imprimante, vue par sa caméra.\n"
            )
        text = (
            "Tu écris les textes d'un Short YouTube (vidéo verticale de 20 à 30 s, en français) d'un maker qui "
            "imprime en 3D sur une Elegoo Centauri Carbon 2. La vidéo montre : la pièce finie, "
            + ("le clip où le maker présente son projet, " if "debut" in clips else "")
            + "le timelapse de l'impression, "
            + ("le clip de la pièce dans sa main, " if "fin" in clips else "")
            + "puis une carte de fin.\n"
            + img
            + "Ce qu'on sait de l'impression :\n- "
            + "\n- ".join(faits)
            + "\nCe qui marche dans les Shorts d'impression 3D, à suivre :\n"
            "1. L'OBJET d'abord, nommé dès la première seconde, avec ce qui le rend intéressant : à quoi il sert, "
            "pour qui ou pour quelle occasion, ou ce qu'il a de spectaculaire (taille, détails, couleurs).\n"
            "2. La FABRICATION concrète, ce que les makers veulent savoir : la matière, la hauteur de couche, les "
            "supports à retirer, les couleurs, le temps, le coût de matière. Ce que tu vois sur l'image compte : "
            "supports en arbre, fils, couches visibles, finition.\n"
            "3. Le RÉSULTAT : ce que ça donne en vrai, et une question au spectateur pour qu'il commente "
            "(il l'imprimerait ? quelle couleur ? quel réglage ?).\n"
            "Exemples de ton : « Ce petit topper pour une baby shower, imprimé en une heure pour seize centimes. » "
            "« Seize heures pour sortir Cloud de l'imprimante, et voilà le travail sous les supports. »\n"
            "Règles : ne parle PAS d'intelligence artificielle, d'IA ni d'assistant, nulle part : on parle de "
            "l'objet et de l'impression. Nomme l'objet d'après l'image et le fichier (jamais le nom de fichier "
            "brut). Ton direct, de maker à maker, pas de superlatifs creux. N'invente aucun chiffre (ni prix en "
            "magasin, ni dimension). Textes à l'écran SANS emoji. Un défaut visible se dit franchement.\n"
            "Réponds UNIQUEMENT par un objet JSON, sans texte autour :\n"
            '{"titre": "à l\'écran au début, 35 caractères max", '
            '"accroche": "sous le titre, une promesse ou une question, 40 caractères max", '
            '"demande": "sur le clip où le maker présente son projet, 30 caractères max", '
            '"fin": "carte de fin, 2 lignes séparées par \\n, 26 caractères max chacune", '
            '"voix": "la voix off, lue pendant le timelapse : 30 à 45 mots, à l\'oral, suit l\'ordre objet, fabrication, '
            'résultat et finit par la question au spectateur ; tutoiement, nombres écrits en lettres, sans emoji ni hashtag", '
            '"yt_titre": "titre YouTube, 70 caractères max, un emoji permis", '
            '"yt_description": "2 ou 3 phrases sur l\'objet et son impression (matière, temps, réglages) puis une ligne de 5 à 8 '
            "hashtags dont #Shorts #impression3d et ceux de l'objet\"}"
        )
        rep, err = visioncoupe.ask(text, tmp, modele())
    if not rep:
        raise ShortError(f"l'IA n'a pas répondu : {err}")
    limits = {"titre": 40, "accroche": 48, "demande": 36, "fin": 70}
    t = {k: _plain(rep.get(k), n) or base[k] for k, n in limits.items()}
    t["voix"] = _parle(rep.get("voix"))
    yt = youtube(meta, t)
    if isinstance(rep.get("yt_titre"), str) and rep["yt_titre"].strip():
        yt["titre"] = " ".join(rep["yt_titre"].split())[:100]
    if isinstance(rep.get("yt_description"), str) and rep["yt_description"].strip():
        desc = rep["yt_description"].strip()[:4000]
        yt["description"] = desc if "#Shorts" in desc else desc + "\n#Shorts"
    gallery.update(entry_id, short_textes=t, short_youtube=yt)
    return {"textes": t, "youtube": yt, "modele": modele()}

"""The YouTube Short made from a gallery entry (short.py): texts, montage, clips, API."""

import io
import json
import shutil
import subprocess

import pytest

from elegoo_lab import short

needs_ffmpeg = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg absent")


def test_titre_and_duree_read_like_the_gallery():
    assert (
        short.titre("baby+shower+toppers+pack_plateau1_canvas_0.20mm_PLA_Anycubic.gcode")
        == "baby shower toppers pack"
    )
    assert short.titre("20261214-192601_porte_cle_0.16mm_PLA.gcode") == "porte cle"
    assert short.titre("") == "Impression"
    assert short.duree(4397) == "1 h 13 min"
    assert short.duree(3600) == "1 h"
    assert short.duree(2520) == "42 min"
    assert short.duree(40) == "40 s"


def test_youtube_text_fits_and_keeps_the_cents():
    meta = {"fichier": "vase_0.20mm_PLA.gcode", "duree_s": 3600, "g": 10.3, "eur": 0.16}
    yt = short.youtube(meta, short.defaults(meta))
    assert len(yt["titre"]) <= 100 and yt["titre"].startswith("Vase")
    assert "0,16 €" in yt["description"] and "#Shorts" in yt["description"]


def _entry(lib, with_video=True):
    """A finished print as the gallery keeps it: a 16:9 photo, a half-second timelapse."""
    d = lib / ".galerie" / "20261219-100000_vase"
    d.mkdir(parents=True)
    ff = shutil.which("ffmpeg")
    subprocess.run(
        [
            ff,
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc=s=640x360:d=1",
            "-frames:v",
            "1",
            str(d / "photo.jpg"),
        ],
        check=True,
    )
    meta = {
        "id": d.name,
        "fichier": "vase_0.20mm_PLA.gcode",
        "debut": 1,
        "fin": 4398,
        "duree_s": 4397,
        "issue": "terminee",
        "photo": "photo.jpg",
        "g": 10.3,
        "eur": 0.16,
        "bilan": {"notes": {"global": 4}},
    }
    if with_video:
        subprocess.run(
            [
                ff,
                "-v",
                "error",
                "-f",
                "lavfi",
                "-i",
                "testsrc=s=640x360:r=24:d=0.5",
                "-pix_fmt",
                "yuv420p",
                str(d / "timelapse.mp4"),
            ],
            check=True,
        )
        meta["video"] = "timelapse.mp4"
    (d / "meta.json").write_text(json.dumps(meta))
    return d.name


@needs_ffmpeg
def test_build_makes_a_vertical_short_with_sound_and_the_timelapse_stretched(tmp_path, monkeypatch):
    from elegoo_lab import config

    monkeypatch.setattr(config, "MODELS_DIR", tmp_path)
    e = _entry(tmp_path)
    r = short.build(e, {"titre": "Mon vase", "accroche": "  ", "pirate": "x"})
    info = short.probe(tmp_path / ".galerie" / e / "short.mp4")
    assert (info["w"], info["h"]) == (1080, 1920) and info["son"]
    assert (
        abs(info["duree"] - (short.HOOK + short.TL_MIN + short.END)) < 0.3
    )  # 0.5 s of timelapse -> TL_MIN
    assert r["textes"]["titre"] == "Mon vase" and r["textes"]["accroche"] == "Imprimé en 1 h 13 min"
    assert "pirate" not in r["textes"]
    assert json.loads((tmp_path / ".galerie" / e / "meta.json").read_text())["short"] == "short.mp4"


@needs_ffmpeg
def test_clips_of_yours_go_in_and_a_non_video_is_refused(tmp_path, monkeypatch):
    from elegoo_lab import config

    monkeypatch.setattr(config, "MODELS_DIR", tmp_path)
    e = _entry(tmp_path, with_video=False)  # no timelapse: the photo alone still makes a Short
    clip = tmp_path / "main.mp4"
    subprocess.run(
        [
            shutil.which("ffmpeg"),
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc=s=720x1280:r=30:d=2",
            "-f",
            "lavfi",
            "-i",
            "sine=d=2",
            "-shortest",
            "-pix_fmt",
            "yuv420p",
            str(clip),
        ],
        check=True,
    )
    with clip.open("rb") as f:
        assert short.save_clip(e, "fin", f)["son"]
    with pytest.raises(short.ShortError):
        short.save_clip(e, "fin", io.BytesIO(b"pas une video"))
    with pytest.raises(short.ShortError):
        short.save_clip(e, "../meta", io.BytesIO(b""))
    assert short.state(e)["clips"] == {"debut": False, "fin": True}
    r = short.build(e)
    assert abs(r["duree"] - (short.HOOK + 2 + short.END)) < 0.3
    short.drop_clip(e, "fin")
    assert short.state(e)["clips"]["fin"] is False


@pytest.fixture
def web(tmp_path, monkeypatch, fake_printer_env):
    """The workshop API on a throw-away library (as in test_core: no printer connection)."""
    from fastapi.testclient import TestClient

    from elegoo_lab import app as app_mod, config

    monkeypatch.setattr(config, "MODELS_DIR", tmp_path)
    monkeypatch.setattr(app_mod, "JOBS_FILE", tmp_path / ".jobs.json")
    return TestClient(app_mod.create_app(enable_control=True)), tmp_path


@needs_ffmpeg
def test_short_api(web):
    client, lib = web
    e = _entry(lib)
    assert client.get(f"/lab/api/galerie/{e}/short/etat").json()["short"] is None
    r = client.post(f"/lab/api/galerie/{e}/short", json={"textes": {"fin": "Merci !"}})
    assert r.status_code == 200 and r.json()["textes"]["fin"] == "Merci !"
    assert client.get(f"/lab/api/galerie/{e}/short.mp4").headers["content-type"] == "video/mp4"
    assert (
        client.post(
            f"/lab/api/galerie/{e}/clip/debut", files={"file": ("x.mp4", b"rien")}
        ).status_code
        == 422
    )
    assert client.post("/lab/api/galerie/inconnue/short", json={}).status_code == 404


@needs_ffmpeg
def test_a_black_final_photo_gives_way_to_a_bright_timelapse_frame(tmp_path, monkeypatch):
    from elegoo_lab import config

    monkeypatch.setattr(config, "MODELS_DIR", tmp_path)
    e = _entry(tmp_path)
    d = tmp_path / ".galerie" / e
    subprocess.run(
        [
            shutil.which("ffmpeg"),
            "-v",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "color=black:s=640x360",
            "-frames:v",
            "1",
            str(d / "photo.jpg"),
        ],
        check=True,
    )
    got = short._still(d / "photo.jpg", d / "timelapse.mp4", tmp_path, shutil.which("ffmpeg"))
    assert got != d / "photo.jpg" and short._brightness(got) >= short.DARK


def test_plain_drops_emoji_the_font_cannot_draw():
    assert short._plain("Cloud 🤖 en 3D ★★★", 40) == "Cloud en 3D ★★★"
    assert short._plain("ligne 1\\nligne 2\nligne 3", 40) == "ligne 1\nligne 2"


@needs_ffmpeg
def test_ecrire_asks_vibe_with_the_picture_and_keeps_its_texts(tmp_path, monkeypatch):
    from elegoo_lab import config, visioncoupe

    monkeypatch.setattr(config, "MODELS_DIR", tmp_path)
    e = _entry(tmp_path)
    seen = {}

    def fake_ask(text, workdir, modele=None):
        seen.update(text=text, modele=modele, image=(workdir / "piece.jpg").is_file())
        return {
            "titre": "Un vase 🏺 tout simple",
            "accroche": "",
            "fin": "Fait à deux\\nAbonne-toi",
            "yt_titre": "Un vase imprimé en 1 h 13 🏺",
            "yt_description": "Un vase.",
        }, ""

    monkeypatch.setattr(visioncoupe, "ask", fake_ask)
    r = short.ecrire(e)
    assert seen["image"] and seen["modele"] == short.MODELE and "1 h 13 min" in seen["text"]
    assert r["textes"]["titre"] == "Un vase tout simple"  # no emoji on the video
    assert r["textes"]["accroche"] == "Imprimé en 1 h 13 min"  # empty answer: the default stays
    assert r["youtube"]["titre"].endswith("🏺") and "#Shorts" in r["youtube"]["description"]
    assert short.build(e)["textes"]["fin"] == "Fait à deux\nAbonne-toi"  # the montage takes them

    monkeypatch.setattr(visioncoupe, "ask", lambda *a, **k: ({}, "le CLI vibe est introuvable"))
    with pytest.raises(short.ShortError, match="introuvable"):
        short.ecrire(e)


def test_captions_group_three_words_and_break_on_punctuation():
    from elegoo_lab import voixoff

    words = [
        {"t": "Seize", "a": 0.0, "b": 0.3},
        {"t": "heures", "a": 0.3, "b": 0.6},
        {"t": "d'impression,", "a": 0.6, "b": 1.1},
        {"t": "douze", "a": 1.3, "b": 1.6},
        {"t": "alertes", "a": 1.6, "b": 2.0},
    ]
    caps = voixoff.captions(words, offset=10.0, until=11.9)
    assert [c[0] for c in caps] == ["Seize heures", "d'impression,", "douze alertes"]
    assert caps[0][1] == 10.0 and caps[0][2] == 10.6  # until the next group starts
    assert caps[-1][2] == 11.9  # not past the end given


def test_vibe_python_is_read_from_the_launcher(tmp_path, monkeypatch):
    import sys

    from elegoo_lab import assistant, voixoff

    launcher = tmp_path / "vibe"
    launcher.write_text(f"#!{sys.executable}\nprint('vibe')\n")
    monkeypatch.setattr(assistant, "cli_bin", lambda: str(launcher))
    assert voixoff.vibe_python() == sys.executable
    launcher.write_text("ELF binary")
    assert voixoff.vibe_python() is None


def _fake_voice(monkeypatch, seconds=3.0, calls=None):
    from elegoo_lab import voixoff

    calls = calls if calls is not None else []

    def parler(text, voice, dest):
        calls.append(("parler", text, voice))
        subprocess.run(
            [
                shutil.which("ffmpeg"),
                "-v",
                "error",
                "-y",
                "-f",
                "lavfi",
                "-i",
                f"sine=d={seconds}",
                str(dest),
            ],
            check=True,
        )

    def transcrire(audio):
        calls.append(("transcrire", audio.name))
        return [{"t": "Bonjour", "a": 0.1, "b": 0.5}, {"t": "à tous.", "a": 0.5, "b": 0.9}]

    monkeypatch.setattr(voixoff, "parler", parler)
    monkeypatch.setattr(voixoff, "transcrire", transcrire)
    return calls


@needs_ffmpeg
def test_voice_over_is_mixed_kept_and_lengthens_the_end_card(tmp_path, monkeypatch):
    from elegoo_lab import config

    monkeypatch.setattr(config, "MODELS_DIR", tmp_path)
    e = _entry(tmp_path)
    calls = _fake_voice(monkeypatch, seconds=14.0)
    r = short.build(e, {"voix": "Seize heures 🤖 d'impression."}, voix="fr_marie_happy")
    assert r["avertissements"] == []
    assert calls[0] == (
        "parler",
        "Seize heures d'impression.",
        "fr_marie_happy",
    )  # no emoji read aloud
    # hook 2.5 + timelapse 6 = 8.5 s before the end card; the voice (0.3 + 14 s) needs it to 14.9
    assert abs(r["duree"] - 14.9) < 0.3
    n = len(calls)
    short.build(e)  # same text, same voice: kept, not paid again
    assert len(calls) == n
    assert short.state(e)["voix"] == "fr_marie_happy"
    short.build(e, {"voix": ""})  # emptied: no voice-over any more
    assert abs(short.probe(tmp_path / ".galerie" / e / "short.mp4")["duree"] - 11.5) < 0.3


@needs_ffmpeg
def test_no_vibe_sign_in_still_makes_the_short_with_a_warning(tmp_path, monkeypatch):
    from elegoo_lab import config, voixoff

    monkeypatch.setattr(config, "MODELS_DIR", tmp_path)
    e = _entry(tmp_path)

    def refuse(*a, **k):
        raise voixoff.VoixError("vibe n'est pas connecté")

    monkeypatch.setattr(voixoff, "parler", refuse)
    r = short.build(e, {"voix": "Bonjour"})
    assert r["avertissements"] and "pas connecté" in r["avertissements"][0]
    assert (tmp_path / ".galerie" / e / "short.mp4").is_file()


@needs_ffmpeg
def test_what_you_say_in_a_clip_is_transcribed_once(tmp_path, monkeypatch):
    from elegoo_lab import config

    monkeypatch.setattr(config, "MODELS_DIR", tmp_path)
    e = _entry(tmp_path)
    clip = tmp_path / "moi.mp4"
    subprocess.run(
        [
            shutil.which("ffmpeg"),
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc=s=720x1280:r=30:d=2",
            "-f",
            "lavfi",
            "-i",
            "sine=d=2",
            "-shortest",
            "-pix_fmt",
            "yuv420p",
            str(clip),
        ],
        check=True,
    )
    with clip.open("rb") as f:
        short.save_clip(e, "debut", f)
    calls = _fake_voice(monkeypatch)
    short.build(e)
    short.build(e)
    assert [c for c in calls if c[0] == "transcrire"] == [("transcrire", "clip_debut.mp3")]
    short.build(e, sous_titres=False)
    assert len([c for c in calls if c[0] == "transcrire"]) == 1


def test_fabrication_and_default_texts_speak_of_the_print_not_of_ai():
    f = short.fabrication("Cloud_canvas_0.20mm_PLA_Silk_Noel-PLA.gcode")
    assert f == {"couche": "0,20 mm", "matiere": "PLA Silk"}
    assert short.fabrication("vase.gcode") == {}
    meta = {"fichier": "vase_0.16mm_PETG_Anycubic.gcode", "duree_s": 3600}
    t = short.defaults(meta)
    yt = short.youtube(meta, t)
    for text in [*t.values(), *yt.values()]:
        assert "IA" not in text and "Claude" not in text
    assert "PETG" in yt["description"] and "0,16 mm" in yt["description"]

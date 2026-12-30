"""A file name with accents reaches the CC2 as ASCII, whichever printer class does the upload."""

import asyncio

from elegoo_lab import app


class _Base:
    async def upload_file(self, _path, *, remote_name=None, **_kw):
        return ("base", remote_name)


class _CC2(_Base):  # like pycentauri's CC2Printer: its own upload_file, overriding the base one
    async def upload_file(self, _path, *, remote_name=None, **_kw):
        return ("cc2", remote_name)


def test_subclass_upload_gets_an_ascii_name():
    for cls in (_Base, _CC2):
        app._install_ascii_upload(cls)
    who, name = asyncio.run(
        _CC2().upload_file(
            "/tmp/x.gcode", remote_name="Présentoir Maxijet - flamme-bâton, à plat.gcode"
        )
    )
    assert who == "cc2" and name.isascii() and name.endswith(".gcode")
    assert (
        asyncio.run(_Base().upload_file("/tmp/plain.gcode"))[1] == "plain.gcode"
    )  # ASCII names unchanged


def test_printer_ascii_name_finds_the_library_file(tmp_path, monkeypatch):
    from elegoo_lab import config, launch

    monkeypatch.setattr(config, "MODELS_DIR", tmp_path)
    real = "Présentoir AllStars - 1 socle (argent)_0.16mm_PLA.gcode"
    (tmp_path / real).write_text(";")
    (tmp_path / "plain.gcode").write_text(";")
    assert launch.library_name(launch.printer_name(real)) == real
    assert launch.library_name("/local/" + launch.printer_name(real)) == real
    assert launch.library_name("plain.gcode") == "plain.gcode"
    assert launch.library_name("ailleurs.gcode") == "ailleurs.gcode"  # started elsewhere: unchanged
    assert launch.library_name("") == ""


def test_an_unreadable_library_leaves_the_name_as_it_came(tmp_path, monkeypatch):
    from elegoo_lab import config, launch

    monkeypatch.setattr(config, "MODELS_DIR", tmp_path / "absent")
    assert launch.library_name("piece_abc123.gcode") == "piece_abc123.gcode"

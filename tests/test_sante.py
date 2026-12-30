"""The workshop must run for weeks: memory given back, data never lost, failures seen."""

import asyncio
import json
import os
import socket
import threading
import time

import pytest

from elegoo_lab import alerts, cli, config, sante, slicer, stock, thumbnail


def test_a_damaged_file_is_set_aside_not_overwritten(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "MODELS_DIR", tmp_path)
    f = tmp_path / ".bobines.json"
    f.write_text('{"trays": {"0": {"restant_g": 512')  # cut by a power failure of an older version
    stock.save(stock.load())
    kept = list(tmp_path.glob(".bobines.json.abime-*"))
    assert len(kept) == 1 and "512" in kept[0].read_text()
    assert json.loads(f.read_text())["trays"]["0"]["restant_g"] == stock.SPOOL_G


def test_a_disk_error_is_not_an_empty_stock(tmp_path):
    with pytest.raises(OSError):
        config.read_json(
            tmp_path, {}
        )  # unreadable for the system: saving after it would erase good data
    assert config.read_json(tmp_path / "rien.json", []) == []


def test_the_thumbnail_never_leaves_half_a_gcode(tmp_path, monkeypatch):
    g = tmp_path / "a.gcode"
    g.write_text("; HEADER_BLOCK_END\nG1 X1\n")
    g.chmod(0o644)

    def full(*_a):
        raise OSError(28, "No space left on device")

    with monkeypatch.context() as m:
        m.setattr(os, "fsync", full)
        with pytest.raises(OSError):
            thumbnail.inject(g, b"png")
    assert g.read_text() == "; HEADER_BLOCK_END\nG1 X1\n" and len(list(tmp_path.iterdir())) == 1
    thumbnail.inject(g, b"png")
    assert "THUMBNAIL_BLOCK_START" in g.read_text() and g.stat().st_mode & 0o777 == 0o644


def test_caches_are_emptied_only_when_memory_is_short(monkeypatch):
    cache = {1: 2}
    monkeypatch.setattr(sante, "_clear", [cache.clear])
    asyncio.run(sante.menage(10**6))
    assert cache
    asyncio.run(sante.menage(1))
    assert not cache and sante.memoire_mb() > 0


def test_the_watchdog_hears_the_workshop(tmp_path, monkeypatch):
    assert sante.signaler("WATCHDOG=1") is False  # not run by systemd
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as s:
        s.bind(str(tmp_path / "n"))
        s.settimeout(3)
        monkeypatch.setenv("NOTIFY_SOCKET", str(tmp_path / "n"))

        async def run():
            t = asyncio.create_task(sante.boucle())
            await asyncio.sleep(0.05)
            t.cancel()

        asyncio.run(run())
        assert s.recv(99) == b"WATCHDOG=1"


def test_port_taken_is_seen():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        s.listen()
        port = s.getsockname()[1]
        assert cli._port_pris("127.0.0.1", port)
    assert not cli._port_pris("127.0.0.1", port)


def test_our_own_trouble_is_not_blamed_on_the_printer(monkeypatch, tmp_path):
    """Disk full while saving a timelapse picture: the print is still followed, « Imprimante muette » is not said."""
    monkeypatch.setattr(config, "MODELS_DIR", tmp_path)
    monkeypatch.setattr(alerts, "POLL_S", 0.01)
    calls = []

    async def status():
        calls.append(1)
        raise_later = type(
            "S", (), {"raw": {}, "print_status": 13, "progress": 5, "filename": "a.gcode"}
        )
        return raise_later()

    w = alerts.Watcher(status)
    monkeypatch.setattr(w, "observe", lambda *a: (_ for _ in ()).throw(OSError(28, "disque plein")))

    async def run():
        t = asyncio.create_task(w.run())
        await asyncio.sleep(0.2)
        t.cancel()

    asyncio.run(run())
    assert len(calls) > 3 and not any("muette" in x["text"] for x in w.term)


def test_a_background_failure_is_written_down(caplog):
    async def boom():
        raise RuntimeError("vidéo ratée")

    async def run():
        alerts._fond(boom())
        assert alerts._taches
        await asyncio.sleep(0.02)

    asyncio.run(run())
    assert "vidéo ratée" in caplog.text and not alerts._taches


def test_at_most_two_slicings_at_once():
    seen, now, lock = [], [0], threading.Lock()

    def one():
        with slicer._SLICES:
            with lock:
                now[0] += 1
                seen.append(now[0])
            time.sleep(0.02)
            with lock:
                now[0] -= 1

    ts = [threading.Thread(target=one) for _ in range(6)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert len(seen) == 6 and max(seen) == 2

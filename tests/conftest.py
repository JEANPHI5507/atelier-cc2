import pytest


@pytest.fixture(autouse=True)
def own_settings_untouched(monkeypatch, tmp_path_factory):
    """Tests never read nor write the workshop's real config.toml and library (its language, spools, gallery...)."""
    from elegoo_lab import config

    root = tmp_path_factory.mktemp("atelier")
    (root / "models").mkdir()
    monkeypatch.setattr(config, "CONFIG_FILE", root / "config.toml")
    monkeypatch.setattr(config, "MODELS_DIR", root / "models")


@pytest.fixture(autouse=True)
def fresh_slicer_profiles():
    """The slicer's profile index is cached for the process: one test's (fake or real) OrcaSlicer must not
    answer for the next, which may have none. Every 3MF written reads it (per-object settings)."""
    from elegoo_lab import slicer

    slicer._index.cache_clear()
    yield
    slicer._index.cache_clear()


@pytest.fixture(autouse=True)
def no_own_spools(monkeypatch, tmp_path_factory):
    """The workshop's own spool list (models/.mes_bobines.json) must not change what tests see."""
    from elegoo_lab import catalog

    empty = tmp_path_factory.mktemp("catalogue") / ".mes_bobines.json"
    monkeypatch.setattr(catalog, "_file", lambda: empty)


@pytest.fixture
def fake_printer_env(monkeypatch):
    """Dashboard config pointing at the test double (no connection is made until the app starts)."""
    import fakeprinter

    monkeypatch.setenv("CC2_HOST", fakeprinter.SIM_HOST)
    monkeypatch.setenv("CC2_ACCESS_CODE", fakeprinter.SIM_CODE)
    monkeypatch.setenv("CC2_SERIAL", fakeprinter.SIM_SERIAL)
    fakeprinter.patch_pycentauri()


@pytest.fixture
def sans_outils_locaux(monkeypatch, tmp_path_factory):
    """As on a fresh clone: no OrcaSlicer in tools/ and no anti-failure model, whatever this machine has installed
    (``make slicer`` / ``make ia``). For tests that check the messages shown when they are missing.
    """
    from elegoo_lab import slicer, vision

    vide = tmp_path_factory.mktemp("outils")
    monkeypatch.setattr(slicer, "TOOLS", vide / "orcaslicer")
    monkeypatch.setattr(vision, "model_path", lambda: vide / "obico" / "model.onnx")

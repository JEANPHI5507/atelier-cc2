"""Interface tests: a real browser clicks through a throw-away workshop.

A fake printer and a dashboard run on their own ports, with their own library and config, so the
workshop in use is never touched. Uses the system Chrome through Playwright; skipped without it.
"""

import json
import os
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import pytest
import trimesh


def _find_chrome() -> str | None:
    found = shutil.which("google-chrome") or shutil.which("chromium")
    if found:
        return found
    try:  # fallback: the browser shipped by playwright itself
        from playwright.sync_api import sync_playwright

        with sync_playwright() as p:
            return p.chromium.executable_path
    except Exception:
        return None


CHROME = _find_chrome()
pytestmark = pytest.mark.skipif(not CHROME, reason="Chrome absent")
TESTS = Path(__file__).parent


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _wait(url: str, timeout: float = 40) -> None:
    end = time.time() + timeout
    while time.time() < end:
        try:
            urllib.request.urlopen(url, timeout=2)
            return
        except Exception:
            time.sleep(0.3)
    raise RuntimeError(f"{url} ne répond pas")


@pytest.fixture(scope="module")
def site(tmp_path_factory):
    root = tmp_path_factory.mktemp("atelier")
    lib = root / "models"
    lib.mkdir()
    trimesh.creation.box((20, 20, 20)).export(lib / "cube.stl")
    cube = trimesh.creation.box((20, 20, 20))  # same cube, one face removed: an open mesh to repair
    trimesh.Trimesh(cube.vertices, cube.faces[:-1], process=False).export(lib / "ouvert.stl")
    two = trimesh.creation.box((20, 20, 20))  # a two-colour cube for the brush
    two.unmerge_vertices()
    two.visual = trimesh.visual.ColorVisuals(
        two, face_colors=[[200, 0, 0, 255]] * 6 + [[0, 120, 0, 255]] * 6
    )
    two.export(lib / "deux.glb")
    sample = Path(__file__).parents[1] / "models" / "calibration_cube_20mm_0.20mm_PLA.gcode"
    if sample.exists():  # a ready G-code for the slicing view
        shutil.copy(sample, lib / "essai.gcode")
    env = {
        **os.environ,
        "CC2_MODELS": str(lib),
        "CC2_CONFIG": str(root / "config.toml"),
        "CC2_SIM_PORT": str(_free_port()),
        "CC2_SIM_HTTP_PORT": str(_free_port()),
    }
    port = _free_port()
    sim = subprocess.Popen(
        [sys.executable, str(TESTS / "fakeprinter.py"), "--seconds", "12"],
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    time.sleep(1.0)
    dash = subprocess.Popen(
        [sys.executable, str(TESTS / "run_dash.py"), "--control", "dash", "--port", str(port)],
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    base = f"http://127.0.0.1:{port}"
    try:
        _wait(base + "/lab/")
        _wait(base + "/status")
        yield {"base": base, "lib": lib}
    finally:
        for p in (dash, sim):
            p.terminate()
            try:
                p.wait(10)
            except subprocess.TimeoutExpired:
                p.kill()


@pytest.fixture(scope="module")
def browser():
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        b = p.chromium.launch(
            executable_path=CHROME,
            headless=True,
            args=["--use-angle=swiftshader", "--enable-unsafe-swiftshader"],
        )  # WebGL without a GPU
        new_context = b.new_context

        def in_workshop(*a, **kw):  # tests: onglet Atelier, pas le tableau de bord
            c = new_context(*a, **kw)
            if not kw.get("is_mobile"):  # un téléphone garde son onglet d'accueil
                c.add_init_script(
                    "try{if(!localStorage.getItem('cc2-tab'))localStorage.setItem('cc2-tab','lab')}catch(e){}"
                )
            return c

        b.new_context = in_workshop
        yield b
        b.close()


@pytest.fixture
def page(browser, site):
    ctx = browser.new_context(locale="fr-FR", viewport={"width": 1366, "height": 860})
    pg = ctx.new_page()
    pg.errors = []
    pg.on("pageerror", lambda e: pg.errors.append(str(e)))
    pg.on(
        "console",
        lambda m: (
            m.type == "error"
            and "WebGL" not in m.text
            and "404" not in m.text
            and pg.errors.append(m.text)
        ),
    )
    pg.goto(site["base"] + "/lab/")
    pg.wait_for_selector("#files .file")
    yield pg
    ctx.close()


def api(site, path, body=None):
    req = urllib.request.Request(
        site["base"] + path,
        method="POST" if body is not None else "GET",
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Content-Type": "application/json"},
    )
    return json.loads(urllib.request.urlopen(req, timeout=30).read())


def test_every_tab_opens_without_script_errors(page):
    for tab, marker in (("start", "#start"), ("ui", "#pv"), ("gal", "#gal"), ("lab", "#lab")):
        page.click(f"#t-{tab}")
        page.wait_for_selector(f"{marker}:not([hidden])")
        page.wait_for_timeout(600)
    page.click("#ev-open")
    page.wait_for_selector("#ev[open]")
    assert page.errors == []


def test_from_model_to_print(page, site):
    page.click("#files .file[data-n='cube.stl']")
    # one colour, no colour of its own: the spool already in the CANVAS is picked without asking
    page.wait_for_selector("#c-match:has-text('Imprimé avec la bobine chargée 1')")
    assert "PLA Silk Blanc" in page.inner_text("#c-spools")
    page.wait_for_selector("#usage [data-usage='fonctionnel']")
    page.click("#usage [data-usage='fonctionnel']")
    assert page.input_value("#quality") == "0.20mm Strength"
    page.wait_for_selector("#advice .ah:has-text('Conseiller')", timeout=20000)
    page.click("#go")
    page.wait_for_selector("#result .result .stats", timeout=120000)
    assert " g" in page.inner_text("#result .stats")
    page.click("#result [data-send='start']")
    page.wait_for_selector("#launch[open] #ln-go")
    page.check("#ln-level")
    page.click("#ln-go")
    page.wait_for_selector("#toasts :text('Impression lancée')", timeout=60000)
    st = api(site, "/status")
    assert st["print_status"] not in (0, 8, 9)
    assert st["filename"].startswith("cube")
    assert page.errors == []


def test_printer_tab_forms_reach_the_server(page, site):
    page.click("#t-ui")
    page.wait_for_selector("#pv-trays [data-tray]")
    page.click("#pv-trays [data-tray='1']")
    page.wait_for_selector("#tray-dlg[open]")
    page.fill("#tray-left", "333")
    page.fill("#tray-price", "27")
    page.click("#tray-save")
    page.wait_for_function("!document.getElementById('tray-dlg').open")
    tray = next(t for t in api(site, "/lab/api/bobines")["trays"] if t["tray"] == 1)
    assert tray["restant_g"] == 333
    assert tray["prix_kg"] == 27
    for card in ("Surveillance par caméra", "Machine", "Entretien"):  # settings cards start folded
        page.click(f"#pv .card-h h3:text-is('{card}')")
    page.click("#sv-tl")  # timelapse off
    page.wait_for_timeout(800)
    assert api(site, "/lab/api/surveillance")["timelapse"] is False
    page.click("#sv-tl")
    page.click("#mc-check")  # machine default option
    for _ in range(25):  # the server writes it behind, occasionally slower than 800 ms
        if api(site, "/lab/api/lancement")["printer_check"] is False:
            break
        page.wait_for_timeout(200)
    else:
        raise AssertionError("printer_check n'est pas passé à False")
    if page.is_visible("#mt-list .mt-more > summary"):  # tasks that are not due are folded away
        page.click("#mt-list .mt-more > summary")
    page.click("#mt-list [data-mt='plateau']")
    page.wait_for_selector("#toasts :text('Entretien noté')")
    assert page.errors == []


def test_firmware_limits_are_listed_on_the_printer_tab(page, site):
    page.click("#t-ui")
    page.click("#pv .card-h h3:text-is('Machine')")  # the settings cards start folded
    page.wait_for_selector("#fw-blocked li", timeout=20000)
    assert "homing" in page.inner_text("#fw-blocked")
    assert page.errors == []


def test_nozzle_position_is_shown(page):
    page.click("#t-ui")
    page.wait_for_selector("#pv-pos:not([hidden])", timeout=20000)
    page.wait_for_function("document.getElementById('pv-pos-x').textContent !== '–'")
    x = float(page.text_content("#pv-pos-x").replace(",", "."))
    assert 0 <= x <= 256
    assert page.get_attribute("#pv-pos-dot", "cx") != "-50"
    assert page.errors == []


def test_phone_layout(browser, site):
    ctx = browser.new_context(
        viewport={"width": 375, "height": 812}, is_mobile=True, has_touch=True
    )
    pg = ctx.new_page()
    pg.goto(site["base"] + "/lab/")
    pg.wait_for_selector(
        "#dash:not([hidden]), #pv:not([hidden])"
    )  # a phone opens on the dashboard (or the printer while it prints)
    assert not pg.is_visible("#t-start")  # the first-day guide is for the PC
    width = "document.documentElement.scrollWidth"
    for tab in ("lab", "ui", "gal"):
        pg.click(f"#t-{tab}")
        pg.wait_for_timeout(700)
        assert pg.evaluate(width) <= 376, f"débordement horizontal dans l'onglet {tab}"
    pg.click("#t-lab")
    pg.wait_for_selector("#files .file")
    assert pg.is_visible("#mnav")
    pg.click("#files .file[data-n='cube.stl']")
    pg.wait_for_function("document.getElementById('lab').dataset.m === 'view'")
    pg.click("#mnext")
    assert pg.evaluate("document.getElementById('lab').dataset.m") == "prep"
    ctx.close()


@pytest.mark.parametrize("width", [375, 700, 820])
def test_phone_finished_print_message_leaves_the_button_free(browser, site, width):
    """The « Faire le bilan » message stays until it is answered: it must not sit on « Préparer l'impression »."""
    ctx = browser.new_context(
        locale="fr-FR", viewport={"width": width, "height": 812}, is_mobile=True, has_touch=True
    )
    # the workshop's event stream replaced by one finished print, whenever the test asks for it
    ctx.add_init_script(
        "window.EventSource = class { constructor() { this.on = {}; window.fakeEvents = this; }"
        " addEventListener(k, f) { this.on[k] = f; } close() {} };"
    )
    pg = ctx.new_page()
    pg.goto(site["base"] + "/lab/")
    pg.click("#t-lab")
    pg.click("#files .file[data-n='cube.stl']")
    pg.wait_for_function("document.getElementById('lab').dataset.m === 'view'")
    done = {"level": "ok", "kind": "done", "title": "Impression terminée", "bilan": "x"}
    pg.evaluate("e => window.fakeEvents.on.alerte({data: JSON.stringify(e)})", done)
    message = pg.locator("#toasts .toast").last
    message.wait_for()
    a, b = message.bounding_box(), pg.locator("#mnext").bounding_box()
    assert a["y"] >= 0 and a["y"] + a["height"] <= b["y"]
    pg.click("#mnext", timeout=3000)
    assert pg.evaluate("document.getElementById('lab').dataset.m") == "prep"
    assert message.is_visible()  # still there to answer
    ctx.close()


def test_finished_print_lands_in_gallery(page, site):
    for _ in range(60):  # the simulator prints in ~12 s
        if any(e["issue"] != "en cours" for e in api(site, "/lab/api/galerie")):
            break
        time.sleep(1)
    page.click("#t-gal")
    page.wait_for_selector("#gal-list .gcard")
    assert "cube" in page.inner_text("#gal-list")
    assert page.errors == []


def test_tablet_dashboard(browser, site):
    ctx = browser.new_context(viewport={"width": 1280, "height": 800}, has_touch=True)
    pg = ctx.new_page()
    errors = []
    pg.on("pageerror", lambda e: errors.append(str(e)))
    pg.goto(site["base"] + "/lab/tableau.html")
    pg.click("#go")
    pg.wait_for_function("document.getElementById('state').textContent !== '…'")
    pg.wait_for_selector("#spools .sp")
    assert pg.inner_text("#temps").count("°") >= 3
    assert pg.evaluate("document.documentElement.scrollWidth") <= 1280
    if (
        pg.evaluate("document.getElementById('idle').hidden") is False
    ):  # nothing printing: last print shown
        pg.wait_for_selector("#last b, #last .note")
    pg.click("#b-night")
    assert pg.evaluate("document.body.classList.contains('nuit')")
    pg.click("#b-night")
    pg.click("#back")  # back to the workshop…
    pg.wait_for_url("**/lab/")
    pg.wait_for_selector("#files .file")
    pg.click("#board-open")  # …and to the dashboard, same window
    pg.wait_for_url("**/lab/tableau.html")
    assert errors == []
    ctx.close()


@pytest.mark.parametrize("width", [700, 1024])
def test_no_sideways_scroll_on_tablet_widths(browser, site, width):
    ctx = browser.new_context(viewport={"width": width, "height": 800})
    pg = ctx.new_page()
    pg.goto(site["base"] + "/lab/")
    pg.wait_for_selector("#files .file")
    for tab in ("lab", "ui", "gal", "start"):
        pg.click(f"#t-{tab}")
        pg.wait_for_timeout(400)
        assert (
            pg.evaluate("document.documentElement.scrollWidth") <= width
        ), f"{tab} déborde à {width} px"
    ctx.close()


def test_interface_files_are_revalidated(site):
    for path in ("/lab/", "/lab/js/app.js", "/lab/css/app.css", "/lab/tableau.html"):
        r = urllib.request.urlopen(site["base"] + path)
        assert (
            r.headers["Cache-Control"] == "no-cache"
        ), path  # an update reaches the tablet at once


def test_a_turned_part_stays_on_the_plate(page, site):
    """A part away from its file's origin shows centred on the plate; laid down or turned, it stays there, resting on it."""
    tour = trimesh.creation.box((10, 10, 80))
    tour.apply_translation((60, 40, 40))  # away from the file's origin, like most exported 3MF
    tour.export(site["lib"] / "tour.stl")
    page.reload()
    page.click("#files .file[data-n='tour.stl']")
    page.wait_for_selector("#orients [data-orient]", timeout=30000)
    page.wait_for_timeout(1000)
    where = """() => Promise.all([import('/lab/js/lab.js'), import('three')]).then(([m, T]) => {
               const b = new T.Box3().setFromObject(m.current), c = b.getCenter(new T.Vector3()); return [c.x, c.y, b.min.z, b.max.z - b.min.z]; })"""
    x0, y0, z0, h0 = page.evaluate(where)
    assert abs(x0) < 0.5
    assert abs(y0) < 0.5
    assert abs(z0) < 0.1
    assert h0 > 70
    for k in range(
        page.locator("#orients [data-orient]").count()
    ):  # every way to lay it, then turned on the plate
        page.click(f"#orients [data-orient='{k}']")
        page.click("#rot [data-rot='2']")
        x, y, z, h = page.evaluate(where)
        assert abs(x - x0) < 0.5 and abs(y - y0) < 0.5 and abs(z) < 0.1, (k, x, y, z)
    assert page.errors == []


def test_add_a_piece_then_resize_it_on_the_plate(page, site):
    """« + Pièce » puts another library model beside this one; in « Déplacer » a touched piece gets its size slider."""
    trimesh.creation.cylinder(radius=6, height=30).export(site["lib"] / "pion.stl")
    page.reload()
    page.evaluate(
        """() => {
        const el = document.getElementById('chat-sec');
        const mo = new MutationObserver(() => {
            if (el.hidden) return;
            mo.disconnect();
            el.hidden = true;
            mo.observe(el, { attributes: true, attributeFilter: ['hidden'] }); });
        mo.observe(el, { attributes: true, attributeFilter: ['hidden'] }); }"""
    )  # the chat floats over the tools and reopens at each model pick
    page.click("#files .file[data-n='cube.stl']")
    page.wait_for_selector("#vtools [data-vt='add']:not([hidden])", timeout=30000)
    page.click("#vtools [data-vt='add']")
    page.click("#addp-list [data-addp='pion.stl']")
    page.wait_for_selector("#files .file.sel[data-n='cube + pion.3mf']", timeout=30000)
    page.wait_for_selector("#vtools [data-vt='move']:not([hidden])", timeout=30000)
    page.wait_for_timeout(800)
    page.click("#vtools [data-vt='move']")
    page.wait_for_timeout(800)
    # touch the cylinder: aim at its centre on screen
    xy = page.evaluate(
        """() => Promise.all([import('/lab/js/lab.js'), import('three')]).then(([m, T]) => {
        const g = m.current; g.updateMatrixWorld(true); let mesh; g.traverse(o => { if (o.isMesh && !mesh) mesh = o; });
        const r = m.mview ? null : null, box = new T.Box3(), v = new T.Vector3(), pos = mesh.geometry.attributes.position;
        return fetch('/lab/api/models/' + encodeURIComponent('cube + pion.3mf') + '/pieces').then(x => x.json()).then(rs => {
          const p = rs[1]; for (let i = p.first * 3; i < (p.first + p.count) * 3; i++) box.expandByPoint(v.fromBufferAttribute(pos, i).applyMatrix4(mesh.matrixWorld));
          const c = box.getCenter(new T.Vector3()); c.z = box.max.z; c.project(m.cam);
          const rect = document.querySelector('#stage canvas').getBoundingClientRect();
          return [rect.left + (c.x + 1) / 2 * rect.width, rect.top + (1 - c.y) / 2 * rect.height]; }); })"""
    )
    page.mouse.click(*xy)
    page.wait_for_selector("#pc-panel:not([hidden])")
    assert page.inner_text("#pc-name") == "pion"
    page.click("#pc-panel [data-pc='150']")
    assert page.input_value("#pc-pct") == "150"
    body = page.evaluate("() => import('/lab/js/lab.js').then(m => m.prepBody())")
    assert body["scales"] == {"1": 1.5}
    page.click("#vtools [data-vt='regroup']")
    assert page.input_value("#pc-pct") == "100"
    assert page.errors == []


def test_pick_how_the_part_lies(page):
    page.click("#files .file[data-n='cube.stl']")
    page.wait_for_selector("#orients [data-orient]", timeout=30000)
    assert page.locator("#orients .orient").count() == 6
    assert page.locator("#orients .best").count() == 1
    page.click("#orients [data-orient='4']")
    assert page.inner_text("#rot-v") == "sur le côté droit"
    page.click("#rot [data-rot='2']")
    assert "tournée de 90°" in page.inner_text("#rot-v")
    page.click("#rot [data-rot='reset']")
    assert page.inner_text("#rot-v") == "telle quelle"
    assert page.errors == []


@pytest.mark.parametrize("size", [(1280, 800), (1024, 768)])
def test_slicing_view_on_a_tablet(browser, site, size):
    if not (site["lib"] / "essai.gcode").exists():
        pytest.skip("pas de G-code d'exemple")
    ctx = browser.new_context(viewport={"width": size[0], "height": size[1]}, has_touch=True)
    pg = ctx.new_page()
    pg.goto(site["base"] + "/lab/")
    pg.wait_for_selector("#files .file")
    pg.click("#t-lab")
    pg.click("#files .file[data-n='essai.gcode']")
    pg.wait_for_selector("#layerbar:not([hidden])", timeout=30000)
    pg.wait_for_function("+document.getElementById('layer').max > 1", timeout=30000)  # paths loaded
    bar = pg.evaluate(
        """() => { const r = e => document.querySelector(e).getBoundingClientRect();
        return { range: r('#layer').width, stage: r('#stage').width, lv: r('#lv').right, steps: r('.lsteps').left,
                 sameRow: Math.abs(r('#lv').top - r('.lsteps').top) < 8, right: r('#layerbar').right, stageRight: r('#stage').right }; }"""
    )
    assert bar["range"] > 0.7 * (bar["stage"] - 60), bar  # the slider has its own full row
    assert (
        not bar["sameRow"] or bar["lv"] <= bar["steps"]
    ), bar  # the text never runs under the buttons
    assert bar["right"] <= bar["stageRight"] + 1, bar  # the bar stays inside the 3D view
    assert pg.evaluate("document.documentElement.scrollWidth") <= size[0]
    pg.fill("#layer", "10")
    pg.dispatch_event("#layer", "input")
    assert pg.inner_text("#lv").startswith("Couche 10")
    ctx.close()


def test_library_views_rename_and_bulk_delete(page, site):
    lib = site["lib"]
    for n in ("a_supprimer.stl", "b_supprimer.stl"):
        trimesh.creation.box((5, 5, 5)).export(lib / n)
    page.reload()
    page.wait_for_selector("#files .file[data-n='a_supprimer.stl']")
    page.click("#lib-view [data-view='modeles']")
    assert page.locator("#files .file[data-n$='.gcode']").count() == 0
    page.click("#lib-view [data-view='tout']")
    page.click("#files .file[data-n='a_supprimer.stl']")
    page.once("dialog", lambda d: d.accept("a_renomme"))
    page.click("#prep [data-ren]")
    page.wait_for_selector("#files .file[data-n='a_renomme.stl']")
    page.click("#lib-more")
    page.click("#lib-menu [data-act='select']")
    page.click("#files .file[data-n='a_renomme.stl']")
    page.click("#files .file[data-n='b_supprimer.stl']")
    assert page.inner_text("#bulk-n") == "2 sélectionnés"
    page.once("dialog", lambda d: d.accept())
    page.click("#bulk-del")
    page.wait_for_selector("#toasts :text('2 fichiers supprimés')")
    assert not (lib / "a_renomme.stl").exists()
    assert not (lib / "b_supprimer.stl").exists()
    assert page.errors == []


def test_viewer_tools(page, site):
    page.click("#files .file[data-n='cube.stl']")
    page.wait_for_selector("#vtools:not([hidden])", timeout=30000)
    page.click("#vtools [data-cam='face']")
    assert "on" in page.get_attribute("#vtools [data-cam='face']", "class")
    page.click("#vtools [data-vt='dims']")
    assert page.inner_text("#vdims") == "largeur 20 × profondeur 20 × hauteur 20 mm"
    page.click("#vtools [data-vt='over']")
    assert "on" in page.get_attribute("#vtools [data-vt='over']", "class")
    if (site["lib"] / "essai.gcode").exists():
        page.click("#files .file[data-n='essai.gcode']")
        page.wait_for_selector("#layerbar:not([hidden])", timeout=30000)
        page.wait_for_function("+document.getElementById('layer').max > 1", timeout=30000)
        assert page.is_hidden("#vtools [data-vt='over']")  # model-only tools leave the slicing view
        page.fill("#layer", "1")
        page.dispatch_event("#layer", "input")
        page.click("#lplay")
        page.wait_for_function("+document.getElementById('layer').value > 5")
        page.click("#lplay")  # pause
        page.check("#show-single")
        assert "on" in page.get_attribute("#vtools [data-cam='top']", "class")
    assert page.errors == []


def test_measure_between_two_picked_points(page, site):
    page.click("#files .file[data-n='cube.stl']")
    page.wait_for_selector("#vtools [data-vt='mesure']:not([hidden])", timeout=30000)
    page.click("#vtools [data-vt='mesure']")
    box = page.locator("#stage canvas").bounding_box()
    cx, cy = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
    page.mouse.move(cx - 35, cy)
    page.mouse.down()
    page.mouse.up()  # first point on the piece
    page.wait_for_selector("#vmeas:not([hidden])")
    assert "2e point" in page.inner_text("#vmeas")
    page.mouse.move(cx + 35, cy)
    page.mouse.down()
    page.mouse.up()  # second point: the distance shows up
    page.wait_for_function(
        "document.getElementById('vmeas').textContent.includes('mm')", timeout=10000
    )
    mm = float(page.inner_text("#vmeas").replace(" mm", "").replace(",", "."))
    assert 0.1 < mm < 35  # something sane across a 20 mm cube
    page.mouse.move(cx, cy + 20)
    page.mouse.down()
    page.mouse.up()  # another click starts a new measure
    page.wait_for_function("document.getElementById('vmeas').textContent.includes('2e')")
    page.click("#vtools [data-vt='mesure']")  # leaving the mode clears everything
    assert page.is_hidden("#vmeas")
    assert page.errors == []


def test_open_mesh_is_repaired_with_one_click(page, site):
    page.click("#files .file[data-n='ouvert.stl']")
    page.wait_for_selector("#chips [data-repair]", timeout=20000)  # the chip offers the repair too
    page.wait_for_selector("#advice .w:has-text('Maillage ouvert') [data-fix]", timeout=20000)
    page.click("#advice [data-also]")  # see where it is open
    page.wait_for_selector("#advice [data-also]:has-text('Masquer les défauts')", timeout=20000)
    page.wait_for_selector("#toasts :text('1 trou')")
    page.click("#advice .w:has-text('Maillage ouvert') [data-fix]")
    page.wait_for_selector("#toasts :text('Copie réparée créée')", timeout=60000)
    page.wait_for_selector("#files .file[data-n='ouvert_repare.stl']")
    page.wait_for_selector(
        "#advice .w:has-text('Maillage ouvert')", state="detached", timeout=20000
    )  # re-checked on the copy
    page.wait_for_selector("#advice .ah:has-text('Conseiller :')", timeout=20000)
    page.wait_for_selector("#advice .w.note:has-text('1 trou rebouché')")
    assert not page.query_selector("#chips [data-repair]")
    page.click("#advice [data-orig]")  # back to the original in one click
    page.wait_for_selector("#chips [data-repair]", timeout=20000)
    assert page.errors == []


def test_brush_repaints_a_coloured_model(page, site):
    page.click("#files .file[data-n='deux.glb']")
    page.wait_for_selector("#vtools [data-vt='paint']:not([hidden])", timeout=30000)
    page.click("#vtools [data-vt='paint']")
    page.wait_for_selector("#paintbar:not([hidden])")
    # the brush offers the model's colours plus every spool colour loaded in the CANVAS, deduplicated by hex
    page.wait_for_selector(
        "#pb-sw button[data-key='#E9E9E7']", timeout=15000
    )  # the CANVAS answer lands after the bar opens
    for hex in ("#E9E9E7", "#F2A900", "#D22630", "#008755"):  # the simulator's four trays
        assert page.locator(f"#pb-sw button[data-key='{hex}']").count() == 1
    page.fill("#pb-size", "20")
    box = page.locator("#stage canvas").bounding_box()
    cx, cy = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
    page.mouse.move(cx, cy)
    page.mouse.down()
    page.mouse.move(cx + 6, cy + 4)
    page.mouse.up()
    page.wait_for_function("!document.querySelector('#pb-save').disabled")
    page.click("#pb-undo")
    assert page.is_disabled("#pb-save")  # the stroke is undone
    page.mouse.move(cx, cy)
    page.mouse.down()
    page.mouse.up()
    page.click("#pb-save")
    page.wait_for_selector("#toasts :text('Retouche enregistrée')", timeout=60000)
    page.wait_for_selector("#paintbar", state="hidden")
    assert (Path(site["lib"]) / ".retouches" / "deux.glb.json").is_file()
    assert page.errors == []


def test_supports_and_seam_brush_on_any_model(page, site):
    page.click(
        "#files .file[data-n='cube.stl']"
    )  # a plain STL: one model colour, plus the CANVAS spools
    page.wait_for_selector("#vtools [data-vt='marks']:not([hidden])", timeout=30000)
    assert not page.is_hidden("#vtools [data-vt='paint']")
    page.click("#vtools [data-vt='paint']")  # the colour brush offers the CANVAS colours too
    page.wait_for_selector("#paintbar:not([hidden])")
    page.wait_for_selector("#pb-sw button[data-key='#E9E9E7']", timeout=15000)
    for hex in ("#E9E9E7", "#F2A900", "#D22630", "#008755"):
        assert page.locator(f"#pb-sw button[data-key='{hex}']").count() == 1
    assert page.locator("#pb-sw button[data-key='#C0C0C0']").count() == 1  # the STL's own grey
    page.click("#vtools [data-vt='paint']")  # close it
    page.wait_for_selector("#paintbar", state="hidden")
    page.click("#vtools [data-vt='marks']")
    page.wait_for_selector("#paintbar:not([hidden])")
    assert page.locator("#pb-sw button").count() == 4  # support, never, seam, eraser
    page.fill("#pb-size", "20")
    box = page.locator("#stage canvas").bounding_box()
    # the cube sits a little above the middle of a tall, narrow view (sidebar layout)
    cx, cy = box["x"] + box["width"] / 2, box["y"] + box["height"] * 0.42
    page.mouse.move(cx, cy)
    page.mouse.down()
    page.mouse.up()
    page.click("#pb-sw button[data-key='couture']")
    page.mouse.move(cx + 40, cy + 30)
    page.mouse.down()
    page.mouse.up()
    page.click("#pb-save")
    page.wait_for_selector("#toasts :text('Faces enregistrées')", timeout=60000)
    marks = json.loads((Path(site["lib"]) / ".marques" / "cube.stl.json").read_text())
    assert marks.get("support")
    assert set(marks) <= {"support", "couture"}
    page.click("#vtools [data-vt='marks']")  # painted faces come back in their colour
    page.wait_for_selector("#paintbar:not([hidden])")
    page.on("dialog", lambda d: d.accept())
    page.click("#pb-reset")
    page.wait_for_selector("#toasts :text('Zones peintes effacées')", timeout=60000)
    assert not (Path(site["lib"]) / ".marques" / "cube.stl.json").exists()
    assert page.errors == []


def test_drill_a_hole_through_a_model(page, site):
    page.click("#files .file[data-n='cube.stl']")
    page.wait_for_selector(
        "#vtools [data-vt='marks']:not([hidden])", timeout=30000
    )  # the 3D view is up
    page.click("#add-shape")
    page.wait_for_selector("#shp[open]")
    assert page.is_hidden("#shp-col-f")
    assert page.is_hidden("#shp-d-f")
    page.fill("#shp-w", "6")
    page.select_option("#shp-kind", "cube")
    assert page.is_visible("#shp-d-f")
    page.select_option("#shp-kind", "cylindre")
    page.click("#shp-go")
    page.wait_for_selector("#toasts :text('Nouveau fichier')", timeout=60000)
    assert (Path(site["lib"]) / "cube_perce.3mf").is_file()
    page.wait_for_selector("#files .file.sel[data-n='cube_perce.3mf']", timeout=30000)
    assert page.errors == []


def test_make_preview_follows_the_sizes(page, site):
    """Créer: the 3D preview and its size follow the fields; the part lands in the library."""
    page.click("#make-open")
    page.wait_for_selector("#make-size:has-text('Sur le plateau')")
    first = page.text_content("#make-size")
    field = page.locator("#make-fields [data-mk]").first
    field.fill("150")
    page.wait_for_function("t => document.querySelector('#make-size').textContent !== t", arg=first)
    assert "150 ×" in page.text_content("#make-size")
    field.fill("999")  # out of range: said in red, creation blocked
    page.wait_for_selector("#make-size.bad")
    assert page.is_disabled("#make-go")
    page.errors.clear()  # that refusal is the server's expected 422
    page.click("[data-kind='etiquette']")
    page.wait_for_selector("#make-size:not(.bad):has-text('Sur le plateau')")
    page.click("#make-go")
    page.wait_for_selector("#files .file[data-n^='etiquette']")
    assert not page.errors


def test_make_dialog_fits_a_phone(browser, site):
    """The phone bug of 2026-11-11: the made-to-measure dialog was twice the screen's width."""
    ctx = browser.new_context(
        locale="fr-FR", viewport={"width": 412, "height": 915}, is_mobile=True, has_touch=True
    )
    pg = ctx.new_page()
    pg.goto(site["base"] + "/lab/")
    pg.wait_for_selector("#files .file", state="attached")
    pg.evaluate("document.getElementById('make-open').click()")
    pg.wait_for_selector("#make-size:has-text('Sur le plateau')")
    w = pg.evaluate(
        "[document.querySelector('#make .dlg-b').scrollWidth, document.querySelector('#make').clientWidth]"
    )
    assert w[0] <= w[1] <= 412
    ctx.close()


def test_assemble_search_and_preview(page):
    """Assembler: the search narrows the list, a spool picked shows the part in the preview and counts it."""
    page.click("#asm-open")
    page.wait_for_selector("#asm-list .asm-row")
    page.fill("#asm-q", "cube")
    page.wait_for_function("document.querySelectorAll('#asm-list .asm-row').length === 1")
    page.click("#asm-list .asm-row [data-s='1']")
    page.wait_for_selector("#asm-go:has-text('Assembler 1 pièce')")
    page.wait_for_selector("#asm-size:has-text('hauteur 20 mm')")
    assert page.input_value("#asm-name") == "cube"
    assert not page.errors


def test_review_from_the_phone_link(page, site):
    """The ntfy « Faire le bilan » link opens that print's review; saving it marks the gallery card."""
    entry = site["lib"] / ".galerie" / "20261111-000000_cube"
    entry.mkdir(parents=True, exist_ok=True)
    (entry / "meta.json").write_text(
        json.dumps(
            {
                "id": entry.name,
                "fichier": "essai.gcode",
                "debut": 1794350000,
                "fin": 1794351000,
                "duree_s": 1000,
                "issue": "terminee",
                "alertes": [],
            }
        )
    )
    page.goto(site["base"] + "/lab/#bilan=" + entry.name)
    page.wait_for_selector("#bilan[open] #bl-tips li")
    page.click("#bl-rate [data-q='details'][data-n='1']")  # a low mark ticks its defect
    page.wait_for_selector("#bl-issues [data-is='fils'].on")
    page.click("#bl-rate [data-q='global'][data-n='4']")
    page.wait_for_selector("#bl-why:has-text('Fils fins')")
    page.click("#bl-go")
    page.wait_for_selector("#gal-list :text('Bilan : fils fins')")
    bilan = json.loads((entry / "meta.json").read_text())["bilan"]
    assert bilan["issues"] == ["fils"]
    assert bilan["notes"] == {"details": 1, "global": 4}
    assert not page.errors


def test_mode_debutant_hides_advanced(page):
    # config neuve du fixture -> mode débutant : #adv masqué, puis le bouton Mode affiche tout
    page.wait_for_selector("#mode")
    page.wait_for_function("document.getElementById('mode-t').textContent !== ''")
    assert page.eval_on_selector("body", "b => b.classList.contains('mode-debutant')")
    assert page.eval_on_selector("#adv", "el => getComputedStyle(el).display") == "none"
    assert page.eval_on_selector("#ln-more", "el => getComputedStyle(el).display") == "none"
    page.click("#mode")
    page.wait_for_function("!document.body.classList.contains('mode-debutant')")
    assert page.eval_on_selector("#adv", "el => getComputedStyle(el).display") != "none"
    assert page.eval_on_selector("#mode-t", "el => el.textContent") == "Avancé"
    assert page.errors == []


def test_canvas_spools_schema(page, site):
    # stock de la bobine 1 renseigné d'abord, pour que le clic ouvre la fiche
    api(
        site,
        "/lab/api/bobines/0",
        {"restant_g": 800, "poids_g": 1000, "prix_kg": 20, "nouvelle": False},
    )
    page.click("#t-ui")
    page.wait_for_selector("#pv-trays .tray", timeout=15000)
    trays = page.query_selector_all("#pv-trays .tray")
    assert len(trays) == 4
    fills = [t.query_selector("svg.spool-c circle.fill").get_attribute("fill") for t in trays]
    assert fills == ["#E9E9E7", "#F2A900", "#D22630", "#008755"]  # couleurs actuelles du simulateur
    trays[0].click()
    page.wait_for_selector("#tray-dlg[open]")
    assert "Bobine 1" in page.inner_text("#tray-t")
    page.click("#tray-dlg [data-close]")
    assert page.errors == []


def test_alerts_filters_and_history(page):
    page.click("#ev-open")
    page.wait_for_selector("#ev[open]")
    page.wait_for_selector("#ev-filters [data-lvl]")
    btns = page.query_selector_all("#ev-filters [data-lvl]")
    assert len(btns) == 4  # Toutes / Critiques / Avertissements / Info
    page.click('[data-lvl="bad"]')
    assert page.eval_on_selector('[data-lvl="bad"]', "b => b.classList.contains('on')")
    page.click('[data-lvl="all"]')
    assert page.eval_on_selector('[data-lvl="all"]', "b => b.classList.contains('on')")
    page.click("#ev-hist")  # bascule vers l'historique persisté
    page.wait_for_timeout(600)
    assert page.eval_on_selector("#ev-hist", "b => b.classList.contains('on')")
    assert page.errors == []


def test_backup_card(page):
    page.click("#t-start")
    page.wait_for_selector("#bk-status")
    page.wait_for_function(
        "document.getElementById('bk-status').textContent.trim() !== '\u2026' && document.getElementById('bk-status').textContent.trim() !== ''"
    )
    assert "Dernière sauvegarde" in page.inner_text("#bk-status")
    assert (
        page.query_selector("#bk-now") is not None and page.query_selector("#bk-auto") is not None
    )
    # le comportement des POST /sauvegarde/* est couvert par les tests core (409 sans disque, etc.)
    assert page.errors == []


def test_workflow_guide_checklist(page):
    page.click("#files .file[data-n='cube.stl']")
    page.wait_for_selector("#chat-sec:not([hidden])")
    page.click("[data-wf]")
    page.wait_for_selector(".wf .wf-step")
    steps = page.query_selector_all(".wf .wf-step")
    assert len(steps) == 5  # fiche, pose, bobines, trancher, lancer
    steps[0].click()  # fiche : GET /models/cube.stl/info
    page.wait_for_function("document.querySelector('.wf .wf-step').classList.contains('done')")
    assert "✔" in page.inner_text(".wf .wf-step")
    assert "mm" in page.inner_text(".wf .wf-step")
    assert page.errors == []


def test_help_dialog(page):
    page.click("#help-open")
    page.wait_for_selector("#help[open]")
    assert len(page.query_selector_all("#help .tuto")) == 3  # 3 tutos
    assert len(page.query_selector_all("#help .tuto-v")) == 3  # 3 SVG animés
    assert page.query_selector("#help a[href*='/tree/main/guide']") is not None
    assert "CANVAS" in page.inner_text("#help")
    page.click("#help [data-close]")
    page.wait_for_function("!document.getElementById('help').open")
    assert page.errors == []


def test_theme_auto_follows_system_scheme(browser, site):
    for scheme, theme in (("dark", "noir"), ("light", "sable")):
        ctx = browser.new_context(viewport={"width": 1366, "height": 860}, color_scheme=scheme)
        pg = ctx.new_page()
        errors = []
        pg.on("pageerror", lambda e, errs=errors: errs.append(str(e)))
        pg.goto(site["base"] + "/lab/")
        pg.wait_for_selector('[data-theme-pick="auto"]')
        pg.click('[data-theme-pick="auto"]')
        assert pg.evaluate("document.documentElement.dataset.theme") == theme  # thème résolu
        assert pg.evaluate("localStorage.getItem('cc2-theme')") == "auto"  # choix brut persisté
        assert pg.eval_on_selector('[data-theme-pick="auto"]', "b => b.classList.contains('on')")
        assert errors == []
        ctx.close()


def test_maquette_page_in_app(page, site):
    page.goto(site["base"] + "/lab/maquette/")
    page.wait_for_selector(".nav-i")
    assert len(page.query_selector_all(".nav-i")) == 6
    page.click(".spool")  # sur le tableau de bord : toast avec le stock de la bobine
    page.wait_for_selector(".toast.show")
    page.click('[data-tab="ui"]')
    page.wait_for_selector('.tab[data-tab="ui"].on')
    assert page.eval_on_selector(".tab.on", "t => t.dataset.tab") == "ui"
    th0 = page.evaluate("document.documentElement.dataset.theme")
    page.click("#theme-t")
    assert (
        page.evaluate("document.documentElement.dataset.theme") != th0
    )  # bascule sombre/clair persistée
    assert page.errors == []


def test_printer_dashboard_maquette_style(page, site):
    page.click("#t-ui")
    page.wait_for_selector("#pv-trays .tray", timeout=15000)  # données sim chargées
    assert page.inner_text("#pv-pct").strip().endswith("%")  # l'avancement en clair, plus d'anneau
    assert page.locator("#pv-cam").bounding_box()["width"] > 400  # la caméra mène l'onglet
    assert len(page.query_selector_all("#pv-job .kpis .kpi")) == 4  # 4 KPI premium
    href = page.eval_on_selector("#pv-job .card-h a[href]", "a => a.getAttribute('href')")
    assert href == "maquette/"  # lien vers la maquette servie par l'app
    assert page.errors == []


def test_all_tabs_premium_design(page, site):
    for tab in (
        "t-lab",
        "t-ui",
        "t-gal",
        "t-start",
    ):  # tous les onglets répondent avec les tokens premium
        page.click("#" + tab)
        page.wait_for_timeout(350)
        assert (
            page.eval_on_selector("header .btn", "b => getComputedStyle(b).borderRadius") == "10px"
        )
    page.click("#t-ui")
    page.wait_for_selector("#pv-job")
    assert (
        page.eval_on_selector("#pv-job", "c => getComputedStyle(c).borderRadius") == "16px"
    )  # carte premium
    page.click("#t-start")
    page.wait_for_selector("#start .card")
    assert page.eval_on_selector("#start .card", "c => getComputedStyle(c).borderRadius") == "16px"
    page.click("#t-lab")
    page.wait_for_selector("#files .file")
    assert (
        page.eval_on_selector("#files .file", "f => getComputedStyle(f).borderRadius") == "10px"
    )  # bibliothèque
    page.click("#t-gal")
    page.wait_for_selector("#gal:not([hidden])")
    assert page.errors == []


def test_large_format_needs_the_preview_before_slicing(page, site):
    """Grand format: the slice button stays locked until the plan was seen, and a plan with a blocking alert keeps it locked."""
    body = trimesh.creation.box((80, 80, 180))
    body.apply_translation((0, 0, 90))
    neck = trimesh.creation.cylinder(radius=10, height=30, sections=48)
    neck.apply_translation((0, 0, 195))
    head = trimesh.creation.box((70, 70, 90))
    head.apply_translation((0, 0, 255))
    trimesh.boolean.union([body, neck, head], engine="manifold").export(site["lib"] / "figure.stl")
    page.reload()
    page.wait_for_selector("#files .file[data-n='figure.stl']")
    page.click("#files .file[data-n='figure.stl']")
    page.click("#gf summary")
    assert page.is_disabled("#gf-slice")
    page.click("#gf-preview")  # no height yet
    page.wait_for_selector("#gf-out:has-text('indique la hauteur finale')")
    page.fill("#gf-height", "300")
    page.click("#gf-preview")
    page.wait_for_selector("#gf-out:has-text('2 pièces')", timeout=60000)
    assert page.is_enabled("#gf-slice")
    page.fill("#gf-height", "310")  # the plan seen is no longer this one
    assert page.is_disabled("#gf-slice")
    page.fill("#gf-zones", "0-300")  # no place left to cut
    page.click("#gf-preview")
    page.wait_for_selector("#gf-out:has-text('zone interdite')", timeout=60000)
    assert page.is_disabled("#gf-slice")
    page.fill("#gf-zones", "n'importe quoi")
    page.click("#gf-preview")
    page.wait_for_selector("#gf-out:has-text('zone illisible')")
    assert page.errors == []


def test_the_assistant_is_there_with_no_model_selected(page):
    """Nothing selected: the assistant offers to make a part; picking a model gives the usual assistant back."""
    page.wait_for_selector("#chat-sec:not([hidden])")
    assert "Décris la pièce à fabriquer" in page.get_attribute("#chat-in", "placeholder")
    assert page.is_hidden("#chat-sug")
    page.click("#files .file[data-n='cube.stl']")
    page.wait_for_function(
        "() => !document.getElementById('chat-in').placeholder.startsWith('Décris la pièce')"
    )
    assert page.errors == []


def test_a_photo_can_be_joined_to_the_assistant(page, tmp_path):
    """📷 uploads the photo at once and shows it above the message; ✕ takes it back."""
    from PIL import Image

    p = tmp_path / "objet.jpg"
    Image.new("RGB", (400, 300), (230, 230, 230)).save(p)
    page.wait_for_selector("#chat-sec:not([hidden])")
    page.set_input_files("#chat-photo-in", str(p))
    page.wait_for_selector("#chat-att:not([hidden]) img")
    assert "Photo jointe" in page.inner_text("#chat-att")
    assert "plus grand côté" in page.input_value("#chat-in")
    page.click("#chat-att-x")
    page.wait_for_selector("#chat-att[hidden]", state="attached")
    assert page.errors == []


def test_phone_reaches_the_assistant_with_no_model(browser, site):
    """On a phone the assistant sits in the « Aperçu » column: reachable with nothing selected."""
    ctx = browser.new_context(
        locale="fr-FR", viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True
    )
    pg = ctx.new_page()
    errors = []
    pg.on("pageerror", lambda e: errors.append(str(e)))
    pg.goto(site["base"] + "/lab/")
    pg.wait_for_selector("#dash:not([hidden])")  # a phone opens on the dashboard
    pg.click("#t-lab")
    pg.wait_for_selector("#files .file")
    assert pg.is_enabled("#mnav [data-m='view']") and pg.is_disabled("#mnav [data-m='prep']")
    pg.click("#ia-open")
    pg.wait_for_selector("#chat-in:visible")
    assert pg.is_visible("#chat-photo") and "Aucun modèle choisi" in pg.inner_text("#chat-note")
    assert "folded" not in (pg.get_attribute("#chat-sec", "class") or "")
    assert errors == []
    ctx.close()


def test_each_colour_on_its_own_plate(page, site):
    two = trimesh.creation.box(
        (20, 20, 20)
    )  # its own two-colour cube: the brush test repaints deux.glb
    two.unmerge_vertices()
    two.visual = trimesh.visual.ColorVisuals(
        two, face_colors=[[200, 0, 0, 255]] * 6 + [[0, 120, 0, 255]] * 6
    )
    two.export(Path(site["lib"]) / "deux plateaux.glb")
    page.reload()
    page.click("#files .file[data-n='deux plateaux.glb']")
    page.wait_for_selector(
        "#bycol-box:not([hidden])", timeout=30000
    )  # two colours: the choice shows
    page.check("#by-colour")
    assert page.is_visible("#bycol-note")
    page.click("#go")
    page.wait_for_selector("#result .result .stats", timeout=180000)
    assert "plateaux" in page.inner_text("#result .stats")
    assert page.locator("#result [data-send='upload']").count() == 2  # one G-code per colour
    assert page.errors == []


def test_a_rounded_foot_is_shaved_flat_on_a_copy(page, site):
    trimesh.creation.capsule(height=40, radius=10).export(Path(site["lib"]) / "pointe.stl")
    page.reload()
    page.click("#files .file[data-n='pointe.stl']")
    page.wait_for_selector("#advice button:has-text('Aplatir le pied')", timeout=30000)
    page.click("#advice button:has-text('Aplatir le pied')")
    page.wait_for_selector("#toasts :text('mm² posés à plat')", timeout=60000)
    page.wait_for_selector("#p-name:has-text('pointe (pied plat).stl')")
    page.wait_for_function(  # the copy's own advice: standing on its new foot
        "(() => { const t = document.querySelector('#advice').innerText;"
        " return t.includes('Conseiller :') && !t.includes('Peu de contact'); })()",
        timeout=30000,
    )
    assert (Path(site["lib"]) / "pointe.stl").exists()
    assert page.errors == []


def test_the_same_file_imported_again_is_not_copied(page, site, tmp_path):
    lib = Path(site["lib"])
    again = tmp_path / "cube copie.stl"
    again.write_bytes((lib / "cube.stl").read_bytes())  # same bytes, another name
    before = sorted(p.name for p in lib.iterdir())
    page.set_input_files("#up", str(again))
    page.wait_for_selector("#toasts :text('Déjà dans la bibliothèque : cube.stl')", timeout=30000)
    page.wait_for_selector("#p-name:has-text('cube.stl')")
    assert sorted(p.name for p in lib.iterdir()) == before
    other = tmp_path / "cube.stl"  # same name, other bytes: kept beside it
    trimesh.creation.box((10, 10, 10)).export(other)
    page.set_input_files("#up", str(other))
    page.wait_for_selector("#toasts :text('Ajouté sous le nom cube (2).stl')", timeout=30000)
    assert page.errors == []


def test_a_colour_no_spool_has_says_what_to_load(page, site):
    # a G-code from elsewhere: white (a spool has it) and blue (none has): the simulator's 4 places are full
    (Path(site["lib"]) / "bleu.gcode").write_text(
        "; HEADER_BLOCK_START\n; filament_colour = #E9E9E7;#1E3FD0\n; filament_type = PLA;PLA\n"
        "; HEADER_BLOCK_END\nG28\nG1 X10 Y10 Z0.2\n; filament used [mm] = 1000,500\n"
    )
    page.reload()
    page.click("#files .file[data-n='bleu.gcode']")
    page.click("#r-body [data-send='start']")
    page.wait_for_selector("#launch[open] .ln-far", timeout=15000)
    far = page.inner_text("#launch .ln-far")
    assert "PLA bleu" in far and "remplace la bobine" in far, far
    page.click("#launch [data-close]")
    assert page.errors == []


def test_one_piece_at_a_time_says_its_limits_before_slicing(page, site):
    page.click("#files .file[data-n='cube.stl']")
    page.wait_for_selector("#p-name:has-text('cube.stl')")
    beginner = page.eval_on_selector("body", "b => b.classList.contains('mode-debutant')")
    if beginner:  # the order of printing is an advanced setting
        page.click("#mode")
        page.wait_for_function("!document.body.classList.contains('mode-debutant')")
    if page.is_visible("#m-more") and page.inner_text("#m-more") == "Plus d'options":
        page.click("#m-more")
    page.evaluate("document.getElementById('adv').open = true")
    page.select_option("#adv-ordre", "suite")
    note = page.inner_text("#ordre-note")
    assert (
        "36 mm de haut" in note and "65 mm" in note and "trop haut" not in note
    )  # a 20 mm cube fits
    page.fill("#height", "60")
    page.dispatch_event("#height", "input")
    page.wait_for_selector("#ordre-note :text('trop haut pour ce mode')")
    page.select_option("#adv-ordre", "")
    assert page.is_hidden("#ordre-note")
    if beginner:
        page.click("#mode")
    assert page.errors == []


def test_preparing_names_the_spool_colour_to_load(page, site):
    m = trimesh.creation.box(
        (20, 20, 20)
    )  # red and blue: the simulator has a red spool, no blue one
    m.unmerge_vertices()
    m.visual = trimesh.visual.ColorVisuals(
        m, face_colors=[[210, 38, 48, 255]] * 6 + [[30, 63, 208, 255]] * 6
    )
    m.export(Path(site["lib"]) / "rouge bleu.glb")
    page.reload()
    page.click("#files .file[data-n='rouge bleu.glb']")
    page.wait_for_selector("#c-match .warnline:has-text('charge du bleu')", timeout=30000)
    assert "rouge" not in page.inner_text("#c-match .warnline")  # the red spool is there
    assert page.errors == []


def test_gallery_short_dialog_builds_a_vertical_video(page, site, tmp_path):
    """Gallery -> Short: the texts come prefilled, "Monter" plays the vertical video and gives the YouTube text."""
    import json
    import shutil

    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg absent")
    d = site["lib"] / ".galerie" / "20261219-100000_vase_ui"
    d.mkdir(parents=True, exist_ok=True)
    ff = shutil.which("ffmpeg")
    subprocess.run(
        [
            ff,
            "-v",
            "error",
            "-y",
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
    subprocess.run(
        [
            ff,
            "-v",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "testsrc=s=640x360:r=24:d=1",
            "-pix_fmt",
            "yuv420p",
            str(d / "timelapse.mp4"),
        ],
        check=True,
    )
    (d / "meta.json").write_text(
        json.dumps(
            {
                "id": d.name,
                "fichier": "vase_0.20mm_PLA.gcode",
                "debut": 1,
                "fin": 3601,
                "duree_s": 3600,
                "issue": "terminee",
                "photo": "photo.jpg",
                "video": "timelapse.mp4",
                "g": 12.5,
                "eur": 0.2,
            }
        )
    )
    page.route(  # Mistral's voices come through vibe: not from a test
        "**/lab/api/short/voix",
        lambda route: route.fulfill(
            json=[
                {
                    "slug": "fr_marie_happy",
                    "nom": "Marie - Happy",
                    "genre": "female",
                    "tons": ["warm"],
                }
            ]
        ),
    )
    page.click("#t-gal")
    page.locator(".gcard", has_text="vase · 0,20 mm").locator("[data-gshort]").click()
    page.wait_for_selector("#short[open]")
    assert page.input_value("#sh-titre") == "Vase"
    page.wait_for_function("document.querySelector('#sh-voice').value === 'fr_marie_happy'")
    assert page.input_value("#sh-voix") == ""  # no voice-over until one is written
    page.fill("#sh-titre", "Mon vase")
    page.click("#sh-go")
    page.wait_for_selector("#sh-v:not([hidden])", timeout=60000)
    assert "Mon vase" in page.input_value("#sh-yt-t")
    assert "#Shorts" in page.input_value("#sh-yt-d")
    page.screenshot(path=str(tmp_path / "short.png"))
    assert (d / "short.mp4").stat().st_size > 10000
    assert not page.errors


def test_header_strip_shows_the_loaded_spools(page, site):
    page.wait_for_function("document.querySelectorAll('#live-sp i[title]').length === 4")
    colours = page.evaluate(
        "[...document.getElementById('ribbon').children].map(c => c.style.background)"
    )
    assert len(colours) == 4 and any(c.startswith("rgb") for c in colours)
    page.click("#live")
    page.wait_for_selector("#pv:not([hidden])")
    assert page.errors == []


def test_ai_slicing_fills_the_form_and_slices(page, site):
    """« Tranchage IA »: the steps are shown, the kept plan lands in the form, then the part is sliced with it."""
    plan = {
        "usage": "solide",
        "qualite": "0.20mm Standard",
        "remplissage": 22,
        "supports": "aucun",
        "reglages": {},
    }
    job = {
        "state": "done",
        "etapes": [{"texte": "Essais", "etat": "ok"}],
        "choix": "ia",
        "pourquoi": "Le meilleur.",
        "propositions": [
            {
                "cle": "ia",
                "titre": "Proposition de l'IA",
                "plan": plan,
                "secondes": 1800,
                "g": 9,
                "eur": 0.2,
            }
        ],
    }
    sent = []
    points = [{"cle": "plateau", "titre": "Plateau chauffé", "etat": "bad", "detail": "froid"}]

    result = {
        "gcode": ["x.gcode"],
        "time": "30m",
        "filament_m": 3,
        "total_m": 3,
        "layers": 10,
        "colour_changes": 0,
        "warnings": [],
        "slots": [{"slot": 1, "colour": "#ffffff", "filament": "PLA", "metres": 3}],
        "controle": {"etat": "bad", "ok": 0, "total": 1, "points": points},
    }

    def sliced(route):
        sent.append(route.request.post_data_json)
        route.fulfill(json=result)

    page.route("**/tranche-ia", lambda r: r.fulfill(json={"id": "abc", "state": "running"}))
    page.route("**/tranche-ia/abc", lambda r: r.fulfill(json=job))
    page.route("**/models/cube.stl/prepare-print", sliced)
    page.click("#files .file[data-n='cube.stl']")
    page.wait_for_selector("#go-ia:not([disabled])")
    page.click("#go-ia")
    page.wait_for_selector("#result .ctrl.bad", timeout=30000)
    assert "Le meilleur." in page.inner_text("#ia-note")
    assert page.input_value("#infill") == "22" and "0.20mm Standard" in str(sent[0])
    assert "ne lance pas" in page.inner_text("#result .ctrl")


def test_ai_slicing_tells_when_the_server_is_older_than_the_page(page, site):
    page.route(
        "**/tranche-ia", lambda r: r.fulfill(status=405, json={"detail": "Method Not Allowed"})
    )
    page.click("#files .file[data-n='cube.stl']")
    page.wait_for_selector("#go-ia:not([disabled])")
    page.click("#go-ia")
    page.wait_for_function("document.body.innerText.includes('redémarre-le')")


def test_fabriquer_walks_through_the_steps(page, site):
    """« Fabriquer »: spools, printing, taking off; a ticked step is remembered and leads to the next one."""
    page.click("#files .file[data-n='cube.stl']")
    page.click("#fab-open")
    page.wait_for_selector("#fab-list .fab-row", timeout=30000)
    assert page.locator("#fab-list .fab-row").count() == 3  # one piece: nothing to assemble
    assert page.inner_text("#fab-n") == "Étape 1 sur 3"
    page.check("#fab-list [data-ok='prep']", force=True)
    page.wait_for_function("document.getElementById('fab-n').textContent === 'Étape 2 sur 3'")
    page.click("#fab-next")
    assert page.inner_text("#fab-t") == "Décoller la pièce" and page.is_disabled("#fab-next")
    page.click("#fab [data-fabtab='pieces']")
    with page.expect_download() as dl:
        page.click("#fab-list [data-stl='0']")
    assert trimesh.load(dl.value.path(), file_type="stl").extents.round(1).tolist() == [20, 20, 20]
    page.click("#fab [data-close]")
    page.click("#fab-open")
    page.wait_for_selector("#fab-list [data-ok='prep']:checked", state="attached", timeout=30000)
    assert page.inner_text("#fab-n") == "Étape 2 sur 3"
    assert page.errors == []


SLIDE = "([i, x]) => { const e = document.getElementById(i); e.value = x; e.dispatchEvent(new Event('input', { bubbles: true })); }"


def test_editor_keeps_a_size_and_drops_an_unsaved_one(page, site):
    page.click("#files .file[data-n='cube.stl']")
    page.click("#edit-open")
    page.wait_for_selector("#ed-all", timeout=30000)
    page.wait_for_function("document.getElementById('fab-dim').textContent.includes('hauteur 20 ')")
    page.evaluate(SLIDE, ["ed-all", 150])
    page.evaluate(SLIDE, ["ed-x", 200])
    assert page.inner_text("#fab-dim") == "largeur 40 × profondeur 30 × hauteur 30 mm"
    page.click("#ed-back")
    page.wait_for_function("document.getElementById('fab-dim').textContent.includes('hauteur 20 ')")
    page.evaluate(SLIDE, ["ed-all", 150])
    page.evaluate(SLIDE, ["ed-x", 200])
    page.click("#ed-apply")
    page.wait_for_function("document.getElementById('ed-apply')?.disabled")
    page.wait_for_function(
        "document.getElementById('fab-dim').textContent === 'largeur 40 × profondeur 30 × hauteur 30 mm'"
    )
    assert float(page.input_value("#height")) == 30
    page.click("#fab [data-close]")
    with page.expect_request(
        "**/prepare-print"
    ) as req:  # the window changes the size, nothing else
        page.click("#go")
    body = req.value.post_data_json
    assert body["height_mm"] == 30 and body["rotate"][3:6] == pytest.approx([4 / 3, 1, 1], abs=1e-3)
    assert body["mode"] in ("qualite", "equilibre", "economie", "sans_purge")
    assert page.errors == []


def test_editor_reopens_a_made_part_and_saves_a_new_version(page, site):
    page.evaluate(
        "fetch('/lab/api/parametric/boite', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}' })"
    )
    page.reload()
    page.click("#t-lab")
    page.click("#files .file[data-n='boite.3mf']")
    page.click("#edit-open")
    page.wait_for_selector("#ed-longueur", timeout=30000)
    assert page.is_disabled("#ed-save") and page.input_value("#ed-longueur") == "80"
    page.evaluate(SLIDE, ["ed-longueur", 120])
    page.wait_for_function(
        "document.getElementById('fab-dim').textContent.includes('largeur 120 ')"
    )
    page.click("[data-fabmode='fab']")  # not saved: the steps are those of the real model
    page.wait_for_selector("#fab-list .fab-row", timeout=30000)
    page.click("[data-fabmode='edit']")
    page.wait_for_function("document.getElementById('fab-dim').textContent.includes('largeur 80 ')")
    page.wait_for_selector("#ed-longueur")
    page.evaluate(SLIDE, ["ed-longueur", 120])
    page.click("#ed-save:not([disabled])")
    page.wait_for_selector("#ed-ver", timeout=30000)
    assert page.inner_text("#ed-ver option:checked") == "Version 2"
    assert page.input_value("#ed-longueur") == "120"
    page.select_option("#ed-ver", "boite.3mf")
    page.wait_for_function("document.getElementById('ed-longueur')?.value === '80'")
    assert page.errors == []


def test_try_on_lights_colours_and_photo(page, site, tmp_path):
    from PIL import Image

    Image.new("RGB", (80, 60), (10, 200, 10)).save(tmp_path / "salon.png")
    page.click("#files .file[data-n='cube.stl']")
    page.click("#try-open")
    page.wait_for_selector("#tr-lamp", timeout=30000)
    page.wait_for_function("document.getElementById('fab-dim').textContent.includes('mm')")
    page.click("#tr-lamp [data-v='dedans']")
    assert page.input_value("#tr-day") == "15" and page.is_visible("#tr-power")
    page.click("#tr-thing [data-v='canette']")
    posts = []
    page.on("request", lambda r: r.method != "GET" and posts.append(r.url))
    page.set_input_files("#tr-photo", str(tmp_path / "salon.png"))
    page.wait_for_selector("#tr-nophoto:not([hidden])")
    with page.expect_download() as dl:
        page.click("#tr-snap")
    r, g, b = Image.open(dl.value.path()).convert("RGB").getpixel((3, 3))
    assert g > 150 > max(r, b)  # the photo is behind the object
    assert posts == []  # and never left the page
    page.click("[data-fabmode='fab']")
    page.wait_for_selector("#fab-list .fab-row")
    assert page.errors == []


def test_a_failing_server_is_never_shown_as_ready(page, site):
    page.wait_for_function("document.getElementById('printer-txt').textContent !== 'Injoignable'")
    page.route("**/status", lambda r: r.fulfill(status=503, json={"detail": "imprimante absente"}))
    page.wait_for_function(
        "document.getElementById('printer-txt').textContent === 'Injoignable'", timeout=15000
    )
    page.unroute("**/status")
    page.wait_for_function(
        "document.getElementById('printer-txt').textContent !== 'Injoignable'", timeout=15000
    )  # and it recovers by itself
    assert [e for e in page.errors if "503" not in e] == []

"""« Tranchage IA » : measure, look, propose, check, try for real, then choose.

The older ``slice-brain`` asked a language model for settings from a text sheet and trusted them. Here:

1. the workshop measures the part (advisor, six poses, slopes, colours, last review of this model);
2. ``plan_expert`` turns the measures into settings by rule: the good practice for this printer, always available;
3. the vision model sees two pictures of the part (the second from below, overhangs in red) and proposes its own;
4. ``garde_fous`` corrects any proposal that contradicts a measure or the filament's own limits, and says so;
5. every distinct proposal is really sliced in a scratch folder and its G-code read back (``controle``);
6. ``choisir`` keeps the best one. The user sees the whole table and can take another line.

A plan is ``{usage, qualite, remplissage, supports, reglages, rotate, hauteur}``.
"""

from __future__ import annotations

import json
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np

from . import advisor, colors, cut, library, mesh, orient, printprep, settings, slicer, thumbnail

if TYPE_CHECKING:
    from collections.abc import Callable

SUPPORT_KEYS = {"surplombs", "flottant"}
BRIM_KEYS = {"adherence", "elance"}
WARPING = (
    "ABS",
    "ASA",
    "PC",
    "PA",
    "PET-CF",
)  # shrink as they cool: the corners lift without a brim
VISION_PX = 640
MANY_CHANGES = 150  # colour changes past which thin layers cost hours


def _family(filament: str) -> str:
    return filament.upper().split()[0]


def mesurer(path: Path, base: dict[str, Any]) -> dict[str, Any]:
    """What the workshop knows for sure about this part at this size and pose."""
    height, rot = base.get("height_mm"), tuple(base.get("rotate") or (0, 0, 0))
    brim = (base.get("advanced") or {}).get("bordure") in ("exterieure", "oreilles")
    a = advisor.analyze(path, height_mm=height, rotate=rot, supports=False, brim=False)
    if not height and mesh.info(path).get("unitless"):
        height = mesh.DEFAULT_AI_HEIGHT_MM
    slot_of = {c["index"]: c["slot"] for c in colors.analyze(path, base.get("palette"))["colours"]}
    slot_of.update(base.get("mapping") or {})
    v, f, slots, slot_hex = colors.solid(
        path, slot_of, height_mm=height, rotate=rot, palette=base.get("palette")
    )
    tri = v[f]
    n = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
    norm = np.linalg.norm(n, axis=1)
    area, nz = norm / 2, n[:, 2] / (norm + 1e-12)
    total = float(area.sum()) or 1.0
    changes, mixed = advisor.colour_changes(v, f, slots)
    used = sorted({int(s) for s in np.unique(slots)})
    fil = list(base.get("filaments") or ["PLA"])
    size = [round(float(x), 1) for x in np.ptp(v, axis=0)]
    review = (library.load_index().get(path.name) or {}).get("retour") or {}
    return {
        "taille_mm": size,
        "contact_mm2": a["contact_mm2"],
        "points": [
            {k: w.get(k) for k in ("key", "level", "title", "detail", "fix")} for w in a["warnings"]
        ],
        "cles": {w["key"] for w in a["warnings"]},
        "bordure_actuelle": brim,
        # gentle upward slopes: where the layer steps show
        "pentes_douces": round(100 * float(area[(nz > 0.35) & (nz < 0.995)].sum()) / total),
        "changements": changes,
        "couches_melangees": mixed,
        "matieres": [fil[s - 1] if s <= len(fil) else "PLA" for s in used],
        "couleurs": [slot_hex[s - 1] for s in used],
        "dernier_bilan": review.get("titres") or [],
        "corrections_bilan": review.get("advanced") or {},
        "a_decouper": max(size[:2]) > mesh.BED_MM - cut.MARGIN_MM
        or size[2] > mesh.BED_MM - cut.Z_MARGIN_MM,
        "_maillage": (v, f, slots, slot_hex, nz),
    }


def meilleure_pose(path: Path, base: dict[str, Any]) -> dict[str, Any] | None:
    """Another pose when it is clearly better; None when the present one is fine, or was picked by hand."""
    rot = list(base.get("rotate") or (0, 0, 0))
    if (
        any(rot[:2])
        or len(rot) > 3
        or base.get("moves")
        or base.get("scales")
        or base.get("orient")
    ):
        return None
    poses = orient.orientations(path, base.get("height_mm"), int(rot[2]) % 360)
    now, best = poses[0], next(p for p in poses if p["recommandee"])
    if best is now or not best["tient"] or best["score"] > 0.6 * now["score"]:
        return None
    if (
        now["score"] - best["score"] < 60
    ):  # a few mm² less: not worth turning what the user looks at
        return None
    resized = base.get("height_mm") or mesh.info(path).get("unitless")
    return {
        "rotate": best["rotate"],
        "hauteur": float(best["size_mm"][2]) if resized else None,
        "pourquoi": f"Pièce retournée ({best['label'].lower()}) : "
        + (
            "elle repose sur plus de surface et tient mieux."
            if best["contact"] > now["contact"]
            else "il y a moins de surfaces à soutenir."
        ),
    }


def plan_actuel(base: dict[str, Any]) -> dict[str, Any]:
    s = base.get("supports")
    return {
        "usage": base.get("usage") or "profil",
        "qualite": base.get("quality") or slicer.DEFAULT_QUALITY,
        "remplissage": base.get("infill"),
        "supports": ("arbre" if s else "aucun") if isinstance(s, bool) or s is None else s,
        "reglages": dict(base.get("advanced") or {}),
        "rotate": list(base.get("rotate") or (0, 0, 0)),
        "hauteur": base.get("height_mm"),
    }


def plan_expert(m: dict[str, Any], actuel: dict[str, Any]) -> dict[str, Any]:
    """The good practice for this printer, by rule. The purpose chosen by the user leads."""
    usage = actuel["usage"] if actuel["usage"] != "profil" else printprep.DEFAULT_USAGE
    why: list[str] = []
    quality = printprep.USAGES[usage]["quality"] or slicer.DEFAULT_QUALITY
    small = max(m["taille_mm"]) < 45
    if usage == "decoratif" and m["changements"] < MANY_CHANGES:
        if small and m["pentes_douces"] >= 10:
            quality = "0.12mm Fine"
            why.append("petite pièce arrondie : couches de 0,12 mm")
        elif m["pentes_douces"] >= 15:
            quality = "0.16mm Optimal"
            why.append(f"{m['pentes_douces']} % de pentes douces : couches de 0,16 mm")
    elif usage in ("decoratif", "detaille") and m["changements"] >= MANY_CHANGES:
        quality = "0.20mm Standard" if usage == "detaille" else "0.24mm Draft"
        why.append(f"environ {m['changements']} changements de couleur : couches plus épaisses")
    reg = {**m["corrections_bilan"], **actuel["reglages"]}
    if m["corrections_bilan"]:
        why.append("corrections de ton dernier bilan reprises")
    return {
        **actuel,
        "usage": usage,
        "qualite": quality,
        "remplissage": None,  # the purpose brings its own
        "supports": "arbre" if m["cles"] & SUPPORT_KEYS else "aucun",
        "reglages": reg,
        "explication": (". ".join(w[:1].upper() + w[1:] for w in why) + ".") if why else "",
    }


def garde_fous(plan: dict[str, Any], m: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """The plan with everything that contradicts a measure put right, and one sentence per correction."""
    p = {**plan, "reglages": dict(plan.get("reglages") or {})}
    reg, fixed = p["reglages"], []
    if m["cles"] & SUPPORT_KEYS and p["supports"] == "aucun":
        p["supports"] = "arbre"
        fixed.append("Supports en arbre ajoutés : des zones mesurées pendent dans le vide.")
    elif not m["cles"] & SUPPORT_KEYS and p["supports"] != "aucun":
        p["supports"] = "aucun"
        fixed.append("Supports retirés : rien ne pend dans le vide.")
    warping = [x for x in m["matieres"] if _family(x).startswith(WARPING)]
    if (m["cles"] & BRIM_KEYS or warping) and reg.get("bordure") not in ("exterieure", "oreilles"):
        reg["bordure"] = "exterieure"
        reg["largeur_bordure"] = 8 if warping or "elance" in m["cles"] else 6
        fixed.append(
            f"Bordure ajoutée : le {warping[0]} se rétracte et décolle les angles."
            if warping
            else "Bordure ajoutée : la pièce tient sur peu de surface ou monte haut."
        )
    if p["usage"] == "fonctionnel":
        if reg.get("motif") == "eclair":
            reg["motif"] = "gyroide"
            fixed.append("Remplissage gyroïde : l'éclair ne porte que le dessus, pas les efforts.")
        if p.get("remplissage") is not None and p["remplissage"] < 15:
            p["remplissage"] = 15
            fixed.append("Remplissage remonté à 15 % : la pièce doit tenir.")
        if reg.get("parois") not in (None, "") and float(reg["parois"]) < 3:
            reg["parois"] = 3
            fixed.append("3 parois au moins : ce sont elles qui portent.")
    # flow and pressure advance come from a printed calibration tower, never from looking at a model
    for key in ("avance_pression", "debit"):
        if key in reg and reg[key] != m.get("reglages_utilisateur", {}).get(key):
            del reg[key]
            fixed.append(
                "Débit et avance de pression laissés au profil : ils se règlent sur une tour de test."
            )
    temp = reg.get("temp_buse")
    if temp not in (None, ""):
        low = max(
            float(slicer.filament_values(x)["nozzle_temperature_range_low"][0])
            for x in m["matieres"]
        )
        high = min(
            float(slicer.filament_values(x)["nozzle_temperature_range_high"][0])
            for x in m["matieres"]
        )
        if not low <= float(temp) <= high:
            del reg["temp_buse"]
            fixed.append(
                f"Température de buse du profil : {float(temp):.0f} °C sort de {low:.0f} à {high:.0f} °C."
            )
    bed = reg.get("temp_plateau")
    if bed not in (None, ""):
        ref = [
            float(slicer.filament_values(x)[settings.PLATES[settings.DEFAULT_PLATE][1]][0])
            for x in m["matieres"]
        ]
        if not min(ref) - 10 <= float(bed) <= max(ref) + 10:
            del reg["temp_plateau"]
            fixed.append(
                f"Température de plateau du profil : {float(bed):.0f} °C s'en écarte trop."
            )
    if p["supports"] == "arbre_fin" and p["qualite"].startswith("0.28"):
        p["supports"] = "arbre"
        fixed.append("Arbre ordinaire : l'arbre fin fait échouer OrcaSlicer en couches de 0,28 mm.")
    if (
        m["changements"] >= MANY_CHANGES
        and p["usage"] != "detaille"
        and p["qualite"][:4] in ("0.12", "0.16")
    ):
        p["qualite"] = slicer.DEFAULT_QUALITY
        fixed.append(
            "Couches de 0,20 mm : plus fines, chaque couche coûterait un changement de couleur de plus."
        )
    return p, list(dict.fromkeys(fixed))


# --- the vision model --------------------------------------------------------------------------------


def images(m: dict[str, Any], out_dir: Path) -> list[Path]:
    """Two pictures: the part as it will stand, and seen from below with what hangs in the air in red."""
    v, f, slots, slot_hex, nz = m["_maillage"]
    rgb = np.array([colors._rgb(slot_hex[int(s) - 1]) for s in slots], float)
    low = v[f][:, :, 2].mean(axis=1) < v[:, 2].min() + 0.4
    under = np.full((len(f), 3), 190.0)
    under[(nz < -np.cos(np.radians(90 - advisor.OVERHANG_DEG))) & ~low] = (229, 57, 53)
    out = []
    for name, vv, c in (
        ("piece.png", v, rgb),
        ("dessous.png", v * np.array([1.0, -1.0, -1.0]), under),
    ):
        p = out_dir / name
        p.write_bytes(thumbnail.render(vv, f, c, size=VISION_PX, most=30000))
        out.append(p)
    return out


def _consigne(
    m: dict[str, Any],
    actuel: dict[str, Any],
    expert: dict[str, Any],
    pics: list[Path],
    spec: dict[str, Any],
) -> str:
    facts = {k: x for k, x in m.items() if not k.startswith("_") and k not in ("cles", "points")}
    facts["alertes"] = [{"titre": w["title"], "detail": w["detail"]} for w in m["points"][:8]]
    mats = {
        x: {
            "buse_°C": slicer.filament_values(x)["nozzle_temperature"][0],
            "debit_max_mm3_s": slicer.filament_values(x)["filament_max_volumetric_speed"][0],
        }
        for x in dict.fromkeys(m["matieres"])
    }
    options = {c["name"]: [o["value"] for o in c["options"]] for c in spec["choices"]}
    options.update({n["name"]: f"nombre de {n['min']:g} à {n['max']:g}" for n in spec["numbers"]})
    options.pop("ordre", None)
    usages = {k: u["hint"] for k, u in printprep.USAGES.items() if k != "profil"}
    return (
        "Tu règles le tranchage d'une pièce pour une Elegoo Centauri Carbon 2 (buse 0,4 mm, OrcaSlicer, profils "
        f"Elegoo). Regarde d'abord les deux images : {pics[0]} (la pièce posée comme elle sera imprimée) et "
        f"{pics[1]} (vue de dessous, en rouge ce qui pend dans le vide).\n"
        "Dis ce que c'est, où l'œil se posera, ce qui peut rater ; puis choisis les réglages pour réussir du "
        "premier coup.\n"
        f"MESURES (exactes, ne les contredis pas) : {json.dumps(facts, ensure_ascii=False)}\n"
        f"MATIÈRES : {json.dumps(mats, ensure_ascii=False)}\n"
        f"CHOIX DE L'UTILISATEUR : {json.dumps(actuel, ensure_ascii=False)}\n"
        f"PROPOSITION PAR RÈGLES, à améliorer si l'image le justifie : {json.dumps(expert, ensure_ascii=False)}\n"
        f"usage, un de : {json.dumps(usages, ensure_ascii=False)}\n"
        f"qualite, une de : {', '.join(slicer.qualities())}\n"
        f"supports, un de : {', '.join(printprep.SUPPORTS)}\n"
        f"reglages, seulement ceux qui changent quelque chose pour cette pièce : {json.dumps(options, ensure_ascii=False)}\n"
        "Repères : couture à l'arrière sur un objet rond ou qui a une face visible ; paroi précise si des pièces "
        "s'emboîtent ; lissage seulement sur un grand dessus plat visible ; angle_support bas (20) = moins de "
        "supports, 30 = profil ; couches épaisses quand il y a beaucoup de changements de couleur ; ne touche ni au "
        "débit, ni à l'avance de pression, ni aux températures sans raison forte.\n"
        "Réponds UNIQUEMENT par un objet JSON, sans texte autour :\n"
        '{"objet": "ce que tu vois, en quelques mots", "usage": "…", "qualite": "…", "remplissage": nombre ou null, '
        '"supports": "…", "reglages": {}, "explication": "deux phrases simples pour l\'utilisateur : ce que tu as '
        'choisi et pourquoi", "attention": "ce qu\'il faut surveiller pendant l\'impression, ou vide"}'
    )


def plan_vision(
    m: dict[str, Any], actuel: dict[str, Any], expert: dict[str, Any]
) -> tuple[dict[str, Any] | None, dict[str, str], str]:
    """The vision model's plan, what it says about the part, and why there is no plan (empty when there is one)."""
    from . import assistant, visioncoupe

    spec = settings.spec(actuel["qualite"])
    with tempfile.TemporaryDirectory(prefix="tranche_ia_") as tmp:
        pics = images(m, Path(tmp))
        rep, err = visioncoupe.ask(_consigne(m, actuel, expert, pics, spec), Path(tmp))
    if err:
        return None, {}, err
    got = assistant.valider_tranchage(rep, slicer.qualities(), spec)
    if not {"qualite", "usage", "supports"} & set(got):
        return None, {}, "réponse sans réglage utilisable"
    said = {k: str(rep.get(k) or "").strip()[:400] for k in ("objet", "attention")}
    reg: dict[str, Any] = {**expert["reglages"], **got.get("reglages", {})}
    reg.pop("ordre", None)
    plan: dict[str, Any] = {
        **expert,
        **{k: got[k] for k in ("usage", "qualite", "supports") if k in got},
        "remplissage": got.get("remplissage"),
        "reglages": reg,
        "explication": got.get("explication", ""),
    }
    return plan, said, ""


# --- trying for real ---------------------------------------------------------------------------------


def _args(base: dict[str, Any], plan: dict[str, Any]) -> dict[str, Any]:
    return {
        **base,
        "usage": plan["usage"],
        "quality": plan["qualite"],
        "infill": plan.get("remplissage"),
        "supports": plan["supports"],
        "advanced": plan["reglages"],
        "rotate": tuple(plan["rotate"]),
        "height_mm": plan["hauteur"],
    }


def essayer(src: Path, base: dict[str, Any], plan: dict[str, Any], out_dir: Path) -> dict[str, Any]:
    """Slice this plan in a scratch folder: time, grams, changes, supports, and the check of the G-code."""
    from . import stock

    try:
        r = printprep.prepare_and_slice(
            src, **_args(base, plan), split=False, out_dir=out_dir, screen_thumbnail=False
        )
    except (ValueError, slicer.SliceError) as err:
        return {"erreur": str(err)[:300]}
    use = stock.usage(r.get("per_filament_m") or [], r.get("purge_m"))
    return {
        "time": r["time"],
        "secondes": _seconds(r["time"]),
        "g": use["g"],
        "eur": use["eur"],
        "couches": r["layers"],
        "changements": r["colour_changes"],
        "supports_part": round(100 * printprep.supports_share(out_dir / r["gcode"][0])),
        "controle": r["controle"],
        "avertissements": r["warnings"],
    }


def _seconds(text: str | None) -> int:
    import re

    unit = {"d": 86400, "h": 3600, "m": 60, "s": 1}
    return sum(int(n) * unit[u] for n, u in re.findall(r"(\d+)([dhms])", text or ""))


def choisir(rows: list[dict[str, Any]]) -> tuple[str | None, str]:
    """The key of the plan to keep and one sentence saying why. The vision model's plan wins unless it does not
    slice, fails the check, or costs half as much time again as the rules' plan without thinner layers.
    """
    good = {
        r["cle"]: r
        for r in rows
        if "erreur" not in r and r.get("controle", {}).get("etat") != "bad"
    }
    if not good:
        return None, "Aucune proposition n'a pu être tranchée : regarde les messages ci-dessous."
    ia, regles = good.get("ia"), good.get("regles")
    if ia and regles:
        finer = ia["plan"]["qualite"][:4] < regles["plan"]["qualite"][:4]
        if ia["secondes"] > 1.5 * regles["secondes"] and not finer:
            return (
                "regles",
                "La proposition de l'IA prenait bien plus de temps sans couches plus fines.",
            )
        return "ia", "Proposition de l'IA, vérifiée par un vrai tranchage."
    if ia:
        return "ia", "Proposition de l'IA, vérifiée par un vrai tranchage."
    if regles:
        return (
            "regles",
            "Réglages de l'atelier d'après les mesures, vérifiés par un vrai tranchage.",
        )
    return "actuel", "Tes réglages actuels sont les seuls qui passent."


def lancer(
    src: Path, base: dict[str, Any], suivi: Callable[[dict[str, Any]], None] | None = None
) -> dict[str, Any]:
    """The whole run. ``suivi`` receives the state after every step, for the page to show."""
    state: dict[str, Any] = {"etapes": [], "propositions": [], "choix": None}

    def tell() -> None:
        if suivi:
            suivi(json.loads(json.dumps(state, default=list)))

    def step(texte: str, etat: str = "ok") -> None:
        state["etapes"].append({"texte": texte, "etat": etat})
        tell()

    def close(texte: str, etat: str = "ok") -> None:
        state["etapes"][-1] = {"texte": texte, "etat": etat}
        tell()

    step("Mesure de la pièce…", "encours")
    base = {**base, "copies": int(base.get("copies") or 1)}
    m = mesurer(src, base)
    actuel = plan_actuel(base)
    m["reglages_utilisateur"] = dict(actuel["reglages"])
    remarques = garde_fous(actuel, m)[1]  # what the rules would put right in the user's own choice
    warn = m["points"]
    close(
        f"{' × '.join(f'{x:.0f}' for x in m['taille_mm'])} mm, {m['contact_mm2']} mm² posés, "
        + (
            f"{len(warn)} point{'s' if len(warn) > 1 else ''} à traiter"
            if warn
            else "rien à signaler"
        )
    )

    pose = meilleure_pose(src, base)
    start = dict(actuel)
    if pose:
        start.update(rotate=pose["rotate"], hauteur=pose["hauteur"] or actuel["hauteur"])
        m = mesurer(src, {**base, "rotate": start["rotate"], "height_mm": start["hauteur"]})
        m["reglages_utilisateur"] = dict(actuel["reglages"])
        step(pose["pourquoi"])

    expert, fixes_expert = garde_fous(plan_expert(m, start), m)
    found: list[tuple[str, str, dict[str, Any], list[str]]] = []
    with ThreadPoolExecutor(2) as pool, tempfile.TemporaryDirectory(prefix="essais_") as tmp:

        def trial(key: str, plan: dict[str, Any]) -> dict[str, Any]:
            return {} if m["a_decouper"] else essayer(src, base, plan, Path(tmp) / key)

        first = pool.submit(trial, "regles", expert)  # sliced while the vision model looks
        step("L'IA regarde la pièce…", "encours")
        try:
            plan, said, err = plan_vision(m, start, expert)
        except Exception as e:  # noqa: BLE001 - the rules' plan stands on its own
            plan, said, err = None, {}, f"{type(e).__name__}"
        if plan:
            plan, fixes = garde_fous(plan, m)
            state.update(objet=said.get("objet", ""), attention=said.get("attention", ""))
            close("Vu par l'IA : " + (said.get("objet") or "pièce analysée"))
            if fixes:
                step("Corrigé d'après les mesures : " + " ".join(fixes))
            found.append(("ia", "Proposition de l'IA", plan, fixes))
        else:
            state["ia_absente"] = err
            close(f"IA indisponible ({err}) : l'atelier règle seul, d'après ses mesures.", "warn")
        found.append(("regles", "Règles de l'atelier", expert, fixes_expert))
        found.append(("actuel", "Tes réglages actuels", actuel, []))

        step(
            (
                "Pièce plus grande que le plateau : pas d'essai, elle sera découpée."
                if m["a_decouper"]
                else "Essais de tranchage…"
            ),
            "ok" if m["a_decouper"] else "encours",
        )
        seen: dict[str, str] = {}
        jobs = []
        for key, title, plan, fixes in found:
            sig = json.dumps(_signature(plan), sort_keys=True, default=str)
            if sig in seen:  # same settings: one line is enough
                continue
            seen[sig] = key
            job = first if key == "regles" else pool.submit(trial, key, plan)
            jobs.append((key, title, plan, fixes, job))
        for key, title, plan, fixes, job in jobs:
            row = {
                "cle": key,
                "titre": title,
                "plan": {k: x for k, x in plan.items() if k != "explication"},
                "explication": plan.get("explication", ""),
                "corrections": fixes,
                **job.result(),
            }
            if key == "actuel":
                row["remarques"] = remarques
            state["propositions"].append(row)
            tell()
    if m["a_decouper"]:
        state["choix"] = found[0][0]
        state["pourquoi"] = (
            "Réglages choisis d'après les mesures ; chaque pièce sera contrôlée au tranchage."
        )
    else:
        done = sum("erreur" not in r for r in state["propositions"])
        close(f"Tranchages d'essai réussis : {done} sur {len(state['propositions'])}, G-code relu.")
        state["choix"], state["pourquoi"] = choisir(state["propositions"])
    tell()
    return state


def _signature(plan: dict[str, Any]) -> dict[str, Any]:
    p = {k: x for k, x in plan.items() if k != "explication"}
    p["reglages"] = {k: str(x) for k, x in p["reglages"].items() if x not in (None, "")}
    p["rotate"] = [float(x) for x in p["rotate"]]
    return p

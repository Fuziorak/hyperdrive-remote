"""Rapport Test 7 pour avis externe / plan ChatGPT."""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
import track_map as tm  # noqa: E402

OUT = ROOT / "docs" / "analyse_mapping_test7.txt"


def bar(val: float, max_v: float = 120.0, width: int = 40) -> str:
    n = max(0, min(width, int(round((val / max_v) * width))))
    return "#" * n + "." * (width - n)


def ascii_path(path: list[dict], w: int = 56, h: int = 22) -> list[str]:
    if not path:
        return ["(vide)"]
    xs = [p["x"] for p in path]
    ys = [p["y"] for p in path]
    minx, maxx, miny, maxy = min(xs), max(xs), min(ys), max(ys)
    spanx = max(maxx - minx, 1e-6)
    spany = max(maxy - miny, 1e-6)
    grid = [[" " for _ in range(w)] for _ in range(h)]

    def proj(x: float, y: float) -> tuple[int, int]:
        c = int((x - minx) / spanx * (w - 1))
        r = int((1.0 - (y - miny) / spany) * (h - 1))
        return max(0, min(w - 1, c)), max(0, min(h - 1, r))

    prev = None
    for p in path:
        c, r = proj(p["x"], p["y"])
        if prev is not None:
            c0, r0 = prev
            steps = max(abs(c - c0), abs(r - r0), 1)
            for i in range(steps + 1):
                cc = c0 + (c - c0) * i // steps
                rr = r0 + (r - r0) * i // steps
                grid[rr][cc] = "*"
        prev = (c, r)
    c0, r0 = proj(path[0]["x"], path[0]["y"])
    c1, r1 = proj(path[-1]["x"], path[-1]["y"])
    grid[r0][c0] = "S"
    grid[r1][c1] = "E"
    return ["".join(row) for row in grid]


def main() -> None:
    data = json.loads((ROOT / "courses" / "Test 7.json").read_text(encoding="utf-8"))
    lines: list[str] = []
    lines.append("RAPPORT D'ANALYSE MAPPING — Test 7")
    lines.append("Hyperdrive Remote / Anki Overdrive")
    lines.append("Objectif : brief pour plan ChatGPT (événement manqué + idée de correction).")
    lines.append("")
    lines.append("=" * 78)
    lines.append("1. MÉTADONNÉES CARTE SAUVEGARDÉE")
    lines.append("=" * 78)
    for k in (
        "segmentCount",
        "partCount",
        "candidateSource",
        "hasTrackIds",
        "trackIdCount",
        "turnSummary",
        "openLoop",
        "geometricValidity",
        "concordance",
        "intersections",
        "lengthFlags",
        "startPiece",
    ):
        lines.append(f"{k}: {data.get(k)}")
    lines.append(f"comparisons: {data.get('comparisons')}")
    val = data.get("validation") or {}
    lines.append(f"validation.ok: {val.get('ok')} geometricOk: {val.get('geometricOk')}")
    for w in val.get("warnings") or []:
        lines.append(f"  WARN: {w}")
    lines.append("")

    segs = data.get("segments") or []
    lap1 = data.get("lap1") or []
    lap2 = data.get("lap2") or []
    lines.append("=" * 78)
    lines.append("2. SÉQUENCE FUSIONNÉE / CARTE RETENUE")
    lines.append("=" * 78)
    lines.append(
        f"{'#':>3} {'L':>6} {'R':>6} {'len':>6} {'turn':>12} {'tid':>5} {'kind':>12} flags"
    )
    for s in segs:
        flags = []
        if s.get("startLine"):
            flags.append("STARTLINE")
        if s.get("piece"):
            flags.append(f"piece={s.get('piece')}")
        if s.get("turnUncertain"):
            flags.append("UNC")
        if s.get("matched") is False:
            flags.append("MISMATCH")
        if s.get("turnConflict"):
            flags.append("CONFLICT")
        if s.get("lengthFlag"):
            flags.append(f"LEN={s.get('lengthFlag')}")
        if s.get("intersectionWith") is not None:
            flags.append(f"X#{s.get('intersectionWith')}")
        lines.append(
            f"{int(s['id']):3d} {float(s['left']):6.1f} {float(s['right']):6.1f} "
            f"{float(s.get('length') or 0):6.1f} {str(s.get('turn')):>12} "
            f"{str(s.get('trackId') if s.get('trackId') is not None else '—'):>5} "
            f"{str(s.get('pieceKind') or '—'):>12} {' '.join(flags)}"
        )
    lines.append("")

    lines.append("=" * 78)
    lines.append("3. TOUR 1 vs TOUR 2 (bruts) + reclass L/R")
    lines.append("=" * 78)
    n = max(len(lap1), len(lap2), len(segs))
    lines.append(f"len lap1={len(lap1)} lap2={len(lap2)} segments={len(segs)}")

    def turn_count(lap):
        ts = [tm.classify_turn(s["left"], s["right"]) for s in lap]
        return {
            "R": ts.count("right"),
            "L": ts.count("left"),
            "S": ts.count("straight"),
            "seq": ts,
        }

    if lap1:
        c1 = turn_count(lap1)
        lines.append(f"lap1 turns: R={c1['R']} L={c1['L']} S={c1['S']} seq={c1['seq']}")
    if lap2:
        c2 = turn_count(lap2)
        lines.append(f"lap2 turns: R={c2['R']} L={c2['L']} S={c2['S']} seq={c2['seq']}")
    lines.append("")
    for i in range(n):
        a = lap1[i] if i < len(lap1) else None
        b = lap2[i] if i < len(lap2) else None
        s = segs[i] if i < len(segs) else None
        lines.append(f"--- index {i} ---")
        if a:
            d = tm.classify_turn_detail(a["left"], a["right"])
            lines.append(
                f"  lap1 L/R={a['left']}/{a['right']} turn={a.get('turn')} tid={a.get('trackId')} "
                f"reclass={d['turn']} slip={d['slip']:.3f} |d|={d['absDiff']}"
            )
        else:
            lines.append("  lap1: MANQUANT")
        if b:
            d = tm.classify_turn_detail(b["left"], b["right"])
            lines.append(
                f"  lap2 L/R={b['left']}/{b['right']} turn={b.get('turn')} tid={b.get('trackId')} "
                f"reclass={d['turn']} slip={d['slip']:.3f} |d|={d['absDiff']}"
            )
        else:
            lines.append("  lap2: MANQUANT")
        if s:
            lines.append(
                f"  map  L/R={s['left']}/{s['right']} turn={s.get('turn')} tid={s.get('trackId')} "
                f"kind={s.get('pieceKind')} len={s.get('length')}"
            )
    lines.append("")

    lines.append("=" * 78)
    lines.append("4. HISTOGRAMME LONGUEURS (carte retenue)")
    lines.append("=" * 78)
    for s in segs:
        ln = float(s.get("length") or tm.segment_length(s["left"], s["right"]))
        mark = ""
        if s.get("startLine") or tm.is_start_line(s):
            mark = " << START line"
        elif s.get("piece") == "start" or tm.is_start_half(s):
            mark = " << START half"
        elif ln > tm._LEN_LONG_CM:
            mark = " << LONG = possible 2 pièces / trait manqué"
        elif ln < tm._LEN_SHORT_CM:
            mark = " << SHORT = possible parasite"
        # heuristique soft : droit ~56, courbe ~44 — anomalie moyenne
        elif s.get("turn") in ("left", "right") and ln > 60:
            mark = " << virage anormalement long"
        elif s.get("turn") in ("straight", "intersection") and 70 > ln > 62:
            mark = " << droit un peu long"
        lines.append(f"#{int(s['id']):02d} {bar(ln)} {ln:6.1f} cm [{s.get('turn')}]{mark}")
    lines.append("")

    lines.append("=" * 78)
    lines.append("5. TRACK IDs — couverture")
    lines.append("=" * 78)
    ids = [s.get("trackId") for s in segs]
    lines.append(f"trackIds sur segments: {ids}")
    lines.append(f"présents: {sum(1 for x in ids if x is not None)}/{len(ids)}")
    if lap1:
        lines.append(f"lap1 trackIds: {[s.get('trackId') for s in lap1]}")
    if lap2:
        lines.append(f"lap2 trackIds: {[s.get('trackId') for s in lap2]}")
    lines.append("")

    # Rebuild candidats
    lines.append("=" * 78)
    lines.append("6. REBUILD CANDIDATS (algo actuel)")
    lines.append("=" * 78)
    ctrl = tm.TrackController(lambda _e: None)
    if lap1 and lap2:
        ctrl._lap1 = [{**s, "maxSpeed": 700} for s in lap1]
        ctrl._lap2 = [{**s, "maxSpeed": 700} for s in lap2]
        ctrl._finalize_map()
        m = ctrl.map
        lines.append(f"candidateSource: {m.get('candidateSource')}")
        lines.append(f"candidates: {m.get('candidates')}")
        lines.append(f"geometricValidity: {m.get('geometricValidity')}")
        lines.append(f"concordance: {m.get('concordance')}")
        lines.append(f"turnSummary: {m.get('turnSummary')}")
        lines.append(f"openLoop: {m.get('openLoop')}")
        lines.append(f"intersections: {m.get('intersections')}")
        for w in (m.get("validation") or {}).get("warnings") or []:
            lines.append(f"  WARN: {w}")
    else:
        lines.append("(pas de lap1/lap2 bruts — rebuild segments seuls)")
        m = ctrl._map_from_raw(tm._raw_from_segments(segs), draft=False)
        lines.append(f"openLoop: {m.get('openLoop')} turnSummary: {m.get('turnSummary')}")

    lines.append("")
    lines.append("=" * 78)
    lines.append("7. TRACÉS ASCII")
    lines.append("=" * 78)
    lines.append("--- pathOpen (affichage défaut) S=start E=end ---")
    for row in ascii_path((m or data).get("pathOpen") or (m or data).get("path") or []):
        lines.append(row)
    gap = float(((m or data).get("openLoop") or {}).get("gapCm") or 0)
    lines.append(f"Écart fermeture ouverte: {gap:.1f} cm")
    lines.append("")

    lines.append("=" * 78)
    lines.append("8. DIAGNOSTIC — OÙ EST LA MESURE MANQUANTE ?")
    lines.append("=" * 78)
    lines.append(
        "Observation UI (screenshot) : boucle droite (1→2→3→4→5) + longue barre (6–7) + "
        "U-turn gauche (8–9) + S haut (11–15) ; trait rouge fin→début = gap ouvert."
    )
    lines.append(
        "Hypothèse principale : un événement wheelDistance n'a pas été publié (ou a été "
        "avalé) sur AU MOINS un tour — souvent aux croisements / START / virages serrés."
    )
    # Chercher longueurs suspectes
    suspects = []
    for s in (m or data).get("segments") or segs:
        ln = float(s.get("length") or 0)
        if ln >= tm._LEN_LONG_CM:
            suspects.append((int(s["id"]), ln, "LONG flag"))
        # deux droits collés ≈ 100–112, ou droit+courbe ≈ 90+
        if s.get("turn") in ("straight", "intersection") and ln >= 80:
            suspects.append((int(s["id"]), ln, "droit trop long pour 1 pièce (~56)"))
        if s.get("turn") in ("left", "right") and ln >= 70:
            suspects.append((int(s["id"]), ln, "virage trop long pour 1 arc (~44)"))
    if suspects:
        lines.append("Suspects longueur:")
        for sid, ln, why in suspects:
            lines.append(f"  #{sid} len={ln:.1f} — {why}")
    else:
        lines.append(
            "Aucun segment >70 cm : le trait manqué n'a PAS fusionné deux longueurs "
            "visiblement (les deux tours ont probablement le MÊME N incomplet, ou le "
            "manque est un virage classé droit de longueur 'normale')."
        )
    ts = ((m or data).get("turnSummary") or {})
    lines.append(
        f"Topologie: {ts.get('rights')}D / {ts.get('lefts')}G net={ts.get('netQuarters')} "
        f"closed={ts.get('closed')} (attendu ±4 ou 0)."
    )
    if not ts.get("closed"):
        net = int(ts.get("netQuarters") or 0)
        lines.append(
            f"Il manque environ {4 - abs(net) if abs(net) < 4 else '?'} quart(s) de tour "
            "en classification, OU un croisement/événement non compté."
        )
    lines.append("")

    lines.append("=" * 78)
    lines.append("9. IDÉE FORTE (proposition pour le plan — pas encore codée)")
    lines.append("=" * 78)
    lines.append(
        "IDÉE : « détection de trou par cohérence trackID + longueur canonique », "
        "sans inventer de géométrie fantôme :"
    )
    lines.append(
        "  A) Si deux trackID successifs sont incompatibles avec une transition "
        "physique (ex. on saute une pièce attendue dans la séquence de types), FLAG."
    )
    lines.append(
        "  B) Plus simple et robuste SANS dépendre d'une séquence unique : "
        "si |longueur mesurée - longueur canonique du kind| est grande "
        "(ex. droit mesuré ~100 cm alors que canonique 56), proposer UN trou "
        "« 1 événement manqué ici » dans validation — correction manuelle "
        "(insérer un bout placeholder verrouillé) plutôt qu'auto-invention silencieuse."
    )
    lines.append(
        "  C) Pendant le mapping live : si E/track change de trackID SANS wheelDistance "
        "entre deux IDs distincts non-adjacents logiquement, logger un « transition manquante »."
    )
    lines.append(
        "  D) Comparer N événements tour1 vs tour2 : si N identique mais netQuarters faux, "
        "le trou est structurel (même oubli deux fois) — seul remède = remapper plus lent "
        "ou utiliser trackID pour scinder un segment trop long."
    )
    lines.append(
        "Priorité recommandée pour le prochain plan : (C) détection live track sans trait + "
        "(B) flag longueur vs canonique kind, puis UI « scinder ce bout » manuelle."
    )
    lines.append("")
    lines.append("=" * 78)
    lines.append("10. CONTRAINTES À RESPECTER DANS LE PLAN")
    lines.append("=" * 78)
    lines.append("- Ne pas inventer automatiquement des pièces sans validation utilisateur.")
    lines.append("- Ne pas casser MQTT / courses / architecture.")
    lines.append("- Conserver tours bruts + compatibilité anciennes maps sans trackId.")
    lines.append("- Pas de hardcode de la séquence Test 7.")
    lines.append("")
    lines.append("FIN DU RAPPORT")

    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"Wrote {OUT} ({OUT.stat().st_size} bytes)")
    # résumé console
    print("segments", data.get("segmentCount"), "source", data.get("candidateSource"))
    print("openLoop", data.get("openLoop") or (m or {}).get("openLoop"))
    print("turnSummary", data.get("turnSummary") or (m or {}).get("turnSummary"))
    print("hasTrackIds", data.get("hasTrackIds"), data.get("trackIdCount"))


if __name__ == "__main__":
    main()

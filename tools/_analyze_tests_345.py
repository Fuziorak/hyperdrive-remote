"""Analyse Test 3/4/5 + rapport .txt pour avis externe."""
from __future__ import annotations

import json
import math
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
import track_map as tm  # noqa: E402

OUT = ROOT / "docs" / "analyse_mapping_test3-5.txt"


def bar(val: float, max_v: float = 120.0, width: int = 40) -> str:
    n = max(0, min(width, int(round((val / max_v) * width))))
    return "#" * n + "." * (width - n)


def ascii_path(path: list[dict], w: int = 56, h: int = 22) -> list[str]:
    if not path:
        return ["(vide)"]
    xs = [p["x"] for p in path]
    ys = [p["y"] for p in path]
    minx, maxx = min(xs), max(xs)
    miny, maxy = min(ys), max(ys)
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
    # start / end
    c0, r0 = proj(path[0]["x"], path[0]["y"])
    c1, r1 = proj(path[-1]["x"], path[-1]["y"])
    grid[r0][c0] = "S"
    grid[r1][c1] = "E"
    return ["".join(row) for row in grid]


def classify_row(left: float, right: float) -> str:
    d = tm.classify_turn_detail(left, right)
    return f"{d['turn']:5s} slip={d['slip']:.3f} unc={d['uncertain']} avg={d['avgLen']:.1f} |d|={d['absDiff']:.1f}"


def analyze_course(name: str) -> list[str]:
    path = ROOT / "courses" / f"{name}.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    segs = data.get("segments") or []
    lines: list[str] = []
    lines.append("=" * 78)
    lines.append(f"COURSE : {name}")
    lines.append("=" * 78)
    lines.append(f"Fichier           : courses/{name}.json")
    lines.append(f"segmentCount      : {data.get('segmentCount')}")
    lines.append(f"partCount         : {data.get('partCount')}")
    lines.append(f"turnSummary sauvé : {data.get('turnSummary')}")
    lines.append(f"startLineIndex    : {data.get('startLineIndex')}")
    lines.append(f"comparisons       : {data.get('comparisons')}")
    lines.append(f"lap1 brut présent : {'lap1' in data}")
    lines.append(f"lap2 brut présent : {'lap2' in data}")
    lines.append("")

    lines.append("--- Séquence fusionnée (mesures L/R) ---")
    lines.append(
        f"{'#':>3} {'L':>6} {'R':>6} {'len':>6} {'turn_saved':>12} {'match':>5} {'conf':>5} {'flags'}"
    )
    for s in segs:
        flags = []
        if s.get("startLine"):
            flags.append("STARTLINE")
        if s.get("piece"):
            flags.append(f"piece={s.get('piece')}")
        if s.get("turnUncertain"):
            flags.append("UNCERTAIN")
        if s.get("turnLocked"):
            flags.append("LOCKED")
        if s.get("matched") is False:
            flags.append("MISMATCH")
        lines.append(
            f"{int(s['id']):3d} {float(s['left']):6.1f} {float(s['right']):6.1f} "
            f"{float(s.get('length') or tm.segment_length(s['left'], s['right'])):6.1f} "
            f"{str(s.get('turn')):>12} {str(s.get('matched')):>5} "
            f"{('' if s.get('confidence') is None else f'{float(s['confidence']):.2f}'):>5} "
            f"{' '.join(flags)}"
        )
    lines.append("")

    lines.append("--- Détail tour1 / tour2 + reclassification actuelle ---")
    for s in segs:
        l1 = s.get("lap1") or {}
        l2 = s.get("lap2") or {}
        left, right = float(s["left"]), float(s["right"])
        lines.append(
            f"#{int(s['id']):02d} fusion L/R={left:.1f}/{right:.1f}  "
            f"lap1={l1.get('left')}/{l1.get('right')} ({l1.get('turn')})  "
            f"lap2={l2.get('left')}/{l2.get('right')} ({l2.get('turn')})"
        )
        lines.append(f"     reclass: {classify_row(left, right)}")
    lines.append("")

    # Histogramme longueurs
    lines.append("--- Histogramme longueurs moyennes (fusion) ---")
    for s in segs:
        ln = float(s.get("length") or tm.segment_length(s["left"], s["right"]))
        mark = ""
        if tm.is_start_line(s):
            mark = " << ligne START ~22"
        elif tm.is_start_half(s):
            mark = " << moitié START ~33"
        elif ln > tm._LEN_LONG_CM:
            mark = " << LONG (possible trait manqué)"
        elif ln < tm._LEN_SHORT_CM:
            mark = " << SHORT (possible parasite)"
        turn = s.get("turn")
        lines.append(f"#{int(s['id']):02d} {bar(ln)} {ln:6.1f} cm  [{turn}]{mark}")
    lines.append("")

    # Slip chart
    lines.append("--- Slip |L-R|/avg (seuils 8% / 12%) ---")
    lines.append("         0%        8%       12%                      ")
    for s in segs:
        left, right = float(s["left"]), float(s["right"])
        slip = tm._slip_ratio(left, right)
        # scale 0..0.40 -> 40 chars
        pos = int(round(min(0.40, slip) / 0.40 * 40))
        row = ["."] * 40
        row[int(0.08 / 0.40 * 40)] = "|"
        row[int(0.12 / 0.40 * 40)] = "|"
        if 0 <= pos < 40:
            row[pos] = "*"
        detail = tm.classify_turn_detail(left, right)
        lines.append(f"#{int(s['id']):02d} {''.join(row)} {slip*100:5.1f}% -> {detail['turn']}{'?' if detail['uncertain'] else ''}")
    lines.append("")

    # Rebuild with current algo
    raw = tm._raw_from_segments(segs)
    ctrl = tm.TrackController(lambda _e: None)
    rebuilt = ctrl._map_from_raw(raw, draft=False)
    lines.append("--- Après rebuild algo actuel ---")
    lines.append(f"turnSummary  : {rebuilt.get('turnSummary')}")
    lines.append(f"openLoop     : {rebuilt.get('openLoop')}")
    lines.append(f"startPiece   : {rebuilt.get('startPiece')}")
    lines.append(f"intersections: {rebuilt.get('intersections')}")
    lines.append(f"lengthFlags  : {rebuilt.get('lengthFlags')}")
    val = rebuilt.get("validation") or {}
    lines.append(f"validation.ok: {val.get('ok')}")
    for w in val.get("warnings") or []:
        lines.append(f"  WARN: {w}")
    lines.append("")

    lines.append("--- Tracé OUVERT (avant close_loop) ASCII — S=start E=end ---")
    path_open = rebuilt.get("pathOpen") or (rebuilt.get("openLoop") or {}).get("pathOpen") or []
    # pathOpen is on map root
    if not path_open:
        # rebuild geometry open manually
        prepared = []
        for s in rebuilt["segments"]:
            prepared.append({k: s[k] for k in ("left", "right", "turn", "turnLocked", "startLine", "piece") if k in s})
        open_path, _ranges, _h = tm._trace_path(
            [{**s, "left": s["left"], "right": s["right"], "turn": s.get("turn")} for s in rebuilt["segments"]],
            canonical=False,
        )
        path_open = open_path
    for row in ascii_path(path_open):
        lines.append(row)
    gap = float((rebuilt.get("openLoop") or {}).get("gapCm") or 0)
    lines.append(f"Écart fermeture ouverte : {gap:.1f} cm")
    lines.append("")

    lines.append("--- Tracé FERMÉ (après close_loop, affichage UI) ASCII ---")
    for row in ascii_path(rebuilt.get("path") or []):
        lines.append(row)
    lines.append("")

    lines.append("--- Tracé CANONIQUE (affichage optionnel) ASCII ---")
    for row in ascii_path(rebuilt.get("pathCanonical") or []):
        lines.append(row)
    lines.append("")

    # Net quarters diagnosis
    ts = rebuilt.get("turnSummary") or {}
    lines.append("--- Diagnostic topologie ---")
    lines.append(
        f"Droits={sum(1 for s in rebuilt['segments'] if s.get('turn') in ('straight','intersection'))} "
        f"G={ts.get('lefts')} D={ts.get('rights')} X={ts.get('intersections')} "
        f"netQuarters={ts.get('netQuarters')} closed={ts.get('closed')}"
    )
    if not ts.get("closed"):
        need = 4 - abs(int(ts.get("netQuarters") or 0)) if abs(int(ts.get("netQuarters") or 0)) < 4 else 0
        lines.append(
            "Boucle non standard : pour un circuit simple on attend net=±4 ; "
            "pour un 8 on attend net=0. Ici la classification / événements manquants empêchent la fermeture."
        )
        if need:
            lines.append(f"(écart à ±4 : environ {need} quart(s) manquant(s) ou mal signés)")
    lines.append("")

    # Event count hypothesis
    lines.append("--- Hypothèse nombre d'événements ---")
    n = len(segs)
    lines.append(f"Événements enregistrés : {n}")
    # Rough expected pieces from length sum / 56
    total_len = sum(float(s.get("length") or tm.segment_length(s["left"], s["right"])) for s in segs)
    lines.append(f"Longueur totale fusion  : {total_len:.1f} cm")
    lines.append(
        f"Si droits~56 + virages~44 + START~55 : ordre de grandeur pièces ≈ "
        f"{total_len / 50:.1f} (indicatif, pas une vérité terrain)"
    )
    long_segs = [int(s["id"]) for s in rebuilt["segments"] if s.get("lengthFlag") == "long"]
    short_segs = [int(s["id"]) for s in rebuilt["segments"] if s.get("lengthFlag") == "short"]
    if long_segs:
        lines.append(f"Segments LONG (possible fusion de 2 pièces / trait manqué) : {long_segs}")
    if short_segs:
        lines.append(f"Segments SHORT (possible parasite) : {short_segs}")
    if not long_segs and not short_segs:
        lines.append(
            "Aucune longueur aberrante flaggée : si un événement manque, "
            "il peut être 'avalé' dans un voisin resté sous le seuil 70 cm, "
            "ou manquer de façon cohérente sur les DEUX tours (alignement OK mais map incomplète)."
        )
    lines.append("")
    return lines


def main() -> None:
    OUT.parent.mkdir(parents=True, exist_ok=True)
    lines: list[str] = []
    lines.append("RAPPORT D'ANALYSE MAPPING — Tests 3, 4, 5")
    lines.append("Hyperdrive Remote / Anki Overdrive (wheelDistance L/R uniquement)")
    lines.append("Généré pour avis externe — aucune donnée inventée au-delà des rebuilds algo.")
    lines.append("")
    lines.append("CONTEXTE SYSTEME")
    lines.append("- Mapping = 2 tours MQTT wheelDistance, alignement sur ligne 22/22, fusion, géométrie idéalisée.")
    lines.append("- Virage : slip <8% droit ; 8–12% zone incertaine (+ heuristique) ; >=12% virage.")
    lines.append("- START physique = 2 événements (~33 cm + ~22/22), conservés distincts en course.")
    lines.append("- Intersection auto : géométrie OUVERTE, croisement + ~90°, centres <=15 cm ;")
    lines.append("  ignorée si gap ouvert >80 cm (anti-artefact).")
    lines.append("- Géométrie affichée : close_loop redistribue l'écart (cosmétique) ;")
    lines.append("  l'erreur réelle est openLoop.gapCm / headingErrorDeg.")
    lines.append("- Ne dépend PAS de roadPieceId.")
    lines.append("")
    lines.append("LIMITES CONNUES")
    lines.append("- Un événement manquant SUR LES DEUX tours ne peut pas être reconstruit par alignement.")
    lines.append("- Les virages sont dessinés en arcs 90° fixes (idéalisation).")
    lines.append("- Pas de reconstruction automatique de pièces manquantes.")
    lines.append("")

    for name in ("Test 3", "Test 4", "Test 5"):
        lines.extend(analyze_course(name))

    lines.append("=" * 78)
    lines.append("SYNTHESE TRANSVERSALE")
    lines.append("=" * 78)
    lines.append(
        "Comparer pour chaque test : (1) turnSummary.closed / netQuarters, "
        "(2) openLoop.gapCm avant déformation, (3) présence START half+line, "
        "(4) segments UNCERTAIN / LONG / SHORT, (5) intersections skippedReason."
    )
    lines.append(
        "Si gap ouvert élevé + netQuarters hors {-4,0,4} : le problème principal est "
        "classification et/ou événements manquants, PAS le lissage close_loop."
    )
    lines.append(
        "Si les deux tours ont le même N < N_attendu : l'algo de fusion est fidèle aux mesures "
        "mais la carte physique est sous-échantillonnée (trait IR manqué aux deux passages)."
    )
    lines.append("")
    lines.append("FIN DU RAPPORT")

    OUT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"Wrote {OUT} ({OUT.stat().st_size} bytes)")


if __name__ == "__main__":
    main()

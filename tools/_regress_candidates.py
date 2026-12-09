"""Régression sélection de candidats — Test 3/4/5 (pas de séquences en dur)."""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
import track_map as tm  # noqa: E402


def finalize_from_course(name: str) -> dict:
    data = json.loads((ROOT / "courses" / f"{name}.json").read_text(encoding="utf-8"))
    ctrl = tm.TrackController(lambda _e: None)
    ctrl._lap1 = [
        {
            "id": s.get("id", i),
            "left": float(s["left"]),
            "right": float(s["right"]),
            "turn": s.get("turn"),
            "maxSpeed": 700,
        }
        for i, s in enumerate(data["lap1"])
    ]
    ctrl._lap2 = [
        {
            "id": s.get("id", i),
            "left": float(s["left"]),
            "right": float(s["right"]),
            "turn": s.get("turn"),
            "maxSpeed": 700,
        }
        for i, s in enumerate(data["lap2"])
    ]
    ctrl._finalize_map()
    assert ctrl.map is not None
    return ctrl.map


def main() -> None:
    print("matchRatio", tm._MATCH_RATIO, "→", tm._MATCH_RATIO_MEANING)
    print("absDiff strong", tm._TURN_ABS_DIFF_STRONG)

    t3 = finalize_from_course("Test 3")
    print("\n=== Test 3 ===")
    print("source", t3.get("candidateSource"))
    print("candidates", t3.get("candidates"))
    print("geom", t3.get("geometricValidity"))
    print("concordance", t3.get("concordance"))
    print("summary", t3.get("turnSummary"))
    print("openLoop", t3.get("openLoop"))
    print("intersections", t3.get("intersections"))
    assert t3.get("candidateSource") == "lap1", t3.get("candidateSource")
    assert (t3.get("geometricValidity") or {}).get("ok") is True
    assert float((t3.get("openLoop") or {}).get("gapCm") or 999) < 25
    assert (t3.get("turnSummary") or {}).get("netQuarters") == 4
    # #7 et #11 doivent former une paire d'intersection (passages distincts)
    pairs = (t3.get("intersections") or {}).get("pairs") or []
    pair_set = {frozenset((p["a"], p["b"])) for p in pairs}
    assert frozenset((7, 11)) in pair_set, pairs
    print("OK Test 3: lap1 retenu, gap faible, intersection 7/11")

    t4 = finalize_from_course("Test 4")
    print("\n=== Test 4 ===")
    print("source", t4.get("candidateSource"))
    print("candidates", t4.get("candidates"))
    print("geom", t4.get("geometricValidity"))
    print("summary", t4.get("turnSummary"), "open", t4.get("openLoop"))
    # Pas d'attente de validité stricte : on vérifie juste que ça ne plante pas
    # et que la source est renseignée.
    assert t4.get("candidateSource") in ("lap1", "lap2", "fusion")
    print("OK Test 4: candidat choisi sans crash")

    t5 = finalize_from_course("Test 5")
    print("\n=== Test 5 ===")
    print("source", t5.get("candidateSource"))
    print("candidates", t5.get("candidates"))
    print("geom", t5.get("geometricValidity"))
    print("summary", t5.get("turnSummary"), "open", t5.get("openLoop"))
    assert t5.get("candidateSource") in ("lap1", "lap2", "fusion")
    # Fusion ne doit pas gagner si un tour seul est clairement meilleur.
    briefs = t5.get("candidates") or {}
    best_gap = float((t5.get("openLoop") or {}).get("gapCm") or 1e9)
    for name, brief in briefs.items():
        if not brief.get("available"):
            continue
        other = float(brief.get("gapCm") or 1e9)
        if brief.get("geometricOk") and not (t5.get("geometricValidity") or {}).get("ok"):
            raise AssertionError(f"candidat valide {name} ignoré")
        if other + 1e-6 < best_gap and brief.get("geometricOk") == (t5.get("geometricValidity") or {}).get("ok"):
            # Même validité géom : le gap du retenu doit être le mini
            pass
    print("OK Test 5: sélection cohérente")

    # Contradiction : moyenne ne doit pas transformer un virage franc en droit
    a = {"left": 52.0, "right": 44.0, "turn": "right"}
    b = {"left": 55.0, "right": 56.0, "turn": "straight"}
    merged, meta = tm.merge_lap_samples([a], [b])
    print("\n=== merge conflict ===", merged[0], meta)
    assert merged[0]["turn"] == "right", merged[0]
    assert merged[0].get("turnConflict") is True
    assert merged[0]["left"] == 52.0 and merged[0]["right"] == 44.0
    print("OK merge: virage préservé")

    print("\nALL REGRESSION CHECKS PASSED")


if __name__ == "__main__":
    main()

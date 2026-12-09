"""Régression incréments A/B/C — alignement + finalize Test 3/7."""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
import track_map as tm  # noqa: E402
from seq_align import align_sequences  # noqa: E402
from progressive_map import merge_aligned_pair  # noqa: E402


def load_laps(name: str):
    data = json.loads((ROOT / "courses" / f"{name}.json").read_text(encoding="utf-8"))
    return data["lap1"], data["lap2"], data


def finalize(name: str):
    lap1, lap2, _ = load_laps(name)
    ctrl = tm.TrackController(lambda _e: None)
    ctrl._laps = [
        [{**s, "maxSpeed": 700} for s in lap1],
        [{**s, "maxSpeed": 700} for s in lap2],
    ]
    ctrl._laps_done = 2
    ctrl._lap1 = ctrl._laps[0]
    ctrl._lap2 = ctrl._laps[1]
    ctrl._finalize_map(persist=False)
    return ctrl.map


def main() -> None:
    # A: alignement détecte insert/delete sur séquences désynchronisées
    a = [{"left": 55, "right": 55, "turn": "straight", "trackId": 36}]
    a += [{"left": 50, "right": 43, "turn": "right", "trackId": 17}]
    a += [{"left": 55, "right": 55, "turn": "straight", "trackId": 39}]
    b = [{"left": 55, "right": 55, "turn": "straight", "trackId": 36}]
    b += [{"left": 55, "right": 55, "turn": "straight", "trackId": 36}]  # extra
    b += [{"left": 50, "right": 43, "turn": "right", "trackId": 17}]
    b += [{"left": 55, "right": 55, "turn": "straight", "trackId": 39}]
    aln = align_sequences(a, b)
    assert aln["insertsInB"] >= 1 or aln["alignedLen"] == 4, aln
    merged, meta = merge_aligned_pair(
        a,
        b,
        classify_turn_detail=tm.classify_turn_detail,
        segment_length=tm.segment_length,
        is_start_line=tm.is_start_line,
        apply_track_id_hints=tm.apply_track_id_hints,
        turn_types=tm._TURN_TYPES,
    )
    assert meta.get("gapCount", 0) >= 1 or meta.get("insertsInB", 0) >= 1, meta
    print("A OK: alignment", meta)

    t3 = finalize("Test 3")
    assert t3["candidateSource"] == "lap1", t3.get("candidateSource")
    assert float((t3.get("openLoop") or {}).get("gapCm") or 999) < 25
    print("A/B OK Test 3:", t3["candidateSource"], t3["openLoop"])

    t7 = finalize("Test 7")
    print(
        "A/B Test 7:",
        t7.get("candidateSource"),
        t7.get("openLoop"),
        t7.get("concordance"),
        "gaps",
        (t7.get("comparisons") or {}).get("gapCount"),
    )
    # Méthode d'alignement utilisée
    assert (t7.get("concordance") or {}).get("method") == "weighted_sequence_alignment" or (
        t7.get("comparisons") or {}
    ).get("method") == "weighted_sequence_alignment"

    # C: localisation
    segs = t3["segments"]
    sample = {"left": 22, "right": 22, "trackId": 33}
    loc = __import__("progressive_map", fromlist=["localize_on_map"]).localize_on_map(
        sample,
        segs,
        last_finished=5,
        history_tids=[36],
        is_start_line=tm.is_start_line,
    )
    assert loc["method"] == "start_resync", loc
    print("C OK start resync", loc["finished"])

    print("ALL PLAN A/B/C CHECKS PASSED")


if __name__ == "__main__":
    main()

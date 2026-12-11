"""
Cartographie progressive + localisation simple (pas un SLAM robotique complet).

- Alignement pondéré entre tours (seq_align).
- Carte consensus : observations empilées, jamais de pièce inventée silencieusement.
- Localisation : hypothèses sur index carte via trackId + L/R + historique + START.
"""

from __future__ import annotations

import time
import uuid
from typing import Any, Callable

from seq_align import align_sequences, pair_cost

ClassifyFn = Callable[[float, float], dict[str, Any]]
SegLenFn = Callable[[float, float], float]
IsStartFn = Callable[[dict[str, Any]], bool]


def _sample_turn(s: dict[str, Any], classify_turn_detail: ClassifyFn) -> str:
    if s.get("turn") in ("straight", "left", "right", "intersection"):
        return str(s["turn"])
    return str(classify_turn_detail(float(s["left"]), float(s["right"]))["turn"])


def merge_aligned_pair(
    lap_a: list[dict[str, Any]],
    lap_b: list[dict[str, Any]],
    *,
    classify_turn_detail: ClassifyFn,
    segment_length: SegLenFn,
    is_start_line: IsStartFn,
    apply_track_id_hints: Callable[[dict[str, Any]], dict[str, Any]],
    turn_types: frozenset[str],
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Fusionne deux tours via alignement (plus de zip par index).

    Un événement présent sur un seul tour est conservé (observé), marqué uncertain /
    onlyIn — on n'invente rien.
    """
    aln = align_sequences(lap_a, lap_b)
    merged: list[dict[str, Any]] = []
    conflicts = 0
    matched = 0
    conf_sum = 0.0
    gaps = 0

    for ia, ib in aln["pairs"]:
        a = lap_a[ia] if ia is not None else None
        b = lap_b[ib] if ib is not None else None
        idx = len(merged)

        if a is not None and b is not None:
            detail_a = classify_turn_detail(float(a["left"]), float(a["right"]))
            detail_b = classify_turn_detail(float(b["left"]), float(b["right"]))
            turn_a, turn_b = str(detail_a["turn"]), str(detail_b["turn"])
            a_start = is_start_line(a)
            b_start = is_start_line(b)
            conflict = False
            if a_start or b_start:
                src = a if a_start else b
                left, right = float(src["left"]), float(src["right"])
                turn = "straight"
                uncertain = False
                mode = "start_signature"
            elif turn_a == turn_b:
                left = (float(a["left"]) + float(b["left"])) / 2.0
                right = (float(a["right"]) + float(b["right"])) / 2.0
                turn = turn_a
                uncertain = bool(detail_a["uncertain"] or detail_b["uncertain"])
                mode = "average"
                matched += 1
            else:
                conflict = True
                conflicts += 1
                prefer_a = True
                if turn_a in turn_types and turn_b not in turn_types:
                    prefer_a = True
                elif turn_b in turn_types and turn_a not in turn_types:
                    prefer_a = False
                else:
                    prefer_a = float(detail_a["absDiff"]) >= float(detail_b["absDiff"])
                src = a if prefer_a else b
                src_d = detail_a if prefer_a else detail_b
                left, right = float(src["left"]), float(src["right"])
                turn = str(src_d["turn"])
                uncertain = True
                mode = "prefer_a" if prefer_a else "prefer_b"
            # trackId : seulement si les deux d'accord, sinon celui du côté préféré / non conflictuel
            tid = None
            ta, tb = a.get("trackId"), b.get("trackId")
            try:
                ta_i = int(ta) if ta is not None else None
                tb_i = int(tb) if tb is not None else None
            except (TypeError, ValueError):
                ta_i = tb_i = None
            if ta_i and tb_i and ta_i == tb_i:
                tid = ta_i
            elif not conflict:
                tid = ta_i or tb_i
            else:
                tid = ta_i if mode.endswith("a") or mode == "prefer_a" else tb_i
                if mode == "average":
                    tid = ta_i or tb_i
                if mode == "prefer_b":
                    tid = tb_i or ta_i
                if mode == "prefer_a":
                    tid = ta_i or tb_i
            conf = max(0.0, min(1.0, 1.0 - pair_cost(a, b) / 8.0))
            conf_sum += conf
            seg = {
                "id": idx,
                "left": round(left, 3),
                "right": round(right, 3),
                "turn": turn,
                "length": round(segment_length(left, right), 3),
                "maxSpeed": 700,
                "startLine": a_start or b_start or is_start_line({"left": left, "right": right}),
                "turnUncertain": uncertain or conflict,
                "turnConflict": conflict,
                "mergeMode": mode,
                "matched": (not conflict) and pair_cost(a, b) < 2.0,
                "confidence": round(conf, 3),
                "lap1": {"left": a["left"], "right": a["right"], "turn": turn_a, "trackId": a.get("trackId")},
                "lap2": {"left": b["left"], "right": b["right"], "turn": turn_b, "trackId": b.get("trackId")},
                "observations": 2,
            }
            if tid:
                seg["trackId"] = tid
            seg = apply_track_id_hints(seg)
            # Ne pas laisser un trackId du mauvais tour écraser un virage conflict-résolu.
            if conflict and seg.get("pieceKind") in ("straight",) and turn in turn_types:
                seg["turn"] = turn
                seg["turnUncertain"] = True
            merged.append(seg)
        else:
            gaps += 1
            src = a if a is not None else b
            assert src is not None
            detail = classify_turn_detail(float(src["left"]), float(src["right"]))
            only = "lap1" if a is not None else "lap2"
            seg = {
                "id": idx,
                "left": round(float(src["left"]), 3),
                "right": round(float(src["right"]), 3),
                "turn": "straight" if is_start_line(src) else str(detail["turn"]),
                "length": round(segment_length(float(src["left"]), float(src["right"])), 3),
                "maxSpeed": 700,
                "startLine": is_start_line(src),
                "turnUncertain": True,
                "turnConflict": False,
                "mergeMode": f"only_{only}",
                "matched": False,
                "confidence": 0.35,
                "onlyIn": only,
                "gap": True,
                "lap1": (
                    {"left": a["left"], "right": a["right"], "turn": a.get("turn"), "trackId": a.get("trackId")}
                    if a
                    else None
                ),
                "lap2": (
                    {"left": b["left"], "right": b["right"], "turn": b.get("turn"), "trackId": b.get("trackId")}
                    if b
                    else None
                ),
                "observations": 1,
            }
            if src.get("trackId") is not None:
                seg["trackId"] = src.get("trackId")
            seg = apply_track_id_hints(seg)
            merged.append(seg)

    meta = {
        **aln,
        "segmentCount": len(merged),
        "matchedCount": matched,
        "turnConflicts": conflicts,
        "gapCount": gaps,
        "meanConfidence": round(conf_sum / max(1, matched + conflicts), 3),
        "concordanceOk": gaps == 0 and conflicts == 0,
        "method": "weighted_sequence_alignment",
    }
    return merged, meta


def build_consensus_from_laps(
    laps: list[list[dict[str, Any]]],
    *,
    classify_turn_detail: ClassifyFn,
    segment_length: SegLenFn,
    is_start_line: IsStartFn,
    apply_track_id_hints: Callable[[dict[str, Any]], dict[str, Any]],
    turn_types: frozenset[str],
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Construit une séquence consensus en alignant successivement chaque tour sur le backbone."""
    if not laps:
        return [], {"lapCount": 0}
    backbone = list(laps[0])
    meta_all: list[dict[str, Any]] = []
    for k, lap in enumerate(laps[1:], start=2):
        merged, meta = merge_aligned_pair(
            backbone,
            lap,
            classify_turn_detail=classify_turn_detail,
            segment_length=segment_length,
            is_start_line=is_start_line,
            apply_track_id_hints=apply_track_id_hints,
            turn_types=turn_types,
        )
        meta["alignedLap"] = k
        meta_all.append(meta)
        # Backbone suivant = fusion (événements observés, y compris gaps comblés par l'autre tour)
        backbone = []
        for s in merged:
            backbone.append(
                {
                    "left": s["left"],
                    "right": s["right"],
                    "turn": s.get("turn"),
                    "trackId": s.get("trackId"),
                    "pieceKind": s.get("pieceKind"),
                    "startLine": s.get("startLine"),
                    "maxSpeed": 700,
                    "observations": s.get("observations", 1),
                    "uid": s.get("uid") or str(uuid.uuid4())[:8],
                }
            )
    # Annoter uid / confiance sur le résultat final
    final, last_meta = (
        (backbone, meta_all[-1])
        if len(laps) == 1
        else (
            [
                apply_track_id_hints(
                    {
                        **s,
                        "id": i,
                        "length": segment_length(float(s["left"]), float(s["right"])),
                        "turnUncertain": int(s.get("observations") or 1) < 2,
                        "confidence": min(1.0, 0.4 + 0.2 * int(s.get("observations") or 1)),
                        "observations": int(s.get("observations") or 1),
                    }
                )
                for i, s in enumerate(backbone)
            ],
            meta_all[-1] if meta_all else {},
        )
    )
    if len(laps) == 1:
        final = [
            apply_track_id_hints(
                {
                    "id": i,
                    "left": float(s["left"]),
                    "right": float(s["right"]),
                    "turn": s.get("turn") or classify_turn_detail(float(s["left"]), float(s["right"]))["turn"],
                    "length": segment_length(float(s["left"]), float(s["right"])),
                    "maxSpeed": 700,
                    "startLine": bool(s.get("startLine")) or is_start_line(s),
                    "trackId": s.get("trackId"),
                    "turnUncertain": True,
                    "confidence": 0.4,
                    "observations": 1,
                    "uid": str(uuid.uuid4())[:8],
                }
            )
            for i, s in enumerate(laps[0])
        ]
    return final, {"lapCount": len(laps), "alignments": meta_all, **last_meta}


def localize_on_map(
    sample: dict[str, Any],
    segments: list[dict[str, Any]],
    *,
    last_finished: int | None,
    history_tids: list[int],
    is_start_line: IsStartFn,
    race_match_ratio: float = 1.3,
    sample_turn: str | None = None,
) -> dict[str, Any]:
    """Estime le segment venant d'être parcouru (plusieurs hypothèses si ambigu).

    `sample_turn` (pièce reconnue par longueurs : straight / left / right) remplace la
    comparaison L/R brute quand il est fourni. Les virages déduits (`inferred`, trait
    souvent perdu) peuvent être sautés sans pénalité.
    """
    n = len(segments)
    if n <= 0:
        return {"finished": 0, "hypotheses": [], "uncertain": True, "method": "empty"}

    # Resync START
    start_idxs = [i for i, s in enumerate(segments) if s.get("startLine") or is_start_line(s)]
    if is_start_line(sample) and start_idxs:
        fin = start_idxs[0]
        return {
            "finished": fin,
            "hypotheses": [{"index": fin, "score": 1.0, "reason": "start_line"}],
            "uncertain": False,
            "method": "start_resync",
            "resynced": True,
        }

    tid = None
    try:
        if sample.get("trackId") is not None:
            tid = int(sample["trackId"])
            if tid == 0:
                tid = None
    except (TypeError, ValueError):
        tid = None

    candidates: list[dict[str, Any]] = []
    for i, seg in enumerate(segments):
        score = 0.0
        reasons: list[str] = []
        # Proximité séquentielle depuis dernière position
        if last_finished is not None:
            dist = (i - last_finished) % n
            # Pièces déduites intermédiaires : sautables (le host perd souvent ce trait).
            if dist >= 2 and all(
                segments[(last_finished + k) % n].get("inferred") for k in range(1, dist)
            ):
                dist = 1
                reasons.append("skip_inferred")
            if sample_turn is not None:
                # Mode longueurs : le type de pièce prime, la proximité départage.
                score += {0: 1.0, 1: 4.0, 2: 2.5, 3: 1.5}.get(dist, -1.0 if dist > n // 2 else 0.0)
                if dist <= 3:
                    reasons.append(("same_as_last", "next", "skip1", "skip2")[dist])
            elif dist == 0:
                score += 3.0
                reasons.append("same_as_last")
            elif dist == 1:
                score += 4.0
                reasons.append("next")
            elif dist == 2:
                score += 1.5
                reasons.append("skip1")
            elif dist > n // 2:
                score -= 1.0
        seg_tid = None
        try:
            if seg.get("trackId") is not None:
                seg_tid = int(seg["trackId"])
                if seg_tid == 0:
                    seg_tid = None
        except (TypeError, ValueError):
            seg_tid = None
        if tid is not None and seg_tid is not None:
            if tid == seg_tid:
                score += 3.5
                reasons.append("trackId")
            else:
                score -= 2.0
        # Type de pièce (longueurs) si fourni, sinon L/R brut
        if sample_turn is not None:
            seg_turn = seg.get("turn") or "straight"
            same = seg_turn == sample_turn or (
                sample_turn == "straight" and seg_turn == "intersection"
            )
            if same:
                score += 3.0
                reasons.append("piece")
            else:
                score -= 3.0
        else:
            try:
                la, ra = float(sample["left"]), float(sample["right"])
                lb, rb = float(seg.get("left", 0)), float(seg.get("right", 0))
                ratio_ok = True
                for x, y in ((la, lb), (ra, rb)):
                    lo, hi = min(abs(x), abs(y)), max(abs(x), abs(y))
                    if lo > 1e-6 and hi / lo > race_match_ratio and abs(abs(x) - abs(y)) > 3:
                        ratio_ok = False
                if ratio_ok:
                    score += 2.0
                    reasons.append("lr")
                else:
                    score -= 1.0
            except (TypeError, ValueError):
                pass
        # Historique trackIds (répétés OK : score faible)
        if tid is not None and history_tids:
            if history_tids[-1:] == [tid]:
                score += 0.3
        candidates.append({"index": i, "score": round(score, 3), "reason": "+".join(reasons) or "weak"})

    candidates.sort(key=lambda c: -c["score"])
    top = candidates[:5]
    best = top[0]
    uncertain = len(top) > 1 and (top[0]["score"] - top[1]["score"]) < 1.25
    return {
        "finished": int(best["index"]),
        "hypotheses": top,
        "uncertain": uncertain,
        "method": "multi_hypothesis",
        "resynced": False,
        "score": best["score"],
        "ts": time.time(),
    }

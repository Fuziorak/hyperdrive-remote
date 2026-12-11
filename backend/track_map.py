"""
Mapping de la piste officielle Anki Overdrive à partir des traits `wheelDistance`.

Le véhicule publie un trait à chaque jonction de pièce : { left, right } = distance (cm)
parcourue par chaque roue depuis le trait précédent. Un trait = une pièce, sauf START
(= 2 traits ~33 cm + 22/22, toujours 2 événements en course).

- Classification par longueurs de pièces officielles : chaque trait (roue G, roue D) prend la
  pièce la plus proche (droit ≈ 55/55, virage D / G = quart de cercle) ; la voie et l'écart
  de roues sont ajustés sur le tour entier. Plus de seuil de glissement par trait.
- Traits perdus par le host : les virages manquants (bilan ≠ ±4 quarts) sont déduits à
  l'endroit qui referme le tracé, marqués `inferred`, puis confirmés sur un 2ᵉ tour.
- Virages dessinés en arcs 90° fixes. Intersections détectées sur la géométrie *ouverte*
  (croisement + ≈90° + centres ≤ tolérance). Longueurs aberrantes signalées (hors START).
- Mapping adaptatif multi-tours (stop dès 1 tour si fermeture sur bout départ, max 4) : alignement
  (insert/delete/mismatch), consensus progressif, meilleure carte conservée.
- Fusion : plus de zip par index ; événements vus sur un seul tour conservés.
- Localisation course : hypothèses (pièce reconnue par longueurs + historique + START) ;
  un virage déduit peut être sauté sans pénalité.
- `E/track.trackID` : simple annotation (pieceKind), ne décide plus du type de pièce.
- Affichage ouvert par défaut ; canonique / fermeture cosmétique optionnels.
"""

from __future__ import annotations

import itertools
import json
import math
import re
import time
from pathlib import Path
from typing import Any, Callable

from progressive_map import build_consensus_from_laps, localize_on_map, merge_aligned_pair

Listener = Callable[[dict[str, Any]], None]

# Classification L/R trait par trait : affichage live seulement (la map utilise les longueurs).
# < straight → droit probable ; entre les deux → zone incertaine ; ≥ turn → virage probable.
_TURN_SLIP_STRAIGHT = 0.08
_TURN_SLIP_TURN = 0.12
# Alias historique (seuil « virage net »).
_TURN_SLIP = _TURN_SLIP_TURN
# |L−R| absolu : indice fort de virage même si slip < 12 % (configurable).
_TURN_ABS_DIFF_STRONG = 6.0
# Zone incertaine : heuristique longueur + |L−R| absolu (ex. 46/51 → gauche).
_UNCERTAIN_MIN_ABS_DIFF = 4.0
_UNCERTAIN_MAX_AVG_LEN = 52.0
# Rayon (cm) d'un virage officiel au centre de la voie : arc de 90° ≈ 44 cm, comme mesuré.
_CURVE_RADIUS = 28.0
# Repère ligne de départ : trait court et droit (22/22 mesuré à chaque tour).
_START_LINE_MAX_LEN = 25.0
_START_LINE_MAX_DIFF = 5.0
# Première moitié de la pièce START (~32–33 cm), juste avant le 22/22.
_START_HALF_MIN_LEN = 28.0
_START_HALF_MAX_LEN = 40.0
_START_HALF_MAX_DIFF = 8.0
# Intersections : centres proches + directions ≈ perpendiculaires (détection sur géométrie ouverte).
_INTERSECTION_CENTER_TOL_CM = 15.0
_INTERSECTION_MAX_ABS_DOT = 0.35  # |cos θ| ; 0.35 ≈ angle entre ~70° et 110°
# Si la boucle ouverte est trop écartée, les croisements sont souvent des artefacts.
_INTERSECTION_MAX_OPEN_GAP_CM = 80.0
# Longueurs aberrantes (hors pièce START) — avertissement seul, aucune pièce inventée.
_LEN_SHORT_CM = 18.0
_LEN_LONG_CM = 70.0
# Dimensions canoniques (affichage optionnel) — mesures brutes toujours conservées.
_CANON_STRAIGHT_CM = 56.0
_CANON_START_HALF_CM = 33.0
_CANON_START_LINE_CM = 22.0
# IDs de type Anki (MQTT E/track.trackID) — pas un ID d'exemplaire unique.
_PIECE_STRAIGHT_IDS = frozenset({36, 39, 40, 48, 51})
_PIECE_CURVE_IDS = frozenset({17, 18, 20, 23, 24, 27})
_PIECE_START_IDS = frozenset({33, 34})  # 34 = 1ʳᵉ moitié, 33 = moitié ligne
_PIECE_INTERSECTION_IDS = frozenset({10})
_PIECE_KIND = {
    **{i: "straight" for i in _PIECE_STRAIGHT_IDS},
    **{i: "curve" for i in _PIECE_CURVE_IDS},
    **{i: "start" for i in _PIECE_START_IDS},
    **{i: "intersection" for i in _PIECE_INTERSECTION_IDS},
}
# Validation de fermeture de boucle (avant redistribution visuelle).
_LOOP_GAP_WARN_CM = 25.0
_LOOP_HEADING_WARN_DEG = 25.0
# Garde-fou : nombre max de bouts par tour.
_MAX_PARTS = 50
# Concordance tour1/tour2 : max(|L1|,|L2|)/min <= ratio (ou |Δ| <= floor).
# 1.1 = tolérance ~10 % relative entre les deux tours (pas une note de qualité géométrique).
_MATCH_RATIO = 1.1
# Course: un bout peut varier jusqu'à ~30% et rester reconnu (ex. 1.3/1).
_RACE_MATCH_RATIO = 1.3
# Floor so tiny distances still match without exploding the ratio.
_MATCH_ABS_FLOOR = 3.0
_MATCH_RATIO_MEANING = (
    f"Concordance L/R entre tours : max/min <= {_MATCH_RATIO} "
    f"ou |Δ| <= {_MATCH_ABS_FLOOR} cm (indépendant de la validité géométrique)"
)
_MIN_SEGMENTS = 3
# Mapping adaptatif multi-tours.
# Stop dès qu'un tour se referme sur le bout de départ (même le 1er) ;
# tours suivants seulement si la géométrie n'est pas encore bonne. Max = plafond.
_MAX_MAP_LAPS = 4
_MAX_MAP_SEC = 240.0
_MIN_LAPS_BEFORE_STOP = 1
# Tolérances stop (utilisées si on continue après un 1er tour imparfait).
_STOP_MAX_GAPS = 2
_STOP_MAX_CONFLICTS = 1
_STOP_PLATEAU_STREAK = 1
# Course auto : vitesses absolues 0–1000 (droits / bout(s) avant virage / virages).
_STRAIGHT_MAX_SPEED = 1000
_DEFAULT_TURN_SPEED = 300
# Nombre de bouts droits freinés avant un virage (0 = off, max 3).
_DEFAULT_LOOKAHEAD = 1
# Types de bout reconnus (course : intersection ≡ droit).
_STRAIGHT_LIKE = frozenset({"straight", "intersection"})
_TURN_TYPES = frozenset({"left", "right"})
_MANUAL_TURN_TYPES = frozenset({"straight", "left", "right", "intersection"})
# Obstacle posé au milieu d'un bout, côté gauche / droit dans le sens de circulation.
_OBSTACLE_SIDES = frozenset({"left", "right"})
# On change de voie en entrant dans le bout qui précède l'obstacle (N bouts d'avance).
_AVOID_LOOKAHEAD = 1

_ROOT = Path(__file__).resolve().parent.parent
# Map active (reprise au redémarrage) + pointeur vers la dernière course nommée.
_MAP_PATH = _ROOT / "maps" / "track.json"
_LAST_COURSE_PATH = _ROOT / "maps" / "last_course.txt"
# Bibliothèque des courses sauvegardées (un .json par course).
_COURSES_DIR = _ROOT / "courses"


def _safe_course_name(name: str) -> str:
    cleaned = re.sub(r"[^\w\- ]+", "", (name or "").strip(), flags=re.UNICODE)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    if not cleaned:
        raise ValueError("Nom de course invalide")
    return cleaned[:64]


def segment_length(left: float, right: float) -> float:
    return max(0.0, (float(left) + float(right)) / 2.0)


def _slip_ratio(left: float, right: float) -> float:
    avg = max(segment_length(left, right), 1.0)
    return abs(float(left) - float(right)) / avg


def classify_turn_detail(left: float, right: float) -> dict[str, Any]:
    """Classification détaillée : turn + incertitude (slip 8 % / 12 % + |L−R| absolu)."""
    left_f, right_f = float(left), float(right)
    avg = segment_length(left_f, right_f)
    diff = abs(left_f - right_f)
    slip = diff / max(avg, 1.0)
    direction = "right" if right_f < left_f else "left"
    # |L−R| >= seuil fort → virage même si slip < 12 %.
    if diff >= _TURN_ABS_DIFF_STRONG:
        turn, uncertain = direction, slip < _TURN_SLIP_TURN
    elif slip < _TURN_SLIP_STRAIGHT:
        turn, uncertain = "straight", False
    elif slip >= _TURN_SLIP_TURN:
        turn, uncertain = direction, False
    else:
        # Zone grise 8–12 % : longueur courte + écart absolu → virage probable.
        if diff >= _UNCERTAIN_MIN_ABS_DIFF and avg <= _UNCERTAIN_MAX_AVG_LEN:
            turn, uncertain = direction, True
        else:
            turn, uncertain = "straight", True
    return {
        "turn": turn,
        "uncertain": uncertain,
        "slip": round(slip, 4),
        "absDiff": round(diff, 2),
        "avgLen": round(avg, 2),
    }


def classify_turn(left: float, right: float) -> str:
    """straight / right / left (intersection se pose après la géométrie)."""
    return str(classify_turn_detail(left, right)["turn"])


def piece_kind_from_track_id(track_id: Any) -> str | None:
    """Kind Anki depuis trackID, ou None si inconnu / absent."""
    try:
        tid = int(track_id)
    except (TypeError, ValueError):
        return None
    return _PIECE_KIND.get(tid)


def apply_track_id_hints(sample: dict[str, Any]) -> dict[str, Any]:
    """Enrichit un échantillon avec trackId : type de pièce + classification renforcée.

    wheelDistance reste la source de direction L/R ; trackID confirme le *genre* de pièce.
    Sans trackId (anciennes maps / host muet), comportement inchangé.
    """
    out = dict(sample)
    tid = out.get("trackId")
    if tid is None:
        return out
    try:
        tid_i = int(tid)
    except (TypeError, ValueError):
        return out
    out["trackId"] = tid_i
    kind = _PIECE_KIND.get(tid_i)
    out["pieceKind"] = kind
    if out.get("turnLocked"):
        return out
    detail = classify_turn_detail(out.get("left", 0), out.get("right", 0))
    direction = "right" if float(out.get("right", 0)) < float(out.get("left", 0)) else "left"
    if kind == "start":
        out["turn"] = "straight"
        out["turnUncertain"] = False
        out["piece"] = "start"
        # 33 = moitié avec barre ; 34 = première moitié ~33 cm.
        out["startLine"] = tid_i == 33 or bool(out.get("startLine")) or is_start_line(out)
    elif kind == "intersection":
        out["turn"] = "intersection"
        out["turnUncertain"] = False
        out["piece"] = "intersection"
        out["startLine"] = False
    elif kind == "straight":
        out["turn"] = "straight"
        out["turnUncertain"] = False
        out["startLine"] = bool(out.get("startLine")) or is_start_line(out)
    elif kind == "curve":
        out["turn"] = direction
        out["turnUncertain"] = False
        out["startLine"] = False
    else:
        out["turn"] = detail["turn"]
        out["turnUncertain"] = bool(detail["uncertain"])
    return out


def is_start_line(sample: dict[str, Any]) -> bool:
    """Trait court et droit de la pièce départ/arrivée (≈ 22/22)."""
    left, right = float(sample["left"]), float(sample["right"])
    return segment_length(left, right) <= _START_LINE_MAX_LEN and abs(left - right) <= _START_LINE_MAX_DIFF


def is_start_half(sample: dict[str, Any]) -> bool:
    """Première moitié de la pièce START (~33 cm), avant le trait 22/22."""
    left, right = float(sample["left"]), float(sample["right"])
    length = segment_length(left, right)
    if length < _START_HALF_MIN_LEN or length > _START_HALF_MAX_LEN:
        return False
    if abs(left - right) > _START_HALF_MAX_DIFF:
        return False
    return _slip_ratio(left, right) < _TURN_SLIP_TURN


def turn_summary(segments: list[dict[str, Any]]) -> dict[str, Any]:
    """Bilan des virages : une boucle fermée = ±4 quarts nets (0 si circuit en 8)."""
    rights = sum(1 for s in segments if s.get("turn") == "right")
    lefts = sum(1 for s in segments if s.get("turn") == "left")
    intersections = sum(1 for s in segments if s.get("turn") == "intersection")
    net = rights - lefts
    return {
        "rights": rights,
        "lefts": lefts,
        "intersections": intersections,
        "netQuarters": net,
        "closed": net in (-4, 0, 4),
    }


# ——— Classification par longueurs de pièces officielles ———
# Chaque trait est comparé aux longueurs (roue gauche, roue droite) des pièces officielles :
#   droit ≈ 55/55 ; virage = quart de cercle. Sur une voie donnée, un virage droite et un
#   virage gauche ont des longueurs complémentaires (somme ≈ π × rayon médian ≈ 86 cm) et le
#   même écart roue extérieure / intérieure. Seuls inconnus : la voie et cet écart → ajustés
#   sur tout le tour, puis chaque trait prend la pièce la plus proche. Plus de seuil de
#   glissement trait par trait (méthode héritée du tracé papier).
_STRAIGHT_LEN = 55.5
_CURVE_PAIR_SUM = 86.4
_LANE_OFFSET_RANGE = (-15.0, 15.0, 0.25)
_WHEEL_DIFF_RANGE = (3.0, 12.0, 0.5)
_LENGTH_UNCERTAIN_MARGIN = 2.0
# Traits perdus : virages déduits pour refermer la boucle (au plus N).
_MAX_INFERRED = 3


def _frange(lo: float, hi: float, step: float) -> list[float]:
    n = int(round((hi - lo) / step))
    return [lo + i * step for i in range(n + 1)]


def length_templates(offset: float, wheel_diff: float) -> dict[str, tuple[float, float]]:
    """(gauche, droite) attendus pour chaque pièce, sur une voie décalée de `offset`."""
    right_len = _CURVE_PAIR_SUM / 2.0 + offset
    left_len = _CURVE_PAIR_SUM / 2.0 - offset
    half = wheel_diff / 2.0
    return {
        "straight": (_STRAIGHT_LEN, _STRAIGHT_LEN),
        "right": (right_len + half, right_len - half),
        "left": (left_len - half, left_len + half),
    }


def _template_dist(sample: dict[str, Any], tpl: tuple[float, float]) -> float:
    return math.hypot(float(sample["left"]) - tpl[0], float(sample["right"]) - tpl[1])


def fit_length_templates(samples: list[dict[str, Any]]) -> dict[str, Any]:
    """Ajuste voie + écart de roues pour que les traits collent au mieux aux pièces officielles."""
    best: tuple[float, float, float] | None = None
    for off in _frange(*_LANE_OFFSET_RANGE):
        for wd in _frange(*_WHEEL_DIFF_RANGE):
            tpl = length_templates(off, wd)
            cost = sum(min(_template_dist(s, t) for t in tpl.values()) for s in samples)
            if best is None or cost < best[0] - 1e-9:
                best = (cost, off, wd)
    cost, off, wd = best if best else (0.0, 0.0, 7.0)
    tpl = length_templates(off, wd)
    return {
        "laneOffset": round(off, 2),
        "wheelDiff": round(wd, 2),
        "residual": round(cost / max(1, len(samples)), 2),
        "templates": {k: [round(v[0], 1), round(v[1], 1)] for k, v in tpl.items()},
    }


def classify_by_length(samples: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Classe un tour entier par longueurs : START (22/22 + moitié qui le précède) puis
    droit / virage droite / virage gauche = pièce officielle la plus proche."""
    n = len(samples)
    line = [is_start_line(s) for s in samples]
    half = [False] * n
    for i in range(n):
        if line[i] and n > 1:
            j = (i - 1) % n
            if not line[j] and is_start_half(samples[j]):
                half[j] = True
    body = [s for i, s in enumerate(samples) if not line[i] and not half[i]]
    fit = fit_length_templates(body)
    tpl = {k: tuple(v) for k, v in fit["templates"].items()}
    out: list[dict[str, Any]] = []
    for i, s in enumerate(samples):
        if line[i] or half[i]:
            out.append({"turn": "straight", "start": "line" if line[i] else "half", "uncertain": False})
            continue
        dists = sorted((_template_dist(s, t), k) for k, t in tpl.items())
        out.append(
            {
                "turn": dists[0][1],
                "uncertain": (dists[1][0] - dists[0][0]) < _LENGTH_UNCERTAIN_MARGIN,
                "dist": round(dists[0][0], 2),
            }
        )
    return out, fit


def _draw_length(seg: dict[str, Any]) -> float:
    return max(segment_length(seg.get("left", 0), seg.get("right", 0)), 1.0)


def closure_gap(segments: list[dict[str, Any]]) -> float:
    """Écart fin → début du tracé (droits = longueur mesurée, virages = arcs 90°)."""
    x = y = 0.0
    heading = -math.pi / 2
    chord = 2.0 * _CURVE_RADIUS * math.sin(math.pi / 4)
    for seg in segments:
        turn = seg.get("turn")
        if turn in ("left", "right"):
            d_head = math.pi / 2 if turn == "right" else -math.pi / 2
            x += math.cos(heading + d_head / 2) * chord
            y += math.sin(heading + d_head / 2) * chord
            heading += d_head
        else:
            length = _draw_length(seg)
            x += math.cos(heading) * length
            y += math.sin(heading) * length
    return math.hypot(x, y)


def infer_missing_curves(
    segments: list[dict[str, Any]], fit: dict[str, Any] | None = None
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Le host perd parfois un trait (souvent dans une suite de virages identiques) : le
    bilan n'atteint alors pas ±4 quarts. On ajoute le minimum de virages manquants à
    l'endroit qui referme le mieux le tracé ; ils sont marqués `inferred`."""
    summary = turn_summary(segments)
    net = int(summary["netQuarters"])
    meta: dict[str, Any] = {"inferred": 0, "positions": [], "netBefore": net}
    if summary["closed"] or len(segments) < _MIN_SEGMENTS:
        meta["gapCm"] = round(closure_gap(segments), 1)
        return segments, meta
    tpl = (fit or {}).get("templates") or {k: list(v) for k, v in length_templates(0.0, 7.0).items()}
    best: tuple[tuple[Any, ...], list[dict[str, Any]], list[int], str] | None = None
    n = len(segments)
    for target in (4, -4, 0):
        need = target - net
        if need == 0 or abs(need) > _MAX_INFERRED:
            continue
        turn = "right" if need > 0 else "left"
        filler = {
            "left": float(tpl[turn][0]),
            "right": float(tpl[turn][1]),
            "turn": turn,
            "maxSpeed": 700,
            "inferred": True,
            "turnUncertain": True,
        }
        for pos in itertools.combinations_with_replacement(range(1, n + 1), abs(need)):
            trial = list(segments)
            for p in sorted(pos, reverse=True):
                trial.insert(p, dict(filler))
            gap = closure_gap(trial)
            key = (gap > _LOOP_GAP_WARN_CM, abs(need), round(gap, 1))
            if best is None or key < best[0]:
                best = (key, trial, list(pos), turn)
    if best is None or best[0][0]:
        meta["failed"] = True
        meta["gapCm"] = round(closure_gap(segments), 1)
        return segments, meta
    _key, trial, positions, turn = best
    meta.update(
        {"inferred": len(positions), "positions": positions, "turn": turn, "gapCm": _key[2]}
    )
    return trial, meta


def _value_close(x: float, y: float, ratio: float = _MATCH_RATIO, abs_floor: float = _MATCH_ABS_FLOOR) -> bool:
    ax, ay = abs(float(x)), abs(float(y))
    if abs(ax - ay) <= abs_floor:
        return True
    lo = min(ax, ay)
    hi = max(ax, ay)
    if lo <= 1e-6:
        return hi <= abs_floor
    return (hi / lo) <= ratio


def samples_match(a: dict[str, Any], b: dict[str, Any], ratio: float = _MATCH_RATIO) -> bool:
    """True if left/right are within ~ratio (default 1.1) of each other."""
    return _value_close(a["left"], b["left"], ratio) and _value_close(a["right"], b["right"], ratio)


def sample_confidence(a: dict[str, Any], b: dict[str, Any], ratio: float = _MATCH_RATIO) -> float:
    """Confiance explicite 0..1 entre deux mesures L/R (1 = très proche)."""

    def side(x: float, y: float) -> float:
        ax, ay = abs(float(x)), abs(float(y))
        if abs(ax - ay) <= _MATCH_ABS_FLOOR:
            return 1.0
        lo, hi = min(ax, ay), max(ax, ay)
        if lo <= 1e-6:
            return 1.0 if hi <= _MATCH_ABS_FLOOR else 0.0
        r = hi / lo
        if r <= 1.0:
            return 1.0
        # 1.0 → confiance 1 ; ratio*1.5 → 0
        span = max(0.05, float(ratio) * 1.5 - 1.0)
        return max(0.0, min(1.0, 1.0 - (r - 1.0) / span))

    return round((side(a["left"], b["left"]) + side(a["right"], b["right"])) / 2.0, 3)


def _rotate_lap(lap: list[dict[str, Any]], start: int) -> list[dict[str, Any]]:
    """Rotation circulaire ; ré-indexe id = 0..n-1."""
    if not lap:
        return []
    n = len(lap)
    k = int(start) % n
    rotated = lap[k:] + lap[:k]
    return [{**s, "id": i} for i, s in enumerate(rotated)]


def _start_line_indices(lap: list[dict[str, Any]]) -> list[int]:
    return [i for i, s in enumerate(lap) if is_start_line(s)]


def _best_lap_shift(reference: list[dict[str, Any]], other: list[dict[str, Any]]) -> int:
    """Décalage circulaire de `other` qui maximise la confiance vs `reference`."""
    if not reference or not other:
        return 0
    n = min(len(reference), len(other))
    best_k, best_score = 0, -1.0
    for k in range(len(other)):
        rotated = other[k:] + other[:k]
        score = sum(sample_confidence(reference[i], rotated[i]) for i in range(n))
        if score > best_score:
            best_score, best_k = score, k
    return best_k


def align_laps_on_start_line(
    lap1: list[dict[str, Any]],
    lap2: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
    """Aligne les deux tours pour que le trait ligne de départ (22/22) soit à l'index 0.

    - Si les deux tours ont un 22/22 : rotation sur ce trait (méthode `start_line`).
    - Si un seul l'a : on ancre celui-là, puis meilleur décalage circulaire de l'autre.
    - Si aucun : meilleur décalage de tour2 vs tour1 (`best_shift`).
    Les longueurs sont ensuite égalisées (troncature au plus court) pour la fusion.
    """
    meta: dict[str, Any] = {
        "aligned": False,
        "method": None,
        "lap1Start": None,
        "lap2Start": None,
        "shift1": 0,
        "shift2": 0,
        "trimmed": None,
    }
    out1 = list(lap1)
    out2 = list(lap2)
    s1 = _start_line_indices(out1)
    s2 = _start_line_indices(out2)
    meta["lap1Start"] = s1[0] if s1 else None
    meta["lap2Start"] = s2[0] if s2 else None

    if s1:
        meta["shift1"] = s1[0]
        out1 = _rotate_lap(out1, s1[0])
    if s2:
        meta["shift2"] = s2[0]
        out2 = _rotate_lap(out2, s2[0])

    if s1 and s2:
        meta["aligned"] = True
        meta["method"] = "start_line"
    elif s1 and out2:
        # Tour2 sans ligne de départ lisible : caler sur le tour1 déjà ancré en 0.
        k = _best_lap_shift(out1, out2)
        meta["shift2"] = k
        out2 = _rotate_lap(out2, k)
        meta["aligned"] = True
        meta["method"] = "start_line+best_shift"
    elif s2 and out1:
        k = _best_lap_shift(out2, out1)
        meta["shift1"] = k
        out1 = _rotate_lap(out1, k)
        meta["aligned"] = True
        meta["method"] = "start_line+best_shift"
    elif out1 and out2:
        k = _best_lap_shift(out1, out2)
        meta["shift2"] = k
        out2 = _rotate_lap(out2, k)
        meta["aligned"] = True
        meta["method"] = "best_shift"

    n = min(len(out1), len(out2)) if out1 and out2 else len(out1)
    if out1 and out2 and (len(out1) != n or len(out2) != n):
        meta["trimmed"] = {"lap1": len(out1), "lap2": len(out2), "to": n}
        out1 = [{**s, "id": i} for i, s in enumerate(out1[:n])]
        out2 = [{**s, "id": i} for i, s in enumerate(out2[:n])]

    return out1, out2, meta


def _lap_sample_turn(sample: dict[str, Any]) -> dict[str, Any]:
    """Classification depuis L/R (ignore le turn stocké à l'acquisition — peut être obsolète)."""
    return classify_turn_detail(sample["left"], sample["right"])


def merge_lap_samples(
    lap1: list[dict[str, Any]],
    lap2: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Fusionne deux tours alignés sans noyer un virage dans une moyenne contradictoire.

    - Même classe → moyenne L/R.
    - Virage vs droit (ou G vs D) → on garde les mesures du virage le plus franc ; uncertain.
    - START 22/22 : signature préservée (pas de moyenne destructrice).
    """
    n = len(lap1)
    if n <= 0:
        return [], {
            "segmentCount": 0,
            "matchedCount": 0,
            "meanConfidence": 0.0,
            "matchRatio": _MATCH_RATIO,
            "matchRatioMeaning": _MATCH_RATIO_MEANING,
            "turnConflicts": 0,
        }
    merged: list[dict[str, Any]] = []
    matched_count = 0
    conf_sum = 0.0
    turn_conflicts = 0
    for i in range(n):
        a = lap1[i]
        b = lap2[i] if i < len(lap2) else None
        a_start = is_start_line(a)
        b_start = bool(b is not None and is_start_line(b))
        detail_a = _lap_sample_turn(a)
        detail_b = _lap_sample_turn(b) if b is not None else None
        conflict = False
        merge_mode = "lap1_only"

        if b is None:
            conf = 0.0
            matched = False
            left = float(a["left"])
            right = float(a["right"])
            detail = detail_a
        elif a_start and b_start:
            conf = sample_confidence(a, b)
            matched = samples_match(a, b)
            left = (float(a["left"]) + float(b["left"])) / 2.0
            right = (float(a["right"]) + float(b["right"])) / 2.0
            detail = classify_turn_detail(left, right)
            merge_mode = "average"
            conf_sum += conf
            if matched:
                matched_count += 1
        elif a_start or b_start:
            src = a if a_start else b
            assert src is not None
            left = float(src["left"])
            right = float(src["right"])
            conf = sample_confidence(a, b) if b is not None else 0.0
            matched = False
            detail = classify_turn_detail(left, right)
            merge_mode = "start_signature"
            conf_sum += conf
        else:
            conf = sample_confidence(a, b)
            matched = samples_match(a, b)
            conf_sum += conf
            assert detail_b is not None
            turn_a = str(detail_a["turn"])
            turn_b = str(detail_b["turn"])
            if turn_a == turn_b:
                left = (float(a["left"]) + float(b["left"])) / 2.0
                right = (float(a["right"]) + float(b["right"])) / 2.0
                detail = classify_turn_detail(left, right)
                # Préserver la classe commune (évite qu'une moyenne borderline redevienne droit).
                if turn_a in _TURN_TYPES:
                    detail = {**detail, "turn": turn_a, "uncertain": bool(detail_a["uncertain"] or detail_b["uncertain"])}
                merge_mode = "average"
                if matched:
                    matched_count += 1
            else:
                # Contradiction : ne pas moyenner aveuglément.
                conflict = True
                turn_conflicts += 1
                matched = False
                abs_a = float(detail_a["absDiff"])
                abs_b = float(detail_b["absDiff"])
                prefer_a = False
                if turn_a in _TURN_TYPES and turn_b not in _TURN_TYPES:
                    prefer_a = True
                elif turn_b in _TURN_TYPES and turn_a not in _TURN_TYPES:
                    prefer_a = False
                else:
                    prefer_a = abs_a >= abs_b
                src = a if prefer_a else b
                src_detail = detail_a if prefer_a else detail_b
                left = float(src["left"])
                right = float(src["right"])
                detail = {**src_detail, "uncertain": True}
                merge_mode = "prefer_lap1" if prefer_a else "prefer_lap2"

        start = is_start_line({"left": left, "right": right}) or a_start or b_start
        turn = "straight" if start else str(detail["turn"])
        # trackId : préférer lap1, sinon lap2 (renfort classification, pas obligatoire).
        track_id = a.get("trackId") if a.get("trackId") is not None else (b.get("trackId") if b else None)
        track_loc = a.get("trackLocation") if a.get("trackLocation") is not None else (
            b.get("trackLocation") if b else None
        )
        seg = {
            "id": i,
            "left": round(left, 3),
            "right": round(right, 3),
            "turn": turn,
            "length": round(segment_length(left, right), 3),
            "maxSpeed": int(a.get("maxSpeed", 700)),
            "startLine": start,
            "turnUncertain": False if start else bool(detail.get("uncertain") or conflict),
            "turnConflict": conflict,
            "mergeMode": merge_mode,
            "lap1": {
                "left": a["left"],
                "right": a["right"],
                "turn": detail_a["turn"],
                "trackId": a.get("trackId"),
            },
            "lap2": (
                {
                    "left": b["left"],
                    "right": b["right"],
                    "turn": detail_b["turn"] if detail_b else None,
                    "trackId": b.get("trackId"),
                }
                if b is not None and detail_b is not None
                else None
            ),
            "matched": matched,
            "confidence": conf,
        }
        if track_id is not None:
            seg["trackId"] = track_id
        if track_loc is not None:
            seg["trackLocation"] = track_loc
        seg = apply_track_id_hints(seg)
        merged.append(seg)
    mean_conf = round(conf_sum / n, 3) if n else 0.0
    meta = {
        "segmentCount": n,
        "lap2Count": len(lap2),
        "matchedCount": matched_count,
        "meanConfidence": mean_conf,
        "matchRatio": _MATCH_RATIO,
        "matchRatioMeaning": _MATCH_RATIO_MEANING,
        "turnConflicts": turn_conflicts,
        "concordanceOk": turn_conflicts == 0 and matched_count == n and n > 0,
    }
    return merged, meta


def _is_straight_seg(seg: dict[str, Any]) -> bool:
    """Droits + intersections (géométrie / profil de course identiques)."""
    return _turn_dir(seg) in _STRAIGHT_LIKE


def _turn_dir(seg: dict[str, Any]) -> str:
    t = str(seg.get("turn") or classify_turn(seg.get("left", 0), seg.get("right", 0)))
    return t if t in _MANUAL_TURN_TYPES else classify_turn(seg.get("left", 0), seg.get("right", 0))


def _clamp_speed(v: float) -> int:
    return int(max(0, min(1000, round(float(v)))))


def build_race_profile(
    segments: list[dict[str, Any]],
    *,
    straight_max: int,
    turn_speed: int,
    preturn_speed: int,
    lookahead: int = _DEFAULT_LOOKAHEAD,
) -> list[dict[str, Any]]:
    """Profil de vitesse complet, calculé UNE fois avant le départ.

    - Droits : `straight_max`.
    - Droit(s) juste avant un virage (jusqu'à `lookahead` bouts) : `preturn_speed`.
    - Virages : `turn_speed` (fixe, pas d'accélération dans un virage).
    La piste est une boucle : le dernier bout précède le premier.
    """
    n = len(segments)
    if n <= 0:
        return []
    straight = [_is_straight_seg(s) for s in segments]
    top = _clamp_speed(straight_max)
    tv = _clamp_speed(turn_speed)
    pre = _clamp_speed(preturn_speed)
    speeds: list[int] = [top] * n
    kinds: list[str] = ["straight"] * n
    run_ids: list[int | None] = [None] * n

    if not any(not s for s in straight):
        return [
            {"index": i, "kind": "straight", "speed": top, "runId": None}
            for i in range(n)
        ]

    dirs = [None if straight[i] else _turn_dir(segments[i]) for i in range(n)]
    # Départ des runs : un bout de virage dont le précédent n'est pas du même virage
    start = None
    for i in range(n):
        prev = (i - 1) % n
        if dirs[i] is not None and dirs[i] != dirs[prev]:
            start = i
            break
    if start is None:
        # Tout est un seul virage dans la même direction
        start = 0

    runs: list[list[int]] = []
    i = 0
    while i < n:
        idx = (start + i) % n
        if dirs[idx] is None:
            i += 1
            continue
        run = [idx]
        j = i + 1
        while j < n and dirs[(start + j) % n] == dirs[idx]:
            run.append((start + j) % n)
            j += 1
        runs.append(run)
        i = j

    for rid, run in enumerate(runs):
        for k in run:
            speeds[k] = tv
            kinds[k] = "turn"
            run_ids[k] = rid

    look = max(0, min(3, int(lookahead)))
    if look > 0:
        for rid, run in enumerate(runs):
            first = run[0]
            for step in range(1, look + 1):
                k = (first - step) % n
                if dirs[k] is not None:
                    break  # autre virage juste avant : rien à freiner de plus
                speeds[k] = min(speeds[k], pre)
                kinds[k] = "preturn"
                run_ids[k] = rid

    return [
        {"index": i, "kind": kinds[i], "speed": int(speeds[i]), "runId": run_ids[i]}
        for i in range(n)
    ]


def race_speed_plan(
    segments: list[dict[str, Any]],
    index: int,
    profile: list[dict[str, Any]],
) -> dict[str, Any]:
    """Plan de vitesse d'un bout = simple lecture du profil précalculé (vitesse fixée à l'entrée)."""
    if not segments or len(profile) != len(segments):
        return {"segmentIndex": 0, "entrySpeed": 0, "kind": None, "isStraight": False, "length": 0.0}
    idx = int(index) % len(segments)
    seg = segments[idx]
    info = profile[idx]
    return {
        "segmentIndex": idx,
        "entrySpeed": int(info["speed"]),
        "kind": info["kind"],
        "isStraight": info["kind"] != "turn",
        "length": round(segment_length(float(seg.get("left", 0)), float(seg.get("right", 0))), 2),
    }


def _close_loop_path(path: list[dict[str, float]]) -> list[dict[str, float]]:
    """Redistribute end→start gap so the drawn parcours closes cleanly."""
    if len(path) < 2:
        return path
    sx, sy = path[0]["x"], path[0]["y"]
    ex, ey = path[-1]["x"], path[-1]["y"]
    dx, dy = sx - ex, sy - ey
    if abs(dx) < 1e-6 and abs(dy) < 1e-6:
        return path
    n = len(path) - 1
    closed: list[dict[str, float]] = []
    for i, p in enumerate(path):
        t = 0.0 if n <= 0 else i / n
        closed.append({"x": p["x"] + dx * t, "y": p["y"] + dy * t})
    return closed


def _straight_draw_length(seg: dict[str, Any], *, canonical: bool) -> float:
    """Longueur de tracé d'un droit / intersection (mesurée ou canonique)."""
    if not canonical:
        return max(segment_length(seg.get("left", 0), seg.get("right", 0)), 1.0)
    if seg.get("startLine") or is_start_line(seg):
        return _CANON_START_LINE_CM
    if seg.get("piece") == "start" or is_start_half(seg):
        return _CANON_START_HALF_CM
    return _CANON_STRAIGHT_CM


def _trace_path(
    segments: list[dict[str, Any]], *, canonical: bool = False
) -> tuple[list[dict[str, float]], list[tuple[int, int]], float]:
    """Trace le parcours ouvert ; retourne path, ranges par segment, heading final."""
    x, y, heading = 0.0, 0.0, -math.pi / 2
    path: list[dict[str, float]] = [{"x": x, "y": y}]
    ranges: list[tuple[int, int]] = []
    for seg in segments:
        turn = seg.get("turn") or classify_turn(seg["left"], seg["right"])
        start_idx = len(path) - 1
        if turn in _STRAIGHT_LIKE:
            length = _straight_draw_length(seg, canonical=canonical)
            steps = max(4, int(length / 4))
            for _ in range(steps):
                x += math.cos(heading) * length / steps
                y += math.sin(heading) * length / steps
                path.append({"x": x, "y": y})
        else:
            d_head = math.pi / 2 if turn == "right" else -math.pi / 2
            steps = 12
            step_len = _CURVE_RADIUS * (math.pi / 2) / steps
            for s in range(1, steps + 1):
                h = heading + d_head * (s - 0.5) / steps
                x += math.cos(h) * step_len
                y += math.sin(h) * step_len
                path.append({"x": x, "y": y})
            heading += d_head
        ranges.append((start_idx, len(path) - 1))
    return path, ranges, heading


def _segments_from_path(
    segments: list[dict[str, Any]],
    path: list[dict[str, float]],
    ranges: list[tuple[int, int]],
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for i, (seg, (a, b)) in enumerate(zip(segments, ranges)):
        left, right = float(seg["left"]), float(seg["right"])
        seg_path = [{"x": round(path[j]["x"], 2), "y": round(path[j]["y"], 2)} for j in range(a, b + 1)]
        turn = seg.get("turn") or classify_turn(left, right)
        out.append(
            {
                **seg,
                "id": i,
                "left": left,
                "right": right,
                "length": round(segment_length(left, right), 2),
                "turn": turn,
                "maxSpeed": int(seg.get("maxSpeed", 700)),
                "startLine": bool(seg.get("startLine")) or is_start_line(seg),
                "x0": seg_path[0]["x"],
                "y0": seg_path[0]["y"],
                "x1": seg_path[-1]["x"],
                "y1": seg_path[-1]["y"],
                "path": seg_path,
            }
        )
    return out


def _round_path(path: list[dict[str, float]], *, close: bool = False) -> list[dict[str, float]]:
    out = [{"x": round(p["x"], 2), "y": round(p["y"], 2)} for p in path]
    if close and out:
        out.append(dict(out[0]))
    return out


def build_geometry(
    segments: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, float]], dict[str, Any], list[dict[str, Any]], list[dict[str, float]], list[dict[str, float]]]:
    """Dessin idéalisé : droit/intersection = longueur, virage = arc 90°.

    Affichage par défaut = parcours *ouvert* (l'écart fin→début reste visible).
    Retourne (segments ouverts, path ouvert, open_meta, open_geom, path canonique ouvert,
    path fermé cosmétique).
    """
    open_path, ranges, heading = _trace_path(segments, canonical=False)
    sx, sy = open_path[0]["x"], open_path[0]["y"]
    ex, ey = open_path[-1]["x"], open_path[-1]["y"]
    gap = math.hypot(sx - ex, sy - ey)
    heading_err_deg = abs((_angle_wrap(heading - (-math.pi / 2))) * 180.0 / math.pi)
    if heading_err_deg > 180.0:
        heading_err_deg = 360.0 - heading_err_deg
    open_meta = {
        "gapCm": round(gap, 2),
        "headingErrorDeg": round(heading_err_deg, 1),
        "endXY": {"x": round(ex, 2), "y": round(ey, 2)},
        "startXY": {"x": round(sx, 2), "y": round(sy, 2)},
    }

    display = _segments_from_path(segments, open_path, ranges)
    open_segments = display  # même géométrie pour détection d'intersection
    closed_path = _close_loop_path([dict(p) for p in open_path])
    closed_segs = _segments_from_path(segments, closed_path, ranges)

    # Canonique ouvert (mêmes virages, longueurs officielles) — aussi sans close forcé.
    canon_path, canon_ranges, _ = _trace_path(segments, canonical=True)
    for i, ((_a, _b), (ca, cb)) in enumerate(zip(ranges, canon_ranges)):
        cpath = [{"x": round(canon_path[j]["x"], 2), "y": round(canon_path[j]["y"], 2)} for j in range(ca, cb + 1)]
        display[i]["pathCanonical"] = cpath
        display[i]["pathClosed"] = closed_segs[i]["path"]
        display[i]["x0Open"] = display[i]["x0"]
        display[i]["y0Open"] = display[i]["y0"]
        display[i]["x1Open"] = display[i]["x1"]
        display[i]["y1Open"] = display[i]["y1"]

    path_open = _round_path(open_path, close=False)
    path_closed = _round_path(closed_path, close=True)
    path_canonical = _round_path(canon_path, close=False)
    open_meta["pathOpen"] = path_open
    return display, path_open, open_meta, open_segments, path_canonical, path_closed


def _angle_wrap(a: float) -> float:
    while a > math.pi:
        a -= 2 * math.pi
    while a < -math.pi:
        a += 2 * math.pi
    return a


def _map_bounds(path: list[dict[str, float]]) -> dict[str, float]:
    xs = [p["x"] for p in path] if path else [0.0]
    ys = [p["y"] for p in path] if path else [0.0]
    return {"minX": min(xs), "maxX": max(xs), "minY": min(ys), "maxY": max(ys)}


def annotate_start_piece(segments: list[dict[str, Any]]) -> dict[str, Any]:
    """Marque la paire (~33 cm + 22/22) comme une seule pièce START physique (2 événements)."""
    n = len(segments)
    meta: dict[str, Any] = {"found": False, "lineIndex": None, "halfIndex": None, "group": None}
    if n < 2:
        return meta
    for i, seg in enumerate(segments):
        if not (seg.get("startLine") or is_start_line(seg)):
            continue
        prev_i = (i - 1) % n
        prev = segments[prev_i]
        if not (is_start_half(prev) or (prev.get("piece") == "start" and not prev.get("startLine"))):
            # Accepter aussi un bout quasi-droit dans la fenêtre de longueur START.
            length = segment_length(prev.get("left", 0), prev.get("right", 0))
            if not (_START_HALF_MIN_LEN <= length <= _START_HALF_MAX_LEN and _is_straight_seg(prev)):
                continue
        group = f"start-{i}"
        seg["piece"] = "start"
        seg["startLine"] = True
        seg["startPieceGroup"] = group
        seg["turn"] = "straight"
        prev["piece"] = "start"
        prev["startLine"] = False
        prev["startPieceGroup"] = group
        if not prev.get("turnLocked"):
            prev["turn"] = "straight"
        meta.update({"found": True, "lineIndex": i, "halfIndex": prev_i, "group": group})
        break
    return meta


def _seg_mid(seg: dict[str, Any]) -> tuple[float, float]:
    return ((float(seg["x0"]) + float(seg["x1"])) / 2.0, (float(seg["y0"]) + float(seg["y1"])) / 2.0)


def _seg_dir(seg: dict[str, Any]) -> tuple[float, float]:
    dx = float(seg["x1"]) - float(seg["x0"])
    dy = float(seg["y1"]) - float(seg["y0"])
    norm = math.hypot(dx, dy) or 1.0
    return dx / norm, dy / norm


def _segments_intersect(
    a: dict[str, Any], b: dict[str, Any]
) -> tuple[bool, tuple[float, float] | None]:
    """Intersection propre des segments [a0,a1] et [b0,b1] (pas seulement un sommet partagé)."""
    ax, ay, bx, by = float(a["x0"]), float(a["y0"]), float(a["x1"]), float(a["y1"])
    cx, cy, dx, dy = float(b["x0"]), float(b["y0"]), float(b["x1"]), float(b["y1"])

    def cross(ox: float, oy: float, px: float, py: float, qx: float, qy: float) -> float:
        return (px - ox) * (qy - oy) - (py - oy) * (qx - ox)

    d1 = cross(cx, cy, dx, dy, ax, ay)
    d2 = cross(cx, cy, dx, dy, bx, by)
    d3 = cross(ax, ay, bx, by, cx, cy)
    d4 = cross(ax, ay, bx, by, dx, dy)
    if ((d1 > 0 and d2 > 0) or (d1 < 0 and d2 < 0) or (d3 > 0 and d4 > 0) or (d3 < 0 and d4 < 0)):
        return False, None
    if abs(d1) < 1e-9 and abs(d2) < 1e-9:
        return False, None  # colinéaires : pas une croix nette
    # Point d'intersection approximatif
    denom = (ax - bx) * (cy - dy) - (ay - by) * (cx - dx)
    if abs(denom) < 1e-9:
        return False, None
    t = ((ax - cx) * (cy - dy) - (ay - cy) * (cx - dx)) / denom
    return True, (ax + t * (bx - ax), ay + t * (by - ay))


def detect_intersections(
    segments: list[dict[str, Any]],
    *,
    geom: list[dict[str, Any]] | None = None,
    open_meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Propose INTERSECTION sur deux passages distincts (index inchangés).

    La géométrie utilisée est `geom` si fournie (parcours ouvert), sinon `segments`.
    Conditions : croisement réel, orientation ≈ 90°, centres ≤ tolérance configurable.
    """
    n = len(segments)
    g = geom if geom is not None else segments
    if len(g) != n:
        g = segments
    gap = float((open_meta or {}).get("gapCm") or 0.0)
    if gap > _INTERSECTION_MAX_OPEN_GAP_CM:
        return {
            "count": 0,
            "pairs": [],
            "segmentIds": [],
            "skippedReason": "openGap",
            "openGapCm": round(gap, 2),
        }
    pairs: list[dict[str, Any]] = []
    marked: set[int] = set()
    for i in range(n):
        a = segments[i]
        ga = g[i]
        if not _is_straight_seg(a) or a.get("turnLocked"):
            continue
        if a.get("piece") == "start":
            continue
        for j in range(i + 1, n):
            # Voisins dans la séquence : pas une croix de passages distincts.
            if j == i + 1 or (i == 0 and j == n - 1):
                continue
            b = segments[j]
            gb = g[j]
            if not _is_straight_seg(b) or b.get("turnLocked"):
                continue
            if b.get("piece") == "start":
                continue
            hit, _pt = _segments_intersect(ga, gb)
            if not hit:
                continue
            dax, day = _seg_dir(ga)
            dbx, dby = _seg_dir(gb)
            # |cos θ| faible ⇒ directions proches de 90°.
            if abs(dax * dbx + day * dby) > _INTERSECTION_MAX_ABS_DOT:
                continue
            max_, may = _seg_mid(ga)
            mbx, mby = _seg_mid(gb)
            center_dist = math.hypot(max_ - mbx, may - mby)
            if center_dist > _INTERSECTION_CENTER_TOL_CM:
                continue
            # Deux passages restent distincts dans la séquence.
            a["turn"] = "intersection"
            b["turn"] = "intersection"
            a["intersectionWith"] = j
            b["intersectionWith"] = i
            marked.add(i)
            marked.add(j)
            pairs.append({"a": i, "b": j, "centerDistCm": round(center_dist, 2)})
    return {"count": len(pairs), "pairs": pairs, "segmentIds": sorted(marked)}


def length_flag(seg: dict[str, Any]) -> str | None:
    """'short' / 'long' si longueur anormale ; None pour START et longueurs plausibles.

    La ligne 22/22 (~22 cm) n'est pas « short » (seuil 18). Un parasite plus court l'est.
    """
    length = segment_length(seg.get("left", 0), seg.get("right", 0))
    # Pièce START annotée (deux événements) : ne pas alerter.
    if seg.get("piece") == "start":
        return None
    # Moitié START ~33 cm (même avant annotation complète).
    if is_start_half(seg):
        return None
    if length < _LEN_SHORT_CM:
        return "short"
    if length > _LEN_LONG_CM:
        return "long"
    return None


def annotate_length_flags(segments: list[dict[str, Any]]) -> dict[str, Any]:
    """Marque lengthFlag sur chaque segment (pas d'ajout/suppression de pièces)."""
    short_ids: list[int] = []
    long_ids: list[int] = []
    for s in segments:
        flag = length_flag(s)
        if flag:
            s["lengthFlag"] = flag
            (short_ids if flag == "short" else long_ids).append(int(s["id"]))
        else:
            s.pop("lengthFlag", None)
    return {"short": short_ids, "long": long_ids}


def validate_circuit(segments: list[dict[str, Any]], open_meta: dict[str, Any] | None = None) -> dict[str, Any]:
    """Avertissements de fermeture / incertitude / longueurs — n'invente aucune pièce.

    Distingue `geometricOk` (boucle) de la concordance entre tours (`concordanceWarnings`).
    """
    warnings: list[str] = []
    concordance_warnings: list[str] = []
    geometry_warnings: list[str] = []
    inferred = [int(s["id"]) for s in segments if s.get("inferred") and not s.get("turnLocked")]
    uncertain = [
        int(s["id"]) for s in segments
        if s.get("turnUncertain") and not s.get("turnLocked") and not s.get("inferred")
    ]
    if uncertain:
        warnings.append(f"Segments incertains (classification) : {uncertain}")
    if inferred:
        warnings.append(f"Virage(s) déduit(s) pour refermer la boucle (trait perdu) : {inferred}")
    mismatched = [int(s["id"]) for s in segments if s.get("matched") is False]
    conflicts = [int(s["id"]) for s in segments if s.get("turnConflict")]
    if mismatched:
        msg = f"Segments non appariés entre les 2 tours : {mismatched}"
        warnings.append(msg)
        concordance_warnings.append(msg)
    if conflicts:
        msg = f"Classifications contradictoires tour1/tour2 : {conflicts}"
        warnings.append(msg)
        concordance_warnings.append(msg)
    short_ids = [int(s["id"]) for s in segments if s.get("lengthFlag") == "short"]
    long_ids = [int(s["id"]) for s in segments if s.get("lengthFlag") == "long"]
    if short_ids:
        warnings.append(f"Longueurs anormalement courtes (< {_LEN_SHORT_CM:.0f} cm) : {short_ids}")
    if long_ids:
        warnings.append(
            f"Longueurs anormalement longues (> {_LEN_LONG_CM:.0f} cm, possible trait manqué) : {long_ids}"
        )
    start_lines = [int(s["id"]) for s in segments if s.get("startLine")]
    start_pieces = [int(s["id"]) for s in segments if s.get("piece") == "start"]
    if not start_lines:
        msg = "Aucune ligne de départ (22/22) détectée"
        warnings.append(msg)
        geometry_warnings.append(msg)
    elif len(start_lines) > 1:
        msg = f"Plusieurs lignes de départ candidates : {start_lines}"
        warnings.append(msg)
        geometry_warnings.append(msg)
    if start_lines and len(start_pieces) < 2:
        msg = "Pièce START incomplète : trait ~33 cm manquant ou non apparié au 22/22"
        warnings.append(msg)
        geometry_warnings.append(msg)
    summary = turn_summary(segments)
    if not summary.get("closed"):
        msg = (
            f"Boucle virages non standard : {summary.get('rights')} D / {summary.get('lefts')} G "
            f"(net {summary.get('netQuarters')} quarts, attendu ±4 ou 0)"
        )
        warnings.append(msg)
        geometry_warnings.append(msg)
    gap = float((open_meta or {}).get("gapCm") or 0.0)
    heading_err = float((open_meta or {}).get("headingErrorDeg") or 0.0)
    if gap > _LOOP_GAP_WARN_CM:
        msg = (
            f"Fermeture (avant déformation) : écart fin→début {gap:.1f} cm (seuil {_LOOP_GAP_WARN_CM})"
        )
        warnings.append(msg)
        geometry_warnings.append(msg)
    if heading_err > _LOOP_HEADING_WARN_DEG:
        msg = (
            f"Fermeture (avant déformation) : écart d'orientation {heading_err:.1f}° "
            f"(seuil {_LOOP_HEADING_WARN_DEG})"
        )
        warnings.append(msg)
        geometry_warnings.append(msg)
    geometric_ok = (
        bool(summary.get("closed"))
        and gap <= _LOOP_GAP_WARN_CM
        and heading_err <= _LOOP_HEADING_WARN_DEG
        and bool(start_lines)
    )
    return {
        "ok": len(warnings) == 0,
        "geometricOk": geometric_ok,
        "warnings": warnings,
        "geometryWarnings": geometry_warnings,
        "concordanceWarnings": concordance_warnings,
        "uncertainSegmentIds": uncertain,
        "inferredSegmentIds": inferred,
        "mismatchedSegmentIds": mismatched,
        "conflictSegmentIds": conflicts,
        "shortSegmentIds": short_ids,
        "longSegmentIds": long_ids,
        "gapCm": gap,
        "headingErrorDeg": heading_err,
        "turnSummary": summary,
        "startLineIndexes": start_lines,
        "startPieceIndexes": start_pieces,
    }


# Mesures et annotations conservées quand on redessine une map existante.
_SEGMENT_KEEP_KEYS = (
    "left", "right", "maxSpeed", "turn", "turnLocked", "lap1", "lap2", "matched", "confidence",
    "startLine", "piece", "startPieceGroup", "turnUncertain",
    "trackId", "trackLocation", "pieceKind", "turnConflict", "mergeMode", "inferred",
    "obstacle",
)


def _raw_from_segments(segments: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Segments d'une map → mesures à redessiner. Le type n'est gardé que s'il a été
    corrigé à la main (sinon reclassé). Les marqueurs START / incertitude sont recalculés."""
    out = []
    for s in segments:
        raw = {k: s[k] for k in _SEGMENT_KEEP_KEYS if k in s}
        raw.setdefault("maxSpeed", 700)
        if not raw.get("turnLocked"):
            raw.pop("turn", None)
            # Reclasser pour bénéficier des nouveaux seuils.
            detail = classify_turn_detail(raw["left"], raw["right"])
            if raw.get("startLine") or is_start_line(raw):
                raw["turn"] = "straight"
                raw["startLine"] = True
                raw["turnUncertain"] = False
            else:
                raw["turn"] = detail["turn"]
                raw["turnUncertain"] = bool(detail["uncertain"])
                raw.pop("startLine", None)
            raw.pop("piece", None)
            raw.pop("startPieceGroup", None)
            raw.pop("intersectionWith", None)
        out.append(raw)
    return out


def _enrich_map_segments(
    segments: list[dict[str, Any]],
    open_meta: dict[str, Any] | None = None,
    *,
    open_geom: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """START pairing + intersections (géométrie ouverte) + longueurs + validation."""
    start_meta = annotate_start_piece(segments)
    if open_geom is not None and len(open_geom) == len(segments):
        for disp, og in zip(segments, open_geom):
            for key in ("piece", "startLine", "startPieceGroup", "turn", "turnLocked"):
                if key in disp:
                    og[key] = disp[key]
    inter_meta = detect_intersections(segments, geom=open_geom, open_meta=open_meta)
    length_meta = annotate_length_flags(segments)
    validation = validate_circuit(segments, open_meta)
    return {
        "startPiece": start_meta,
        "intersections": inter_meta,
        "lengthFlags": length_meta,
        "validation": validation,
    }


def _lap_to_raw(lap: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Tour brut → segments prêts pour `_map_from_raw` (pas de fusion)."""
    out: list[dict[str, Any]] = []
    for s in lap:
        left, right = float(s["left"]), float(s["right"])
        detail = classify_turn_detail(left, right)
        start = bool(s.get("startLine")) or is_start_line(s)
        raw = {
            "left": left,
            "right": right,
            "maxSpeed": int(s.get("maxSpeed", 700)),
            "turn": "straight" if start else str(detail["turn"]),
            "startLine": start,
            "turnUncertain": False if start else bool(detail["uncertain"]),
        }
        if s.get("trackId") is not None:
            raw["trackId"] = s.get("trackId")
        if s.get("trackLocation") is not None:
            raw["trackLocation"] = s.get("trackLocation")
        out.append(apply_track_id_hints(raw))
    return out


def _candidate_geometry_score(amap: dict[str, Any]) -> tuple[Any, ...]:
    """Clé de tri : géométrie valide d'abord, puis plus petit gap / orientation."""
    val = amap.get("validation") or {}
    ol = amap.get("openLoop") or {}
    ts = amap.get("turnSummary") or {}
    gap = float(ol.get("gapCm") if ol.get("gapCm") is not None else val.get("gapCm") or 1e9)
    heading = float(
        ol.get("headingErrorDeg")
        if ol.get("headingErrorDeg") is not None
        else val.get("headingErrorDeg")
        or 1e9
    )
    geometric_ok = bool(val.get("geometricOk"))
    if geometric_ok is False and val.get("geometricOk") is None:
        geometric_ok = bool(ts.get("closed")) and gap <= _LOOP_GAP_WARN_CM and heading <= _LOOP_HEADING_WARN_DEG
    inferred = int((amap.get("inferredPieces") or {}).get("inferred") or 0)
    # 0 = préféré (valide), 1 = invalide ; à validité égale, moins de pièces déduites.
    return (0 if geometric_ok else 1, inferred, gap, heading, -int(amap.get("segmentCount") or 0))


def _candidate_brief(amap: dict[str, Any] | None, source: str) -> dict[str, Any]:
    if not amap:
        return {"source": source, "available": False}
    val = amap.get("validation") or {}
    ol = amap.get("openLoop") or {}
    return {
        "source": source,
        "available": True,
        "segmentCount": amap.get("segmentCount"),
        "turnSummary": amap.get("turnSummary"),
        "gapCm": ol.get("gapCm", val.get("gapCm")),
        "headingErrorDeg": ol.get("headingErrorDeg", val.get("headingErrorDeg")),
        "geometricOk": bool(val.get("geometricOk")),
        "intersections": (amap.get("intersections") or {}).get("count", 0),
        "validationOk": bool(val.get("ok")),
    }


def select_best_candidate_map(
    candidates: dict[str, dict[str, Any] | None],
    *,
    prefer_order: tuple[str, ...] = ("fusion", "lap1", "lap2"),
) -> tuple[str, dict[str, Any]]:
    """Choisit la carte géométriquement la plus saine ; à score égal, préfère fusion puis lap1."""
    available = [(name, amap) for name, amap in candidates.items() if amap]
    if not available:
        raise RuntimeError("Aucune carte candidate")
    scored = sorted(
        available,
        key=lambda item: (_candidate_geometry_score(item[1]), prefer_order.index(item[0]) if item[0] in prefer_order else 99),
    )
    return scored[0][0], scored[0][1]


def _attach_concordance(
    target: dict[str, Any],
    merged: list[dict[str, Any]],
) -> None:
    """Recopie lap1/lap2/matched sur la carte retenue (sans écraser L/R ni turn)."""
    segs = target.get("segments") or []
    if len(segs) != len(merged):
        return
    for seg, src in zip(segs, merged):
        for key in ("lap1", "lap2", "matched", "confidence", "turnConflict", "mergeMode"):
            if key in src:
                seg[key] = src.get(key)


class TrackController:
    def __init__(self, emit: Listener) -> None:
        self._emit = emit
        # ——— mapping adaptatif (multi-tours) ———
        self.mapping = False
        self.mapping_vehicle: str | None = None
        self._skip_first = False
        self._lap1: list[dict[str, Any]] = []  # compat anciennes maps / UI
        self._lap2: list[dict[str, Any]] = []
        self._laps: list[list[dict[str, Any]]] = []  # tours complétés
        self._current_lap: list[dict[str, Any]] = []
        self._laps_done = 0
        self._lap_len = 0
        self._last_comparisons: dict[str, Any] | None = None
        self._mapping_started_at = 0.0
        self._max_map_laps = _MAX_MAP_LAPS
        self._max_map_sec = _MAX_MAP_SEC
        self._best_map: dict[str, Any] | None = None
        self._map_stable_streak = 0
        self._tid_history: list[int] = []
        self._loc_uncertain = False
        # ——— test de latence ———
        self.latency_active = False
        self.latency_vehicle: str | None = None
        self.latency_started_at = 0.0
        self.latency_result: dict[str, Any] | None = None
        # ——— course ———
        self.race_active = False
        self.race_vehicle: str | None = None
        self.start_segment = 0
        self.current_segment = 0
        self.part_count: int | None = None
        # Vitesses absolues 0–1000 choisies par l'utilisateur
        self.straight_max_speed: int = _STRAIGHT_MAX_SPEED
        self.turn_speed: int = _DEFAULT_TURN_SPEED
        self.preturn_speed: int = _DEFAULT_TURN_SPEED  # droit juste avant virage
        self.lookahead_segments: int = _DEFAULT_LOOKAHEAD  # 0=off, 1–3 bouts d'avance
        self._profile_cache: tuple[Any, list[dict[str, Any]]] | None = None

        self.map: dict[str, Any] | None = self._load_map()
        self.course_name: str | None = (self.map or {}).get("name")
        if self.map and self.map.get("partCount"):
            try:
                self.part_count = int(self.map["partCount"])
            except (TypeError, ValueError):
                pass
        self._restore_last_course()

    # ——— persistance ———

    def _restore_last_course(self) -> None:
        """Au démarrage, reprendre la dernière map nommée si disponible."""
        try:
            if not _LAST_COURSE_PATH.exists():
                return
            name = _LAST_COURSE_PATH.read_text(encoding="utf-8").strip()
            if name and (_COURSES_DIR / f"{_safe_course_name(name)}.json").exists():
                self.load_course(name)
        except Exception:
            pass

    def _load_map(self) -> dict[str, Any] | None:
        try:
            if _MAP_PATH.exists():
                return json.loads(_MAP_PATH.read_text(encoding="utf-8"))
        except Exception:
            pass
        return None

    def _save_map(self) -> None:
        if not self.map:
            return
        _MAP_PATH.parent.mkdir(parents=True, exist_ok=True)
        if self.course_name:
            self.map["name"] = self.course_name
        _MAP_PATH.write_text(json.dumps(self.map, indent=2), encoding="utf-8")

    def _remember_last_course(self, name: str) -> None:
        _LAST_COURSE_PATH.parent.mkdir(parents=True, exist_ok=True)
        _LAST_COURSE_PATH.write_text(name, encoding="utf-8")

    def list_courses(self) -> list[dict[str, Any]]:
        _COURSES_DIR.mkdir(parents=True, exist_ok=True)
        out: list[dict[str, Any]] = []
        for path in sorted(_COURSES_DIR.glob("*.json")):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except Exception:
                continue
            out.append(
                {
                    "name": data.get("name") or path.stem,
                    "segmentCount": data.get("segmentCount") or len(data.get("segments") or []),
                    "createdAt": data.get("createdAt"),
                    "savedAt": data.get("savedAt"),
                    "file": path.name,
                }
            )
        return out

    def save_course(self, name: str) -> dict[str, Any]:
        if not self.map or not self.map.get("segments"):
            raise RuntimeError("Aucune map à sauvegarder — mappe d’abord la piste")
        safe = _safe_course_name(name)
        _COURSES_DIR.mkdir(parents=True, exist_ok=True)
        self.course_name = safe
        self.map["name"] = safe
        self.map["savedAt"] = time.time()
        self.map["startSegment"] = int(self.start_segment)
        (_COURSES_DIR / f"{safe}.json").write_text(json.dumps(self.map, indent=2), encoding="utf-8")
        self._save_map()
        self._remember_last_course(safe)
        courses = self.list_courses()
        self._emit({"type": "courseSaved", "name": safe, "courses": courses, "map": self.map})
        return {"ok": True, "name": safe, "courses": courses}

    def load_course(self, name: str) -> dict[str, Any]:
        safe = _safe_course_name(name)
        path = _COURSES_DIR / f"{safe}.json"
        if not path.exists():
            raise RuntimeError(f"Map introuvable: {safe}")
        data = json.loads(path.read_text(encoding="utf-8"))
        if not data.get("segments"):
            raise RuntimeError("Fichier map invalide (pas de segments)")
        # Ancienne sauvegarde (sans tracé, ou tracée avec l'ancien modèle « papier ») : on redessine
        if not data.get("path") or data.get("model") != "official":
            data = self._rebuilt(data)
        self.map = data
        self.course_name = data.get("name") or safe
        n = max(1, len(data["segments"]))
        self.part_count = int(data.get("partCount") or n)
        self.map["partCount"] = self.part_count
        self.start_segment = int(data.get("startSegment", 0)) % n
        self.current_segment = self.start_segment
        self._save_map()
        self._remember_last_course(self.course_name)
        self._emit(
            {
                "type": "courseLoaded",
                "name": self.course_name,
                "map": self.map,
                "startSegment": self.start_segment,
                "currentSegment": self.current_segment,
                "courses": self.list_courses(),
            }
        )
        return {"ok": True, "name": self.course_name, "map": self.map}

    def delete_course(self, name: str) -> dict[str, Any]:
        safe = _safe_course_name(name)
        path = _COURSES_DIR / f"{safe}.json"
        if path.exists():
            path.unlink()
        if self.course_name == safe:
            self.course_name = None
            if self.map:
                self.map.pop("name", None)
                self._save_map()
        courses = self.list_courses()
        self._emit({"type": "courseDeleted", "name": safe, "courses": courses})
        return {"ok": True, "courses": courses}

    # ——— état / géométrie ———

    def snapshot(self) -> dict[str, Any]:
        live = self._current_lap or self._lap1
        preview = self._map_from_raw(live, draft=True) if self.mapping and live else None
        if self.mapping and self._best_map and (self._laps_done >= 2):
            preview = self._best_map
        last = (self._current_lap[-1] if self._current_lap else None) or (
            self._lap2[-1] if self._lap2 else (self._lap1[-1] if self._lap1 else None)
        )
        return {
            "mapping": self.mapping,
            "mappingVehicle": self.mapping_vehicle,
            "lap1Count": len(self._laps[0]) if self._laps else len(self._lap1),
            "lap2Count": len(self._current_lap) if self._laps_done >= 1 else len(self._lap2),
            "lapsDone": self._laps_done,
            "lapsRequired": self._max_map_laps,
            "lapsMin": _MIN_LAPS_BEFORE_STOP,
            "lapLen": self._lap_len or len(self._current_lap) or len(self._lap1),
            "mappingMaxSec": self._max_map_sec,
            "locUncertain": self._loc_uncertain,
            "latencyActive": self.latency_active,
            "latencyResult": self.latency_result,
            "raceActive": self.race_active,
            "raceVehicle": self.race_vehicle,
            "startSegment": self.start_segment,
            "currentSegment": self.current_segment,
            "map": self.map,
            "preview": preview,
            "lastSample": last,
            "comparisons": self._last_comparisons,
            "courseName": self.course_name,
            "courses": self.list_courses(),
            "partCount": self.part_count or ((self.map or {}).get("partCount")),
            "straightMaxSpeed": self.straight_max_speed,
            "turnSpeed": self.turn_speed,
            "preturnSpeed": self.preturn_speed,
            "lookaheadSegments": self.lookahead_segments,
            "raceProfile": self.race_profile(),
            "raceMatchRatio": _RACE_MATCH_RATIO,
        }

    def _map_from_raw(self, raw: list[dict[str, Any]], *, draft: bool = False) -> dict[str, Any]:
        # Classification par longueurs de pièces officielles (tour entier) ; turnLocked conservé.
        # Le trackID reste une simple annotation (pieceKind), il ne décide plus du type.
        measured = [dict(s) for s in raw if not s.get("inferred") or s.get("turnLocked")]
        classes, fit = classify_by_length(measured)
        prepared: list[dict[str, Any]] = []
        for item, cls in zip(measured, classes):
            item.pop("piece", None)
            if item.get("trackId") is not None:
                item["pieceKind"] = piece_kind_from_track_id(item["trackId"])
            if not item.get("turnLocked"):
                item["turn"] = cls["turn"]
                item["turnUncertain"] = bool(cls["uncertain"])
                item["startLine"] = cls.get("start") == "line"
                if cls.get("start") == "half":
                    item["piece"] = "start"
            prepared.append(item)
        prepared, infer_meta = infer_missing_curves(prepared, fit)
        segments, path_open, open_meta, open_geom, path_canonical, path_closed = build_geometry(prepared)
        enrich = _enrich_map_segments(segments, open_meta, open_geom=open_geom)
        start_lines = [s["id"] for s in segments if s.get("startLine")]
        track_ids = [s.get("trackId") for s in segments if s.get("trackId") is not None]
        return {
            "model": "official",
            "createdAt": time.time(),
            "segmentCount": len(segments),
            "partCount": int(self.part_count or len(raw) or 1),
            "turnSummary": turn_summary(segments),
            "startLineIndex": start_lines[0] if len(start_lines) == 1 else None,
            "segments": segments,
            # Par défaut : tracé ouvert (erreur de fermeture visible).
            "path": path_open,
            "pathOpen": path_open,
            "pathClosed": path_closed,
            "pathCanonical": path_canonical,
            "draft": draft,
            "bounds": _map_bounds(path_open),
            "boundsClosed": _map_bounds(path_closed),
            "boundsCanonical": _map_bounds(path_canonical),
            "openLoop": {
                "gapCm": open_meta.get("gapCm"),
                "headingErrorDeg": open_meta.get("headingErrorDeg"),
                "endXY": open_meta.get("endXY"),
                "startXY": open_meta.get("startXY"),
            },
            "startPiece": enrich["startPiece"],
            "intersections": enrich["intersections"],
            "lengthFlags": enrich["lengthFlags"],
            "validation": enrich["validation"],
            "loopClosed": bool(enrich["validation"]["turnSummary"].get("closed")),
            "trackIdCount": len(track_ids),
            "hasTrackIds": len(track_ids) > 0,
            "classification": {"method": "piece_lengths", **fit},
            "inferredPieces": infer_meta,
        }

    def _rebuilt(self, old: dict[str, Any]) -> dict[str, Any]:
        """Redessine une map en gardant mesures, corrections manuelles et métadonnées."""
        rebuilt = self._map_from_raw(_raw_from_segments(old["segments"]), draft=False)
        for key in ("name", "savedAt", "comparisons", "lap1", "lap2"):
            if old.get(key) is not None:
                rebuilt[key] = old[key]
        rebuilt["startSegment"] = old.get("startSegment", self.start_segment)
        return rebuilt

    def rebuild_geometry(self) -> dict[str, Any]:
        """Reclasse / redessine. Si lap1+lap2 bruts sont présents, réapplique la sélection de candidats."""
        if not self.map or not self.map.get("segments"):
            raise RuntimeError("Aucune map à redessiner")
        lap1 = self.map.get("lap1")
        lap2 = self.map.get("lap2")
        if isinstance(lap1, list) and isinstance(lap2, list) and len(lap1) >= _MIN_SEGMENTS:
            # Préserver nom / corrections manuelles non : on repart des tours bruts (objectif anti-dégradation).
            keep_name = self.map.get("name")
            keep_saved = self.map.get("savedAt")
            keep_start = self.map.get("startSegment", self.start_segment)
            keep_obstacles = {
                i: seg["obstacle"] for i, seg in enumerate(self.map["segments"]) if seg.get("obstacle")
            }
            keep_count = len(self.map["segments"])
            def _lap_load(src: list[dict[str, Any]]) -> list[dict[str, Any]]:
                rows = []
                for i, s in enumerate(src):
                    row = {
                        "id": s.get("id", i),
                        "left": float(s["left"]),
                        "right": float(s["right"]),
                        "turn": s.get("turn"),
                        "maxSpeed": 700,
                    }
                    if s.get("trackId") is not None:
                        row["trackId"] = s.get("trackId")
                    if s.get("trackLocation") is not None:
                        row["trackLocation"] = s.get("trackLocation")
                    rows.append(row)
                return rows

            self._lap1 = _lap_load(lap1)
            self._lap2 = _lap_load(lap2)
            self._finalize_map()
            if keep_obstacles and len(self.map.get("segments") or []) == keep_count:
                for i, side in keep_obstacles.items():
                    self.map["segments"][i]["obstacle"] = side
            if keep_name is not None:
                self.map["name"] = keep_name
            if keep_saved is not None:
                self.map["savedAt"] = keep_saved
            if isinstance(keep_start, int):
                self.start_segment = keep_start
                self.map["startSegment"] = keep_start
            self._save_map()
            self._emit({"type": "mapUpdated", "map": self.map})
            return {"ok": True, "map": self.map}
        self.map = self._rebuilt(self.map)
        self._save_map()
        self._emit({"type": "mapUpdated", "map": self.map})
        return {"ok": True, "map": self.map}

    def set_segment_turn(self, index: int, turn: str | None) -> dict[str, Any]:
        """Correction manuelle : straight / left / right / intersection, ou None = auto."""
        if not self.map or not self.map.get("segments"):
            raise RuntimeError("Aucune map chargée")
        if turn is not None and turn not in _MANUAL_TURN_TYPES:
            raise ValueError("turn doit valoir straight, left, right, intersection ou auto")
        segs = self.map["segments"]
        seg = segs[int(index) % len(segs)]
        if turn is None:
            seg.pop("turnLocked", None)
            seg.pop("intersectionWith", None)
        else:
            seg["turn"] = turn
            seg["turnLocked"] = True
            seg["turnUncertain"] = False
            if turn != "intersection":
                seg.pop("intersectionWith", None)
        self.map = self._rebuilt(self.map)
        self._save_map()
        self._emit({"type": "mapUpdated", "map": self.map})
        return {"ok": True, "map": self.map}

    def set_segment_obstacle(self, index: int, side: str | None) -> dict[str, Any]:
        """Obstacle au milieu d'un bout : "left" / "right" (sens de circulation) ou None."""
        if not self.map or not self.map.get("segments"):
            raise RuntimeError("Aucune map chargée")
        if side is not None and side not in _OBSTACLE_SIDES:
            raise ValueError("side doit valoir left, right ou none")
        segs = self.map["segments"]
        seg = segs[int(index) % len(segs)]
        if side is None:
            seg.pop("obstacle", None)
        else:
            seg["obstacle"] = side
        self._save_map()
        self._emit({"type": "mapUpdated", "map": self.map})
        return {"ok": True, "map": self.map, "obstacles": self.obstacles()}

    def obstacles(self) -> list[dict[str, Any]]:
        segs = (self.map or {}).get("segments") or []
        return [{"index": i, "side": s["obstacle"]} for i, s in enumerate(segs) if s.get("obstacle")]

    def avoidance_plan(self, index: int | None = None) -> dict[str, Any] | None:
        """Prochain obstacle à éviter depuis le bout `index` (celui où la voiture entre) :
        bout courant ou jusqu'à _AVOID_LOOKAHEAD bouts devant. Retourne le côté à rejoindre."""
        segs = (self.map or {}).get("segments") or []
        if not segs:
            return None
        n = len(segs)
        cur = self.current_segment if index is None else int(index)
        for ahead in range(0, _AVOID_LOOKAHEAD + 1):
            j = (cur + ahead) % n
            side = segs[j].get("obstacle")
            if side in _OBSTACLE_SIDES:
                return {
                    "obstacleSegment": j,
                    "obstacleSide": side,
                    "targetSide": "right" if side == "left" else "left",
                    "segmentsAhead": ahead,
                }
        return None

    def _progress_event(self, vehicle_id: str, sample: dict[str, Any], **extra: Any) -> dict[str, Any]:
        bout_id = int(sample.get("id", self.current_segment))
        live = self._current_lap or self._lap1
        preview = self._best_map if (self._best_map and self._laps_done >= 2) else (
            self._map_from_raw(live, draft=True) if live else None
        )
        total_kept = sum(len(l) for l in self._laps) + len(self._current_lap)
        evt: dict[str, Any] = {
            "type": "mappingProgress",
            "vehicleId": vehicle_id,
            "lap1Count": len(self._laps[0]) if self._laps else len(self._lap1),
            "lap2Count": len(self._current_lap) if self._laps_done >= 1 else 0,
            "lapsDone": self._laps_done,
            "lapsRequired": self._max_map_laps,
            "lapsMin": _MIN_LAPS_BEFORE_STOP,
            "lapLen": self._lap_len or len(live),
            "sample": sample,
            "segmentId": bout_id,
            "preview": preview,
            "currentSegment": bout_id,
            "kept": True,
            "totalKept": total_kept,
            "locUncertain": self._loc_uncertain,
        }
        evt.update(extra)
        return evt

    # ——— mapping / latence ———

    def start_latency_test(self, vehicle_id: str) -> dict[str, Any]:
        self.latency_active = True
        self.latency_vehicle = vehicle_id
        self.latency_started_at = time.time()
        self.latency_result = None
        self._emit({"type": "latencyStarted", "vehicleId": vehicle_id})
        return {"ok": True, "vehicleId": vehicle_id}

    def start_mapping(self, vehicle_id: str, part_count: int | None = None) -> dict[str, Any]:
        # Couper course/latence + oublier l'ancienne map active (sinon elle bloque le live)
        if self.race_active:
            self.stop_race()
        self.latency_active = False
        self.latency_vehicle = None
        kept_parts = self.part_count
        self._clear_session_data()
        if part_count is not None:
            # 0 = auto : le tour se ferme au 2e passage sur la ligne de départ
            self.part_count = max(1, min(_MAX_PARTS, int(part_count))) if int(part_count) > 0 else None
        elif kept_parts:
            self.part_count = kept_parts
        self.mapping = True
        self.mapping_vehicle = str(vehicle_id).strip()
        self._skip_first = True  # 1ʳᵉ mesure (souvent MQTT retenu) ignorée
        self._mapping_started_at = time.time()
        self._best_map = None
        self._map_stable_streak = 0
        self._emit(
            {
                "type": "mappingStarted",
                "vehicleId": self.mapping_vehicle,
                "lapsRequired": self._max_map_laps,
                "lapsMin": _MIN_LAPS_BEFORE_STOP,
                "partCount": self.part_count,
                "mappingMaxSec": self._max_map_sec,
            }
        )
        return {
            "ok": True,
            "vehicleId": self.mapping_vehicle,
            "partCount": self.part_count,
            "mapping": True,
            "lapsRequired": self._max_map_laps,
        }

    def stop_mapping(self, finalize: bool = False) -> dict[str, Any]:
        self.mapping = False
        vid = self.mapping_vehicle
        self.mapping_vehicle = None
        has_data = len(self._laps) >= 1 or len(self._lap1) >= _MIN_SEGMENTS or len(self._current_lap) >= _MIN_SEGMENTS
        if finalize and has_data:
            if self._current_lap and len(self._current_lap) >= _MIN_SEGMENTS:
                self._laps.append(list(self._current_lap))
                self._current_lap = []
                self._laps_done = len(self._laps)
            self._finalize_map()
            self._emit({"type": "mappingStopped", "vehicleId": vid, "map": self.map})
            return {"ok": True, "map": self.map}
        # Stop map = tout effacer, reprendre à 0
        return self.clear_mapping(vehicle_id=vid)

    def _clear_session_data(self) -> None:
        """Efface map active + mesures. La bibliothèque courses/ et last_course.txt restent."""
        self._lap1 = []
        self._lap2 = []
        self._laps = []
        self._current_lap = []
        self._laps_done = 0
        self._lap_len = 0
        self._skip_first = False
        self._last_comparisons = None
        self._best_map = None
        self._map_stable_streak = 0
        self._tid_history = []
        self._loc_uncertain = False
        self.map = None
        self.course_name = None
        self.start_segment = 0
        self.current_segment = 0
        try:
            _MAP_PATH.unlink(missing_ok=True)
        except OSError:
            pass

    def clear_mapping(self, vehicle_id: str | None = None) -> dict[str, Any]:
        """Annule le mapping en cours et remet les mesures à zéro."""
        self.mapping = False
        self.mapping_vehicle = None
        self._clear_session_data()
        courses = self.list_courses()
        self._emit({"type": "mappingCleared", "vehicleId": vehicle_id, "courses": courses})
        return {"ok": True, "cleared": True, "map": None, "courses": courses}

    # ——— réglages ———

    def set_start_segment(self, index: int) -> dict[str, Any]:
        if not self.map or not self.map.get("segments"):
            raise RuntimeError("Aucune map chargée")
        self.start_segment = int(index) % len(self.map["segments"])
        self.current_segment = self.start_segment
        self._emit(
            {
                "type": "mapStartSegment",
                "startSegment": self.start_segment,
                "currentSegment": self.current_segment,
            }
        )
        return {"ok": True, "startSegment": self.start_segment}

    def set_segment_speed(self, index: int, max_speed: int) -> dict[str, Any]:
        """Annotation par bout (affichée dans la popup). N'influence pas le profil de course."""
        if not self.map or not self.map.get("segments"):
            raise RuntimeError("Aucune map chargée")
        segs = self.map["segments"]
        segs[int(index) % len(segs)]["maxSpeed"] = _clamp_speed(max_speed)
        self._save_map()
        self._emit({"type": "mapUpdated", "map": self.map})
        return {"ok": True, "map": self.map}

    def set_part_count(self, count: int) -> dict[str, Any]:
        n = max(1, min(_MAX_PARTS, int(count)))
        self.part_count = n
        if self.map and self.map.get("segments"):
            self.map["partCount"] = n
            # Recalcule le gain optimal pour ce nombre de bouts
            out = self.rebuild_geometry()
            out["partCount"] = n
            return out
        self._emit({"type": "partCountSet", "partCount": n})
        return {"ok": True, "partCount": n}

    def _emit_speeds(self) -> None:
        self._emit(
            {
                "type": "raceSpeedsSet",
                "straightMaxSpeed": self.straight_max_speed,
                "turnSpeed": self.turn_speed,
                "preturnSpeed": self.preturn_speed,
                "lookaheadSegments": self.lookahead_segments,
                "raceProfile": self.race_profile(),
            }
        )

    def set_race_speeds(
        self,
        *,
        straight_max: int | None = None,
        turn_speed: int | None = None,
        preturn_speed: int | None = None,
        lookahead: int | None = None,
    ) -> dict[str, Any]:
        """Réglages de course (seuls les champs fournis changent)."""
        if straight_max is not None:
            self.straight_max_speed = _clamp_speed(straight_max)
        if turn_speed is not None:
            self.turn_speed = _clamp_speed(turn_speed)
        if preturn_speed is not None:
            self.preturn_speed = _clamp_speed(preturn_speed)
        if lookahead is not None:
            self.lookahead_segments = max(0, min(3, int(lookahead)))
        self._emit_speeds()
        return {
            "ok": True,
            "straightMaxSpeed": self.straight_max_speed,
            "turnSpeed": self.turn_speed,
            "preturnSpeed": self.preturn_speed,
            "lookaheadSegments": self.lookahead_segments,
        }

    # ——— course ———

    def race_profile(self) -> list[dict[str, Any]]:
        """Profil de vitesse précalculé (recalculé seulement si map/réglages changent)."""
        if not self.map or not self.map.get("segments"):
            return []
        segs = self.map["segments"]
        key = (
            id(self.map),
            len(segs),
            self.turn_speed,
            self.preturn_speed,
            self.straight_max_speed,
            self.lookahead_segments,
        )
        cached = self._profile_cache
        if cached is not None and cached[0] == key:
            return cached[1]
        profile = build_race_profile(
            segs,
            straight_max=self.straight_max_speed,
            turn_speed=self.turn_speed,
            preturn_speed=self.preturn_speed,
            lookahead=self.lookahead_segments,
        )
        self._profile_cache = (key, profile)
        return profile

    def race_speed_plan(self, index: int | None = None) -> dict[str, Any]:
        segs = (self.map or {}).get("segments") or []
        idx = self.current_segment if index is None else int(index)
        return race_speed_plan(segs, idx, self.race_profile())

    def _race_settings(self) -> dict[str, Any]:
        return {
            "straightMaxSpeed": self.straight_max_speed,
            "turnSpeed": self.turn_speed,
            "preturnSpeed": self.preturn_speed,
            "lookaheadSegments": self.lookahead_segments,
        }

    def start_race(self, vehicle_id: str) -> dict[str, Any]:
        if not self.map or not self.map.get("segments"):
            raise RuntimeError("Mappe d’abord la piste")
        self.race_active = True
        self.race_vehicle = vehicle_id
        self.current_segment = self.start_segment
        plan = self.race_speed_plan(self.current_segment)
        seg = self.map["segments"][self.current_segment]
        self._emit(
            {
                "type": "raceStarted",
                "vehicleId": vehicle_id,
                "currentSegment": self.current_segment,
                "targetSpeed": plan["entrySpeed"],
                "plan": plan,
                "turn": seg.get("turn"),
                **self._race_settings(),
            }
        )
        return {
            "ok": True,
            "currentSegment": self.current_segment,
            "targetSpeed": plan["entrySpeed"],
            "plan": plan,
            **self._race_settings(),
        }

    def stop_race(self) -> dict[str, Any]:
        self.race_active = False
        vid = self.race_vehicle
        self.race_vehicle = None
        self._emit({"type": "raceStopped", "vehicleId": vid})
        return {"ok": True}

    def yield_to_manual(self, vehicle_id: str | None = None) -> dict[str, Any]:
        """Le cockpit (STOP / vitesse / voie) a toujours priorité sur course/mapping/latence."""
        vid_u = (vehicle_id or "").upper()
        stopped: list[str] = []

        def mine(owner: str | None) -> bool:
            return not vid_u or (owner or "").upper() == vid_u

        if self.race_active and mine(self.race_vehicle):
            self.race_active = False
            self.race_vehicle = None
            stopped.append("race")
        if self.mapping and mine(self.mapping_vehicle):
            self.mapping = False
            self.mapping_vehicle = None
            self._skip_first = False
            stopped.append("mapping")
        if self.latency_active and mine(self.latency_vehicle):
            self.latency_active = False
            self.latency_vehicle = None
            stopped.append("latency")

        if stopped:
            self._emit({"type": "manualOverride", "vehicleId": vehicle_id, "stopped": stopped})
        return {"ok": True, "stopped": stopped}

    # ——— traits wheelDistance ———

    def on_wheel_distance(
        self,
        vehicle_id: str,
        left: float,
        right: float,
        ts: Any = None,
        track: dict[str, Any] | None = None,
    ) -> None:
        vid_u = str(vehicle_id).upper()
        sample: dict[str, Any] = {
            "left": float(left),
            "right": float(right),
            "turn": classify_turn(left, right),
            "length": segment_length(left, right),
            "ts": ts or time.time(),
        }
        if isinstance(track, dict):
            if track.get("trackId") is not None:
                sample["trackId"] = track.get("trackId")
            if track.get("trackLocation") is not None:
                sample["trackLocation"] = track.get("trackLocation")
            if track.get("direction") is not None:
                sample["trackDirection"] = track.get("direction")
        sample = apply_track_id_hints(sample)
        self._emit(
            {
                "type": "wheelDistance",
                "vehicleId": vehicle_id,
                "left": sample["left"],
                "right": sample["right"],
                "turn": sample["turn"],
                "length": sample["length"],
                "trackId": sample.get("trackId"),
                "pieceKind": sample.get("pieceKind"),
            }
        )

        if self.latency_active and (self.latency_vehicle or "").upper() == vid_u:
            self._on_latency_trait(vehicle_id, sample)
        elif self.mapping and (self.mapping_vehicle or "").upper() == vid_u:
            self._on_mapping_trait(vehicle_id, sample)
        elif self.race_active and (self.race_vehicle or "").upper() == vid_u and self.map:
            self._on_race_trait(vehicle_id, sample)

    def _on_latency_trait(self, vehicle_id: str, sample: dict[str, Any]) -> None:
        elapsed = max(0.0, time.time() - self.latency_started_at)
        self.latency_active = False
        self.latency_result = {
            "vehicleId": vehicle_id,
            "elapsedMs": round(elapsed * 1000, 1),
            "left": sample["left"],
            "right": sample["right"],
            "avgDistance": sample["length"],
        }
        self._emit({"type": "latencyResult", "result": self.latency_result})

    def _rotate_to_start_line(self, lap: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Place la ligne START en index 0 sans tronquer (longueurs différentes autorisées)."""
        if not lap:
            return []
        starts = [i for i, s in enumerate(lap) if is_start_line(s)]
        if not starts:
            return [{**s, "id": i} for i, s in enumerate(lap)]
        k = starts[0]
        rotated = lap[k:] + lap[:k]
        return [{**s, "id": i} for i, s in enumerate(rotated)]

    def _push_tid_history(self, sample: dict[str, Any]) -> None:
        try:
            tid = int(sample["trackId"]) if sample.get("trackId") is not None else None
        except (TypeError, ValueError):
            tid = None
        if tid and tid != 0:
            self._tid_history.append(tid)
            if len(self._tid_history) > 12:
                self._tid_history = self._tid_history[-12:]

    def _on_mapping_trait(self, vehicle_id: str, sample: dict[str, Any]) -> None:
        # 1ʳᵉ mesure ignorée (souvent MQTT retenu) — une seule fois
        if self._skip_first:
            self._skip_first = False
            self._emit({"type": "mappingSkippedFirst", "vehicleId": vehicle_id})
            return

        # Durée max configurable
        if self._mapping_started_at and (time.time() - self._mapping_started_at) >= self._max_map_sec:
            if self._current_lap and len(self._current_lap) >= _MIN_SEGMENTS:
                self._close_current_lap(vehicle_id, reason="timeout")
            self._complete_mapping(vehicle_id, reason="timeout")
            return

        sample["maxSpeed"] = 700
        self._push_tid_history(sample)
        n_parts = int(self.part_count) if self.part_count else 0

        # Premier tour encore géré via _lap1 pour compat UI ; miroir dans _current_lap.
        if self._laps_done == 0:
            if n_parts and len(self._lap1) >= n_parts:
                self._close_current_lap(vehicle_id, reason="part_count")
                self._append_to_current_lap(vehicle_id, sample)
                return

            sample["id"] = len(self._lap1)
            self._lap1.append(dict(sample))
            self._current_lap = list(self._lap1)
            self.current_segment = sample["id"]
            self._emit(self._progress_event(vehicle_id, sample, targetTotal=None))
            if n_parts and len(self._lap1) >= n_parts:
                self._close_current_lap(vehicle_id, reason="part_count")
            elif not n_parts:
                starts = [i for i, s in enumerate(self._lap1) if is_start_line(s)]
                if len(starts) >= 2 and len(self._lap1) - starts[0] - 1 >= _MIN_SEGMENTS:
                    self._lap1 = [
                        {**s, "id": i} for i, s in enumerate(self._lap1[starts[0] + 1 :])
                    ]
                    self._current_lap = list(self._lap1)
                    self.part_count = len(self._lap1)
                    self._close_current_lap(vehicle_id, reason="start_line")
                elif len(self._lap1) >= _MAX_PARTS:
                    self._close_current_lap(vehicle_id, reason="max_parts")
            return

        # Tours suivants : fermeture à la ligne START (N peut différer) ou partCount fixe.
        self._append_to_current_lap(vehicle_id, sample)

    def _append_to_current_lap(self, vehicle_id: str, sample: dict[str, Any], **extra: Any) -> None:
        bout_id = len(self._current_lap)
        sample["id"] = bout_id
        self._current_lap.append(dict(sample))
        # Compat : remplir aussi _lap2 pour le 2ᵉ tour
        if self._laps_done == 1:
            self._lap2 = list(self._current_lap)
        self.current_segment = bout_id
        ref = self._laps[0][bout_id] if self._laps and bout_id < len(self._laps[0]) else None
        self._emit(
            self._progress_event(
                vehicle_id,
                sample,
                matched=samples_match(sample, ref) if ref else None,
                confidence=sample_confidence(sample, ref) if ref else None,
                expected={"left": ref["left"], "right": ref["right"]} if ref else None,
                **extra,
            )
        )
        n_parts = int(self.part_count) if self.part_count else 0
        should_close = False
        reason = ""
        if n_parts and len(self._current_lap) >= n_parts:
            should_close, reason = True, "part_count"
        elif not n_parts and is_start_line(sample) and len(self._current_lap) >= _MIN_SEGMENTS + 1:
            # Tour fermé au passage START (inclus) — N libre pour détecter insert/delete.
            should_close, reason = True, "start_line"
        elif len(self._current_lap) >= _MAX_PARTS:
            should_close, reason = True, "max_parts"
        if should_close:
            self._close_current_lap(vehicle_id, reason=reason)

    def _close_current_lap(self, vehicle_id: str, *, reason: str = "") -> None:
        lap = [{**s, "id": i} for i, s in enumerate(self._current_lap)]
        if len(lap) < _MIN_SEGMENTS:
            return
        self._laps.append(lap)
        self._laps_done = len(self._laps)
        if self._laps_done == 1:
            self._lap1 = list(lap)
            self._lap_len = len(lap)
            if not self.part_count:
                self.part_count = len(lap)
        elif self._laps_done == 2:
            self._lap2 = list(lap)
        self._current_lap = []
        self._emit(
            {
                "type": "mappingLapClosed",
                "vehicleId": vehicle_id,
                "lap": self._laps_done,
                "lapLen": len(lap),
                "reason": reason,
                "lapsDone": self._laps_done,
                "lapsRequired": self._max_map_laps,
            }
        )
        # Après chaque tour fermé : évaluer la géométrie (stop possible dès le 1er).
        if self._laps_done >= _MIN_LAPS_BEFORE_STOP:
            self._rebuild_progressive_preview(vehicle_id)
            if self._should_stop_adaptive():
                reason = "closed_on_start" if self._map_good_enough(self._best_map) else "stable_or_max"
                self._complete_mapping(vehicle_id, reason=reason)

    def _map_good_enough(self, amap: dict[str, Any] | None) -> bool:
        """Vrai si le tracé se referme sur le bout de départ (pas au milieu d'un segment).

        Critère : boucle de virages cohérente + écart fin→début et cap sous seuils
        + ligne START détectée. Un croisement faux tomberait en général au milieu
        d'un segment (grand gap / mauvais cap), pas sur le bout départ.
        """
        if not amap:
            return False
        # Carte complétée par des virages déduits : confirmer sur un 2ᵉ tour avant de s'arrêter.
        if (amap.get("inferredPieces") or {}).get("inferred") and self._laps_done < 2:
            return False
        val = amap.get("validation") or {}
        if val.get("geometricOk"):
            return True
        ol = amap.get("openLoop") or {}
        ts = amap.get("turnSummary") or val.get("turnSummary") or {}
        gap = float(ol.get("gapCm") if ol.get("gapCm") is not None else val.get("gapCm") or 1e9)
        heading = float(
            ol.get("headingErrorDeg")
            if ol.get("headingErrorDeg") is not None
            else val.get("headingErrorDeg")
            or 1e9
        )
        starts = val.get("startLineIndexes") or [
            i for i, s in enumerate(amap.get("segments") or []) if s.get("startLine")
        ]
        return bool(ts.get("closed")) and gap <= _LOOP_GAP_WARN_CM and heading <= _LOOP_HEADING_WARN_DEG and bool(starts)

    def _should_stop_adaptive(self) -> bool:
        if self._laps_done >= self._max_map_laps:
            return True
        if self._laps_done < _MIN_LAPS_BEFORE_STOP or not self._best_map:
            return False
        # Règle principale : tour complété + retour sur le bout de départ → stop
        # (y compris après le 1er tour). Pas besoin d'attendre une fusion multi-tours.
        if self._map_good_enough(self._best_map):
            return True
        # Carte encore mauvaise : continuer ; stop sur plateau seulement après ≥2 tours.
        if self._laps_done >= 2 and self._map_stable_streak >= _STOP_PLATEAU_STREAK:
            conflicts = int((self._last_comparisons or {}).get("turnConflicts") or 0)
            if conflicts <= _STOP_MAX_CONFLICTS + 1:
                return True
        return False

    def _rebuild_progressive_preview(self, vehicle_id: str) -> None:
        """Recalcule la carte après un tour ; conserve la meilleure."""
        prev_best = self._best_map
        prev_score = _candidate_geometry_score(prev_best) if prev_best else None
        self._finalize_map(persist=False)
        if self.map:
            new_score = _candidate_geometry_score(self.map)
            if prev_best is None or new_score <= (prev_score or new_score):
                improved = prev_best is not None and new_score < prev_score  # type: ignore[operator]
                self._best_map = self.map
                self._map_stable_streak = 0 if (prev_best is None or improved) else self._map_stable_streak + 1
            else:
                # Nouveau tour moins bon : on garde l'ancienne best.
                self._best_map = prev_best
                self._map_stable_streak += 1
            self._emit(
                {
                    "type": "mappingProgress",
                    "vehicleId": vehicle_id,
                    "lapsDone": self._laps_done,
                    "lapsRequired": self._max_map_laps,
                    "preview": self._best_map,
                    "comparisons": self._last_comparisons,
                    "mapDraft": True,
                    "stableStreak": self._map_stable_streak,
                }
            )

    def _piece_from_length(self, sample: dict[str, Any]) -> str | None:
        """Pièce la plus proche selon les longueurs ajustées au mapping (None si inconnues)."""
        tpl = ((self.map or {}).get("classification") or {}).get("templates")
        if not tpl:
            return None
        if is_start_line(sample) or is_start_half(sample):
            return "straight"
        return min(tpl, key=lambda k: _template_dist(sample, tpl[k]))

    def _on_race_trait(self, vehicle_id: str, sample: dict[str, Any]) -> None:
        segs = self.map["segments"] if self.map else []
        if not segs:
            return
        n = len(segs)
        self._push_tid_history(sample)
        last_finished = (self.current_segment - 1) % n if n else None
        loc = localize_on_map(
            sample,
            segs,
            last_finished=last_finished,
            history_tids=list(self._tid_history),
            is_start_line=is_start_line,
            race_match_ratio=_RACE_MATCH_RATIO,
            sample_turn=self._piece_from_length(sample),
        )
        finished_idx = int(loc["finished"]) % n
        self._loc_uncertain = bool(loc.get("uncertain"))
        expected = segs[finished_idx]
        matched = samples_match(sample, expected, ratio=_RACE_MATCH_RATIO)
        self.current_segment = (finished_idx + 1) % n
        plan = self.race_speed_plan(self.current_segment)
        nxt = segs[self.current_segment]
        self._emit(
            {
                "type": "mapPosition",
                "vehicleId": vehicle_id,
                "currentSegment": self.current_segment,
                "finishedSegment": finished_idx,
                "startSegment": self.start_segment,
                "partCount": self.map.get("partCount") or n,
                "targetSpeed": plan["entrySpeed"],
                "plan": plan,
                "turn": nxt.get("turn"),
                "matched": matched,
                "resynced": bool(loc.get("resynced")),
                "avoid": self.avoidance_plan(self.current_segment),
                "locUncertain": self._loc_uncertain,
                "locMethod": loc.get("method"),
                "locHypotheses": loc.get("hypotheses"),
                "matchRatio": _RACE_MATCH_RATIO,
                "sample": {
                    "left": sample["left"],
                    "right": sample["right"],
                    "trackId": sample.get("trackId"),
                },
                "expected": {
                    "left": expected.get("left"),
                    "right": expected.get("right"),
                    "trackId": expected.get("trackId"),
                },
                **self._race_settings(),
            }
        )

    def _complete_mapping(self, vehicle_id: str, *, reason: str = "complete") -> None:
        """Fin du mapping adaptatif : finalise et émet mappingComplete."""
        if self._current_lap and len(self._current_lap) >= _MIN_SEGMENTS:
            self._laps.append([{**s, "id": i} for i, s in enumerate(self._current_lap)])
            self._current_lap = []
            self._laps_done = len(self._laps)
        self.mapping = False
        completed_vid = self.mapping_vehicle or vehicle_id
        self.mapping_vehicle = None
        self._finalize_map(persist=True)
        if self._best_map and self.map:
            # Préserver la meilleure reconstruction si le dernier rebuild est moins bon.
            if _candidate_geometry_score(self._best_map) < _candidate_geometry_score(self.map):
                self.map = self._best_map
                self._save_map()
        total = sum(len(l) for l in self._laps)
        self._emit(
            {
                "type": "mappingComplete",
                "vehicleId": completed_vid,
                "map": self.map,
                "lapsDone": self._laps_done,
                "lapLen": self._lap_len,
                "totalKept": total,
                "reason": reason,
                "comparisons": self._last_comparisons,
            }
        )

    def _finalize_map(self, *, persist: bool = True) -> None:
        """Consensus multi-tours (alignement pondéré) + candidats individuels ; retient le plus valide."""
        laps_src = list(self._laps)
        if not laps_src:
            if self._lap1:
                laps_src = [self._lap1] + ([self._lap2] if self._lap2 else [])
            else:
                return
        laps = [self._rotate_to_start_line(lap) for lap in laps_src if lap]
        if not laps:
            return
        self._lap1 = laps[0]
        self._lap2 = laps[1] if len(laps) > 1 else []
        self._lap_len = len(laps[0])
        self.part_count = len(laps[0])

        merge_kwargs = dict(
            classify_turn_detail=classify_turn_detail,
            segment_length=segment_length,
            is_start_line=is_start_line,
            apply_track_id_hints=apply_track_id_hints,
            turn_types=_TURN_TYPES,
        )
        if len(laps) == 1:
            merged = _lap_to_raw(laps[0])
            comparisons: dict[str, Any] = {"segmentCount": len(merged), "method": "single_lap"}
        elif len(laps) == 2:
            merged, comparisons = merge_aligned_pair(laps[0], laps[1], **merge_kwargs)
        else:
            merged, comparisons = build_consensus_from_laps(laps, **merge_kwargs)
        comparisons["lapCount"] = len(laps)
        comparisons["matchRatio"] = _MATCH_RATIO
        comparisons["matchRatioMeaning"] = _MATCH_RATIO_MEANING
        self._last_comparisons = comparisons

        map_laps = {
            f"lap{i+1}": self._map_from_raw(_lap_to_raw(lap), draft=False)
            for i, lap in enumerate(laps[:3])  # briefs des 3 premiers tours
        }
        map_fusion = self._map_from_raw(merged, draft=False)
        for seg, src in zip(map_fusion.get("segments") or [], merged):
            for key in (
                "lap1", "lap2", "matched", "confidence", "turnConflict", "mergeMode",
                "onlyIn", "gap", "observations", "uid",
            ):
                if key in src:
                    seg[key] = src.get(key)

        candidates: dict[str, dict[str, Any] | None] = {"fusion": map_fusion, **map_laps}
        # Alias historiques
        if "lap1" in map_laps:
            candidates["lap1"] = map_laps["lap1"]
        if "lap2" in map_laps:
            candidates["lap2"] = map_laps["lap2"]
        best_name, best_map = select_best_candidate_map(candidates)
        _attach_concordance(best_map, merged if len(merged) == len(best_map.get("segments") or []) else [])

        briefs = {name: _candidate_brief(amap, name) for name, amap in candidates.items()}
        geometric_ok = bool((best_map.get("validation") or {}).get("geometricOk"))
        fusion_ok = bool((map_fusion.get("validation") or {}).get("geometricOk"))
        degraded_by_fusion = best_name != "fusion" and not fusion_ok and geometric_ok

        extra_warnings: list[str] = []
        if comparisons.get("gapCount"):
            extra_warnings.append(
                f"Alignement : {comparisons.get('gapCount')} événement(s) présent(s) sur un seul tour "
                f"(insert/delete) — non inventés"
            )
        if degraded_by_fusion:
            extra_warnings.append(
                f"Fusion géométriquement invalide — carte retenue : {best_name}"
            )
        if not geometric_ok:
            extra_warnings.append(
                "Aucune carte candidate géométriquement valide — correction manuelle recommandée "
                "ou tours supplémentaires"
            )

        val = dict(best_map.get("validation") or {})
        if extra_warnings:
            val["warnings"] = list(val.get("warnings") or []) + extra_warnings
            val["ok"] = False
        best_map["validation"] = val
        best_map["candidateSource"] = best_name
        best_map["candidates"] = briefs
        best_map["geometricValidity"] = {
            "ok": geometric_ok,
            "selected": best_name,
            "gapCm": (best_map.get("openLoop") or {}).get("gapCm"),
            "headingErrorDeg": (best_map.get("openLoop") or {}).get("headingErrorDeg"),
            "fusionGeometricOk": fusion_ok,
            "degradedByFusionAvoided": bool(degraded_by_fusion),
        }
        best_map["concordance"] = {
            "ok": bool(comparisons.get("concordanceOk")),
            "matchedCount": comparisons.get("matchedCount") or comparisons.get("matches"),
            "segmentCount": comparisons.get("segmentCount") or comparisons.get("alignedLen"),
            "meanConfidence": comparisons.get("meanConfidence"),
            "turnConflicts": comparisons.get("turnConflicts") or comparisons.get("mismatches"),
            "gapCount": comparisons.get("gapCount"),
            "matchRatio": comparisons.get("matchRatio"),
            "matchRatioMeaning": comparisons.get("matchRatioMeaning"),
            "method": comparisons.get("method"),
            "lapCount": len(laps),
        }

        def lap_dump(lap: list[dict[str, Any]]) -> list[dict[str, Any]]:
            rows = []
            for i, s in enumerate(lap):
                row = {
                    "id": s.get("id", i),
                    "left": s["left"],
                    "right": s["right"],
                    "turn": classify_turn(s["left"], s["right"]),
                }
                if s.get("trackId") is not None:
                    row["trackId"] = s.get("trackId")
                if s.get("trackLocation") is not None:
                    row["trackLocation"] = s.get("trackLocation")
                rows.append(row)
            return rows

        self.map = best_map
        self.map["partCount"] = int(self.part_count or len(best_map.get("segments") or []))
        self.map["comparisons"] = {**(self.map.get("comparisons") or {}), **comparisons}
        self.map["lap1"] = lap_dump(laps[0])
        self.map["lap2"] = lap_dump(laps[1]) if len(laps) > 1 else []
        self.map["laps"] = [lap_dump(l) for l in laps]
        starts = [i for i, s in enumerate(self.map.get("segments") or []) if s.get("startLine")]
        self.start_segment = int(starts[0]) if starts else 0
        self.current_segment = self.start_segment
        if persist:
            self._save_map()

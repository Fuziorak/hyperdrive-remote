"""
Mapping de la piste officielle Anki Overdrive à partir des traits `wheelDistance`.

Le véhicule publie un trait à chaque jonction de pièce : { left, right } = distance (cm)
parcourue par chaque roue depuis le trait précédent. Un trait = une pièce.

- Pièce droite : L ≈ R ≈ 55 cm. Virage : écart L/R net (R < L → virage à droite).
- Ligne de départ : la pièce départ/arrivée produit 2 traits (~32 cm puis ~22/22) ;
  le court trait 22/22 est unique sur la piste et sert de repère (fin de tour, recalage).
- L'odométrie L−R est trop bruitée pour mesurer l'angle exact : chaque virage est
  dessiné comme une pièce officielle de 90°. Une boucle fermée fait 4 quarts de tour
  nets (0 pour un circuit en 8). Un bout mal classé se corrige à la main (popup segment).

Mapping = 2 tours complets enregistrés :
  Tour 1 → bouts 0..N-1 (N = nombre de bouts saisi, ou 0 = auto via la ligne de départ)
  Tour 2 → mêmes bouts, comparés au tour 1, puis fusion (moyenne) pour finaliser.
"""

from __future__ import annotations

import json
import math
import re
import time
from pathlib import Path
from typing import Any, Callable

Listener = Callable[[dict[str, Any]], None]

# Écart relatif |L−R| / moyenne au-delà duquel un trait est un virage.
# (Droits mesurés ≤ 0,11 ; virages officiels 0,13–0,73 sur les essais du lab.)
_TURN_SLIP = 0.12
# Rayon (cm) d'un virage officiel au centre de la voie : arc de 90° ≈ 44 cm, comme mesuré.
_CURVE_RADIUS = 28.0
# Repère ligne de départ : trait court et droit (22/22 mesuré à chaque tour).
_START_LINE_MAX_LEN = 25.0
_START_LINE_MAX_DIFF = 5.0
# Garde-fou : nombre max de bouts par tour.
_MAX_PARTS = 50
_MATCH_RATIO = 1.1
# Course: un bout peut varier jusqu'à ~30% et rester reconnu (ex. 1.3/1).
_RACE_MATCH_RATIO = 1.3
# Floor so tiny distances still match without exploding the ratio.
_MATCH_ABS_FLOOR = 3.0
_MIN_SEGMENTS = 3
# Course auto : vitesses absolues 0–1000 (droits / bout(s) avant virage / virages).
_STRAIGHT_MAX_SPEED = 1000
_DEFAULT_TURN_SPEED = 300
# Nombre de bouts droits freinés avant un virage (0 = off, max 3).
_DEFAULT_LOOKAHEAD = 1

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


def classify_turn(left: float, right: float) -> str:
    """straight / right / left selon l'écart relatif des roues (robuste au bruit de ±1–5 cm)."""
    left_f, right_f = float(left), float(right)
    avg = max(segment_length(left_f, right_f), 1.0)
    if abs(left_f - right_f) / avg < _TURN_SLIP:
        return "straight"
    return "right" if right_f < left_f else "left"


def is_start_line(sample: dict[str, Any]) -> bool:
    """Trait court et droit de la pièce départ/arrivée (≈ 22/22)."""
    left, right = float(sample["left"]), float(sample["right"])
    return segment_length(left, right) <= _START_LINE_MAX_LEN and abs(left - right) <= _START_LINE_MAX_DIFF


def turn_summary(segments: list[dict[str, Any]]) -> dict[str, Any]:
    """Bilan des virages : une boucle fermée = ±4 quarts nets (0 si circuit en 8)."""
    rights = sum(1 for s in segments if s.get("turn") == "right")
    lefts = sum(1 for s in segments if s.get("turn") == "left")
    net = rights - lefts
    return {
        "rights": rights,
        "lefts": lefts,
        "netQuarters": net,
        "closed": net in (-4, 0, 4),
    }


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


def merge_lap_samples(
    lap1: list[dict[str, Any]],
    lap2: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Fusionne deux tours numérotés : moyenne L/R, garde les deux mesures + confiance."""
    n = len(lap1)
    if n <= 0:
        return [], {"segmentCount": 0, "matchedCount": 0, "meanConfidence": 0.0}
    merged: list[dict[str, Any]] = []
    matched_count = 0
    conf_sum = 0.0
    for i in range(n):
        a = lap1[i]
        b = lap2[i] if i < len(lap2) else None
        if b is None:
            conf = 0.0
            matched = False
            left = float(a["left"])
            right = float(a["right"])
        else:
            conf = sample_confidence(a, b)
            matched = samples_match(a, b)
            left = (float(a["left"]) + float(b["left"])) / 2.0
            right = (float(a["right"]) + float(b["right"])) / 2.0
            conf_sum += conf
            if matched:
                matched_count += 1
        seg = {
            "id": i,
            "left": round(left, 3),
            "right": round(right, 3),
            "turn": classify_turn(left, right),
            "length": round(segment_length(left, right), 3),
            "maxSpeed": int(a.get("maxSpeed", 700)),
            "lap1": {"left": a["left"], "right": a["right"], "turn": a.get("turn")},
            "lap2": (
                {"left": b["left"], "right": b["right"], "turn": b.get("turn")}
                if b is not None
                else None
            ),
            "matched": matched,
            "confidence": conf,
        }
        merged.append(seg)
    mean_conf = round(conf_sum / n, 3) if n else 0.0
    meta = {
        "segmentCount": n,
        "lap2Count": len(lap2),
        "matchedCount": matched_count,
        "meanConfidence": mean_conf,
        "matchRatio": _MATCH_RATIO,
    }
    return merged, meta


def _is_straight_seg(seg: dict[str, Any]) -> bool:
    return _turn_dir(seg) == "straight"


def _turn_dir(seg: dict[str, Any]) -> str:
    return str(seg.get("turn") or classify_turn(seg.get("left", 0), seg.get("right", 0)))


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


def build_geometry(segments: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, float]]]:
    """Dessin idéalisé : droit = longueur mesurée, virage = arc officiel de 90° (rayon fixe).

    `turn` de chaque bout est déjà décidé (classification ou correction manuelle).
    L'écart de fermeture éventuel (bout mal classé) est réparti le long du tracé.
    """
    x, y, heading = 0.0, 0.0, -math.pi / 2  # départ vers le haut de l'écran
    path: list[dict[str, float]] = [{"x": x, "y": y}]
    ranges: list[tuple[int, int]] = []
    for seg in segments:
        turn = seg.get("turn") or classify_turn(seg["left"], seg["right"])
        start_idx = len(path) - 1
        if turn == "straight":
            length = max(segment_length(seg["left"], seg["right"]), 1.0)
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

    path = _close_loop_path(path)
    out: list[dict[str, Any]] = []
    for i, (seg, (a, b)) in enumerate(zip(segments, ranges)):
        left, right = float(seg["left"]), float(seg["right"])
        seg_path = [{"x": round(path[j]["x"], 2), "y": round(path[j]["y"], 2)} for j in range(a, b + 1)]
        out.append(
            {
                **seg,
                "id": i,
                "left": left,
                "right": right,
                "length": round(segment_length(left, right), 2),
                "turn": seg.get("turn") or classify_turn(left, right),
                "maxSpeed": int(seg.get("maxSpeed", 700)),
                "startLine": is_start_line(seg),
                "x0": seg_path[0]["x"],
                "y0": seg_path[0]["y"],
                "x1": seg_path[-1]["x"],
                "y1": seg_path[-1]["y"],
                "path": seg_path,
            }
        )
    closed = [{"x": round(p["x"], 2), "y": round(p["y"], 2)} for p in path]
    if closed:
        closed.append(dict(closed[0]))
    return out, closed


def _map_bounds(path: list[dict[str, float]]) -> dict[str, float]:
    xs = [p["x"] for p in path] if path else [0.0]
    ys = [p["y"] for p in path] if path else [0.0]
    return {"minX": min(xs), "maxX": max(xs), "minY": min(ys), "maxY": max(ys)}


# Mesures et annotations conservées quand on redessine une map existante.
_SEGMENT_KEEP_KEYS = ("left", "right", "maxSpeed", "turn", "turnLocked", "lap1", "lap2", "matched", "confidence")


def _raw_from_segments(segments: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Segments d'une map → mesures à redessiner. Le type de virage n'est gardé que s'il a été
    corrigé à la main (sinon il est reclassé, ce qui met à jour les anciennes maps)."""
    out = []
    for s in segments:
        raw = {k: s[k] for k in _SEGMENT_KEEP_KEYS if k in s}
        raw.setdefault("maxSpeed", 700)
        if not raw.get("turnLocked"):
            raw.pop("turn", None)
        out.append(raw)
    return out


class TrackController:
    def __init__(self, emit: Listener) -> None:
        self._emit = emit
        # ——— mapping (2 tours) ———
        self.mapping = False
        self.mapping_vehicle: str | None = None
        self._skip_first = False
        self._lap1: list[dict[str, Any]] = []
        self._lap2: list[dict[str, Any]] = []
        self._laps_done = 0
        self._lap_len = 0
        self._last_comparisons: dict[str, Any] | None = None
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
        preview = self._map_from_raw(self._lap1, draft=True) if self.mapping and self._lap1 else None
        last = self._lap2[-1] if self._lap2 else (self._lap1[-1] if self._lap1 else None)
        return {
            "mapping": self.mapping,
            "mappingVehicle": self.mapping_vehicle,
            "lap1Count": len(self._lap1),
            "lap2Count": len(self._lap2),
            "lapsDone": self._laps_done,
            "lapsRequired": 2,
            "lapLen": self._lap_len or len(self._lap1),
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
        segments, path = build_geometry(raw)
        start_lines = [s["id"] for s in segments if s["startLine"]]
        return {
            "model": "official",
            "createdAt": time.time(),
            "segmentCount": len(segments),
            "partCount": int(self.part_count or len(raw) or 1),
            "turnSummary": turn_summary(segments),
            "startLineIndex": start_lines[0] if len(start_lines) == 1 else None,
            "segments": segments,
            "path": path,
            "draft": draft,
            "bounds": _map_bounds(path),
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
        """Reclasse les bouts (hors corrections manuelles) et redessine la map."""
        if not self.map or not self.map.get("segments"):
            raise RuntimeError("Aucune map à redessiner")
        self.map = self._rebuilt(self.map)
        self._save_map()
        self._emit({"type": "mapUpdated", "map": self.map})
        return {"ok": True, "map": self.map}

    def set_segment_turn(self, index: int, turn: str | None) -> dict[str, Any]:
        """Correction manuelle d'un bout : "straight" / "left" / "right", ou None = auto."""
        if not self.map or not self.map.get("segments"):
            raise RuntimeError("Aucune map chargée")
        if turn not in (None, "straight", "left", "right"):
            raise ValueError("turn doit valoir straight, left, right ou auto")
        segs = self.map["segments"]
        seg = segs[int(index) % len(segs)]
        if turn is None:
            seg.pop("turnLocked", None)
        else:
            seg["turn"] = turn
            seg["turnLocked"] = True
        self.map = self._rebuilt(self.map)
        self._save_map()
        self._emit({"type": "mapUpdated", "map": self.map})
        return {"ok": True, "map": self.map}

    def _progress_event(self, vehicle_id: str, sample: dict[str, Any], **extra: Any) -> dict[str, Any]:
        bout_id = int(sample.get("id", self.current_segment))
        evt: dict[str, Any] = {
            "type": "mappingProgress",
            "vehicleId": vehicle_id,
            "lap1Count": len(self._lap1),
            "lap2Count": len(self._lap2),
            "lapsDone": self._laps_done,
            "lapsRequired": 2,
            "lapLen": self._lap_len or len(self._lap1),
            "sample": sample,
            "segmentId": bout_id,
            "preview": self._map_from_raw(self._lap1, draft=True) if self._lap1 else None,
            "currentSegment": bout_id,
            "kept": True,
            "totalKept": len(self._lap1) + len(self._lap2),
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
        self._emit(
            {
                "type": "mappingStarted",
                "vehicleId": self.mapping_vehicle,
                "lapsRequired": 2,
                "partCount": self.part_count,
            }
        )
        return {"ok": True, "vehicleId": self.mapping_vehicle, "partCount": self.part_count, "mapping": True}

    def stop_mapping(self, finalize: bool = False) -> dict[str, Any]:
        self.mapping = False
        vid = self.mapping_vehicle
        self.mapping_vehicle = None
        if finalize and len(self._lap1) >= _MIN_SEGMENTS:
            self._finalize_map()
            self._emit({"type": "mappingStopped", "vehicleId": vid, "map": self.map})
            return {"ok": True, "map": self.map}
        # Stop map = tout effacer, reprendre à 0
        return self.clear_mapping(vehicle_id=vid)

    def _clear_session_data(self) -> None:
        """Efface map active + mesures. La bibliothèque courses/ et last_course.txt restent."""
        self._lap1 = []
        self._lap2 = []
        self._laps_done = 0
        self._lap_len = 0
        self._skip_first = False
        self._last_comparisons = None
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

    def on_wheel_distance(self, vehicle_id: str, left: float, right: float, ts: Any = None) -> None:
        vid_u = str(vehicle_id).upper()
        sample = {
            "left": float(left),
            "right": float(right),
            "turn": classify_turn(left, right),
            "length": segment_length(left, right),
            "ts": ts or time.time(),
        }
        self._emit(
            {
                "type": "wheelDistance",
                "vehicleId": vehicle_id,
                "left": sample["left"],
                "right": sample["right"],
                "turn": sample["turn"],
                "length": sample["length"],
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

    def _on_mapping_trait(self, vehicle_id: str, sample: dict[str, Any]) -> None:
        # 1ʳᵉ mesure ignorée (souvent MQTT retenu) — une seule fois
        if self._skip_first:
            self._skip_first = False
            self._emit({"type": "mappingSkippedFirst", "vehicleId": vehicle_id})
            return

        sample["maxSpeed"] = 700
        n_parts = int(self.part_count) if self.part_count else 0

        # ——— Tour 2 : exactement n mesures, puis fin ———
        if self._laps_done >= 1 and self._lap_len > 0:
            if len(self._lap2) < self._lap_len:
                self._record_lap2(vehicle_id, sample)
            return

        # ——— Tour 1 ———
        # partCount connu : exactement n bouts puis tour 2 (le cas « déjà n bouts » ne survient
        # que si partCount a été baissé pendant le mapping).
        if n_parts and len(self._lap1) >= n_parts:
            self._close_lap1(vehicle_id)
            self._record_lap2(vehicle_id, sample, lapClosed=True)
            return

        sample["id"] = len(self._lap1)
        self._lap1.append(dict(sample))
        self.current_segment = sample["id"]
        self._emit(
            self._progress_event(
                vehicle_id,
                sample,
                targetTotal=(n_parts * 2) if n_parts else None,
            )
        )
        if n_parts and len(self._lap1) >= n_parts:
            self._close_lap1(vehicle_id)
        elif not n_parts:
            # Auto : tour complet au 2e passage sur la ligne de départ. Le tour 1 est recadré
            # pour commencer juste après la ligne (bout 0) et finir sur la ligne.
            starts = [i for i, s in enumerate(self._lap1) if is_start_line(s)]
            if len(starts) >= 2 and len(self._lap1) - starts[0] - 1 >= _MIN_SEGMENTS:
                self._lap1 = [
                    {**s, "id": i} for i, s in enumerate(self._lap1[starts[0] + 1:])
                ]
                self.part_count = len(self._lap1)
                self._close_lap1(vehicle_id)
            elif len(self._lap1) >= _MAX_PARTS:
                self._close_lap1(vehicle_id)  # pas de ligne de départ vue : garde-fou

    def _close_lap1(self, vehicle_id: str) -> None:
        self._laps_done = 1
        self._lap_len = len(self._lap1)
        self._emit(
            {
                "type": "mappingLapClosed",
                "vehicleId": vehicle_id,
                "lap": 1,
                "lapLen": self._lap_len,
                "targetTotal": self._lap_len * 2,
            }
        )

    def _record_lap2(self, vehicle_id: str, sample: dict[str, Any], **extra: Any) -> None:
        """Enregistre un bout du tour 2 et le compare au même bout du tour 1."""
        bout_id = len(self._lap2)
        sample["id"] = bout_id
        expected = self._lap1[bout_id]
        self._lap2.append(dict(sample))
        self.current_segment = bout_id
        self._emit(
            self._progress_event(
                vehicle_id,
                sample,
                matched=samples_match(sample, expected),
                confidence=sample_confidence(sample, expected),
                expected={"left": expected["left"], "right": expected["right"]},
                targetTotal=self._lap_len * 2,
                **extra,
            )
        )
        if len(self._lap2) >= self._lap_len:
            self._complete_mapping(vehicle_id)

    def _on_race_trait(self, vehicle_id: str, sample: dict[str, Any]) -> None:
        segs = self.map["segments"] if self.map else []
        if not segs:
            return
        n = len(segs)
        # La mesure correspond au bout qu'on vient de parcourir (= current)
        finished_idx = self.current_segment % n
        # Recalage : le trait de la ligne de départ est unique → position certaine une fois par tour
        start_line = self.map.get("startLineIndex")
        resynced = False
        if start_line is not None and is_start_line(sample) and finished_idx != start_line:
            finished_idx = int(start_line) % n
            resynced = True
        expected = segs[finished_idx]
        matched = samples_match(sample, expected, ratio=_RACE_MATCH_RATIO)
        # Même si un peu bruité (jusqu'à ~1.3), on avance au bout suivant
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
                "resynced": resynced,
                "matchRatio": _RACE_MATCH_RATIO,
                "sample": {"left": sample["left"], "right": sample["right"]},
                "expected": {"left": expected.get("left"), "right": expected.get("right")},
                **self._race_settings(),
            }
        )

    def _complete_mapping(self, vehicle_id: str) -> None:
        """Fin des 2 tours (n×2 mesures) : finalise la map et émet mappingComplete."""
        self._laps_done = 2
        self.mapping = False
        completed_vid = self.mapping_vehicle or vehicle_id
        self.mapping_vehicle = None
        self._finalize_map()
        self._emit(
            {
                "type": "mappingComplete",
                "vehicleId": completed_vid,
                "map": self.map,
                "lapsDone": 2,
                "lapLen": self._lap_len,
                "totalKept": len(self._lap1) + len(self._lap2),
                "targetTotal": (self._lap_len * 2) if self._lap_len else None,
                "comparisons": self._last_comparisons,
            }
        )

    def _finalize_map(self) -> None:
        """Fusionne tour1+tour2 (moyenne), numérote les bouts, calcule la confiance."""
        if not self._lap1:
            return
        if not self.part_count:
            self.part_count = len(self._lap1)
        merged, comparisons = merge_lap_samples(self._lap1, self._lap2)
        self._last_comparisons = comparisons
        # Géométrie depuis les mesures fusionnées
        self.map = self._map_from_raw(merged, draft=False)
        # Réinjecter métadonnées de comparaison / numéros sur les segments géométrie
        for seg, src in zip(self.map.get("segments") or [], merged):
            for key in ("lap1", "lap2", "matched", "confidence"):
                seg[key] = src.get(key)

        def lap_dump(lap: list[dict[str, Any]]) -> list[dict[str, Any]]:
            return [
                {"id": s.get("id", i), "left": s["left"], "right": s["right"], "turn": s.get("turn")}
                for i, s in enumerate(lap)
            ]

        self.map["partCount"] = int(self.part_count)
        self.map["loopClosed"] = True
        self.map["comparisons"] = comparisons
        self.map["lap1"] = lap_dump(self._lap1)
        self.map["lap2"] = lap_dump(self._lap2)
        self.start_segment = 0
        self.current_segment = 0
        self._save_map()

"""
Alignement pondéré de séquences de traits (mini-édition, pas un SLAM complet).

Reconnaît match / substitution / insertion / suppression entre deux tours.
Les Track ID se répètent : ce n'est qu'un critère parmi d'autres (L/R, type).
"""

from __future__ import annotations

from typing import Any

# Coûts configurables (plus bas = meilleure correspondance pour un match).
_COST_GAP = 4.0
_COST_TRACK_MISMATCH = 3.0
_COST_TURN_MISMATCH = 2.5
_COST_LR_FAR = 2.0
_COST_KIND_MISMATCH = 2.0
_MATCH_BONUS_TRACK = -1.5
_MATCH_BONUS_TURN = -1.0


def _tid(s: dict[str, Any] | None) -> int | None:
    if not s:
        return None
    try:
        v = s.get("trackId")
        if v is None:
            return None
        tid = int(v)
        return tid if tid != 0 else None  # 0 = association ratée
    except (TypeError, ValueError):
        return None


def _turn(s: dict[str, Any] | None) -> str | None:
    if not s:
        return None
    t = s.get("turn")
    return str(t) if t else None


def _kind(s: dict[str, Any] | None) -> str | None:
    if not s:
        return None
    return s.get("pieceKind")


def _lr_distance(a: dict[str, Any], b: dict[str, Any]) -> float:
    """Distance normalisée 0..~2 entre deux L/R."""
    try:
        la, ra = abs(float(a["left"])), abs(float(a["right"]))
        lb, rb = abs(float(b["left"])), abs(float(b["right"]))
    except (KeyError, TypeError, ValueError):
        return 1.0

    def side(x: float, y: float) -> float:
        if abs(x - y) <= 3.0:
            return 0.0
        lo, hi = min(x, y), max(x, y)
        if lo <= 1e-6:
            return 1.0
        return min(2.0, (hi / lo) - 1.0)

    return (side(la, lb) + side(ra, rb)) / 2.0


def pair_cost(a: dict[str, Any] | None, b: dict[str, Any] | None) -> float:
    """Coût de faire correspondre a et b (ou gap si l'un est None)."""
    if a is None and b is None:
        return 0.0
    if a is None or b is None:
        return _COST_GAP
    cost = 0.0
    ta, tb = _tid(a), _tid(b)
    if ta is not None and tb is not None:
        if ta == tb:
            cost += _MATCH_BONUS_TRACK
        else:
            cost += _COST_TRACK_MISMATCH
    ka, kb = _kind(a), _kind(b)
    if ka and kb and ka != kb:
        cost += _COST_KIND_MISMATCH
    ua, ub = _turn(a), _turn(b)
    if ua and ub:
        if ua == ub:
            cost += _MATCH_BONUS_TURN
        elif {ua, ub} <= {"left", "right"} and ua != ub:
            cost += _COST_TURN_MISMATCH * 1.5
        elif "straight" in (ua, ub) and ua != ub:
            cost += _COST_TURN_MISMATCH
    lr = _lr_distance(a, b)
    cost += min(_COST_LR_FAR, lr * _COST_LR_FAR)
    return cost


def align_sequences(
    lap_a: list[dict[str, Any]],
    lap_b: list[dict[str, Any]],
) -> dict[str, Any]:
    """Needleman–Wunsch : retourne paires (ia|None, ib|None) et stats d'indels."""
    n, m = len(lap_a), len(lap_b)
    # dp[i][j] = coût aligner a[:i] avec b[:j]
    dp = [[0.0] * (m + 1) for _ in range(n + 1)]
    bt: list[list[str]] = [["H"] * (m + 1) for _ in range(n + 1)]
    for i in range(1, n + 1):
        dp[i][0] = i * _COST_GAP
        bt[i][0] = "U"  # gap in B
    for j in range(1, m + 1):
        dp[0][j] = j * _COST_GAP
        bt[0][j] = "L"  # gap in A

    for i in range(1, n + 1):
        for j in range(1, m + 1):
            diag = dp[i - 1][j - 1] + pair_cost(lap_a[i - 1], lap_b[j - 1])
            up = dp[i - 1][j] + _COST_GAP
            left = dp[i][j - 1] + _COST_GAP
            best = diag
            move = "D"
            if up < best:
                best, move = up, "U"
            if left < best:
                best, move = left, "L"
            dp[i][j] = best
            bt[i][j] = move

    pairs: list[tuple[int | None, int | None]] = []
    i, j = n, m
    inserts = deletes = matches = mismatches = 0
    while i > 0 or j > 0:
        move = bt[i][j] if i >= 0 and j >= 0 else ("U" if i > 0 else "L")
        if i > 0 and j > 0 and move == "D":
            pairs.append((i - 1, j - 1))
            ca = pair_cost(lap_a[i - 1], lap_b[j - 1])
            if ca <= 0.5:
                matches += 1
            else:
                mismatches += 1
            i -= 1
            j -= 1
        elif i > 0 and (j == 0 or move == "U"):
            pairs.append((i - 1, None))
            deletes += 1  # présent dans A, absent dans B
            i -= 1
        else:
            pairs.append((None, j - 1))
            inserts += 1  # présent dans B, absent dans A
            j -= 1
    pairs.reverse()
    return {
        "pairs": pairs,
        "cost": round(dp[n][m], 3),
        "matches": matches,
        "mismatches": mismatches,
        "deletesFromB": deletes,  # trous dans B (événements seulement dans A)
        "insertsInB": inserts,  # événements seulement dans B
        "lenA": n,
        "lenB": m,
        "alignedLen": len(pairs),
    }

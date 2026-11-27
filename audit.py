"""Model Auditor: log projections before each deadline and compare them with actual points.

The log is published with the site (data/projection_log.json) and carried over between builds,
like the signals snapshot. Each build:
  1. records next-gameweek xPts for every projected player (overwritten until the deadline passes)
  2. scores every finished gameweek in the log against FPL's live points
"""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List

POS = {1: "GKP", 2: "DEF", 3: "MID", 4: "FWD"}
BUCKETS = [(0, 2), (2, 4), (4, 6), (6, 99)]


def record(log: Dict[str, Any], gw: int, deadline: str, projections: Dict[int, float],
           gut_calls: List[Dict[str, Any]] = ()) -> None:
    """Store this gameweek's projections, as long as its deadline hasn't passed."""
    try:
        dl = datetime.fromisoformat(str(deadline).replace("Z", "+00:00"))
    except ValueError:
        return
    if datetime.now(timezone.utc) >= dl:
        return  # frozen: keep what was projected before the deadline
    log.setdefault("gameweeks", {})[str(gw)] = {
        "recorded_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "xpts": {str(k): round(v, 2) for k, v in projections.items()},
        "gut_calls": [dict(c) for c in gut_calls],
    }


def score(log: Dict[str, Any], bootstrap: Dict[str, Any], live: Callable[[int], Dict[str, Any]],
          squads: Dict[str, List[int]]) -> Dict[str, Any]:
    """Compare logged projections with actual points for finished gameweeks."""
    finished = {e["id"] for e in bootstrap.get("events") or [] if e.get("finished")}
    pos = {p["id"]: p["element_type"] for p in bootstrap.get("elements") or []}
    out = {"gameweeks": [], "by_position": {}, "calibration": [], "gut_calls": [], "note": ""}
    pairs_all: List[tuple] = []
    by_pos: Dict[int, List[tuple]] = defaultdict(list)
    for gw_s, entry in sorted((log.get("gameweeks") or {}).items(), key=lambda kv: int(kv[0])):
        gw = int(gw_s)
        if gw not in finished:
            continue
        try:
            actual = {e["id"]: e["stats"]["total_points"] for e in live(gw).get("elements") or []}
        except Exception:
            continue
        for c in entry.get("gut_calls") or []:
            pid = int(c.get("id", 0))
            if pid in actual and c.get("model_xpts") is not None:
                a, m = float(actual[pid]), float(c["model_xpts"])
                right = (a > m) if c.get("call") == "over" else (a < m)
                out["gut_calls"].append({"gw": gw, "name": c.get("name"), "call": c.get("call"), "model_xpts": m,
                                         "actual": int(a), "correct": right, "reason": c.get("reason", "")})
        pairs = [(float(x), float(actual.get(int(pid), 0))) for pid, x in entry["xpts"].items() if int(pid) in actual]
        if not pairs:
            continue
        for pid, x in entry["xpts"].items():
            if int(pid) in actual:
                by_pos[pos.get(int(pid), 0)].append((float(x), float(actual[int(pid)])))
        pairs_all += pairs
        n = len(pairs)
        mae = sum(abs(a - p) for p, a in pairs) / n
        bias = sum(a - p for p, a in pairs) / n
        top = sorted(entry["xpts"].items(), key=lambda kv: -kv[1])[:20]
        top_actual = sum(actual.get(int(pid), 0) for pid, _ in top) / max(len(top), 1)
        squad_rows = {}
        for tid, ids in squads.items():
            sq = [(entry["xpts"].get(str(i)), actual.get(i)) for i in ids if str(i) in entry["xpts"] and i in actual]
            if sq:
                squad_rows[tid] = {"projected": round(sum(p for p, _ in sq), 1), "actual": int(sum(a for _, a in sq))}
        out["gameweeks"].append({"gw": gw, "players": n, "mae": round(mae, 2), "bias": round(bias, 2),
                                 "top20_projected": round(sum(v for _, v in top) / max(len(top), 1), 2),
                                 "top20_actual": round(top_actual, 2), "squads": squad_rows})
    for p_id, pairs in by_pos.items():
        if pairs and p_id in POS:
            out["by_position"][POS[p_id]] = {
                "players": len(pairs),
                "mae": round(sum(abs(a - p) for p, a in pairs) / len(pairs), 2),
                "bias": round(sum(a - p for p, a in pairs) / len(pairs), 2),
            }
    for lo, hi in BUCKETS:
        b = [(p, a) for p, a in pairs_all if lo <= p < hi]
        if b:
            out["calibration"].append({"band": f"{lo}–{hi if hi < 99 else '+'}", "players": len(b),
                                       "projected": round(sum(p for p, _ in b) / len(b), 2),
                                       "actual": round(sum(a for _, a in b) / len(b), 2)})
    if out["gut_calls"]:
        n = len(out["gut_calls"])
        out["gut_record"] = {"calls": n, "correct": sum(1 for c in out["gut_calls"] if c["correct"]),
                             "rate": round(sum(1 for c in out["gut_calls"] if c["correct"]) / n, 2)}
    if not out["gameweeks"]:
        out["note"] = "No finished gameweeks in the log yet. The first audit appears after the next gameweek is played."
    return out

#!/usr/bin/env python3
"""Backtest: what would the model have recommended in past gameweeks, and what actually happened?

For each gameweek g, the model only sees what was known before g's deadline:
  * player stats rebuilt from per-match history up to g-1 (FPL element-summary)
  * status, chance of playing, price, ownership, form, set-piece order and FPL's own ep_next from
    FPL-Core-Insights' end-of-GW(g-1) snapshot
  * results, team xG and midweek games only from before g
It does NOT see press-conference news or the team-news briefing (no historical record), so this
tests the core model alone.

Compared against: FPL's own expected points (ep_next) and plain points per game.

Usage: python3 backtest.py --team 633619 [--from 3] [--to 11] [--out backtest.json]
"""
from __future__ import annotations

import argparse
import copy
import json
import math
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from typing import Any, Dict, List

import core_insights
import fpl_engine as fe
import server

SNAP_FIELDS = ["status", "chance_of_playing_next_round", "now_cost", "selected_by_percent", "form",
               "points_per_game", "ep_next", "transfers_in_event", "transfers_out_event", "cost_change_start",
               "penalties_order", "direct_freekicks_order", "corners_and_indirect_freekicks_order"]
SUM_FIELDS = {"minutes": "minutes", "starts": "starts", "expected_goals": "expected_goals",
              "expected_assists": "expected_assists", "bonus": "bonus", "saves": "saves",
              "yellow_cards": "yellow_cards", "defensive_contribution": "defensive_contribution",
              "total_points": "total_points", "goals_scored": "goals_scored", "assists": "assists",
              "expected_goals_conceded": "expected_goals_conceded"}


def _f(x: Any) -> float:
    try:
        return float(x) if x not in (None, "") else 0.0
    except (TypeError, ValueError):
        return 0.0


def corr(a: List[float], b: List[float]) -> float:
    n = len(a)
    if n < 3:
        return 0.0
    ma, mb = sum(a) / n, sum(b) / n
    va = sum((x - ma) ** 2 for x in a)
    vb = sum((y - mb) ** 2 for y in b)
    if va <= 0 or vb <= 0:
        return 0.0
    return sum((x - ma) * (y - mb) for x, y in zip(a, b)) / math.sqrt(va * vb)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--team", type=int, default=633619)
    ap.add_argument("--from", dest="start", type=int, default=3)
    ap.add_argument("--to", dest="end", type=int, default=0)
    ap.add_argument("--out", default="")
    args = ap.parse_args()

    boot = server.fpl_get("/bootstrap-static/")
    fixtures_now = server.fpl_get("/fixtures/")
    finished = [e["id"] for e in boot["events"] if e.get("finished")]
    end = args.end or max(finished)
    season = core_insights.season_folder(boot)
    core_full = core_insights.load(boot)
    elements_now = {p["id"]: p for p in boot["elements"]}
    deadlines = {e["id"]: e["deadline_time"] for e in boot["events"]}

    print(f"Fetching match history for {len(elements_now)} players…", file=sys.stderr)
    with ThreadPoolExecutor(max_workers=8) as pool:
        hist = dict(zip(elements_now, pool.map(
            lambda pid: server.fpl_get(f"/element-summary/{pid}/", ttl=3600).get("history") or [], elements_now)))

    transfers = server.fpl_get(f"/entry/{args.team}/transfers/")
    history = {h["event"]: h for h in server.fpl_get(f"/entry/{args.team}/history/")["current"]}

    def actual_points(pid: int, g: int) -> int:
        return sum(int(h["total_points"]) for h in hist[pid] if h["round"] == g)

    rows = []
    totals = {"captain_model": 0, "captain_you": 0, "xi_model": 0, "xi_you": 0, "gws": 0}
    calib = {"model": [], "ep_next": [], "ppg": []}
    for g in range(max(2, args.start), end + 1):
        snap = core_insights._get_csv(f"{season}/By Gameweek/GW{g - 1}/playerstats.csv")
        if not snap:
            print(f"GW{g}: no snapshot for GW{g - 1}, skipped", file=sys.stderr)
            continue
        snap_by = {int(r["id"]): r for r in snap}

        # ---- the world as it looked before GW g's deadline
        b = copy.deepcopy({k: v for k, v in boot.items() if k != "elements"})
        for e in b["events"]:
            e["finished"] = e["id"] < g
            e["is_current"] = e["id"] == g - 1
            e["is_next"] = e["id"] == g
            e["is_previous"] = e["id"] == g - 2
        elems = []
        for pid, p in elements_now.items():
            if pid not in snap_by:
                continue
            q = {k: p.get(k) for k in ("id", "web_name", "first_name", "second_name", "team", "element_type")}
            s = snap_by[pid]
            for k in SNAP_FIELDS:
                v = s.get(k)
                q[k] = None if v in ("", None) else v
            for k in ("now_cost", "transfers_in_event", "transfers_out_event", "cost_change_start"):
                q[k] = int(_f(q.get(k)))
            if q.get("chance_of_playing_next_round") is not None:
                q["chance_of_playing_next_round"] = int(_f(q["chance_of_playing_next_round"]))
            past = [h for h in hist[pid] if h["round"] < g]
            for k, src in SUM_FIELDS.items():
                q[k] = sum(_f(h.get(src)) for h in past)
                if k in ("expected_goals", "expected_assists", "expected_goals_conceded"):
                    q[k] = f"{q[k]:.2f}"
            q["news"] = ""
            elems.append(q)
        b["elements"] = elems
        fx_g = copy.deepcopy(fixtures_now)
        for f in fx_g:
            if (f.get("event") or 99) >= g:
                f["finished"] = False
                f["finished_provisional"] = False
                f["team_h_score"] = None
                f["team_a_score"] = None
        dl = deadlines[g]
        core_g = {
            "team_matches": {t: [m for m in ms if m["gw"] < g] for t, ms in core_full["team_matches"].items()},
            "player_matches": {p: [m for m in ms if m["gw"] < g] for p, ms in core_full["player_matches"].items()},
            "euro": {t: [k for k in ks if k and k < dl[:19]] for t, ks in (core_full.get("euro") or {}).items()},
        }
        fxi = fe.FixtureIndex(fx_g)
        horizon = [x for x in range(g, g + 5) if x <= 38]
        proj = fe.Projector(b, fxi, horizon, {}, core_g)
        xp = proj.xpts
        pos = {q["id"]: q["element_type"] for q in elems}

        # ---- calibration over everyone who played a part
        for q in elems:
            pid = q["id"]
            if _f(q["minutes"]) <= 0 and actual_points(pid, g) == 0:
                continue
            a = actual_points(pid, g)
            calib["model"].append((xp[pid][0], a))
            calib["ep_next"].append((_f(q.get("ep_next")), a))
            calib["ppg"].append((_f(q.get("points_per_game")), a))

        # ---- your squad and decisions that week
        try:
            picks = server.fpl_get(f"/entry/{args.team}/event/{g}/picks/", ttl=86400)
        except RuntimeError:
            continue
        squad = [p["element"] for p in picks["picks"] if p["element"] in xp]
        your_xi = [p["element"] for p in picks["picks"] if p["position"] <= 11]
        your_cap = next((p["element"] for p in picks["picks"] if p.get("is_captain")), None)
        pts0 = {i: xp[i][0] for i in squad}
        best = fe.best_xi(squad, pos, pts0)
        model_cap = best["captain"]
        act = {i: actual_points(i, g) for i in squad}
        cap_model_pts = act.get(model_cap, 0)
        cap_you_pts = act.get(your_cap, 0)
        xi_model = sum(act[i] for i in best["xi"]) + cap_model_pts
        xi_you = sum(act.get(i, 0) for i in your_xi) + cap_you_pts

        # Transfers you made for GW g vs the model's best single transfer from your previous squad.
        your_moves = [t for t in transfers if t.get("event") == g]
        made = [(elements_now[t["element_out"]]["web_name"], elements_now[t["element_in"]]["web_name"],
                 sum(actual_points(t["element_in"], x) - actual_points(t["element_out"], x) for x in range(g, min(g + 3, end + 1))))
                for t in your_moves if t["element_in"] in elements_now and t["element_out"] in elements_now]
        model_move = None
        prev = None
        try:
            prev = server.fpl_get(f"/entry/{args.team}/event/{g - 1}/picks/", ttl=86400) if g > 1 else None
        except RuntimeError:
            prev = None
        if prev:
            prev_squad = [p["element"] for p in prev["picks"] if p["element"] in xp]
            bank = int(_f((history.get(g - 1) or {}).get("bank")))
            h3 = {i: sum(xp[i][:3]) for i in xp}
            clubs = {}
            for i in prev_squad:
                clubs[elements_now[i]["team"]] = clubs.get(elements_now[i]["team"], 0) + 1
            best_mv = None
            prev_xi = [p["element"] for p in prev["picks"] if p["position"] <= 11]
            fodder = {i for i in prev_squad if pos.get(i) == 1 and i not in prev_xi
                      and int(_f(snap_by.get(i, {}).get("now_cost"))) <= fe.FODDER_GK_MAX}
            for o in prev_squad:
                if o in fodder:
                    continue  # a non-playing backup keeper is kept on purpose
                budget = bank + int(_f(snap_by[o]["now_cost"])) if o in snap_by else 0
                for q in elems:
                    i = q["id"]
                    if i in prev_squad or pos[i] != pos[o] or q["now_cost"] > budget:
                        continue
                    if (q.get("status") or "a") not in ("a",) and _f(q.get("chance_of_playing_next_round")) < 75:
                        continue
                    t_in = elements_now[i]["team"]
                    if t_in != elements_now[o]["team"] and clubs.get(t_in, 0) >= 3:
                        continue
                    gain = h3[i] - h3[o]
                    if best_mv is None or gain > best_mv[0]:
                        best_mv = (gain, o, i)
            if best_mv and best_mv[0] > 1.0:
                _, o, i = best_mv
                model_move = (elements_now[o]["web_name"], elements_now[i]["web_name"], round(best_mv[0], 1),
                              sum(actual_points(i, x) - actual_points(o, x) for x in range(g, min(g + 3, end + 1))))

        totals["captain_model_xpts"] = totals.get("captain_model_xpts", 0) + pts0.get(model_cap, 0) * 2
        totals["captain_you_xpts"] = totals.get("captain_you_xpts", 0) + pts0.get(your_cap, 0) * 2
        xi_you_x = sum(pts0.get(i, 0) for i in your_xi) + pts0.get(your_cap, 0)
        totals["xi_model_xpts"] = totals.get("xi_model_xpts", 0) + best["with_captain"]
        totals["xi_you_xpts"] = totals.get("xi_you_xpts", 0) + xi_you_x
        totals["captain_model"] += cap_model_pts * 2
        totals["captain_you"] += cap_you_pts * 2
        totals["xi_model"] += xi_model
        totals["xi_you"] += xi_you
        totals["gws"] += 1
        rows.append({
            "gw": g,
            "your_points": int(_f((history.get(g) or {}).get("points"))),
            "captain_you": elements_now[your_cap]["web_name"] if your_cap else None, "captain_you_pts": cap_you_pts * 2,
            "captain_model": elements_now[model_cap]["web_name"] if model_cap else None, "captain_model_pts": cap_model_pts * 2,
            "captain_model_xpts": round(pts0.get(model_cap, 0), 2),
            "captain_you_xpts": round(pts0.get(your_cap, 0), 2) if your_cap else None,
            "xi_you_xpts": round(xi_you_x, 1), "xi_model_xpts": round(best["with_captain"], 1),
            "xi_you": xi_you, "xi_model": xi_model,
            "your_transfers": [{"out": o, "in": i, "gain_3gw": gn} for o, i, gn in made],
            "model_transfer": ({"out": model_move[0], "in": model_move[1], "projected_3gw": model_move[2],
                                "actual_gain_3gw": model_move[3]} if model_move else None),
        })

    def summary(pairs):
        if not pairs:
            return {}
        p = [x for x, _ in pairs]
        a = [y for _, y in pairs]
        top = sorted(pairs, key=lambda t: -t[0])[: max(20, len(pairs) // 50)]
        return {"players": len(pairs), "mae": round(sum(abs(x - y) for x, y in pairs) / len(pairs), 2),
                "bias": round(sum(y - x for x, y in pairs) / len(pairs), 2), "correlation": round(corr(p, a), 3),
                "top_projected_avg_actual": round(sum(y for _, y in top) / len(top), 2)}

    result = {"team": args.team, "gameweeks": rows, "totals": totals,
              "projection_quality": {k: summary(v) for k, v in calib.items()},
              "generated": datetime.now(timezone.utc).isoformat(timespec="seconds"),
              "note": "Core model only: no press-conference news or briefings existed for past weeks."}
    out = json.dumps(result, indent=1)
    if args.out:
        with open(args.out, "w", encoding="utf-8") as fh:
            fh.write(out)
    print(out)
    return 0


if __name__ == "__main__":
    sys.exit(main())

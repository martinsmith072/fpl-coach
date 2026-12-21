#!/usr/bin/env python3
"""Replay the panel on past gameweeks, using only what was known before each deadline.

What this can test: a fixed, mechanical stand-in for each member (rules below, written before seeing any result).
What it can't: press conferences, fan views and judgement. No record of those exists for past weeks, and asking for an
opinion now about a week whose result is known would be hindsight, so the Scout here is minutes and form only.

  bookie      projections with team strength taken wholly from bookmaker odds (this round's pre-match prices)
  analyst     projections from chances created only, next 3 gameweeks
  scout       sells the squad player with fewest recent minutes for the best form among ever-present starters
  planner     half model, half odds, next 5 gameweeks
  contrarian  best move that sells and buys someone different from the most popular pick
  chair       the most popular pick; a tie goes to the planner

Transfers: one a week from the squad really owned, judged by points added to the best XI over the next 3 gameweeks,
against making no transfer. "random" is the average of legal swaps for a regular starter, the bar to beat.
Captains: from the squad really owned that week.

Buying rules are also compared across all players, which is a far bigger sample than one squad's transfers.

Usage: python3 panel_backtest.py [--team 633619] [--from 3] [--to 16]
"""
from __future__ import annotations

import argparse
import copy
import random
import statistics
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Dict, List, Optional, Tuple

import core_insights
import fpl_engine as fe
import market as mk
import server
from backtest import SNAP_FIELDS, SUM_FIELDS, _f

MEMBERS = ("bookie", "analyst", "scout", "planner", "contrarian", "chair")
WINDOW = 3
Move = Optional[Tuple[int, int]]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--team", type=int, default=633619)
    ap.add_argument("--from", dest="start", type=int, default=3)
    ap.add_argument("--to", dest="end", type=int, default=0)
    a = ap.parse_args()
    boot, fixtures = server.fpl_get("/bootstrap-static/"), server.fpl_get("/fixtures/")
    end = a.end or max(e["id"] for e in boot["events"] if e["finished"])
    now = {p["id"]: p for p in boot["elements"]}
    name = {i: p["web_name"] for i, p in now.items()}
    deadline = {e["id"]: e["deadline_time"] for e in boot["events"]}
    core, season, odds = core_insights.load(boot), core_insights.season_folder(boot), mk.load(boot)
    ids = {mk.NAMES.get(t["name"], t["name"]): t["id"] for t in boot["teams"]}
    import csv
    import io
    pre = {}  # pre-match (not closing) prices: closing ones include line-ups announced after the deadline
    for r in csv.DictReader(io.StringIO(mk._get(f"mmz4281/{mk._season_code(boot)}/E0.csv") or "")):
        g = mk.implied_goals(r, closing=False)
        if g:
            pre[(ids.get(r["HomeTeam"]), ids.get(r["AwayTeam"]))] = g
    with ThreadPoolExecutor(8) as pool:
        hist = dict(zip(now, pool.map(lambda i: server.fpl_get(f"/element-summary/{i}/", ttl=3600).get("history") or [], now)))
    pts: Dict[Tuple[int, int], int] = Counter()
    mins: Dict[Tuple[int, int], int] = Counter()
    for i, hs in hist.items():
        for h in hs:
            pts[i, h["round"]] += h["total_points"]
            mins[i, h["round"]] += h["minutes"]
    picks = {g: server.fpl_get(f"/entry/{a.team}/event/{g}/picks/", ttl=86400) for g in range(a.start - 1, end + 1)}
    bank = {h["event"]: h["bank"] for h in server.fpl_get(f"/entry/{a.team}/history/")["current"]}
    moves: Dict[str, List[float]] = {m: [] for m in MEMBERS + ("random",)}
    caps: Dict[str, List[int]] = {m: [] for m in MEMBERS + ("you",)}
    agree, rng = [], random.Random(1)
    buys: Dict[str, List[float]] = {}  # rule -> one average per gameweek

    for g in range(a.start, end + 1):
        snap = {int(r["id"]): r for r in core_insights._get_csv(f"{season}/By Gameweek/GW{g - 1}/playerstats.csv") or []}
        if not snap:
            print(f"GW{g}: no snapshot, skipped")
            continue
        b = copy.deepcopy({k: v for k, v in boot.items() if k != "elements"})
        for e in b["events"]:
            e.update(finished=e["id"] < g, is_current=e["id"] == g - 1, is_next=e["id"] == g, is_previous=e["id"] == g - 2)
        b["elements"] = []
        for i, p in now.items():
            if i not in snap:
                continue
            q = {k: p.get(k) for k in ("id", "web_name", "first_name", "second_name", "team", "element_type")}
            q.update({k: (snap[i].get(k) or None) for k in SNAP_FIELDS})
            for k in ("now_cost", "transfers_in_event", "transfers_out_event", "cost_change_start"):
                q[k] = int(_f(q[k]))
            if q["chance_of_playing_next_round"] is not None:
                q["chance_of_playing_next_round"] = int(_f(q["chance_of_playing_next_round"]))
            q.update({k: sum(_f(h.get(s)) for h in hist[i] if h["round"] < g) for k, s in SUM_FIELDS.items()}, news="")
            b["elements"].append(q)
        el = {q["id"]: q for q in b["elements"]}
        pos = {i: q["element_type"] for i, q in el.items()}
        fx = copy.deepcopy(fixtures)
        for f in fx:
            if (f.get("event") or 99) >= g:
                f.update(finished=False, finished_provisional=False, team_h_score=None, team_a_score=None)
        past = {k: {i: [m for m in ms if m["gw"] < g] for i, ms in core[k].items()} for k in ("team_matches", "player_matches")}
        past["euro"] = {t: [k for k in ks if k and k < deadline[g][:19]] for t, ks in core["euro"].items()}
        mkt = {"ratings": mk.ratings(odds, before=deadline[g][:10]),
               "upcoming": {(f["team_h"], f["team_a"]): pre[f["team_h"], f["team_a"]] for f in fx
                            if f.get("event") == g and (f["team_h"], f["team_a"]) in pre}}

        def project(weight: float) -> Dict[int, List[float]]:
            keep, fe.MARKET_WEIGHT = fe.MARKET_WEIGHT, weight
            try:
                return fe.Projector(b, fe.FixtureIndex(fx), [x for x in range(g, g + 5) if x <= 38], {}, past,
                                    market=mkt if weight else None).xpts
            finally:
                fe.MARKET_WEIGHT = keep
        view = {"analyst": project(0.0), "bookie": project(1.0), "planner": project(0.5)}
        base = view["planner"]
        recent = {i: [mins[i, x] for x in range(max(1, g - 4), g)] for i in el}
        regular = {i for i in el if min(recent[i]) >= 60 and (el[i]["status"] or "a") == "a"}

        # ---- buying rules on every player, not just this squad: top 3 per position and price band
        if g + WINDOW - 1 <= end:
            def rank(f: Dict[int, float], ids_: List[int]) -> Dict[int, float]:
                return {i: n / len(ids_) for n, i in enumerate(sorted(ids_, key=lambda i: f[i]))}
            form = {i: _f(el[i]["form"]) for i in el}
            week: Dict[str, List[float]] = {}
            for ps in (2, 3, 4):
                for lo, hi in ((0, 50), (51, 65), (66, 999)):
                    fit = [i for i in el if pos[i] == ps and lo <= el[i]["now_cost"] <= hi and (el[i]["status"] or "a") == "a"]
                    reg = [i for i in fit if i in regular]
                    if len(reg) < 6:
                        continue
                    pr, fr = rank({i: sum(base[i][:3]) for i in reg}, reg), rank(form, reg)
                    rules = {"projection, anyone fit": (fit, lambda i: sum(base[i][:3])),
                             "projection, regulars": (reg, lambda i: pr[i]),
                             "  odds only, regulars": (reg, lambda i: sum(view["bookie"][i][:3])),
                             "  xG only, regulars": (reg, lambda i: sum(view["analyst"][i][:3])),
                             "form, regulars": (reg, lambda i: fr[i]),
                             "half form, half projection": (reg, lambda i: pr[i] + fr[i]),
                             "average regular": (reg, None)}
                    for r, (group, key) in rules.items():
                        chosen = sorted(group, key=key, reverse=True)[:3] if key else group
                        week.setdefault(r, []).append(statistics.mean(sum(pts[i, g + k] for k in range(WINDOW)) for i in chosen))
            for r, v in week.items():
                buys.setdefault(r, []).append(statistics.mean(v))

        # ---- captain, from the squad really owned in GW g
        own = [p["element"] for p in picks[g]["picks"] if p["element"] in el]
        cap = {m: max(own, key=lambda i: view[m][i][0]) for m in view}
        cap["scout"] = max([i for i in own if i in regular] or own, key=lambda i: _f(el[i]["form"]))
        top = Counter(cap.values()).most_common(1)[0][0]
        cap["contrarian"] = max((i for i in own if i != top), key=lambda i: base[i][0])
        votes = Counter(cap.values()).most_common()
        cap["chair"] = votes[0][0] if len(votes) == 1 or votes[0][1] > votes[1][1] else cap["planner"]
        cap["you"] = next(p["element"] for p in picks[g]["picks"] if p["is_captain"])
        for m, i in cap.items():
            caps[m].append(pts[i, g])

        # ---- transfer, from the squad owned after GW g-1
        line = f"GW{g:<2} captain: " + ", ".join(f"{m} {name[i]} {pts[i, g]}" for m, i in cap.items())
        if g + WINDOW - 1 <= end:
            sq = [p["element"] for p in picks[g - 1]["picks"] if p["element"] in el]
            clubs = Counter(el[i]["team"] for i in sq)
            legal = [(o, i) for o in sq for i in el if i not in sq and pos[i] == pos[o]
                     and el[i]["now_cost"] <= el[o]["now_cost"] + bank[g - 1] and (el[i]["status"] or "a") == "a"
                     and clubs[el[i]["team"]] - (el[o]["team"] == el[i]["team"]) < 3]

            def real(mv: Move) -> float:
                """Points the best XI (picked on what was projected at the time) really scored, less the unchanged squad's."""
                def total(s: List[int]) -> int:
                    return sum(sum(pts[i, g + k] for i in fe.best_xi(s, pos, {i: base[i][k] for i in s})["xi"]) for k in range(WINDOW))
                return 0.0 if not mv else total([mv[1] if x == mv[0] else x for x in sq]) - total(sq)

            def best(m: str, n: int, ban: Move = None) -> Move:
                x = view[m]
                was = fe.squad_value(sq, pos, x, n)
                short = sorted((mv for mv in legal if not ban or (mv[0] != ban[0] and mv[1] != ban[1])),
                               key=lambda mv: sum(x[mv[0]][:n]) - sum(x[mv[1]][:n]))[:150]
                got = max(((fe.squad_value([mv[1] if y == mv[0] else y for y in sq], pos, x, n) - was, mv) for mv in short), default=(0, None))
                return got[1] if got[0] > 1.0 else None
            mv: Dict[str, Move] = {"bookie": best("bookie", 3), "analyst": best("analyst", 3), "planner": best("planner", 5)}
            outs = [o for o in sq if pos[o] != 1]
            mv["scout"] = None
            for o in sorted(outs, key=lambda o: sum(recent[o])):
                ins = [i for oo, i in legal if oo == o and i in regular]
                if ins:
                    mv["scout"] = (o, max(ins, key=lambda i: _f(el[i]["form"])))
                    break
            popular = Counter(v for v in mv.values()).most_common(1)[0][0]
            mv["contrarian"] = best("planner", 5, ban=popular)
            v = Counter(mv.values()).most_common()
            agree.append(v[0][1])
            mv["chair"] = v[0][0] if len(v) == 1 or v[0][1] > v[1][1] else mv["planner"]
            for m in MEMBERS:
                moves[m].append(real(mv[m]))
            pool_ = [x for x in legal if x[1] in regular]
            moves["random"].append(statistics.mean(real(x) for x in rng.sample(pool_, min(150, len(pool_)))))
            line += "\n     transfer: " + "; ".join(f"{m} " + (f"{name[x[0]]}>{name[x[1]]}" if x else "hold") + f" {real(x):+.0f}" for m, x in mv.items())
        print(line)

    print(f"\nTRANSFERS, points added over {WINDOW} gameweeks\n{'':11} calls total  avg  spread  won-lost")
    for m, v in moves.items():
        if v:
            print(f"{m:11} {len(v):5} {sum(v):+5.0f} {statistics.mean(v):+5.1f} {statistics.pstdev(v):6.1f}   {sum(x > 0 for x in v)}-{sum(x < 0 for x in v)}")
    ref = buys["projection, regulars"]
    print(f"\nBUYING RULES, all players: average points over {WINDOW} gameweeks for each rule's top 3 per position and price band")
    for r, v in buys.items():
        d = [x - y for x, y in zip(v, ref)]
        se = statistics.stdev(d) / len(d) ** 0.5 if any(d) else 0
        half = len(v) // 2
        print(f"{r:28} {statistics.mean(v):5.2f}  vs projection {statistics.mean(d):+.2f} (standard error {se:.2f})"
              f"  first half {statistics.mean(v[:half]):.2f}, second {statistics.mean(v[half:]):.2f}")
    print("\nLargest number of the five agreeing each week:", agree)
    print("\nCAPTAINS, points before doubling\n" + "\n".join(f"{m:11} {sum(v):4} over {len(v)}" for m, v in caps.items()))
    return 0


if __name__ == "__main__":
    sys.exit(main())

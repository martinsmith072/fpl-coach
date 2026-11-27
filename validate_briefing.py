#!/usr/bin/env python3
"""Check team_news.json before it is committed. Exit code 1 and a list of problems if invalid."""
from __future__ import annotations

import json
import sys

import server


def main(path: str) -> int:
    problems = []
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError) as exc:
        print(f"Cannot read {path}: {exc}")
        return 1
    bootstrap = server.fpl_get("/bootstrap-static/")
    nxt = next((e for e in bootstrap["events"] if e.get("is_next")), None)
    ids = {p["id"]: p["web_name"] for p in bootstrap["elements"]}
    if not nxt or data.get("gameweek") != nxt["id"]:
        problems.append(f"gameweek should be {nxt['id'] if nxt else '?'}, got {data.get('gameweek')}")
    for key in ("generated_at", "summary", "players"):
        if key not in data:
            problems.append(f"missing '{key}'")
    for i, p in enumerate(data.get("players") or []):
        where = f"players[{i}]"
        if p.get("id") not in ids:
            problems.append(f"{where}: unknown FPL id {p.get('id')}")
        elif p.get("name") and p["name"] != ids[p["id"]]:
            problems.append(f"{where}: id {p['id']} is {ids[p['id']]}, not {p['name']}")
        sc = p.get("start_chance")
        if sc is not None and not (isinstance(sc, (int, float)) and 0 <= sc <= 100):
            problems.append(f"{where}: start_chance must be 0-100 or null")
        if p.get("confidence") not in ("high", "medium", "low"):
            problems.append(f"{where}: confidence must be high, medium or low")
        o = p.get("outlook")
        if o is not None and not (isinstance(o, (int, float)) and -2 <= o <= 2):
            problems.append(f"{where}: outlook must be -2 to 2")
        if not p.get("verdict"):
            problems.append(f"{where}: missing verdict")
        for s in p.get("sources") or []:
            if s.get("link") and not str(s["link"]).startswith("http"):
                problems.append(f"{where}: bad source link {s['link']}")
    shorts = {t["short_name"] for t in bootstrap["teams"]}
    for i, t in enumerate(data.get("teams") or []):
        if t.get("team") not in shorts:
            problems.append(f"teams[{i}]: unknown club '{t.get('team')}' (use FPL short names like LIV)")
        o = t.get("outlook")
        if o is not None and not (isinstance(o, (int, float)) and -2 <= o <= 2):
            problems.append(f"teams[{i}]: outlook must be -2 to 2")
    roles_needed = ("analyst", "fixture_planner", "risk_manager", "captain_specialist", "template_watcher",
                    "chaos_agent", "scout", "set_piece_expert", "sentinel", "architect", "model_auditor")
    for tid, panel in (data.get("panel") or {}).items():
        if not str(tid).isdigit():
            problems.append(f"panel: keys must be FPL team IDs, got '{tid}'")
            continue
        if "roles" in panel:  # full decision engine
            for role in roles_needed:
                r = (panel.get("roles") or {}).get(role)
                if not isinstance(r, dict) or not r.get("recommendation"):
                    problems.append(f"panel[{tid}].roles.{role}: missing or has no recommendation")
                    continue
                c = r.get("confidence")
                if not (isinstance(c, (int, float)) and 0 <= c <= 100):
                    problems.append(f"panel[{tid}].roles.{role}: confidence must be 0-100")
            pipe = panel.get("pipeline") or {}
            for step in ("model", "news", "objective", "sanity"):
                if not pipe.get(step):
                    problems.append(f"panel[{tid}].pipeline: missing '{step}'")
        chair = panel.get("chair") or {}
        for key in ("summary", "verdict", "confidence"):
            if chair.get(key) in (None, ""):
                problems.append(f"panel[{tid}].chair: missing '{key}'")
        if chair.get("verdict") not in (None, "act", "wait", "avoid"):
            problems.append(f"panel[{tid}].chair.verdict must be act, wait or avoid")
        plan = panel.get("season_plan")
        if plan is not None:
            for w in plan.get("watchlist") or []:
                if w.get("id") not in ids:
                    problems.append(f"panel[{tid}].season_plan.watchlist: unknown FPL id {w.get('id')}")
    for i, c in enumerate(data.get("gut_calls") or []):
        if c.get("id") not in ids:
            problems.append(f"gut_calls[{i}]: unknown FPL id {c.get('id')}")
        if c.get("call") not in ("over", "under"):
            problems.append(f"gut_calls[{i}]: call must be 'over' or 'under'")
        if not isinstance(c.get("model_xpts"), (int, float)):
            problems.append(f"gut_calls[{i}]: model_xpts must be a number")
    cap = data.get("captain")
    if cap is not None and not (isinstance(cap, dict) and cap.get("pick")):
        problems.append("captain must be an object with a 'pick'")
    if problems:
        print("Problems:\n- " + "\n- ".join(problems))
        return 1
    print(f"OK: GW{data['gameweek']}, {len(data.get('players') or [])} players.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else "team_news.json"))

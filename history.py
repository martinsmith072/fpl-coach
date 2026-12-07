"""Premier League head-to-head history, for context on each fixture.

Results since 2000/01 come from the public football-datasets mirror on GitHub (a copy of
football-data.co.uk results); the current season comes from FPL's own fixtures.

What the data says about using it (tested over 5,600 matches since 2008, see MODEL_CHANGELOG.md):
- How a team did in past meetings, beyond what team strength explained, does not predict the next
  meeting (correlation 0.01). So head-to-head records are shown as context, not added to projections.
- Derbies really are tighter: they deliver about two-thirds of the margin team strength predicts.
  That is used, through DERBY_DAMPING in fpl_engine.py.
"""
from __future__ import annotations

import csv
import io
import json
import os
import time
import urllib.request
from typing import Any, Dict, List, Optional, Tuple

URL = "https://raw.githubusercontent.com/datasets/football-datasets/main/datasets/premier-league/season-{}.csv"
FIRST_SEASON = 2000
CACHE = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".cache", "history")
UA = "Mozilla/5.0 (FPL Coach)"
# FPL team names that differ from the dataset's names.
NAMES = {"Man Utd": "Man United", "Spurs": "Tottenham", "Coventry City": "Coventry", "Hull City": "Hull",
         "Ipswich Town": "Ipswich", "Leeds United": "Leeds", "Luton Town": "Luton", "Sheffield Utd": "Sheffield United"}

Match = Tuple[str, str, str, int, int]  # date, home, away, home goals, away goals


def _season_csv(start_year: int) -> Optional[str]:
    code = f"{start_year % 100:02d}{(start_year + 1) % 100:02d}"
    path = os.path.join(CACHE, f"{code}.csv")
    if os.path.exists(path):
        with open(path, encoding="utf-8") as fh:
            return fh.read()
    try:
        req = urllib.request.Request(URL.format(code), headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=20) as resp:
            text = resp.read().decode("utf-8", errors="ignore")
    except Exception:
        return None
    os.makedirs(CACHE, exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)
    return text


def load(bootstrap: Dict[str, Any], fixtures: List[Dict[str, Any]]) -> List[Match]:
    """All Premier League results we can find, oldest first. Missing seasons are skipped."""
    first_deadline = min((e.get("deadline_time") or "9999") for e in bootstrap.get("events", []))
    this_season = int(first_deadline[:4]) if first_deadline[:4].isdigit() else time.gmtime().tm_year
    matches: List[Match] = []
    for y in range(FIRST_SEASON, this_season):
        text = _season_csv(y)
        if not text:
            continue
        for r in csv.DictReader(io.StringIO(text)):
            try:
                matches.append((r["Date"], r["HomeTeam"], r["AwayTeam"], int(r["FTHG"]), int(r["FTAG"])))
            except (KeyError, ValueError):
                continue
    names = {t["id"]: NAMES.get(t["name"], t["name"]) for t in bootstrap.get("teams", [])}
    for f in fixtures:
        if f.get("finished") and f.get("team_h_score") is not None:
            matches.append(((f.get("kickoff_time") or "")[:10], names.get(f["team_h"], "?"), names.get(f["team_a"], "?"),
                            int(f["team_h_score"]), int(f["team_a_score"])))
    matches.sort(key=lambda m: m[0])
    return matches


def head_to_head(matches: List[Match], team: str, opp: str, n: int = 6) -> Optional[Dict[str, Any]]:
    """Record of `team` against `opp`: last n meetings, and any long run without a win or a defeat."""
    team, opp = NAMES.get(team, team), NAMES.get(opp, opp)
    games = [m for m in matches if {m[1], m[2]} == {team, opp}]
    if not games:
        return None

    def result(m: Match) -> str:
        gf, ga = (m[3], m[4]) if m[1] == team else (m[4], m[3])
        return "W" if gf > ga else "L" if gf < ga else "D"

    res = [result(m) for m in games]
    last = res[-n:]
    out: Dict[str, Any] = {"meetings": len(games), "last": "".join(last),
                           "w": last.count("W"), "d": last.count("D"), "l": last.count("L"),
                           "games": [f"{m[0][:4]} {m[1]} {m[3]}-{m[4]} {m[2]}" for m in games[-n:]]}
    run_nowin = next((i for i, r in enumerate(reversed(res)) if r == "W"), len(res))
    run_unbeaten = next((i for i, r in enumerate(reversed(res)) if r == "L"), len(res))
    if run_nowin >= 5:
        out["streak"] = f"no win in {run_nowin} league meetings"
    elif run_unbeaten >= 5:
        out["streak"] = f"unbeaten in {run_unbeaten} league meetings"
    out["text"] = (f"Last {len(last)} PL meetings: W{out['w']} D{out['d']} L{out['l']}"
                   + (f"; {out['streak']}" if out.get("streak") else ""))
    return out


if __name__ == "__main__":  # quick check: python3 history.py Newcastle Sunderland
    import sys
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import server
    b = server.fpl_get("/bootstrap-static/")
    m = load(b, server.fpl_get("/fixtures/"))
    print(len(m), "matches")
    print(json.dumps(head_to_head(m, sys.argv[1], sys.argv[2]), indent=1))

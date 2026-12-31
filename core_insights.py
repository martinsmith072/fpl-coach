"""Match-level data from FPL-Core-Insights (github.com/olbauday/FPL-Core-Insights).

Free, updated twice a day, keyed by official FPL IDs. We use it for:
  * team xG for and against in every league match (better fixture difficulty)
  * each player's recent matches: minutes, starts, xG, xA and defensive actions
    (a true form signal, rather than FPL's points-based "form")

Data source credit: FPL-Core-Insights by olbauday.
"""
from __future__ import annotations

import csv
import io
import re
import threading
import time
import urllib.parse
import urllib.request
from collections import defaultdict
from typing import Any, Callable, Dict, List, Optional

RAW = "https://raw.githubusercontent.com/olbauday/FPL-Core-Insights/main/data"
UA = "FPL-Coach/1.2 (personal use)"
TTL = 3600.0
RECENT_MATCHES = 6
LOOK_AHEAD = 8  # gameweeks of upcoming cup and European games to load
COMPETITIONS = {"champions-league": "Champions League", "europa-league": "Europa League",
                "conference-league": "Conference League", "efl-cup": "Carabao Cup", "fa-cup": "FA Cup"}
_cache: Dict[str, Any] = {}
EURO_SLUGS = {  # how clubs appear in FPL-Core-Insights match ids
    "ARS": ["arsenal"], "AVL": ["aston-villa"], "BOU": ["afc-bournemouth", "bournemouth"], "BRE": ["brentford"],
    "BHA": ["brighton-hove-albion", "brighton-and-hove-albion", "brighton"], "BUR": ["burnley"], "CHE": ["chelsea"],
    "CRY": ["crystal-palace"], "EVE": ["everton"], "FUL": ["fulham"], "LEE": ["leeds-united"], "LIV": ["liverpool"],
    "MCI": ["manchester-city"], "MUN": ["manchester-united"], "NEW": ["newcastle-united"], "NFO": ["nottingham-forest"],
    "SUN": ["sunderland"], "TOT": ["tottenham-hotspur", "tottenham"], "WHU": ["west-ham-united", "west-ham"],
    "WOL": ["wolverhampton-wanderers", "wolves"], "COV": ["coventry-city"], "HUL": ["hull-city"], "IPS": ["ipswich-town"],
    "LEI": ["leicester-city"], "SOU": ["southampton"],
}
_lock = threading.Lock()


def _f(x: Any) -> float:
    try:
        return float(x) if x not in (None, "") else 0.0
    except (TypeError, ValueError):
        return 0.0


def _get_csv(path: str) -> Optional[List[Dict[str, str]]]:
    url = f"{RAW}/{urllib.parse.quote(path)}"
    now = time.time()
    with _lock:
        hit = _cache.get(url)
        if hit and now - hit[0] < TTL:
            return hit[1]
    try:
        req = urllib.request.Request(url, headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=20) as resp:
            rows = list(csv.DictReader(io.StringIO(resp.read().decode("utf-8"))))
    except Exception:
        rows = None
    with _lock:
        _cache[url] = (now, rows)
    return rows


def season_folder(bootstrap: Dict[str, Any]) -> str:
    events = bootstrap.get("events") or []
    year = int(str(events[0].get("deadline_time", "2026"))[:4]) if events else 2026
    return f"{year}-{year + 1}"


def load(bootstrap: Dict[str, Any], workers: int = 6) -> Dict[str, Any]:
    """Fetch league matches and player match stats for every finished gameweek."""
    from concurrent.futures import ThreadPoolExecutor

    events = bootstrap.get("events") or []
    gws = [e["id"] for e in events if e.get("finished") or e.get("is_current")]
    next_gw = next((e["id"] for e in events if e.get("is_next")), None)
    ahead = [e["id"] for e in events if next_gw and next_gw <= e["id"] < next_gw + LOOK_AHEAD]
    season = season_folder(bootstrap)
    code_to_id = {t.get("code"): t["id"] for t in bootstrap.get("teams") or []}
    elements = {p["id"]: p for p in bootstrap.get("elements") or []}

    def one(gw: int):
        base = f"{season}/By Gameweek/GW{gw}/"
        return gw, _get_csv(base + "matches.csv"), _get_csv(base + "playermatchstats.csv")

    with ThreadPoolExecutor(max_workers=workers) as pool:
        results = list(pool.map(one, gws))
        future = list(pool.map(lambda gw: _get_csv(f"{season}/By Gameweek/GW{gw}/matches.csv"), ahead))

    team_matches: Dict[int, List[Dict[str, Any]]] = defaultdict(list)
    player_matches: Dict[int, List[Dict[str, Any]]] = defaultdict(list)
    kickoff: Dict[str, str] = {}
    unscored: List[Dict[str, Any]] = []  # finished games whose player stats aren't published yet
    loaded = 0
    for gw, matches, pms in results:
        if not matches:
            continue
        loaded += 1
        covered = {r.get("match_id") for r in pms or []}
        for m in matches:
            if m.get("tournament") != "prem" or str(m.get("finished")).lower() != "true":
                continue
            try:
                h = code_to_id[int(float(m["home_team"]))]
                a = code_to_id[int(float(m["away_team"]))]
            except (KeyError, ValueError):
                continue
            hx, ax = _f(m.get("home_expected_goals_xg")), _f(m.get("away_expected_goals_xg"))
            hs, as_ = _f(m.get("home_score")), _f(m.get("away_score"))
            ko = m.get("kickoff_time") or ""
            kickoff[m["match_id"]] = ko
            if m["match_id"] not in covered:
                unscored.append({"gw": gw, "match_id": m["match_id"], "kickoff": ko, "teams": (h, a)})
            team_matches[h].append({"gw": gw, "kickoff": ko, "home": True, "opp": a, "xgf": hx, "xga": ax, "gf": hs, "ga": as_})
            team_matches[a].append({"gw": gw, "kickoff": ko, "home": False, "opp": h, "xgf": ax, "xga": hx, "gf": as_, "ga": hs})
        for r in pms or []:
            if "-prem-" not in (r.get("match_id") or ""):
                continue
            try:
                pid = int(r["player_id"])
            except (KeyError, ValueError):
                continue
            if pid not in elements:
                continue
            mins = _f(r.get("minutes_played"))
            pos = elements[pid].get("element_type")
            cbit = _f(r.get("clearances")) + _f(r.get("blocks")) + _f(r.get("interceptions")) + _f(r.get("tackles"))
            cbirt = cbit + _f(r.get("recoveries"))
            player_matches[pid].append({
                "gw": gw, "match_id": r["match_id"], "kickoff": kickoff.get(r["match_id"], ""),
                "minutes": mins, "started": mins > 0 and _f(r.get("start_min")) == 0,
                "xg": _f(r.get("xg")), "xa": _f(r.get("xa")), "shots": _f(r.get("total_shots")),
                "box_touches": _f(r.get("touches_opposition_box")),
                "defcon": cbit if pos == 2 else cbirt,
            })
    # European games (team codes are blank for these, so read the clubs from the match id).
    slug_to_id = {}
    for t in bootstrap.get("teams") or []:
        for sl in EURO_SLUGS.get(t.get("short_name"), []):
            slug_to_id[sl] = t["id"]
    euro: Dict[int, List[str]] = defaultdict(list)
    cups: Dict[int, List[Dict[str, str]]] = defaultdict(list)
    for matches in [r[1] for r in results] + future:
        for m in matches or []:
            tour = m.get("tournament") or ""
            if tour == "prem" or not tour:
                continue
            mid = (m.get("match_id") or "")
            rest = mid.split(f"-{tour}-", 1)[-1]
            home, _, away = rest.partition("-vs-")
            away = re.sub(r"-\d{4}-\d{2}-\d{2}$", "", away)
            for side, opp in ((home, away), (away, home)):
                for sl, tid in slug_to_id.items():
                    if side == sl:
                        ko = m.get("kickoff_time") or ""
                        euro[tid].append(ko)
                        cups[tid].append({"kickoff": ko, "comp": COMPETITIONS.get(tour, tour), "home": side == home,
                                          "opp": opp.replace("-", " ").title()})
                        break
    for lst in list(team_matches.values()) + list(player_matches.values()):
        lst.sort(key=lambda x: (x["gw"], x["kickoff"]))
    return {"team_matches": dict(team_matches), "player_matches": dict(player_matches), "unscored": unscored,
            "euro": {k: sorted(set(v)) for k, v in euro.items()},
            "cups": {k: sorted(v, key=lambda x: x["kickoff"]) for k, v in cups.items()},
            "gameweeks_loaded": loaded, "gameweeks_expected": len(gws), "season": season}


def fill_from_fpl(core: Dict[str, Any], bootstrap: Dict[str, Any], live: Callable[[int], Dict[str, Any]]) -> None:
    """Add player lines from FPL's live data for finished games the source hasn't published player stats for.

    Results arrive before player stats. Without this, everyone in those games counts as having missed them.
    """
    team_of = {p["id"]: (p.get("team"), p.get("element_type")) for p in bootstrap.get("elements") or []}
    todo, core["unscored"] = core.get("unscored") or [], []
    for gw in sorted({g["gw"] for g in todo}):
        games = {t: g for g in todo if g["gw"] == gw for t in g["teams"]}
        try:
            stats = {e["id"]: e["stats"] for e in live(gw)["elements"]}
        except Exception:
            stats = {}
        for pid, s in stats.items():
            g = games.get(team_of.get(pid, (None, None))[0])
            if not g or not _f(s.get("minutes")):
                continue
            core["player_matches"].setdefault(pid, []).append({
                "gw": gw, "match_id": g["match_id"], "kickoff": g["kickoff"], "minutes": _f(s.get("minutes")),
                "started": _f(s.get("starts")) > 0, "xg": _f(s.get("expected_goals")), "xa": _f(s.get("expected_assists")),
                "shots": 0.0, "box_touches": 0.0, "defcon": _f(s.get("defensive_contribution")),
            })
            core["player_matches"][pid].sort(key=lambda x: (x["gw"], x["kickoff"]))
        if not stats:  # no data either way: drop these games from the minutes record rather than count them as missed
            core["unscored"] += [g for g in todo if g["gw"] == gw]


def recent_summary(core: Optional[Dict[str, Any]], pid: int, n: int = RECENT_MATCHES,
                   team: Optional[int] = None) -> Optional[Dict[str, Any]]:
    """A player's last n league matches (including ones they missed through selection)."""
    if not core:
        return None
    ms = (core.get("player_matches") or {}).get(pid)
    if not ms:
        return None
    last = ms[-n:]
    mins = sum(m["minutes"] for m in last)
    started = {m["gw"]: int(m["started"]) for m in ms}
    unknown = {(g["gw"], t) for g in core.get("unscored") or [] for t in g["teams"]}
    # Every team game since the player's first appearance; games they missed completely count as 0.
    team_gws = sorted({m["gw"] for m in (core.get("team_matches") or {}).get(team, [])
                       if m["gw"] >= ms[0]["gw"] and (m["gw"], team) not in unknown})
    return {
        "apps": [int(m["started"]) for m in ms],
        "all_games": [started.get(g, 0) for g in team_gws] or [int(m["started"]) for m in ms],
        "games": len(last),
        "starts": sum(1 for m in last if m["started"]),
        "minutes": [int(m["minutes"]) for m in last],
        "mins_total": mins,
        "xg": sum(m["xg"] for m in last),
        "xa": sum(m["xa"] for m in last),
        "shots": sum(m["shots"] for m in last),
        "defcon": [m["defcon"] for m in last if m["minutes"] >= 60],
    }

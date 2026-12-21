"""Every club's games in all competitions: rest days, congestion and big cup or European games nearby.

Context for judgement, not a projection input: over GW6-16, regulars started about as often after a
midweek game (88%) as after a full week (86%). What does cost starts is a specific decision by a manager,
which only the press conferences reveal, so this says where to look.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Sequence

SHORT_REST = 3.5   # days
BIG_GAMES = ("Champions League", "Europa League", "Conference League", "Carabao Cup")


def _dt(s: Any) -> Optional[datetime]:
    try:
        d = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    except ValueError:
        return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def _placeholder(c: Dict[str, Any]) -> bool:
    """Carabao Cup ties are listed on a Monday at 14:00 until the EFL confirms the night."""
    d = _dt(c["kickoff"])
    return bool(d and c["comp"] == "Carabao Cup" and d.weekday() == 0 and d.hour == 14)


def club_games(team: int, fixtures: Sequence[Dict[str, Any]], teams: Dict[int, Dict[str, Any]],
               core: Optional[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """All of a club's games in date order, league and cup."""
    out = []
    for f in fixtures:
        if team in (f.get("team_h"), f.get("team_a")) and _dt(f.get("kickoff_time")):
            home = f["team_h"] == team
            out.append({"when": _dt(f["kickoff_time"]), "comp": "League", "gw": f.get("event"), "home": home,
                        "opp": teams[f["team_a"] if home else f["team_h"]]["short_name"]})
    for c in ((core or {}).get("cups") or {}).get(team, []):
        if _dt(c["kickoff"]):
            out.append({"when": _dt(c["kickoff"]), "comp": c["comp"], "gw": None, "home": c["home"], "opp": c["opp"],
                        "tbc": _placeholder(c)})
    return sorted(out, key=lambda g: g["when"])


def load(team: int, gws: Sequence[int], fixtures: Sequence[Dict[str, Any]], teams: Dict[int, Dict[str, Any]],
         core: Optional[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """One row per league game in `gws`: rest before it, what comes next, and how busy the spell is."""
    games = club_games(team, fixtures, teams, core)
    rows = []
    for i, g in enumerate(games):
        if g["gw"] not in gws:
            continue
        prev = next((x for x in reversed(games[:i]) if not x.get("tbc")), None)
        nxt = games[i + 1] if i + 1 < len(games) else None
        rest = (g["when"] - prev["when"]).total_seconds() / 86400 if prev else None
        gap = (nxt["when"] - g["when"]).total_seconds() / 86400 if nxt else None
        busy = sum(1 for x in games if g["when"] - timedelta(days=10) <= x["when"] <= g["when"])
        flags = []
        if rest is not None and rest <= SHORT_REST:
            flags.append(f"{rest:.0f} days' rest" + ("" if prev["comp"] == "League" else f" after {prev['comp']} v {prev['opp']}"))
        if nxt and gap <= 5 and nxt["comp"] in BIG_GAMES:
            when = f"week of {nxt['when']:%-d %b}" if nxt.get("tbc") else f"{max(1, round(gap))} day{'s' if round(gap) > 1 else ''} later"
            flags.append(f"{nxt['comp']} v {nxt['opp']} {when}")
        if busy >= 4:
            flags.append(f"{busy} games in 11 days")
        rows.append({"gw": g["gw"], "opp": g["opp"], "home": g["home"], "kickoff": g["when"].isoformat(),
                     "rest_days": None if rest is None else round(rest, 1),
                     "after": prev["comp"] if prev else None, "next_comp": nxt["comp"] if nxt else None,
                     "next_opp": nxt["opp"] if nxt else None, "next_gap": None if gap is None else round(gap, 1),
                     "games_in_11_days": busy, "flags": flags})
    return rows


def cup_ties(fixtures: Sequence[Dict[str, Any]], teams: Dict[int, Dict[str, Any]], core: Optional[Dict[str, Any]],
             now: Optional[datetime] = None) -> List[Dict[str, Any]]:
    """Upcoming cup and European games for Premier League clubs."""
    now = now or datetime.now(timezone.utc)
    out = []
    for tid, lst in ((core or {}).get("cups") or {}).items():
        for c in lst:
            d = _dt(c["kickoff"])
            if d and d > now:
                out.append({"team": teams[tid]["short_name"], "team_id": tid, "comp": c["comp"], "opp": c["opp"],
                            "home": c["home"], "kickoff": d.isoformat(), "tbc": _placeholder(c)})
    return sorted(out, key=lambda x: (x["kickoff"], x["team"]))

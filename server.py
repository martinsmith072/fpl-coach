#!/usr/bin/env python3
"""FPL Coach: local dashboard backed by the official Fantasy Premier League API.

Run:  python3 server.py      then open http://127.0.0.1:8765
"""
from __future__ import annotations

import json
import math
import os
import sys
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, urlparse

from fpl_engine import build_advice
from signals import build_signals
import core_insights
import history as history_mod
import market as market_mod
import schedule

ROOT = os.path.dirname(os.path.abspath(__file__))
STATIC = os.path.join(ROOT, "static")
FPL = "https://fantasy.premierleague.com/api"
UA = "Mozilla/5.0 (compatible; FPL-Coach/1.1; personal use)"
CACHE_TTL = 120.0
_cache: Dict[str, Tuple[float, Any]] = {}
_lock = threading.Lock()


def clear_cache() -> None:
    with _lock:
        _cache.clear()


def fpl_get(path: str, ttl: float = CACHE_TTL) -> Any:
    url = f"{FPL}{path}"
    now = time.time()
    with _lock:
        hit = _cache.get(url)
        if hit and now - hit[0] < ttl:
            if isinstance(hit[1], Exception):
                raise hit[1]
            return hit[1]
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        if exc.code == 503:
            err = RuntimeError("FPL is updating (usually between gameweeks). Try again in a few minutes.")
        else:
            err = RuntimeError(f"FPL {exc.code} for {path}: {body[:180]}")
        if exc.code == 404:  # remember misses briefly so we don't hammer the API
            with _lock:
                _cache[url] = (now, err)
        raise err from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"Could not reach FPL ({exc.reason}). Check your connection.") from exc
    with _lock:
        _cache[url] = (now, data)
    return data


def _deadline_passed(event: Dict[str, Any]) -> bool:
    try:
        dl = datetime.fromisoformat(str(event.get("deadline_time")).replace("Z", "+00:00"))
    except ValueError:
        return False
    return dl <= datetime.now(timezone.utc)


def load_picks(team_id: int, bootstrap: Dict[str, Any]) -> Tuple[Dict[str, Any], List[str]]:
    events = bootstrap.get("events") or []
    notes: List[str] = []
    gw_ids: List[int] = []
    for e in events:
        if e.get("is_next") and _deadline_passed(e):
            gw_ids.append(e["id"])
    for e in events:
        if e.get("is_current"):
            gw_ids.append(e["id"])
    for e in reversed(events):
        if e.get("finished") or e.get("is_previous"):
            gw_ids.append(e["id"])
            break
    gw_ids = list(dict.fromkeys(gw_ids))

    picks: Optional[Dict[str, Any]] = None
    last_err: Optional[Exception] = None
    for gid in gw_ids:
        try:
            picks = fpl_get(f"/entry/{team_id}/event/{gid}/picks/", ttl=60)
            if picks and picks.get("picks"):
                break
        except RuntimeError as exc:
            last_err = exc
    if not picks or not picks.get("picks"):
        raise RuntimeError(str(last_err) if last_err else "Could not load your picks. Has the season started, and is the team ID right?")

    # A Free Hit squad reverts afterwards, so advise on the squad you'll actually have.
    if picks.get("active_chip") == "freehit":
        gw = (picks.get("entry_history") or {}).get("event")
        if gw and gw > 1:
            try:
                prev = fpl_get(f"/entry/{team_id}/event/{gw - 1}/picks/", ttl=300)
                if prev.get("picks"):
                    prev = dict(prev)
                    prev["entry_history"] = picks.get("entry_history")  # keep the latest bank
                    picks = prev
                    notes.append(f"You played Free Hit in GW{gw}, so advice uses your GW{gw - 1} squad (the one that comes back).")
            except RuntimeError:
                notes.append("You played Free Hit this week. Advice may show the temporary squad.")
    return picks, notes


def recent_form(bootstrap: Dict[str, Any], squad: List[int], per_pos: int = 45, last: int = 4) -> Dict[int, Dict[str, Any]]:
    """Starts in the last few matches for your squad and the likeliest transfer targets."""
    els = [p for p in bootstrap.get("elements") or [] if p.get("status") not in ("u", "n") and float(p.get("minutes") or 0) > 0]
    ids = set(squad)
    for pos in (1, 2, 3, 4):
        cands = [p for p in els if p["element_type"] == pos]
        cands.sort(key=lambda p: float(p.get("form") or 0) + float(p.get("points_per_game") or 0), reverse=True)
        ids.update(p["id"] for p in cands[:per_pos])

    def one(pid: int) -> Tuple[int, Optional[Dict[str, Any]]]:
        try:
            hist = (fpl_get(f"/element-summary/{pid}/", ttl=900).get("history") or [])[-last:]
        except RuntimeError:
            return pid, None
        if not hist:
            return pid, None
        starts = sum(1 for h in hist if int(h.get("starts") or 0) == 1 or (h.get("starts") is None and int(h.get("minutes") or 0) >= 60))
        return pid, {"games": len(hist), "starts": starts, "start_rate": starts / len(hist),
                     "minutes": [int(h.get("minutes") or 0) for h in hist]}

    with ThreadPoolExecutor(max_workers=8) as pool:
        return {pid: r for pid, r in pool.map(one, sorted(ids)) if r}


def load_pending(team_id: int) -> Optional[Dict[str, Any]]:
    """Transfers already made for the next gameweek (pending_transfers.json), keyed by team ID."""
    try:
        with open(os.path.join(ROOT, "pending_transfers.json"), encoding="utf-8") as fh:
            return (json.load(fh) or {}).get(str(team_id))
    except (OSError, ValueError):
        return None


def load_briefing() -> Optional[Dict[str, Any]]:
    """The team-news briefing Claude writes from the collected news (team_news.json), if any."""
    try:
        with open(os.path.join(ROOT, "team_news.json"), encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def load_team(team_id: int) -> Dict[str, Any]:
    bootstrap = fpl_get("/bootstrap-static/", ttl=300)
    fixtures = fpl_get("/fixtures/", ttl=300)
    entry = fpl_get(f"/entry/{team_id}/", ttl=60)
    history = fpl_get(f"/entry/{team_id}/history/", ttl=60)
    try:
        transfers = fpl_get(f"/entry/{team_id}/transfers/", ttl=300)
    except RuntimeError:
        transfers = None
    picks, notes = load_picks(team_id, bootstrap)
    squad = [p["element"] for p in picks.get("picks") or []]
    try:
        core = core_insights.load(bootstrap)
        core_insights.fill_from_fpl(core, bootstrap, lambda gw: fpl_get(f"/event/{gw}/live/", ttl=300))
        if not core["team_matches"]:
            core = None
    except Exception:  # the extra data is a bonus; never fail the page over it
        core = None
    # Per-player match history from FPL is only needed when the match dataset is unavailable.
    recent = {} if core else recent_form(bootstrap, squad)
    try:
        results = history_mod.load(bootstrap, fixtures)  # past PL meetings, shown as head-to-head context
    except Exception:
        results = None
    try:
        mkt = market_mod.load(bootstrap)  # bookmaker odds: a second opinion on team strength
        mkt["ratings"] = market_mod.ratings(mkt)
    except Exception:
        mkt = None
    advice = build_advice(bootstrap, fixtures, entry, history, picks, transfers=transfers, notes=notes,
                          recent=recent, core=core, briefing=load_briefing(),
                          pending=load_pending(team_id), results=results, market=mkt)
    if advice.get("meta"):
        teams = {t["id"]: t for t in bootstrap["teams"]}
        gws = advice["meta"]["horizon"]
        advice["schedule"] = {t["short_name"]: schedule.load(tid, gws, fixtures, teams, core) for tid, t in teams.items()}
        advice["cup_ties"] = schedule.cup_ties(fixtures, teams, core)
        advice["odds"] = match_odds(fixtures, teams, mkt, gws[:2])
    return advice


def match_odds(fixtures: List[Dict[str, Any]], teams: Dict[int, Dict[str, Any]], mkt: Optional[Dict[str, Any]],
               gws: List[int]) -> List[Dict[str, Any]]:
    """Win, clean-sheet and goal expectations per match: published odds, or this season's odds-based ratings."""
    out = []
    for f in fixtures:
        if not mkt or f.get("event") not in gws or f.get("finished"):
            continue
        pair = (f["team_h"], f["team_a"])
        live = (mkt.get("upcoming") or {}).get(pair)
        goals = live or market_mod.expected_goals(mkt.get("ratings"), *pair)
        if not goals:
            continue
        win = market_mod.outcome_probs(*goals)
        out.append({"gw": f["event"], "home": teams[pair[0]]["short_name"], "away": teams[pair[1]]["short_name"],
                    "kickoff": f.get("kickoff_time"), "source": "bookmakers" if live else "estimate",
                    "goals": [round(g, 2) for g in goals], "win": [round(100 * p) for p in win],
                    "clean_sheet": [round(100 * math.exp(-goals[1])), round(100 * math.exp(-goals[0]))]})
    return out


def load_signals(team_id: int, refresh: bool) -> Dict[str, Any]:
    if refresh:
        clear_cache()
    bootstrap = fpl_get("/bootstrap-static/", ttl=300)
    picks, _ = load_picks(team_id, bootstrap)
    squad = [p["element"] for p in picks.get("picks") or []]
    return build_signals(team_id, bootstrap, squad, lambda pid: fpl_get(f"/element-summary/{pid}/", ttl=900))


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, directory=STATIC, **kwargs)

    def log_message(self, fmt: str, *args: Any) -> None:
        sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))

    def _json(self, payload: Any, status: int = 200) -> None:
        raw = json.dumps(payload, default=str).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def _team_id(self, rest: str) -> Optional[int]:
        if rest.isascii() and rest.isdigit() and 0 < len(rest) < 12:
            return int(rest)
        self._json({"error": "Team ID must be a number (from your FPL URL)."}, 400)
        return None

    def _run(self, fn: Any, *args: Any) -> None:
        try:
            data = fn(*args)
        except RuntimeError as exc:
            self._json({"error": str(exc)}, 502)
            return
        except Exception as exc:  # pragma: no cover
            self._json({"error": f"Unexpected error: {exc}"}, 500)
            return
        self._json(data, 200 if not (isinstance(data, dict) and data.get("error")) else 502)

    def do_GET(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        query = parse_qs(parsed.query)
        if path == "/api/health":
            self._json({"ok": True})
            return
        if path.startswith("/api/team/"):
            tid = self._team_id(path[len("/api/team/"):])
            if tid is not None:
                if query.get("refresh"):
                    clear_cache()
                self._run(load_team, tid)
            return
        if path.startswith("/api/signals/"):
            tid = self._team_id(path[len("/api/signals/"):])
            if tid is not None:
                self._run(load_signals, tid, bool(query.get("refresh")))
            return
        super().do_GET()


def main() -> None:
    port = int(os.environ.get("PORT", "8765"))
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    print(f"FPL Coach → http://127.0.0.1:{port}")
    print("Enter your FPL team ID (the number in fantasy.premierleague.com/entry/XXXXX/)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
        server.server_close()


if __name__ == "__main__":
    os.chdir(ROOT)
    main()

"""Bookmaker odds as a second opinion on team strength.

Source: football-data.co.uk (free CSVs). The season file has pre-match and closing odds for every Premier
League match played; fixtures.csv has odds for the next round once bookmakers publish them (usually
mid-week).

From each match's 1X2 and over/under 2.5 odds we infer the goals the market expects for each side (a
Poisson fit), then fit attack and defence ratings per team from those, weighting recent matches more.
Projections blend these market ratings with the model's own xG-based ratings (see MARKET_WEIGHT in
fpl_engine.py).

Why: over GW4-13 of 2026/27 (100 matches) the bookmakers' closing odds forecast results slightly better
than the model (Brier 0.620 vs 0.626), a 50/50 blend beat both (0.616), and the model rated the strongest
sides too low and the weakest too high (e.g. Arsenal -18 and Hull +17 points of win probability).
"""
from __future__ import annotations

import csv
import io
import math
import os
import time
import urllib.request
from collections import defaultdict
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

BASE = "https://www.football-data.co.uk"
CACHE = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".cache", "market")
UA = "Mozilla/5.0 (FPL Coach)"
NAMES = {"Man Utd": "Man United", "Spurs": "Tottenham", "Coventry City": "Coventry", "Hull City": "Hull",
         "Ipswich Town": "Ipswich", "Leeds United": "Leeds", "Luton Town": "Luton", "Sheffield Utd": "Sheffield United"}
HALF_LIFE_DAYS = 120.0  # recent matches count more


def _get(path: str, ttl: float = 6 * 3600) -> Optional[str]:
    local = os.path.join(CACHE, path.replace("/", "_"))
    if os.path.exists(local) and time.time() - os.path.getmtime(local) < ttl:
        with open(local, encoding="utf-8-sig") as fh:
            return fh.read()
    try:
        req = urllib.request.Request(f"{BASE}/{path}", headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=25) as resp:
            text = resp.read().decode("utf-8-sig", errors="ignore")
    except Exception:
        if os.path.exists(local):
            with open(local, encoding="utf-8-sig") as fh:
                return fh.read()
        return None
    os.makedirs(CACHE, exist_ok=True)
    with open(local, "w", encoding="utf-8") as fh:
        fh.write(text)
    return text


def _pois(lam: float, k: int) -> float:
    return math.exp(-lam) * lam ** k / math.factorial(k)


def outcome_probs(lh: float, la: float, n: int = 10) -> Tuple[float, float, float, float]:
    """Home win, draw, away win and over-2.5-goals probabilities for independent Poisson goals."""
    h = d = a = over = 0.0
    ph = [_pois(lh, i) for i in range(n + 1)]
    pa = [_pois(la, j) for j in range(n + 1)]
    for i in range(n + 1):
        for j in range(n + 1):
            p = ph[i] * pa[j]
            if i > j:
                h += p
            elif i == j:
                d += p
            else:
                a += p
            if i + j > 2:
                over += p
    s = h + d + a
    return h / s, d / s, a / s, over


def _f(x: Any) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return 0.0


def implied_goals(row: Dict[str, str], closing: bool = True) -> Optional[Tuple[float, float]]:
    """Goals the market expects for home and away sides, from 1X2 and over/under 2.5 odds."""
    keys = [("AvgCH", "AvgCD", "AvgCA", "AvgC>2.5", "AvgC<2.5")] if closing else []
    keys.append(("AvgH", "AvgD", "AvgA", "Avg>2.5", "Avg<2.5"))
    keys.append(("B365H", "B365D", "B365A", "B365>2.5", "B365<2.5"))
    for kh, kd, ka, ko, ku in keys:
        oh, od, oa = _f(row.get(kh)), _f(row.get(kd)), _f(row.get(ka))
        if min(oh, od, oa) <= 1.0:
            continue
        q = [1 / oh, 1 / od, 1 / oa]
        s = sum(q)
        th, ta = q[0] / s, q[2] / s
        oo, ou = _f(row.get(ko)), _f(row.get(ku))
        tover = None
        if oo > 1.0 and ou > 1.0:
            tover = (1 / oo) / (1 / oo + 1 / ou)
        best, err = None, 1e9
        # coarse-to-fine search over (total goals, home share)
        for tot in [x / 20 for x in range(30, 90)]:
            for sh in [x / 100 for x in range(15, 86)]:
                lh, la = tot * sh, tot * (1 - sh)
                ph, _, pa, pov = outcome_probs(lh, la, 8)
                e = (ph - th) ** 2 + (pa - ta) ** 2 + ((pov - tover) ** 2 * 0.5 if tover is not None else 0)
                if e < err:
                    best, err = (lh, la), e
        return best
    return None


def _season_code(bootstrap: Dict[str, Any]) -> str:
    first = min((e.get("deadline_time") or "9999") for e in bootstrap.get("events", []))
    y = int(first[:4]) if first[:4].isdigit() else datetime.utcnow().year
    return f"{y % 100:02d}{(y + 1) % 100:02d}"


def load(bootstrap: Dict[str, Any]) -> Dict[str, Any]:
    """Market-implied goals for played and upcoming matches, keyed by FPL team ids."""
    ids = {NAMES.get(t["name"], t["name"]): t["id"] for t in bootstrap.get("teams", [])}
    played: List[Dict[str, Any]] = []
    upcoming: Dict[Tuple[int, int], Tuple[float, float]] = {}
    text = _get(f"mmz4281/{_season_code(bootstrap)}/E0.csv")
    for r in csv.DictReader(io.StringIO(text or "")):
        h, a = ids.get(r.get("HomeTeam", "")), ids.get(r.get("AwayTeam", ""))
        g = implied_goals(r) if h and a else None
        if g:
            try:
                date = datetime.strptime(r["Date"], "%d/%m/%Y").strftime("%Y-%m-%d")
            except (KeyError, ValueError):
                continue
            played.append({"date": date, "home": h, "away": a, "lh": g[0], "la": g[1]})
    seen = {(m["home"], m["away"]) for m in played}
    for r in csv.DictReader(io.StringIO(_get("fixtures.csv", ttl=3 * 3600) or "")):
        if r.get("Div") != "E0":
            continue
        h, a = ids.get(r.get("HomeTeam", "")), ids.get(r.get("AwayTeam", ""))
        if h and a and (h, a) not in seen:
            g = implied_goals(r, closing=False)
            if g:
                upcoming[(h, a)] = g
    return {"played": played, "upcoming": upcoming}


def ratings(market: Dict[str, Any], before: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """Attack and defence ratings (1.0 = average) fitted to market-implied goals, recent matches weighted more.
    `before` (YYYY-MM-DD) limits the fit to matches before that date, for backtests."""
    ms = [m for m in market.get("played", []) if before is None or m["date"] < before]
    if len(ms) < 30:
        return None
    last = max(m["date"] for m in ms)
    t_last = datetime.strptime(last, "%Y-%m-%d")
    w = [0.5 ** ((t_last - datetime.strptime(m["date"], "%Y-%m-%d")).days / HALF_LIFE_DAYS) for m in ms]
    sw = sum(w)
    mu_h = sum(wi * m["lh"] for wi, m in zip(w, ms)) / sw
    mu_a = sum(wi * m["la"] for wi, m in zip(w, ms)) / sw
    teams = {m["home"] for m in ms} | {m["away"] for m in ms}
    att = {t: 1.0 for t in teams}
    dfn = {t: 1.0 for t in teams}
    for _ in range(50):
        num, den = defaultdict(float), defaultdict(float)
        for wi, m in zip(w, ms):
            num[m["home"]] += wi * m["lh"]
            den[m["home"]] += wi * mu_h * dfn[m["away"]]
            num[m["away"]] += wi * m["la"]
            den[m["away"]] += wi * mu_a * dfn[m["home"]]
        att = {t: num[t] / den[t] if den[t] else 1.0 for t in teams}
        num, den = defaultdict(float), defaultdict(float)
        for wi, m in zip(w, ms):
            num[m["away"]] += wi * m["lh"]
            den[m["away"]] += wi * mu_h * att[m["home"]]
            num[m["home"]] += wi * m["la"]
            den[m["home"]] += wi * mu_a * att[m["away"]]
        dfn = {t: num[t] / den[t] if den[t] else 1.0 for t in teams}
        ma, md = sum(att.values()) / len(att), sum(dfn.values()) / len(dfn)
        att = {t: v / ma for t, v in att.items()}
        dfn = {t: v / md for t, v in dfn.items()}
    return {"att": att, "def": dfn, "mu_home": mu_h, "mu_away": mu_a, "matches": len(ms)}


def expected_goals(r: Dict[str, Any], home: int, away: int) -> Optional[Tuple[float, float]]:
    if not r or home not in r["att"] or away not in r["att"]:
        return None
    return (r["mu_home"] * r["att"][home] * r["def"][away], r["mu_away"] * r["att"][away] * r["def"][home])

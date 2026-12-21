"""FPL Coach engine.

Turns raw Fantasy Premier League API data into advice:
  * expected points (xPts) per player per gameweek, using season xG/xA, minutes,
    availability, form and opponent strength
  * the best starting XI, bench order and captain
  * transfer suggestions (single, double, and with a -4 hit) within budget and club limits
  * fixture difficulty for every team
  * when to play each chip (Wildcard, Free Hit, Bench Boost, Triple Captain)
  * extras: injury and news flags, captaincy shortlist, price-change watch, history

All numbers are estimates. The model is deliberately simple and transparent, not a
crystal ball.
"""
from __future__ import annotations

import math
import re
from collections import Counter, defaultdict
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

import core_insights
import history as history_mod

POS = {1: "GKP", 2: "DEF", 3: "MID", 4: "FWD"}
SQUAD_COUNT = {1: 2, 2: 5, 3: 5, 4: 3}
PLAY_MIN = {1: 1, 2: 3, 3: 2, 4: 1}
PLAY_MAX = {1: 1, 2: 5, 3: 5, 4: 3}
MAX_PER_CLUB = 3

HORIZON = 6  # gameweeks looked ahead
WEIGHTS = [1.0, 0.92, 0.85, 0.78, 0.72, 0.66]  # later weeks are less certain
TRANSFER_HORIZON = 5  # gameweeks used to judge a transfer
HIT_COST = 4
ROLL_VALUE = 1.5  # rough value of banking a free transfer
HIT_MARGIN = 2.0  # extra points a -4 hit must clear, because projections are uncertain
PREFER_FEWER_MARGIN = 1.5  # a plan with more transfers must beat a smaller one by this much
FODDER_GK_MAX = 45  # £4.5m: a backup keeper this cheap is assumed to be bench fodder
WC_LOYALTY = 4.0  # a Wildcard only swaps a player you own if the new one is ~4 pts better over 5 GWs
QUALITY_PER_M = 0.25  # tie-break towards proven (pricier) players when projections are close

CHIP_LABELS = {
    "wildcard": "Wildcard",
    "freehit": "Free Hit",
    "bboost": "Bench Boost",
    "3xc": "Triple Captain",
    "manager": "Assistant Manager",
}

# Position priors (per 90) used to steady small samples.
PRIOR_XG = {1: 0.0, 2: 0.04, 3: 0.11, 4: 0.30}
PRIOR_XA = {1: 0.01, 2: 0.06, 3: 0.12, 4: 0.10}
PRIOR_BONUS = {1: 0.20, 2: 0.20, 3: 0.25, 4: 0.30}
DEFCON_THRESHOLD = {2: 10.0, 3: 12.0, 4: 12.0}


def price_prior_xg(pos: int, price: float) -> float:
    """Typical xG per 90 for a player of this position and price."""
    if pos == 1:
        return 0.0
    if pos == 2:
        return _clip(0.04 + 0.015 * (price - 4.5), 0.02, 0.15)
    if pos == 3:
        return _clip(0.08 + 0.045 * (price - 5.0), 0.04, 0.55)
    return _clip(0.25 + 0.05 * (price - 5.5), 0.15, 0.80)


def price_prior_xa(pos: int, price: float) -> float:
    if pos == 1:
        return 0.01
    if pos == 2:
        return _clip(0.05 + 0.02 * (price - 4.5), 0.03, 0.25)
    if pos == 3:
        return _clip(0.08 + 0.025 * (price - 5.0), 0.05, 0.35)
    return _clip(0.07 + 0.015 * (price - 5.5), 0.04, 0.25)


# --------------------------------------------------------------------------- helpers

def _f(x: Any, default: float = 0.0) -> float:
    try:
        if x is None:
            return default
        return float(x)
    except (TypeError, ValueError):
        return default


def _clip(x: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, x))


def _price(cost: Any) -> float:
    return round(_f(cost) / 10.0, 1)


def _r(x: float, n: int = 2) -> float:
    return round(float(x), n)


# --------------------------------------------------------------------------- scoring

def scoring_rules(bootstrap: Dict[str, Any]) -> Dict[str, Any]:
    """Points per action. Uses the API's own scoring table when present."""
    rules = {
        "goal": {1: 6, 2: 6, 3: 5, 4: 4},
        "cs": {1: 4, 2: 4, 3: 1, 4: 0},
        "assist": 3,
        "defcon": 2,
    }
    short_to_id = {et.get("singular_name_short"): et.get("id") for et in bootstrap.get("element_types") or []}
    scoring = (bootstrap.get("game_config") or {}).get("scoring") or {}

    def apply(key: str, target: Dict[int, float]) -> None:
        table = scoring.get(key)
        if not isinstance(table, dict):
            return
        for k, v in table.items():
            tid = short_to_id.get(k) or (int(k) if str(k).isdigit() else None)
            if tid in target and isinstance(v, (int, float)):
                target[tid] = v

    apply("goals_scored", rules["goal"])
    apply("clean_sheets", rules["cs"])
    a = scoring.get("assists")
    if isinstance(a, (int, float)):
        rules["assist"] = a
    return rules


# --------------------------------------------------------------------------- fixtures & teams

class FixtureIndex:
    def __init__(self, fixtures: Iterable[Dict[str, Any]]):
        self.by_team_event: Dict[Tuple[int, int], List[Dict[str, Any]]] = defaultdict(list)
        self.games_played: Counter = Counter()
        self.goals_for: Counter = Counter()
        self.goals_against: Counter = Counter()
        self.fixtures: List[Dict[str, Any]] = list(fixtures)
        for f in self.fixtures:
            h, a = f.get("team_h"), f.get("team_a")
            done = bool(f.get("finished") or f.get("finished_provisional"))
            if done and f.get("team_h_score") is not None and f.get("team_a_score") is not None:
                hs, as_ = int(f["team_h_score"]), int(f["team_a_score"])
                self.games_played[h] += 1
                self.games_played[a] += 1
                self.goals_for[h] += hs
                self.goals_against[h] += as_
                self.goals_for[a] += as_
                self.goals_against[a] += hs
            ev = f.get("event")
            if ev is None:
                continue
            self.by_team_event[(h, ev)].append(
                {"opp": a, "home": True, "fdr": f.get("team_h_difficulty"), "kickoff": f.get("kickoff_time"), "finished": done}
            )
            self.by_team_event[(a, ev)].append(
                {"opp": h, "home": False, "fdr": f.get("team_a_difficulty"), "kickoff": f.get("kickoff_time"), "finished": done}
            )

    def get(self, team: int, event: int) -> List[Dict[str, Any]]:
        return self.by_team_event.get((team, event), [])


class TeamModel:
    """Attack strength and defensive weakness per team and venue (1.0 = league average)."""

    def __init__(self, teams: Sequence[Dict[str, Any]], fx: FixtureIndex,
                 elements: Optional[Sequence[Dict[str, Any]]] = None, core: Optional[Dict[str, Any]] = None):
        core_tm = (core or {}).get("team_matches") or {}
        total_goals = sum(fx.goals_for.values())
        total_games = sum(fx.games_played.values())
        mu = total_goals / total_games if total_games >= 20 else 1.4
        self.mu = _clip(mu, 1.0, 1.9)

        # Expected goals for and against each team this season. xG is a steadier guide to
        # strength than actual goals, which swing on luck.
        xgf: Dict[int, float] = defaultdict(float)
        keeper: Dict[int, Tuple[float, float]] = {}
        for p in elements or []:
            xgf[p["team"]] += _f(p.get("expected_goals"))
            if p.get("element_type") == 1 and _f(p.get("minutes")) > keeper.get(p["team"], (0.0, 0.0))[0]:
                keeper[p["team"]] = (_f(p.get("minutes")), _f(p.get("expected_goals_conceded")))
        have_xg = bool(elements) and sum(xgf.values()) > 0

        def mean(keys: Sequence[str]) -> float:
            vals = [_f(t.get(k)) for t in teams for k in keys if _f(t.get(k)) > 0]
            return sum(vals) / len(vals) if vals else 1.0

        att_mean = mean(["strength_attack_home", "strength_attack_away"])
        def_mean = mean(["strength_defence_home", "strength_defence_away"])
        k = 4.0  # light shrinkage towards average: real differences between teams are large
        self.A: Dict[int, Dict[str, float]] = {}
        self.D: Dict[int, Dict[str, float]] = {}
        self.odds: Dict[Tuple[int, int], Tuple[float, float]] = {}  # (home, away) -> goals, from bookmaker odds
        for t in teams:
            tid = t["id"]
            gp = fx.games_played[tid]
            gf, ga = float(fx.goals_for[tid]), float(fx.goals_against[tid])
            if have_xg and gp:
                gk_min, gk_xgc = keeper.get(tid, (0.0, 0.0))
                xga = gk_xgc * (gp * 90.0 / gk_min) if gk_min >= 90 else ga
                gf = 0.35 * gf + 0.65 * xgf[tid]
                ga = 0.35 * ga + 0.65 * xga
            if core_tm.get(tid):
                # Match-by-match xG, with recent matches counting more (each older match x0.9).
                wsum = xf = xa = g_f = g_a = 0.0
                for j, m in enumerate(reversed(core_tm[tid])):
                    w = 0.9 ** j
                    wsum += w
                    xf += w * m["xgf"]
                    xa += w * m["xga"]
                    g_f += w * m["gf"]
                    g_a += w * m["ga"]
                gp = wsum
                gf = 0.25 * g_f + 0.75 * xf
                ga = 0.25 * g_a + 0.75 * xa
            att_res = ((gf + self.mu * k) / (gp + k)) / self.mu
            dw_res = ((ga + self.mu * k) / (gp + k)) / self.mu
            w_res = _clip(gp / (gp + 4.0), 0.0, 0.85)
            self.A[tid], self.D[tid] = {}, {}
            for venue, hf in (("home", 1.08), ("away", 0.92)):
                sa = _f(t.get(f"strength_attack_{venue}")) or att_mean
                sd = _f(t.get(f"strength_defence_{venue}")) or def_mean
                s_att = (sa / att_mean) ** 3
                s_def = (def_mean / sd) ** 3
                self.A[tid][venue] = w_res * att_res * hf + (1 - w_res) * s_att
                self.D[tid][venue] = w_res * dw_res * (2 - hf) + (1 - w_res) * s_def

    def blend_market(self, mkt: Optional[Dict[str, Any]], weight: float) -> None:
        """Pull each team's attack and defence ratings towards bookmaker-implied ratings (market.ratings),
        keeping the model's home/away split. weight 0 = model only, 1 = market level only."""
        if not mkt or weight <= 0:
            return
        for tid in self.A:
            if tid in mkt["att"] and self.a_avg(tid) > 0 and self.d_avg(tid) > 0:
                fa = (mkt["att"][tid] / self.a_avg(tid)) ** weight
                fd = (mkt["def"][tid] / self.d_avg(tid)) ** weight
                for v in ("home", "away"):
                    self.A[tid][v] *= fa
                    self.D[tid][v] *= fd

    def set_odds(self, home: int, away: int, lh: float, la: float, weight: float) -> None:
        """Use bookmaker-implied goals for one fixture, blended (geometrically) with the model's own."""
        mh, ma = self._lams(home, away)
        self.odds[(home, away)] = (mh ** (1 - weight) * lh ** weight, ma ** (1 - weight) * la ** weight)

    def _lams(self, home: int, away: int) -> Tuple[float, float]:
        return (self.mu * self.A[home]["home"] * self.D[away]["away"],
                self.mu * self.A[away]["away"] * self.D[home]["home"])

    def a_avg(self, tid: int) -> float:
        return (self.A[tid]["home"] + self.A[tid]["away"]) / 2

    def d_avg(self, tid: int) -> float:
        return (self.D[tid]["home"] + self.D[tid]["away"]) / 2

    def fixture(self, team: int, opp: int, home: bool) -> Tuple[float, float]:
        """Return (attack multiplier vs average, expected goals against)."""
        v, ov = ("home", "away") if home else ("away", "home")
        pair = (team, opp) if home else (opp, team)
        if pair in self.odds:
            lh, la = self.odds[pair]
            lam_for, lam_against = (lh, la) if home else (la, lh)
            return lam_for / max(self.mu * self.a_avg(team), 1e-6), lam_against
        att_mult = (self.A[team][v] * self.D[opp][ov]) / max(self.a_avg(team), 1e-6)
        lam_against = self.mu * self.A[opp][ov] * self.D[team][v]
        return att_mult, lam_against


# --------------------------------------------------------------------------- player projections

def start_chance(season: float, apps: Sequence[int], all_games: Sequence[int]) -> float:
    """Chance of starting from season rate and recent starts, latest games counting most.

    `apps` skips games the player missed completely (bans and injuries, which FPL flags cover);
    `all_games` counts them as non-starts (which catches players who have been dropped). Averaging the two
    predicted starts best over GW6-16: Brier 0.186 vs 0.210 for the old season/last-6 blend.
    """
    def avg(xs: Sequence[int], n: int) -> float:
        return sum(xs[-n:]) / len(xs[-n:])

    def recent(xs: Sequence[int]) -> float:
        return 0.2 * avg(xs, 6) + 0.3 * avg(xs, 3) + 0.3 * xs[-1]
    return _clip(0.2 * season + 0.5 * recent(apps) + 0.5 * recent(all_games), 0.0, 1.0)


class PlayerRates:
    __slots__ = (
        "pos", "start_rate", "sub_rate", "mps", "xg90", "xa90", "bonus90", "saves90",
        "yc90", "p_defcon", "form_mult",
    )

    def __init__(self, p: Dict[str, Any], team_games: int, rs: Optional[Dict[str, Any]] = None):
        self.pos = p["element_type"]
        mins = _f(p.get("minutes"))
        n90 = mins / 90.0
        tg = max(team_games, 0)
        starts = p.get("starts")
        if tg == 0:
            self.start_rate = 0.75 if _f(p.get("ep_next")) >= 2 else 0.2
            self.mps = 80.0
        else:
            if starts is None:
                self.start_rate = _clip(mins / (90.0 * tg), 0.0, 1.0)
            else:
                self.start_rate = _clip(_f(starts) / tg, 0.0, 1.0)
            st = _f(starts) if starts is not None else mins / 85.0
            self.mps = _clip(mins / st, 55.0, 90.0) if st > 0 else 70.0
        self.sub_rate = min(1 - self.start_rate, 0.3) if mins > 0 else 0.0
        # Pull small samples towards what the player's price suggests: FPL prices reflect
        # long-run quality, so a cheap player on a hot streak is treated with some caution.
        price = _f(p.get("now_cost")) / 10.0
        w = 6.0
        self.xg90 = (_f(p.get("expected_goals")) + price_prior_xg(self.pos, price) * w) / (n90 + w)
        self.xa90 = (_f(p.get("expected_assists")) + price_prior_xa(self.pos, price) * w) / (n90 + w)
        self.bonus90 = (_f(p.get("bonus")) + PRIOR_BONUS[self.pos] * w) / (n90 + w)
        self.saves90 = (_f(p.get("saves")) + 3.0 * w) / (n90 + w) if self.pos == 1 else 0.0
        self.yc90 = _f(p.get("yellow_cards")) / n90 if n90 >= 3 else 0.12
        self.p_defcon = 0.0
        if self.pos in DEFCON_THRESHOLD and p.get("defensive_contribution") is not None and n90 >= 1:
            dc90 = _f(p.get("defensive_contribution")) / n90
            p_hit = 1.0 / (1.0 + math.exp(-(dc90 - DEFCON_THRESHOLD[self.pos]) / 2.0))
            trust = _clip(n90 / 6.0, 0.0, 1.0)
            self.p_defcon = p_hit * trust
        form = _f(p.get("form"))
        ppg = _f(p.get("points_per_game"))
        self.form_mult = 1.0 + 0.15 * _clip((form - ppg) / max(ppg, 2.0), -1.0, 1.0)
        if rs and rs.get("mins_total", 0) >= 90:
            # Recent underlying form (last 6 league matches): chances, not points. It counts for 40%,
            # and is itself steadied towards the season rate so one big game can't dominate.
            n90r = rs["mins_total"] / 90.0
            rec_xg = (rs["xg"] + self.xg90 * 3.0) / (n90r + 3.0)
            rec_xa = (rs["xa"] + self.xa90 * 3.0) / (n90r + 3.0)
            self.xg90 = 0.6 * self.xg90 + 0.4 * rec_xg
            self.xa90 = 0.6 * self.xa90 + 0.4 * rec_xa
            if rs.get("games", 0) >= 3:
                self.start_rate = start_chance(self.start_rate, rs["apps"], rs["all_games"])
                self.sub_rate = min(1 - self.start_rate, 0.3) if mins > 0 else 0.0
            if self.pos in DEFCON_THRESHOLD and rs.get("defcon"):
                hits = sum(1 for d in rs["defcon"] if d >= DEFCON_THRESHOLD[self.pos])
                self.p_defcon = (hits + self.p_defcon * 3.0) / (len(rs["defcon"]) + 3.0)
            # Underlying numbers now carry form, so points-based form only nudges lightly.
            self.form_mult = 1.0 + 0.5 * (self.form_mult - 1.0)


def availability(p: Dict[str, Any], k: int) -> float:
    """Chance a player is available k gameweeks after the next one."""
    status = p.get("status") or "a"
    if status in ("u", "n"):
        return 0.0
    c = p.get("chance_of_playing_next_round")
    if c is None:
        c = 100 if status == "a" else (0 if status in ("i", "s") else 75)
    c = _f(c) / 100.0
    if k <= 0:
        return c
    if status == "d" and c >= 0.5:
        return 1.0  # a short-term doubt (50%+) is normally back within a week
    return c + (1 - c) * min(1.0, k / 3.0)


def fixture_points(r: PlayerRates, rules: Dict[str, Any], att_mult: float, lam_against: float,
                   lam_against_avg: float, avail: float) -> float:
    ps = r.start_rate * avail
    psub = r.sub_rate * avail
    fmin = r.mps / 90.0
    pos = r.pos
    attack = r.xg90 * rules["goal"][pos] + r.xa90 * rules["assist"]
    pts = ps * 2.0 + psub * 1.0
    pts += ps * fmin * att_mult * attack + psub * 0.25 * att_mult * attack
    p_cs = math.exp(-lam_against)
    if pos in (1, 2):
        cs_ok = 1.0 if r.mps >= 60 else 0.5
        pts += ps * cs_ok * p_cs * rules["cs"][pos]
        exp_pairs = (lam_against - (1 - math.exp(-2 * lam_against)) / 2) / 2
        pts -= ps * fmin * exp_pairs
    elif pos == 3:
        pts += ps * 0.9 * p_cs * rules["cs"][3]
    if pos == 1:
        pts += ps * (r.saves90 / 3.0) * _clip(lam_against / max(lam_against_avg, 0.3), 0.6, 1.6)
    pts += ps * fmin * r.bonus90 * (0.5 + 0.5 * att_mult)
    pts += ps * r.p_defcon * rules["defcon"]
    pts -= ps * fmin * r.yc90
    return max(pts * r.form_mult, 0.0)


class Projector:
    def __init__(self, bootstrap: Dict[str, Any], fx: FixtureIndex, horizon: List[int],
                 recent: Optional[Dict[int, Dict[str, Any]]] = None, core: Optional[Dict[str, Any]] = None,
                 competition: Optional[Dict[int, Dict[str, Any]]] = None,
                 briefing: Optional[Dict[int, Tuple[float, float]]] = None,
                 scout: Optional[Dict[int, float]] = None,
                 market: Optional[Dict[str, Any]] = None):
        self.scout = scout or {}  # pid -> multiplier on next GW's projection from the scout's outlook
        self.teams = {t["id"]: t for t in bootstrap.get("teams") or []}
        self.fx = fx
        self.competition = competition or {}
        self.briefing = briefing or {}  # pid -> (start chance 0-1 from the team-news briefing, weight)
        self.recent = recent or {}
        self.total_players = max(_f(bootstrap.get("total_players"), 10_000_000), 1.0)
        self.core = core
        self.tm = TeamModel(bootstrap.get("teams") or [], fx, bootstrap.get("elements") or [], core)
        if market:
            self.tm.blend_market(market.get("ratings"), MARKET_WEIGHT)
            # Odds already published for a fixture in the horizon: blend those goals in directly.
            in_horizon = {(f["team_h"], f["team_a"]) for f in fx.fixtures
                          if f.get("event") in horizon and not f.get("finished")}
            for pair, (lh, la) in (market.get("upcoming") or {}).items():
                if pair in in_horizon:
                    self.tm.set_odds(pair[0], pair[1], lh, la, MARKET_WEIGHT)
        self.rules = scoring_rules(bootstrap)
        self.horizon = horizon
        self.xpts: Dict[int, List[float]] = {}
        self.rates: Dict[int, PlayerRates] = {}
        for p in bootstrap.get("elements") or []:
            self.xpts[p["id"]] = self._project(p)

    def _project(self, p: Dict[str, Any]) -> List[float]:
        team = p["team"]
        rs = core_insights.recent_summary(self.core, p["id"], team=team)
        r = PlayerRates(p, self.fx.games_played[team], rs)
        # Signal 1: recent minutes. Weight the last few matches equally with the whole season,
        # so a player who has been dropped or rotated is caught quickly. (Match data already covers this.)
        rec = None if rs else self.recent.get(p["id"])
        if rec and rec.get("games", 0) >= 3:
            r.start_rate = 0.5 * r.start_rate + 0.5 * rec["start_rate"]
            r.sub_rate = min(1 - r.start_rate, 0.3) if _f(p.get("minutes")) > 0 else 0.0
        comp = self.competition.get(p["id"])
        if comp:  # an established player in their position is fit again
            r.start_rate *= comp["mult"]
            r.sub_rate = min(1 - r.start_rate, 0.3)
        self.rates[p["id"]] = r
        lam_avg = self.tm.mu * self.tm.d_avg(team)
        out: List[float] = []
        for k, ev in enumerate(self.horizon):
            av = availability(p, k)
            if k == 0 and p["id"] in self.briefing:
                # Blend the briefing's start chance with the model's, weighted by its confidence.
                target, weight = self.briefing[p["id"]]
                model_start = r.start_rate * av
                blended = weight * target + (1 - weight) * model_start
                av = _clip(blended / max(r.start_rate, 0.05), 0.0, min(1.5, 1.0 / max(r.start_rate, 0.05)))
            total = 0.0
            for g in self.fx.get(team, ev):
                if g["opp"] not in self.tm.A:
                    continue
                att_mult, lam_against = self.tm.fixture(team, g["opp"], g["home"])
                if is_derby(self.teams.get(team, {}), self.teams.get(g["opp"], {})):
                    att_mult = 1 + (att_mult - 1) * DERBY_DAMPING
                    lam_against = lam_avg + (lam_against - lam_avg) * DERBY_DAMPING
                rest = midweek_rest(self.core, team, g.get("kickoff")) if k == 0 else None
                if rest is not None and rest <= MIDWEEK_REST_DAYS:
                    r_mid = PlayerRates.__new__(PlayerRates)
                    for slot in PlayerRates.__slots__:
                        setattr(r_mid, slot, getattr(r, slot))
                    if r.pos != 1:
                        r_mid.start_rate = r.start_rate * MIDWEEK_START_MULT
                    r_mid.form_mult = r.form_mult * MIDWEEK_FORM_MULT
                    total += fixture_points(r_mid, self.rules, att_mult, lam_against, lam_avg, av)
                    continue
                total += fixture_points(r, self.rules, att_mult, lam_against, lam_avg, av)
            out.append(total)
        if out and p["id"] in self.scout:  # the scout's gut feel, this gameweek only
            out[0] *= self.scout[p["id"]]
        # Signal 2: transfer momentum. The crowd often reacts to team news before the flags do.
        # Capped at +/-4% so it nudges rather than drives the projection.
        net = _f(p.get("transfers_in_event")) - _f(p.get("transfers_out_event"))
        owners = max(_f(p.get("selected_by_percent")) * self.total_players / 100.0, 20000.0)
        mom = 1.0 + 0.04 * math.tanh(5.0 * net / owners)
        out = [x * mom for x in out]
        # Early in the season, lean on the game's own next-week estimate (ep_next). Later it adds
        # nothing: ep_next is essentially recent form, which the model already uses.
        ep = _f(p.get("ep_next"), -1.0)
        if out and out[0] > 0.2 and ep >= 0 and self.fx.games_played[team] < 4:
            w = 0.6
            scale = _clip(ep / out[0], 0.6, 1.6) if ep > 0 else 0.6
            calib = 1 + w * (scale - 1)
            out = [x * calib for x in out]
        return out


# --------------------------------------------------------------------------- scout factors

RIVALS = {frozenset(x) for x in [
    ("EVE", "LIV"), ("MCI", "MUN"), ("LIV", "MUN"), ("ARS", "TOT"), ("ARS", "CHE"), ("CHE", "TOT"),
    ("NEW", "SUN"), ("CRY", "BHA"), ("LEE", "MUN"), ("CHE", "FUL"), ("BRE", "FUL"), ("CHE", "BRE"),
    ("WHU", "TOT"), ("WHU", "CHE"), ("WHU", "MIL"), ("AVL", "BIR"), ("AVL", "WOL"), ("NFO", "DER"),
    ("HUL", "LEE"), ("COV", "AVL"), ("LIV", "MCI"), ("ARS", "MUN"), ("BOU", "SOU"), ("LEI", "NFO"),
]}
DERBY_DAMPING = 0.67   # derbies are tighter: the favourite's edge is cut by a third (PL 2008-26, see changelog)
MARKET_WEIGHT = 0.5   # bookmaker-implied team strength and odds, blended with the model (backtest GW6-13)
CAPTAIN_MARGIN = 1.0   # captain: within this of the top projection, prefer the likelier return (audit GW3-14)
MIDWEEK_REST_DAYS = 3.5  # a midweek game this close before means tired legs and rotation
MIDWEEK_START_MULT = 0.97  # regulars start about as often after a midweek game (88% vs 86%, GW6-16)
MIDWEEK_FORM_MULT = 0.97
SCOUT_STEP = 0.0       # scout outlooks are logged as gut calls, not applied (GW12: 1 of 5 team outlooks right; see MODEL_CHANGELOG)


def is_derby(a: Dict[str, Any], b: Dict[str, Any]) -> bool:
    return frozenset((a.get("short_name"), b.get("short_name"))) in RIVALS


def midweek_rest(core: Optional[Dict[str, Any]], team: int, kickoff: Optional[str]) -> Optional[float]:
    """Days between the team's last midweek (European or cup) game and this league kick-off."""
    if not core or not kickoff:
        return None
    try:
        ko = datetime.fromisoformat(str(kickoff).replace("Z", "+00:00"))
    except ValueError:
        return None
    best = None
    for t in (core.get("euro") or {}).get(team, []):
        try:
            d = datetime.fromisoformat(str(t).replace("Z", "+00:00"))
        except ValueError:
            continue
        if d.tzinfo is None:
            d = d.replace(tzinfo=timezone.utc)
        gap = (ko - d).total_seconds() / 86400
        if 0 < gap <= 6 and (best is None or gap < best):
            best = gap
    return best


# --------------------------------------------------------------------------- player lookup

def resolve_player(ref: Any, elements: Dict[int, Dict[str, Any]], teams: Dict[int, Dict[str, Any]],
                   prefer: Sequence[int] = (), exclude: Sequence[int] = ()) -> Optional[int]:
    """Find a player from an FPL id, a name ("Barry"), or a name with club ("Palmer (CHE)")."""
    if ref is None:
        return None
    if isinstance(ref, int) or str(ref).strip().isdigit():
        pid = int(ref)
        return pid if pid in elements else None
    import unicodedata

    def norm(x: str) -> str:
        return unicodedata.normalize("NFKD", x or "").encode("ascii", "ignore").decode().lower().strip()

    text = str(ref)
    club = None
    m = re.match(r"^(.*?)\s*\(([^)]+)\)\s*$", text)
    if m:
        text, club = m.group(1), norm(m.group(2))
    want = norm(text)
    cands = []
    for pid, p in elements.items():
        names = {norm(p.get("web_name", "")), norm(p.get("second_name", "")),
                 norm(f"{p.get('first_name', '')} {p.get('second_name', '')}")}
        if want in names:
            t = teams.get(p["team"], {})
            if club and club not in (norm(t.get("short_name", "")), norm(t.get("name", ""))):
                continue
            cands.append(pid)
    cands = [c for c in cands if c not in exclude] or cands
    if not cands:
        return None
    for c in cands:
        if c in prefer:
            return c
    return max(cands, key=lambda c: _f(elements[c].get("selected_by_percent")))


# --------------------------------------------------------------------------- competition for places

REGULAR_PRICE = {1: 5.0, 2: 5.0, 3: 6.0, 4: 6.5}  # a player this pricey is normally a first-choice starter
DISPLACED_START_MULT = 0.65  # chance of starting kept by a stand-in when the regular is back
BRIEFING_WEIGHT = {"high": 0.9, "medium": 0.6, "low": 0.3}  # how much a team-news verdict overrides the model


def competition_for_places(elements: Dict[int, Dict[str, Any]], core: Optional[Dict[str, Any]]) -> Dict[int, Dict[str, Any]]:
    """Find stand-ins at risk because an established player in their position is fit again.

    A "returner" is available now (or 75%+), priced like a regular starter, and hasn't played in the
    team's last 3 league matches. The cheapest player who has been starting in that position is the
    likeliest to drop out, so their chance of starting is reduced.
    """
    if not core or not core.get("player_matches"):
        return {}
    by_team_pos: Dict[Tuple[int, int], List[Dict[str, Any]]] = defaultdict(list)
    for p in elements.values():
        by_team_pos[(p["team"], p["element_type"])].append(p)
    out: Dict[int, Dict[str, Any]] = {}
    for (team, pos_id), players in by_team_pos.items():
        starters = []
        for p in players:
            rs = core_insights.recent_summary(core, p["id"], 3)
            if rs and rs["starts"] >= 2:
                starters.append(p)
        for r in players:
            status = r.get("status") or "a"
            fit = status == "a" or _f(r.get("chance_of_playing_next_round"), 0) >= 75
            price = _f(r.get("now_cost")) / 10.0
            rs = core_insights.recent_summary(core, r["id"], 3)
            recent_mins = rs["mins_total"] if rs else 0.0
            if not fit or price < REGULAR_PRICE[pos_id] or recent_mins > 0 or r in starters:
                continue
            cands = [s_ for s_ in starters if s_["id"] not in out and _f(s_.get("now_cost")) / 10.0 <= price - 0.5]
            if not cands:
                continue
            victim = min(cands, key=lambda s_: (_f(s_.get("now_cost")), _f(s_.get("total_points"))))
            out[victim["id"]] = {"returner": r["id"], "returner_name": r.get("web_name"), "returner_price": price,
                                 "mult": DISPLACED_START_MULT}
    return out


# --------------------------------------------------------------------------- lineup optimisation

FORMATIONS = [(d, m, 10 - d - m) for d in range(3, 6) for m in range(2, 6) if 1 <= 10 - d - m <= 3]


def best_xi(squad: Sequence[int], pos: Dict[int, int], pts: Dict[int, float]) -> Dict[str, Any]:
    by_pos: Dict[int, List[int]] = defaultdict(list)
    for pid in squad:
        by_pos[pos[pid]].append(pid)
    for k in by_pos:
        by_pos[k].sort(key=lambda i: pts.get(i, 0.0), reverse=True)
    best: Optional[Tuple[float, Tuple[int, int, int]]] = None
    for d, m, f in FORMATIONS:
        if len(by_pos[2]) < d or len(by_pos[3]) < m or len(by_pos[4]) < f or not by_pos[1]:
            continue
        total = sum(pts.get(i, 0.0) for i in by_pos[1][:1] + by_pos[2][:d] + by_pos[3][:m] + by_pos[4][:f])
        if best is None or total > best[0] + 1e-9:
            best = (total, (d, m, f))
    if best is None:
        return {"xi": list(squad)[:11], "bench": list(squad)[11:], "total": 0.0, "formation": "?", "captain": None,
                "vice": None, "with_captain": 0.0}
    d, m, f = best[1]
    xi = by_pos[1][:1] + by_pos[2][:d] + by_pos[3][:m] + by_pos[4][:f]
    bench_out = sorted(by_pos[2][d:] + by_pos[3][m:] + by_pos[4][f:], key=lambda i: pts.get(i, 0.0), reverse=True)
    bench = by_pos[1][1:2] + bench_out
    ranked = sorted(xi, key=lambda i: (pos[i] != 1, pts.get(i, 0.0)), reverse=True)  # keepers last
    cap = ranked[0] if ranked else None
    vice = ranked[1] if len(ranked) > 1 else None
    total = best[0]
    return {
        "xi": xi, "bench": bench, "formation": f"{d}-{m}-{f}", "captain": cap, "vice": vice,
        "total": total, "with_captain": total + (pts.get(cap, 0.0) if cap else 0.0),
        "bench_total": sum(pts.get(i, 0.0) for i in bench),
    }


def squad_value(squad: Sequence[int], pos: Dict[int, int], xpts: Dict[int, List[float]], n: int) -> float:
    """Weighted points of the best XI plus captain over the next n weeks, with a little credit for the bench."""
    total = 0.0
    for k in range(n):
        pts = {i: xpts[i][k] if k < len(xpts[i]) else 0.0 for i in squad}
        res = best_xi(squad, pos, pts)
        total += WEIGHTS[k] * (res["with_captain"] + 0.1 * res.get("bench_total", 0.0))
    return total


# --------------------------------------------------------------------------- selling prices & free transfers

def selling_prices(squad: Sequence[int], elements: Dict[int, Dict[str, Any]],
                   transfers: Optional[List[Dict[str, Any]]], fh_events: set) -> Dict[int, int]:
    """FPL selling price: purchase price plus half of any rise (rounded down); full value of any fall."""
    bought: Dict[int, int] = {}
    for t in sorted(transfers or [], key=lambda t: t.get("event") or 0):
        if t.get("event") in fh_events:
            continue
        bought[t.get("element_in")] = int(_f(t.get("element_in_cost")))
    out: Dict[int, int] = {}
    for pid in squad:
        el = elements[pid]
        now = int(_f(el.get("now_cost")))
        purchase = bought.get(pid, now - int(_f(el.get("cost_change_start"))))
        out[pid] = purchase + (now - purchase) // 2 if now > purchase else now
    return out


def estimate_free_transfers(history: Dict[str, Any], chips_by_event: Dict[int, str]) -> int:
    rows = sorted(history.get("current") or [], key=lambda r: r.get("event") or 0)
    if not rows:
        return 1
    ft = 1
    for row in rows[1:]:
        ev = row.get("event")
        made = int(_f(row.get("event_transfers")))
        if chips_by_event.get(ev) in ("wildcard", "freehit"):
            ft = min(5, ft + 1)
        else:
            ft = min(5, max(ft - made, 0) + 1)
    return ft


# --------------------------------------------------------------------------- transfers

def _club_ok(squad: Sequence[int], elements: Dict[int, Dict[str, Any]]) -> bool:
    c = Counter(elements[i]["team"] for i in squad)
    return all(v <= MAX_PER_CLUB for v in c.values())


def transfer_options(squad: List[int], elements: Dict[int, Dict[str, Any]], pos: Dict[int, int],
                     xpts: Dict[int, List[float]], sell: Dict[int, int], bank: int,
                     pools: Dict[int, List[int]], locked: Optional[set] = None) -> Dict[str, Any]:
    locked = locked or set()
    n = min(TRANSFER_HORIZON, len(next(iter(xpts.values()), [])))
    hsum = {i: sum(WEIGHTS[k] * v for k, v in enumerate(xpts[i][:n])) for i in xpts}
    base = squad_value(squad, pos, xpts, n)
    owned = set(squad)
    team_count = Counter(elements[i]["team"] for i in squad)

    # Singles: screen with a quick estimate, then score properly.
    singles_raw = []
    for out in squad:
        if out in locked:
            continue
        budget = bank + sell[out]
        p_out = pos[out]
        for cand in pools[p_out]:
            if cand in owned or elements[cand]["now_cost"] > budget:
                continue
            t_in = elements[cand]["team"]
            if t_in != elements[out]["team"] and team_count[t_in] >= MAX_PER_CLUB:
                continue
            singles_raw.append((hsum[cand] - hsum[out], out, cand))
    singles_raw.sort(reverse=True)
    singles = []
    seen = set()
    for _, out, cand in singles_raw[:90]:
        new = [cand if i == out else i for i in squad]
        gain = squad_value(new, pos, xpts, n) - base
        singles.append({"out": out, "in": [cand], "outs": [out], "gain": gain,
                        "bank_after": bank + sell[out] - elements[cand]["now_cost"]})
        seen.add((out, cand))
    singles.sort(key=lambda s: s["gain"], reverse=True)

    # Doubles: try every pair of outgoing players, so a downgrade can fund an upgrade.
    doubles_raw = []
    for a_i in range(len(squad)):
        for b_i in range(a_i + 1, len(squad)):
            o1, o2 = squad[a_i], squad[b_i]
            if o1 in locked or o2 in locked:
                continue
            budget = bank + sell[o1] + sell[o2]
            base_h = hsum[o1] + hsum[o2]
            tc = team_count.copy()
            tc[elements[o1]["team"]] -= 1
            tc[elements[o2]["team"]] -= 1
            p1 = [c for c in pools[pos[o1]][:35] if c not in owned]
            p2 = [c for c in pools[pos[o2]][:35] if c not in owned]
            for c1 in p1:
                cost1 = elements[c1]["now_cost"]
                if cost1 > budget:
                    continue
                t1 = elements[c1]["team"]
                if tc[t1] + 1 > MAX_PER_CLUB:
                    continue
                for c2 in p2:
                    if c2 == c1 or cost1 + elements[c2]["now_cost"] > budget:
                        continue
                    t2 = elements[c2]["team"]
                    if tc[t2] + 1 + (1 if t2 == t1 else 0) > MAX_PER_CLUB:
                        continue
                    doubles_raw.append((hsum[c1] + hsum[c2] - base_h, o1, o2, c1, c2))
    doubles_raw.sort(reverse=True)
    doubles = []
    seen2 = set()
    for _, o1, o2, c1, c2 in doubles_raw[:400]:
        key = (frozenset((o1, o2)), frozenset((c1, c2)))
        if key in seen2:
            continue
        seen2.add(key)
        new = [c1 if i == o1 else c2 if i == o2 else i for i in squad]
        gain = squad_value(new, pos, xpts, n) - base
        doubles.append({"outs": [o1, o2], "in": [c1, c2], "gain": gain,
                        "bank_after": bank + sell[o1] + sell[o2] - elements[c1]["now_cost"] - elements[c2]["now_cost"]})
        if len(doubles) >= 60:
            break
    doubles.sort(key=lambda s: s["gain"], reverse=True)
    return {"singles": singles[:12], "doubles": doubles[:8], "horizon": n, "hsum": hsum, "base": base}


def pick_plan(opts: Dict[str, Any], ft: int) -> Dict[str, Any]:
    roll = 0.0 if ft >= 5 else ROLL_VALUE
    plans = [{"kind": "roll", "transfers": 0, "hits": 0, "gain": 0.0, "net": roll, "moves": None}]
    if opts["singles"]:
        s = opts["singles"][0]
        hits = max(0, 1 - ft) * HIT_COST
        plans.append({"kind": "single", "transfers": 1, "hits": hits, "gain": s["gain"],
                      "net": s["gain"] - hits - HIT_MARGIN * hits / HIT_COST + (roll if ft >= 2 else 0.0), "moves": s})
    if opts["doubles"]:
        d = opts["doubles"][0]
        hits = max(0, 2 - ft) * HIT_COST
        plans.append({"kind": "double", "transfers": 2, "hits": hits, "gain": d["gain"],
                      "net": d["gain"] - hits - HIT_MARGIN * hits / HIT_COST + (roll if ft >= 3 else 0.0), "moves": d})
    best = max(plans, key=lambda p: p["net"])
    # Projections are uncertain: prefer the plan with fewer transfers unless the bigger one is clearly better.
    for p in sorted(plans, key=lambda p: p["transfers"]):
        if p["transfers"] < best["transfers"] and p["net"] >= best["net"] - PREFER_FEWER_MARGIN:
            best = p
            break
    return {"best": best, "plans": plans, "roll_value": roll}


# --------------------------------------------------------------------------- squad builder (Wildcard / Free Hit)

def build_squad(elements: Dict[int, Dict[str, Any]], pos: Dict[int, int], pools: Dict[int, List[int]],
                score: Dict[int, float], budget: int, owned: Optional[set] = None, sell: Optional[Dict[int, int]] = None,
                loyalty: float = 0.0, keep_gk: Optional[int] = None) -> Tuple[List[int], float]:
    """Best 15 for a budget, built the way a sensible manager would:
    spend on the starting XI, fill the bench with cheap players (a cheap backup keeper), use the
    money, count selling prices for players you own, and keep owned players unless clearly beaten."""
    owned = owned or set()
    sell = sell or {}
    pts = {i: v + QUALITY_PER_M * elements[i]["now_cost"] / 10.0 for i, v in score.items()}
    for i in owned:
        if i in pts:
            pts[i] += loyalty  # a replacement has to beat an owned player by a margin

    def price(i: int) -> int:
        return sell.get(i, elements[i]["now_cost"]) if i in owned else elements[i]["now_cost"]

    def value(sq: List[int]) -> float:
        r = best_xi(sq, pos, pts)
        return r["with_captain"] + 0.03 * r["bench_total"]

    def cost(sq: List[int]) -> int:
        return sum(price(i) for i in sq)

    def clubs_ok(sq: List[int]) -> bool:
        return max(Counter(elements[i]["team"] for i in sq).values()) <= MAX_PER_CLUB

    cand = {pp: list(dict.fromkeys(pools[pp] + [i for i in owned if pos.get(i) == pp])) for pp in (1, 2, 3, 4)}

    squad: List[int] = []
    clubs: Counter = Counter()
    for p_id in (1, 2, 3, 4):
        for c in sorted(cand[p_id], key=lambda i: pts.get(i, 0.0), reverse=True):
            if sum(1 for i in squad if pos[i] == p_id) >= SQUAD_COUNT[p_id]:
                break
            if clubs[elements[c]["team"]] >= MAX_PER_CLUB:
                continue
            squad.append(c)
            clubs[elements[c]["team"]] += 1

    def swap(sq: List[int], out: int, inn: int) -> List[int]:
        return [inn if i == out else i for i in sq]

    def fodder_bench(sq: List[int]) -> List[int]:
        """Replace bench players with the cheapest sensible options, freeing money for the XI."""
        xi = set(best_xi(sq, pos, pts)["xi"])
        for b in [i for i in sq if i not in xi]:
            if pos[b] == 1 and keep_gk and keep_gk not in sq:
                new = swap(sq, b, keep_gk)
                if clubs_ok(new):
                    sq = new
                    continue
            if price(b) <= FODDER_GK_MAX and pos[b] == 1:
                continue
            cheap = sorted([c for c in cand[pos[b]] if c not in sq and price(c) < price(b)],
                           key=lambda c: (price(c), -pts.get(c, 0.0)))
            for c in cheap[:6]:
                new = swap(sq, b, c)
                if clubs_ok(new) and set(best_xi(new, pos, pts)["xi"]) == xi:
                    sq = new
                    break
        return sq

    for _ in range(40):  # 1) get under budget with the least damage
        over = cost(squad) - budget
        if over <= 0:
            break
        cur = value(squad)
        best_move = None
        for out in squad:
            for c in cand[pos[out]]:
                if c in squad or price(c) >= price(out):
                    continue
                new = swap(squad, out, c)
                if not clubs_ok(new):
                    continue
                ratio = (cur - value(new)) / min(price(out) - price(c), over)
                if best_move is None or ratio < best_move[0]:
                    best_move = (ratio, new)
        if best_move is None:
            break
        squad = best_move[1]

    squad = fodder_bench(squad)  # 2) cheap bench

    for _ in range(40):  # 3) spend what's left on the XI
        spare = budget - cost(squad)
        cur = value(squad)
        best_move = None
        for out in squad:
            for c in cand[pos[out]]:
                if c in squad or price(c) - price(out) > spare:
                    continue
                new = swap(squad, out, c)
                if not clubs_ok(new):
                    continue
                gain = value(new) - cur
                if gain > 0.05 and (best_move is None or gain > best_move[0]):
                    best_move = (gain, new)
        if best_move is None:
            break
        squad = best_move[1]
    squad = fodder_bench(squad)
    raw = best_xi(squad, pos, score)
    return squad, raw["with_captain"] + 0.03 * raw["bench_total"]


# --------------------------------------------------------------------------- main entry point

def build_advice(bootstrap: Dict[str, Any], fixtures: List[Dict[str, Any]], entry: Dict[str, Any],
                 history: Dict[str, Any], picks: Dict[str, Any],
                 transfers: Optional[List[Dict[str, Any]]] = None,
                 notes: Optional[List[str]] = None,
                 recent: Optional[Dict[int, Dict[str, Any]]] = None,
                 core: Optional[Dict[str, Any]] = None,
                 briefing: Optional[Dict[str, Any]] = None,
                 pending: Optional[Dict[str, Any]] = None,
                 results: Optional[List[Any]] = None,
                 market: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    notes = list(notes or [])
    events = bootstrap.get("events") or []
    ev_by_id = {e["id"]: e for e in events}
    nxt = next((e for e in events if e.get("is_next")), None)
    if nxt is None:
        return {"error": "There is no upcoming gameweek. The season may be over."}
    next_gw = nxt["id"]
    last_gw = max(ev_by_id)
    horizon = [g for g in range(next_gw, min(next_gw + HORIZON, last_gw + 1))]

    teams = {t["id"]: t for t in bootstrap.get("teams") or []}
    elements = {p["id"]: p for p in bootstrap.get("elements") or []}
    pos = {i: p["element_type"] for i, p in elements.items()}
    fx = FixtureIndex(fixtures)
    recent = recent or {}

    def recent_view(pid: int) -> Optional[Dict[str, Any]]:
        rs = core_insights.recent_summary(core, pid)
        if not rs:
            return None
        n90 = rs["mins_total"] / 90.0
        return {"games": rs["games"], "starts": rs["starts"], "minutes": rs["minutes"],
                "xg": _r(rs["xg"]), "xa": _r(rs["xa"]), "shots": int(rs["shots"]),
                "xgi90": _r((rs["xg"] + rs["xa"]) / n90) if n90 >= 1 else None}

    def recent_starts(pid: int) -> Optional[str]:
        rs = core_insights.recent_summary(core, pid)
        if rs:
            return f"{rs['starts']}/{rs['games']}"
        return f"{recent[pid]['starts']}/{recent[pid]['games']}" if pid in recent else None

    competition = competition_for_places(elements, core)
    # Team-news briefing written by Claude from the collected news (only for this gameweek).
    brief = briefing if briefing and briefing.get("gameweek") == next_gw else None
    brief_players = {int(b["id"]): b for b in (brief or {}).get("players") or [] if int(b.get("id", 0)) in elements}
    brief_adj: Dict[int, Tuple[float, float]] = {}
    for pid_b, b in brief_players.items():
        if b.get("start_chance") is None:
            continue
        weight = BRIEFING_WEIGHT.get(str(b.get("confidence", "medium")).lower(), 0.6)
        brief_adj[pid_b] = (_clip(_f(b["start_chance"]) / 100.0, 0.0, 1.0), weight)
    scout_mult: Dict[int, float] = {}
    for t in (brief or {}).get("teams") or []:
        tid_s = next((tid for tid, tt in teams.items() if tt.get("short_name") == t.get("team")), None)
        if tid_s is None or t.get("outlook") is None:
            continue
        for pid_t, el in elements.items():
            if el["team"] == tid_s:
                scout_mult[pid_t] = 1 + SCOUT_STEP * _clip(_f(t["outlook"]), -2, 2)
    for pid_b, b in brief_players.items():
        if b.get("outlook") is not None:
            scout_mult[pid_b] = scout_mult.get(pid_b, 1.0) * (1 + SCOUT_STEP * _clip(_f(b["outlook"]), -2, 2))
    proj = Projector(bootstrap, fx, horizon, recent, core, competition, brief_adj, scout_mult, market)
    xpts = proj.xpts
    total_players = int(_f(bootstrap.get("total_players"), 10_000_000))

    # ---- squad
    raw_picks = sorted(picks.get("picks") or [], key=lambda p: p.get("position", 99))
    squad = [p["element"] for p in raw_picks if p["element"] in elements]
    current_xi = [p["element"] for p in raw_picks if p.get("position", 99) <= 11]
    current_cap = next((p["element"] for p in raw_picks if p.get("is_captain")), None)
    eh = picks.get("entry_history") or {}
    hist_rows = sorted(history.get("current") or [], key=lambda r: r.get("event") or 0)
    bank = int(_f(hist_rows[-1].get("bank") if hist_rows else eh.get("bank")))

    chips_used = history.get("chips") or []
    chips_by_event = {c.get("event"): c.get("name") for c in chips_used}
    fh_events = {c.get("event") for c in chips_used if c.get("name") == "freehit"}
    sell = selling_prices(squad, elements, transfers, fh_events)
    if transfers is None:
        notes.append("Selling prices are estimated from start-of-season prices.")
    ft = estimate_free_transfers(history, chips_by_event)

    # Transfers already made for the next gameweek. FPL's public data only shows them after the
    # deadline, so they're listed in pending_transfers.json and applied here until then.
    pending_applied: List[Dict[str, Any]] = []
    pending_problems: List[str] = []
    if pending and pending.get("gameweek") == next_gw and int(_f(eh.get("event"))) < next_gw:
        for mv in pending.get("moves") or []:
            o = resolve_player(mv.get("out"), elements, teams, prefer=squad)
            i = resolve_player(mv.get("in"), elements, teams, exclude=squad)
            if o is None or o not in squad:
                pending_problems.append(f"couldn't find '{mv.get('out')}' in your squad")
                continue
            if i is None:
                pending_problems.append(f"couldn't find '{mv.get('in')}'")
                continue
            if pos[i] != pos[o]:
                pending_problems.append(f"{elements[o]['web_name']} and {elements[i]['web_name']} play different positions")
                continue
            bank += sell[o] - int(_f(elements[i].get("now_cost")))
            squad[squad.index(o)] = i
            if o in current_xi:
                current_xi[current_xi.index(o)] = i
            if current_cap == o:
                current_cap = i
            sell[i] = int(_f(elements[i].get("now_cost")))
            del sell[o]
            pending_applied.append({"out": elements[o]["web_name"], "in": elements[i]["web_name"]})
        if pending_applied:
            hits = max(0, len(pending_applied) - ft) * HIT_COST
            notes.insert(0, "Includes the transfers you've made for GW{}: {}{}.".format(
                next_gw, ", ".join(f"{m['out']} → {m['in']}" for m in pending_applied),
                f" (a −{hits} hit)" if hits else ""))
            ft = max(0, ft - len(pending_applied))
        # Optional: the starting XI and captain you've set, so the advice checks your actual lineup.
        if pending.get("starting"):
            xi_ids = [resolve_player(n, elements, teams, prefer=squad) for n in pending["starting"]]
            if len(xi_ids) == 11 and all(x in squad for x in xi_ids):
                current_xi = xi_ids
            else:
                pending_problems.append("the starting XI needs 11 players from your squad")
        if pending.get("captain"):
            c = resolve_player(pending["captain"], elements, teams, prefer=squad)
            if c in squad:
                current_cap = c
        for prob in pending_problems:
            notes.insert(0, f"Pending transfer skipped: {prob}. Check pending_transfers.json.")
    squad_sell_value = sum(sell.values())

    h2h_cache: Dict[Tuple[int, int], Optional[str]] = {}

    def fixtures_for(team: int, gws: Sequence[int]) -> List[List[Dict[str, Any]]]:
        out = []
        for g in gws:
            cell = []
            for f in fx.get(team, g):
                o = teams.get(f["opp"], {})
                c = {"opp": o.get("short_name", "?"), "home": f["home"], "fdr": f["fdr"]}
                if is_derby(teams.get(team, {}), o):
                    c["derby"] = True
                if results:
                    key = (team, f["opp"])
                    if key not in h2h_cache:
                        rec = history_mod.head_to_head(results, teams.get(team, {}).get("name", ""), o.get("name", ""))
                        h2h_cache[key] = rec["text"] if rec else None
                    if h2h_cache[key]:
                        c["h2h"] = h2h_cache[key]  # context only: past meetings don't predict beyond team strength
                if g == next_gw:
                    rest = midweek_rest(core, team, f.get("kickoff"))
                    if rest is not None and rest <= MIDWEEK_REST_DAYS:
                        c["midweek_rest"] = round(rest, 1)
                cell.append(c)
            out.append(cell)
        return out

    # Replacement level: what a cheap regular starter in each position projects over the horizon.
    cheap_cap = {1: 45, 2: 45, 3: 50, 4: 55}
    replacement: Dict[int, float] = {}
    for pp in (1, 2, 3, 4):
        vals = sorted(sum(xpts[i][:TRANSFER_HORIZON]) for i, el in elements.items()
                      if pos[i] == pp and int(_f(el.get("now_cost"))) <= cheap_cap[pp]
                      and proj.rates[i].start_rate >= 0.7 and (el.get("status") or "a") == "a")
        replacement[pp] = vals[int(len(vals) * 0.75)] if vals else 0.0

    def captain_stats(pid: int) -> Dict[str, Any]:
        """Start probability, chance of a return (goal or assist), chance of a haul (2+), floor and ceiling."""
        el = elements[pid]
        r = proj.rates[pid]
        av = availability(el, 0)
        ps = _clip(r.start_rate * av, 0.0, 1.0)
        lam = 0.0
        for g in fx.get(el["team"], next_gw):
            am, _ = proj.tm.fixture(el["team"], g["opp"], g["home"])
            lam += (r.xg90 + r.xa90) * (r.mps / 90.0) * am
        p_ret = ps * (1 - math.exp(-lam))
        p_haul = ps * (1 - math.exp(-lam) * (1 + lam))
        floor = 2.0 * ps
        goal = proj.rules["goal"][pos[pid]]
        ceiling = 2 + goal + 3 + 3 if pos[pid] >= 3 else 2 + proj.rules["cs"][pos[pid]] + goal + 3
        return {"start_prob": int(round(ps * 100)), "p_return": int(round(p_ret * 100)),
                "p_haul": int(round(p_haul * 100)), "floor": _r(floor, 1), "ceiling": ceiling}

    def set_pieces(el: Dict[str, Any]) -> Dict[str, Any]:
        out = {}
        for key, label in (("penalties_order", "pens"), ("direct_freekicks_order", "fk"),
                           ("corners_and_indirect_freekicks_order", "corners")):
            if el.get(key):
                out[label] = int(el[key])
        return out

    def player_view(pid: int) -> Dict[str, Any]:
        p = elements[pid]
        t = teams.get(p["team"], {})
        xs = xpts[pid]
        net = int(_f(p.get("transfers_in_event"))) - int(_f(p.get("transfers_out_event")))
        owners = max(_f(p.get("selected_by_percent")) * total_players / 100.0, 1.0)
        return {
            "id": pid,
            "name": p.get("web_name"),
            "full_name": f"{p.get('first_name', '')} {p.get('second_name', '')}".strip(),
            "team": t.get("short_name", "?"),
            "team_id": p["team"],
            "pos": POS[p["element_type"]],
            "pos_id": p["element_type"],
            "price": _price(p.get("now_cost")),
            "form": _f(p.get("form")),
            "ppg": _f(p.get("points_per_game")),
            "total_points": int(_f(p.get("total_points"))),
            "minutes": int(_f(p.get("minutes"))),
            "xg": _f(p.get("expected_goals")),
            "xa": _f(p.get("expected_assists")),
            "goals": int(_f(p.get("goals_scored"))),
            "assists": int(_f(p.get("assists"))),
            "selected": _f(p.get("selected_by_percent")),
            "status": p.get("status") or "a",
            "chance": p.get("chance_of_playing_next_round"),
            "news": p.get("news") or "",
            "xpts": [_r(x) for x in xs],
            "xpts_next": _r(xs[0]) if xs else 0.0,
            "xpts_h": _r(sum(xs[:TRANSFER_HORIZON])),
            "fixtures": fixtures_for(p["team"], horizon),
            "net_transfers": net,
            "price_trend": "rising" if net / owners > 0.04 and net > 20000 else "falling" if net / owners < -0.04 and net < -20000 else "",
            "cost_change_event": _price(p.get("cost_change_event")),
            "set_pieces": set_pieces(p),
            "start_prob": int(round(_clip(proj.rates[pid].start_rate * availability(p, 0), 0, 1) * 100)),
            "vorp": _r(sum(xs[:TRANSFER_HORIZON]) - replacement.get(p["element_type"], 0.0), 1),
            "ppm": _r(sum(xs[:TRANSFER_HORIZON]) / max(_f(p.get("now_cost")) / 10.0, 3.5), 2),
            "recent_starts": recent_starts(pid),
            "recent": recent_view(pid),
            "competition": (f"{competition[pid]['returner_name']} (£{competition[pid]['returner_price']:.1f}m) is fit again"
                            if pid in competition else None),
            "momentum": net,
        }

    # ---- lineup for next GW
    next_pts = {i: xpts[i][0] if xpts[i] else 0.0 for i in squad}
    lineup = best_xi(squad, pos, next_pts)
    # Captain: among XI players within CAPTAIN_MARGIN of the top projection, take the one most likely to
    # return (goal or assist). Audit GW3-14: the raw top projection scored 122 as captain vs 146 for the
    # manager's picks; it lost on defenders and low-return options (GW12 Barry, GW14 Hill vs Haaland).
    if lineup["captain"]:
        top = next_pts[lineup["captain"]]
        close = [i for i in lineup["xi"] if next_pts[i] >= top - CAPTAIN_MARGIN]
        ranked = sorted(close, key=lambda i: (captain_stats(i)["p_return"], next_pts[i]), reverse=True)
        if ranked[0] != lineup["captain"]:
            cap = ranked[0]
            vice = ranked[1] if len(ranked) > 1 else max((i for i in lineup["xi"] if i != cap), key=lambda i: next_pts[i])
            lineup["with_captain"] += next_pts[cap] - next_pts[lineup["captain"]]
            lineup["captain"], lineup["vice"] = cap, vice
    changes = []
    if current_xi:
        bring_in = [i for i in lineup["xi"] if i not in current_xi]
        drop = [i for i in current_xi if i not in lineup["xi"]]
        for i in bring_in:
            changes.append(f"Start {elements[i]['web_name']} ({next_pts[i]:.1f} xPts)")
        for i in drop:
            changes.append(f"Bench {elements[i]['web_name']} ({next_pts[i]:.1f} xPts)")
        if current_cap and lineup["captain"] and current_cap != lineup["captain"]:
            changes.append(f"Captain {elements[lineup['captain']]['web_name']} instead of {elements[current_cap]['web_name']}")

    # ---- candidate pools per position
    playable = [i for i, p in elements.items() if (p.get("status") or "a") not in ("u", "n")]
    # Only suggest buying players likely to play: available, or flagged at 75% or better.
    buyable = [i for i in playable if (elements[i].get("status") or "a") == "a"
               or _f(elements[i].get("chance_of_playing_next_round"), 0) >= 75]
    hsum5 = {i: sum(WEIGHTS[k] * v for k, v in enumerate(xpts[i][:TRANSFER_HORIZON])) for i in elements}
    pools: Dict[int, List[int]] = {}
    for pid_pos in (1, 2, 3, 4):
        cands = [i for i in buyable if pos[i] == pid_pos]
        by_score = sorted(cands, key=lambda i: hsum5[i], reverse=True)[:45]
        by_value = sorted(cands, key=lambda i: hsum5[i] / max(elements[i]["now_cost"], 35), reverse=True)[:20]
        cheap = sorted([i for i in cands if hsum5[i] > 0.5], key=lambda i: (elements[i]["now_cost"], -hsum5[i]))[:6]
        premium = sorted(cands, key=lambda i: elements[i]["now_cost"], reverse=True)[:8]
        seen_ids: List[int] = []
        for i in by_score + by_value + cheap + premium:
            if i not in seen_ids:
                seen_ids.append(i)
        pools[pid_pos] = sorted(seen_ids, key=lambda i: hsum5[i], reverse=True)

    # ---- transfers
    # A cheap backup keeper who never plays is deliberate "fodder": don't suggest replacing him.
    fodder = {i for i in squad if pos[i] == 1 and i not in lineup["xi"] and int(_f(elements[i].get("now_cost"))) <= FODDER_GK_MAX}
    # ...unless the first-choice keeper is a doubt: then a backup who actually plays is worth having.
    keepers = [i for i in squad if pos[i] == 1 and i not in fodder]
    starter_doubt = any(availability(elements[i], 0) < 0.75 or
                        (i in brief_players and brief_players[i].get("start_chance") is not None
                         and _f(brief_players[i]["start_chance"]) < 75) for i in keepers)
    if fodder and starter_doubt:
        notes.append("Your first-choice keeper is a doubt, so replacing the non-playing backup keeper is considered this week.")
        fodder = set()
    for i in fodder:
        notes.append(f"{elements[i]['web_name']} is treated as backup-keeper fodder and won't be suggested as a transfer out.")
    opts = transfer_options(squad, elements, pos, xpts, sell, bank, pools, locked=fodder)
    plan = pick_plan(opts, ft)

    def mv_player(i: int, price: int) -> Dict[str, Any]:
        p = elements[i]
        n = TRANSFER_HORIZON
        cells = fixtures_for(p["team"], horizon[:n])
        fd = [f["fdr"] for c in cells for f in c if f.get("fdr")]
        return {"id": i, "name": p["web_name"], "price": _price(price), "team": teams[p["team"]]["short_name"],
                "pos": POS[p["element_type"]], "xpts_h": _r(sum(xpts[i][:n])), "xpts": [_r(x) for x in xpts[i][:n]],
                "fixtures": cells, "avg_fdr": _r(sum(fd) / len(fd), 2) if fd else None, "form": _f(p.get("form")),
                "status": p.get("status") or "a", "chance": p.get("chance_of_playing_next_round"), "news": p.get("news") or "",
                "selected": _f(p.get("selected_by_percent")),
                "recent_starts": recent_starts(i), "recent": recent_view(i),
                "competition": (f"{competition[i]['returner_name']} is fit again" if i in competition else None)}

    def move_view(m: Dict[str, Any]) -> Dict[str, Any]:
        return {
            "out": [mv_player(i, sell[i]) for i in m["outs"]],
            "in": [mv_player(i, elements[i]["now_cost"]) for i in m["in"]],
            "gws": horizon[:TRANSFER_HORIZON],
            "gain": _r(m["gain"], 1),
            "bank_after": _price(m["bank_after"]),
        }

    # Sell watchlist: injury, poor projection for price, bad fixtures, falling price.
    sell_list = []
    for i in squad:
        if i in fodder:
            continue
        p = elements[i]
        reasons = []
        severity = 0.0
        st = p.get("status") or "a"
        if st in ("i", "s", "u", "n"):
            reasons.append({"i": "Injured", "s": "Suspended", "u": "Unavailable", "n": "Not available"}[st] + (f": {p.get('news')}" if p.get("news") else ""))
            severity += 4
        elif st == "d":
            reasons.append(f"Doubtful ({p.get('chance_of_playing_next_round')}%)" + (f": {p.get('news')}" if p.get("news") else ""))
            severity += 2
        same_pos = [c for c in pools[pos[i]] if c not in squad and elements[c]["now_cost"] <= sell[i] + bank]
        if same_pos:
            alt = max(same_pos, key=lambda c: hsum5[c])
            diff = hsum5[alt] - hsum5[i]
            if diff > 3:
                reasons.append(f"{elements[alt]['web_name']} is projected {diff:.1f} pts better over {TRANSFER_HORIZON} GWs for the money")
                severity += diff / 3
        fdrs = [f["fdr"] for g in horizon[:4] for f in fx.get(p["team"], g) if f.get("fdr")]
        blanks = sum(1 for g in horizon[:4] if not fx.get(p["team"], g))
        if fdrs and sum(fdrs) / len(fdrs) >= 3.75:
            reasons.append(f"Tough run: average difficulty {sum(fdrs) / len(fdrs):.1f} over the next 4")
            severity += 1
        if blanks:
            reasons.append(f"Blank in {blanks} of the next 4 GWs")
            severity += blanks
        if i in competition:
            c = competition[i]
            reasons.append(f"Place under threat: {c['returner_name']} (£{c['returner_price']:.1f}m) is fit again and may come straight back in")
            severity += 1.5
        rec = recent.get(i)
        if rec and rec.get("games", 0) >= 3 and rec["starts"] <= rec["games"] - 2 and st == "a":
            reasons.append(f"Rotation risk: started {rec['starts']} of the last {rec['games']}")
            severity += 1.5
        net_i = int(_f(p.get("transfers_in_event"))) - int(_f(p.get("transfers_out_event")))
        if net_i < -50000:
            reasons.append(f"Heavily sold this week ({net_i:,} net)")
            severity += 0.5
        if _f(p.get("form")) < 2 and _f(p.get("minutes")) > 0 and pos[i] != 1:
            reasons.append(f"Poor form ({p.get('form')})")
            severity += 0.5
        pv = player_view(i)
        if pv["price_trend"] == "falling":
            reasons.append("Price likely to fall")
            severity += 0.5
        if reasons:
            sell_list.append({"id": i, "name": p["web_name"], "pos": POS[pos[i]], "severity": _r(severity, 1), "reasons": reasons,
                              "xpts_h": pv["xpts_h"], "flagged": st != "a"})
    sell_list.sort(key=lambda s: s["severity"], reverse=True)

    max_sell = {pp: max((sell[i] for i in squad if pos[i] == pp), default=0) for pp in (1, 2, 3, 4)}
    buy = {}
    for pp in (1, 2, 3, 4):
        cands = [i for i in pools[pp] if i not in squad]
        buy[POS[pp]] = {
            "top": [player_view(i) for i in sorted(cands, key=lambda i: hsum5[i], reverse=True)[:8]],
            "affordable": [player_view(i) for i in sorted([c for c in cands if elements[c]["now_cost"] <= max_sell[pp] + bank],
                                                          key=lambda i: hsum5[i], reverse=True)[:8]],
            "differentials": [player_view(i) for i in sorted([c for c in cands if _f(elements[c].get("selected_by_percent")) < 7],
                                                             key=lambda i: hsum5[i], reverse=True)[:6]],
        }

    # ---- chips
    chip_defs = bootstrap.get("chips") or []
    if not chip_defs:
        chip_defs = [{"name": n, "start_event": s, "stop_event": e}
                     for n in ("wildcard", "freehit", "bboost", "3xc") for s, e in ((1, 19), (20, 38))]
    chip_rows = []
    budget_total = squad_sell_value + bank
    wc_cache: Dict[str, Any] = {}

    # Chips are judged over their whole window (up to 9 weeks ahead), so project further than usual.
    CHIP_LOOK = 9
    chip_h = list(range(next_gw, min(last_gw, next_gw + CHIP_LOOK - 1 + TRANSFER_HORIZON - 1) + 1))
    lp = Projector(bootstrap, fx, chip_h, recent, core, competition, brief_adj, scout_mult, market).xpts
    chip_weeks = chip_h[:CHIP_LOOK]
    mv_best = plan["best"]["moves"]
    after = list(squad)
    if mv_best:
        after = [mv_best["in"][mv_best["outs"].index(i)] if i in mv_best["outs"] else i for i in squad]

    def squad_fdr(sq: List[int], gws: Sequence[int]) -> Optional[float]:
        f = [g["fdr"] for i in sq for w in gws for g in fx.get(elements[i]["team"], w) if g.get("fdr")]
        return sum(f) / len(f) if f else None

    def wildcard_timing(stop: int) -> List[Tuple[int, float, str, List[int]]]:
        """Gain from a Wildcard played in each week of its window, versus your squad after this week's planned transfers."""
        def val(sq: List[int], s0: int, n: int) -> float:
            t = 0.0
            for k in range(n):
                r = best_xi(sq, pos, {i: lp[i][s0 + k] for i in sq})
                t += WEIGHTS[k] * (r["with_captain"] + 0.1 * r["bench_total"])
            return t

        out = []
        for w in chip_weeks:
            if w > stop:
                break
            s0 = w - next_gw
            n = min(TRANSFER_HORIZON, len(chip_h) - s0)
            if n < 3:
                break
            score = {i: sum(WEIGHTS[k] * lp[i][s0 + k] for k in range(n)) for i in elements}
            base_sq = squad if w == next_gw else after
            wc_pools = {pp: list(dict.fromkeys(sorted([i for i in buyable if pos[i] == pp], key=lambda i: score[i], reverse=True)[:40]
                                               + [i for i in pools[pp] if elements[i]["now_cost"] <= 50][:8]
                                               + sorted([i for i in buyable if pos[i] == pp], key=lambda i: elements[i]["now_cost"], reverse=True)[:8]))
                        for pp in (1, 2, 3, 4)}
            sq, _ = build_squad(elements, pos, wc_pools, score, budget_total, owned=set(base_sq), sell=sell,
                                loyalty=WC_LOYALTY, keep_gk=next(iter(fodder), None))
            gain = val(sq, s0, n) - val(base_sq, s0, n)
            if w == next_gw:  # this week you could make the planned transfers instead
                gain -= max(0.0, plan["best"]["gain"] - plan["best"]["hits"])
            fd = squad_fdr(after, range(w, w + n))
            out.append((w, gain, f"difficulty {fd:.2f} (next {n})" if fd else "", sq))
        return out

    def freehit_eval(k: int) -> Dict[str, Any]:
        key = f"fh{k}"
        if key not in wc_cache:
            score = {i: lp[i][k] for i in elements}
            fh_pools = {pp: sorted([i for i in buyable if pos[i] == pp], key=lambda i: score[i], reverse=True)[:30]
                        + [i for i in pools[pp] if elements[i]["now_cost"] <= 50][:8] for pp in (1, 2, 3, 4)}
            for pp in fh_pools:
                fh_pools[pp] = list(dict.fromkeys(fh_pools[pp]))
            sq, val = build_squad(elements, pos, fh_pools, score, budget_total, owned=set(after), sell=sell,
                                  keep_gk=next(iter(fodder), None))
            base_sq = after
            mine = best_xi(base_sq, pos, {i: lp[i][k] for i in base_sq})
            wc_cache[key] = {"squad": sq, "gain": val - (mine["with_captain"] + 0.1 * mine["bench_total"])}
        return wc_cache[key]

    per_gw = []
    for k, g in enumerate(chip_weeks):
        sq = after  # assume this week's recommended transfers are made
        pts = {i: lp[i][k] for i in sq}
        r = best_xi(sq, pos, pts)
        playing = sum(1 for i in sq if fx.get(elements[i]["team"], g))
        doubles = sum(1 for i in sq if len(fx.get(elements[i]["team"], g)) > 1)
        cap_fx = ", ".join(f"{teams[f['opp']]['short_name']} ({'H' if f['home'] else 'A'})"
                           for f in fx.get(elements[r["captain"]]["team"], g)) if r["captain"] else ""
        per_gw.append({"gw": g, "k": k, "xi": r, "bench": r["bench_total"], "cap": pts.get(r["captain"], 0.0) if r["captain"] else 0.0,
                       "cap_id": r["captain"], "cap_fx": cap_fx, "playing": playing, "doubles": doubles,
                       "fdr": squad_fdr(sq, [g])})

    def ctx(x: Dict[str, Any]) -> str:
        bits = []
        if x["fdr"]:
            bits.append(f"difficulty {x['fdr']:.2f}")
        if x["doubles"]:
            bits.append(f"{x['doubles']} doubles")
        if x["playing"] < 15:
            bits.append(f"{15 - x['playing']} blank")
        return " · ".join(bits)

    for cdef in chip_defs:
        name = cdef.get("name")
        if name not in CHIP_LABELS:
            continue
        start, stop = int(_f(cdef.get("start_event"), 1)), int(_f(cdef.get("stop_event"), 38))
        used = next((c for c in chips_used if c.get("name") == name and start <= int(_f(c.get("event"))) <= stop), None)
        row: Dict[str, Any] = {"name": name, "label": CHIP_LABELS[name], "window": [start, stop], "values": []}
        if used:
            row.update(status="used", verdict=f"Played in GW{used.get('event')}", score=-1)
            chip_rows.append(row)
            continue
        if stop < next_gw:
            row.update(status="expired", verdict=f"Window ended GW{stop}", score=-1)
            chip_rows.append(row)
            continue
        if start > chip_weeks[-1]:
            row.update(status="later", verdict=f"Available from GW{start}", score=-1)
            chip_rows.append(row)
            continue
        if name == "manager":
            row.update(status="available", verdict="Not modelled. Check the game's rules for this chip.", score=0)
            chip_rows.append(row)
            continue
        window = [x for x in per_gw if start <= x["gw"] <= stop]
        sees_whole_window = bool(window) and window[-1]["gw"] >= stop
        if name == "bboost":
            vals = [(x["gw"], x["bench"], ctx(x)) for x in window]
            threshold = 10.0
            row["explain"] = "Bench Boost: your 4 substitutes score too, for one gameweek. Value = your bench's projected points that week. Best when everyone has a game, ideally a double."
        elif name == "3xc":
            vals = [(x["gw"], x["cap"], f"{elements[x['cap_id']]['web_name']} v {x['cap_fx']}" if x["cap_id"] else "") for x in window]
            threshold = 9.0
            row["explain"] = "Triple Captain: your captain scores triple instead of double, for one gameweek. Value = the extra points from your best captain that week. Best with a premium player in a double gameweek or a very easy fixture."
        elif name == "freehit":
            raw = [(x, freehit_eval(x["k"])["gain"]) for x in window]
            gains = sorted(g for _, g in raw)
            typical = gains[len(gains) // 2] if gains else 0.0
            vals = [(x["gw"], g - typical + (6.0 if x["playing"] <= 9 else 0.0), ctx(x)) for x, g in raw]
            threshold = 10.0
            row["explain"] = ("Free Hit: unlimited transfers for one gameweek, then your squad reverts. Value = how much better a one-week "
                              "dream team would do than your squad, compared with a normal week. It shines in blank gameweeks, when many of your players don't play.")
        else:  # wildcard
            timing = wildcard_timing(stop) if start <= next_gw <= stop else []
            vals = [(w, g, n) for w, g, n, _ in timing]
            threshold = 20.0
            if timing:
                dsq = timing[0][3]
                row["draft"] = [player_view(i) for i in sorted(dsq, key=lambda i: (pos[i], -hsum5[i]))]
                left = budget_total - sum(sell[i] if i in squad else elements[i]["now_cost"] for i in dsq)
                n_changes = len([i for i in dsq if i not in squad])
                row["draft_note"] = (f"{n_changes} changes, £{left / 10:.1f}m left in the bank."
                                     + (" The model doesn't rate any pricier player higher right now, so the money is kept rather than spent for the sake of it."
                                        if left >= 20 else ""))
            row["explain"] = ("Wildcard: unlimited free transfers for one gameweek, and the new squad is permanent. "
                              f"Value = how much better a rebuild would do over the {TRANSFER_HORIZON} GWs from that week than your squad "
                              "(this week: after your planned free transfers). Waiting costs you the improvement in the weeks in between. "
                              "The model is optimistic about its own picks, so treat the gain as an upper bound.")
        weeks_left = stop - next_gw + 1
        if not vals:
            row.update(status="available", verdict="Hold", score=0)
            chip_rows.append(row)
            continue
        best_gw, best_val, _ = max(vals, key=lambda v: v[1])
        if name in ("bboost", "3xc"):
            # Prefer an earlier week when it is almost as good: less risk of injuries or the window closing.
            best_gw, best_val, _ = next(v for v in vals if v[1] >= best_val - 0.5)
            if best_gw == stop:  # the final week leaves no fallback if something goes wrong
                earlier = [v for v in vals if v[0] < stop and v[1] >= best_val - 1.5]
                if earlier:
                    best_gw, best_val, _ = max(earlier, key=lambda v: v[1])
        now_val = vals[0][1] if vals[0][0] == next_gw else 0.0
        if name == "wildcard":
            per_week = max(now_val, 0.0) / TRANSFER_HORIZON
            eff = [(g, v - (g - next_gw) * per_week) for g, v, _ in vals]  # waiting forfeits the in-between weeks
            rec_gw = max(eff, key=lambda e: e[1])[0]
            rec_val = dict((g, v) for g, v, _ in vals)[rec_gw]
            later_best = max(((g, v) for g, v, _ in vals if g > next_gw), key=lambda e: e[1], default=(None, 0.0))
            if rec_gw != next_gw and rec_val >= threshold:
                status = "plan"
                verdict = f"Your fixtures swing: a rebuild in GW{rec_gw} projects +{rec_val:.1f} (vs +{now_val:.1f} now), enough to justify waiting"
            elif now_val >= threshold:
                status = "play"
                swing = ("no fixture swing worth waiting for" if later_best[0] is None or later_best[1] - now_val < 5
                         else f"GW{later_best[0]} is slightly better (+{later_best[1]:.1f}) but not by enough to wait")
                verdict = (f"A rebuild projects +{now_val:.1f} pts more than your free transfers over {TRANSFER_HORIZON} GWs, and {swing}. "
                           f"Each week you wait costs about {per_week:.0f} pts")
            elif weeks_left <= 3:
                status = "urgent"
                verdict = f"Use it or lose it: the window closes after GW{stop}"
            else:
                status = "hold"
                rec_gw = best_gw
                verdict = (f"Optional. A rebuild this week only beats your free transfers by {now_val:+.1f}; it's worth it from about +{threshold:.0f}. "
                           f"Keep it for injuries or a bad run, and use it by GW{stop}")
        else:
            rec_gw = best_gw
            any_blank_or_double = any(x["playing"] < 15 or x["doubles"] for x in window)
            vals_sorted = sorted(v for _, v, _ in vals)
            median_val = vals_sorted[len(vals_sorted) // 2]
            flat = name in ("bboost", "3xc") and not any_blank_or_double and max(vals_sorted) - median_val < 1.0
            if flat and weeks_left > 3:
                # Every week is about the same: keep the chip in case a double gameweek is announced.
                status = "hold"
                rec_gw = max((v for v in vals if v[0] < stop), key=lambda v: (v[1], -v[0]), default=vals[-1])[0]
                verdict = (f"No week stands out: every week until GW{stop} is worth about +{median_val:.0f} pts. "
                           f"Hold it in case a double gameweek is announced; if none is, use it by GW{stop - 1}")
            elif name == "freehit" and best_val < threshold and not any_blank_or_double:
                status = "hold"
                verdict = (f"No blank or double gameweeks before GW{min(stop, window[-1]['gw'])}, so there's no ideal Free Hit week. "
                           f"Keep it as emergency cover in case injuries or suspensions pile up. If it's still unused, the best week is GW{best_gw}")
            elif sees_whole_window:
                # Unused chips are wasted when the window closes, so always name the best remaining week.
                if best_gw == next_gw:
                    status = "play"
                    verdict = f"This is your best week left before the chip expires after GW{stop} (+{best_val:.1f} pts)"
                else:
                    status = "plan"
                    strength = "a strong week" if best_val >= threshold else "the best of an average bunch, as no double gameweeks are scheduled yet"
                    verdict = f"Hold until GW{best_gw} (+{best_val:.1f} pts): {strength}. Expires after GW{stop}"
            else:
                if best_gw == next_gw and best_val >= threshold:
                    status, verdict = "play", f"Play this GW (+{best_val:.1f} pts expected)"
                elif best_val >= threshold:
                    status, verdict = "plan", f"Plan for GW{best_gw} (+{best_val:.1f} pts)"
                else:
                    status, verdict = "hold", (f"Best week in view is GW{best_gw} (+{best_val:.1f}), but nothing stands out. "
                                               f"Double gameweeks are usually announced later, so keep it for one")
            if name == "bboost":
                dead = [elements[i]["web_name"] for i in after if i not in per_gw[0]["xi"]["xi"]
                        and (elements[i].get("status") in ("u", "n", "i", "s"))]
                if dead:
                    verdict += f". Note: {', '.join(dead)} would score 0 on your bench; a playing backup adds about 3–4 pts"
            if name == "freehit" and rec_gw == next_gw and now_val >= threshold:
                row["draft"] = [player_view(i) for i in sorted(freehit_eval(0)["squad"], key=lambda i: (pos[i], -lp[i][0]))]
        cover = (name == "freehit" and status == "hold" and "emergency cover" in verdict) or \
                (name in ("bboost", "3xc") and status == "hold" and "No week stands out" in verdict)
        row["values"] = [{"gw": g, "value": _r(v, 1), "note": n, "rec": g == rec_gw and not cover} for g, v, n in vals]
        row.update(status=status, verdict=verdict, score=best_val / threshold, best_gw=rec_gw,
                   best_value=_r(dict((g, v) for g, v, _ in vals)[rec_gw], 1),
                   rec_label=((f"Emergency cover · use by GW{stop}" if name == "freehit" else f"Hold · use by GW{stop - 1}")
                              if cover else f"Optional · use by GW{stop}" if name == "wildcard" and status == "hold"
                              else f"GW{rec_gw}" + (" (this week)" if rec_gw == next_gw else "")))
        chip_rows.append(row)

    # Collapse chip rows: keep the one that matters now for each chip type.
    chip_view: Dict[str, Dict[str, Any]] = {}
    order = {"play": 0, "urgent": 1, "plan": 2, "hold": 3, "available": 4, "later": 5, "used": 6, "expired": 7}
    for row in chip_rows:
        cur = chip_view.get(row["name"])
        if cur is None or order[row["status"]] < order[cur["status"]]:
            row["also"] = (cur or {}).get("also", []) + ([{"window": cur["window"], "status": cur["status"], "verdict": cur["verdict"]}] if cur else [])
            chip_view[row["name"]] = row
        else:
            cur.setdefault("also", []).append({"window": row["window"], "status": row["status"], "verdict": row["verdict"]})

    # ---- fixture ticker
    ticker = []
    for tid, t in teams.items():
        cells = fixtures_for(tid, horizon)
        fdrs = [f["fdr"] for c in cells for f in c if f.get("fdr")]
        att = []
        dfn = []
        for g in horizon:
            for f in fx.get(tid, g):
                am, la = proj.tm.fixture(tid, f["opp"], f["home"])
                att.append(am)
                dfn.append(math.exp(-la))
        games = sum(len(c) for c in cells)
        ticker.append({
            "id": tid, "name": t.get("name"), "short": t.get("short_name"), "cells": cells,
            "avg_fdr": _r(sum(fdrs) / len(fdrs), 2) if fdrs else 5.0,
            "attack": _r(sum(att), 2), "cs": _r(sum(dfn), 2), "games": games,
        })
    ticker.sort(key=lambda r: (r["avg_fdr"] - 0.6 * (r["games"] - len(horizon))))

    # ---- players table
    top_ids = sorted([i for i in playable if _f(elements[i].get("minutes")) > 0 or hsum5[i] > 1],
                     key=lambda i: hsum5[i], reverse=True)[:260]
    players_tbl = [player_view(i) for i in top_ids]

    # ---- history
    avg = {e["id"]: e.get("average_entry_score") for e in events}
    hist_out = [{
        "gw": r.get("event"), "points": r.get("points"), "avg": avg.get(r.get("event")), "rank": r.get("rank"),
        "overall_rank": r.get("overall_rank"), "bench": r.get("points_on_bench"), "hits": r.get("event_transfers_cost"),
        "transfers": r.get("event_transfers"), "chip": chips_by_event.get(r.get("event")), "value": _price(r.get("value")),
    } for r in hist_rows]
    hist_tot = {
        "bench_points": sum(int(_f(r.get("points_on_bench"))) for r in hist_rows),
        "hits": sum(int(_f(r.get("event_transfers_cost"))) for r in hist_rows),
        "above_avg": sum(1 for h in hist_out if h["avg"] is not None and (h["points"] or 0) > h["avg"]),
        "weeks": len(hist_out),
        "past": history.get("past") or [],
    }

    # ---- captaincy
    cap_list = sorted(squad, key=lambda i: next_pts[i], reverse=True)[:5]
    captaincy = []
    for i in cap_list:
        pv = player_view(i)
        captaincy.append({**pv, **captain_stats(i),
                          "eo_note": "Template pick: safe" if pv["selected"] >= 30 else "Differential: high risk, high reward" if pv["selected"] < 10 else ""})

    # ---- price watch
    price_watch = [player_view(i) for i in squad if player_view(i)["price_trend"]]

    # ---- action plan
    actions: List[str] = []
    best = plan["best"]
    if best["kind"] == "roll":
        if pending_applied and ft == 0:
            actions.append("Transfers: you've used your free transfers this week, and no further move is worth a points hit.")
        else:
            actions.append(f"Transfers: no move clearly beats saving your free transfer. Roll it (you'd have {min(ft + 1, 5)} next week).")
    else:
        mv = move_view(best["moves"])
        outs = ", ".join(o["name"] for o in mv["out"])
        ins = ", ".join(o["name"] for o in mv["in"])
        hit = f" (a -{best['hits']} hit, still worth it)" if best["hits"] else ""
        actions.append(f"Transfers: {outs} → {ins}, +{mv['gain']} xPts over {opts['horizon']} GWs{hit}.")
    if lineup["captain"]:
        cap = elements[lineup["captain"]]["web_name"]
        vice = elements[lineup["vice"]]["web_name"] if lineup["vice"] else "-"
        actions.append(f"Captain {cap}, vice {vice}.")
    leaving = {elements[i]["web_name"] for i in ((best["moves"] or {}).get("outs") or [])}
    for c in changes:
        if not c.startswith("Captain") and not any(c.startswith(f"Bench {n} ") for n in leaving):
            actions.append(f"Lineup: {c}.")
    for row in chip_view.values():
        if row["status"] in ("play", "urgent"):
            actions.append(f"Chip: {row['label']}: {row['verdict']}.")
    for s in sell_list:
        if s["flagged"] and s["id"] in squad:
            actions.append(f"Check news on {s['name']} before the deadline: {s['reasons'][0].rstrip('. ')}.")
    for i in squad:
        b = brief_players.get(i)
        if b and b.get("start_chance") is not None and _f(b["start_chance"]) <= 60:
            actions.append(f"Team news: {elements[i]['web_name']}: {str(b.get('verdict', '')).rstrip('.')} "
                           f"(start chance {int(_f(b['start_chance']))}%, {b.get('confidence', 'medium')} confidence).")
    for i in lineup["xi"]:
        if i in competition and i not in brief_players:
            c = competition[i]
            actions.append(f"Check news on {elements[i]['web_name']} before the deadline: {c['returner_name']} is fit again and could take their place. "
                           f"Watch the press conference and predicted line-ups.")
    for pv in price_watch:
        if pv["price_trend"] == "falling" and any(m == pv["id"] for m in (best["moves"] or {}).get("outs", [])):
            actions.append(f"Sell {pv['name']} early. Their price looks likely to drop.")

    if best["moves"]:
        for pid_in in best["moves"]["in"]:
            pv = player_view(pid_in)
            if pv["price_trend"] == "rising":
                actions.append(f"Buy {pv['name']} early. They're heavily bought ({pv['momentum']:+,} this week) and their price may rise.")

    deadline = nxt.get("deadline_time")
    try:
        dl = datetime.fromisoformat(str(deadline).replace("Z", "+00:00"))
        hours = (dl - datetime.now(timezone.utc)).total_seconds() / 3600
    except (TypeError, ValueError):
        hours = None

    squad_view = []
    for i in squad:
        pv = player_view(i)
        pv["selling_price"] = _price(sell[i])
        pv["in_xi"] = i in lineup["xi"]
        pv["is_captain"] = i == lineup["captain"]
        pv["is_vice"] = i == lineup["vice"]
        pv["bench_order"] = lineup["bench"].index(i) + 1 if i in lineup["bench"] else None
        squad_view.append(pv)

    return {
        "meta": {
            "generated": datetime.now(timezone.utc).isoformat(),
            "next_gw": next_gw,
            "deadline": deadline,
            "hours_to_deadline": _r(hours, 1) if hours is not None else None,
            "horizon": horizon,
            "transfer_horizon": opts["horizon"],
            "free_transfers": ft,
            "bank": _price(bank),
            "squad_value": _price(squad_sell_value),
            "team_value": _price(sum(elements[i]["now_cost"] for i in squad)),
            "picks_gw": eh.get("event"),
            "pending_transfers": pending_applied,
            "replacement_level": {POS[k]: _r(v, 1) for k, v in replacement.items()},
            "notes": notes + ([f"Match data (xG by match, recent form, defensive actions): FPL-Core-Insights, GW1–{max((m['gw'] for ms in core['team_matches'].values() for m in ms), default=0)}."]
                              if core and core.get("team_matches") else ["Match-level data unavailable this run; using FPL season totals."]) + ["Free transfers are estimated from your transfer history.",
                              "Transfers you've already made for the next GW aren't visible until the deadline passes."],
        },
        "manager": {
            "id": entry.get("id"),
            "team_name": entry.get("name"),
            "manager": f"{entry.get('player_first_name', '')} {entry.get('player_last_name', '')}".strip(),
            "overall_points": entry.get("summary_overall_points"),
            "overall_rank": entry.get("summary_overall_rank"),
            "gw_points": entry.get("summary_event_points"),
            "gw_rank": entry.get("summary_event_rank"),
        },
        "actions": actions,
        "squad": squad_view,
        "lineup": {
            "gw": next_gw, "formation": lineup["formation"], "xi": lineup["xi"], "bench": lineup["bench"],
            "captain": lineup["captain"], "vice": lineup["vice"], "xpts": _r(lineup["with_captain"], 1), "changes": changes,
        },
        "captaincy": captaincy,
        "transfers": {
            "free_transfers": ft,
            "bank": _price(bank),
            "plan": {"kind": best["kind"], "hits": best["hits"], "net": _r(best["net"], 1),
                     "moves": move_view(best["moves"]) if best["moves"] else None},
            "roll_value": plan["roll_value"],
            "singles": [move_view(s) for s in opts["singles"][:8]],
            "doubles": [move_view(d) for d in opts["doubles"][:5]],
            "sell": sell_list,
            "buy": buy,
        },
        "chips": sorted(chip_view.values(), key=lambda r: order[r["status"]]),
        "fixtures": {"gws": horizon, "teams": ticker},
        "players": players_tbl,
        "history": {"gws": hist_out, "totals": hist_tot},
        "price_watch": price_watch,
        "briefing": ({
            "generated_at": brief.get("generated_at"), "news_collected_at": brief.get("news_collected_at"),
            "summary": brief.get("summary", ""),
            "captain": brief.get("captain"), "scout_notes": brief.get("scout_notes") or [],
            "panel": (brief.get("panel") or {}).get(str(entry.get("id"))),
            "teams": brief.get("teams") or [],
            "players": sorted([{**b, "id": pid_b, "team": teams[elements[pid_b]["team"]]["short_name"],
                                "pos": POS[pos[pid_b]], "mine": pid_b in squad,
                                "xpts_next": _r(xpts[pid_b][0]) if xpts[pid_b] else None}
                               for pid_b, b in brief_players.items()],
                              key=lambda x: (not x["mine"], _f(x.get("start_chance"), 100))),
        } if brief else {"stale": bool(briefing), "gameweek": (briefing or {}).get("gameweek")}),
        "competition": sorted([{"id": i, "name": elements[i]["web_name"], "team": teams[elements[i]["team"]]["short_name"],
                                "pos": POS[pos[i]], "returner": c["returner_name"], "returner_price": c["returner_price"],
                                "mine": i in squad, "selected": _f(elements[i].get("selected_by_percent"))}
                               for i, c in competition.items()], key=lambda x: (not x["mine"], -x["selected"])),
    }

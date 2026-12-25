#!/usr/bin/env python3
"""Everything needed to answer an FPL question, in one short report.

    python3 coach.py                      this week's plan for the first team in teams.json
    python3 coach.py 258412               another team
    python3 coach.py --vs Palmer,Wirtz    compare players (any names)
    python3 coach.py --news               add the latest headlines for the squad and targets
    python3 coach.py --log                score past advice in decision_log.json
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from typing import Any, Dict, List

import server
from build_site import team_ids

ROOT = os.path.dirname(os.path.abspath(__file__))


def fixtures(p: Dict[str, Any], n: int = 5) -> str:
    cells = ["+".join(c["opp"] + ("" if c["home"] else "(a)") + ("⚔" if c.get("derby") else "") for c in cell) or "blank"
             for cell in p["fixtures"][:n]]
    return " ".join(cells)


def line(p: Dict[str, Any]) -> str:
    r = p.get("recent") or {}
    sp = ",".join(f"{k}{v}" for k, v in p["set_pieces"].items() if v <= 2)
    news = f" !{p['chance'] if p['chance'] is not None else 0}% {p['news'][:60]}" if p["status"] != "a" else ""
    return (f"{p['name'][:15]:15} {p['team']} {p['pos']} £{p['price']:<4} next {p['xpts_next']:<4.1f} 5gw {p['xpts_h']:<5.1f}"
            f" start {p['start_prob']:>3}% xGI90 {r.get('xgi90') or 0:<4} mins {r.get('minutes') or '-'} form {p['form']}"
            f" {('[' + sp + '] ') if sp else ''}{fixtures(p)}{' ' + p['price_trend'] if p['price_trend'] else ''}{news}")


def close_calls(d: Dict[str, Any], by_id: Dict[int, Any]) -> None:
    """Bench players within half a point of a starter in the same position, with what the odds say about each."""
    odds = {}
    for o in d["odds"]:
        if o["gw"] == d["meta"]["next_gw"]:
            odds[o["home"]] = (o["goals"][0], o["clean_sheet"][0])
            odds[o["away"]] = (o["goals"][1], o["clean_sheet"][1])
    rows = []
    for b in (by_id[i] for i in d["lineup"]["bench"]):
        for s in (by_id[i] for i in d["lineup"]["xi"]):
            gap = s["xpts_next"] - b["xpts_next"]
            if s["pos"] != b["pos"] or gap > 0.5 or s["team"] not in odds or b["team"] not in odds:
                continue
            k = 1 if s["pos"] in ("GKP", "DEF") else 0
            so, bo = odds[s["team"]][k], odds[b["team"]][k]
            unit = "% clean sheet" if k else " team goals"
            rows.append(f"  {s['name']} over {b['name']} by {gap:.1f}: odds {so}{unit} v {bo}{unit}"
                        + ("  <- ODDS DISAGREE: explain or switch" if bo > so else ""))
    if rows:
        print("\nCLOSE CALLS\n" + "\n".join(rows))


def news_file() -> Dict[str, Any]:
    subprocess.run(["git", "fetch", "-q", "--depth=1", "origin", "news-data"], cwd=ROOT, check=False)
    r = subprocess.run(["git", "show", "FETCH_HEAD:news/latest.json"], cwd=ROOT, capture_output=True, text=True, check=False)
    try:
        return json.loads(r.stdout)
    except ValueError:
        return {}


def show_news(names: set) -> None:
    d = news_file()
    if not d:
        print("No collected news.")
        return
    print(f"\nNEWS for GW{d['gameweek']}, collected {d['collected_at'][:16]}Z; feeds: {d.get('feeds') or 'n/a'}")
    seen = set()

    def show(items: List[Dict[str, Any]], n: int) -> None:
        shown = 0
        for h in sorted(items, key=lambda x: x.get("published") or "", reverse=True):
            if h["title"] in seen or shown >= n:
                continue
            seen.add(h["title"])
            shown += 1
            extra = h["snippet"] if h.get("snippet") and not h["snippet"].startswith(h["title"][:40]) else ""
            print(f"  - {(h.get('published') or '')[5:16]} {h['source'][:22]}: {h['title'][:120]}" + (f" | {extra[:180]}" if extra else ""))
    for p in d["players"].values():
        if p["name"] in names and p["headlines"]:
            print(p["name"])
            show(p["headlines"], 3)
    for topic, items in (d.get("topics") or {}).items():
        print(topic.upper())
        show(items, 5)
    for kind in ("fpl", "fans"):
        items = [h for h in d.get("general", []) if h.get("kind") == kind]
        if items:
            print(f"{kind.upper()} SITES")
            show(items, 10)


def score_log() -> None:
    """Points gained by each logged choice over its alternative, up to the last finished gameweek."""
    with open(os.path.join(ROOT, "decision_log.json"), encoding="utf-8") as fh:
        log = json.load(fh)["decisions"]
    boot = server.fpl_get("/bootstrap-static/")
    last = max((e["id"] for e in boot["events"] if e["finished"] or e["is_current"]), default=0)
    ids = {p["web_name"]: p["id"] for p in boot["elements"]}
    pts = {g: {e["id"]: e["stats"]["total_points"] for e in server.fpl_get(f"/event/{g}/live/", ttl=3600)["elements"]}
           for g in range(min(d["gw"] for d in log), last + 1)}
    totals: Dict[str, List[float]] = {}
    for d in log:
        gws = range(d["gw"], min(last, d["gw"] + d.get("weeks", 1) - 1) + 1)
        if not gws:
            continue
        diff = sum(pts[g].get(ids[d["chose"]], 0) - pts[g].get(ids[d["over"]], 0) for g in gws)
        totals.setdefault(d["by"], []).append(diff)
        totals.setdefault("type: " + d["type"], []).append(diff)
        print(f"GW{d['gw']:<2} {d['type']:9} {d['by']:6} {d['chose']} over {d['over']}: {diff:+d} ({len(gws)} GW) {d.get('why', '')}")
    print("\n" + "\n".join(f"{k:18} {len(v)} calls, {sum(v):+d} pts, right {sum(x > 0 for x in v)}, wrong {sum(x < 0 for x in v)}"
                           for k, v in sorted(totals.items())))


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("team", nargs="?", type=int, default=0)
    ap.add_argument("--vs", default="")
    ap.add_argument("--news", action="store_true")
    ap.add_argument("--log", action="store_true")
    a = ap.parse_args()
    if a.log:
        score_log()
        return 0
    d = server.load_team(a.team or team_ids("")[0])
    if d.get("error"):
        print(d["error"])
        return 1
    m, g = d["meta"], d["manager"]
    by_id = {p["id"]: p for p in d["players"] + d["squad"]}
    print(f"{g['team_name']} | {g['overall_points']} pts, rank {g['overall_rank']:,} | GW{m['next_gw']} deadline {m['deadline']} | "
          f"{m['free_transfers']} FT, £{m['bank']}m bank")
    if a.vs:
        for n in a.vs.split(","):
            hits = [p for p in by_id.values() if p["name"].lower() == n.strip().lower()] or \
                   [p for p in by_id.values() if n.strip().lower() in p["full_name"].lower()]
            for p in hits[:2] or []:
                print(line(p))
                print("    by GW:", " ".join(f"{x:.1f}" for x in p["xpts"]),
                      "| busy:", "; ".join(f"GW{r['gw']} {', '.join(r['flags'])}" for r in d["schedule"][p["team"]] if r["flags"]) or "no")
            if not hits:
                print(f"{n}: not found among projected players")
    else:
        for note in m["notes"]:
            print("note:", note)
        L = d["lineup"]
        print(f"\nBEST XI ({L['formation']}, {L['xpts']:.1f} with captain): " + ", ".join(by_id[i]["name"] for i in L["xi"]))
        print("Bench:", ", ".join(by_id[i]["name"] for i in L["bench"]), "| C", by_id[L["captain"]]["name"], "| V", by_id[L["vice"]]["name"])
        close_calls(d, by_id)
        print("\nSQUAD")
        for p in sorted(d["squad"], key=lambda p: -p["xpts_next"]):
            print(line(p))
        print("\nCAPTAINS", "; ".join(f"{c['name']} {c['xpts_next']:.1f} (return {c.get('p_return', '?')}%, haul {c.get('p_haul', '?')}%)" for c in d["captaincy"][:4]))
        T = d["transfers"]
        print("\nTRANSFERS (projected gain over 5 GWs; expect about a third)")
        for x in T["singles"][:8]:
            print(f"  {x['out'][0]['name']} -> {x['in'][0]['name']} +{x['gain']} bank £{x['bank_after']}m")
        for x in T["doubles"][:3]:
            print("  double:", ", ".join(o["name"] for o in x["out"]), "->", ", ".join(o["name"] for o in x["in"]), f"+{x['gain']} bank £{x['bank_after']}m")
        print("\nCHIPS")
        for c in d["chips"]:
            if c["status"] not in ("used", "expired"):
                vals = " ".join(f"GW{v['gw']} {v['value']:+.1f}" for v in c.get("values") or [])
                print(f"  {c['label']}: {c['verdict']}" + (f" | {vals}" if vals else ""))
        mine = sorted({p["team"] for p in d["squad"]})
        print("\nBUSY SPELLS (your clubs)")
        for t in mine:
            fl = [f"GW{r['gw']} {', '.join(r['flags'])}" for r in d["schedule"][t] if r["flags"]]
            if fl:
                print(f"  {t}: " + "; ".join(fl))
    odds = [o for o in d["odds"] if o["gw"] == m["next_gw"]]
    print(f"\nODDS GW{m['next_gw']} ({'bookmakers' if any(o['source'] == 'bookmakers' for o in odds) else 'estimated from this season’s odds'})")
    for o in odds:
        print(f"  {o['home']} {o['win'][0]}/{o['win'][1]}/{o['win'][2]} {o['away']}  goals {o['goals'][0]}-{o['goals'][1]}  clean sheet {o['clean_sheet'][0]}%/{o['clean_sheet'][1]}%")
    if a.news:
        names = {p["name"] for p in d["squad"]} | {o["name"] for x in d["transfers"]["singles"][:6] for o in x["in"]} | {n.strip() for n in a.vs.split(",")}
        show_news(names)
    return 0


if __name__ == "__main__":
    sys.exit(main())

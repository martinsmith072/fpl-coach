# Handover notes (for a new Claude session)

Read this first, then `DECISION_ENGINE.md`, `BRIEFING.md`, `OWNERS.md` and `MODEL_CHANGELOG.md`.
Last updated: 10 Dec 2026 (before the GW15 deadline). Public repo: no personal details.

## Working setup
- Cloud environment: **fpl-coach** (allows fantasy.premierleague.com and football-data.co.uk for odds).
- Engine: `python3 -c "import server; d=server.load_team(633619)"`. Transfers already made but not yet
  public go in `pending_transfers.json`.
- Scheduled briefings (Fri 15:00, Sat 07:17) can't push until the repo is added to those scheduled tasks.

## Team 633619: current plan
- **GW15 (deadline Sat 12 Dec 13:30):** Schade → Barnes (free). Captain Haaland, vice Barnes.
  XI 3-4-3: Trafford; De Cuyper, Hill, Vuskovic; Barnes, Gibbs-White, Groß, Rogers; Haaland, Barry, N.Jackson.
  Bench: Raya, Diop, Kayode, Rayan.
- **Chips (Wildcard, Free Hit and Bench Boost must all be used by GW19; one per GW):**
  GW16 Wildcard (19 Dec), GW17 Bench Boost (Boxing Day), GW18 Free Hit, GW19 spare.
  Triple Captain already used (GW3); the second set of chips opens in GW20.
- **Wildcard draft ideas (redo with that week's odds):** Jackson out for Calvert-Lewin (Thiago is the
  alternative); Rogers and Rayan out; Wirtz in; cheap Bournemouth defender Silva; bench must be starters for the
  GW17 Bench Boost; avoid 3+ from one club in a risky week.

## Team 258412 (short briefing only)
- GW15 suggestion: Manzambi → Gibbs-White and Lindelöf → Hill (2 free transfers). Captain Haaland.

## Lessons so far (see MODEL_CHANGELOG.md for evidence)
- Model ranks players well (beats FPL's own forecast) but its biggest projected transfer gains rarely
  materialise: treat a projected gain as about a third of face value, and want a football reason too.
- Captain: within a point of the top projection, pick the player likeliest to return (now in code).
- Bookmaker odds are now blended in (50/50); they correct the model underrating big clubs.
- Head-to-head history is shown as context only (it doesn't predict beyond team strength); derbies are tighter.
- Gut-feel/scout calls are logged and scored, not used in projections; they've been weak so far.
- Commit to calls; change only for new information.

# Model changelog

Model settings are **frozen as of GW12** (27 Nov 2026). From here on, a setting changes only when the
Model Auditor's evidence over several gameweeks supports it. Record each change below with the
evidence.

## Frozen settings (in `fpl_engine.py`)
| Setting | Value | What it does |
|---|---|---|
| `HORIZON` / `TRANSFER_HORIZON` | 6 / 5 GWs | How far projections and transfer judgements look |
| `WEIGHTS` | 1.0 → 0.66 | Later gameweeks count less |
| `HIT_COST` / `HIT_MARGIN` | 4 / 2.0 | A −4 must gain about 6 to be recommended |
| `PREFER_FEWER_MARGIN` | 1.5 | A bigger transfer plan must clearly beat a smaller one |
| `ROLL_VALUE` | 1.5 | Value of banking a free transfer |
| `WC_LOYALTY` | 4.0 | A Wildcard keeps an owned player unless beaten by about 4 pts over 5 GWs |
| `QUALITY_PER_M` | 0.25 | Tie-break towards proven players in Wildcard/Free Hit squads |
| `FODDER_GK_MAX` | £4.5m | A backup keeper this cheap is fodder (unless the starter is a doubt) |
| `DISPLACED_START_MULT` | 0.65 | Start chance kept by a stand-in when a regular returns |
| `DERBY_DAMPING` | 0.67 | Derbies soften the favourite's edge |
| `MARKET_WEIGHT` | 0.5 | Bookmaker-implied team strength (and next-round odds) blended with the model |
| `CAPTAIN_MARGIN` | 1.0 pt | Within this of the top projection, captain the likeliest to return |
| `MIDWEEK_REST_DAYS` / multipliers | 3.5 days / 0.9 starts, 0.97 form | Midweek fatigue |
| `SCOUT_STEP` | 6% per step | Scout outlook (−2..+2) on this gameweek's projection |
| `BRIEFING_WEIGHT` | high 0.9 / medium 0.6 / low 0.3 | How much a team-news start chance overrides the model |
| Doubtful (50%+) recovery | back the following GW | Short-term knocks |
| Momentum | ±4% max | Transfer momentum nudge |
| Recent form blend | 40% last 6 matches | Underlying form vs season |

## Changes
### After GW12: scout outlooks no longer move projections
- **Setting:** `SCOUT_STEP` 6% → 0%.
- **Evidence:** the GW12 team outlooks were right 1 time in 5 (LIV −1 ✓; BOU −1, MCI −1, AVL +1 and CHE +1 ✗).
  The core model beat FPL's own forecast again in GW12 (error 1.55 vs 1.63), so unproven gut
  adjustments shouldn't be layered on top of it.
- **What happens now:** outlooks are still written in the briefing, but as **gut calls** that the audit
  scores. If gut calls beat the model over at least 20 calls, a weight comes back.
- Core model settings are unchanged.

### After GW14: captain by reliability when it's close; treat transfer gains as optimistic
- **Setting:** new `CAPTAIN_MARGIN` = 1.0. Among starters within 1 point of the top projection, the captain is
  the one most likely to return (goal or assist), not the raw top projection.
- **Evidence (backtest GW3–14):** the raw top projection scored 122 captain points against 146 for the manager's
  own picks. It lost when it chose defenders or low-return options: GW12 Barry (4) and GW14 Hill (2), both over
  Haaland, who scored 9 and 12 as captain.
- **Finding, no setting changed yet:** the model's top suggested transfer each week projected a combined +117 points
  over the following 3 GWs (GW3–14) but delivered about +6; the manager's own transfers did better. Player-level
  projections are still more accurate than FPL's own (error 1.53 vs 1.65 over GW12–14), so the problem is
  picking the single biggest projected gain each week, which over-rewards noise. Until a fix is tested, a
  projected transfer gain is treated as roughly a third of its face value, and a move needs a clear football
  reason as well as the number.

### After GW14: head-to-head history added as context; derbies damped a little more
- **New data:** Premier League results since 2000/01 (about 10,000 matches, from the football-datasets mirror of
  football-data.co.uk on GitHub) plus this season's FPL results. Each fixture now shows the last 6 meetings and
  any long run (e.g. Newcastle v Sunderland: no Newcastle win in 12 league meetings).
- **Test:** for 5,633 PL matches since 2008 with at least 4 earlier meetings, how a team did in past meetings
  *beyond what team strength (Elo) explained* had a correlation of **0.01** with how it did beyond team strength
  in the next meeting. For 350 derbies it was 0.07, too small and noisy to use. So head-to-head records are shown,
  and briefings can cite them, but they don't move projections.
- **Setting:** `DERBY_DAMPING` 0.75 → **0.67**. In 374 derbies since 2008 the result delivered 0.67 of the margin
  team strength predicted, against 1.03 in other matches.

### After GW14: bookmaker odds as a second opinion on team strength
- **New data:** football-data.co.uk odds (pre-match and closing, 1X2 and over/under 2.5) for every 2026/27 match,
  plus next-round odds once published. Each match's odds are turned into the goals the market expects for each
  side, and team attack/defence ratings are fitted from those (recent matches weighted more).
- **Test 1 (GW4–13, 100 matches):** bookmakers' closing odds forecast results slightly better than the model
  (Brier 0.620 vs 0.626); a 50/50 blend beat both (0.616). The model rated the strongest sides too low and the
  weakest too high (win probability vs the bookmakers: Arsenal −18, Man City −15, Hull +17, Coventry +10 points).
- **Test 2 (GW6–13, 80 matches, market ratings fitted only on earlier matches):** Brier by market weight
  0 → 0.613, 0.3 → 0.608, **0.5 → 0.608**, 0.7 → 0.610, 1.0 → 0.617; closing odds 0.602.
- **Setting:** new `MARKET_WEIGHT` = 0.5 (team ratings, and published odds for upcoming fixtures).

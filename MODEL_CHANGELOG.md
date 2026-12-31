# Model changelog

Model settings are **frozen as of GW12** (27 Nov 2026). From here on, a setting changes only when the
Model Auditor's evidence over several gameweeks supports it. Record each change below with the
evidence.

## Frozen settings (in `fpl_engine.py`)
| Setting | Value | What it does |
|---|---|---|
| `start_chance()` | 20% season, 80% recent | Chance of starting: last 6, last 3 and latest game, with and without missed games |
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
| `MIDWEEK_REST_DAYS` / multipliers | 3.5 days / 0.97 starts, 0.97 form | Midweek fatigue |
| `SCOUT_STEP` | 0 (logged only) | Scout outlook (−2..+2) on this gameweek's projection |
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

### After GW16: chance of starting reacts faster; midweek games matter less
- **Start chance, evidence (3,900 player-games, GW6–16):** the old blend (half season, half last six appearances)
  had a Brier error of 0.210. It never saw games a player missed completely, and was slow to notice someone
  losing his place (Schade was still at 50% after three straight bench games). Weighting the latest games more, and
  averaging with and without missed games, gives **0.186**, better in both halves of the season (0.206 → 0.179 and
  0.214 → 0.191). Among players who featured: 0.157 → 0.145.
- **Tried and rejected:** ignoring ban and injury spells altogether (error went up, 0.172 → 0.174).
- **Midweek:** `MIDWEEK_START_MULT` 0.9 → **0.97**. Players who had started the last three started 88% of games
  after a midweek cup or European tie on short rest (n=316) and 86% after a full week (n=798). After a midweek
  *league* game it was 83% (n=189, one round only), so rest is now shown in the app rather than modelled.
- **Backtest GW8–16, both changes:** error 1.56 → 1.55, correlation 0.459 → 0.463, average points of the
  model's top projections 4.90 → 5.35, best XI 480 → 489 points (your actual XIs: 474).
- **Known gap:** odds and press conferences aren't in the backtest, so it understates both.

### Panel replay, GW3–16 (no model change)
- **Test:** `panel_backtest.py` replays a fixed stand-in for each panel member, using pre-deadline data and pre-match odds.
  Transfers are judged over 3 gameweeks (12 per team, two teams); buying rules on all players in 9 position and price bands.
- **Held up:** projections beat the average regular (12.4 v 11.0 points over 3 gameweeks), and limiting buys to regulars beat
  buying anyone fit (+0.45, standard error 0.20).
- **Not proven:** odds-only team strength did best (13.2), but xG only (12.8) also beat the 50/50 blend (12.4), and a blend
  losing to both its halves looks like noise. `MARKET_WEIGHT` stays at 0.5. Check again after GW25.
- **Limits:** the 3-week windows overlap, so true uncertainty is wider than the standard errors. Some settings
  were tuned on these same weeks, which flatters the projections. News and judgement can't be replayed.

### Extra match stats tested, GW8–16 (no model change)
- **Question:** do other columns in FPL-Core-Insights improve on the current projection? Each was added to the projection in a
  small regression trained only on earlier gameweeks, using rates per 90 over a player's last six games.
- **Midfielders and forwards, next gameweek (1,069 rows), change in squared error (minus is better):** chances created
  **−0.5%** (standard error 0.3, better in 7 of 9 weeks); box touches +0.4%; xG on target +0.1%; random numbers +0.1%.
  Over 3 gameweeks: chances created −0.6% (better in 5 of 5, overlapping windows); box touches +0.4%; xG on target +0.6%.
- **Defenders:** nothing helped by more than its margin of error.
- **Big chances missed:** the column is blank for every player this season, so it can't be tested.
- **Decision:** none added. Chances created is the only candidate: a small gain, one of many comparisons, and no reliable
  improvement in the top 15 picks (+0.13 points, standard error 0.16). Test it again after GW25.
- **StatsBomb open data:** no current Premier League season (only 2003/04 and 2015/16), so not usable.

### Bug fix: missing player stats no longer count as missed games (GW19)
- FPL-Core-Insights publishes results before player stats. Everyone who played on 30 December was treated as having missed that
  game, so regulars dropped to about 78% to start (one fell to 49%) and the best XI for 633619 read 57.1 instead of 61.9.
- `core_insights.fill_from_fpl` now fills those games from FPL's live data. If that is unavailable, the game is ignored.
- No model settings changed. Reports run within about a day of a match before this fix may have been affected.

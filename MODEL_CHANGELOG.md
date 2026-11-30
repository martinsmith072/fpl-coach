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
| `DERBY_DAMPING` | 0.75 | Derbies soften the favourite's edge |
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

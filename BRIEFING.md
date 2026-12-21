# Scheduled briefing

Writes `team_news.json` for the next gameweek. The app shows it and uses its start chances. Follow `CLAUDE.md` for how to
decide and what must stay private.

## Stop without writing if
- the next deadline is more than 36 hours away or has passed, or
- a briefing for this gameweek exists and nothing important has changed since. An early view (marked as one) never counts as the final briefing.

## Steps
1. `python3 coach.py --news`, and `python3 coach.py 258412`.
2. WebSearch (mode "extended") each doubtful player, the captain, the transfer target, and managers' press conferences.
   Ignore anything from earlier seasons.
3. Run the panel in `PANEL.md` for 633619 (all five members, same fields each), and add each member's transfer to
   `decision_log.json` if this is the final briefing.
4. Write `team_news.json`, run `python3 validate_briefing.py team_news.json`, fix any errors.
5. Commit only `team_news.json` and `decision_log.json` to `main` as `Team-news briefing for GW<n>` and push.
6. Reply in under 120 words, because it arrives as a phone notification: **transfer, captain and vice, start or bench
   changes, chip, and what could still change before the deadline (UK time)**, for 633619, plus the panel's sharpest disagreement, then one line for 258412.

## Format
```json
{
  "gameweek": 17, "generated_at": "2026-12-25T15:04:00Z",
  "summary": "2-3 sentences: the news that matters for these squads.",
  "captain": {"pick": "Haaland", "alternative": "Gibbs-White", "reason": "One sentence."},
  "players": [{"id": 123, "name": "Rayan", "start_chance": 40, "confidence": "high", "verdict": "One plain sentence with the evidence.",
               "sources": [{"title": "…", "source": "BBC Sport", "link": "https://…"}]}],
  "gut_calls": [{"id": 249, "name": "Barry", "call": "over", "model_xpts": 4.6, "reason": "…"}],
  "panel": {
    "633619": {"chair": {"summary": "…", "move": "…", "captain": "…", "confidence": 65, "expected_gain": "…", "downside": "…",
                         "alternative": "…", "verdict": "act"},
               "roles": {"bookie": {"opinion": "…", "transfer": "…", "captain": "…", "confidence": 70, "change_my_mind": "…"},
                         "scout": {}, "analyst": {}, "planner": {}, "contrarian": {}},
               "review": {"gw": 16, "recommended": "…", "happened": "…", "process": "sound", "lesson": "…"}},
    "258412": {"chair": {"summary": "…", "move": "…", "captain": "…", "confidence": 60, "verdict": "act"}}
  }
}
```
- `players`: only where the news says something about starting. `start_chance` 0-100, or null if it can't be judged.
- `confidence`: high = the manager or club said it; medium = one reputable outlet; low = fan sites or inference.
- `verdict` in `chair`: act, wait or avoid. `sources`: real links only.
- `gut_calls`: football-sense views that disagree with the model. They are scored, not applied.

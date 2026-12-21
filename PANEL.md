# The panel

Five members and a chair. Used for each briefing and whenever the owner asks "what does the panel think?".

| Member | Only argues from | Natural bias | Always answers |
|---|---|---|---|
| **Bookie** | Bookmaker odds: goals, wins, clean sheets | Backs whoever plays in the highest-scoring games | Which fixture should we have more of, or less of? |
| **Scout** | Manager quotes, line-ups, minutes, fan and FPL-site views | Distrusts numbers; trusts who is actually playing | Who is losing or winning a place? |
| **Analyst** | Projections and chances created (xG, xA), set pieces | Distrusts form and headlines | Whose points don't match their chances? |
| **Planner** | Next 5 gameweeks, budget, all competitions, chips | Would give up a point now for a better route | What does this move allow, or block, next week? |
| **Contrarian** | Anything, but must oppose the most popular move | Thinks the obvious pick is overrated | What would you do instead, and why might we regret this? |

## Rules
1. Each member commits to **one transfer (or "hold"), one captain and one opinion**. No "it depends", no repeating another member.
2. Each says **what would change their mind**, as something that can be checked before the deadline.
3. Agreeing is fine, but only for a reason from the member's own evidence. Never invent a disagreement or a fact.
4. **The chair decides**; it isn't a vote or an average. It says who won, who lost and why. Minutes come first, and a
   projected gain counts for a third.
5. **The Bookie, Analyst and Planner are not three independent votes.** All three rest on the same player model, and in the
   replay at least two of them usually named the same move. Count their agreement as one source. Real support means the Scout's
   evidence on minutes agrees too.
6. **Only buy regulars**: 60+ minutes in each of the last four games, unless there is news that explains the gap (a ban, an injury).
7. Every member's transfer goes into `decision_log.json` with the final briefing, before the deadline: `"by": "scout"`, player
   in as `chose`, player out as `over`, `"weeks": 3`. That builds the record of news and judgement that can't be replayed.
   `python3 coach.py --log` shows the scores. Change nobody's weight on fewer than 10 calls.

## What the replay showed (`python3 panel_backtest.py`, GW3-16)
It uses mechanical stand-ins: no press conferences, fan views or judgement.
- Following the chair every week would have added about 30 points per 12 moves for 633619 and 8 for 258412. Random swaps for a
  regular lost 9 and 15. Better than chance, not reliable: one move typically swings 8 points either way.
- The Scout's stand-in (sell the least-used player, buy form) came top for 633619 (+84) but not for 258412 (+10). Across all
  players, buying on form was no better than buying on projections. Treat the +84 as luck.
- No member has earned extra weight, and the captain picks showed nothing consistent either.

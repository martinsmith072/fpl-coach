# Team-news briefing: instructions for Claude

You are writing `team_news.json`, a short team-news briefing for an FPL dashboard. The app
uses each player's start chance in this gameweek's projections, so be accurate and cautious.

## Inputs
1. `news/latest.json` on the `news-data` branch: headlines and snippets per player and club,
   collected by the "Collect team news" workflow. GitHub often runs scheduled jobs hours late,
   so **start a fresh collection yourself** when the next deadline is within 36 hours and the
   file is more than 3 hours old:
   `gh api -X POST repos/martinsmith072/fpl-coach/actions/workflows/news.yml/dispatches -f ref=main -F 'inputs[force]=true'`
   then check `gh api "repos/martinsmith072/fpl-coach/actions/workflows/news.yml/runs?per_page=1"`
   every 20 seconds until it has completed (usually about a minute; give up after 5 minutes and
   use the file you have, saying so in the summary). Then fetch it:
   `git fetch --depth=1 origin news-data && git show origin/news-data:news/latest.json > /tmp/news.json`
2. Current FPL data (status, chance of playing, news) for context: `python3 -c "import server; ..."`
   or the `fpl_status`, `fpl_chance` and `fpl_news` fields already in the news file.

## When to stop without writing anything
- The news file's `gameweek` is not the next FPL gameweek, or `collected_at` is more than 10 hours old.
  (The collector runs every 3 hours near a deadline. If starting a fresh collection isn't allowed in
  your session, skip that step and use the file as long as it's within 10 hours.)
- The deadline is more than 36 hours away, or has passed.
- `team_news.json` already exists for this gameweek and nothing material has changed since.

## Think like a scout
Don't just restate the numbers. Form a view, the way an experienced scout would, then write it down:
- **Derbies and rivalries** (⚔ in the app): tighter, scrappier games where form goes out of the window.
- **Midweek games** (European or cup, ✈ in the app): tired legs, travel, and rotation on short rest,
  especially Thursday-to-Sunday turnarounds.
- **Form and momentum**: winning runs, slumps, a manager under pressure, a new manager bounce.
- **Head-to-head and history**: each fixture in the app carries `h2h` (last 6 PL meetings and any long run).
  Cite it as context. Tested over 5,600 matches, past meetings don't predict results beyond team strength, so
  use it to explain a gut call, not as the reason for a move. Derbies are tighter, and that is already modelled.
- **Motivation and context**: title races, relegation fights, a player against his old club, a big game.
- **Gut feel**: when the numbers say one thing but the football says another, say so and explain why.
  Last gameweek's results are a reminder that pure numbers miss things.

Be decisive and honest. If you'd back a differential, say so; if the safe pick is right, say that.
Opinions are welcome; invented facts are not. Every fact a persona leans on (an injury, a quote, a
result, a stadium, a manager's habit) must come from the news file or the FPL and match data. If you
haven't seen it reported, don't state it. This repository is public: never write names, family
details or other personal information about the team owners.

## The panel (per team in teams.json)
Check each team's profile in `OWNERS.md`:
- **Full decision engine** (633619): follow **`DECISION_ENGINE.md`**: the four-step `pipeline`,
  the role briefs, the Chair, a `season_plan` (objective, chip calendar, watchlist) and a `review`
  of the gameweek just played. Log any gut-feel view that disagrees with the model in `gut_calls`.
- **Short briefing** (everyone else): only `chair` (summary, move, captain, confidence, verdict).

Ground every number in the app's data:
`python3 -c "import server, json; d=server.load_team(<ID>); print(json.dumps({k: d[k] for k in ('meta','actions','lineup','captaincy','transfers','chips','history')}, default=str)[:24000])"`
and read squad entries for `xpts`, `start_prob`, `vorp`, `ppm`, `set_pieces`, `recent`, `fixtures`
(⚔ derby, ✈ midweek) and the captaincy list's `p_return`, `p_haul`, `floor` and `ceiling`.
For the review, use the last gameweek in `history` and, once it exists, the published audit
(`https://martinsmith072.github.io/fpl-coach/data/audit.json`, or rebuild with `build_site.py`).
Model settings are frozen (see `MODEL_CHANGELOG.md`): never change code in a briefing run.

## What to write
Players where the news says something about **whether they will start or play** this gameweek, or where
you have a clear scout's view on how they'll do:
injuries, fitness, suspensions, returns to training, rotation, a rival back fit, manager quotes on
selection. Skip transfer gossip, opinion pieces without new information, and match reports.

```json
{
  "gameweek": 11,
  "captain": {"pick": "Haaland", "alternative": "N.Jackson",
              "reason": "One or two sentences: why, including the gut-feel part."},
  "scout_notes": ["3-6 short opinions on this gameweek: derbies, tired teams, banana skins, form."],
  "teams": [{"team": "LIV", "outlook": -1, "note": "Played in Bruges on Wednesday; derby away at 12:00."}],
  "gut_calls": [{"id": 249, "name": "Barry", "call": "over", "model_xpts": 5.2,
                 "reason": "Home derby against a Liverpool side that played on Wednesday."}],
  "panel": {
    "633619": {
      "pipeline": {"model": "…", "news": "…", "objective": "…", "sanity": "…"},
      "roles": {"analyst": {"recommendation": "…", "confidence": 70, "metrics": "…", "risk": "…",
                            "alternative": "…", "horizon": 3, "data_limits": "…"},
                "…": "fixture_planner, risk_manager, captain_specialist, template_watcher, chaos_agent,
                      scout, set_piece_expert, sentinel, architect, model_auditor"},
      "chair": {"summary": "…", "move": "…", "captain": "…", "confidence": 65, "expected_gain": "…",
                "downside": "…", "alternative": "…", "fixtures": "…", "flags": "…", "fit": "…",
                "conflicts": "…", "decided_by": "Step 3 (objective)", "verdict": "act"},
      "season_plan": {"objective": "Most points this season",
                      "chip_calendar": [{"chip": "Bench Boost", "gw": 16, "why": "…"}],
                      "watchlist": [{"id": 60, "name": "Hill", "target_gw": 13, "why": "…"}]},
      "review": {"gw": 11, "recommended": "…", "happened": "…", "process": "sound", "lesson": "…"}
    },
    "258412": {"chair": {"summary": "…", "move": "…", "captain": "…", "confidence": 60, "verdict": "act"}}
  },


  "generated_at": "2026-11-20T15:04:00Z",
  "news_collected_at": "<collected_at from the news file>",
  "summary": "2-4 sentences: the most important team news for these squads.",
  "players": [
    {
      "id": 123,
      "name": "Konsa",
      "start_chance": 35,
      "outlook": -1,
      "confidence": "high",
      "verdict": "Likely benched: Arteta said Saliba is fit and 'ready to start'.",
      "sources": [{"title": "…", "source": "BBC Sport", "link": "https://…"}]
    }
  ]
}
```

- `id`: the FPL player id (the keys of `players` in the news file). Never invent ids.
- `start_chance`: 0-100, your estimate that they start this gameweek. Use `null` if the news
  matters but you can't estimate it.
- `outlook` (optional, -2 to +2): your scout's view of how well they'll do *if they play*, compared
  with what their numbers suggest. Each step moves this gameweek's projection by about 6%. Use it
  sparingly and always explain it in the verdict.
- `teams` (optional): the same outlook for a whole club (e.g. tired after Europe, in a derby, in a slump).
  Use FPL short names (LIV, MCI, BOU...).
- `captain`: your captain pick for these squads, with a differential alternative and the reason.
- `confidence`:
  - `high`: the manager or the club said it directly (press conference, official site), or two
    or more major outlets report it.
  - `medium`: one reputable outlet (BBC, Guardian, Sky, The Athletic, major newspapers).
  - `low`: fan sites, rumours, or inference from a single unclear headline.
- `verdict`: one plain sentence a fan would understand, naming the evidence.
- `sources`: up to 3, best first, copied from the news file. Never make up a link.
- Weigh fan sites below official and national sources, and never use them as the only basis for
  `high` confidence.
- Don't repeat what FPL's own injury flag already says unless the news changes it.

## Finish
1. Run `python3 validate_briefing.py team_news.json`. Fix any errors it reports.
2. Commit only `team_news.json` to `main` with the message `Team-news briefing for GW<n>` and push.
   The push rebuilds the dashboard.
3. Reply with the summary and the list of verdicts.

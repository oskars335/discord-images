# garmin-mcp

A local MCP server that lets Claude read your Garmin Connect data and tell you what to change to
perform better. It runs on your own computer, only reads, and never stores your password.

## Set up

You need [uv](https://docs.astral.sh/uv/getting-started/installation/), git and Claude Desktop.
The commands are the same on macOS and Windows:

```
git clone -b claude/nice-franklin-zfs832 https://github.com/oskars335/discord-images.git
cd discord-images/garmin-mcp
uv sync
uv run garmin-mcp login
uv run garmin-mcp install
```

- `login` asks for your Garmin email, password and MFA code once.
- `install` adds the server to `claude_desktop_config.json`, keeps your other servers, and saves the
  old file as `claude_desktop_config.json.bak`.

Then quit Claude Desktop completely and open it again. Keep the folder where it is, because the
config points to it. If you move it, run `uv sync` and `install` again.

For Claude Code, run this in the folder instead of `install`:

```
claude mcp add --scope user garmin -- uv --directory "$PWD" run garmin-mcp
```

## Ask

- "What are the three things that would improve my running most?"
- "Should I train hard today?"
- "Analyze my last long run. Did I fade?"
- "Plan next week for a sub-50 10K. I can train four days."

There are also two ready-made prompts: `weekly_review` and `train_today`.

## Tools

| Tool | What it gives |
| --- | --- |
| `get_insights` | Prioritized findings, each with evidence and an action |
| `get_recovery` | Readiness, sleep, HRV, resting HR and stress against your own baseline |
| `get_training_load` | Weekly volume, acute/chronic load, monotony, HR zone mix |
| `get_fitness` | VO2 max, training status, race predictions, thresholds, efficiency trend |
| `list_activities` | Activities by date and sport |
| `analyze_activity` | Laps, HR zones, weather, aerobic decoupling |
| `find_garmin_data` | Searches the ~200 other datasets Garmin offers |
| `query_garmin_data` | Reads any of them |

## How the insights are decided

The rules are in `insights()` in `src/garmin_mcp/analysis.py`. They are common coaching heuristics
that you can edit, not medical advice.

- **Recovery:** last 7 days against the 4 weeks before. It is flagged when HRV drops by more than
  half your normal variation (at least 2 ms), or resting HR rises 3+ bpm.
- **Load:** last 7 days divided by the 28-day weekly average. Above 1.3 is a caution, above 1.5 a
  warning. Sports scientists dispute how well this ratio predicts injury, so treat it as a prompt
  to look, not a verdict.
- **Intensity:** flagged when under 65% of heart-rate time is in zones 1-2. This is only as good as
  the max HR and zones set in Garmin.
- **Efficiency:** speed or power per heartbeat, comparing similar sessions only.

When there is too little data, the metric is listed under `not_enough_data_for`.

## Privacy and limits

- The saved session is in `~/.garminconnect/garmin_tokens.json`. It gives access to your Garmin
  account, so do not share or commit it. Set `GARMIN_MCP_TOKENS` to use another folder.
- What the tools return is sent to Claude as part of your conversation.
- Garmin has no official API for personal use. This uses the unofficial
  [python-garminconnect](https://github.com/cyberjunky/python-garminconnect) library, so a change at
  Garmin can break it. `uv lock --upgrade && uv sync` usually brings the fix.

## Problems

- **"Not logged in":** run `uv run garmin-mcp login --force`.
- **"Rate limiting":** wait, then try again. Repeated logins make it worse.
- **Tools do not appear:** quit Claude Desktop fully (tray or menu bar), then check its MCP log.

Run the tests with `uv run pytest`. They use fake data and need no Garmin account.

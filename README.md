# Spawtz Schedule Sync

GitHub Actions automation that scrapes a [Spawtz](https://spawtz.com) fixtures page for one team and syncs the games to a public Google Calendar. Built for **Giroud Sandstorm** (5v5 Sydney, Monday Night Men's Division 4) but configurable for any Spawtz league.

Sibling of [oztag_schedule_assemblesports](https://github.com/miloli-git/oztag_schedule_assemblesports), same idea for a different fixtures platform.

## What it does

- Runs daily at 8am Sydney, plus on demand
- Scrapes the Spawtz fixtures page (server rendered HTML, no auth needed) and the standings page, where played rounds and their scores live after rolling off the fixtures page
- Creates a Google Calendar owned by a service account, makes it public
- Upserts one event per fixture, keyed by the Spawtz fixture id, so time or opponent changes update in place and removed future fixtures are deleted
- Once a result is posted, the score goes into the event title (team's tally first); upcoming events carry the team's ladder position in the description
- Prints subscribe links, the ladder line, and a fixtures and results table in the Actions run summary, and logs when played games are still missing results (to learn the league's upload timing)

No one needs a Google account with edit access. The service account owns the calendar; everyone else just subscribes to a link.

## Setup

1. **Service account**: reuse or [create](https://console.cloud.google.com/iam-admin/serviceaccounts) a Google Cloud service account with the **Google Calendar API enabled** on its project. Download the JSON key.
2. **Repo secret**: add the full key JSON as the `GOOGLE_CREDENTIALS_JSON` secret (Settings, Secrets and variables, Actions).
3. **Run it**: Actions, Spawtz Schedule Sync, Run workflow. The run summary shows the subscribe links. Share the "Google Calendar (add)" link with the team.

That is the whole setup. The calendar is created on the first run.

## Configuration

All optional, set as repo **Variables**:

| Variable | Default | Description |
|---|---|---|
| `FIXTURES_URL` | 5v5 Sydney league 1309, season 21 | Full Spawtz fixtures URL including SeasonId |
| `STANDINGS_URL` | `FIXTURES_URL` with `/Standings` | Spawtz standings URL (results + ladder) |
| `TEAM_NAME` | `Giroud Sandstorm` | Team to track, must match the page exactly |
| `CALENDAR_NAME` | same as `TEAM_NAME` | Google Calendar name |
| `TIMEZONE` | `Australia/Sydney` | IANA timezone |
| `GAME_DURATION_MIN` | `40` | Event length in minutes |
| `LOCATION` | `5v5 Sydney, Camellia NSW` | Event location (court is prepended automatically) |

## New season

Spawtz gives each season a new `SeasonId`. When a new season starts, update the `FIXTURES_URL` repo variable with the new URL from the league site. Everything else carries over, and the same calendar keeps being updated.

## Local testing

```bash
pip install -r requirements.txt
python check_schedule.py --dry-run          # scrape and print, no Google calls
GOOGLE_CREDENTIALS_JSON="$(cat key.json)" python check_schedule.py
```

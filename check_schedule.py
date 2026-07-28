#!/usr/bin/env python3
"""Scrape Spawtz fixtures + standings for one team and sync to a Google Calendar.

The calendar is created and owned by the service account, made public, and the
subscribe links are printed on every run. Events are keyed by the Spawtz fixture id
(stored in an extended property) so reruns update in place, and future fixtures that
disappear from the page are removed.

Played rounds roll off the fixtures page, so recent rounds and their scores are
read from the standings page (same FTable markup) and merged in. A played game's
score goes into the event title; the team's ladder line goes into upcoming
events' descriptions.

Environment:
  GOOGLE_CREDENTIALS_JSON  service account key JSON (raw string). Required unless --dry-run.
  FIXTURES_URL             Spawtz fixtures URL (default: 5v5 Sydney league 1309 season 21)
  STANDINGS_URL            Spawtz standings URL (default: FIXTURES_URL with /Standings)
  TEAM_NAME                team to track (default: Giroud Sandstorm)
  CALENDAR_NAME            calendar summary (default: TEAM_NAME)
  TIMEZONE                 IANA tz (default: Australia/Sydney)
  GAME_DURATION_MIN        event length in minutes (default: 40)
  LOCATION                 event location string (default: 5v5 Sydney, Camellia NSW)
"""

import argparse
import json
import os
import re
import sys
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import requests
from bs4 import BeautifulSoup

DEFAULT_URL = (
    "https://5v5sydney.spawtz.com/Leagues/Fixtures"
    "?SportId=0&VenueId=9&LeagueId=1309&SeasonId=21&DivisionId=0"
)

# "or" fallbacks: unset GitHub Actions vars arrive as empty strings
FIXTURES_URL = os.environ.get("FIXTURES_URL") or DEFAULT_URL
# Played rounds roll off the fixtures page; their results only appear on the
# standings page, which repeats the same FTable markup for recent rounds.
STANDINGS_URL = os.environ.get("STANDINGS_URL") or FIXTURES_URL.replace(
    "/Fixtures", "/Standings"
)
TEAM_NAME = os.environ.get("TEAM_NAME") or "Giroud Sandstorm"
CALENDAR_NAME = os.environ.get("CALENDAR_NAME") or TEAM_NAME
TIMEZONE = os.environ.get("TIMEZONE") or "Australia/Sydney"
GAME_DURATION_MIN = int(os.environ.get("GAME_DURATION_MIN") or "40")
LOCATION = os.environ.get("LOCATION") or "5v5 Sydney, Camellia NSW"

FIXTURE_ID_PROP = "spawtzFixtureId"


def fetch_html(url, local_env_var):
    local = os.environ.get(local_env_var)
    if local:
        with open(local, encoding="utf-8") as f:
            return f.read()
    resp = requests.get(url, timeout=30, headers={"User-Agent": "Mozilla/5.0"})
    resp.raise_for_status()
    return resp.text


def parse_fixtures(html, required=True):
    """Return (league_title, [fixture dicts]) for TEAM_NAME from the FTables."""
    soup = BeautifulSoup(html, "html.parser")
    title_tag = soup.find("h3")
    league_title = title_tag.get_text(" ", strip=True) if title_tag else ""
    league_title = re.sub(r"\s*-\s*\(.*$", "", league_title)

    tables = soup.find_all("table", class_="FTable")
    if not tables and required:
        raise RuntimeError("No table.FTable found. Page layout may have changed.")

    tz = ZoneInfo(TIMEZONE)
    fixtures = []
    current_date = None
    rows = [tr for table in tables for tr in table.find_all("tr")]
    for tr in rows:
        classes = tr.get("class") or []
        if "FHeader" in classes:
            # e.g. "Monday 03 Aug 2026"
            current_date = datetime.strptime(tr.get_text(strip=True), "%A %d %b %Y").date()
            continue
        if "FRow" not in classes or current_date is None:
            continue
        home = tr.find("td", class_="FHomeTeam")
        away = tr.find("td", class_="FAwayTeam")
        if home is None or away is None:
            continue
        home_name = home.get_text(" ", strip=True)
        away_name = away.get_text(" ", strip=True)
        if TEAM_NAME not in (home_name, away_name):
            continue

        time_text = tr.find("td", class_="FDate").get_text(strip=True)
        start_time = datetime.strptime(time_text, "%I:%M%p").time()
        start = datetime.combine(current_date, start_time, tzinfo=tz)

        area_td = tr.find("td", class_="FPlayingArea")
        area = area_td.get_text(" ", strip=True) if area_td else ""

        score_td = tr.find("td", class_="FScore")
        score_text = score_td.get_text(" ", strip=True) if score_td else ""
        nobr = score_td.find(attrs={"data-fixture-id": True}) if score_td else None
        fixture_id = nobr["data-fixture-id"] if nobr else f"{current_date}-{time_text}"

        is_home = home_name == TEAM_NAME
        fixtures.append(
            {
                "fixture_id": str(fixture_id),
                "start": start,
                "end": start + timedelta(minutes=GAME_DURATION_MIN),
                "opponent": away_name if is_home else home_name,
                "is_home": is_home,
                "area": area,
                "score": "" if score_text.lower() == "vs" else score_text,
            }
        )
    return league_title, fixtures


def parse_ladder(html):
    """Return TEAM_NAME's row from the standings STTable, or None."""
    soup = BeautifulSoup(html, "html.parser")
    table = soup.find("table", class_="STTable")
    if table is None:
        return None
    for tr in table.find_all("tr"):
        team_td = tr.find("td", class_="STTeamCell")
        if team_td is None or team_td.get_text(" ", strip=True) != TEAM_NAME:
            continue
        # cells after the team cell: Pld W L D FF FA F A Dif B Pts
        tds = tr.find_all("td")
        team_idx = tds.index(team_td)
        stats = [td.get_text(strip=True) for td in tds[team_idx + 1 :]]
        if len(stats) < 11:
            return None
        pld, w, l, d, _ff, _fa, f, a, _dif, _b, pts = stats[:11]
        return {
            "position": tr.get("data-position", "?"),
            "played": pld,
            "record": f"{w}W {l}L {d}D",
            "for_against": f"{f}:{a}",
            "points": pts,
        }
    return None


def ladder_line(ladder):
    return (
        f"Ladder: {ordinal(ladder['position'])} | {ladder['record']} after "
        f"{ladder['played']} | {ladder['for_against']} | {ladder['points']} pts"
    )


def ordinal(n):
    try:
        n = int(n)
    except ValueError:
        return str(n)
    suffix = {1: "st", 2: "nd", 3: "rd"}.get(n % 10 if n % 100 not in (11, 12, 13) else 0, "th")
    return f"{n}{suffix}"


def merge_fixtures(primary, extra):
    """Merge standings-page fixtures (extra) into fixtures-page ones (primary).

    Standings-page rows win when they carry a score; standings-only rows
    (played rounds that rolled off the fixtures page) are added.
    """
    by_id = {fx["fixture_id"]: fx for fx in primary}
    for fx in extra:
        have = by_id.get(fx["fixture_id"])
        if have is None or (fx["score"] and not have["score"]):
            by_id[fx["fixture_id"]] = fx
    return sorted(by_id.values(), key=lambda fx: fx["start"])


def display_score(fx):
    """Score with TEAM_NAME's tally first regardless of home/away.

    Spawtz shows scores home-first; the exact separator is unknown until the
    league posts its first result, so fall back to the raw text if it doesn't
    look like two numbers.
    """
    if not fx["score"]:
        return ""
    m = re.fullmatch(r"(\d+)\s*[-–v:]*\s*(\d+)", fx["score"])
    if not m:
        return fx["score"]
    home, away = m.group(1), m.group(2)
    return f"{home} - {away}" if fx["is_home"] else f"{away} - {home}"


def build_event(fx, league_title, ladder=None, now=None):
    score = display_score(fx)
    summary = f"{TEAM_NAME} vs {fx['opponent']}"
    if score:
        summary += f" ({score})"
    desc_lines = [f"{TEAM_NAME} vs {fx['opponent']}"]
    if fx["area"]:
        desc_lines.append(fx["area"])
    if score:
        desc_lines.append(f"Result ({TEAM_NAME} first): {score}")
    if ladder and now is not None and fx["start"] > now:
        desc_lines.append(ladder_line(ladder))
    if league_title:
        desc_lines.append(league_title)
    desc_lines.append(f"Fixtures: {FIXTURES_URL}")
    desc_lines.append(f"Standings: {STANDINGS_URL}")
    location = f"{fx['area']}, {LOCATION}" if fx["area"] else LOCATION
    return {
        "summary": summary,
        "location": location,
        "description": "\n".join(desc_lines),
        "start": {"dateTime": fx["start"].isoformat(), "timeZone": TIMEZONE},
        "end": {"dateTime": fx["end"].isoformat(), "timeZone": TIMEZONE},
        "extendedProperties": {"private": {FIXTURE_ID_PROP: fx["fixture_id"]}},
    }


def event_differs(existing, desired):
    if existing.get("summary") != desired["summary"]:
        return True
    if existing.get("location") != desired["location"]:
        return True
    if existing.get("description") != desired["description"]:
        return True
    for key in ("start", "end"):
        have = datetime.fromisoformat(existing[key]["dateTime"])
        want = datetime.fromisoformat(desired[key]["dateTime"])
        if have != want:
            return True
    return False


def get_service():
    from google.oauth2 import service_account
    from googleapiclient.discovery import build

    creds_json = os.environ.get("GOOGLE_CREDENTIALS_JSON")
    if not creds_json:
        sys.exit("GOOGLE_CREDENTIALS_JSON is not set")
    info = json.loads(creds_json)
    creds = service_account.Credentials.from_service_account_info(
        info, scopes=["https://www.googleapis.com/auth/calendar"]
    )
    return build("calendar", "v3", credentials=creds, cache_discovery=False)


def find_or_create_calendar(service):
    page_token = None
    while True:
        resp = service.calendarList().list(pageToken=page_token).execute()
        for cal in resp.get("items", []):
            if cal.get("summary") == CALENDAR_NAME:
                return cal["id"], False
        page_token = resp.get("nextPageToken")
        if not page_token:
            break
    created = (
        service.calendars()
        .insert(body={"summary": CALENDAR_NAME, "timeZone": TIMEZONE})
        .execute()
    )
    cal_id = created["id"]
    service.acl().insert(
        calendarId=cal_id, body={"role": "reader", "scope": {"type": "default"}}
    ).execute()
    return cal_id, True


def list_existing(service, cal_id):
    events = {}
    page_token = None
    while True:
        resp = (
            service.events()
            .list(calendarId=cal_id, maxResults=2500, singleEvents=True, pageToken=page_token)
            .execute()
        )
        for ev in resp.get("items", []):
            fid = (
                ev.get("extendedProperties", {}).get("private", {}).get(FIXTURE_ID_PROP)
            )
            if fid:
                events[fid] = ev
        page_token = resp.get("nextPageToken")
        if not page_token:
            break
    return events


def subscribe_links(cal_id):
    from urllib.parse import quote

    cid = quote(cal_id, safe="")
    return {
        "Google Calendar (add)": f"https://calendar.google.com/calendar/r?cid={cid}",
        "iCal / Apple / Outlook": f"https://calendar.google.com/calendar/ical/{cid}/public/basic.ics",
        "Web view": f"https://calendar.google.com/calendar/embed?src={cid}",
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true", help="scrape and print, no Google calls")
    args = parser.parse_args()

    league_title, fixtures = parse_fixtures(fetch_html(FIXTURES_URL, "FIXTURES_HTML_FILE"))
    standings_html = fetch_html(STANDINGS_URL, "STANDINGS_HTML_FILE")
    _, recent = parse_fixtures(standings_html, required=False)
    fixtures = merge_fixtures(fixtures, recent)
    ladder = parse_ladder(standings_html)

    now = datetime.now(ZoneInfo(TIMEZONE))
    played = [fx for fx in fixtures if fx["start"] < now]
    pending = [fx for fx in played if not fx["score"]]
    print(f"League: {league_title}")
    print(f"Found {len(fixtures)} fixtures for {TEAM_NAME}:")
    for fx in fixtures:
        score = f"  [{display_score(fx)}]" if fx["score"] else ""
        print(f"  {fx['start']:%a %d %b %Y %I:%M%p}  {fx['area']:<10} vs {fx['opponent']}{score}")
    if ladder:
        print(ladder_line(ladder))
    # log whether results are up yet, to learn the league's upload timing
    if pending:
        print(f"Results not yet posted for {len(pending)} played game(s): "
              + ", ".join(f"{fx['start']:%d %b}" for fx in pending))
    elif played:
        print("All played games have results posted.")

    if args.dry_run:
        return
    if not fixtures:
        print("No fixtures found, leaving calendar untouched.")
        return

    service = get_service()
    cal_id, created = find_or_create_calendar(service)
    print(f"\nCalendar: {CALENDAR_NAME} ({'created' if created else 'existing'}) id={cal_id}")

    existing = list_existing(service, cal_id)
    seen, added, updated = set(), 0, 0
    for fx in fixtures:
        seen.add(fx["fixture_id"])
        desired = build_event(fx, league_title, ladder=ladder, now=now)
        ev = existing.get(fx["fixture_id"])
        if ev is None:
            service.events().insert(calendarId=cal_id, body=desired).execute()
            added += 1
        elif event_differs(ev, desired):
            service.events().update(calendarId=cal_id, eventId=ev["id"], body=desired).execute()
            updated += 1

    removed = 0
    for fid, ev in existing.items():
        if fid in seen:
            continue
        start = datetime.fromisoformat(ev["start"]["dateTime"])
        if start > now:
            service.events().delete(calendarId=cal_id, eventId=ev["id"]).execute()
            removed += 1

    print(f"Sync: {added} added, {updated} updated, {removed} removed, {len(fixtures)} total on page")

    links = subscribe_links(cal_id)
    print("\nSubscribe links:")
    for label, url in links.items():
        print(f"  {label}: {url}")

    summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary_path:
        with open(summary_path, "a", encoding="utf-8") as f:
            f.write(f"### {CALENDAR_NAME} schedule sync\n\n")
            f.write(f"{added} added, {updated} updated, {removed} removed\n\n")
            if ladder:
                f.write(f"{ladder_line(ladder)}\n\n")
            if pending:
                f.write(
                    "Results not yet posted for: "
                    + ", ".join(f"{fx['start']:%d %b}" for fx in pending)
                    + "\n\n"
                )
            for label, url in links.items():
                f.write(f"- **{label}**: {url}\n")
            f.write("\n| Date | Time | Court | Opponent | Result |\n|---|---|---|---|---|\n")
            for fx in fixtures:
                f.write(
                    f"| {fx['start']:%a %d %b} | {fx['start']:%I:%M%p} | {fx['area']} "
                    f"| {fx['opponent']} | {display_score(fx) or ''} |\n"
                )


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""Scrape a Spawtz fixtures page for one team and sync the games to a Google Calendar.

The calendar is created and owned by the service account, made public, and the
subscribe links are printed on every run. Events are keyed by the Spawtz fixture id
(stored in an extended property) so reruns update in place, and future fixtures that
disappear from the page are removed.

Environment:
  GOOGLE_CREDENTIALS_JSON  service account key JSON (raw string). Required unless --dry-run.
  FIXTURES_URL             Spawtz fixtures URL (default: 5v5 Sydney league 1309 season 21)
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
TEAM_NAME = os.environ.get("TEAM_NAME") or "Giroud Sandstorm"
CALENDAR_NAME = os.environ.get("CALENDAR_NAME") or TEAM_NAME
TIMEZONE = os.environ.get("TIMEZONE") or "Australia/Sydney"
GAME_DURATION_MIN = int(os.environ.get("GAME_DURATION_MIN") or "40")
LOCATION = os.environ.get("LOCATION") or "5v5 Sydney, Camellia NSW"

FIXTURE_ID_PROP = "spawtzFixtureId"


def fetch_html():
    local = os.environ.get("FIXTURES_HTML_FILE")
    if local:
        with open(local, encoding="utf-8") as f:
            return f.read()
    resp = requests.get(FIXTURES_URL, timeout=30, headers={"User-Agent": "Mozilla/5.0"})
    resp.raise_for_status()
    return resp.text


def parse_fixtures(html):
    """Return (league_title, [fixture dicts]) for TEAM_NAME from the FTable."""
    soup = BeautifulSoup(html, "html.parser")
    title_tag = soup.find("h3")
    league_title = title_tag.get_text(" ", strip=True) if title_tag else ""
    league_title = re.sub(r"\s*-\s*\(.*$", "", league_title)

    tables = soup.find_all("table", class_="FTable")
    if not tables:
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

        opponent = away_name if home_name == TEAM_NAME else home_name
        fixtures.append(
            {
                "fixture_id": str(fixture_id),
                "start": start,
                "end": start + timedelta(minutes=GAME_DURATION_MIN),
                "opponent": opponent,
                "area": area,
                "score": "" if score_text.lower() == "vs" else score_text,
            }
        )
    return league_title, fixtures


def build_event(fx, league_title):
    desc_lines = [f"{TEAM_NAME} vs {fx['opponent']}"]
    if fx["area"]:
        desc_lines.append(fx["area"])
    if fx["score"]:
        desc_lines.append(f"Result: {fx['score']}")
    if league_title:
        desc_lines.append(league_title)
    desc_lines.append(f"Fixtures: {FIXTURES_URL}")
    location = f"{fx['area']}, {LOCATION}" if fx["area"] else LOCATION
    return {
        "summary": f"{TEAM_NAME} vs {fx['opponent']}",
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

    league_title, fixtures = parse_fixtures(fetch_html())
    print(f"League: {league_title}")
    print(f"Found {len(fixtures)} fixtures for {TEAM_NAME}:")
    for fx in fixtures:
        score = f"  [{fx['score']}]" if fx["score"] else ""
        print(f"  {fx['start']:%a %d %b %Y %I:%M%p}  {fx['area']:<10} vs {fx['opponent']}{score}")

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
        desired = build_event(fx, league_title)
        ev = existing.get(fx["fixture_id"])
        if ev is None:
            service.events().insert(calendarId=cal_id, body=desired).execute()
            added += 1
        elif event_differs(ev, desired):
            service.events().update(calendarId=cal_id, eventId=ev["id"], body=desired).execute()
            updated += 1

    removed = 0
    now = datetime.now(ZoneInfo(TIMEZONE))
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
            for label, url in links.items():
                f.write(f"- **{label}**: {url}\n")
            f.write("\n| Date | Time | Court | Opponent |\n|---|---|---|---|\n")
            for fx in fixtures:
                f.write(
                    f"| {fx['start']:%a %d %b} | {fx['start']:%I:%M%p} | {fx['area']} | {fx['opponent']} |\n"
                )


if __name__ == "__main__":
    main()

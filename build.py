"""Builds tv.ics from TVmaze's free schedule for the shows in shows.json."""
import datetime as dt
import json
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from zoneinfo import ZoneInfo

ET, UTC = ZoneInfo("America/New_York"), dt.timezone.utc
DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
NOW = dt.datetime.now(UTC)
TODAY = NOW.astimezone(ET).date()
START, END = TODAY - dt.timedelta(days=14), TODAY + dt.timedelta(days=120)
SLOT_END = TODAY + dt.timedelta(days=28)


def fetch(show):
    url = f"https://api.tvmaze.com/shows/{show['id']}?embed=episodes"
    for attempt in range(8):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "tv-calendar"})
            with urllib.request.urlopen(req, timeout=20) as r:
                return show, json.load(r)
        except Exception as e:  # rate limit or a network blip
            err = e
            time.sleep(2 + attempt)
    raise RuntimeError(f"{show['name']}: {err}")


def esc(s):
    return s.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\n", "\\n")


def fold(line):
    out, cur = [], ""
    for ch in line:
        if len((cur + ch).encode()) > 73:
            out.append(cur)
            cur = " "
        cur += ch
    return "\r\n".join(out + [cur])


def event(uid, start, minutes, show, text):
    end = start + dt.timedelta(minutes=minutes or 60)
    z = "%Y%m%dT%H%M%SZ"
    return start, [
        "BEGIN:VEVENT", f"UID:{uid}@tv-calendar", f"DTSTAMP:{NOW:{z}}",
        f"DTSTART:{start.astimezone(UTC):{z}}", f"DTEND:{end.astimezone(UTC):{z}}",
        "SUMMARY:" + esc(f"{show['name']} ({show['network']})"),
        "LOCATION:" + esc(show["network"]), "DESCRIPTION:" + esc(text),
        "TRANSP:TRANSPARENT", "END:VEVENT",
    ]


def events(show, data):
    seen = set()
    for ep in data["_embedded"]["episodes"]:
        if not ep.get("airstamp") or not ep.get("airdate"):
            continue
        day = dt.date.fromisoformat(ep["airdate"])
        if START <= day <= END:
            seen.add(day)
            text = f"Season {ep['season']}, episode {ep['number']}: {ep['name']}\nSchedule: TVmaze"
            yield event(f"ep-{ep['id']}", dt.datetime.fromisoformat(ep["airstamp"]), ep.get("runtime"), show, text)
    sched = data["schedule"]
    if not show.get("usual_slot") or data["status"] != "Running" or not sched["time"]:
        return
    h, m = map(int, sched["time"].split(":"))
    day = TODAY
    while day <= SLOT_END:
        if DAYS[day.weekday()] in sched["days"] and day not in seen:
            start = dt.datetime(day.year, day.month, day.day, h, m, tzinfo=ET)
            yield event(f"slot-{show['id']}-{day}", start, data.get("averageRuntime"), show,
                        "Usual time slot. No listing for this day yet, so it may change.\nSchedule: TVmaze")
        day += dt.timedelta(days=1)


shows = json.load(open("shows.json"))
with ThreadPoolExecutor(3) as pool:
    items = [e for show, data in pool.map(fetch, shows) for e in events(show, data)]
if len(items) < 50:
    sys.exit(f"only {len(items)} events, keeping the old calendar")
items.sort(key=lambda e: (e[0], e[1][1]))
lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//tv-calendar//EN", "CALSCALE:GREGORIAN",
         "METHOD:PUBLISH", "X-WR-CALNAME:TV Shows", "REFRESH-INTERVAL;VALUE=DURATION:PT12H",
         "X-PUBLISHED-TTL:PT12H"]
lines += [l for _, e in items for l in e] + ["END:VCALENDAR"]
with open("tv.ics", "w", newline="") as f:
    f.write("\r\n".join(map(fold, lines)) + "\r\n")
print(len(items), "events")

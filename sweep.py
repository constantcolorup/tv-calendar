"""Adds brand-new shows to shows.json and writes the Stremio rows (newest first)."""
import datetime as dt
import json
import os
import re
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from zoneinfo import ZoneInfo

ROWS = ["CNN", "FOX", "NBC", "CBS", "ABC", "HGTV", "Food Network",
        "TBS", "Nat Geo", "MTV", "FX", "Other Cable"]
SWEPT = set(ROWS) - {"Other Cable"}  # that row is hand-picked
ROW_NAMES = {"National Geographic": "Nat Geo", "FXX": "FX"}  # TVmaze name: row name
SKIP_TYPES = {"Sports", "Award Show"}
TODAY = dt.datetime.now(ZoneInfo("America/New_York")).date()
DAYS = [TODAY + dt.timedelta(d) for d in range(-int(os.environ.get("DAYS_BACK", 75)), 15)]


def get(url):
    for attempt in range(8):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "tv-calendar"})
            with urllib.request.urlopen(req, timeout=20) as r:
                return json.load(r)
        except Exception as e:  # rate limit or a network blip
            err = e
            time.sleep(2 + attempt)
    raise RuntimeError(f"{url}: {err}")


def norm(name):
    return re.sub(r"\W", "", name.lower())


def find_imdb(show):
    """Stremio needs an IMDb id. TVmaze often lacks one for a new show, so ask Stremio's catalog."""
    if show["externals"].get("imdb"):
        return show["externals"]["imdb"]
    q = urllib.parse.quote(show["name"], safe="")
    found = get(f"https://v3-cinemeta.strem.io/catalog/series/top/search={q}.json").get("metas") or []
    for m in found:
        year = re.match(r"\d{4}", str(m.get("releaseInfo") or ""))
        if norm(m["name"]) == norm(show["name"]) and year and abs(int(year[0]) - int(show["premiered"][:4])) <= 1:
            return m["id"]


def sweep(shows):
    known, imdbs = {s["id"]: s for s in shows}, {s.get("imdb") for s in shows}
    with ThreadPoolExecutor(4) as pool:
        days = pool.map(lambda d: get(f"https://api.tvmaze.com/schedule?country=US&date={d}"), DAYS)
        found = {e["show"]["id"]: e["show"] for day in days for e in day}
    for s in sorted(found.values(), key=lambda s: s.get("premiered") or ""):
        network = (s.get("network") or {}).get("name")
        if (s.get("premiered") or "") < str(DAYS[0]):
            continue
        if s["id"] in known:
            known[s["id"]]["premiered"] = s["premiered"]
            continue
        row = ROW_NAMES.get(network, network)
        if row not in SWEPT or s["type"] in SKIP_TYPES:
            continue
        imdb = find_imdb(s)
        if not imdb:
            print("no IMDb id yet, will retry:", s["name"])
        elif imdb not in imdbs:
            print("new:", s["name"], network)
            shows.append({"id": s["id"], "imdb": imdb, "name": s["name"], "network": network,
                          "rows": [row], "premiered": s["premiered"],
                          "poster": (s.get("image") or {}).get("medium")})


def add_requested(shows):
    """Shows named in add.txt, one per line. A name can stay in the file once it is added."""
    for name in map(str.strip, open("add.txt")):
        if not name or name.startswith("#"):
            continue
        found = get("https://api.tvmaze.com/search/shows?q=" + urllib.parse.quote(name, safe=""))
        if not found:
            print("not found:", name)
            continue
        s = found[0]["show"]
        network = (s.get("network") or s.get("webChannel") or {}).get("name") or "Other"
        imdb = find_imdb(s) if s.get("premiered") else None
        if not imdb:
            print("no IMDb id yet, will retry:", name)
        elif s["id"] not in {x["id"] for x in shows} and imdb not in {x.get("imdb") for x in shows}:
            row = ROW_NAMES.get(network, network)
            row = row if row in SWEPT else "Other Cable"
            print("added:", s["name"], s["premiered"], "to", row)
            shows.append({"id": s["id"], "imdb": imdb, "name": s["name"], "network": network,
                          "rows": [row], "premiered": s["premiered"],
                          "poster": (s.get("image") or {}).get("medium")})


def add_hallmark(movies):
    """New Hallmark movies, from Wikipedia's list of premieres. TVmaze only covers the Christmas ones."""
    title = f"List_of_Hallmark_Channel_Original_Movies_({TODAY.year // 10 * 10}s)"
    text = get("https://en.wikipedia.org/w/api.php?action=parse&prop=wikitext&redirects=1&format=json&formatversion=2"
               f"&page={title}")["parse"]["wikitext"]
    text = re.sub(r"<ref[^>]*/>|<ref.*?</ref>", "", text, flags=re.S)
    text = re.sub(r"\[\[(?:[^|\]]*\|)?([^\]]*)\]\]", r"\1", text)
    known, wanted = {m["name"] for m in movies}, []
    for line in re.split(r"\n\|-", text):
        name = re.search(r"''+(.+?)''+", line)
        aired = re.search(r"\b([A-Z][a-z]+ \d{1,2}, 20\d\d)", line)
        if name and aired and name[1].strip() not in known:
            day = dt.datetime.strptime(aired[1], "%B %d, %Y").date()
            if TODAY - dt.timedelta(450) <= day <= TODAY:
                wanted.append((str(day), name[1].strip()))

    def key(name):
        return re.sub(r"^the", "", norm(name.replace("&", "and")))

    def look_up(movie):
        q = urllib.parse.quote(movie[1], safe="")
        for m in get(f"https://v3-cinemeta.strem.io/catalog/movie/top/search={q}.json").get("metas") or []:
            year = re.match(r"\d{4}", str(m.get("releaseInfo") or ""))
            # some premiered elsewhere (Hallmark+) a year or two earlier
            if key(m["name"]) == key(movie[1]) and year and 0 <= int(movie[0][:4]) - int(year[0]) <= 2:
                return m["id"]

    with ThreadPoolExecutor(4) as pool:
        for (day, name), imdb in zip(wanted, pool.map(look_up, wanted)):
            if not imdb:
                print("no Stremio page yet, will retry:", name)
            elif imdb not in {m["imdb"] for m in movies}:
                print("new movie:", name, day)
                movies.append({"imdb": imdb, "name": name, "premiered": day})


def rated_posters(imdbs):
    """Posters with IMDb, Metacritic and Rotten Tomatoes scores, from ratingposterdb.com's free public key.
    Titles it does not have, or all of them if it is down, keep their plain poster."""
    def check(imdb):
        url = f"https://api.ratingposterdb.com/t0-free-rpdb/imdb/poster-default/{imdb}.jpg"
        for _ in range(2):
            try:
                req = urllib.request.Request(url, headers={"User-Agent": "tv-calendar"})
                with urllib.request.urlopen(req, timeout=10) as r:
                    if r.headers.get_content_type().startswith("image/"):
                        return imdb, url
            except Exception:
                time.sleep(0.5)
        return imdb, None

    with ThreadPoolExecutor(8) as pool:
        return {imdb: url for imdb, url in pool.map(check, sorted(imdbs)) if url}


def write(path, data):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w") as f:
        json.dump(data, f, ensure_ascii=False)


def freshness(show):
    """Latest premiere first. Shows that have not aired yet keep their place further down."""
    day = show.get("premiered", "")
    return day if day <= str(TODAY) else ""


shows = json.load(open("shows.json"))
add_requested(shows)
sweep(shows)
with open("shows.json", "w") as f:
    f.write("[\n" + ",\n".join("  " + json.dumps(s, ensure_ascii=False) for s in shows) + "\n]\n")

movies = json.load(open("movies.json"))
try:
    add_hallmark(movies)
except Exception as e:  # the shows must still update if Wikipedia changes or is down
    print("Hallmark skipped:", e)
movies = sorted(movies, key=lambda m: m["premiered"], reverse=True)[:100]
with open("movies.json", "w") as f:
    f.write("[\n" + ",\n".join("  " + json.dumps(m, ensure_ascii=False) for m in movies) + "\n]\n")
rated = rated_posters({s["imdb"] for s in shows if s["rows"]} | {m["imdb"] for m in movies})
print("posters with ratings:", len(rated))
write("catalog/movie/hallmark.json", {"metas": [
    {"id": m["imdb"], "type": "movie", "name": m["name"], "releaseInfo": m["premiered"][:4],
     "poster": rated.get(m["imdb"]) or f"https://images.metahub.space/poster/medium/{m['imdb']}/img"} for m in movies]})
print("Hallmark", len(movies))

write("manifest.json", {
    "id": "tv.network.rows", "version": "1.2.0", "name": "TV Networks",
    "description": "Shows by network, new ones first. Data: TVmaze, Wikipedia.",
    "resources": ["catalog"], "types": ["series", "movie"], "idPrefixes": ["tt"],
    "catalogs": [{"type": "series", "id": norm(r), "name": r} for r in ROWS]
    + [{"type": "movie", "id": "hallmark", "name": "Hallmark"}],
})
for row in ROWS:
    listed = sorted((s for s in shows if row in s["rows"]), key=freshness, reverse=True)
    write(f"catalog/series/{norm(row)}.json", {"metas": [
        {"id": s["imdb"], "type": "series", "name": s["name"],
         "poster": rated.get(s["imdb"]) or s.get("poster") or f"https://images.metahub.space/poster/medium/{s['imdb']}/img"} for s in listed]})
    print(row, len(listed))

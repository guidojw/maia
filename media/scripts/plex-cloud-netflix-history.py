#!/usr/bin/env python3
"""Mark a Netflix viewing history as watched in the Plex cloud (plex.tv).

This is for titles that are not in a Plex library, so the Discover recommendations of
the account can use them. The cloud keeps no date, every title is watched "now".
Titles that are in a library of the Plex pod are skipped, as the server reports their
watched state itself. Three steps, only `apply` and `undo` change anything:

  plan   search the catalogue and write report.csv and marks.json
  apply  mark the matches of marks.json as watched, skipping what is watched already
  undo   mark everything that apply marked as unwatched again

The token of the plex.tv account is read from the PLEX_TOKEN environment variable, or
(for the owner of the server) from the Preferences.xml in the Plex pod. It is never printed.
"""

import argparse
import csv
import json
import os
import re
import subprocess
import sys
import time
import unicodedata
from collections import Counter, defaultdict
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

try:
    import ssl  # noqa: F401
except ImportError:
    sys.exit("This Python has no ssl module, run the script with another python3 (for example /usr/bin/python3).")

DISCOVER = "https://discover.provider.plex.tv"
METADATA = "https://metadata.provider.plex.tv"
PREFERENCES = "/config/Library/Application Support/Plex Media Server/Preferences.xml"
PLEX_SQLITE = "/usr/lib/plexmediaserver/Plex SQLite"
LIBRARY_DB = (
    "/config/Library/Application Support/Plex Media Server/Plug-in Support/"
    "Databases/com.plexapp.plugins.library.db"
)
SEASON_LABEL = re.compile(r"^(?:season|series|part|volume|book|chapter) (\d+)$", re.I)
SINGLE_SEASON_LABEL = re.compile(r"^(?:limited series|mini-series|miniseries)$", re.I)
EPISODE_NUMBER = re.compile(r"^episode (\d+)$", re.I)
DATA = Path(__file__).resolve().parent.parent / "netflix-history"


def norm(text):
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    text = text.lower().replace("&", " and ").replace("'", "")
    return " ".join(re.sub(r"[^a-z0-9]+", " ", text).split())


def kubectl_exec(args, *command):
    cmd = ["kubectl", "-n", args.namespace, "exec", args.pod]
    if args.container:
        cmd += ["-c", args.container]
    result = subprocess.run(cmd + ["--"] + list(command), check=True, capture_output=True, text=True)
    return result.stdout


def get_token(args):
    token = os.environ.get("PLEX_TOKEN")
    if not token:
        output = kubectl_exec(args, "grep", "-o", 'PlexOnlineToken="[^"]*"', PREFERENCES)
        token = output.strip().split('"')[1] if '"' in output else ""
    if not token:
        sys.exit("No token, set PLEX_TOKEN or run this as the owner of the server with kubectl access.")
    return token


class Cloud:
    def __init__(self, token, cache_path=None, delay=0.15):
        self.token = token
        self.delay = delay
        self.cache_path = cache_path
        self.cache = json.loads(cache_path.read_text()) if cache_path and cache_path.exists() else {}

    def request(self, base, path, params=None, cache=False):
        url = base + path + ("?" + urlencode(sorted((params or {}).items())) if params else "")
        if cache and url in self.cache:
            return self.cache[url]
        headers = {
            "X-Plex-Token": self.token,
            "Accept": "application/json",
            "X-Plex-Client-Identifier": "maia-netflix-import",
            "X-Plex-Product": "maia-netflix-import",
        }
        for attempt in range(4):
            time.sleep(self.delay)
            try:
                with urlopen(Request(url, headers=headers), timeout=30) as response:
                    body = response.read()
                data = json.loads(body) if body else {}
                break
            except HTTPError as error:
                if error.code == 404:
                    data = {}
                    break
                if error.code in (429, 500, 502, 503, 504) and attempt < 3:
                    time.sleep(2 ** (attempt + 1))
                    continue
                raise RuntimeError(f"HTTP {error.code} for {base}{path}") from None
            except URLError as error:
                if attempt == 3:
                    raise RuntimeError(f"{error.reason} for {base}{path}") from None
                time.sleep(2 ** (attempt + 1))
        if cache:
            self.cache[url] = data
        return data

    def save(self):
        if self.cache_path:
            self.cache_path.write_text(json.dumps(self.cache))

    def search(self, query, kind):
        data = self.request(
            DISCOVER,
            "/library/search",
            {"query": query, "limit": 15, "searchTypes": kind, "searchProviders": "discover", "includeMetadata": 1},
            cache=True,
        )
        for group in data.get("MediaContainer", {}).get("SearchResults", []):
            if group.get("id") == "external":
                return [r["Metadata"] for r in group.get("SearchResult", [])]
        return []

    def children(self, rating_key):
        data = self.request(METADATA, f"/library/metadata/{rating_key}/children", cache=True)
        return data.get("MediaContainer", {}).get("Metadata", [])

    def view_count(self, rating_key):
        data = self.request(METADATA, f"/library/metadata/{rating_key}/userState")
        return (data.get("MediaContainer", {}).get("UserState") or {}).get("viewCount") or 0

    def scrobble(self, rating_key, watched):
        action = "scrobble" if watched else "unscrobble"
        self.request(
            METADATA, f"/actions/{action}", {"key": rating_key, "identifier": "com.plexapp.plugins.library"}
        )


def local_keys(args):
    output = kubectl_exec(
        args,
        PLEX_SQLITE,
        "-readonly",
        "-json",
        LIBRARY_DB,
        "SELECT guid FROM metadata_items WHERE metadata_type IN (1, 4) AND deleted_at IS NULL",
    ).strip()
    return {row["guid"].rsplit("/", 1)[-1] for row in json.loads(output)} if output else set()


class Resolver:
    def __init__(self, cloud):
        self.cloud = cloud
        self.shows = {}

    def episodes(self, show):
        episodes = []
        for season in self.cloud.children(show["ratingKey"]):
            if season.get("type") != "season":
                continue
            for episode in self.cloud.children(season["ratingKey"]):
                episodes.append(
                    {
                        "key": episode["ratingKey"],
                        "title": episode.get("title", ""),
                        "episode": episode.get("index"),
                        "season": season.get("index"),
                        "season_title": season.get("title", ""),
                    }
                )
        return episodes

    def show(self, name):
        if name not in self.shows:
            found = [s for s in self.cloud.search(name, "tv") if norm(s["title"]) == norm(name)][:5]
            self.shows[name] = [(show, self.episodes(show)) for show in found]
        return self.shows[name]

    def movie(self, title):
        found = [m for m in self.cloud.search(title, "movies") if norm(m["title"]) == norm(title)]
        dated = [m for m in found if m.get("year")]
        return dated if len(dated) == 1 else found


def title_variants(title):
    """The titles a catalogue could use for a Netflix episode title, most exact first."""
    variants = [title]
    plain = re.sub(r"\s*\(No\. \d+\)", "", title)
    if plain != title:
        variants.append(plain)
    part = re.match(r"^(.*): Part (\d+)$", plain)
    if part:
        variants.append(f"{part.group(1)} ({part.group(2)})")
    last = plain.rsplit(": ", 1)[-1]
    if last != plain:
        variants.append(last)
    return variants


def find_episode(episodes, title):
    """Returns an episode, "ambiguous" or None, the first variant with a match decides."""
    for variant in title_variants(title):
        found = [e for e in episodes if norm(e["title"]) == norm(variant)]
        if len(found) == 1:
            return found[0]
        if len(found) > 1:
            return "ambiguous"
    return None


def season_options(episodes, rest):
    """Ways to read the text after the show name: (episodes in scope, episode title parts, has season)."""
    seasons = {}
    for episode in episodes:
        seasons.setdefault(episode["season"], episode["season_title"])
    options = []
    for count in range(1, min(3, len(rest) - 1) + 1):
        label = ": ".join(rest[:count])
        wanted = norm(label)
        numbered = SEASON_LABEL.match(label)
        chosen = [i for i, title in seasons.items() if norm(title) == wanted]
        chosen = chosen or [i for i, title in seasons.items() if norm(title).startswith(wanted + " ")]
        if len(chosen) == 1 or (chosen and norm(seasons[chosen[0]]) == wanted):
            options.append(([e for e in episodes if e["season"] in chosen], rest[count:], True))
        elif numbered:
            options.append(([e for e in episodes if e["season"] == int(numbered.group(1))], rest[count:], True))
        elif count == 1 and SINGLE_SEASON_LABEL.match(label):
            options.append(([e for e in episodes if e["season"] == 1], rest[count:], True))
    options.append((episodes, rest, False))
    return options


def match_rest(episodes, rest):
    """Returns (status, episode, detail, quality), a match by title is better than one by number."""
    ambiguous = False
    for scope, parts, has_season in season_options(episodes, rest):
        title = ": ".join(parts)
        number = EPISODE_NUMBER.match(title)
        if number:
            by_title = find_episode(scope, title)
            if isinstance(by_title, dict):
                return "matched", by_title, "", 2
            found = [e for e in scope if e["episode"] == int(number.group(1))]
            if len(found) == 1:
                return "matched", found[0], "", 1
            continue
        for candidates in (scope, episodes if has_season else None):
            if candidates is None:
                continue
            result = find_episode(candidates, title)
            if isinstance(result, dict):
                return "matched", result, "", 2
            ambiguous = ambiguous or result == "ambiguous"
    if ambiguous:
        return "ambiguous", None, "several episodes match", 0
    return "unmatched", None, "episode not in catalogue", 0


def watched_year(date):
    year = int(date.split("/")[-1])
    return year + (2000 if year < 70 else 1900)


def candidates_for(title, date, resolver):
    """Movie result and every (depth, show name, candidate number, show, episode) that fits a Netflix title."""
    parts = title.split(": ")
    if not (len(parts) > 2 and any(SEASON_LABEL.match(p) or SINGLE_SEASON_LABEL.match(p) for p in parts[1:-1])):
        movies = resolver.movie(title)
        if len(movies) > 1:
            # a film cannot have been watched before it was released
            released = [m for m in movies if m.get("year") and m["year"] <= watched_year(date)]
            movies = released if len(released) == 1 else movies
        if len(movies) == 1:
            return ("matched", movies[0], "", "movie"), [], None
        if len(movies) > 1:
            years = ", ".join(str(m.get("year")) for m in movies)
            return ("ambiguous", None, f"{len(movies)} movies with this title ({years})", ""), [], None

    hits = []
    failure = ("unmatched", "not found in the catalogue")
    for end in range(min(len(parts) - 1, 3), 0, -1):
        name = ": ".join(parts[:end])
        if not name.strip():
            continue
        for number, (show, episodes) in enumerate(resolver.show(name)):
            result, episode, reason, quality = match_rest(episodes, parts[end:])
            if result == "matched":
                hits.append((end, name, number, show, episode, quality))
            elif failure[0] != "ambiguous":
                failure = (result, reason)
    return None, hits, failure


def choose(hits, scores):
    """The longest show name wins, then the candidate show that fits the most Netflix rows."""
    if not hits:
        return None
    longest = max(h[0] for h in hits)
    best = max((h for h in hits if h[0] == longest), key=lambda h: scores[(h[1], h[2])])
    end, name, number, show, episode, quality = best
    return {"ratingKey": episode["key"], "title": episode["title"], "year": show.get("year"), "show": show["title"]}


def command_plan(args):
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    cloud = Cloud(get_token(args), out / "cache.json", args.delay)
    resolver = Resolver(cloud)
    in_library = set() if args.no_skip_library else local_keys(args)

    with open(args.csv, encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle))

    found = []
    scores = Counter()
    for number, row in enumerate(rows, 1):
        movie, hits, failure = candidates_for(row["Title"], row["Date"], resolver)
        for hit in hits:
            scores[(hit[1], hit[2])] += hit[5]
        found.append((movie, hits, failure))
        if number % 200 == 0:
            cloud.save()
            print(f"{number}/{len(rows)} rows", file=sys.stderr)
    cloud.save()

    results = []
    marks = {}
    for row, (movie, hits, failure) in zip(rows, found):
        title, date = row["Title"], row["Date"]
        if movie:
            status, item, detail, kind = movie
        else:
            item = choose(hits, scores)
            status, detail, kind = ("matched", "", "episode") if item else (failure[0], failure[1], "")
        if status == "matched" and item["ratingKey"] in in_library:
            status, detail = "in library", "in a library of the server"
        if status == "matched":
            marks.setdefault(
                item["ratingKey"],
                {
                    "ratingKey": item["ratingKey"],
                    "type": kind,
                    "title": item["title"],
                    "year": item.get("year"),
                    "show": item.get("show"),
                },
            )
        results.append(
            [status, title, date, kind, item["title"] if item else "", item.get("year", "") if item else "",
             item["ratingKey"] if item else "", detail]
        )

    with open(out / "report.csv", "w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["status", "netflix_title", "netflix_date", "kind", "plex_title", "plex_year", "rating_key", "detail"])
        writer.writerows(results)
    (out / "marks.json").write_text(json.dumps(list(marks.values()), indent=1))
    with open(out / "not-applied.csv", "w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["reason", "netflix_title", "netflix_date"])
        skipped = sorted((r for r in results if r[0] != "matched"), key=lambda r: (r[0], r[7], r[1]))
        writer.writerows([f"{r[0]}: {r[7]}", r[1], r[2]] for r in skipped)
    counts = Counter(r[0] for r in results)
    print(f"rows: {len(rows)}, " + ", ".join(f"{k}: {v}" for k, v in sorted(counts.items())))
    print(f"titles to mark: {len(marks)} ({Counter(m['type'] for m in marks.values())})")
    print(f"report: {out / 'report.csv'}\nnot applied: {out / 'not-applied.csv'}\nmarks: {out / 'marks.json'}")


def load_log(path):
    return json.loads(path.read_text()) if path.exists() else {}


def command_apply(args):
    out = Path(args.out)
    marks = json.loads((out / "marks.json").read_text())
    log_path = out / "applied.json"
    log = load_log(log_path)
    todo = [m for m in marks if m["ratingKey"] not in log][: args.limit or None]
    print(f"{len(todo)} titles to check and mark ({len(log)} done before)")
    if not args.yes:
        sys.exit("Nothing marked. Add --yes to mark them, --limit N to try a few first.")
    cloud = Cloud(get_token(args), delay=args.delay)
    for number, mark in enumerate(todo, 1):
        if cloud.view_count(mark["ratingKey"]) > 0:
            log[mark["ratingKey"]] = {"marked": False, "title": mark["title"]}
        else:
            cloud.scrobble(mark["ratingKey"], True)
            log[mark["ratingKey"]] = {"marked": True, "title": mark["title"]}
        log_path.write_text(json.dumps(log, indent=1))
        if number % 100 == 0:
            print(f"{number}/{len(todo)}", file=sys.stderr)
    print(f"marked {sum(1 for v in log.values() if v['marked'])}, "
          f"already watched {sum(1 for v in log.values() if not v['marked'])}")


def command_undo(args):
    out = Path(args.out)
    log = load_log(out / "applied.json")
    todo = [key for key, value in log.items() if value["marked"]]
    print(f"{len(todo)} titles marked by apply")
    if not args.yes:
        sys.exit("Nothing changed. Add --yes to mark them unwatched again.")
    cloud = Cloud(get_token(args), delay=args.delay)
    for key in todo:
        cloud.scrobble(key, False)
        log[key]["marked"] = False
        (out / "applied.json").write_text(json.dumps(log, indent=1))
    print(f"marked {len(todo)} titles unwatched")


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--namespace", default="media")
    parser.add_argument("--pod", default="plex-0")
    parser.add_argument("--container", help="container of the Plex pod, default is the first one")
    parser.add_argument("--delay", type=float, default=0.15, help="seconds between requests")
    commands = parser.add_subparsers(dest="command", required=True)

    plan = commands.add_parser("plan", help="search the catalogue, write the report, change nothing")
    plan.add_argument("--csv", default=DATA / "NetflixViewingHistory.csv", help="NetflixViewingHistory.csv")
    plan.add_argument("--out", default=DATA / "cloud-import", help="output directory")
    plan.add_argument("--no-skip-library", action="store_true", help="do not read the local library to skip its titles")
    for name, help_text in (("apply", "mark the planned titles watched"), ("undo", "undo what apply marked")):
        sub = commands.add_parser(name, help=help_text)
        sub.add_argument("--out", default=DATA / "cloud-import", help="directory of the plan")
        sub.add_argument("--yes", action="store_true", help="really change the account")
        if name == "apply":
            sub.add_argument("--limit", type=int, help="mark at most this many titles")

    args = parser.parse_args()
    try:
        {"plan": command_plan, "apply": command_apply, "undo": command_undo}[args.command](args)
    except (subprocess.CalledProcessError, RuntimeError) as error:
        sys.exit(f"failed: {getattr(error, 'stderr', None) or error}")


if __name__ == "__main__":
    main()

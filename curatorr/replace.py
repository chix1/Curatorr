"""Gets another copy of a bad file.

Broken: Radarr/Sonarr blocks the release, removes the file and searches, by its own rules.
Only poor: Radarr/Sonarr fetches another release first, and the old file stays until that one is downloaded."""
import re
import time

from . import clients, db, settings

ABOUT_CURRENT = re.compile(r"existing file|upgrade|cutoff|already imported|same release name|same torrent hash|proper|repack", re.I)
DAY = 86400


def usable(releases, current_name):
    """Releases that would do if the bad file weren't there. Every other reason to say no still counts, freeleech too."""
    out = []
    for r in releases:
        if current_name and plain(r["title"]) == plain(current_name):
            continue
        if all(ABOUT_CURRENT.search(x if isinstance(x, str) else x.get("reason", "")) for x in r.get("rejections", [])):
            out.append(r)
    return out


def plain(x):
    return re.sub(r"\W+", "", re.sub(r"\.(mkv|mp4|avi|m4v)$", "", x or "", flags=re.I)).lower()


def remove(arr, kind, arr_id, episode_ids, arr_file_id):
    """Delete a file through Radarr/Sonarr. They may be set to stop monitoring what is deleted, and then nothing new would
    be fetched, now or later. What was monitored stays monitored."""
    if kind == "movie":
        watched = arr.movie(arr_id).get("monitored")
        arr.call("DELETE", f"/api/v3/moviefile/{arr_file_id}")
        if watched and not arr.movie(arr_id).get("monitored"):
            arr.call("PUT", "/api/v3/movie/editor", json={"movieIds": [arr_id], "monitored": True})
        return
    eps = lambda: {e["id"] for e in arr.get("/api/v3/episode", seriesId=arr_id) if e["id"] in episode_ids and e.get("monitored")}  # noqa: E731
    watched = eps()
    arr.call("DELETE", f"/api/v3/episodefile/{arr_file_id}")
    if lost := sorted(watched - eps()):
        arr.call("PUT", "/api/v3/episode/monitor", json={"episodeIds": lost, "monitored": True})


def start(file_id, why, automatic=False, step=lambda *a: None):
    f = db.one("SELECT * FROM file WHERE id=?", (file_id,))
    t = db.one("SELECT * FROM title WHERE id=?", (f["title_id"],))
    arr = clients.arr_for(t["kind"])
    movie = t["kind"] == "movie"
    from .work import Ask, Later
    log = db.get("replacements", [])
    if automatic:
        why = f"broken: {why}"
    broken = why.startswith("broken")
    key = "broken" if broken else ""
    if automatic:
        if sum(r["ts"] > time.time() - DAY and r["automatic"] for r in log) >= settings.get("replacements_per_day"):
            raise Later(f"{why}. Enough replacements for today", 24)
        if any(r["title_id"] == t["id"] and r["episodes"] == f["episodes"] and r["season"] == f["season"] and r["ts"] > time.time() - 30 * DAY for r in log):
            raise Ask(f"{why}. It was replaced less than a month ago", ["replace", "fine"], key=key)
    if not f["monitored"] or not t["monitored"]:
        raise Ask(f"{why}. It isn't monitored in {arr.name.capitalize()}, so nothing would be fetched", ["fine"], key=key)
    eps = db.js(f["episode_ids"], [])
    scene = db.js(f["arr"], {}).get("scene")
    step("looking for another release")
    q = {"movieId": t["arr_id"]} if movie else {"episodeId": eps[0]}
    found = usable(arr.call("GET", "/api/v3/release", params=q, timeout=300), scene)
    if not broken:
        found = [r for r in found if not r.get("fullSeason")]           # nobody asked for the other episodes
    if not found:
        raise Ask(f"{why}. There is no other release that {arr.name.capitalize()}'s rules allow right now", ["replace", "fine"], key=key)
    db.log(arr.name, f"{len(found)} other releases are allowed", file=f)
    if not broken:
        # It plays, so it stays until the other one is downloaded. loop.watch_downloads makes room for it then.
        best = min(found, key=lambda r: r.get("releaseWeight") or 0)
        arr.call("POST", "/api/v3/release", json={"guid": best["guid"], "indexerId": best["indexerId"]}, timeout=120)
        db.put("swaps_due", [d for d in db.get("swaps_due", []) if d["file_id"] != file_id] +
               [{"file_id": file_id, "arr_file_id": f["arr_file_id"], "release": best["title"], "ts": time.time()}])
        db.log(arr.name, f"Fetches {best['title']}. The old file stays until it is here", "success", file=f)
        return
    history = arr.get("/api/v3/history/movie", movieId=t["arr_id"]) if movie else \
        arr.get("/api/v3/history", episodeId=eps[0], pageSize=100, sortKey="date", sortDirection="descending")["records"]
    imported = next((h for h in history if h["eventType"] == "downloadFolderImported"), None)
    grabbed = next((h for h in history if h["eventType"] == "grabbed" and imported and h.get("downloadId")
                    and h["downloadId"] == imported.get("downloadId")), None)
    remove(arr, t["kind"], t["arr_id"], eps, f["arr_file_id"])
    log.append({"ts": time.time(), "title_id": t["id"], "season": f["season"], "episodes": f["episodes"], "why": why, "release": scene,
                "automatic": automatic, "name": t["name"]})
    db.put("replacements", log[-200:])
    if grabbed:
        arr.call("POST", f"/api/v3/history/failed/{grabbed['id']}")
        db.log(arr.name, f"Blocked {grabbed.get('sourceTitle') or scene}", file=f)
        time.sleep(4)
    # marking it failed starts a search by itself, when that is switched on
    names = ("MoviesSearch",) if movie else ("EpisodeSearch", "SeasonSearch")
    running = any(c["name"] in names and c["status"] in ("queued", "started") for c in arr.get("/api/v3/command"))
    if not running:
        body = {"name": "MoviesSearch", "movieIds": [t["arr_id"]]} if movie else {"name": "EpisodeSearch", "episodeIds": eps}
        arr.call("POST", "/api/v3/command", json=body)
    db.log(arr.name, f"Removed the bad file and searches for a new one: {why}", "success", file=f)

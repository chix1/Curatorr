"""Gets another copy of a bad file: Radarr/Sonarr blocks the release and searches, by its own rules."""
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


def start(file_id, why, automatic=False, step=lambda *a: None):
    f = db.one("SELECT * FROM file WHERE id=?", (file_id,))
    t = db.one("SELECT * FROM title WHERE id=?", (f["title_id"],))
    arr = clients.arr_for(t["kind"])
    movie = t["kind"] == "movie"
    from .work import Ask, Later
    log = db.get("replacements", [])
    if automatic:
        why = f"broken: {why}"
    if automatic:
        if sum(r["ts"] > time.time() - DAY and r["automatic"] for r in log) >= settings.get("replacements_per_day"):
            raise Later(f"{why}. Enough replacements for today", 24)
        if any(r["title_id"] == t["id"] and r["episodes"] == f["episodes"] and r["season"] == f["season"] and r["ts"] > time.time() - 30 * DAY for r in log):
            raise Ask(f"{why}. It was replaced less than a month ago", ["replace", "fine"])
    if not f["monitored"] or not t["monitored"]:
        raise Ask(f"{why}. It isn't monitored in {arr.name.capitalize()}, so nothing would be fetched", ["fine"])
    eps = db.js(f["episode_ids"], [])
    scene = db.js(f["arr"], {}).get("scene")
    step("looking for another release")
    q = {"movieId": t["arr_id"]} if movie else {"episodeId": eps[0]}
    found = usable(arr.call("GET", "/api/v3/release", params=q, timeout=300), scene)
    if not found:
        raise Ask(f"{why}. There is no other release that {arr.name.capitalize()}'s rules allow right now", ["replace", "fine"])
    db.log(arr.name, f"{len(found)} other releases are allowed", file=f)
    history = arr.get("/api/v3/history/movie", movieId=t["arr_id"]) if movie else \
        arr.get("/api/v3/history", episodeId=eps[0], pageSize=100, sortKey="date", sortDirection="descending")["records"]
    imported = next((h for h in history if h["eventType"] == "downloadFolderImported"), None)
    grabbed = next((h for h in history if h["eventType"] == "grabbed" and imported and h.get("downloadId")
                    and h["downloadId"] == imported.get("downloadId")), None)
    arr.call("DELETE", f"/api/v3/{'moviefile' if movie else 'episodefile'}/{f['arr_file_id']}")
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

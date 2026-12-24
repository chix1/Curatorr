"""Finds out what there is, through the APIs only. Nothing in here wakes a disk, except after_change."""
import os
import re
import time
from pathlib import Path

from . import clients, db, paths, rules, settings, sidecars
from .langs import norm, same

DAY = 86400


# ---- Radarr and Sonarr ---------------------------------------------------------------------------------------------

def _poster(images):
    u = next((i.get("remoteUrl") or "" for i in images or [] if i.get("coverType") == "poster"), "")
    return u.replace("/original/", "/w342/") if "tmdb" in u else re.sub(r"(?<!_t)\.jpg$", "_t.jpg", u) if "thetvdb" in u else u


def _title(kind, d) -> dict:
    imdb = d.get("imdbId") or None
    row = {"kind": kind, "arr_id": d["id"], "name": d["title"], "year": d.get("year"), "tmdb": str(d.get("tmdbId") or "") or None,
           "imdb": imdb, "tvdb": str(d.get("tvdbId") or "") or None, "original_language": (d.get("originalLanguage") or {}).get("name"),
           "runtime": d.get("runtime"), "monitored": int(d.get("monitored", True)), "folder": d.get("path"), "poster": _poster(d.get("images"))}
    old = db.one("SELECT * FROM title WHERE kind=? AND arr_id=?", (kind, d["id"]))
    if old:
        change = {k: v for k, v in row.items() if old[k] != v}
        if change:
            db.update("title", old["id"], **change)
        return {**old, **row}
    db.run(f"INSERT INTO title({','.join(row)}) VALUES({','.join('?' * len(row))})", tuple(row.values()))
    return db.one("SELECT * FROM title WHERE kind=? AND arr_id=?", (kind, d["id"]))


def guess(title, d) -> tuple[dict, dict]:
    """How far a file is, by what Radarr/Sonarr knows about it. Good enough for an overview, and no disk is touched."""
    mi = d.get("mediaInfo") or {}
    split = lambda x: {norm(p) for p in re.split(r"[/,|]", x or "") if p.strip()}  # noqa: E731
    look = {"container": Path(d["path"]).suffix.lstrip(".").lower(), "codec": mi.get("videoCodec"), "hdr": mi.get("videoDynamicRangeType") or ("SDR" if mi else None),
            "audio": mi.get("audioCodec")}
    if "x" in (mi.get("resolution") or ""):
        look["width"], look["height"] = (int(x) for x in mi["resolution"].split("x")[:2])
    goal = {"guess": True, "mkv": look["container"] == "mkv"}
    if mi:
        goal["audio"] = len([x for x in split(mi.get("audioLanguages")) if not same(x, title["original_language"])]) == 0
        goal["clean"] = not (mi.get("subtitles") or "").strip()
    return goal, look


def left_out(path) -> bool:
    """In a folder to leave alone, or in a Plex library that isn't chosen."""
    p = path.replace("\\", "/").lower()
    return any(p.startswith(x.replace("\\", "/").rstrip("/").lower() + "/") for x in settings.get("exclude")) or \
        any(f"/{x}/" in p for x in db.get("plex_left_out", []))


def _file(title, d, fresh=False, **extra):
    """One file as Radarr/Sonarr describes it. Queued only when it is new or isn't the file Curatorr left behind."""
    arr = {"quality": ((d.get("quality") or {}).get("quality") or {}).get("name"), "group": d.get("releaseGroup"),
           "scene": d.get("sceneName") or os.path.basename(d.get("originalFilePath") or "") or None,
           "languages": [x["name"] for x in d.get("languages") or [] if x.get("name") not in ("Unknown", None)],
           "score": d.get("customFormatScore"), "edition": d.get("edition") or None}
    s = settings.all_()
    row = {"path": d["path"], "added": d.get("dateAdded"), "arr": arr, **extra}
    old = db.one("SELECT * FROM file WHERE title_id=? AND arr_file_id=?", (title["id"], d["id"]))
    prio = 5 if fresh and s["fresh_right_away"] else 0
    wait = time.time() + s["settle_minutes"] * 60 if fresh else 0
    goal, look = guess(title, d)
    if old and old["ignored"] != 1:         # 1 was set by hand, 2 follows from the folder
        row["ignored"] = 2 if left_out(d["path"]) else 0
    elif not old:
        row["ignored"] = 2 if left_out(d["path"]) else 0
    if not old or not old["facts"]:
        row.update(goal={**goal, **({"subs": g["subs"]} if old and "subs" in (g := db.js(old["goal"], {})) else {})}, look=look)
    if old:
        if old["seen_size"] and d.get("size") and d["size"] != old["seen_size"] and d["size"] != old["size"]:
            # Somebody else changed it, or Radarr's number is older than Curatorr's work. One look settles it.
            if old["state"] == "done":
                row.update(state="queued", reason="changed by another program")
            row["size"] = d["size"]
        db.update("file", old["id"], **row)
        return old["id"]
    fid = db.run("INSERT INTO file(title_id,arr_file_id,state,next_at,priority,size) VALUES(?,?,'queued',?,?,?)",
                 (title["id"], d["id"], wait, prio, d.get("size")))
    db.update("file", fid, **row)
    if arr["scene"] and any(r["title_id"] == title["id"] and r["release"] == arr["scene"] for r in db.get("replacements", [])):
        db.update("file", fid, state="needs", reason="the same bad release came back", actions=["replace", "fine"])
    return fid


def _forget(title, keep_ids):
    for f in db.q("SELECT id, arr_file_id FROM file WHERE title_id=?", (title["id"],)):
        if f["arr_file_id"] not in keep_ids:
            db.run("DELETE FROM file WHERE id=?", (f["id"],))
            db.run("DELETE FROM edit WHERE file_id=?", (f["id"],))


def take_movie(d, fresh=False):
    t = _title("movie", d)
    mf = d.get("movieFile")
    _forget(t, {mf["id"]} if mf else set())
    if mf:
        _file(t, mf, fresh, runtime=d.get("runtime"), monitored=int(d.get("monitored", True)))


def take_series(d, sonarr, fresh=False):
    t = _title("show", d)
    st = d.get("statistics") or {}
    stamp = f"{st.get('episodeFileCount')}:{st.get('sizeOnDisk')}:{d.get('path')}"
    if t.get("stamp") == stamp and not fresh and not db.one(        # new episodes are often called TBA at first
            "SELECT 1 FROM file WHERE title_id=? AND (ep_title IS NULL OR upper(ep_title) IN ('TBA','TBD')) LIMIT 1", (t["id"],)):
        return False
    files = sonarr.files(d["id"])
    by_file: dict[int, list] = {}
    for e in sonarr.episodes(d["id"]):
        if e.get("episodeFileId"):
            by_file.setdefault(e["episodeFileId"], []).append(e)
    _forget(t, {f["id"] for f in files})
    for f in files:
        eps = sorted(by_file.get(f["id"], []), key=lambda e: e["episodeNumber"])
        _file(t, f, fresh, season=f.get("seasonNumber"), episodes=[e["episodeNumber"] for e in eps], episode_ids=[e["id"] for e in eps],
              ep_title=" + ".join(e.get("title") or "" for e in eps[:3]) or None,
              runtime=sum(e.get("runtime") or 0 for e in eps) or (d.get("runtime") or 0) * max(1, len(eps)),
              monitored=int(any(e.get("monitored") for e in eps)))
    db.update("title", t["id"], stamp=stamp)
    return True


def sync(step=lambda *a: None):
    """Everything Radarr and Sonarr know. Series that didn't change cost nothing."""
    ra, so = clients.client("radarr"), clients.client("sonarr")
    if ra:
        step("asking Radarr")
        movies = ra.movies()
        ids = {m["id"] for m in movies}
        old = db.one("SELECT count(*) n FROM title WHERE kind='movie'")["n"]
        if old > 20 and len(movies) < old * 0.5:       # a half-empty answer is a fault, not a clean-out
            raise clients.Problem(f"Radarr suddenly has {len(movies)} films instead of {old}, so nothing was changed")
        for m in movies:
            take_movie(m)
        for t in db.q("SELECT id, arr_id FROM title WHERE kind='movie'"):
            if t["arr_id"] not in ids:
                db.run("DELETE FROM title WHERE id=?", (t["id"],))
        ensure_paths("movie")
    if so:
        step("asking Sonarr")
        series = so.series()
        ids = {x["id"] for x in series}
        old = db.one("SELECT count(*) n FROM title WHERE kind='show'")["n"]
        if old > 10 and len(series) < old * 0.5:
            raise clients.Problem(f"Sonarr suddenly has {len(series)} series instead of {old}, so nothing was changed")
        for n, d in enumerate(series, 1):
            if take_series(d, so):
                step(f"asking Sonarr: {d['title']}", int(100 * n / len(series)))
        for t in db.q("SELECT id, arr_id FROM title WHERE kind='show'"):
            if t["arr_id"] not in ids:
                db.run("DELETE FROM title WHERE id=?", (t["id"],))
        ensure_paths("show")
    step("asking Bazarr")
    guess_subtitles()
    db.put("synced", time.time())
    db.notify("library")


def guess_subtitles():
    """For files nobody has looked at yet: which languages Bazarr says there are files for."""
    bz = clients.client("bazarr")
    rows = db.q("SELECT f.id, f.goal, f.episode_ids, t.kind, t.arr_id, t.original_language FROM file f JOIN title t ON t.id=f.title_id WHERE f.facts IS NULL")
    if not bz or not rows:
        return
    s = settings.all_()
    try:
        films = bz.everything() if any(r["kind"] == "movie" for r in rows) else {}
        shows: dict = {}
        for r in rows:
            goal = db.js(r["goal"], {})
            if r["kind"] == "movie":
                have = films.get(r["arr_id"])
            else:
                if r["arr_id"] not in shows:
                    shows[r["arr_id"]] = bz.episodes(r["arr_id"]) if "subs" not in goal else {}
                have = shows[r["arr_id"]].get((db.js(r["episode_ids"], []) or [None])[0])
            if have is None:
                continue
            need, _ = rules.languages_needed(r, s)
            goal["subs"] = {x: any(same(x, h) for h in have) for x in need}
            db.update("file", r["id"], goal=goal)
    except clients.Problem as e:
        db.log("bazarr", str(e), "warning")


def sync_one(kind, arr_id, fresh=False):
    c = clients.arr_for(kind)
    if not c:
        return
    if kind == "movie":
        take_movie(c.movie(arr_id), fresh)
    else:
        take_series(c.get(f"/api/v3/series/{arr_id}"), c, fresh)
    db.notify("library")


def ensure_paths(kind):
    if db.get("mappings", {}).get(kind) is not None:
        return
    rows = db.q("SELECT f.path, f.size FROM file f JOIN title t ON t.id=f.title_id WHERE t.kind=? ORDER BY f.id DESC LIMIT 8", (kind,))
    if rows and not paths.detect(kind, [(r["path"], r["size"] or 0) for r in rows]):
        db.log("curatorr", f"Can't find the {'films' if kind == 'movie' else 'series'} here. Radarr/Sonarr says for example {rows[0]['path']}. "
               "Give this container the same media folder.", "error")


# ---- after Curatorr changed a file ---------------------------------------------------------------------------------

def _body(kind, id_):
    return {"movieId": id_} if kind == "movie" else {"seriesId": id_}


def _arr_files(arr, kind, id_):
    return arr.get("/api/v3/moviefile", movieId=id_) if kind == "movie" else arr.get("/api/v3/episodefile", seriesId=id_)


def after_change(v, arr, beside: dict):
    """Radarr/Sonarr reads the file again. When the file got a new extension it is a new file to them: they forget what
    release it was, delete the subtitle files next to it and may stop monitoring. All three are put right again."""
    kind, id_, bulk = v.kind, v.title["arr_id"], "moviefile" if v.kind == "movie" else "episodefile"
    old = next((x for x in _arr_files(arr, kind, id_) if x["id"] == v.file["arr_file_id"]), None)
    owner = arr.get(f"/api/v3/{'movie' if kind == 'movie' else 'series'}/{id_}")
    monitored = {e["id"]: e["monitored"] for e in arr.get("/api/v3/episode", seriesId=id_)} if kind != "movie" else {}
    ok = arr.command("RescanMovie" if kind == "movie" else "RescanSeries", **_body(kind, id_))
    if not ok:
        v.log(arr.name, "Didn't finish reading the folder again", "warning")
    name = os.path.basename(v.path)
    now = next((x for x in _arr_files(arr, kind, id_) if x["path"].replace("\\", "/").rsplit("/", 1)[-1] == name), None)
    if not now:
        v.log(arr.name, f"{arr.name.capitalize()} doesn't see {name}", "error")
    elif now["id"] != v.file["arr_file_id"]:
        if old:
            keep = {k: old.get(k) for k in ("quality", "languages", "releaseGroup", "sceneName", "edition", "indexerFlags") if old.get(k) is not None}
            arr.call("PUT", f"/api/v3/{bulk}/bulk", json=[{**now, **keep}])
        if kind == "movie" and owner.get("monitored") and not arr.movie(id_).get("monitored"):
            arr.call("PUT", "/api/v3/movie/editor", json={"movieIds": [id_], "monitored": True})
        elif kind != "movie":
            lost = [e["id"] for e in arr.get("/api/v3/episode", seriesId=id_) if monitored.get(e["id"]) and not e["monitored"]]
            if lost:
                arr.call("PUT", "/api/v3/episode/monitor", json={"episodeIds": lost, "monitored": True})
        db.update("file", v.file["id"], arr_file_id=now["id"], path=now["path"])
        v.file.update(arr_file_id=now["id"], path=now["path"])
        v.log(arr.name, f"{arr.name.capitalize()} has the new file, and still knows which release it is", "success")
    else:
        v.log(arr.name, f"{arr.name.capitalize()} read the file again")
    time.sleep(1)       # the arr clears subtitle files a moment after the command is done
    for p, data in beside.items():
        if not os.path.exists(p):
            sidecars.write(p, data, v.path)
            v.log("curatorr", f"Put {os.path.basename(p)} back after {arr.name.capitalize()} removed it")


def rename(arr, kind, id_, files: list[dict]):
    """The file name may carry sound or languages that aren't in the file any more. The arr's own rename, its own format.
    files: rows of this film or series that changed. Their paths are brought up to date, here and in the database."""
    if not arr.get("/api/v3/config/naming").get("renameMovies" if kind == "movie" else "renameEpisodes"):
        return          # with renaming off, the arr would offer the release's name as the new one
    ident = "movieFileId" if kind == "movie" else "episodeFileId"
    offered = {x.get(ident) for x in arr.get("/api/v3/rename", **_body(kind, id_))}
    todo = [f for f in files if f["arr_file_id"] in offered]
    if not todo:
        return
    before = {f["id"]: (video, [x["path"] for x in sidecars.find(video)]) for f in todo if os.path.exists(video := paths.local(f["path"], kind))}
    arr.command("RenameFiles", **_body(kind, id_), files=[f["arr_file_id"] for f in todo])
    now = {x["id"]: x["path"] for x in _arr_files(arr, kind, id_)}
    for f in todo:
        path = now.get(f["arr_file_id"])
        if not path or path == f["path"] or f["id"] not in before:
            continue
        new, (video, beside) = paths.local(path, kind), before[f["id"]]
        if not os.path.exists(new):
            db.log(arr.name, "Renamed the file, but Curatorr can't find it under the new name", "error", file=f)
            continue
        for p in beside:            # subtitle files the arr didn't know about don't follow on their own
            to = str(Path(new).parent / (Path(new).stem + os.path.basename(p)[len(Path(video).stem):]))
            if os.path.exists(p) and not os.path.exists(to):
                os.replace(p, to)
        f["path"] = path
        db.update("file", f["id"], path=path)
        db.log(arr.name, f"Renamed to {os.path.basename(new)}", "success", file=f)


def close_series(title, file_ids):
    """The end of a round of episodes: Sonarr reads the series again and renames, once for all of them."""
    arr = clients.client("sonarr")
    files = [f for i in file_ids if (f := db.one("SELECT * FROM file WHERE id=?", (i,)))]
    if not arr or not files:
        return files
    arr.command("RescanSeries", wait=600, seriesId=title["arr_id"])
    db.log("sonarr", f"Sonarr read the series again after {len(files)} episode{'s' if len(files) > 1 else ''}", title=title)
    if settings.get("rename_after"):
        rename(arr, "show", title["arr_id"], files)
    return files


# ---- Plex ----------------------------------------------------------------------------------------------------------

def _ids(item):
    out = {}
    for g in item.get("Guid") or []:
        k, _, val = g["id"].partition("://")
        out[k] = val
    return out


def _tail(path):
    return "/".join(path.replace("\\", "/").rsplit("/", 2)[-2:]).lower()


def _plex_libraries(plex):
    chosen = settings.get("plex_libraries")
    return [x for x in plex.sections() if not chosen or x["key"] in chosen]


def plex_choice():
    """Folders of the Plex libraries that aren't chosen. Their files are left alone altogether."""
    plex, chosen = clients.client("plex"), settings.get("plex_libraries")
    out = []
    if plex and chosen:
        keep = [loc["path"] for x in plex.sections() if x["key"] in chosen for loc in x.get("Location", [])]
        for x in plex.sections():
            if x["key"] not in chosen:
                out += [_folder(loc["path"]) for loc in x.get("Location", []) if loc["path"] not in keep]
    if out != db.get("plex_left_out", []):
        db.put("plex_left_out", out)
        for f in db.q("SELECT id, path, ignored FROM file WHERE ignored!=1"):
            want = 2 if left_out(f["path"]) else 0
            if want != f["ignored"]:
                db.run("UPDATE file SET ignored=? WHERE id=?", (want, f["id"]))
        db.notify("library")


def _folder(path):
    """Plex may see the library under another root, so the last two folders have to do."""
    return "/".join(path.replace("\\", "/").strip("/").lower().split("/")[-2:])


def match_plex(step=lambda *a: None):
    """Compares every film and series in Plex with Radarr/Sonarr by the file itself, not by name."""
    plex = clients.client("plex")
    if not plex:
        return
    plex_choice()
    auto = settings.get("mode") == "auto" and settings.get("plex_match")
    films = {_tail(r["path"]): r["id"] for r in db.q("SELECT t.id, f.path FROM file f JOIN title t ON t.id=f.title_id WHERE t.kind='movie'")}
    shows = {t["folder"].replace("\\", "/").rstrip("/").rsplit("/", 1)[-1].lower(): t["id"] for t in db.q("SELECT id, folder FROM title WHERE kind='show'") if t["folder"]}
    only_plex, fixed, seen = [], 0, set()
    for sec in _plex_libraries(plex):
        step(f"comparing {sec['title']} in Plex")
        for it in plex.items(sec["key"]):
            movie = sec["type"] == "movie"
            files = [p["file"] for m in it.get("Media", []) for p in m.get("Part", []) if p.get("file")]
            if movie:
                hits = {films[_tail(f)] for f in files if _tail(f) in films}
                foreign = [f for f in files if _tail(f) not in films]
            else:
                loc = [x["path"] for x in it.get("Location", [])]
                if not loc:         # the list doesn't carry folders, one more question per series
                    full = db.get(f"plex_loc:{it['ratingKey']}")
                    if not full:
                        full = [x["path"] for x in (plex.item(it["ratingKey"]) or {}).get("Location", [])]
                        db.put(f"plex_loc:{it['ratingKey']}", full)
                    loc = full
                names = [x.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1].lower() for x in loc]
                hits, foreign = {shows[n] for n in names if n in shows}, [n for n in names if n not in shows]
            if not hits:
                only_plex.append({"title": it.get("title"), "year": it.get("year"), "edition": it.get("editionTitle")})
                continue
            if len(hits) > 1:
                for h in hits:
                    seen.add(h)
                    save_match(h, it, "ask", "Plex shows two different titles as one")
                continue
            tid = hits.pop()
            seen.add(tid)
            t = db.one("SELECT * FROM title WHERE id=?", (tid,))
            ids, key = _ids(it), "tmdb" if movie else "tvdb"
            f = db.one("SELECT * FROM file WHERE title_id=?", (tid,)) if movie else None
            minutes = (it.get("duration") or 0) / 60000 or None
            arr = {"id": t[key], "name": t["name"], "year": t["year"], "runtime": t["runtime"] if movie else None}
            px = {"id": ids.get(key), "name": it.get("title"), "year": it.get("year"), "runtime": None,
                  "edition": it.get("editionTitle"), "foreign_files": foreign if movie else None}
            state, why = rules.match(arr, px, minutes if f else None)
            if state == "fix":
                before = db.js(t["match"], {})
                if before.get("state") == "ask" and before.get("plex_id") == px["id"] and before.get("tried"):
                    state, why = "ask", before["why"]
                elif auto:
                    if fix_match(plex, t, it, step):
                        fixed += 1
                        continue
                    db.update("title", tid, plex_key=str(it["ratingKey"]), match={"state": "ask", "plex": it.get("title"), "plex_year": it.get("year"),
                              "plex_id": px["id"], "tried": True, "why": f"{why}. Plex doesn't find {t['name']} ({t['year']}) by its id"})
                    continue
            save_match(tid, it, state, why, px["id"])
    db.put("only_plex", {"n": len(only_plex), "some": only_plex[:300]})
    db.put("matched", time.time())
    if fixed:
        db.log("plex", f"{fixed} titles matched to what Radarr/Sonarr says", "success")
    db.notify("library")


def save_match(tid, it, state, why, plex_id=None):
    db.update("title", tid, plex_key=str(it["ratingKey"]),
              match={"state": state, "why": why, "plex": it.get("title"), "plex_year": it.get("year"), "plex_id": plex_id})


def fix_match(plex, t, it, step=lambda *a: None) -> bool:
    """Gives Plex the id Radarr/Sonarr has, and checks that it took. If not, the old match comes back."""
    rk, key = it["ratingKey"], "tmdb" if t["kind"] == "movie" else "tvdb"
    step(f"matching {t['name']} in Plex")
    for q in [f"{k}-{t[k]}" for k in (key, "tmdb") if t[k]] + ([t["imdb"]] if t["imdb"] else []):
        found = plex.matches(rk, q)
        if found:
            break
    else:
        return False
    best = found[0]
    old = {"guid": it.get("guid"), "name": it.get("title"), "year": it.get("year")}
    plex.match(rk, best["guid"], best.get("name") or t["name"], best.get("year"))
    for _ in range(20):
        time.sleep(1.5)
        now = plex.item(rk)
        if now and _ids(now).get(key) == t[key]:
            db.log("plex", f"“{old['name']}” ({old['year'] or '?'}) is now “{now['title']}” ({now.get('year') or '?'})", "success", title=t)
            save_match(t["id"], now, "ok", "", t[key])
            return True
    if old["guid"] and not old["guid"].startswith("local"):
        plex.match(rk, old["guid"], old["name"], old["year"])
    db.log("plex", f"{t['name']}: Plex didn't end up on the right title, the old match is back", "warning", title=t)
    return False


def refresh_plex(v, plex):
    """Has Plex look in the folder, then read the file again (length, tracks, HDR)."""
    key = v.title["plex_key"]
    item = plex.item(key)
    if not item:
        return
    name = os.path.basename(v.path)

    def parts(i):
        return [p["file"] for m in i.get("Media", []) for p in m.get("Part", []) if p.get("file")]

    if v.kind != "movie":
        eps = plex.get(f"/library/metadata/{key}/allLeaves")["MediaContainer"].get("Metadata", []) or []
        stem = Path(name).stem
        item = next((e for e in eps for p in parts(e) if p.rsplit("/", 1)[-1] == name or Path(p).stem == stem), None) or \
            next((e for e in eps if e.get("parentIndex") == v.file["season"] and e.get("index") in v.file["episodes"]), item)
    have = parts(item)
    section = item.get("librarySectionID") or v.title.get("section")
    if have and section:
        plex.scan(section, have[0].rsplit("/", 1)[0])
        time.sleep(3)
    plex.analyze(item["ratingKey"])
    v.log("plex", "Plex reads the file again")

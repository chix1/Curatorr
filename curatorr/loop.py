"""One worker, one thing at a time. Decides what is next, and when a disk may be woken."""
import os
import threading
import time
import traceback
from collections import deque

from . import clients, db, facts, intake, paths, replace, rules, settings, tools
from .work import Ask, Later, Visit, finish_swap

DAY = 86400
_tasks: deque = deque()
_wake = threading.Event()
_quit = threading.Event()
_thread: threading.Thread | None = None
status: dict = {"now": None}
_last_disk: str | None = None


def set_now(**kw):
    status["now"] = {**(status["now"] or {}), **kw} if kw else None
    db.notify("now", status["now"])


def _step(text, pct=None):
    n = status["now"]
    if n and n.get("step") == text and n.get("pct") == pct:
        return
    set_now(step=text, pct=pct)


def add(name, *args):
    if (name, args) not in _tasks:
        _tasks.append((name, args))
    _wake.set()


def in_window(s=None, t=None) -> bool:
    s = s or settings.all_()
    if not s["window_on"]:
        return True
    now, a, b = t or time.strftime("%H:%M"), s["window_from"], s["window_to"]
    return a <= now < b if a < b else now >= a or now < b


def pick() -> dict | None:
    """The next file. Files somebody asked for and fresh ones first; then the rest of the disk that is already awake."""
    s = settings.all_()
    if s["paused"]:
        return None
    low = 0 if in_window(s) else 5
    base = "SELECT * FROM file WHERE ignored=0 AND state IN ('queued','waiting','seeding') AND next_at<=? AND priority>=?"
    args = [time.time(), low]
    if s["mode"] == "preview":
        base = base.replace("'queued','waiting','seeding'", "'queued'")
    return db.one(base + " ORDER BY priority DESC, (disk IS NOT ?) , disk, path LIMIT 1", (*args, _last_disk))


def still_seeding(f) -> bool:
    """A look at the link count only. The rest of the file isn't read for nothing."""
    t = db.one("SELECT kind FROM title WHERE id=?", (f["title_id"],))
    try:
        st = os.stat(paths.local(f["path"], t["kind"]))
    except OSError:
        return False
    if st.st_nlink > 1 and st.st_size == f["size"] and st.st_mtime_ns == f["mtime_ns"]:
        db.update("file", f["id"], next_at=time.time() + DAY, nlink=st.st_nlink)
        return True
    return False


def visit(f, force=False, for_real=False):
    global _last_disk
    if f["state"] == "seeding" and not force and still_seeding(f):
        return
    t = db.one("SELECT * FROM title WHERE id=?", (f["title_id"],))
    set_now(file_id=f["id"], title=t["name"], label=rules.episode_code({**f, "episodes": db.js(f["episodes"], [])}) if t["kind"] == "show" else str(t["year"] or ""),
            poster=t["poster"], since=time.time(), step="starting", pct=None)
    v = Visit(f["id"], _step, force, for_real)
    try:
        state, reason = v.run()
        if v.touched_subs:
            watch_bazarr(mine=(v.kind, v.bazarr_id))
    except Exception as e:  # noqa: BLE001 - one odd file must not stop the rest
        db.log("curatorr", f"{type(e).__name__}: {e}", "error", file=f, detail={"trace": traceback.format_exc()[-3000:]})
        db.update("file", f["id"], state="needs", reason=f"something went wrong: {e}"[:300], actions=["retry"], visited=time.time())
        state = "needs"
    _last_disk = facts.disk_of(v.path) if v.path else None
    db.update("file", f["id"], priority=0)
    db.notify("file", f["id"])
    set_now()
    return state


def close_series(but=None):
    """Series whose episodes are done for now: read again by Sonarr once, and then handed to Muxarr."""
    due = db.get("series_due", {})
    for tid in [t for t in due if t != str(but)]:
        ids = due.pop(tid)
        db.put("series_due", due)
        t = db.one("SELECT * FROM title WHERE id=?", (int(tid),))
        if not t:
            continue
        set_now(title=t["name"], poster=t["poster"], step="Sonarr reads the series again", since=time.time(), pct=None)
        files = intake.close_series(t, ids)
        mux = clients.client("muxarr")
        for f in files if mux and settings.get("muxarr_after") else []:
            Visit(f["id"]).hand_to_muxarr(mux)
        set_now()


def follow_up():
    """Files Muxarr was given: when it is done with one, its state is read again."""
    handed, mux = db.get("handed", {}), clients.client("muxarr")
    if not handed or not mux:
        return
    done = mux.conversions(200)
    for fid, h in list(handed.items()):
        c = next((c for c in done if c["id"] > h["after"] and (c.get("filePath") or c["name"]).rsplit("/", 1)[-1] in
                  (h["name"], os.path.splitext(h["name"])[0])), None)
        if c and c["state"] in ("New", "Processing"):
            continue
        if not c and time.time() - h["ts"] < 900:
            continue        # nothing to do shows as no conversion at all
        handed.pop(fid)
        f = db.one("SELECT f.*, t.kind, t.arr_id FROM file f JOIN title t ON t.id=f.title_id WHERE f.id=?", (int(fid),))
        if c and f:
            db.log("muxarr", f"Muxarr: {c['state'].lower()}", "info" if c["state"] == "Completed" else "warning", file=f)
            intake.sync_one(f["kind"], f["arr_id"])         # Muxarr may have had it renamed
            if db.one("SELECT 1 FROM file WHERE id=?", (f["id"],)):
                Visit(f["id"]).after_muxarr()
    db.put("handed", handed)


def watch_bazarr(mine=None):
    """An approved subtitle may not be replaced. Bazarr's history says what it did, without a look at any disk.
    mine: (kind, id) of a file Curatorr just had Bazarr work on. That is remembered, not acted on."""
    bz = clients.client("bazarr")
    if not bz:
        return
    seen = db.get("bazarr_seen")
    now: list[str] = []
    answered = 0
    for kind in (mine[0],) if mine else ("movie", "show"):
        try:
            rows = bz.history(kind, 25 if mine else 200)
        except clients.Problem:
            continue
        answered += 1
        if mine:
            now += [k for k, i, _ in rows if i == mine[1]]
            continue
        now += [k for k, _, _ in rows]
        if seen is None:
            continue
        for key, id_, lang in rows:
            if key in seen:
                continue
            f = db.one("SELECT f.* FROM file f JOIN title t ON t.id=f.title_id WHERE t.kind='movie' AND t.arr_id=?", (id_,)) if kind == "movie" else \
                db.one("SELECT f.* FROM file f, json_each(f.episode_ids) j WHERE j.value=?", (id_,))
            memo = db.js(f["memo"], {}) if f else {}
            if f and f["state"] in ("waiting", "needs") and lang in memo.get("missing_since", {}):
                db.update("file", f["id"], state="queued", reason="Bazarr found something", actions=[], next_at=0)
                continue
            if lang in memo.get("approved", {}) and lang not in memo.get("touched", []):
                memo["touched"] = [*memo.get("touched", []), lang]
                db.update("file", f["id"], memo=memo, state="queued", reason="Bazarr touched an approved subtitle", next_at=0)
    if mine and seen is None:
        return
    if now or (seen is None and not mine and answered):
        db.put("bazarr_seen", list(dict.fromkeys([*now, *(seen or [])]))[:1500])


def nights_left() -> int | None:
    """How many more nights at the pace so far. None until there is a pace."""
    left = db.one("SELECT count(*) n FROM file WHERE ignored=0 AND state='queued'")["n"]
    rows = db.q("SELECT count(*) n FROM file WHERE visited>? GROUP BY date(visited - 43200, 'unixepoch', 'localtime') ORDER BY n DESC", (time.time() - 7 * DAY,))
    done = [r["n"] for r in rows if r["n"] >= 10]
    return max(1, round(left / (sum(done) / len(done)))) if left and done else None


def last_night() -> dict | None:
    """What the latest working night came to, for the front page."""
    r = db.one("SELECT max(ts) ts FROM event WHERE level='success' AND file_id IS NOT NULL")
    if not r or not r["ts"]:
        return None
    noon = time.localtime(r["ts"] - 43200)
    start = time.mktime((noon.tm_year, noon.tm_mon, noon.tm_mday, 12, 0, 0, 0, 0, -1))
    q = lambda sql: db.one(sql + " AND ts>=? AND ts<?", (start, start + DAY))["n"] or 0  # noqa: E731
    out = {"day": start, "finished": db.one("SELECT count(*) n FROM file WHERE state='done' AND visited>=? AND visited<?", (start, start + DAY))["n"],
            "rewritten": q("SELECT count(*) n FROM event WHERE program='mkvmerge' AND level='success'"),
            "saved": q("SELECT sum(json_extract(detail,'$.saved')) n FROM event WHERE program='mkvmerge' AND level='success'"),
            "subtitles": q("SELECT count(*) n FROM event WHERE program='curatorr' AND level='success' AND text LIKE '% subtitle %'"),
            "errors": q("SELECT count(*) n FROM event WHERE level='error'")}
    return out if any(v for k, v in out.items() if k != "day") else None


def recheck():
    """After a changed rule: finished files are weighed again from what is known about them. No disk is touched."""
    s, n = settings.all_(), 0
    for f in db.q("SELECT f.*, t.kind FROM file f JOIN title t ON t.id=f.title_id WHERE f.state='done' AND f.facts IS NOT NULL"):
        t = db.one("SELECT * FROM title WHERE id=?", (f["title_id"],))
        fx = db.js(f["facts"])
        f["episodes"], f["arr"] = db.js(f["episodes"], []), db.js(f["arr"], {})
        now = rules.signature(t, f, s)
        if f["rules"] == now:
            continue            # nothing that matters has changed since it was finished, whatever it looks like
        meta = rules.metadata(fx, t, f, s)["fixes"]
        given_up = {r["field"] for r in db.q("SELECT field FROM edit WHERE file_id=? AND count>=2", (f["id"],))}
        a = rules.audio(fx, t["original_language"], f["arr"].get("languages") or [], s)
        goal = db.js(f["goal"], {})
        need, _ = rules.languages_needed(t, s)
        if [x for x in meta if x["how"] not in ("cut-only", "stream-later") and x["field"] not in given_up] or a["drop"] or (fx["subtitles"] and s["remove_embedded"]) or \
                (fx["container"] != "mkv" and s["to_mkv"]) or any(not goal.get("subs", {}).get(x) for x in need):
            db.update("file", f["id"], state="queued", reason="the rules changed", next_at=0)
            n += 1
        else:
            db.update("file", f["id"], rules=now)
    if n:
        db.log("curatorr", f"{n} finished files don't meet the new rules and are queued")
    db.notify("library")


def watch_downloads():
    """Files that still play stay until their replacement is downloaded. Then they make room for it."""
    due = db.get("swaps_due", [])
    left = []
    for d in due:
        f = db.one("SELECT f.*, t.kind, t.arr_id FROM file f JOIN title t ON t.id=f.title_id WHERE f.id=?", (d["file_id"],))
        if not f or f["arr_file_id"] != d["arr_file_id"]:
            continue                                                  # it is already replaced
        arr = clients.arr_for(f["kind"])
        ids = [f["arr_id"]] if f["kind"] == "movie" else db.js(f["episode_ids"], [])
        rows = [r for r in arr.get("/api/v3/queue", pageSize=1000)["records"]
                if r.get("movieId" if f["kind"] == "movie" else "episodeId") in ids and replace.plain(r.get("title")) == replace.plain(d["release"])]
        if any(r.get("status") == "completed" and r.get("trackedDownloadState") in ("importBlocked", "importPending") for r in rows):
            v = Visit(f["id"])
            if v.path and os.path.exists(v.path):
                v.secure_sidecars()
            replace.remove(arr, f["kind"], f["arr_id"], ids, f["arr_file_id"])
            db.log(arr.name, f"{d['release']} is downloaded, the old file made room for it", "success", file=f)
            continue
        if not rows and time.time() - d["ts"] > DAY:
            db.update("file", f["id"], state="queued", reason=None, next_at=0)
            db.log(arr.name, f"{d['release']} never came. The file stays", "warning", file=f)
            continue
        left.append(d)
    db.put("swaps_due", left)


def _task(name, args):
    if name == "sync":
        set_now(title="Looking for changes", step="", since=time.time(), pct=None)
        intake.sync(_step)
    elif name == "sync_one":
        intake.sync_one(*args)
    elif name == "match":
        set_now(title="Plex", step="", since=time.time(), pct=None)
        intake.match_plex(_step)
    elif name == "match_one":
        t = db.one("SELECT * FROM title WHERE id=?", args)
        plex = clients.client("plex")
        set_now(title=t["name"], step="", since=time.time(), pct=None)
        if plex and not intake.fix_match(plex, t, plex.item(t["plex_key"]), _step):
            m = db.js(t["match"], {})
            db.update("title", t["id"], match={**m, "state": "ask", "tried": True})
        db.notify("library")
    elif name == "recheck":
        intake.plex_choice()
        recheck()
    elif name == "visit":
        f = db.one("SELECT * FROM file WHERE id=?", args[:1])
        if f:
            visit(f, force=True, for_real=len(args) > 1)
    elif name == "translated":
        fid, hand, real, problem, later = args
        f = db.one("SELECT * FROM file WHERE id=?", (fid,))
        if not f or f["state"] not in ("waiting", "needs"):
            return
        if problem:
            db.log("lingarr", problem, "warning", file=f)
            if later:           # Lingarr is down or its AI is: the yes still counts
                db.update("file", fid, state="waiting", reason=problem, actions=[], next_at=time.time() + 6 * 3600)
            else:
                memo = db.js(f["memo"], {})
                memo.pop("translate", None)
                db.update("file", fid, memo=memo, state="needs", reason=f"not translated: {problem}", actions=["translate", "wait"])
            db.notify("file", fid)
        elif hand:
            visit(f, force=True, for_real=real)
        else:
            db.update("file", fid, state="queued", reason="the translation is here", actions=[], next_at=0)
            db.notify("file", fid)
    elif name == "replace":
        fid, why = args
        f = db.one("SELECT * FROM file WHERE id=?", (fid,))
        t = db.one("SELECT * FROM title WHERE id=?", (f["title_id"],))
        set_now(file_id=fid, title=t["name"], poster=t["poster"], step="", since=time.time(), pct=None)
        try:
            v = Visit(fid)
            if v.path and os.path.exists(v.path):
                v.auto = True
                v.secure_sidecars()
            replace.start(fid, why.split(". ")[0], step=_step)
            kept = any(d["file_id"] == fid for d in db.get("swaps_due", []))
            db.update("file", fid, state="waiting", next_at=time.time() + 3 * DAY, actions=[],
                      reason="another copy is being downloaded, this one stays until it is here" if kept else "a new copy is on its way")
        except (Ask, Later) as e:
            db.update("file", fid, state="needs", reason=e.reason, actions=getattr(e, "actions", ["replace", "fine"]))
        db.notify("file", fid)


def _run():
    try:
        finish_swap()
    except OSError as e:
        db.log("curatorr", f"Couldn't finish an interrupted swap: {e}", "error")
    add("recheck")
    while not _quit.is_set():
        try:
            busy = _round()
        except clients.Problem as e:
            db.log("curatorr", str(e), "warning")
            busy = False
        except tools.Stopped:
            busy = False
        except Exception as e:  # noqa: BLE001
            db.log("curatorr", f"{type(e).__name__}: {e}", "error", detail={"trace": traceback.format_exc()[-3000:]})
            busy = False
        tools.clear_stop()
        if status["now"]:
            set_now()
        if not busy:
            _wake.wait(20)
            _wake.clear()


def _round() -> bool:
    if _tasks:
        name, args = _tasks.popleft()
        _task(name, args)
        return True
    now = time.time()
    if settings.connections() and now - db.get("synced", 0) > 6 * 3600 and now - db.get("sync_tried", 0) > 900:
        db.put("sync_tried", now)
        add("sync")
        return True
    if clients.client("plex") and db.get("synced") and now - max(db.get("matched", 0), db.get("match_tried", 0)) > DAY:
        db.put("match_tried", now)
        add("match")
        return True
    if db.get("swaps_due") and now - status.get("downloads", 0) > 120:
        status["downloads"] = now
        watch_downloads()
    if now - db.get("swept", 0) > DAY:
        db.put("swept", now)
        recheck()           # names, years and ids change in Radarr and Sonarr too
        db.run("DELETE FROM event WHERE ts<?", (now - 120 * DAY,))
        db.run("DELETE FROM tried WHERE ts<?", (now - 400 * DAY,))
    if now - status.get("watched", 0) > 3600 and db.get("synced"):
        status["watched"] = now
        watch_bazarr()
    if db.get("handed") and now - status.get("followed", 0) > 45:
        status["followed"] = now
        follow_up()
    f = pick()
    if db.get("series_due"):
        close_series(but=f["title_id"] if f else None)
    if not f:
        return False
    visit(f)
    return True


def start():
    global _thread
    _quit.clear()
    _thread = threading.Thread(target=_run, daemon=True, name="worker")
    _thread.start()


def stop():
    _quit.set()
    _wake.set()
    tools.close()
    if _thread:
        _thread.join(15)
    tools.clear_stop()

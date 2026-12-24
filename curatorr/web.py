"""The web page and its API."""
import asyncio
import hmac
import json
import os
import secrets
import time
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from . import __version__, check, clients, db, loop, paths, settings, sidecars, tools, translate, vault

STATIC = Path(__file__).parent / "static"


@asynccontextmanager
async def life(app):
    db.con()
    if not db.get("webhook_key"):
        db.put("webhook_key", secrets.token_urlsafe(18))
    if os.environ.get("CURATORR_WORKER", "1") == "1":
        loop.start()
    yield
    loop.stop()
    db.close()


app = FastAPI(title="Curatorr", version=__version__, lifespan=life, docs_url=None, redoc_url=None, openapi_url=None)


@app.middleware("http")
async def guard(request: Request, call_next):
    path = request.url.path
    password = os.environ.get("CURATORR_PASSWORD")
    if password and path not in ("/api/webhook", "/api/health"):
        import base64
        try:
            given = base64.b64decode(request.headers.get("authorization", "")[6:]).decode().split(":", 1)[1]
        except (ValueError, IndexError):
            given = ""
        if not hmac.compare_digest(given.encode(), password.encode()):
            return JSONResponse({"detail": "Password needed"}, 401, headers={"WWW-Authenticate": 'Basic realm="Curatorr"'})
    # another web page open in the same browser can't send this header, so it can't press buttons here
    if request.method != "GET" and path != "/api/webhook" and request.headers.get("x-curatorr") != "1":
        return JSONResponse({"detail": "Not from this page"}, 403)
    return await call_next(request)


@app.exception_handler(clients.Problem)
def on_problem(_, e):
    return JSONResponse({"detail": str(e)}, 502)


@app.exception_handler(ValueError)
def on_value(_, e):
    return JSONResponse({"detail": str(e)}, 400)


@app.get("/api/health")
def health():
    return {"ok": True, "version": __version__}


@app.get("/api/check")
def setup_check():
    return check.run()


@app.get("/api/status")
def status():
    """A few numbers for Homepage and other dashboards."""
    n = {r["state"]: r["n"] for r in db.q("SELECT state, count(*) n FROM file WHERE ignored=0 GROUP BY state")}
    s, now = settings.all_(), loop.status["now"] or {}
    total = sum(n.values())
    return {"finished": n.get("done", 0), "total": total, "percent": round(100 * n.get("done", 0) / total, 1) if total else 0,
            "needs_you": n.get("needs", 0), "waiting": n.get("waiting", 0), "saved_gb": round(db.get("saved", 0) / 1e9, 1),
            "status": "Paused" if s["paused"] else now.get("title") or ("Preview" if s["mode"] == "preview" else "Resting")}


@app.get("/api/overview")
def overview():
    s = settings.all_()
    states = {r["state"]: r["n"] for r in db.q("SELECT state, count(*) n FROM file WHERE ignored=0 GROUP BY state")}
    total = sum(states.values())
    goals = {k: [0, 0] for k in ("mkv", "audio", *(f"sub_{x}" for x in s["languages"]), "clean", "metadata", "whole")}      # [right, known]
    guessed = 0
    for r in db.q("SELECT goal FROM file WHERE ignored=0 AND goal IS NOT NULL AND goal!='{}'"):
        g = json.loads(r["goal"])
        guessed += bool(g.get("guess"))
        for k in goals:
            have = g.get("subs", {}).get(k[4:], True) if k.startswith("sub_") else g.get(k)
            if have is not None and not (k.startswith("sub_") and "subs" not in g):
                goals[k][0] += bool(have)
                goals[k][1] += 1
    match = {}
    for r in db.q("SELECT match FROM title WHERE match IS NOT NULL"):
        m = json.loads(r["match"])["state"]
        match[m] = match.get(m, 0) + 1
    waiting = db.q("SELECT reason, count(*) n FROM file WHERE state='waiting' AND ignored=0 GROUP BY reason ORDER BY n DESC LIMIT 6")
    needs = states.get("needs", 0) + match.get("ask", 0) + (match.get("fix", 0) if s["mode"] == "preview" else 0)
    return {"states": states, "total": total, "guessed": guessed, "goals": goals, "nights": loop.nights_left() if s["window_on"] else None,
            "worth": db.one("SELECT count(*) n FROM file WHERE flags IS NOT NULL AND ignored=0")["n"], "match": match, "needs": needs, "waiting": waiting,
            "only_plex": db.get("only_plex", {"n": 0})["n"], "now": loop.status["now"], "mode": s["mode"], "paused": s["paused"],
            "in_window": loop.in_window(s), "window": [s["window_from"], s["window_to"]] if s["window_on"] else None, "languages": s["languages"],
            "saved": db.get("saved", 0), "synced": db.get("synced"), "connected": sorted(k for k, v in settings.connections().items() if v.get("url")),
            "archive": db.one("SELECT count(*) n FROM vault")["n"], "night": loop.last_night(), "translating": translate.now or None,
            "would": db.q("SELECT json_extract(p.value,'$.kind') what, count(DISTINCT f.id) n, sum(json_extract(p.value,'$.size')) size FROM file f, json_each(f.plan) p "
                          "WHERE f.state IN ('planned','needs') AND f.ignored=0 AND json_extract(p.value,'$.kind') IS NOT NULL GROUP BY what ORDER BY n DESC")
            if s["mode"] == "preview" else [],
            "days": db.q("SELECT date(ts,'unixepoch','localtime') day, count(DISTINCT file_id) n FROM event WHERE level='success' AND ts>? "
                         "AND file_id IS NOT NULL GROUP BY day", (time.time() - 30 * 86400,))}


ROW = ("SELECT f.id, f.state, f.reason, f.actions, f.season, f.episodes, f.ep_title, f.goal, f.size, f.visited, f.path, f.next_at, "
       "t.id title_id, t.kind, t.name, t.year, t.poster, t.match, "
       "coalesce(json_extract(f.facts,'$.video.height'), json_extract(f.look,'$.height')) height, f.flags, "
       "coalesce(json_extract(f.facts,'$.video.width'), json_extract(f.look,'$.width')) width, "
       "coalesce(json_extract(f.facts,'$.video.hdr'), json_extract(f.look,'$.hdr')) hdr, "
       "coalesce(json_extract(f.facts,'$.video.codec'), json_extract(f.look,'$.codec')) codec, "
       "coalesce(json_extract(f.facts,'$.audio[0].format'), json_extract(f.look,'$.audio')) audio "
       "FROM file f JOIN title t ON t.id=f.title_id ")


def _row(r):
    for k, d in (("episodes", []), ("actions", []), ("goal", {}), ("match", None), ("flags", [])):
        r[k] = db.js(r[k], d)
    r["name_in_folder"] = os.path.basename(r.pop("path") or "")
    return r


@app.get("/api/files")
def files(q: str = "", state: str = "", kind: str = "", missing: str = "", page: int = 0, size: int = 100):
    where, args = ["f.ignored=0"], []
    if q:
        where.append("(t.name LIKE ? OR f.path LIKE ?)")
        args += [f"%{q}%"] * 2
    if state:
        where.append("f.state=?")
        args.append(state)
    if kind:
        where.append("t.kind=?")
        args.append(kind)
    if missing in ("mkv", "audio", "clean", "metadata", "whole"):
        where.append(f"json_extract(f.goal,'$.{missing}')=0")
    elif missing.startswith("sub_") and missing[4:].isalpha():
        where.append(f"json_extract(f.goal,'$.subs.{missing[4:]}')=0")
    w = " WHERE " + " AND ".join(where)
    n = db.one("SELECT count(*) n FROM file f JOIN title t ON t.id=f.title_id" + w, args)["n"]
    size = min(max(size, 1), 300)
    rows = db.q(ROW + w + " ORDER BY t.name COLLATE NOCASE, t.year, f.season, f.path LIMIT ? OFFSET ?", (*args, size, page * size))
    return {"total": n, "rows": [_row(r) for r in rows]}


@app.get("/api/needs")
def needs():
    rows = [_row(r) for r in db.q(ROW + "WHERE f.state='needs' AND f.ignored=0 ORDER BY f.reason, t.name, f.season, f.path LIMIT 20000")]
    want = ("ask", "fix") if settings.get("mode") == "preview" else ("ask",)
    titles = [{**t, "match": json.loads(t["match"])} for t in db.q("SELECT id title_id, kind, name, year, poster, match FROM title WHERE match IS NOT NULL")
              if json.loads(t["match"])["state"] in want]
    return {"files": rows, "matches": titles, "only_plex": db.get("only_plex", {"n": 0, "some": []})}


@app.get("/api/worth")
def worth():
    """Files that work but could be better. A list to pick from, nothing that waits for an answer."""
    return {"files": [_row(r) for r in db.q(ROW + "WHERE f.flags IS NOT NULL AND f.ignored=0 ORDER BY t.name, f.season, f.path LIMIT 20000")]}


@app.get("/api/plex/libraries")
def plex_libraries():
    p = clients.client("plex")
    return [{"key": x["key"], "title": x["title"], "type": x["type"]} for x in p.sections()] if p else []


@app.get("/api/file/{id_}")
def file(id_: int):
    f = db.one("SELECT * FROM file WHERE id=?", (id_,))
    if not f:
        raise HTTPException(404, "Gone")
    t = db.one("SELECT * FROM title WHERE id=?", (f["title_id"],))
    for k, d in (("episodes", []), ("episode_ids", []), ("arr", {}), ("facts", None), ("plan", []), ("goal", {}), ("actions", []), ("memo", {}), ("flags", [])):
        f[k] = db.js(f[k], d)
    t["match"] = db.js(t["match"])
    own = vault.owner(t, f)
    return {"file": f, "title": t, "archive": vault.list_(own),
            "events": db.q("SELECT * FROM event WHERE file_id=? ORDER BY id DESC LIMIT 200", (id_,))}


@app.get("/api/archive/{id_}")
def archive(id_: int):
    r = db.one("SELECT * FROM vault WHERE id=?", (id_,))
    if not r or not os.path.exists(r["path"]):
        raise HTTPException(404, "Gone")
    from . import subs
    return {"text": subs.decode(Path(r["path"]).read_bytes())[:400_000]}


@app.get("/api/events")
def events(level: str = "", program: str = "", before: int = 0, q: str = ""):
    where, args = ["1=1"], []
    if level == "problems":
        where.append("e.level IN ('warning','error')")
    elif level:
        where.append("e.level=?")
        args.append(level)
    if program:
        where.append("e.program=?")
        args.append(program)
    if before:
        where.append("e.id<?")
        args.append(before)
    if q:
        where.append("(e.text LIKE ? OR t.name LIKE ?)")
        args += [f"%{q}%"] * 2
    rows = db.q("SELECT e.*, t.name, t.kind, t.year, f.season, f.episodes FROM event e LEFT JOIN title t ON t.id=e.title_id "
                f"LEFT JOIN file f ON f.id=e.file_id WHERE {' AND '.join(where)} ORDER BY e.id DESC LIMIT 200", args)
    for r in rows:
        r["episodes"], r["detail"] = db.js(r["episodes"], []), db.js(r["detail"])
    return {"rows": rows, "programs": [r["program"] for r in db.q("SELECT DISTINCT program FROM event ORDER BY program")]}


@app.post("/api/files/{what}")
async def act_many(what: str, request: Request):
    """The same answer for many files. The work itself waits for the night."""
    ids = (await request.json())["ids"]
    if what not in ("retry", "translate", "wait", "fine", "good"):
        raise HTTPException(404, "Unknown")
    for i in ids:
        await asyncio.to_thread(act, int(i), what, len(ids) == 1)
    return {"done": len(ids)}


@app.post("/api/file/{id_}/{what}")
def act(id_: int, what: str, now: bool = True):
    f = db.one("SELECT * FROM file WHERE id=?", (id_,))
    if not f:
        raise HTTPException(404, "Gone")
    memo = db.js(f["memo"], {})
    if what in ("retry", "now"):
        db.update("file", id_, tries=0)
        if now:
            loop.add("visit", id_)
        else:
            db.update("file", id_, state="queued", reason=None, actions=[], next_at=0)
    elif what == "real":
        loop.add("visit", id_, True)
    elif what == "translate":
        s = settings.all_()
        goal = db.js(f["goal"], {}).get("subs", {})
        memo["translate"] = next((x for x in s["languages"] if not goal.get(x)), s["languages"][0])
        db.update("file", id_, memo=memo, state="queued", reason="will be translated", actions=[], next_at=0)
        if now:
            loop.add("visit", id_, True)            # a yes to this file, also when the rest is in preview
    elif what == "replace":
        flags = db.js(f["flags"], [])
        loop.add("replace", id_, (f["reason"] if f["state"] == "needs" else None) or (flags[0]["text"] if flags else "asked for"))
    elif what == "good":        # one of the flags on the list of files that could be better
        texts = [f"flag:{x['text']}" for x in db.js(f["flags"], [])]
        memo["accepted"] = sorted({*memo.get("accepted", []), *texts})
        db.update("file", id_, memo=memo, flags=None)
    elif what == "wait":
        memo["keep_waiting"] = True         # and don't ask again
        db.update("file", id_, memo=memo, state="waiting", reason="waiting for a subtitle", next_at=time.time() + 7 * 86400, actions=[])
    elif what == "fine":
        if memo.get("asked"):           # yes to this one question, not to everything that may come
            memo["accepted"] = sorted({*memo.get("accepted", []), memo.pop("asked")})
        db.update("file", id_, memo=memo, state="queued", reason=None, actions=[], next_at=0, tries=0)
    elif what == "leave":
        db.update("file", id_, ignored=1)
    else:
        raise HTTPException(404, "Unknown")
    db.notify("file", id_)
    return {"ok": True}


@app.post("/api/archive/{id_}/restore")
def restore(id_: int, file_id: int):
    """Puts an archived subtitle back next to the film. What is there now goes to the archive first."""
    r = db.one("SELECT * FROM vault WHERE id=?", (id_,))
    f = db.one("SELECT * FROM file WHERE id=?", (file_id,))
    t = db.one("SELECT * FROM title WHERE id=?", (f["title_id"],))
    f["episodes"] = db.js(f["episodes"], [])
    if not r or vault.owner(t, f) != r["owner"] or r["role"] == "timing":
        raise HTTPException(404, "Gone")
    video = paths.local(f["path"], t["kind"])
    if not os.path.exists(video):
        raise ValueError("The film isn't there right now")
    to = sidecars.name_for(video, r["lang"] or "und", r["role"])
    if r["codec"] != "srt":
        to = to[:-3] + r["codec"]
    if os.path.exists(to):
        vault.put_file(r["owner"], r["lang"], r["role"], "next to the file", to, note=os.path.basename(to))
    sidecars.write(to, Path(r["path"]).read_bytes(), video)
    db.log("curatorr", f"Put back {os.path.basename(to)} from the archive", "success", file=f)
    bz = clients.client("bazarr")
    if bz:
        bz.look(t["kind"], t["arr_id"], f["arr_file_id"], db.js(f["episode_ids"], []))
    return {"ok": True}


@app.post("/api/title/{id_}/{what}")
def title_act(id_: int, what: str):
    t = db.one("SELECT * FROM title WHERE id=?", (id_,))
    if what == "match":
        loop.add("match_one", id_)
    elif what == "leave":
        db.update("title", id_, match={**db.js(t["match"], {}), "state": "leave"})
        db.notify("library")
    else:
        raise HTTPException(404, "Unknown")
    return {"ok": True}


@app.post("/api/do/{what}")
def do(what: str):
    if what in ("sync", "match"):
        loop.add(what)
    elif what == "stop":
        tools.stop()
    elif what == "pause":
        settings.save({"paused": "Paused by you"})
        tools.stop()
    elif what == "resume":
        db.put("strikes", [])
        settings.save({"paused": None})
        loop._wake.set()
    else:
        raise HTTPException(404, "Unknown")
    return {"ok": True}


@app.get("/api/settings")
def get_settings():
    c = settings.connections()
    return {"settings": settings.all_(), "defaults": settings.DEFAULTS,
            "connections": {n: {"url": c.get(n, {}).get("url", ""), "has_key": bool(c.get(n, {}).get("key"))} for n in settings.CONNECTIONS},
            "mappings": db.get("mappings", {}), "version": __version__}


@app.post("/api/settings")
async def post_settings(request: Request):
    old, new = settings.all_(), settings.save(await request.json())
    if new["mode"] == "auto" and old["mode"] != "auto":
        db.run("UPDATE file SET state='queued', reason=NULL, next_at=0 WHERE state='planned'")
        loop.add("match")
    if new["exclude"] != old["exclude"]:
        from . import intake
        for f in db.q("SELECT id, path FROM file WHERE ignored!=1"):
            db.run("UPDATE file SET ignored=? WHERE id=?", (2 if intake.left_out(f["path"]) else 0, f["id"]))
    when = ("mode", "paused", "window_on", "window_from", "window_to")
    if any(new[k] != old[k] for k in new if k not in when):
        loop.add("recheck")
    loop._wake.set()
    return new


@app.post("/api/connection/{name}")
async def connection(name: str, request: Request):
    d = await request.json()
    url = (d.get("url") or "").strip().rstrip("/")
    if url and "://" not in url:
        url = "http://" + url
    if url:
        key = (d.get("key") or "").strip() or settings.connections().get(name, {}).get("key", "")
        if name not in clients.KINDS:
            raise ValueError("Unknown program")
        version = await asyncio.to_thread(clients.KINDS[name](url, key).test)
        settings.set_connection(name, url, key)
        db.log(name, f"Connected ({version})", "success")
        loop.add("match" if name == "plex" else "sync")
        return {"ok": True, "version": version}
    settings.set_connection(name, "", "")
    return {"ok": True}


@app.get("/api/connections/test")
def test_connections():
    out = {}
    for n in settings.connections():
        try:
            out[n] = {"ok": True, "version": clients.client(n).test()}
        except clients.Problem as e:
            out[n] = {"ok": False, "why": str(e)}
    return out


@app.post("/api/webhooks/add")
async def add_webhooks(request: Request):
    """Adds Curatorr under Settings → Connect in Radarr and Sonarr, so new files are known at once."""
    base = (await request.json()).get("base", "").rstrip("/")
    done = []
    for n in ("radarr", "sonarr"):
        c = clients.client(n)
        if c:
            await asyncio.to_thread(c.webhook, f"{base}/api/webhook?key={db.get('webhook_key')}")
            done.append(n)
            db.log(n, "Will tell Curatorr about new files", "success")
    return {"done": done}


@app.post("/api/webhook")
async def webhook(request: Request, key: str = ""):
    if not hmac.compare_digest(key.encode(), (db.get("webhook_key") or "").encode()):
        raise HTTPException(401, "Wrong key")
    d = await request.json()
    if d.get("eventType") in ("Download", "Rename", "MovieFileDelete", "EpisodeFileDelete", "MovieFileDeleted", "EpisodeFileDeleted"):
        fresh = d["eventType"] == "Download"
        if d.get("movie"):
            loop.add("sync_one", "movie", d["movie"]["id"], fresh)
        elif d.get("series"):
            loop.add("sync_one", "show", d["series"]["id"], fresh)
    return {"ok": True}


@app.get("/api/live")
async def live(request: Request):
    q: asyncio.Queue = asyncio.Queue(maxsize=500)
    ev = asyncio.get_running_loop()

    def put(kind, data):
        def safe():
            if not q.full():
                q.put_nowait((kind, data))
        ev.call_soon_threadsafe(safe)

    off = db.listen(put)

    async def stream():
        try:
            yield f"event: now\ndata: {json.dumps(loop.status['now'])}\n\n"
            while not await request.is_disconnected():
                try:
                    kind, data = await asyncio.wait_for(q.get(), 15)
                    yield f"event: {kind}\ndata: {json.dumps(data)}\n\n"
                except TimeoutError:
                    yield ": still here\n\n"
        finally:
            off()
    return StreamingResponse(stream(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


app.mount("/static", StaticFiles(directory=STATIC), name="static")


@app.get("/{page:path}")
def index(page: str):
    if page.startswith("api/"):
        raise HTTPException(404, "Unknown")
    return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-cache"})

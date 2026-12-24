"""Stand-ins for Radarr, Sonarr, Bazarr, Muxarr and Plex. They work on real files and copy the behaviour that matters,
read from the programs' own source: Radarr gives a file with a new extension a new id, forgets its release, stops monitoring
(setting) and deletes the subtitle files it knew about."""
import json
import os
import re
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from curatorr import sidecars, subs
from tests import make


class World:
    def __init__(self, root):
        self.root, self.calls = Path(root), []
        self.movies, self.series, self.episodes, self.plex, self.offers = {}, {}, {}, {}, {}
        self.deleted, self.searches, self.failed, self.conversions, self.releases = [], [], [], [], []
        self.history, self.plex_db, self.next, self.playing, self.muxarr_clears_title = [], {}, 1000, [], False
        self.profile_min = 70
        self.queue, self.grabbed = [], []
        self.translated, self.lingarr_answer, self.lingarr_options = [], None, {"use_batch_translation": "true"}
        self.renames, self.bz_history, self.renaming, self.bz_general, self.hooks = {}, [], True, {}, []

    def add_movie(self, id_, name, year, path, lang="English", tmdb=None, runtime=20, added="2020-01-01T00:00:00Z", **file):
        self.movies[id_] = {
            "id": id_, "title": name, "year": year, "tmdbId": tmdb or 9000 + id_, "imdbId": f"tt{id_:07d}", "originalLanguage": {"name": lang},
            "runtime": runtime, "monitored": True, "path": str(Path(path).parent), "images": [], "hasFile": True, "alternateTitles": [],
            "sortTitle": name.lower(), "overview": "", "qualityProfileId": 1, "tags": [],
            "movieFile": {"id": 100 + id_, "path": str(path), "size": os.path.getsize(path), "dateAdded": added, "releaseGroup": "GRP",
                          "sceneName": f"{name}.{year}.1080p.WEB.x264-GRP", "quality": {"quality": {"name": "WEBDL-1080p"}},
                          "languages": [{"name": lang}], "customFormatScore": 10, **file}}
        self.plex[str(id_)] = {"ratingKey": str(id_), "title": name, "year": year, "guid": f"plex://movie/{id_}", "duration": runtime * 60000,
                               "librarySectionID": 1, "Guid": [{"id": f"tmdb://{tmdb or 9000 + id_}"}], "Media": [{"Part": [{"file": str(path)}]}]}

    def add_series(self, id_, name, files, tvdb=None):
        folder = str(Path(files[0]).parents[1])
        self.series[id_] = {"id": id_, "title": name, "year": 2010, "tvdbId": tvdb or 500 + id_, "tmdbId": 70 + id_, "originalLanguage": {"name": "English"},
                            "runtime": 20, "monitored": True, "path": folder, "images": [], "statistics": {}}
        self.episodes[id_] = [{"id": id_ * 100 + n, "path": str(p), "n": n, "size": os.path.getsize(p)} for n, p in enumerate(files, 1)]

    # -- Radarr
    def rescan(self, m):
        mf = m.get("movieFile")
        folder = Path(m["path"])
        videos = [p for p in folder.iterdir() if p.suffix in (".mkv", ".mp4") and not p.name.startswith(".")]
        if mf and not os.path.exists(mf["path"]):
            for s in sidecars.find(mf["path"]):
                os.remove(s["path"])
            m.pop("movieFile")
            m["monitored"] = False
            mf = None
        if not mf and videos:
            self.next += 1
            m["movieFile"] = {"id": self.next, "path": str(videos[0]), "size": os.path.getsize(videos[0]), "dateAdded": "2026-01-01T00:00:00Z",
                              "quality": {"quality": {"name": "Unknown"}}, "languages": [], "releaseGroup": None, "sceneName": None}
        elif mf:
            mf["size"] = os.path.getsize(mf["path"])

    def bz_subs(self, kind, id_):
        path = self.movies[id_]["movieFile"]["path"] if kind == "movie" else next(e["path"] for es in self.episodes.values() for e in es if e["id"] == id_)
        return path, [{"path": s["path"], "code2": s["language"], "forced": s["forced"], "hi": s["sdh"]} for s in sidecars.find(path)]


def serve(world, port=0):
    class H(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *a):
            pass

        def out(self, data=None, code=200):
            body = b"" if data is None else json.dumps(data).encode()
            self.send_response(code)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def go(self):
            u = urlparse(self.path)
            q = {k: v[-1] for k, v in parse_qs(u.query).items()}
            n = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(n) if n else b""
            body = None
            if raw:
                try:
                    body = json.loads(raw)
                except ValueError:
                    body = {k: v[-1] for k, v in parse_qs(raw.decode()).items()}
            app, _, path = u.path.lstrip("/").partition("/")
            world.calls.append((app, self.command, "/" + path, q or body))
            try:
                r = getattr(self, app)(self.command, "/" + path, q, body)
            except Exception as e:  # noqa: BLE001
                import traceback
                traceback.print_exc()
                return self.out({"error": str(e)}, 500)
            self.out(*r) if isinstance(r, tuple) else self.out(r)

        do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = go

        def radarr(self, m, p, q, b):
            w = world
            if p == "/api/v3/system/status":
                return {"version": "fake"}
            if p == "/api/v3/movie":
                return list(w.movies.values())
            if x := re.fullmatch(r"/api/v3/movie/(\d+)", p):
                return w.movies[int(x[1])]
            if p in ("/api/v3/tag", "/api/v3/rootfolder"):
                return []
            if p == "/api/v3/notification":
                return w.hooks
            if p == "/api/v3/config/mediamanagement":
                return {"recycleBin": "/recycle"}
            if p == "/api/v3/qualityprofile":
                return [{"id": 1, "name": "x", "language": {"id": 1, "name": "English"}}]
            if p == "/api/v3/movie/editor":
                for i in b["movieIds"]:
                    w.movies[i]["monitored"] = b["monitored"]
                return {}
            if p == "/api/v3/moviefile":
                mf = w.movies[int(q["movieId"])].get("movieFile")
                return [mf] if mf else []
            if p == "/api/v3/moviefile/bulk":
                for f in b:
                    mv = next(x for x in w.movies.values() if x.get("movieFile", {}).get("id") == f["id"])
                    mv["movieFile"].update({k: f[k] for k in ("quality", "languages", "releaseGroup", "sceneName") if f.get(k)})
                return {}
            if x := re.fullmatch(r"/api/v3/moviefile/(\d+)", p):
                mv = next(v for v in w.movies.values() if v.get("movieFile", {}).get("id") == int(x[1]))
                f = mv.pop("movieFile")
                mv["monitored"] = False         # as when "unmonitor deleted movies" is on
                w.deleted.append(f["path"])
                for s in sidecars.find(f["path"]):
                    os.remove(s["path"])
                os.remove(f["path"])
                return {}
            if p == "/api/v3/command" and m == "POST":
                if b["name"] == "RescanMovie":
                    w.rescan(w.movies[b["movieId"]])
                elif b["name"] == "RenameFiles":
                    mf = w.movies[b["movieId"]]["movieFile"]
                    new = w.renames.pop(b["movieId"])
                    os.replace(mf["path"], new)
                    mf["path"] = new
                else:
                    w.searches.append(b)
                return {"id": 1, "status": "completed", "name": b["name"]}
            if p == "/api/v3/command":
                return []
            if p == "/api/v3/config/naming":
                return {"renameMovies": w.renaming}
            if p == "/api/v3/rename":
                i = int(q["movieId"])
                return [{"movieFileId": w.movies[i]["movieFile"]["id"], "newPath": w.renames[i]}] if i in w.renames else []
            if p == "/api/v3/release" and m == "POST":
                w.grabbed.append(b)
                return {}
            if p == "/api/v3/release":
                return w.releases
            if p == "/api/v3/queue":
                return {"records": w.queue}
            if p == "/api/v3/history/movie":
                return w.history
            if x := re.fullmatch(r"/api/v3/history/failed/(\d+)", p):
                w.failed.append(int(x[1]))
                return {}
            return None, 404

        def sonarr(self, m, p, q, b):
            w = world
            if p == "/api/v3/series":
                for s in w.series.values():
                    es = w.episodes[s["id"]]
                    s["statistics"] = {"episodeFileCount": len(es), "sizeOnDisk": sum(e["size"] for e in es)}
                return list(w.series.values())
            if x := re.fullmatch(r"/api/v3/series/(\d+)", p):
                return w.series[int(x[1])]
            if p == "/api/v3/episodefile":
                return [{"id": e["id"], "path": e["path"], "size": e["size"], "seasonNumber": 1, "dateAdded": "2020-01-01T00:00:00Z", "releaseGroup": "G",
                         "languages": [{"name": "English"}], "quality": {"quality": {"name": "x"}}} for e in w.episodes[int(q["seriesId"])] if not e.get("gone")]
            if x := re.fullmatch(r"/api/v3/episodefile/(\d+)", p):
                e = next(e for es in w.episodes.values() for e in es if e["id"] == int(x[1]))
                e.update(gone=True, monitored=False)
                w.deleted.append(e["path"])
                os.remove(e["path"])
                return {}
            if p == "/api/v3/episode/monitor":
                for es in w.episodes.values():
                    for e in es:
                        if e["id"] in b["episodeIds"]:
                            e["monitored"] = b["monitored"]
                return {}
            if p == "/api/v3/release":
                return w.releases
            if p == "/api/v3/history":
                return {"records": w.history}
            if x := re.fullmatch(r"/api/v3/history/failed/(\d+)", p):
                w.failed.append(int(x[1]))
                return {}
            if p == "/api/v3/episode":
                return [{"id": e["id"], "episodeFileId": e["id"], "episodeNumber": e["n"], "seasonNumber": 1, "title": f"Part {e['n']}", "monitored": e.get("monitored", True),
                         "runtime": 20} for e in w.episodes[int(q["seriesId"])]]
            if p == "/api/v3/queue":
                return {"records": []}
            if p == "/api/v3/command" and m == "GET":
                return []
            if p == "/api/v3/command":
                w.searches.append(b)
                for es in w.episodes.values():
                    for e in es:
                        e["size"] = 0 if e.get("gone") else os.path.getsize(e["path"])
                return {"id": 1, "status": "completed", "name": b["name"]}
            if p == "/api/v3/notification":
                return w.hooks
            if p == "/api/v3/config/mediamanagement":
                return {"recycleBin": ""}
            if p == "/api/v3/config/naming":
                return {"renameEpisodes": True}
            if p == "/api/v3/rename":
                return []
            return None, 404

        def bazarr(self, m, p, q, b):
            w = world
            if p == "/api/system/status":
                return {"data": {"bazarr_version": "fake"}}
            if p == "/api/system/settings":
                return {"general": {"minimum_score_movie": w.profile_min, "minimum_score": 90, "enabled_providers": ["embeddedsubtitles"], **w.bz_general}}
            if p == "/api/system/languages/profiles":
                return [{"profileId": 1, "items": [{"language": "sv", "forced": "False"}, {"language": "en", "forced": "False"}]}]
            if p == "/api/series" and m == "GET":
                return {"data": [{"sonarrSeriesId": i, "profileId": 1} for i in w.series]}
            if p == "/api/system/jobs":
                return {"data": []}
            if p == "/api/movies" and m == "GET":
                if "radarrid[]" not in q:
                    return {"data": [{"radarrId": i, "subtitles": w.bz_subs("movie", i)[1]} for i in w.movies]}
                i = int(q["radarrid[]"])
                return {"data": [{"radarrId": i, "subtitles": w.bz_subs("movie", i)[1]}] if i in w.movies else []}
            if p == "/api/episodes" and m == "GET":
                if "seriesid[]" in q:
                    return {"data": [{"sonarrEpisodeId": e["id"], "subtitles": w.bz_subs("episode", e["id"])[1]} for e in w.episodes[int(q["seriesid[]"])]]}
                return {"data": [{"subtitles": w.bz_subs("episode", int(q["episodeid[]"]))[1]}]}
            if p.endswith("/history"):
                return {"data": list(reversed(w.bz_history)) if "movies" in p else []}
            if p.startswith("/api/webhooks/"):
                return "ok"
            if p in ("/api/movies", "/api/series") and m == "PATCH":
                return None
            if p in ("/api/movies/subtitles", "/api/episodes/subtitles"):
                kind, i = ("movie", int(q["radarrid"])) if "movies" in p else ("episode", int(q["episodeid"]))
                o = next((o for o in w.offers.get(i, []) if o["language"] == q["language"] and o["score"] >= w.profile_min), None)
                if o:
                    Path(sidecars.name_for(w.bz_subs(kind, i)[0], q["language"])).write_text(o["text"], encoding="utf-8")
                return None
            if p == "/api/providers/episodes" and m == "GET":
                return {"data": []}
            if p == "/api/providers/movies" and m == "GET":
                return {"data": [{"provider": "prov", "subtitle": str(k), "url": f"u{k}", "language": o["language"], "score": o["score"], "forced": "False",
                                  "hearing_impaired": "False"} for k, o in enumerate(w.offers.get(int(q["radarrid"]), []))]}
            if p == "/api/providers/movies":
                i = int(b["radarrid"])
                o = w.offers[i][int(b["subtitle"])]
                Path(sidecars.name_for(w.bz_subs("movie", i)[0], o["language"])).write_text(o["text"], encoding="utf-8")
                return None
            if p == "/api/subtitles":
                src = Path(q["path"])
                video = w.bz_subs(q["type"], int(q["id"]))[0]
                if q["action"] == "remove_HI":
                    rows = []
                    for a, z, t in subs.read(src):
                        t = re.sub(r"\[[^\]]*\]|\([^)]*\)|[♪]", "", t)
                        t = "\n".join(re.sub(r"^[A-Z ]{3,}:\s*", "", x).strip() for x in t.split("\n")).strip()
                        if t:
                            rows.append((a, z, t))
                    os.remove(src)
                    Path(sidecars.name_for(video, q["language"])).write_text(make.srt(rows), encoding="utf-8")
                return None
            return None, 404

        def muxarr(self, m, p, q, b):
            w = world
            if p == "/api/conversions":
                return {"items": list(reversed(w.conversions))}
            if p == "/api/webhook":
                f = (b.get("movieFile") or b.get("episodeFile"))["path"]
                if w.muxarr_clears_title:
                    subprocess.run(["mkvpropedit", "-q", f, "--edit", "info", "--delete", "title"], check=True)
                w.conversions.append({"id": len(w.conversions) + 1, "state": "Completed", "filePath": f, "name": Path(f).stem})
                return "Accepted"
            return None, 404

        def lingarr(self, m, p, q, b):
            w = world
            if p == "/api/TranslationService":
                return [{"id": 1, "provider": "localai", "name": "Local AI", "position": 0}]
            if p == "/api/Setting/multiple/get":
                return {k: w.lingarr_options.get(k, "false") for k in b}
            if p == "/api/Translate/content":
                w.translated.append(b)
                if w.lingarr_answer == "down":
                    return {"Error": "the AI doesn't answer"}, 500
                pairs, out = dict(x.split("|") for x in make.PAIRS), []
                for x in b["lines"]:
                    t = x["line"]
                    for en, sv in pairs.items():
                        t = t.replace(en, sv)
                    if w.lingarr_answer:
                        t = w.lingarr_answer(x["position"], x["line"], t, len(w.translated))
                    if t is not None:
                        out.append({"position": x["position"], "line": t})
                return out
            return None, 404

        def plex(self, m, p, q, b):
            w = world
            wrap = lambda rows: {"MediaContainer": {"Metadata": rows, "size": len(rows), "totalSize": len(rows)}}  # noqa: E731
            if p == "/identity":
                return {"MediaContainer": {"version": "fake"}}
            if p == "/library/sections":
                return {"MediaContainer": {"Directory": [{"key": "1", "type": "movie", "title": "Films"}]}}
            if p == "/library/sections/1/all":
                rows = list(w.plex.values())
                return wrap(rows if q["X-Plex-Container-Start"] == "0" else [])
            if p == "/status/sessions":
                return wrap([{"Media": [{"Part": [{"file": f}]}]} for f in w.playing])
            if x := re.fullmatch(r"/library/metadata/(\d+)/matches", p):
                hit = w.plex_db.get(q["title"])
                return {"MediaContainer": {"SearchResult": [hit] if hit else []}}
            if x := re.fullmatch(r"/library/metadata/(\d+)/match", p):
                it = w.plex[x[1]]
                it.update(guid=q["guid"], title=q["name"], year=int(q.get("year", 0)), Guid=next(
                    (v["Guid"] for v in w.plex_db.values() if v["guid"] == q["guid"]), [{"id": "tmdb://1"}]))
                return None
            if x := re.fullmatch(r"/library/metadata/(\d+)", p):
                return wrap([w.plex[x[1]]])
            return None

    s = ThreadingHTTPServer(("127.0.0.1", port), H)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    time.sleep(0.05)
    return s, f"http://127.0.0.1:{s.server_port}"

"""Radarr, Sonarr, Bazarr, Muxarr and Plex, through their own APIs."""
import re
import time

import httpx

from . import settings


class Problem(Exception):
    pass


class Client:
    name = ""
    header = "X-Api-Key"

    def __init__(self, url, key):
        self.url, self.key = url.rstrip("/"), key
        self.http = httpx.Client(timeout=60, headers={"Accept": "application/json", **({self.header: key} if key else {})}, trust_env=False)

    def call(self, method, path, timeout=60, **kw):
        try:
            r = self.http.request(method, self.url + path, timeout=timeout, **kw)
        except httpx.HTTPError as e:
            raise Problem(f"{self.name.capitalize()} doesn't answer ({type(e).__name__})") from e
        if r.status_code in (401, 403):
            raise Problem(f"{self.name.capitalize()} says the key is wrong")
        if r.status_code >= 400:
            raise Problem(f"{self.name.capitalize()} answered {r.status_code}: {re.sub(r'<[^>]+>', ' ', r.text)[:200].strip()}")
        if not r.content:
            return None
        try:
            return r.json()
        except ValueError:
            return r.text

    def get(self, path, **params):
        return self.call("GET", path, params=params)


class Arr(Client):
    def test(self):
        return self.get("/api/v3/system/status")["version"]

    def command(self, name, wait=120, **body):
        """Run a command and wait for it to finish."""
        c = self.call("POST", "/api/v3/command", json={"name": name, **body})
        end = time.time() + wait
        while c["status"] in ("queued", "started") and time.time() < end:
            time.sleep(1)
            c = self.get(f"/api/v3/command/{c['id']}")
        return c["status"] == "completed"

    def fetching(self) -> set[int]:
        """Films or episodes with a download on its way. Asked at most every five minutes."""
        at, ids = getattr(self, "_queue", (0, set()))
        if time.time() - at > 300:
            key = "movieId" if self.name == "radarr" else "episodeId"
            ids = {r.get(key) for r in self.get("/api/v3/queue", pageSize=1000)["records"]}
            self._queue = (time.time(), ids)
        return ids

    def webhook(self, url):
        """Add Curatorr as a webhook, or update the one that is there."""
        schema = next(s for s in self.get("/api/v3/notification/schema") if s["implementation"] == "Webhook")
        old = next((n for n in self.get("/api/v3/notification") if n["name"] == "Curatorr"), None)
        body = {**schema, "name": "Curatorr", **({"id": old["id"]} if old else {})}
        for k in list(body):
            if k.startswith("on") and isinstance(body[k], bool):
                body[k] = False
        for k in ("onDownload", "onUpgrade", "onRename", "onMovieFileDelete", "onEpisodeFileDelete"):
            if k in body:
                body[k] = True
        for f in body["fields"]:
            if f["name"] == "url":
                f["value"] = url
            if f["name"] == "method":
                f["value"] = 1
        self.call("PUT" if old else "POST", f"/api/v3/notification{'/' + str(old['id']) if old else ''}", json=body)


class Radarr(Arr):
    name = "radarr"

    def movies(self):
        return self.call("GET", "/api/v3/movie", timeout=180)

    def movie(self, id_):
        return self.get(f"/api/v3/movie/{id_}")


class Sonarr(Arr):
    name = "sonarr"

    def series(self):
        return self.call("GET", "/api/v3/series", timeout=180)

    def files(self, series_id):
        return self.call("GET", "/api/v3/episodefile", params={"seriesId": series_id}, timeout=120)

    def episodes(self, series_id):
        return self.call("GET", "/api/v3/episode", params={"seriesId": series_id}, timeout=120)


class Bazarr(Client):
    name = "bazarr"
    header = "X-API-KEY"

    def test(self):
        return self.get("/api/system/status")["data"]["bazarr_version"]

    def ids(self, kind, id_):
        return {"radarrid": id_} if kind == "movie" else {"episodeid": id_}

    def record(self, kind, id_):
        rows = self.get("/api/movies", **{"radarrid[]": id_})["data"] if kind == "movie" \
            else self.get("/api/episodes", **{"episodeid[]": id_})["data"]
        return rows[0] if rows else None

    def look(self, kind, title_id, file_id, episode_ids=()):
        """Have Bazarr look at one film or episode again, new file or not. Its series scan reads every episode of the series,
        so episodes go through the hook that Sonarr itself uses. The hook also searches for what is missing."""
        if kind == "movie":
            try:
                self.call("POST", "/api/webhooks/radarr", json={"eventType": "Download", "movie": {"id": title_id}, "movieFile": {"id": file_id}}, timeout=300)
            except Problem:
                pass            # older Bazarr has no hooks
            return self.call("PATCH", "/api/movies", params={"radarrid": title_id, "action": "scan-disk"}, timeout=180)
        try:
            return self.call("POST", "/api/webhooks/sonarr", json={"eventType": "Download", "episodes": [{"id": e} for e in list(episode_ids)[:1]],
                                                                   "episodeFiles": [{"id": file_id}]}, timeout=300)
        except Problem:
            return self.call("PATCH", "/api/series", params={"seriesid": title_id, "action": "scan-disk"}, timeout=600)

    def scan(self, movie_id):
        return self.call("PATCH", "/api/movies", params={"radarrid": movie_id, "action": "scan-disk"}, timeout=180)

    def history(self, kind, n=100):
        """[(key, id of film or episode, language)] of what Bazarr did lately, newest first."""
        rows = self.get(f"/api/{'movies' if kind == 'movie' else 'episodes'}/history", start=0, length=n)["data"]
        ident = "radarrId" if kind == "movie" else "sonarrEpisodeId"
        return [(f"{kind}:{r.get(ident)}:{r.get('parsed_timestamp')}:{r.get('subs_id')}", r.get(ident), ((r.get("language") or {}).get("code2") or "").split(":")[0])
                for r in rows]

    def search(self, kind, id_, lang, series_id=None):
        p = {"language": lang, "forced": "False", "hi": "False"}
        if kind == "movie":
            return self.call("PATCH", "/api/movies/subtitles", params={"radarrid": id_, **p}, timeout=300)
        return self.call("PATCH", "/api/episodes/subtitles", params={"seriesid": series_id, "episodeid": id_, **p}, timeout=300)

    def candidates(self, kind, id_):
        return self.call("GET", f"/api/providers/{'movies' if kind == 'movie' else 'episodes'}",
                         params=self.ids(kind, id_), timeout=420)["data"]

    def download(self, kind, id_, cand, series_id=None):
        p = {**self.ids(kind, id_), "hi": str(cand.get("hearing_impaired", "False")), "forced": "False", "original_format": "False",
             "provider": cand["provider"], "subtitle": cand["subtitle"]}
        if kind != "movie":
            p["seriesid"] = series_id
        return self.call("POST", f"/api/providers/{'movies' if kind == 'movie' else 'episodes'}", data=p, timeout=300)

    def tool(self, action, kind, id_, lang, path, **extra):
        """Bazarr's own subtitle tools: remove_HI, OCR_fixes, common, translate, …"""
        return self.call("PATCH", "/api/subtitles", params={
            "action": action, "language": lang, "path": path, "type": kind, "id": id_, **extra}, timeout=900)

    def minimum(self, kind):
        g = self.get("/api/system/settings")["general"]
        return int(g["minimum_score_movie" if kind == "movie" else "minimum_score"])

    def everything(self):
        """{film id: {languages with an ordinary subtitle file}}, from Bazarr's own database."""
        return {r["radarrId"]: self.ordinary(r) for r in self.call("GET", "/api/movies", timeout=180)["data"]}

    def episodes(self, series_id):
        return {r["sonarrEpisodeId"]: self.ordinary(r) for r in self.call("GET", "/api/episodes", params={"seriesid[]": series_id}, timeout=120)["data"]}

    @staticmethod
    def ordinary(r):
        return {(x.get("code2") or "").split(":")[0] for x in r.get("subtitles") or [] if x.get("path") and not x.get("forced") and not x.get("hi")}

    def busy(self, title=""):
        """Jobs that may be about this title. A nightly search through the whole library is nothing to wait for."""
        try:
            jobs = [j for s in ("pending", "running") for j in self.get("/api/system/jobs", status=s)["data"]]
            return [j for j in jobs if not title or title in (j.get("job_name") or "") or (j.get("job_name") or "").startswith(("Searching", "Manually", "Translat"))]
        except Problem:
            return []   # older versions have no job list


class Muxarr(Client):
    name = "muxarr"

    def test(self):
        self.get("/api/conversions", pageSize=1)
        return "connected"

    def conversions(self, n=100):
        return self.get("/api/conversions", pageSize=n)["items"]

    def active(self, filename):
        for c in self.conversions():
            if c["state"] in ("New", "Processing") and (c.get("filePath") or "").rsplit("/", 1)[-1] == filename:
                return c
        return None

    def take(self, payload):
        return self.call("POST", "/api/webhook", params={"apikey": self.key}, json=payload)


class Lingarr(Client):
    name = "lingarr"

    def call(self, method, path, timeout=60, **kw):
        try:
            return super().call(method, path, timeout, **kw)
        except Problem as e:
            if "key is wrong" in str(e) and not self.key:
                raise Problem("Lingarr wants its API key, or its first setup isn't finished") from e
            raise

    def services(self) -> list[str]:
        """The translators in the order they are tried, by name. Their settings hold keys, and are never asked for."""
        return [x.get("name") or x.get("provider") for x in self.get("/api/TranslationService")]

    def test(self):
        names = self.services()
        return names[0] if names else "connected, no translator yet"

    def options(self, *keys) -> dict:
        return self.call("POST", "/api/Setting/multiple/get", json=list(keys)) or {}

    def translate(self, kind, arr_id, title, src, dst, lines) -> list[dict]:
        """Words in, words out. The same question again gives the finished answer, without translating twice."""
        try:
            got = self.call("POST", "/api/Translate/content", timeout=3600, json={
                "arrMediaId": arr_id or 0, "title": title, "sourceLanguage": src, "targetLanguage": dst,
                "mediaType": "Movie" if kind == "movie" else "Episode", "lines": lines})
        except Problem as e:
            if "answered 409" in str(e):
                raise Problem("Lingarr is still busy with this one since before") from e
            raise
        if not isinstance(got, list):
            raise Problem("Lingarr gave no translation back")
        return got


class Plex(Client):
    name = "plex"
    header = "X-Plex-Token"

    def test(self):
        self.get("/library/sections")
        return self.get("/identity")["MediaContainer"]["version"]

    def sections(self):
        return [s for s in self.get("/library/sections")["MediaContainer"].get("Directory", []) if s["type"] in ("movie", "show")]

    def items(self, section, type_=None):
        start, rows = 0, []
        while True:
            p = {"includeGuids": 1, "X-Plex-Container-Start": start, "X-Plex-Container-Size": 500}
            if type_:
                p["type"] = type_
            mc = self.call("GET", f"/library/sections/{section}/all", params=p, timeout=180)["MediaContainer"]
            got = mc.get("Metadata", []) or []
            rows += got
            start += len(got)
            if not got or start >= mc.get("totalSize", mc.get("size", 0)):
                return rows

    def item(self, key):
        rows = self.get(f"/library/metadata/{key}", includeGuids=1)["MediaContainer"].get("Metadata", [])
        return rows[0] if rows else None

    def matches(self, key, title):
        d = self.call("GET", f"/library/metadata/{key}/matches", params={"manual": 1, "title": title}, timeout=90)
        return (d or {}).get("MediaContainer", {}).get("SearchResult", []) or []

    def match(self, key, guid, name, year=None):
        self.call("PUT", f"/library/metadata/{key}/match", params={"guid": guid, "name": name, **({"year": year} if year else {})})

    def analyze(self, key):
        self.call("PUT", f"/library/metadata/{key}/analyze", timeout=300)

    def scan(self, section, folder):
        self.call("GET", f"/library/sections/{section}/refresh", params={"path": folder})

    def playing(self):
        rows = self.get("/status/sessions")["MediaContainer"].get("Metadata", []) or []
        return {p["file"].rsplit("/", 1)[-1] for r in rows for m in r.get("Media", []) for p in m.get("Part", []) if p.get("file")}


KINDS = {"radarr": Radarr, "sonarr": Sonarr, "bazarr": Bazarr, "muxarr": Muxarr, "lingarr": Lingarr, "plex": Plex}
_cache: dict = {}


def client(name):
    """The client for a program, or None when it isn't connected."""
    c = settings.connections().get(name)
    if not c or not c["url"]:
        return None
    key = (name, c["url"], c["key"])
    if key not in _cache:
        _cache[key] = KINDS[name](c["url"], c["key"])
    return _cache[key]


def arr_for(kind):
    return client("radarr" if kind == "movie" else "sonarr")

"""The finished image together with the real Radarr, Sonarr, Bazarr and Muxarr, on a public domain film's name and generated video.

    python tests/real/run.py curatorr:test      needs docker, ffmpeg and mkvtoolnix
"""
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).parents[2]))
from curatorr import facts, subs  # noqa: E402
from tests import make  # noqa: E402
from tests.real import lab  # noqa: E402

LAB = Path(os.environ.get("LAB", "/tmp/lab"))
IMAGE = sys.argv[1] if len(sys.argv) > 1 else "curatorr:test"
KEY = "0123456789abcdef0123456789abcdef"
UID, GID = os.getuid(), os.getgid()
MOVIE = "Night of the Living Dead (1968)"
http = httpx.Client(timeout=120)


def sh(*a, check=True):
    return subprocess.run([str(x) for x in a], check=check, capture_output=True, text=True).stdout


def up(name, image, port, config="/config", env=()):
    (LAB / name).mkdir(parents=True, exist_ok=True)
    for _ in range(5 if "/" in image else 0):          # registries have bad moments
        if subprocess.run(["docker", "pull", "-q", image], capture_output=True).returncode == 0:
            break
        time.sleep(15)
    sh("docker", "run", "-d", "--name", name, "--network", "lab", "--add-host", "host.docker.internal:host-gateway", "-p", f"{port}:{port}", "-e", f"PUID={UID}", "-e", f"PGID={GID}", "-e", "TZ=Etc/UTC",
       *(x for e in env for x in ("-e", e)), "-v", f"{LAB}/{name}:{config}", "-v", f"{LAB}/data:/data", image)


def until(what, fn, seconds=240):
    end, last = time.time() + seconds, None
    while time.time() < end:
        try:
            if r := fn():
                print("ok  ", what, flush=True)
                return r
        except Exception as e:  # noqa: BLE001
            last = e
        time.sleep(2)
    try:
        print("     now", cur("overview").get("now"))
        for r in cur("files")["rows"]:
            print("    ", r["state"].ljust(8), (r.get("name") or r.get("title") or "")[:24].ljust(25), "-", r["reason"])
        for e in cur("events")["rows"][:25]:
            print("    ", e["level"][:7].ljust(8), e["program"].ljust(11), (e["name"] or "")[:14].ljust(15), e["text"], (e["detail"] or {}).get("trace", "") if e["level"] == "error" else "")
    except Exception:  # noqa: BLE001
        pass
    raise SystemExit(f"FAILED {what}: {last}\n" + sh("docker", "logs", "--tail", "60", "curatorr", check=False))


def arr(port, method, path, **kw):
    r = http.request(method, f"http://127.0.0.1:{port}/api/v3/{path}", headers={"X-Api-Key": KEY}, **kw)
    if r.status_code >= 400:
        raise RuntimeError(f"{path}: {r.status_code} {r.text[:600]}")
    return r.json() if r.content else None


def cur(path, body=None):
    r = http.request("GET" if body is None else "POST", f"http://127.0.0.1:8622/api/{path}", headers={"x-curatorr": "1"}, json=body)
    if r.status_code >= 400:
        raise RuntimeError(f"{path}: {r.status_code} {r.text[:400]}")
    return r.json()


def media():
    t = make.timeline(96, seed=3)
    en, sdh, sv = make.cues(t, "en"), make.cues(t, "en", sdh=True), make.cues(t, "sv", loose=True, shift=5)
    m = LAB / "data/movies" / MOVIE / f"{MOVIE}.mp4"
    make.film(m, 96, audio=[("eng", "", ""), ("ger", "", "")], subs=[("eng", "", sdh, "hearing_impaired")], title="ripped.by.somebody")
    m.with_suffix(".sv.srt").write_text(make.srt(sv), encoding="utf-8")            # five seconds late
    t2 = make.timeline(30, seed=4)
    e = LAB / "data/tv/Pioneer One/Season 01/Pioneer One - S01E01.mkv"
    make.film(e, 30, audio=[("eng", "", ""), ("eng", "Commentary", "comment")], subs=[("eng", "", make.cues(t2, "en")), ("swe", "", make.cues(t2, "sv", loose=True))])
    make.film(e.with_name("Pioneer One - S01E02.mkv"), 30, subs=[("eng", "", make.cues(t2, "en", sdh=True), "hearing_impaired"), ("swe", "", make.cues(t2, "sv", loose=True))])
    for x in LAB.glob("data/**/base-*.mkv"):
        x.unlink()
    return m, e, en


FRIDAY = {"ONE": "His.Girl.Friday.1940.720p.BluRay.x264-ONE", "TWO": "His.Girl.Friday.1940.720p.BluRay.x264-TWO",
          "THREE": "His.Girl.Friday.1940.720p.WEB-DL.x264-THREE"}       # a lower quality, so Radarr won't import it over TWO by itself


def downloads():
    """Three releases of another film, as they would lie in the download folder. The first one is broken."""
    t = make.timeline(92, seed=8)
    folder = LAB / "data/torrents"
    folder.mkdir(parents=True)
    for x, seed in (("ONE", 1), ("TWO", 2), ("THREE", 3)):
        p = folder / f"{FRIDAY[x]}.mkv"
        make.film(p, 92, subs=[("eng", f"English {x}", make.cues(t, "en", seed=seed))])
        for b in LAB.glob("data/base-*.mkv"):
            b.unlink()
        make.video.__defaults__[-1].clear()
    one = folder / f"{FRIDAY['ONE']}.mkv"
    data = one.read_bytes()
    one.write_bytes(data[:len(data) // 2])
    return folder


def offer(folder, x):
    lab.OFFERS.append({"title": FRIDAY[x], "path": folder / f"{FRIDAY[x]}.mkv", "size": 4_000_000_000, "imdb": "0032599"})


def torrents(folder):
    """A bad file from a real download is blocked and replaced; a poor one stays until the next is downloaded."""
    (LAB / "qbittorrent/qBittorrent").mkdir(parents=True)
    (LAB / "qbittorrent/qBittorrent/qBittorrent.conf").write_text(
        "[LegalNotice]\nAccepted=true\n[BitTorrent]\nSession\\DefaultSavePath=/data/torrents\nSession\\DHTEnabled=false\n"
        "[Preferences]\nWebUI\\Port=8080\nWebUI\\LocalHostAuth=false\nWebUI\\AuthSubnetWhitelistEnabled=true\nWebUI\\AuthSubnetWhitelist=0.0.0.0/0\n"
        "WebUI\\HostHeaderValidation=false\nWebUI\\CSRFProtection=false\n")
    up("qbittorrent", "lscr.io/linuxserver/qbittorrent:latest", 8080, env=["WEBUI_PORT=8080"])
    until("qBittorrent is up", lambda: http.get("http://127.0.0.1:8080/api/v2/app/version").status_code == 200)
    offer(folder, "ONE")

    def add(what, impl, **values):
        schema = next(x for x in arr(7878, "GET", f"{what}/schema") if x["implementation"] == impl)
        for f in schema["fields"]:
            if f["name"] in values:
                f["value"] = values.pop(f["name"])
        arr(7878, "POST", what, json={**schema, **values, "name": impl})
    until("Radarr has qBittorrent", lambda: add("downloadclient", "QBittorrent", host="qbittorrent", port=8080, enable=True) or True, 60)
    until("Radarr has the indexer", lambda: add("indexer", "Torznab", baseUrl=f"http://host.docker.internal:{lab.PORT}", apiPath="/api", categories=[2000],
                                                enableRss=False, enableAutomaticSearch=True, enableInteractiveSearch=True) or True, 60)
    found = arr(7878, "GET", "movie/lookup", params={"term": "tmdb:3085"})[0]
    cur("settings", {"settle_minutes": 0})
    m = arr(7878, "POST", "movie", json={**found, "qualityProfileId": 1, "rootFolderPath": "/data/movies", "monitored": True, "addOptions": {"searchForMovie": True}})

    def has(x):
        f = arr(7878, "GET", f"movie/{m['id']}").get("movieFile") or {}
        return f if (f.get("sceneName") or "").endswith(x) else None
    first = until("Radarr downloaded the first release", lambda: has("ONE"), 300)
    offer(folder, "TWO")
    until("Curatorr found it broken, and Radarr got the second", lambda: has("TWO"), 400)
    assert arr(7878, "GET", f"movie/{m['id']}")["monitored"], "Radarr stopped monitoring the film when the bad file went"
    blocked = [b["sourceTitle"] for b in arr(7878, "GET", "blocklist", params={"pageSize": 50})["records"]]
    assert any(b.endswith("ONE") for b in blocked), blocked
    two = folder / f"{FRIDAY['TWO']}.mkv"
    before = two.read_bytes()
    here = LAB / "data" / Path(has("TWO")["path"]).relative_to("/data")
    assert os.stat(here).st_ino == os.stat(two).st_ino and os.stat(two).st_nlink == 2, "Radarr made a hard link"

    def row():
        return next((r for r in cur("files?q=His Girl")["rows"]), {})
    until("Curatorr looked at the second one", lambda: row().get("state") not in ("queued", None) and row().get("visited"), 200)
    assert list(here.parent.glob("*.en.srt")), "the English subtitle is ready while the file is seeding"
    assert two.read_bytes() == before and os.stat(two).st_nlink == 2, "a seeding file was touched"
    print("     seeding:", row()["state"], "-", row()["reason"])

    paid = translated(row, here)
    assert two.read_bytes() == before and os.stat(two).st_nlink == 2, "a seeding file was touched"

    offer(folder, "THREE")
    cur(f"file/{row()['id']}/replace", {})
    until("Another copy is on its way, and the old one still here", lambda: "another copy" in (row().get("reason") or "") and here.exists(), 120)
    until("The third release took its place", lambda: has("THREE"), 420)
    assert two.exists() and two.read_bytes() == before
    texts = [e["text"] for e in cur("events?q=His Girl")["rows"]]
    assert any("made room for it" in x for x in texts), texts
    until("The translation followed along to the new file, without a new one", lambda: list(here.parent.glob("*.sv.srt")) and row().get("state") in ("done", "seeding"), 300)
    assert len(lab.ASKED) == paid, (paid, lab.ASKED)
    assert first["id"] != has("THREE")["id"] and arr(7878, "GET", f"movie/{m['id']}")["monitored"]


def lingarr():
    """Lingarr with a model of our own behind it."""
    up("lingarr", "ghcr.io/lingarr-translate/lingarr:latest", 9876, "/app/config", env=[
        "ASPNETCORE_URLS=http://+:9876", "DB_CONNECTION=sqlite", "SERVICE_TYPE=localai", f"LOCAL_AI_ENDPOINT=http://host.docker.internal:{lab.PORT}/v1/chat/completions", "LOCAL_AI_MODEL=lab", "USE_BATCH_TRANSLATION=true",
        "RADARR_URL=http://radarr:7878", f"RADARR_API_KEY={KEY}"])
    api = "http://127.0.0.1:9876/api/"
    until("Lingarr is up", lambda: http.get(api + "Auth/authenticated").status_code == 200)
    r = http.post(api + "Auth/onboarding", json={"enableUserAuth": "false"})
    assert r.status_code == 200, r.text
    key = http.post(api + "Auth/apikey/generate").json()["apiKey"]
    r = http.post(api + "Setting", json={"key": "auth_enabled", "value": "true"})
    assert r.status_code == 200, r.text
    try:
        cur("connection/lingarr", {"url": "http://lingarr:9876", "key": "wrong"})
        raise SystemExit("Lingarr let a wrong key in")
    except RuntimeError as e:
        assert "key is wrong" in str(e), e
    print("     Lingarr:", cur("connection/lingarr", {"url": "http://lingarr:9876", "key": key}))
    for c in cur("check"):
        if c["where"] == "Lingarr":
            print("     check", c["ok"], c["what"])


def translated(row, here):
    cur(f"file/{row()['id']}/translate", {})
    sv = until("Lingarr translated it to Swedish", lambda: next(iter(here.parent.glob("*.sv.srt")), None), 300)
    en = next(here.parent.glob("*.en.srt"))
    a, b = subs.read(sv), subs.read(en)
    assert subs.language(a)[0] == "sv" and [c[:2] for c in a] == [c[:2] for c in b], "same times, other words"
    assert lab.ASKED and max(lab.ASKED) <= 250 and sum(lab.ASKED) == len(b), (lab.ASKED, len(b))
    print("     lines per question:", lab.ASKED)
    return len(lab.ASKED)


def plex():
    """Plex without an account, reachable from the lab only. It doesn't match by itself then, but it searches when asked."""
    sh("docker", "run", "-d", "--name", "plex", "--network", "lab", "-p", "32400:32400", "-e", "TZ=Etc/UTC", "-e", "ALLOWED_NETWORKS=0.0.0.0/0",
       "-e", f"PLEX_UID={UID}", "-e", f"PLEX_GID={GID}", "-v", f"{LAB}/plex:/config", "-v", f"{LAB}/data:/data", "plexinc/pms-docker:latest")
    h = {"Accept": "application/json", "X-Plex-Client-Identifier": "lab", "X-Plex-Product": "lab"}
    url = "http://127.0.0.1:32400"
    until("Plex is up", lambda: http.get(f"{url}/library/sections", headers=h).status_code == 200)
    r = http.post(f"{url}/library/sections", headers=h, params={"name": "Films", "type": "movie", "agent": "tv.plex.agents.movie", "scanner": "Plex Movie",
                                                                 "language": "en-US", "location": "/data/movies"})
    print("     library:", r.status_code)
    items = lambda: http.get(f"{url}/library/sections/1/all", headers=h, params={"includeGuids": 1}).json()["MediaContainer"].get("Metadata", [])  # noqa: E731
    night = until("Plex scanned the films", lambda: next((i for i in items() if "Living Dead" in i["title"]), None), 240)
    key = night["ratingKey"]
    get = lambda: http.get(f"{url}/library/metadata/{key}", headers=h, params={"includeGuids": 1}).json()["MediaContainer"]["Metadata"][0]  # noqa: E731
    find = lambda: http.get(f"{url}/library/metadata/{key}/matches", headers=h, params={"manual": 1, "title": "Night of the Living Dead", "year": 1990}).json()  # noqa: E731
    wrong = until("Plex knows another film with the same name", lambda: next((x for x in find()["MediaContainer"].get("SearchResult", []) if x.get("year") == 1990), None), 180)
    http.put(f"{url}/library/metadata/{key}/match", headers=h, params={"guid": wrong["guid"], "name": wrong["name"], "year": 1990})
    until("Plex has the wrong film", lambda: get().get("year") == 1990 and get().get("Guid"), 120)
    # without a token Plex only answers when it is called by its address, not by a name
    ip = sh("docker", "inspect", "-f", "{{.NetworkSettings.Networks.lab.IPAddress}}", "plex").strip()
    try:
        cur("connection/plex", {"url": f"http://{ip}:32400", "key": ""})
    except RuntimeError:
        print(sh("docker", "exec", "curatorr", "python", "-c", f"import httpx; r=httpx.get('http://{ip}:32400/library/sections'); print(r.status_code, r.text[:300], r.headers)", check=False))
        raise
    cur("do/sync", {})
    cur("do/match", {})
    until("Curatorr gave Plex the right one", lambda: get().get("year") == 1968 and {"id": "tmdb://10331"} in get()["Guid"], 300)
    print("    ", cur("overview")["match"], [e["text"] for e in cur("events")["rows"] if e["program"] == "plex"][:4])


def muxarr_profile():
    """Muxarr has no API for its settings, so its first profile is put in its database."""
    until("Muxarr made its database", lambda: http.get("http://127.0.0.1:8183/health").status_code < 500 and (LAB / "muxarr/muxarr.db").exists())
    time.sleep(3)
    sh("docker", "stop", "muxarr")
    db = sqlite3.connect(LAB / "muxarr/muxarr.db")
    values = {"Name": "lab", "Directories": json.dumps(["/data/movies", "/data/tv"]), "OriginalLanguages": "[]", "ClearVideoTrackNames": 1, "SkipHardlinkedFiles": 1,
              "AudioSettings": json.dumps({"StandardizeTrackNames": True, "TrackNameTemplate": "{language} {codec}"}), "SubtitleSettings": "{}"}
    cols = db.execute("PRAGMA table_info(Profile)").fetchall()
    for _, name, typ, notnull, default, pk in cols:
        if not pk and name not in values and notnull and default is None:
            values[name] = "2026-01-01 00:00:00" if "Date" in name else 0 if typ == "INTEGER" else ""
    db.execute(f"INSERT INTO Profile({','.join(values)}) VALUES({','.join('?' * len(values))})", tuple(values.values()))
    db.execute("UPDATE Config SET Value=? WHERE Id='Webhook'", (json.dumps({"DelaySeconds": 5, "AutoQueue": True, "ApiKey": KEY}),))
    db.commit()
    db.close()
    sh("docker", "start", "muxarr")
    until("Muxarr answers with the key", lambda: http.get("http://127.0.0.1:8183/api/conversions", headers={"X-Api-Key": KEY}).status_code == 200)


def main():
    for n in ("radarr", "sonarr", "bazarr", "muxarr", "curatorr", "qbittorrent", "plex", "lingarr"):
        sh("docker", "rm", "-f", n, check=False)
    sh("docker", "network", "create", "lab", check=False)
    shutil.rmtree(LAB, ignore_errors=True)
    LAB.mkdir(parents=True)
    film, episode, en = media()
    folder = downloads()
    print("ok   films made", flush=True)

    for n, port in (("radarr", 7878), ("sonarr", 8989)):
        (LAB / n).mkdir()
        (LAB / n / "config.xml").write_text(f"<Config><ApiKey>{KEY}</ApiKey><AuthenticationMethod>External</AuthenticationMethod><Port>{port}</Port></Config>")
        up(n, f"lscr.io/linuxserver/{n}:latest", port)
    (LAB / "bazarr/config").mkdir(parents=True)
    (LAB / "bazarr/config/config.yaml").write_text(
        f"auth:\n  apikey: {KEY}\ngeneral:\n  use_radarr: true\n  use_sonarr: true\n  minimum_score_movie: 70\n"
        f"radarr:\n  ip: radarr\n  port: 7878\n  apikey: {KEY}\nsonarr:\n  ip: sonarr\n  port: 8989\n  apikey: {KEY}\n")
    up("muxarr", "ghcr.io/kirovair/muxarr:latest", 8183)

    until("Radarr is up", lambda: arr(7878, "GET", "system/status"))
    until("Sonarr is up", lambda: arr(8989, "GET", "system/status"))
    print("    ", arr(7878, "GET", "system/status")["version"], arr(8989, "GET", "system/status")["version"])
    arr(7878, "POST", "rootfolder", json={"path": "/data/movies"})
    arr(8989, "POST", "rootfolder", json={"path": "/data/tv"})
    found = until("Radarr finds the film", lambda: arr(7878, "GET", "movie/lookup", params={"term": "tmdb:10331"}))[0]
    arr(7878, "POST", "movie", json={**found, "qualityProfileId": 1, "path": f"/data/movies/{MOVIE}", "monitored": True, "addOptions": {"searchForMovie": False}})
    show = until("Sonarr finds the series", lambda: arr(8989, "GET", "series/lookup", params={"term": "tvdb:170551"}))[0]
    arr(8989, "POST", "series", json={**show, "qualityProfileId": 1, "path": "/data/tv/Pioneer One", "monitored": True, "seasonFolder": True,
                                      "addOptions": {"searchForMissingEpisodes": False}})
    movie = until("Radarr has the file", lambda: next((m for m in arr(7878, "GET", "movie") if m.get("movieFile")), None))
    until("Sonarr has the file", lambda: arr(8989, "GET", "episodefile", params={"seriesId": arr(8989, "GET", "series")[0]["id"]}))
    # something to forget: the release and quality of the MP4
    mf = movie["movieFile"]
    q = next(d["quality"] for d in arr(7878, "GET", "qualitydefinition") if d["quality"]["name"] == "Bluray-720p")
    arr(7878, "PUT", "moviefile/bulk", json=[{**mf, "quality": {"quality": q, "revision": {"version": 1, "real": 0, "isRepack": False}}, "releaseGroup": "LABGROUP",
                                              "sceneName": "Night.of.the.Living.Dead.1968.720p.BluRay.x264-LABGROUP"}])
    arr(7878, "PUT", "config/mediamanagement", json={**arr(7878, "GET", "config/mediamanagement"), "autoUnmonitorPreviouslyDownloadedMovies": True})
    arr(7878, "PUT", "config/naming", json={**arr(7878, "GET", "config/naming"), "renameMovies": True,
                                            "standardMovieFormat": "{Movie Title} ({Release Year}) {Quality Full}"})
    arr(7878, "POST", "command", json={"name": "RescanMovie", "movieId": movie["id"]})

    up("bazarr", "lscr.io/linuxserver/bazarr:latest", 6767)
    h = {"X-API-KEY": KEY}
    until("Bazarr is up", lambda: http.get("http://127.0.0.1:6767/api/system/status", headers=h).status_code == 200)
    items = [{"id": i, "language": x, "audio_exclude": "False", "audio_only_include": "False", "hi": "False", "forced": "False"} for i, x in enumerate(("sv", "en"), 1)]
    http.post("http://127.0.0.1:6767/api/system/settings", headers=h, data={
        "languages-enabled": ["en", "sv"], "languages-profiles": json.dumps([{"profileId": 1, "name": "lab", "cutoff": None, "items": items, "mustContain": [],
                                                                               "mustNotContain": [], "originalFormat": None, "tag": None}])}).raise_for_status()
    for t in ("update_movies", "update_series", "sync_episodes"):
        http.post("http://127.0.0.1:6767/api/system/tasks", headers=h, data={"taskid": t})
    until("Bazarr has the film", lambda: http.get("http://127.0.0.1:6767/api/movies", headers=h).json()["data"])
    muxarr_profile()

    up("curatorr", IMAGE, 8622)
    until("Curatorr is up", lambda: cur("health"))
    cur("settings", {"mode": "auto", "window_on": False, "min_age_days": 0, "bazarr_wait_days": 0})
    for n, port in (("radarr", 7878), ("sonarr", 8989), ("bazarr", 6767), ("muxarr", 8183)):
        print("    ", n, cur(f"connection/{n}", {"url": f"http://{n}:{port}", "key": KEY})["version"], flush=True)
    assert cur("webhooks/add", {"base": "http://curatorr:8622"})["done"] == ["radarr", "sonarr"]

    def settled():
        rows = cur("files")["rows"]
        busy = [r for r in rows if r["state"] == "queued"] or cur("overview")["now"]
        return rows if len(rows) == 3 and not busy else None
    rows = until("Curatorr has been through every file", settled, 900)
    for e in reversed(cur("events")["rows"]):
        print("    ", e["level"][:7].ljust(8), e["program"].ljust(11), (e["name"] or "")[:14].ljust(15), e["text"])
    assert {r["state"] for r in rows} == {"done"}, [(r["name"], r["state"], r["reason"]) for r in rows]

    new = film.with_name(f"{MOVIE} Bluray-720p.mkv")           # renamed by Radarr, by Radarr's own format
    f = facts.read(new)
    assert not film.exists() and f["title"] == MOVIE and f["tags"]["TMDB"] == "movie/10331", (f["title"], f["tags"])
    assert [a["language"] for a in f["audio"]] == ["en"] and not f["subtitles"]
    en_srt, sv_srt = (new.with_name(f"{new.stem}.{x}.srt") for x in ("en", "sv"))
    beside = sorted(x.name for x in new.parent.iterdir())
    assert beside == sorted([new.name, en_srt.name, sv_srt.name]), beside
    assert subs.compare(subs.read(sv_srt), en)["verdict"] == "in_sync" and subs.hi_share(subs.read(en_srt)) < 0.015
    m = arr(7878, "GET", f"movie/{movie['id']}")
    assert m["monitored"] and m["movieFile"]["releaseGroup"] == "LABGROUP" and m["movieFile"]["quality"]["quality"]["name"] == "Bluray-720p", m["movieFile"]
    assert m["movieFile"]["sceneName"].endswith("LABGROUP") and m["movieFile"]["path"].endswith(".mkv")
    first, second = sorted(episode.parents[1].rglob("*.mkv"))
    assert len(list(second.parent.glob("*S01E02*.srt"))) == 2 and not facts.read(second)["subtitles"]
    texts = [x["text"] for x in cur("events")["rows"]]
    assert len([x for x in texts if x.startswith("Sonarr read the series again after 2")]) == 1, texts      # once for both
    e = facts.read(first)
    assert e["title"].startswith("Pioneer One - S01E01") and len(e["audio"]) == 1 and not e["subtitles"], (e["title"], e["audio"])

    def muxarr_done():
        c = http.get("http://127.0.0.1:8183/api/conversions", headers={"X-Api-Key": KEY}).json()["items"]
        return len([x for x in c if x["state"] == "Completed"]) >= 3 and c
    until("Muxarr took all three from Curatorr", muxarr_done, 240)
    until("Curatorr noticed", lambda: len([x for x in cur("events?program=muxarr")["rows"] if "completed" in x["text"]]) >= 3, 200)
    f = facts.read(new)
    assert f["title"] == MOVIE and f["audio"][0]["name"], f["audio"]
    assert sorted(x.name for x in new.parent.iterdir()) == beside
    n = cur("events")["rows"][0]["id"]
    cur("do/sync", {})
    time.sleep(60)
    more = [e["text"] for e in cur("events")["rows"] if e["id"] > n]
    assert not [x for x in more if "New file" in x or "Metadata" in x], more
    assert all(r["state"] == "done" for r in cur("files")["rows"])
    for e in cur("events")["rows"][:12]:
        print("    ", e["level"][:7].ljust(8), e["program"].ljust(11), (e["name"] or "")[:14].ljust(15), e["text"])
    for c in cur("check"):
        print("     check", {True: "ok", False: "NO", None: "--"}[c["ok"]], c["where"].ljust(8), c["what"], ("→ " + c["fix"]) if c["fix"] else "")
    print("     status", cur("status"))
    plex()
    lab.serve()
    lingarr()
    torrents(folder)
    print("\nEverything is as it should be.")


if __name__ == "__main__":
    main()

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
    sh("docker", "run", "-d", "--name", name, "--network", "lab", "-p", f"{port}:{port}", "-e", f"PUID={UID}", "-e", f"PGID={GID}", "-e", "TZ=Etc/UTC",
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
    for n in ("radarr", "sonarr", "bazarr", "muxarr", "curatorr"):
        sh("docker", "rm", "-f", n, check=False)
    sh("docker", "network", "create", "lab", check=False)
    shutil.rmtree(LAB, ignore_errors=True)
    LAB.mkdir(parents=True)
    film, episode, en = media()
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
    print("\nEverything is as it should be.")


if __name__ == "__main__":
    main()

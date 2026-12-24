"""Whole visits on real files: the file afterwards is what counts, and that nothing was lost on the way."""
import json
import os
import subprocess
from pathlib import Path

import pytest

from curatorr import db, facts, settings, subs
from tests import make

T = make.timeline(20, seed=1)
EN, SV, SDH = make.cues(T, "en"), make.cues(T, "sv", loose=True), make.cues(T, "en", sdh=True)


def movie(w, id_, name, ext="mkv", lang="English", **kw):
    p = make.film(w.root / f"{name} (2001)" / f"{name} (2001).{ext}", **kw)
    w.add_movie(id_, name, 2001, p, lang)
    return p


def beside(p):
    return sorted(x.name for x in Path(p).parent.iterdir() if x.suffix != ".mkv")


def text(p):
    return subs.read(p)


def errors():
    return [e["text"] for e in db.q("SELECT text FROM event WHERE level='error'")]


def test_everything_in_one_go(world, go):
    """Dub, commentary, both subtitles inside, junk in the metadata: one rewrite and all of it is right."""
    p = movie(world, 1, "Alpha", audio=[("eng", "English", ""), ("ger", "German", ""), ("eng", "Commentary with the director", "comment")],
              subs=[("eng", "English SDH", SDH, "hearing_impaired"), ("eng", "English", EN), ("swe", "", SV), ("ger", "", EN)],
              title="Alpha.2001.1080p-GRP")
    r = go()["Alpha"]
    assert r["state"] == "done", (r["reason"], errors())
    f = facts.read(p)
    assert [(t["language"], t["original"], t["default"]) for t in f["audio"]] == [("en", True, True)]
    assert f["subtitles"] == [] and f["title"] == "Alpha (2001)"
    assert f["tags"] == {"DATE_RELEASED": "2001", "TMDB": "movie/9001", "IMDB": "tt0000001"}
    assert f["video"]["header"]["transfer"] == 1 and f["statistics"]
    assert beside(p) == ["Alpha (2001).en.srt", "Alpha (2001).sv.srt"]
    assert len(text(p.with_suffix(".en.srt"))) == len(EN) and subs.language(text(p.with_suffix(".sv.srt")))[0] == "sv"
    assert db.one("SELECT count(*) n FROM vault")["n"] >= 3
    assert all(json.loads(r["goal"]).values()) and all(json.loads(r["goal"])["subs"].values())


def test_second_round_touches_nothing(world, go):
    p = movie(world, 1, "Alpha", subs=[("eng", "", EN), ("swe", "", SV)])
    go()
    st, n = os.stat(p), db.one("SELECT max(id) n FROM event")["n"]
    calls = len([c for c in world.calls if c[0] == "bazarr"])
    db.run("UPDATE file SET next_at=0")
    go()
    assert os.stat(p) .st_mtime_ns == st.st_mtime_ns and os.stat(p).st_ino == st.st_ino
    assert db.one("SELECT max(id) n FROM event")["n"] == n and len([c for c in world.calls if c[0] == "bazarr"]) == calls


def test_nothing_is_removed_without_swedish(world, go):
    """No Swedish anywhere: everything stays in the file, and next to it."""
    settings.save({"translate": "off"})
    p = movie(world, 1, "Alpha", audio=[("eng", "", ""), ("ger", "", "")], subs=[("eng", "", SDH, "hearing_impaired")])
    r = go()["Alpha"]
    f = facts.read(p)
    assert r["state"] == "waiting" and "Swedish" in r["reason"]
    assert len(f["subtitles"]) == 1 and len(f["audio"]) == 2
    assert beside(p) == ["Alpha (2001).en.srt"]      # English could be made already
    assert subs.hi_share(text(p.with_suffix(".en.srt"))) < 0.01
    assert f["title"] == "Alpha (2001)"               # what is safe to do is done


def test_sdh_then_translate_on_request(world, go):
    p = movie(world, 1, "Alpha", subs=[("eng", "", SDH, "hearing_impaired")])
    r = go()["Alpha"]
    assert r["state"] == "needs" and json.loads(r["actions"]) == ["translate", "wait"]
    assert len(facts.read(p)["subtitles"]) == 1
    settings.save({"translate": "auto"})
    db.run("UPDATE file SET state='queued'")
    r = go()["Alpha"]
    assert r["state"] == "done", r["reason"]
    assert facts.read(p)["subtitles"] == [] and subs.language(text(p.with_suffix(".sv.srt")))[0] == "sv"
    sv, en = text(p.with_suffix(".sv.srt")), text(p.with_suffix(".en.srt"))
    assert [c[:2] for c in sv] == [c[:2] for c in en]        # the very same times


def test_lower_score_is_synced_and_proved(world, go):
    """Below Bazarr's limit: another film's is refused, one that is seven seconds late is synced and kept."""
    other = make.cues(make.timeline(20, seed=77), "sv", loose=True)
    late = make.cues(T, "sv", loose=True, shift=7)
    world.offers[1] = [{"language": "sv", "score": 62, "text": make.srt(other)}, {"language": "sv", "score": 58, "text": make.srt(late)},
                       {"language": "sv", "score": 30, "text": make.srt(SV)}]
    p = movie(world, 1, "Alpha", subs=[("eng", "", EN)])
    r = go()["Alpha"]
    assert r["state"] == "done", (r["reason"], [e["text"] for e in db.q("SELECT text FROM event")])
    got = text(p.with_suffix(".sv.srt"))
    assert subs.compare(got, EN)["verdict"] == "in_sync"
    assert facts.read(p)["subtitles"] == []


def test_wrong_subtitle_from_bazarr_leaves_no_trace(world, go):
    settings.save({"translate": "off"})
    other = make.cues(make.timeline(20, seed=78), "sv", loose=True)
    world.offers[1] = [{"language": "sv", "score": 95, "text": make.srt(other)}]
    p = movie(world, 1, "Alpha", subs=[("eng", "", EN)])
    r = go()["Alpha"]
    assert r["state"] == "waiting" and beside(p) == ["Alpha (2001).en.srt"] and len(facts.read(p)["subtitles"]) == 1


def test_out_of_sync_next_to_the_file(world, go):
    p = movie(world, 1, "Alpha", subs=[("eng", "", EN)])
    p.with_suffix(".sv.srt").write_text(make.srt(make.cues(T, "sv", loose=True, shift=-4)), encoding="utf-8")
    r = go()["Alpha"]
    assert r["state"] == "done", r["reason"]
    assert subs.compare(text(p.with_suffix(".sv.srt")), EN)["verdict"] == "in_sync"


def test_surplus_goes_and_is_kept_in_the_archive(world, go):
    p = movie(world, 1, "Alpha", subs=[("eng", "", EN), ("swe", "", SV)])
    for name, rows in {".en.hi.srt": SDH, ".sv.forced.srt": SV[:9], ".de.srt": EN, ".en.2.srt": EN[:-1]}.items():
        p.with_suffix(name).write_text(make.srt(rows), encoding="utf-8")
    (p.parent / "poster.jpg").write_bytes(b"x")
    go()
    assert beside(p) == ["Alpha (2001).en.srt", "Alpha (2001).sv.srt", "poster.jpg"]
    notes = {r["note"] for r in db.q("SELECT note FROM vault")}
    assert {"Alpha (2001).en.hi.srt", "Alpha (2001).sv.forced.srt", "Alpha (2001).de.srt"} <= notes


def test_mp4_becomes_mkv_and_radarr_keeps_what_it_knew(world, go):
    p = movie(world, 1, "Alpha", ext="mp4", subs=[("eng", "", EN), ("swe", "", SV)])
    r = go()["Alpha"]
    assert r["state"] == "done", (r["reason"], errors())
    mkv = p.with_suffix(".mkv")
    assert mkv.exists() and not p.exists()
    assert beside(mkv) == ["Alpha (2001).en.srt", "Alpha (2001).sv.srt"]        # Radarr deleted them, they came back
    m = world.movies[1]
    assert m["monitored"] and m["movieFile"]["sceneName"].endswith("-GRP") and m["movieFile"]["quality"]["quality"]["name"] == "WEBDL-1080p"
    f = facts.read(mkv)
    assert f["title"] == "Alpha (2001)" and f["audio"][0]["language"] == "en" and f["audio"][0]["original"]
    assert db.one("SELECT count(*) n FROM file")["n"] == 1


def test_hardlink_is_never_touched(world, go, tmp_path):
    p = movie(world, 1, "Alpha", audio=[("eng", "", ""), ("ger", "", "")], subs=[("eng", "", EN), ("swe", "", SV)])
    seed = world.root / "seed.mkv"
    os.link(p, seed)
    before = seed.read_bytes()
    r = go()["Alpha"]
    assert r["state"] == "seeding" and os.stat(p).st_nlink == 2 and seed.read_bytes() == before
    assert beside(p) == ["Alpha (2001).en.srt", "Alpha (2001).sv.srt"]            # subtitles can be ready meanwhile
    seed.unlink()
    db.run("UPDATE file SET next_at=0")
    r = go()["Alpha"]
    assert r["state"] == "done" and len(facts.read(p)["audio"]) == 1


def test_audio_without_language_and_without_original(world, go):
    a = movie(world, 1, "Alpha", audio=[("und", "", "")], subs=[("eng", "", EN), ("swe", "", SV)])
    b = movie(world, 2, "Beta", lang="Japanese", audio=[("eng", "", ""), ("ger", "", "")], subs=[("eng", "", EN), ("swe", "", SV)])
    c = movie(world, 3, "Gamma", audio=[("und", "", ""), ("und", "", "")], subs=[("eng", "", EN), ("swe", "", SV)])
    r = go()
    assert facts.read(a)["audio"][0]["language"] == "en" and r["Alpha"]["state"] == "done"
    assert len(facts.read(b)["audio"]) == 2 and r["Beta"]["state"] == "done" and "no Japanese audio" in r["Beta"]["flags"]      # listed, not asked
    assert len(facts.read(c)["audio"]) == 2 and r["Gamma"]["state"] == "needs"


def test_swedish_film_needs_no_english(world, go):
    p = movie(world, 1, "Alfa", lang="Swedish", audio=[("swe", "", "")], subs=[("swe", "", make.cues(T, "sv"))])
    r = go()["Alfa"]
    assert r["state"] == "done", r["reason"]
    assert beside(p) == ["Alfa (2001).sv.srt"]


def test_broken_file_is_replaced_by_radarrs_rules(world, go):
    p = movie(world, 1, "Alpha", subs=[("eng", "", EN), ("swe", "", SV)])
    p.with_suffix(".sv.srt").write_text(make.srt(SV), encoding="utf-8")
    data = p.read_bytes()
    p.write_bytes(data[:len(data) // 2])
    world.releases = [{"title": "Alpha.2001.1080p.WEB.x264-GRP", "rejections": []},
                      {"title": "Alpha.2001.1080p.WEB.x265-OTHER", "rejections": ["Existing file on disk is of equal or higher preference: WEBDL-1080p"]}]
    world.history = [{"id": 8, "eventType": "downloadFolderImported", "downloadId": "H"}, {"id": 7, "eventType": "grabbed", "downloadId": "H"}]
    r = go()["Alpha"]
    assert world.deleted and world.failed == [7] and world.searches[0]["name"] == "MoviesSearch", r["reason"]
    assert world.movies[1]["monitored"], "still monitored, or Radarr would never upgrade it again"
    assert "Alpha (2001).sv.srt" in {x["note"] for x in db.q("SELECT note FROM vault")}


def test_broken_file_stays_when_there_is_nothing_else(world, go):
    p = movie(world, 1, "Alpha")
    data = p.read_bytes()
    p.write_bytes(data[:len(data) // 2])
    world.releases = [{"title": "Alpha.2001.CAM-X", "rejections": ["Quality CAM is not wanted in profile"]},
                      {"title": "Alpha.2001.WEB-Y", "rejections": ["None of the required indexer flags freeleech where found"]}]
    r = go()["Alpha"]
    assert p.exists() and not world.failed and r["state"] == "needs" and "no other release" in r["reason"]


def test_somebody_is_watching(world, go):
    p = movie(world, 1, "Alpha", subs=[("eng", "", EN), ("swe", "", SV)])
    world.playing = [str(p)]
    r = go()["Alpha"]
    assert r["reason"] == "somebody is watching it" and len(facts.read(p)["subtitles"]) == 2


def test_new_files_wait(world, go):
    from datetime import datetime, timezone
    p = movie(world, 1, "Alpha", subs=[("eng", "", EN), ("swe", "", SV)])
    world.movies[1]["movieFile"]["dateAdded"] = datetime.now(timezone.utc).isoformat()
    r = go()["Alpha"]
    assert "new file" in r["reason"] and len(facts.read(p)["subtitles"]) == 2


def test_preview_changes_nothing(world, go):
    settings.save({"mode": "preview"})
    p = movie(world, 1, "Alpha", audio=[("eng", "", ""), ("ger", "", "")], subs=[("eng", "", SDH, "hearing_impaired")])
    p.with_suffix(".de.srt").write_text(make.srt(EN), encoding="utf-8")
    before = p.read_bytes()
    r = go()["Alpha"]
    assert r["state"] == "planned" and p.read_bytes() == before and beside(p) == ["Alpha (2001).de.srt"]
    assert db.one("SELECT note FROM vault")["note"] == "Alpha (2001).de.srt"        # the only thing it does: a copy in its own archive
    plan = " | ".join(x["what"] for x in json.loads(r["plan"]))
    assert "Remove audio: German" in plan and "Swedish: get one through Bazarr" in plan and "title" in plan
    assert not [c for c in world.calls if c[1] != "GET"]


def test_new_file_that_isnt_right_never_replaces(world, go, monkeypatch):
    from curatorr import rules
    p = movie(world, 1, "Alpha", audio=[("eng", "", ""), ("ger", "", "")], subs=[("eng", "", EN), ("swe", "", SV)])
    q = movie(world, 2, "Beta", audio=[("eng", "", ""), ("ger", "", "")], subs=[("eng", "", EN), ("swe", "", SV)])
    r = movie(world, 3, "Gamma", audio=[("eng", "", ""), ("ger", "", "")], subs=[("eng", "", EN), ("swe", "", SV)])
    was = [x.read_bytes() for x in (p, q, r)]
    monkeypatch.setattr(rules, "check_cut", lambda *a: ["the sound is gone"])
    got = go()
    assert [x.read_bytes() for x in (p, q, r)] == was
    assert settings.get("paused") and got["Gamma"]["state"] == "queued"      # two strikes, and it stops by itself
    assert not [x for x in p.parent.iterdir() if "tmp" in x.name]


def test_muxarr_that_clears_titles_wins_once(world, go):
    world.muxarr_clears_title = True
    p = movie(world, 1, "Alpha", audio=[("eng", "", ""), ("ger", "", "")], subs=[("eng", "", EN), ("swe", "", SV)])
    go()
    db.run("UPDATE file SET state='queued', next_at=0")
    r = go()["Alpha"]
    assert r["state"] == "done" and facts.read(p)["title"] is None and len(world.conversions) == 1
    assert json.loads(r["goal"])["metadata"]


def test_rename_brings_subtitles_along(world, go):
    p = movie(world, 1, "Alpha", audio=[("eng", "", ""), ("ger", "", "")], subs=[("eng", "", EN), ("swe", "", SV)])
    new = str(p.with_name("Alpha (2001) [EN].mkv"))
    world.renames[1] = new
    r = go()["Alpha"]
    assert r["state"] == "done" and r["path"] == new and "Alpha (2001) [EN].sv.srt" in beside(new)


def test_no_rename_when_radarr_doesnt_rename(world, go):
    p = movie(world, 1, "Alpha", audio=[("eng", "", ""), ("ger", "", "")], subs=[("eng", "", EN), ("swe", "", SV)])
    world.renaming, world.renames[1] = False, str(p.with_name("alpha.2001.web-grp.mkv"))
    assert go()["Alpha"]["path"] == str(p) and p.exists()


def test_series(world, go):
    files = [make.film(world.root / "tv" / "Show" / "Season 01" / f"Show S01E0{n}.mkv", subs=[("eng", "", EN), ("swe", "", SV)]) for n in (1, 2)]
    world.add_series(5, "Show", files)
    go()
    assert {r["state"] for r in db.q("SELECT state FROM file")} == {"done"}, errors()
    assert facts.read(files[1])["title"] == "Show - S01E02 - Part 2" and facts.read(files[1])["subtitles"] == []
    assert [x["name"] for x in world.searches] == ["RescanSeries"]             # once for both
    assert len(world.conversions) == 2


def test_replaced_file_gets_its_swedish_back(world, go):
    settings.save({"translate": "off"})
    p = movie(world, 1, "Alpha", subs=[("eng", "", EN), ("swe", "", SV)])
    go()
    for x in p.parent.iterdir():
        x.unlink()
    make.film(p, subs=[("eng", "", make.cues(T, "en", shift=3))])           # another release, three seconds later
    world.movies[1]["movieFile"].update(id=555, size=os.path.getsize(p), sceneName="Alpha.2001-NEW")
    r = go()["Alpha"]
    assert r["state"] == "done", r["reason"]
    assert subs.compare(text(p.with_suffix(".sv.srt")), make.cues(T, "en", shift=3))["verdict"] == "in_sync"


@pytest.mark.skipif(not os.environ.get("CURATORR_SUBCLEANER"), reason="subcleaner isn't here")
def test_ads(world, go):
    p = movie(world, 1, "Alpha", subs=[("eng", "", EN), ("swe", "", SV)])
    rows = [(1, 4, "Advertise your product or brand here\ncontact www.OpenSubtitles.org today"), *EN]
    p.with_suffix(".en.srt").write_text(make.srt(rows), encoding="utf-8")
    go()
    got = text(p.with_suffix(".en.srt"))
    assert len(got) == len(EN) and "OpenSubtitles" not in str(got)


def test_plex_gets_radarrs_film(world, go):
    """Radarr says 2001, Plex picked another film from 2002."""
    p = movie(world, 1, "Alpha", subs=[("eng", "", EN), ("swe", "", SV)])
    world.plex["1"].update(title="Alpha Rising", year=2002, guid="plex://movie/x", Guid=[{"id": "tmdb://77"}])
    world.plex_db["tmdb-9001"] = {"guid": "plex://movie/right", "name": "Alpha", "year": 2002, "Guid": [{"id": "tmdb://9001"}]}
    q = movie(world, 2, "Beta", subs=[("eng", "", EN), ("swe", "", SV)])
    world.plex["2"].update(editionTitle="Director's Cut", Guid=[{"id": "tmdb://78"}])
    world.plex["9"] = {"ratingKey": "9", "title": "Gamma", "editionTitle": "Extended", "Guid": [], "Media": [{"Part": [{"file": "/x/Gamma/Gamma.mkv"}]}]}
    assert p and q
    go()
    assert world.plex["1"]["guid"] == "plex://movie/right"
    states = {r["name"]: json.loads(r["match"])["state"] for r in db.q("SELECT name, match FROM title")}
    assert states == {"Alpha": "ok", "Beta": "leave"} and db.get("only_plex")["n"] == 1


def test_hevc_that_says_unknown(world, go):
    p = movie(world, 1, "Alpha", codec="libx265", subs=[("eng", "", EN), ("swe", "", SV)])
    before = subprocess.run(["ffmpeg", "-v", "error", "-i", p, "-map", "0:v", "-f", "framemd5", "-"], capture_output=True).stdout
    r = go()["Alpha"]
    f = facts.read(p)["video"]
    assert r["state"] == "done", (r["reason"], errors())
    assert (f["transfer"], f["primaries"], f["matrix"]) == ("bt709",) * 3
    after = subprocess.run(["ffmpeg", "-v", "error", "-i", p, "-map", "0:v", "-f", "framemd5", "-"], capture_output=True).stdout
    assert [x.split(b",")[-1] for x in before.splitlines()] == [x.split(b",")[-1] for x in after.splitlines()]     # every picture is the same


def test_hdr10_is_written_down(world, go):
    p = movie(world, 1, "Alpha", codec="libx265", hdr=True, subs=[("eng", "", EN), ("swe", "", SV)])
    r = go()["Alpha"]
    assert r["state"] == "done", (r["reason"], errors())
    v = facts.read(p)["video"]
    assert v["hdr"] == "HDR10" and v["header"]["transfer"] == 16 and v["header"]["max_cll"] == 1000 and v["header"]["max_luminance"] == 1000


def test_approved_subtitle_comes_back_when_bazarr_replaces_it(world, go):
    p = movie(world, 1, "Alpha", subs=[("eng", "", EN), ("swe", "", SV)])
    go()
    from curatorr import loop
    loop.watch_bazarr()
    sv = p.with_suffix(".sv.srt")
    good = sv.read_bytes()
    sv.write_text(make.srt(make.cues(T, "sv", loose=True, seed=9)), encoding="utf-8")
    world.bz_history.append({"radarrId": 1, "parsed_timestamp": "12/24/26 03:00:00", "subs_id": "x", "language": {"code2": "sv"}})
    loop.watch_bazarr()
    assert db.one("SELECT state FROM file")["state"] == "queued"
    assert go()["Alpha"]["state"] == "done" and sv.read_bytes() == good


def test_power_cut_between_two_renames(world, go):
    from curatorr import work
    p = movie(world, 1, "Alpha")
    old = p.with_name("." + p.name + ".curatorr-old")
    os.replace(p, old)
    db.put("swap", {"old": str(old), "src": str(p), "final": str(p)})
    work.finish_swap()
    assert p.exists() and not old.exists() and db.get("swap") is None


def test_picture_subtitles_prove_the_timing(world, go):
    """Only PGS inside. A Swedish and an English file next to it, the Swedish one six seconds late."""
    p = movie(world, 1, "Alpha")
    sup, out = p.parent / "a.sup", p.parent / "b.mkv"
    make.sup(EN, sup)
    subprocess.run(["mkvmerge", "-q", "-o", out, p, "--language", "0:eng", sup], check=True)
    os.replace(out, p)
    sup.unlink()
    world.movies[1]["movieFile"]["size"] = os.path.getsize(p)
    p.with_suffix(".en.srt").write_text(make.srt(EN), encoding="utf-8")
    p.with_suffix(".sv.srt").write_text(make.srt(make.cues(T, "sv", loose=True, shift=6)), encoding="utf-8")
    r = go()["Alpha"]
    assert r["state"] == "done", (r["reason"], errors())
    assert subs.compare(text(p.with_suffix(".sv.srt")), EN)["verdict"] == "in_sync" and not facts.read(p)["subtitles"]


def test_two_files_that_dont_follow_each_other(world, go):
    """Nothing inside, and the sound is a tone that says nothing: Curatorr doesn't choose."""
    p = movie(world, 1, "Alpha")
    p.with_suffix(".en.srt").write_text(make.srt(EN), encoding="utf-8")
    late = make.srt(make.cues(T, "sv", loose=True, shift=6))
    p.with_suffix(".sv.srt").write_text(late, encoding="utf-8")
    p.with_suffix(".en.hi.srt").write_text(make.srt(SDH), encoding="utf-8")
    r = go()["Alpha"]
    assert r["state"] == "needs" and "don't follow each other" in r["reason"]
    assert p.with_suffix(".sv.srt").read_text() == late and p.with_suffix(".en.hi.srt").exists()


def test_the_sound_decides(world, go, tmp_path):
    """Nothing inside, two files that disagree, and somebody really speaks: the late one is found and synced."""
    p = movie(world, 1, "Alpha", voice=make.voice(T, 20, tmp_path / "v.wav"))
    p.with_suffix(".en.srt").write_text(make.srt(EN), encoding="utf-8")
    p.with_suffix(".sv.srt").write_text(make.srt(make.cues(T, "sv", loose=True, shift=6)), encoding="utf-8")
    r = go()["Alpha"]
    assert r["state"] == "done", (r["reason"], errors())
    assert subs.compare(text(p.with_suffix(".sv.srt")), EN)["verdict"] == "in_sync" and text(p.with_suffix(".en.srt")) == subs.parse(make.srt(EN))


def test_one_for_real_while_the_rest_is_in_preview(world, go):
    from curatorr import loop
    settings.save({"mode": "preview"})
    a = movie(world, 1, "Alpha", subs=[("eng", "", EN), ("swe", "", SV)])
    b = movie(world, 2, "Beta", subs=[("eng", "", EN), ("swe", "", SV)])
    go()
    loop._task("visit", (db.one("SELECT f.id FROM file f JOIN title t ON t.id=f.title_id WHERE t.name='Alpha'")["id"], True))
    assert not facts.read(a)["subtitles"] and len(facts.read(b)["subtitles"]) == 2


def hole(p, at=0.5, size=300_000):
    """A few seconds of nonsense in the middle, where a disk or a download went wrong."""
    data = bytearray(p.read_bytes())
    i = int(len(data) * at)
    data[i:i + size] = os.urandom(size)
    p.write_bytes(data)


def test_a_small_damage_is_no_reason_to_throw_a_film_away(world, go):
    p = movie(world, 1, "Alpha", audio=[("eng", "", ""), ("ger", "", "")], subs=[("eng", "", EN), ("swe", "", SV)])
    hole(p)
    was = p.read_bytes()
    world.releases = [{"title": "Alpha.2001.OTHER", "rejections": []}]
    r = go()["Alpha"]
    assert r["state"] == "needs" and "small part" in r["reason"], r["reason"]
    assert p.read_bytes() == was and not world.deleted and not world.failed
    from curatorr import web
    web.act(r["id"], "fine", now=False)
    r = go()["Alpha"]
    assert not world.deleted and len(facts.read(p)["audio"]) == 2 and r["state"] != "needs", r["reason"]      # left as it is, and not asked again


def test_fine_says_yes_to_one_thing_only(world, go):
    from curatorr import web
    p = movie(world, 1, "Alpha")
    p.with_suffix(".en.srt").write_text(make.srt(EN), encoding="utf-8")
    p.with_suffix(".sv.srt").write_text(make.srt(make.cues(T, "sv", loose=True, shift=6)), encoding="utf-8")
    r = go()["Alpha"]
    web.act(r["id"], "fine", now=False)
    r = go()["Alpha"]
    assert r["state"] == "done" and json.loads(r["memo"])["accepted"] == ["follow"]
    data = p.read_bytes()
    p.write_bytes(data[:len(data) // 2])
    db.run("UPDATE file SET state='queued', next_at=0")
    assert go()["Alpha"]["reason"].startswith("broken")


def test_a_poor_file_stays_until_the_other_one_is_here(world, go):
    from curatorr import loop
    p = movie(world, 1, "Alpha", lang="Japanese", audio=[("eng", "", "")], subs=[("eng", "", EN), ("swe", "", SV)])
    world.releases = [{"title": "Alpha.2001.JPN-X", "guid": "g", "indexerId": 4, "releaseWeight": 1, "rejections": ["Existing file on disk meets quality cutoff: x"]}]
    r = go()["Alpha"]
    assert "no Japanese audio" in r["flags"]
    loop._task("replace", (r["id"], json.loads(r["flags"])[0]["text"]))
    assert world.grabbed == [{"guid": "g", "indexerId": 4}] and p.exists() and not world.deleted and not world.failed
    world.queue = [{"movieId": 1, "title": "Alpha.2001.JPN-X", "status": "downloading", "trackedDownloadState": "downloading"}]
    loop.watch_downloads()
    assert p.exists()
    world.queue[0].update(status="completed", trackedDownloadState="importBlocked")
    loop.watch_downloads()
    assert not p.exists() and world.deleted and db.get("swaps_due") == [] and world.movies[1]["monitored"]


def test_a_broken_episode_is_replaced_and_still_monitored(world, go):
    ps = []
    for n in (1, 2):
        ps.append(make.film(world.root / "Show" / "Season 01" / f"Show S01E0{n}.mkv", subs=[("eng", "", EN), ("swe", "", SV)]))
    data = ps[1].read_bytes()
    ps[1].write_bytes(data[:len(data) // 2])
    world.add_series(1, "Show", ps)
    world.releases = [{"title": "Show.S01E02.WEB-X", "rejections": []}]
    world.history = [{"id": 8, "eventType": "downloadFolderImported", "downloadId": "H"}, {"id": 7, "eventType": "grabbed", "downloadId": "H"}]
    go()
    assert world.deleted == [str(ps[1])] and world.failed == [7] and ps[0].exists()
    assert {"name": "EpisodeSearch", "episodeIds": [102]} in world.searches
    assert world.episodes[1][1]["monitored"], "still monitored"


def test_stop_doesnt_start_the_same_file_again(world, go, monkeypatch):
    from curatorr import intake, loop, tools
    movie(world, 1, "Alpha", subs=[("eng", "", EN), ("swe", "", SV)])
    intake.sync()
    tools.stop()
    loop.visit(loop.pick())
    tools.clear_stop()
    assert db.one("SELECT state FROM file")["state"] == "queued" and loop.pick() is None


def test_overview_before_any_disk_is_touched(world):
    from curatorr import intake
    p = movie(world, 1, "Alpha", ext="mp4")
    p.with_suffix(".sv.srt").write_text(make.srt(SV), encoding="utf-8")
    world.movies[1]["movieFile"]["mediaInfo"] = {"audioLanguages": "eng/ger", "subtitles": "eng", "resolution": "1280x720", "videoCodec": "x264"}
    intake.sync()
    g = json.loads(db.one("SELECT goal FROM file")["goal"])
    assert g == {"guess": True, "mkv": False, "audio": False, "clean": False, "subs": {"sv": True, "en": False}}


def test_a_library_that_isnt_chosen_is_left_alone(world, go, monkeypatch):
    from curatorr import clients
    p = movie(world, 1, "Alpha", subs=[("eng", "", EN), ("swe", "", SV)])
    root = str(world.root)
    monkeypatch.setattr(clients.Plex, "sections", lambda self: [
        {"key": "1", "type": "movie", "title": "Films", "Location": [{"path": "/x/films"}]}, {"key": "2", "type": "movie", "title": "Other", "Location": [{"path": root}]}])
    settings.save({"plex_libraries": ["1"]})
    from curatorr import intake
    intake.sync()
    intake.plex_choice()
    assert db.one("SELECT ignored FROM file")["ignored"] == 2
    go()
    assert len(facts.read(p)["subtitles"]) == 2


def test_bazarr_finding_the_missing_one_wakes_the_file(world, go):
    from curatorr import loop
    settings.save({"translate": "off"})
    p = movie(world, 1, "Alpha", subs=[("eng", "", EN)])
    assert go()["Alpha"]["state"] == "waiting"
    loop.watch_bazarr()
    p.with_suffix(".sv.srt").write_text(make.srt(SV), encoding="utf-8")
    world.bz_history.append({"radarrId": 1, "parsed_timestamp": "12/24/26 03:00:00", "subs_id": "x", "language": {"code2": "sv"}})
    loop.watch_bazarr()
    assert go()["Alpha"]["state"] == "done"


def test_keep_waiting_isnt_asked_again(world, go):
    from curatorr import web
    movie(world, 1, "Alpha", subs=[("eng", "", EN)])
    r = go()["Alpha"]
    assert r["state"] == "needs"
    web.act(r["id"], "wait")
    db.run("UPDATE file SET next_at=0")
    assert go()["Alpha"]["state"] == "waiting"

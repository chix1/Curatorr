"""The setup check, the numbers on the front page, and what happens with files that were left as they are."""
from curatorr import check, db, loop, settings, work
from tests import make
from tests.test_web import GO, web  # noqa: F401


TIMES = make.timeline(20)


def film(world, n=1, name="Alpha", **kw):
    p = make.film(world.root / f"{name} (2001)" / f"{name} (2001).mkv", subs=[("eng", "", make.cues(TIMES, "en")), ("swe", "", make.cues(TIMES, "sv"))], **kw)
    return world.add_movie(n, name, 2001, p)


def test_wrong_settings_elsewhere_are_told(world, go):
    film(world)
    go()
    say = {c["what"]: c for c in check.run()}
    assert say["Has no subtitle sites"]["ok"] is False
    assert say["1 of 1 films have no profile with Swedish and English, so nothing is looked for"]["fix"]
    assert say["Doesn't tell Curatorr about new files"]["ok"] is False and say["Saves subtitles next to the film"]["ok"]
    world.bz_general = {"subfolder": "absolute", "single_language": True, "enabled_providers": ["a", "b"]}
    world.hooks = [{"id": 1, "name": "Curatorr"}]
    say = {c["what"]: c["ok"] for c in check.run()}
    assert say["Saves subtitles in another folder than the film"] is False and say["Leaves the language out of the file name"] is False
    assert say["Has 2 subtitle sites"] and say["Tells Curatorr about new files"]


def test_the_check_says_what_does_not_answer(world):
    settings.set_connection("bazarr", "http://127.0.0.1:9", "k")
    assert any(c["where"] == "Bazarr" and c["ok"] is False and "doesn't answer" in c["what"] for c in check.run())


def test_a_file_left_as_it_is_stays_left(world, go):
    film(world)
    go()
    id_ = db.one("SELECT id FROM file")["id"]
    f = db.one("SELECT * FROM file")
    facts = db.js(f["facts"])
    facts["container"] = "avi"          # something the rules would want changed, already looked at and accepted
    db.update("file", id_, state="done", facts=facts)
    loop.recheck()
    assert db.one("SELECT state FROM file")["state"] == "done"
    settings.save({"languages": ["sv"]})
    loop.recheck()
    assert db.one("SELECT state FROM file")["state"] == "queued"


def test_a_new_year_in_radarr_is_a_reason_to_look_again(world, go):
    film(world)
    go()
    db.run("UPDATE file SET state='done'")
    db.run("UPDATE title SET year=2002")
    loop.recheck()
    assert db.one("SELECT state FROM file")["state"] == "queued"


def test_an_interrupted_new_file_is_cleared_away(world):
    t = world.root / ".Alpha.curatorr.tmp"
    t.write_bytes(b"x" * 1000)
    mine = world.root / "Alpha.mkv"
    mine.write_bytes(b"y")
    db.put("unfinished", [str(t), str(world.root / "gone.tmp")])
    work.finish_swap()
    assert not t.exists() and mine.exists() and not db.get("unfinished")


def test_preview_adds_up_and_the_night_too(web, world, go):  # noqa: F811
    film(world, 2, "Beta", audio=[("eng", "", ""), ("ger", "", "")])
    settings.save({"mode": "preview"})
    go()
    o = web.get("/api/overview").json()
    would = {w["what"]: w for w in o["would"]}
    assert would["Other sound tracks removed"]["n"] == 1 and would["Other sound tracks removed"]["size"] > 0, would
    web.post("/api/settings", headers=GO, json={"mode": "auto"})
    go()
    o = web.get("/api/overview").json()
    assert not o["would"] and o["night"]["rewritten"] == 1 and o["night"]["errors"] == 0, o["night"]
    s = web.get("/api/status").json()
    assert s["total"] == 2 and s["waiting"] + s["finished"] + s["needs_you"] == 2
    assert web.get("/api/check").status_code == 200

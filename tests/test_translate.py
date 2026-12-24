"""Translation by Lingarr: what is sent, what is accepted, and what happens when it goes wrong. It costs money, so nothing is sent twice."""
import json

import pytest

from curatorr import check, clients, db, loop, settings, translate
from tests import make
from tests.test_visit import SDH, T, beside, movie, text

EN = make.cues(T, "en")


@pytest.fixture
def film(world):
    settings.save({"translate": "auto"})
    return movie(world, 1, "Alpha", subs=[("eng", "", EN)])


def test_rows():
    assert translate.flat("Where have\nyou been?") == "Where have you been?"
    assert translate.flat("- Where?\n- Here.") == "- Where?\n- Here."
    assert translate.fold("- Var? - Här.", "- Where?\n- Here.") == "- Var?\n- Här."
    two = translate.fold("Det är något jag måste berätta för dig, men inte här och inte nu.")
    assert two.count("\n") == 1 and max(map(len, two.split("\n"))) <= 42
    assert translate.fold("Ja.") == "Ja."


@pytest.mark.parametrize("src, out", [
    ("Where are you going tonight?", ""), ("Where are you going tonight?", "Where are you going tonight?"),
    ("Damn you.", "I'm sorry, but I can't help with that."), ("Hi.", "Hej. " * 20)])
def test_a_line_that_isnt_a_translation(src, out):
    assert translate.bad(src, out)


def test_names_and_short_words_may_stay():
    assert not translate.bad("Anna Karenina!", "Anna Karenina!") and not translate.bad("OK.", "OK.")


def test_only_words_are_sent_in_parts(world, go, film, monkeypatch):
    monkeypatch.setattr(translate, "PART", 40)
    r = go()["Alpha"]
    assert r["state"] == "done", r["reason"]
    assert len(world.translated) > 2 and all(len(x["lines"]) <= 40 for x in world.translated)
    assert set(world.translated[0]["lines"][0]) == {"position", "line"} and world.translated[0]["mediaType"] == "Movie"
    sv = text(film.with_suffix(".sv.srt"))
    assert len(sv) == len(text(film.with_suffix(".en.srt")))
    assert "translated from English by Lingarr" in {x["origin"] for x in db.q("SELECT origin FROM vault")}


def test_a_missing_line_is_asked_for_again(world, go, film):
    world.lingarr_answer = lambda i, src, sv, n: None if i in (5, 6) and n == 1 else sv
    assert go()["Alpha"]["state"] == "done"
    assert [x["position"] for x in world.translated[-1]["lines"]] == [5, 6]


def test_nothing_is_written_when_too_much_is_missing(world, go, film):
    world.lingarr_answer = lambda i, src, sv, n: src if i % 5 == 0 else sv
    r = go()["Alpha"]
    assert r["state"] == "needs" and "weren't translated" in r["reason"] and json.loads(r["actions"]) == ["translate", "wait"]
    assert beside(film) == ["Alpha (2001).en.srt"]


def test_the_rest_isnt_paid_for_when_the_first_part_fails(world, go, film, monkeypatch):
    monkeypatch.setattr(translate, "PART", 40)
    world.lingarr_answer = lambda i, src, sv, n: "I'm sorry, I can't help with that."
    assert go()["Alpha"]["state"] == "needs" and len(world.translated) == 1


def test_wrong_language_isnt_used(world, go, film):
    world.lingarr_answer = lambda i, src, sv, n: "Wo warst du denn die ganze Nacht, ich habe auf dich gewartet?"
    r = go()["Alpha"]
    assert r["state"] == "needs" and "isn't usable" in r["reason"] and beside(film) == ["Alpha (2001).en.srt"]


def test_finished_parts_survive_when_lingarr_goes_down(world, go, film, monkeypatch):
    monkeypatch.setattr(translate, "PART", 40)
    real = clients.Lingarr.translate

    def once(self, *a):
        if len(world.translated) == 2:
            world.lingarr_answer = "down"
        return real(self, *a)
    monkeypatch.setattr(clients.Lingarr, "translate", once)
    r = go()["Alpha"]
    assert r["state"] == "waiting" and "500" in r["reason"]
    sent = {x["position"] for b in world.translated[:2] for x in b["lines"]}
    world.lingarr_answer, before = None, len(world.translated)
    monkeypatch.setattr(clients.Lingarr, "translate", real)
    db.run("UPDATE file SET next_at=0")
    assert go()["Alpha"]["state"] == "done"
    again = {x["position"] for b in world.translated[before:] for x in b["lines"]}
    assert sent and again and not sent & again


def test_at_most_so_many_a_day_by_itself(world, go):
    settings.save({"translate": "auto", "translations_per_day": 1})
    for n, name in ((1, "Alpha"), (2, "Beta")):
        movie(world, n, name, subs=[("eng", "", EN)])
    r = go()
    assert sorted(x["state"] for x in r.values()) == ["done", "waiting"]
    assert any("Enough translations" in (x["reason"] or "") for x in r.values())


def test_a_yes_by_hand_while_the_rest_is_in_preview(world, go):
    from curatorr.web import act
    p = movie(world, 1, "Alpha", subs=[("eng", "", SDH, "hearing_impaired")])
    settings.save({"mode": "preview"})
    f = go()["Alpha"]
    loop._task("visit", (f["id"], True))
    assert go()["Alpha"]["state"] == "needs" and not world.translated
    act(f["id"], "translate")
    loop._task(*loop._tasks.pop())
    r = go()["Alpha"]
    assert r["state"] == "done" and (p.parent / "Alpha (2001).sv.srt").exists(), r["reason"]


def test_without_lingarr_it_waits_and_says_why(world, go, film):
    settings.set_connection("lingarr", "", "")
    r = go()["Alpha"]
    assert r["state"] == "waiting" and "Lingarr isn't connected" in r["reason"]


def test_the_setup_check(world):
    say = {c["what"]: c["ok"] for c in check.run() if c["where"] == "Lingarr"}
    assert say["Translates with Local AI"] and say["Translates many lines together"]
    world.lingarr_options = {"automation_enabled": "true"}
    assert sum(c["ok"] is False for c in check.run() if c["where"] == "Lingarr") == 2

"""The judge of subtitles: what counts as good, and above all what doesn't."""
from pathlib import Path

import pytest

from curatorr import subs
from tests import make

T = make.timeline(20, seed=1)
REF = make.cues(T, "en", sdh=True)


def j(rows, lang="sv", ref=REF, dur=1200):
    return subs.judge(rows, lang, dur, ref)


@pytest.mark.parametrize("seed", range(8))
def test_other_translator_is_in_sync(seed):
    t = make.timeline(20 + 10 * (seed % 3), seed=seed)
    r = subs.judge(make.cues(t, "sv", loose=True, seed=seed), "sv", None, make.cues(t, "en", sdh=True))
    assert r["problems"] == [], r


DREAM = {x: subs.parse((Path(__file__).parent / f"data/elephants_dream.{x}.vtt").read_text(encoding="utf-8")) for x in ("en", "sv", "ru", "ja")}


@pytest.mark.parametrize("a", DREAM)
@pytest.mark.parametrize("b", DREAM)
def test_real_translations_fit_each_other(a, b):
    """Four people's subtitles of the same film. They start their lines up to 0.6 s apart, and all of them are right."""
    assert subs.compare(DREAM[a], DREAM[b])["verdict"] == "in_sync"
    late = [(x + 2.5, y + 2.5, t) for x, y, t in DREAM[a]]
    assert subs.compare(late, DREAM[b])["verdict"] == "shifted"


def test_real_language():
    assert {x: subs.language(DREAM[x])[0] for x in DREAM} == {x: x for x in DREAM}


@pytest.mark.parametrize("shift", [-40, -6, -1.5, 1.2, 3, 25, 90])
def test_shifted(shift):
    assert j(make.cues(T, "sv", loose=True, shift=shift))["problems"][:1] == ["out of sync"] or \
        "runs past the end of the film" in j(make.cues(T, "sv", loose=True, shift=shift))["problems"]


@pytest.mark.parametrize("scale", [25 / 23.976, 23.976 / 25, 24 / 23.976])
def test_other_framerate_is_never_in_sync(scale):
    t = make.timeline(60, seed=4)
    r = subs.compare(make.cues(t, "sv", loose=True, scale=scale), make.cues(t, "en"))
    assert r["verdict"] in ("drifts", "different", "shifted"), r


@pytest.mark.parametrize("seed", range(10, 20))
def test_another_film_is_different(seed):
    r = j(make.cues(make.timeline(20, seed=seed), "sv", loose=True))
    assert "doesn't belong to this version" in r["problems"], r


def test_another_cut():
    """A scene is missing in the middle: the second half is off. It must not pass."""
    t = make.timeline(60, seed=5)
    late = [(a + (45 if a > 1700 else 0), b + (45 if a > 1700 else 0), n) for a, b, n in t]
    assert subs.compare(make.cues(late, "sv", loose=True), make.cues(t, "en"))["verdict"] != "in_sync"


def test_half_a_subtitle():
    rows = make.cues(T, "sv", loose=True)
    assert j(rows[:len(rows) // 3])["problems"]


def test_wrong_language():
    assert "text is English, not Swedish" in j(make.cues(T, "en"))["problems"]


def test_sdh_is_seen():
    assert "SDH" in subs.judge(REF, "en", 1200)["problems"]
    assert subs.role(REF) == "sdh"
    assert subs.role(make.cues(T, "en")) == "regular"


def test_forced():
    f = make.cues(T, "en", forced=True)
    assert subs.role(f, {}, [len(T)]) == "forced"
    assert subs.role(make.cues(T, "en"), {"name": "Forced"}) == "forced"


def test_broken_characters():
    rows = [(a, b, t.replace("å", "Ã¥").replace("ä", "Ã¤")) for a, b, t in make.cues(T, "sv")]
    assert "broken characters" in j(rows)["problems"]


def test_too_few_lines_never_pass_as_proof():
    assert subs.compare(make.cues(T, "sv")[:6], REF)["verdict"] == "unclear"


def test_reading():
    raw = "\ufeff1\r\n00:00:01,000 --> 00:00:02,500\r\n<i>Hej</i>\r\n\r\n2\r\n00:00:03.000 --> 00:00:04.000\r\nDå så\r\n"
    assert subs.parse(raw) == [(1.0, 2.5, "Hej"), (3.0, 4.0, "Då så")]
    assert subs.decode("Då så åäö".encode("cp1252")) == "Då så åäö"

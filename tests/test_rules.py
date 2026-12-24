"""The decisions on their own, the odd cases above all."""
import pytest

from curatorr import langs, loop, replace, rules, settings, sidecars

S = settings.DEFAULTS


def track(i, lang, **kw):
    return {"index": i, "codec": "ac3", "language": lang, "commentary": False, "described": False, "default": i == 1, "original": True, "format": "DD",
            "channels": 6, "bytes": 100, "bitrate": 640000, **kw}


def facts(audio=(), subs=(), container="mkv", **video):
    v = {"codec": "hevc", "width": 3840, "height": 2160, "bits": 10, "fps": 24, "interlaced": False, "dv": None, "transfer": None, "primaries": None,
         "matrix": None, "header": {k: None for k in ("transfer", "primaries", "matrix", "max_cll", "max_luminance")}, **video}
    return {"container": container, "audio": list(audio), "subtitles": list(subs), "video": v, "title": "x", "tags": {}, "statistics": True, "duration": 6000,
            "path": "/x.mkv", "size": 1, "chapters": 0}


def sub(i, lang, text=True):
    return {"index": i, "language": lang, "text": text, "image": not text, "codec": "subrip"}


OK = {"problems": []}


@pytest.mark.parametrize("tracks,original,release,keep,problem", [
    ([track(1, "en"), track(2, "de")], "English", [], [1], None),
    ([track(1, "de"), track(2, "ja")], "Japanese", [], [2], None),
    ([track(1, "en"), track(2, "en")], "English", [], [1, 2], None),                       # two of the original: nobody chooses for you
    ([track(1, "de")], "English", [], [1], "no English audio"),                            # the only sound there is
    ([track(1, "de"), track(2, "fr")], "English", [], [1, 2], "no English audio"),
    ([track(1, None), track(2, "de")], "English", ["English"], [1], None),
    ([track(1, None), track(2, "de")], "English", ["German"], [1, 2], "audio has no language"),
    ([track(1, "en"), track(2, None)], "English", [], [1, 2], None),                       # unknown stays
    ([track(1, None), track(2, None)], "English", [], [1, 2], "several audio tracks without"),
    ([track(1, "en"), track(2, "de")], None, [], [1, 2], "Radarr/Sonarr doesn't know"),
    ([track(1, "zh"), track(2, "en")], "Cantonese", [], [1], None),
    ([track(1, "no"), track(2, "en")], "Norwegian", [], [1], None),
    ([track(1, "en", commentary=True)], "English", [], [1], "no English audio"),           # only a commentary
])
def test_audio(tracks, original, release, keep, problem):
    a = rules.audio(facts(tracks), original, release, S)
    assert a["keep"] == keep
    assert (a["problem"] or "").startswith(problem or "") and bool(a["problem"]) == bool(problem)


@pytest.mark.parametrize("subs,state,vaulted,removed", [
    ([sub(3, "en"), sub(4, "sv")], {"sv": OK, "en": OK}, {3, 4}, True),
    ([sub(3, "en"), sub(4, "sv")], {"sv": OK, "en": OK}, {3}, False),                      # one isn't in the archive
    ([sub(3, "en")], {"sv": None, "en": OK}, {3}, False),
    ([sub(3, "en")], {"sv": {"problems": ["out of sync"]}, "en": OK}, {3}, False),
    ([sub(3, "en", text=False)], {"sv": OK, "en": OK}, set(), True),                       # pictures aren't archived, the text ones are proved
    ([sub(3, None, text=False)], {"sv": OK, "en": OK}, set(), False),
    ([sub(3, "de")], {"sv": OK, "en": OK}, set(), True),
])
def test_embedded_subtitles_leave_only_when_safe(subs, state, vaulted, removed):
    drop, why = rules.may_remove_embedded(facts(subs=subs), state, ["sv", "en"], vaulted, S)
    assert bool(drop) == removed and bool(why) != removed


def test_no_cut_while_a_subtitle_is_missing():
    a = rules.audio(facts([track(1, "en"), track(2, "de")]), "English", [], S)
    f = facts([track(1, "en"), track(2, "de")], [sub(3, "en")])
    meta = {"fixes": [], "unknown": []}
    assert "blocked" in rules.cut(f, a, [], "no Swedish", meta, S)
    late = rules.cut(f, a, [], "no Swedish", meta, S, patient=True)
    assert late["drop_audio"] == [2] and late["drop_subs"] == []          # a month later the rest is done, the subtitle stays


@pytest.mark.parametrize("video,release,want", [
    (dict(transfer="smpte2084", primaries="bt2020", matrix="bt2020nc"), "", (9, 16, 9)),
    (dict(mastering={"max_luminance": 1000}), "", (9, 16, 9)),
    (dict(transfer="arib-std-b67"), "", (9, 18, 9)),
    (dict(bits=8, height=1080, width=1920), "", (1, 1, 1)),
    (dict(bits=10, height=1080, width=1920), "", (1, 1, 1)),
    (dict(bits=10, height=800, width=1920), "Film.1080p.HDR.x265", None),                  # nobody can know
    (dict(bits=10), "", None),
    (dict(dv={"profile": 5, "compat": 0}, dv_rpu=True), "", None),
    (dict(bits=8, height=576, width=720), "", (5, 6, 5)),
    (dict(bits=8, height=480, width=720), "", (6, 6, 6)),
])
def test_colour(video, release, want):
    assert rules.colour_target(facts(**video)["video"], release)[0] == want


@pytest.mark.parametrize("plex,minutes,state", [
    (dict(id="1", name="A", year=2001), 100, "ok"),
    (dict(id="2", name="A", year=2002), 100, "fix"),
    (dict(id="2", name="A", year=2002, edition="Extended"), 100, "leave"),
    (dict(id="2", name="A", year=2002, foreign_files=["x"]), 100, "ask"),
    (dict(id="2", name="B", year=2002), 160, "ask"),                                      # the length says Radarr may be the wrong one
    (dict(id=None, name="A", year=None), 100, "fix"),
])
def test_plex(plex, minutes, state):
    assert rules.match({"id": "1", "name": "A", "year": 2001, "runtime": 101}, plex, minutes)[0] == state


def test_check_cut_sees_what_is_lost():
    a = facts([track(1, "en"), track(2, "de")], [sub(3, "en")], hdr="HDR10", mastering={"max_luminance": 1000})
    a["size"] = 10_000_000_000
    plan = {"drop_audio": [2], "drop_subs": [3]}
    good = {**facts([track(1, "en")], hdr="HDR10", mastering={"max_luminance": 1000}), "size": 9_990_000_000}
    assert rules.check_cut(a, good, plan) == []
    assert rules.check_cut(a, {**good, "duration": 5900}, plan)
    assert rules.check_cut(a, {**good, "audio": []}, plan)
    assert rules.check_cut(a, {**good, "size": 5_000_000_000}, plan)
    assert rules.check_cut(a, {**good, "video": {**good["video"], "mastering": None, "hdr": "SDR"}}, plan)


def test_quality_flags():
    a = {"keep": [1], "problem": None}
    f = facts([track(1, "en")], hdr="Dolby Vision", dv={"profile": 5}, bpp=0.05)
    assert rules.quality(f, {}, 100, a, S)[0]["kind"] == "hdr"
    f = facts([track(1, "en", codec="mp3", bitrate=128000, channels=2)], hdr="SDR", bpp=0.05)
    assert rules.quality(f, {}, 100, a, S)[0]["kind"] == "audio"
    assert rules.quality(facts([track(1, "en")], hdr="HDR10", bpp=0.05), {}, 100, a, S) == []
    assert rules.quality(facts([track(1, "en")], hdr="HDR10", bpp=0.05), {}, 170, a, S)[0]["kind"] == "length"


def test_main_language_films():
    assert rules.languages_needed({"original_language": "Swedish"}, S) == (["sv"], ["en"])
    assert rules.languages_needed({"original_language": "English"}, S) == (["sv", "en"], [])


def test_languages():
    assert [langs.norm(x) for x in ("swe", "sv-SE", "Swedish", "und", "nob", "chi", "Portuguese (Brazil)")] == ["sv", "sv", "sv", None, "no", "zh", "pt-br"]
    assert langs.same("por", "Portuguese (Brazil)") and not langs.same("en", "sv") and not langs.same(None, None)
    assert langs.three("English") == "eng" and langs.three("Norwegian") == "nor"


def test_sidecar_names():
    p = lambda n: sidecars.parse("/x/Film (2001).mkv", n)  # noqa: E731
    assert p("Film (2001).sv.srt")["language"] == "sv" and p("Film (2001).sv.srt")["plain"]
    assert p("Film (2001).en.hi.srt")["sdh"] and p("Film (2001).sv.forced.srt")["forced"]
    assert p("Film (2001).srt")["language"] is None and p("Other.sv.srt") is None and p("Film (2001)-extra.sv.srt") is None


def test_window():
    s = {**S, "window_from": "23:00", "window_to": "06:00"}
    assert loop.in_window(s, "23:30") and loop.in_window(s, "02:00") and not loop.in_window(s, "12:00")


def test_only_radarrs_own_reasons_count():
    r = replace.usable([{"title": "A", "rejections": ["Existing file on disk meets Custom Format cutoff: 100"]},
                        {"title": "B", "rejections": ["None of the required indexer flags Freeleech where found. Found flags: 0"]},
                        {"title": "Old.Release-GRP", "rejections": []},
                        {"title": "C", "rejections": ["Release is blocklisted"]}], "Old Release-GRP.mkv")
    assert [x["title"] for x in r] == ["A"]


def test_check_cut_isnt_fooled_by_what_was_removed():
    """Thirty picture subtitles are a gigabyte, and a commentary may run longer than the film. Neither is a fault."""
    v = dict(hdr="SDR", length=6000)
    a = facts([track(1, "en", length=6000), track(2, "en", commentary=True, length=6030)], [{**sub(i, "xx", text=False), "bytes": 40_000_000} for i in range(3, 33)], **v)
    a.update(size=5_000_000_000, duration=6030)
    b = {**facts([track(1, "en", length=6000)], **v), "size": 3_750_000_000, "duration": 6000}
    plan = {"drop_audio": [2], "drop_subs": list(range(3, 33))}
    assert rules.check_cut(a, b, plan) == []
    assert rules.check_cut(a, {**b, "duration": 5900}, plan) and rules.check_cut(a, {**b, "size": 3_000_000_000}, plan)


def test_sdr_alone_is_no_reason_to_rewrite():
    head = {"transfer": 1, "primaries": 1, "matrix": 1, "max_cll": None, "max_luminance": None}
    title, file = {"kind": "movie", "name": "x", "year": None, "tmdb": None, "imdb": None}, {"arr": {}}
    how = lambda f, **s: {x["how"] for x in rules.metadata(f, title, file, {**S, **s})["fixes"]}  # noqa: E731
    sdr = facts([track(1, "en")], bits=8, header=head)
    assert how(sdr) == {"stream-later"} and how(sdr, colour_rewrite=True) == {"stream"}
    hdr = facts([track(1, "en")], mastering={"max_luminance": 1000}, header={**head, "transfer": 16, "primaries": 9, "matrix": 9, "max_luminance": 1000})
    assert how(hdr) == {"stream"}


def test_names_that_say_nothing():
    for x in ("Encoded by somebody", "www.example.com", "Film.2001.1080p.x265-GRP", "grp@site"):
        assert rules.JUNK.search(x), x
    for x in ("English", "DTS-HD MA 5.1", "Surround 5.1", "Director's Commentary", "English (Atmos)"):
        assert not rules.JUNK.search(x), x


def test_tba_isnt_a_name():
    f = {"season": 1, "episodes": [2], "ep_title": "TBA"}
    assert rules.file_title({"kind": "show", "name": "Show"}, f) == "Show - S01E02"

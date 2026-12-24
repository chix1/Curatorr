"""The rules. Plain functions: facts in, decision out. Nothing here touches a file or a program.

RULES.md says the same thing in words. When one changes, change the other, and tests/test_rules.py.
"""
import hashlib
import json
import re
import unicodedata
from xml.sax.saxutils import escape

from . import settings
from .langs import label, same, three

COLOUR = {
    "primaries": {"bt709": 1, "bt470m": 4, "bt470bg": 5, "smpte170m": 6, "smpte240m": 7, "film": 8, "bt2020": 9, "smpte428": 10,
                  "smpte431": 11, "smpte432": 12},
    "transfer": {"bt709": 1, "gamma22": 4, "gamma28": 5, "smpte170m": 6, "smpte240m": 7, "linear": 8, "iec61966-2-4": 11,
                 "iec61966-2-1": 13, "bt2020-10": 14, "bt2020-12": 15, "smpte2084": 16, "arib-std-b67": 18},
    "matrix": {"gbr": 0, "bt709": 1, "fcc": 4, "bt470bg": 5, "smpte170m": 6, "smpte240m": 7, "ycgco": 8, "bt2020nc": 9,
               "bt2020c": 10, "ictcp": 14},
}
SDR_HD, SDR_PAL, SDR_NTSC = (1, 1, 1), (5, 6, 5), (6, 6, 6)


def signature(title, file, s) -> str:
    """Everything outside the file that decides what it should look like. While this is the same, a finished file stays finished."""
    what = [settings.RULES_VERSION, file_title(title, file), tag_values(title, file), title["original_language"],
            [s[k] for k in ("languages", "remove_embedded", "audio_original_only", "to_mkv", "write_title", "write_tags", "write_colour", "colour_rewrite")]]
    return hashlib.sha1(json.dumps(what, sort_keys=True).encode()).hexdigest()[:12]


# ---- what a file should be called inside -------------------------------------------------------------------------

def file_title(title, file) -> str:
    if title["kind"] == "movie":
        return f"{title['name']} ({title['year']})" if title["year"] else title["name"]
    name = file.get("ep_title")
    return f"{title['name']} - {episode_code(file)}" + (f" - {name}" if name and name.upper() not in ("TBA", "TBD") else "")


def episode_code(file) -> str:
    eps = file.get("episodes") or []
    return f"S{file['season'] or 0:02d}" + "".join(f"E{e:02d}" for e in eps) if file.get("season") is not None else ""


def tag_values(title, file) -> dict:
    """Official Matroska tag names only: what the film is, nothing about who made the file. The title has its own
    field; as a tag too it would hide that field from ffprobe, and so from most programs."""
    t = {}
    if title["kind"] == "movie":
        if title["year"]:
            t["DATE_RELEASED"] = str(title["year"])
        if title["tmdb"]:
            t["TMDB"] = f"movie/{title['tmdb']}"
    else:
        if title["tmdb"]:
            t["TMDB"] = f"tv/{title['tmdb']}"
        if title["tvdb"]:
            t["TVDB2"] = f"series/{title['tvdb']}"
    if title["imdb"]:
        t["IMDB"] = title["imdb"]
    return t


def tags_xml(values: dict) -> str:
    rows = "".join(f"<Simple><Name>{k}</Name><String>{escape(v)}</String></Simple>" for k, v in values.items())
    return ('<?xml version="1.0" encoding="UTF-8"?><!DOCTYPE Tags SYSTEM "matroskatags.dtd">'
            f"<Tags><Tag><Targets><TargetTypeValue>50</TargetTypeValue></Targets>{rows}</Tag></Tags>")


# ---- colour ------------------------------------------------------------------------------------------------------

def colour_target(v: dict, release: str = ""):
    """(primaries, transfer, matrix) the header should carry, or a reason why nobody can know."""
    names = [v.get(k) for k in ("primaries", "transfer", "matrix")]
    if all(names):
        nums = tuple(COLOUR[k].get(n) for k, n in zip(("primaries", "transfer", "matrix"), names))
        return (nums, None) if None not in nums else (None, None)
    if (v.get("dv") or {}).get("profile") == 5 or (v.get("dv_rpu") and not v.get("mastering") and not v.get("transfer")):
        return None, None      # its colours have no name in the header, leaving it empty is right
    if v.get("transfer") == "arib-std-b67":
        return (9, 18, 9), None
    if v.get("transfer") == "smpte2084" or v.get("mastering") or v.get("light") or v.get("hdr10plus") or v.get("dv"):
        return (9, 16, 9), None
    h, w = v.get("height") or 0, v.get("width") or 0
    if v.get("bits", 8) > 8 and (w > 2000 or re.search(r"\b(HDR|HDR10|DV|DoVi|HLG|PQ)\b", release, re.I)):
        return None, "10-bit without any colour information in the picture: could be HDR, could be SDR"
    if h >= 700 or w >= 1200:
        return SDR_HD, None
    return (SDR_PAL if 540 <= h <= 600 else SDR_NTSC), None


JUNK = re.compile(r"www\.|https?:|\.(com|org|net|info|to)\b|@|\b(encoded|ripped|uploaded|released) by\b|x26[45] ?-|^[\w.]+-[A-Za-z0-9]+$", re.I)


# ---- metadata ----------------------------------------------------------------------------------------------------

def metadata(facts, title, file, s) -> dict:
    """fixes: what is wrong or missing and can be put right. unknown: what is missing and can't be known."""
    fixes, unknown = [], []

    def fix(field, now, want, how="header", **extra):
        fixes.append({"field": field, "now": now, "want": want, "how": how, **extra})

    if facts["container"] == "mkv":
        if s["write_title"] and facts["title"] != file_title(title, file):
            fix("title", facts["title"], file_title(title, file))
        want = tag_values(title, file)
        if s["write_tags"] and facts["tags"] != want:
            junk = [k for k in facts["tags"] if k not in want]
            fix("tags", ", ".join(facts["tags"]) or None, ", ".join(want), values=want, junk=junk)
    v = facts["video"]
    if v and s["write_colour"] and facts["container"] == "mkv":
        target, why = colour_target(v, (file.get("arr") or {}).get("scene") or facts["path"])
        head = v["header"]
        if why:
            unknown.append({"field": "colour", "why": why})
        elif target:
            have = (head["primaries"], head["transfer"], head["matrix"])
            in_stream = all(v.get(k) for k in ("primaries", "transfer", "matrix"))
            # HEVC without colour information says "unspecified", and players believe that over the header. H.264 doesn't.
            silent = not in_stream and not v.get("dv") and not v.get("dv_rpu") and (
                v["codec"] == "hevc" or v["codec"] == "h264" and have == target)
            if have != target:
                fix("colour", colour_label(v), target_label(target), values=target)
            if silent:
                # HDR that isn't announced is shown with wrong colours, so that is worth a rewrite. SDR is what every player
                # assumes anyway: it goes along when the file is rewritten for another reason.
                fix("colour in the video", "says unknown", target_label(target), values=target,
                    how="stream" if target[1] in (16, 18) or s["colour_rewrite"] else "stream-later")
        if v.get("mastering") and not head["max_luminance"]:
            fix("mastering display", None, f"{v['mastering']['max_luminance']:.0f} nits", values=v["mastering"])
        if v.get("light") and not head["max_cll"]:
            fix("light level", None, f"{v['light']['max_cll']}/{v['light']['max_fall']}", values=v["light"])
    if v and v.get("name") and facts["container"] == "mkv":
        fix("video name", v["name"], "none")
    for t in facts["audio"] if facts["container"] == "mkv" else []:
        if t.get("name") and JUNK.search(t["name"]):
            fix("track name", t["name"], "none", index=t["index"])
    if v and v.get("dv_rpu") and not v.get("dv"):
        fix("Dolby Vision", "in the picture but not announced by the file", "announced", how="cut")
    if facts["container"] == "mkv" and not facts["statistics"]:
        fix("track sizes", None, "bitrate and size per track", how="cut-only")
    return {"fixes": fixes, "unknown": unknown}


def colour_label(v):
    return "/".join(v.get(k) or "?" for k in ("primaries", "transfer", "matrix")) if any(
        v.get(k) for k in ("primaries", "transfer", "matrix")) else None


def target_label(t):
    return {SDR_HD: "SDR, BT.709", SDR_PAL: "SDR, BT.601 PAL", SDR_NTSC: "SDR, BT.601 NTSC", (9, 16, 9): "HDR, BT.2020 PQ",
            (9, 18, 9): "HLG, BT.2020"}.get(tuple(t), "as in the video")


# ---- audio -------------------------------------------------------------------------------------------------------

def audio(facts, original, release_langs, s) -> dict:
    """Which tracks stay. A track only goes when another one is certainly the original."""
    tracks = facts["audio"]
    out = {"keep": [t["index"] for t in tracks], "drop": [], "fixes": [], "problem": None}
    if not tracks:
        out["problem"] = "no sound"
        return out
    confirmed = not release_langs or any(same(x, original) for x in release_langs)
    plain = [t for t in tracks if not t["commentary"] and not t["described"]]
    orig = [t for t in plain if same(t["language"], original)]
    blank = [t for t in plain if not t["language"]]
    if not original:
        out["problem"] = "Radarr/Sonarr doesn't know the original language" if len(tracks) > 1 else None
        return out
    if not orig and len(blank) == 1:
        if confirmed:
            t = blank[0]
            out["fixes"].append({"field": "audio language", "index": t["index"], "now": None, "want": three(original), "how": "header"})
            orig = [t]
        else:
            out["problem"] = f"audio has no language, and the release says {', '.join(release_langs)}"
            return out
    if not orig:
        if len(blank) > 1:
            out["problem"] = "several audio tracks without a language"
        else:
            out["problem"] = f"no {label(original)} audio, only {', '.join(sorted({label(t['language']) for t in tracks}))}"
        return out
    if s["audio_original_only"]:
        for t in tracks:
            if t in orig or (t in blank):
                continue
            why = "commentary" if t["commentary"] else "audio description" if t["described"] else label(t["language"])
            out["drop"].append({"index": t["index"], "why": why, "bytes": t["bytes"]})
        gone = {d["index"] for d in out["drop"]}
        out["keep"] = [t["index"] for t in tracks if t["index"] not in gone]
    kept = [t for t in tracks if t["index"] in out["keep"]]
    if not any(t["default"] for t in kept):
        out["fixes"].append({"field": "default audio", "index": orig[0]["index"], "now": "none", "want": orig[0]["format"], "how": "header"})
    for t in orig:
        if not t["original"] and facts["container"] == "mkv":
            out["fixes"].append({"field": "original flag", "index": t["index"], "now": "off", "want": "on", "how": "header"})
    if facts["container"] != "mkv":
        out["fixes"] = [{**x, "how": "after"} for x in out["fixes"]]
    return out


# ---- subtitles ---------------------------------------------------------------------------------------------------

def languages_needed(title, s) -> tuple[list[str], list[str]]:
    """(must have, nice to have). A film whose own language is your main one doesn't need the others."""
    langs = s["languages"]
    if len(langs) > 1 and same(title["original_language"], langs[0]):
        return [langs[0]], langs[1:]
    return langs, []


def may_remove_embedded(facts, state, need, vaulted, s) -> tuple[list[dict], str | None]:
    """Embedded subtitles leave only when nothing can be lost. state: {lang: judged external subtitle or None}."""
    subs = facts["subtitles"]
    if not subs:
        return [], None
    if not s["remove_embedded"]:
        return [], "embedded subtitles are kept (setting)"
    for lang in need:
        got = state.get(lang)
        if not got or got["problems"]:
            return [], f"no approved {label(lang)} subtitle yet"
        if got.get("proof") is False and any(t["image"] and same(t["language"], lang) for t in subs):
            return [], f"nothing to check the timing of the {label(lang)} subtitle with"
    for t in subs:
        mine = any(same(t["language"], x) for x in s["languages"]) or not t["language"]
        if mine and t["text"] and t["index"] not in vaulted:
            return [], "an embedded subtitle isn't in the archive yet"
        if not t["language"] and t["image"]:
            return [], "a picture subtitle has no language, so nobody knows what would be lost"
    return [{"index": t["index"], "why": label(t["language"]) if t["language"] else "no language"} for t in subs], None


# ---- the final cut -----------------------------------------------------------------------------------------------

def cut(facts, audio_plan, sub_drop, sub_block, meta, s, patient=False) -> dict | None:
    """One rewrite that does everything at once, or None when none is needed or it is too early.

    patient: the file has waited long for a subtitle; do the rest, and leave its subtitles inside.
    """
    todo = []
    if facts["container"] != "mkv" and s["to_mkv"]:
        todo.append("container")
    if audio_plan["drop"] and not audio_plan["problem"]:
        todo.append("audio")
    if sub_drop:
        todo.append("subtitles")
    if any(f["how"] in ("cut", "stream") for f in meta["fixes"]):
        todo.append("video")
    if not todo:
        return None
    if facts["container"] not in ("mkv",) and not s["to_mkv"]:
        return None
    if sub_block and facts["subtitles"] and s["remove_embedded"] and not patient:
        return {"blocked": sub_block, "todo": todo}
    drop_audio = [d["index"] for d in audio_plan["drop"]] if not audio_plan["problem"] else []
    left_subs = [t for t in facts["subtitles"] if t["index"] not in {d["index"] for d in sub_drop}]
    return {"todo": todo, "drop_audio": drop_audio, "drop_subs": [d["index"] for d in sub_drop],
            "keep_attachments": any(t["codec"] in ("ass", "ssa") for t in left_subs),
            "stream_colour": next((f["values"] for f in meta["fixes"] if f["how"] in ("stream", "stream-later")), None)}


def check_cut(before, after, plan) -> list[str]:
    """What is wrong with the new file. Anything at all here, and the original stays."""
    bad = []
    a, b = before["video"], after["video"]
    if not b:
        return ["the new file has no video"]
    for k in ("codec", "width", "height", "bits", "aspect", "fps"):
        if k == "fps" and a[k] and b[k] and abs(a[k] - b[k]) < a[k] * 0.02:
            continue
        if a.get(k) != b.get(k):
            bad.append(f"video {k} went from {a[k]} to {b[k]}")
    if a.get("hdr") != b.get("hdr") and not (a.get("dv_rpu") and not a.get("dv")):
        bad.append(f"picture went from {a.get('hdr')} to {b.get('hdr')}")
    for k in ("mastering", "light", "dv"):
        if a.get(k) and not b.get(k):
            bad.append(f"{k} metadata is gone")
    for k in ("transfer", "primaries", "matrix"):
        if a.get(k) and a[k] != b.get(k):
            bad.append(f"colour {k} changed")
    want = [t for t in before["audio"] if t["index"] not in plan["drop_audio"]]
    if [(t["codec"], t["channels"]) for t in want] != [(t["codec"], t["channels"]) for t in after["audio"]]:
        bad.append("the audio tracks aren't the ones that should be left")
    want_subs = len([t for t in before["subtitles"] if t["index"] not in plan["drop_subs"]])
    if want_subs != len(after["subtitles"]):
        bad.append(f"{len(after['subtitles'])} subtitle tracks left, should be {want_subs}")
    # A file is as long as its longest track, and that may be one that was removed. Picture and kept sound are the measure.
    lengths = [t.get("length") for t in [a, *want]]
    nothing_gone = not plan["drop_audio"] and not plan["drop_subs"]
    floor = before["duration"] if nothing_gone else max(lengths) if all(lengths) else before["duration"] * 0.99
    if floor - after["duration"] > max(2.0, floor * 0.004):
        bad.append(f"{floor - after['duration']:.0f} seconds shorter")
    if before["chapters"] and before["chapters"] > after["chapters"]:
        bad.append("chapters are gone")
    dropped = [t for t in before["audio"] if t["index"] in plan["drop_audio"]] + \
              [t for t in before["subtitles"] if t["index"] in plan["drop_subs"] and not t["text"]]
    if all(t["bytes"] for t in dropped):          # thirty picture subtitles can be a gigabyte, so no guessing here
        floor = (before["size"] - sum(t["bytes"] for t in dropped) - before.get("attachment_bytes", 0)) * 0.97 - 5_000_000
        if after["size"] < floor:
            bad.append(f"the new file is {(floor - after['size']) / 1e6:.0f} MB smaller than it can be")
    return bad


# ---- is the file any good ----------------------------------------------------------------------------------------

THIN = {"h264": 0.030, "hevc": 0.012, "av1": 0.009, "vp9": 0.012}


def quality(facts, title, runtime, audio_plan, s) -> list[dict]:
    """Things that are worth a better release. They are listed, never replaced on their own."""
    out, v = [], facts["video"]
    if v:
        dv = v.get("dv") or {}
        if v.get("hdr") == "Dolby Vision" and "dv5" in s["unwanted_hdr"]:
            out.append({"kind": "hdr", "text": "Dolby Vision without HDR10 underneath: wrong colours on anything else"})
        if dv.get("profile") == 7 and "dv7" in s["unwanted_hdr"]:
            out.append({"kind": "hdr", "text": "Dolby Vision profile 7 (two layers)"})
        if v.get("hdr") == "HLG" and "hlg" in s["unwanted_hdr"]:
            out.append({"kind": "hdr", "text": "HLG"})
        if v["codec"] in s["unwanted_video"]:
            out.append({"kind": "video", "text": f"old video format ({v['codec']})"})
        limit = THIN.get(v["codec"])
        if limit and (v["height"] or 0) >= 700 and v.get("bpp") and v["bpp"] < limit:
            out.append({"kind": "picture", "text": "very little data for this resolution"})
        if v["interlaced"]:
            out.append({"kind": "picture", "text": "interlaced"})
    for t in facts["audio"]:
        if t["index"] in audio_plan["keep"]:
            if (t["codec"] or "").rstrip("v12") in s["unwanted_audio"] or t["codec"] in s["unwanted_audio"]:
                out.append({"kind": "audio", "text": f"{t['format']} sound"})
            elif t["channels"] and t["bitrate"] and t["codec"] in ("aac", "mp3", "ac3", "opus") and \
                    t["bitrate"] / t["channels"] < 24000:
                out.append({"kind": "audio", "text": f"very thin sound ({t['bitrate'] // 1000} kbit/s)"})
    if audio_plan["problem"] and audio_plan["problem"].startswith("no ") and facts["audio"]:
        out.append({"kind": "audio", "text": audio_plan["problem"]})
    if runtime and facts["duration"]:
        diff = facts["duration"] / 60 - runtime
        if diff < -max(8, runtime * 0.2) or diff > max(25, runtime * 0.45):
            out.append({"kind": "length", "text": f"{facts['duration'] / 60:.0f} min long, should be about {runtime}"})
    return out


# ---- plex --------------------------------------------------------------------------------------------------------

def plain(name) -> str:
    n = unicodedata.normalize("NFKD", name or "").encode("ascii", "ignore").decode().lower().replace("&", "and")
    return re.sub(r"[^a-z0-9]+", " ", re.sub(r"^(the|a|an) ", "", n)).strip()


def match(arr: dict, plex: dict, minutes: float | None) -> tuple[str, str]:
    """What to do when Plex and Radarr/Sonarr disagree about the same file.

    arr: {id, name, year, runtime}. plex: {id, name, year, runtime, edition, foreign_files}
    ok, fix (Plex gets Radarr's), ask (nobody can be sure), leave (an edition, or not in Radarr).
    """
    if plex["id"] and plex["id"] == arr["id"]:
        return "ok", ""
    if plex.get("foreign_files"):
        return "ask", "the same Plex title also holds a file that isn't in Radarr/Sonarr"
    if plex.get("edition"):
        return "leave", f"an edition in Plex ({plex['edition']})"
    what = f"Plex: {plex['name']} ({plex['year'] or '?'})"
    if not plex["id"]:
        return "fix", "Plex has no match"
    if minutes and arr.get("runtime"):
        mine = abs(minutes - arr["runtime"])
        theirs = abs(minutes - plex["runtime"]) if plex.get("runtime") else None
        if mine > max(12, arr["runtime"] * 0.15) and (theirs is None or theirs < mine):
            return "ask", f"{what}. The film's length fits Plex better ({minutes:.0f} min, Radarr says {arr['runtime']})"
    return "fix", what

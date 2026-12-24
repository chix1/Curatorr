"""Advertising lines, found by subcleaner (github.com/KBlixt/subcleaner).

subcleaner has no licence that lets it be shipped, so it is downloaded once, at a fixed version, into /config.
It only points out lines. Curatorr removes them from the original text itself, and only lines that can be an
ad or a credit: subcleaner also takes ordinary lines that happen to occur twice.
"""
import io
import os
import re
import tempfile
import time
import zipfile
from pathlib import Path

import httpx

from . import db, subs, tools

VERSION = "f2022c522fc580edb7597ef53e17b1ba1801957a"
URL = f"https://codeload.github.com/KBlixt/subcleaner/zip/{VERSION}"
AD = re.compile(
    r"www\.|https?:|\.(com|org|net|se|nu|tv|io|info)\b|opensubtitles|subscene|addic7ed|podnapisi|yify|undertexter|"
    r"(sub(title)?s?|captions?|sync(ed|hroni[sz]ed)?|corrected|translat(ed|ion)|encoded|ripped|transcri\w+|adapted)\b.{0,25}\bby\b|"
    r"(undertext\w*|textning|text(ad|at)?|översatt|översättning|översättare|synk\w*|korr\w*|bearbetning|rättad)\b.{0,12}(av\b|:)|"
    r"advertis|your product|support us|vip member|remove all ads|become a|rate this sub|help other users|"
    r"stöd oss|bli vip|annonsera|resync|@\w{3,}|t\.me/", re.I | re.S)


def _tool() -> Path | None:
    own = os.environ.get("CURATORR_SUBCLEANER")
    folder = Path(own) if own else db.CONFIG / "tools" / f"subcleaner-{VERSION}"
    if (folder / "subcleaner.py").exists():
        return folder
    if own or time.time() - db.get("subcleaner_failed", 0) < 3600:
        return None
    try:
        r = httpx.get(URL, timeout=60, follow_redirects=True)
        r.raise_for_status()
        zipfile.ZipFile(io.BytesIO(r.content)).extractall(db.CONFIG / "tools")
        db.log("subcleaner", "Downloaded")
        return folder
    except (httpx.HTTPError, zipfile.BadZipFile, OSError) as e:
        db.put("subcleaner_failed", time.time())
        db.log("subcleaner", f"Couldn't be downloaded: {e}", "warning")
        return None


def blocks(text: str) -> list[tuple[str, str]]:
    """(time line, text) for every cue, the way they stand in the file."""
    out = []
    for part in re.split(r"\n\s*\n", text.replace("\r", "").strip()):
        lines = part.split("\n")
        i = next((n for n, x in enumerate(lines) if subs.TIME.search(x)), None)
        if i is not None:
            out.append((lines[i].strip(), "\n".join(lines[i + 1:]).strip()))
    return out


def clean(data: bytes, lang: str) -> tuple[bytes | None, list[str]]:
    folder = _tool()
    if not folder:
        return None, []
    text = subs.decode(data)
    mine = blocks(text)
    if len(mine) < 5:
        return None, []
    with tempfile.TemporaryDirectory(dir=db.CONFIG) as tmp:
        p = Path(tmp) / f"x.{lang}.srt"
        p.write_text(text, encoding="utf-8")
        try:
            tools.run(["python3", folder / "subcleaner.py", p, "--language", lang, "--no-log", "--silent"], timeout=120, cwd=folder)
        except tools.ToolError:
            return None, []          # no rules for this language, or a file it can't read
        left: dict[str, int] = {}
        for _, t in blocks(subs.decode(p.read_bytes())):
            k = squash(t)
            left[k] = left.get(k, 0) + 1
    keep, gone = [], []
    for when, t in mine:
        k = squash(t)
        if left.get(k):
            left[k] -= 1
            keep.append((when, t))
        elif AD.search(t):
            gone.append(t.replace("\n", " "))
        else:
            keep.append((when, t))
    if not gone or len(gone) > max(8, len(mine) * 0.03):     # that many ads is a mistake, not a subtitle
        return None, []
    return "".join(f"{i}\n{w}\n{t}\n\n" for i, (w, t) in enumerate(keep, 1)).encode(), gone


def squash(t: str) -> str:
    return re.sub(r"\W+", "", subs.TAGS.sub("", t)).lower()

"""Subtitle files next to a video: "Film (2001).sv.srt", "Film (2001).en.hi.srt"."""
import os
from pathlib import Path

from .langs import NAMES, norm

EXT = {"srt", "ass", "ssa", "vtt", "sub", "sup"}
_CODES = {c for codes in NAMES.values() for c in codes}


def parse(video: str, name: str) -> dict | None:
    base = Path(video).stem
    p = Path(name)
    ext = p.suffix.lstrip(".").lower()
    if ext not in EXT or not name.startswith(base + "."):
        return None
    parts = name[len(base) + 1:-len(ext) - 1].lower().split(".") if len(name) > len(base) + len(ext) + 2 else []
    lang, flags = None, set()
    for x in parts:
        if lang is None and x in _CODES or (lang is None and x.split("-")[0] in _CODES and len(x.split("-")[0]) == 2):
            lang = norm(x)
        elif x in ("hi", "sdh", "cc"):
            flags.add("sdh")
        elif x == "forced":
            flags.add("forced")
    return {"name": name, "path": str(Path(video).parent / name), "language": lang, "ext": ext,
            "sdh": "sdh" in flags, "forced": "forced" in flags, "plain": len(parts) == 1}


def find(video: str) -> list[dict]:
    folder = Path(video).parent
    return [s for n in sorted(os.listdir(folder)) if (s := parse(video, n))]


def name_for(video: str, lang: str, role="regular") -> str:
    """The name Bazarr itself uses."""
    return f"{Path(video).with_suffix('')}.{lang}{'.hi' if role == 'sdh' else '.forced' if role == 'forced' else ''}.srt"


def write(path: str, data: bytes, like: str):
    """Written whole or not at all, owned like the video next to it."""
    tmp = path + ".part"
    with open(tmp, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    st = os.stat(like)
    try:
        os.chown(tmp, st.st_uid, st.st_gid)
        os.chmod(tmp, st.st_mode & 0o666)
    except OSError:
        pass
    os.replace(tmp, path)

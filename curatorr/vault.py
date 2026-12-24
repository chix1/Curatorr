"""The archive: every subtitle that was ever in a file or next to it, before anything changed it.

Kept per film and episode, not per file, so it outlives a replaced file. Text is small: about 40 MB for a
thousand films.
"""
import hashlib
import os
import time
from pathlib import Path

from . import db, subs


def owner(title, file) -> str:
    """The same film keeps its archive when Radarr replaces the file or the title is added again."""
    if title["kind"] == "movie":
        return f"movie-{title['tmdb'] or title['imdb'] or 'r' + str(title['arr_id'])}"
    eps = file["episodes"] if isinstance(file["episodes"], list) else db.js(file["episodes"], [])
    return f"show-{title['tvdb'] or 's' + str(title['arr_id'])}-s{file['season'] or 0:02d}" + "".join(f"e{e:02d}" for e in eps)


def put(own, lang, role, origin, data: bytes, ext="srt", source="", note="") -> dict:
    sha = hashlib.sha256(data).hexdigest()
    old = db.one("SELECT * FROM vault WHERE owner=? AND sha=?", (own, sha))
    if old and os.path.exists(old["path"]):
        return old
    folder = db.CONFIG / "vault" / own
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{lang or 'und'}.{role}.{sha[:10]}.{ext}"
    tmp = path.with_suffix(".part")
    tmp.write_bytes(data)
    with open(tmp, "rb") as f:
        os.fsync(f.fileno())
    os.replace(tmp, path)
    if hashlib.sha256(path.read_bytes()).hexdigest() != sha:   # the archive is the reason things may be deleted
        raise OSError(f"The archive copy of a subtitle doesn't read back right: {path}")
    if old:
        db.run("DELETE FROM vault WHERE id=?", (old["id"],))
    cues = len(subs.parse(subs.decode(data))) if ext == "srt" else None
    id_ = db.run("INSERT INTO vault(owner,lang,role,origin,codec,sha,path,cues,source,note,created) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                 (own, lang, role, origin, ext, sha, str(path), cues, source, note, time.time()))
    return db.one("SELECT * FROM vault WHERE id=?", (id_,))


def put_file(own, lang, role, origin, path, **kw) -> dict:
    p = Path(path)
    return put(own, lang, role, origin, p.read_bytes(), ext=p.suffix.lstrip(".").lower() or "srt", **kw)


def list_(own) -> list[dict]:
    return db.q("SELECT * FROM vault WHERE owner=? ORDER BY lang, created", (own,))

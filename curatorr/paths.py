"""Radarr says /data/media/x, this container may see /media/x. Found out once, then remembered."""
import os

from . import db

ROOTS = ("/data", "/media", "/mnt/user", "/mnt", "/movies", "/tv", "/storage")


def _roots():
    env = os.environ.get("CURATORR_MEDIA")
    return [r for r in ([env] if env else []) + list(ROOTS) if r and os.path.isdir(r)]


def local(theirs: str | None, kind: str) -> str | None:
    if not theirs:
        return None
    theirs = theirs.replace("\\", "/")
    for m in db.get("mappings", {}).get(kind, []):
        if theirs.startswith(m["theirs"]):
            return m["ours"] + theirs[len(m["theirs"]):]
    return theirs


def remote(ours: str, theirs_before: str) -> str:
    """The same file in the other program's words: same folder as before, maybe another name."""
    return theirs_before.replace("\\", "/").rsplit("/", 1)[0] + "/" + os.path.basename(ours)


def root_missing(theirs, kind) -> bool:
    """True when the whole library is away, which must never look like deleted files."""
    ours = local(theirs, kind) or ""
    m = next((m for m in db.get("mappings", {}).get(kind, []) if ours.startswith(m["ours"])), None)
    root = m["ours"] if m and m["ours"] else "/" + ours.strip("/").split("/")[0]
    try:
        return not os.path.isdir(root) or not os.listdir(root)
    except OSError:
        return True


def detect(kind: str, samples: list[tuple[str, int]]) -> bool:
    """Tries a handful of files until the same file, with the same size, is found here."""
    found: dict[str, str] = {}
    hits = 0
    for theirs, size in samples:
        theirs = theirs.replace("\\", "/")
        parts = theirs.strip("/").split("/")
        for r in ["", *_roots()]:
            hit = None
            for skip in range(0, len(parts) - 1) if r else [0]:
                ours = f"{r}/{'/'.join(parts[skip:])}"
                try:
                    if os.path.isfile(ours) and (not size or os.path.getsize(ours) == size or os.path.getsize(ours) > size * 0.3):
                        hit = ("/" + "/".join(parts[:skip]) if skip else "", r)
                        break
                except OSError:
                    continue
            if hit:
                found[hit[0]] = hit[1]
                hits += 1
                break
    if hits:
        maps = db.get("mappings", {})
        # the longest prefix first
        maps[kind] = [{"theirs": a, "ours": b} for a, b in sorted(found.items(), key=lambda x: -len(x[0]))]
        db.put("mappings", maps)
    return hits > 0

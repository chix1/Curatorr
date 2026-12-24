"""Has Lingarr translate a subtitle that is already approved. Lingarr chooses the AI and holds its key.

It can take half an hour, so it runs beside everything else and the file is visited again when the answer is here.
Only the words are sent. The times never leave, so they can't be changed. A film is sent in parts: a model that is given a
whole film at once runs out of room in the middle of its answer, and then all of it was paid for nothing. Every finished part is kept."""
import hashlib
import json
import re
import threading
from collections import deque

from . import clients, db, settings

PART = 250
WIDTH = 42
REFUSAL = re.compile(r"\b(as an ai\b|i('m| am) sorry, (but )?i can('|no)t|i can('|no)t (assist|help|translate)|som (en )?ai\b|kan (tyvärr )?inte (hjälpa till med|översätta))", re.I)

_jobs: deque = deque()
_known: set[str] = set()        # waiting or running
_lock = threading.Lock()
_thread: threading.Thread | None = None
now: dict = {}                  # what is being translated, for the page


def flat(text: str) -> str:
    """One line per subtitle, except when two people speak."""
    rows = [x.strip() for x in text.split("\n") if x.strip()]
    return "\n".join(rows) if len(rows) > 1 and all(re.match(r"[-–—]", x) for x in rows) else " ".join(rows)


def fold(text: str, like: str = "") -> str:
    """Back to at most two rows of about the same length."""
    rows = [" ".join(x.split()) for x in text.replace("\\n", "\n").split("\n") if x.strip()]
    if "\n" in like and len(rows) == 1:         # the row break between two speakers got lost
        rows = [x.strip() for x in re.split(r"\s+(?=[-–—]\s?\S)", rows[0]) if x.strip()]
    if len(rows) > 1 and all(re.match(r"[-–—]", x) for x in rows):
        return "\n".join(rows)
    one = " ".join(rows)
    if len(one) <= WIDTH:
        return one
    gaps = [m.start() for m in re.finditer(" ", one)]
    if not gaps:
        return one
    mid = min(gaps, key=lambda g: abs(g - len(one) / 2) - (6 if one[g - 1] in ",.;:!?" else 0))
    return one[:mid] + "\n" + one[mid + 1:]


def bad(src: str, out: str) -> bool:
    """A line that wasn't translated, or got the model's own words in it."""
    if not out or not out.strip():
        return True
    if REFUSAL.search(out) and not REFUSAL.search(src):
        return True
    if len(out) > 3 * len(src) + 40:
        return True
    return out.strip().lower() == src.strip().lower() and len(re.findall(r"\b[a-zåäö]{2,}\b", src)) >= 4


def _file(key):
    return db.CONFIG / "translated" / f"{key}.json"


def key_of(cues, src, dst) -> str:
    return hashlib.sha256(json.dumps([src, dst, [c[2] for c in cues]]).encode()).hexdigest()[:24]


def finished(key, cues) -> list | None:
    """The translated subtitle, with the times of the one it was made from."""
    try:
        got = json.loads(_file(key).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if len(got) < len(cues):
        return None
    return [(a, b, fold(got[str(i)], flat(t))) for i, (a, b, t) in enumerate(cues)]


def forget(key):
    _file(key).unlink(missing_ok=True)


def running(key) -> bool:
    return key in _known


def order(key, file_id, kind, arr_id, title, cues, src, dst, hand=False, real=False):
    global _thread
    with _lock:
        if key in _known:
            return
        _known.add(key)
        _jobs.append({"key": key, "file_id": file_id, "kind": kind, "arr_id": arr_id, "title": title, "src": src, "dst": dst, "hand": hand, "real": real,
                      "lines": [flat(c[2]) for c in cues]})
        if not _thread or not _thread.is_alive():
            _thread = threading.Thread(target=_run, daemon=True, name="translate")
            _thread.start()


def _run():
    global _thread
    from . import loop
    while True:
        with _lock:
            if not _jobs:
                _thread = None
                now.clear()
                return
            job = _jobs.popleft()
        problem, later = None, False
        try:
            problem = _do(job)
        except clients.Problem as e:
            problem, later = str(e), True
        except Exception as e:  # noqa: BLE001 - an odd answer must not stop the next one
            problem = f"Lingarr gave an answer that can't be read ({type(e).__name__})"
        with _lock:
            _known.discard(job["key"])
        loop.add("translated", job["file_id"], job["hand"], job["real"], problem, later)
        db.notify("file", job["file_id"])


def _do(job) -> str | None:
    """Fills in what is missing, part by part. Returns what is wrong, or None."""
    lingarr = clients.client("lingarr")
    if not lingarr:
        raise clients.Problem("Lingarr isn't connected")
    path, lines = _file(job["key"]), job["lines"]
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        got = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        got = {}

    def ask(rows, name):
        for x in lingarr.translate(job["kind"], job["arr_id"], name, job["src"], job["dst"], rows):
            i = x.get("position")
            if isinstance(i, int) and 0 <= i < len(lines) and not bad(lines[i], x.get("line") or ""):
                got[str(i)] = x["line"]
        tmp = path.with_suffix(".part")
        tmp.write_text(json.dumps(got, ensure_ascii=False), encoding="utf-8")
        tmp.replace(path)

    parts = [range(n, min(n + PART, len(lines))) for n in range(0, len(lines), PART)]
    for n, part in enumerate(parts, 1):
        if settings.get("paused"):
            raise clients.Problem("Paused in the middle of a translation. What was finished is kept")
        now.update(file_id=job["file_id"], title=job["title"], part=n, parts=len(parts))
        rows = [{"position": i, "line": lines[i]} for i in part if str(i) not in got]
        if rows:
            ask(rows, f"{job['title']} · {n}/{len(parts)}")
            if n == 1 and len(got) < 0.5 * len(rows):       # don't pay for the rest of something that doesn't work
                forget(job["key"])
                return f"Lingarr translated only {len(got)} of the first {len(rows)} lines"
    left = [i for i in range(len(lines)) if str(i) not in got]
    if left:
        ask([{"position": i, "line": lines[i]} for i in left], f"{job['title']} · the last {len(left)}")
        left = [i for i in left if str(i) not in got]
    if len(left) > max(2, len(lines) // 100):
        return f"{len(left)} of {len(lines)} lines weren't translated"
    if left:                 # a name, a song, a word a model won't write: better in the other language than gone
        got.update({str(i): lines[i] for i in left})
        path.write_text(json.dumps(got, ensure_ascii=False), encoding="utf-8")
    return None

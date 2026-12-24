"""Reads subtitles and judges them: is it the right language, a normal one, whole, and in time?

Nothing here changes a file. Changing is done by Bazarr, ffsubsync and subcleaner; this is how
Curatorr finds out whether they did it well.
"""
import re
from collections import Counter

import numpy as np

TIME = re.compile(r"(\d+):(\d\d):(\d\d)[,.](\d{1,3})\s*-->\s*(\d+):(\d\d):(\d\d)[,.](\d{1,3})")
TAGS = re.compile(r"<[^>]+>|\{\\[^}]*\}")
SPEAKER = re.compile(r"^[-–\s]*[A-ZÅÄÖÉÜ][A-ZÅÄÖÉÜ0-9 .'#&-]{1,30}:(\s|$)")
BROKEN = re.compile(r"Ã[¥¤¶©¨Ÿ…„–]|â€|\ufffd")


def decode(raw: bytes) -> str:
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return raw.decode("utf-16", "replace")
    for enc in ("utf-8-sig", "cp1252"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("latin-1")


def parse(text: str) -> list[tuple[float, float, str]]:
    cues, cur = [], None
    for line in text.replace("\r", "").split("\n"):
        m = TIME.search(line)
        if m:
            g = [int(x) for x in m.groups()]
            a = g[0] * 3600 + g[1] * 60 + g[2] + int(m[4].ljust(3, "0")) / 1000
            b = g[4] * 3600 + g[5] * 60 + g[6] + int(m[8].ljust(3, "0")) / 1000
            if cur and cur[2] and cur[2][-1].strip().isdigit():
                cur[2].pop()
            cur = [a, b, []]
            cues.append(cur)
        elif cur is not None and line.strip():
            cur[2].append(line)
    out = [(a, b, TAGS.sub("", "\n".join(t)).strip()) for a, b, t in cues]
    return sorted((c for c in out if c[2]), key=lambda c: c[0])


def read(path) -> list[tuple[float, float, str]]:
    with open(path, "rb") as f:
        return parse(decode(f.read()))


def write(cues) -> str:
    def ts(x):
        ms = round(x * 1000)
        return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"
    return "\n".join(f"{i}\n{ts(a)} --> {ts(b)}\n{t}\n" for i, (a, b, t) in enumerate(cues, 1))


def only_sound(text: str) -> bool:
    """A cue that holds nothing but a description of a sound, like [door slams] or ♪."""
    left = re.sub(r"\[[^\]]*\]|\([^)]*\)|[♪♫#*\-–\s.:]", "", text, flags=re.S)
    return not left


def is_cue_hi(text: str) -> bool:
    return bool(re.search(r"\[[^\]]+\]", text)) or only_sound(text) or \
        any(SPEAKER.match(line) for line in text.split("\n")) or \
        bool(re.match(r"^[-–\s]*\([^)]+\)", text))


def hi_share(cues) -> float:
    return sum(is_cue_hi(c[2]) for c in cues) / len(cues) if cues else 0.0


_model = None


def language(cues) -> tuple[str | None, float]:
    """The language of the text itself, whatever the file name says."""
    global _model
    text = " ".join(c[2] for c in cues if not only_sound(c[2])).replace("\n", " ")
    if len(text) < 120:
        return None, 0.0
    if _model is None:
        import py3langid
        _model = py3langid
    # several samples vote, so that a song or a scene in another language doesn't decide
    n = max(1, min(12, len(text) // 600))
    step = len(text) // n
    votes = Counter(_model.classify(text[i * step:i * step + 600].lower())[0] for i in range(n))
    lang, count = votes.most_common(1)[0]
    from .langs import norm
    return norm(lang), count / n


# Real, correct translations of the same film lie up to 0.6 s apart: one translator starts a line at the first sound, another at the cut.
WHOLE, PART = 0.7, 0.9
FS = 10   # samples per second when two subtitles are laid on top of each other


def _signal(cues, length):
    s = np.zeros(length, dtype=np.float32)
    for a, b, _ in cues:
        s[int(a * FS):max(int(a * FS) + 1, int(min(b, a + 8) * FS))] = 1.0
    return s


def _best_shift(x, y, reach):
    """How far y has to move to lie best on x, how well it lies there, and how much better that is than elsewhere."""
    x, y = x - x.mean(), y - y.mean()
    norm = float(np.sqrt((x * x).sum() * (y * y).sum()))
    if norm == 0:
        return 0.0, 0.0, 0.0
    n = 1 << (len(x) + len(y) - 1).bit_length()
    c = np.fft.irfft(np.fft.rfft(x, n) * np.conj(np.fft.rfft(y, n)), n) / norm
    r = int(reach * FS)
    c = np.concatenate([c[-r:], c[:r + 1]])
    i = int(c.argmax())
    away = np.concatenate([c[:max(0, i - 2 * FS)], c[i + 2 * FS + 1:]])
    return (i - r) / FS, float(c[i]), float(c[i] - (away.max() if len(away) else 0))


def compare(cues, ref) -> dict:
    """Lays a subtitle on top of one that is known to be in time with the film.

    in_sync    every part of the film fits as it is
    shifted    the whole subtitle is early or late by the same amount
    drifts     it slides away over time, usually another framerate
    different  it doesn't belong to this version of the film
    unclear    too few lines to tell
    """
    cues = [c for c in cues if not only_sound(c[2])]
    ref = [c for c in ref if not only_sound(c[2])]
    if len(cues) < 12 or len(ref) < 12:
        return {"verdict": "unclear", "fit": 0, "shift": 0, "parts": []}
    length = int((max(cues[-1][1], ref[-1][1]) + 2) * FS)
    a, b = _signal(ref, length), _signal(cues, length)
    shift, fit, clear = _best_shift(a, b, 120)
    parts, n = [], max(2, min(8, len(ref) // 12))
    edge = [ref[i * len(ref) // n][0] for i in range(n)] + [ref[-1][1] + 1]
    for i in range(n):
        lo, hi = int(edge[i] * FS), min(length, int(edge[i + 1] * FS))
        pad = 20 * FS
        lo2, hi2 = max(0, lo - pad), min(length, hi + pad)
        x, y = a[lo2:hi2], b[lo2:hi2]
        if y.sum() < 5 * FS or x.sum() < 5 * FS:
            parts.append(None)
            continue
        s, f, _ = _best_shift(x, y, 15)
        parts.append((round(s, 1), round(f, 2)))
    known = [p for p in parts if p]
    out = {"fit": round(fit, 2), "clear": round(clear, 2), "shift": round(shift, 1), "parts": parts}
    fits = [p for p in known if abs(p[0]) <= PART and p[1] >= 0.35]
    empty = len(parts) - len(known)
    if known and len(fits) >= len(known) - (1 if len(known) >= 6 else 0) and empty <= len(parts) // 4 and abs(shift) <= WHOLE:
        out["verdict"] = "in_sync"
    elif fit >= 0.35 and clear >= 0.12 and abs(shift) > WHOLE and \
            sum(abs(p[0] - shift) <= PART or abs(shift) > 14 for p in known) >= len(known) - 1:
        out["verdict"] = "shifted"
    elif known and sum(p[1] >= 0.35 for p in known) >= max(2, len(known) // 2):
        out["verdict"] = "drifts"
    else:
        out["verdict"] = "different"
    return out


def judge(cues, lang, duration, ref=None, ref_is_sdh=False) -> dict:
    """Everything that has to be true before a subtitle counts as the good one for its language."""
    from .langs import label, same
    r = {"cues": len(cues), "hi": round(hi_share(cues), 3), "problems": [], "sync": None}
    p = r["problems"]
    if not cues:
        p.append("empty")
        return r
    text = "\n".join(c[2] for c in cues)
    found, sure = language(cues)
    r["language"] = found
    if found and sure >= 0.6 and not same(found, lang):
        p.append(f"text is {label(found)}, not {label(lang)}")
    if len(BROKEN.findall(text)) > 2:
        p.append("broken characters")
    # share alone would call a film with three signs in brackets SDH
    if r["hi"] >= 0.04 and sum(is_cue_hi(c[2]) for c in cues) >= 6:
        p.append("SDH")
    minutes = (duration or cues[-1][1]) / 60
    lines = [c for c in ref or [] if not only_sound(c[2])]
    if ref and len(lines) >= 12:
        if len(cues) < 0.45 * len(lines):
            p.append(f"only {len(cues)} lines where the film's own has {len(lines)}")
        r["sync"] = compare(cues, ref)
        if r["sync"]["verdict"] == "different":
            p.append("doesn't belong to this version")
        elif r["sync"]["verdict"] in ("shifted", "drifts"):
            p.append("out of sync")
    elif minutes > 15 and len(cues) / minutes < 1.2:
        p.append(f"only {len(cues)} lines")
    if duration:
        if cues[-1][0] > duration + 20:
            p.append("runs past the end of the film")
        elif not ref and cues[-1][1] < 0.6 * duration:
            p.append("stops long before the end")
    return r


def role(cues, track=None, siblings=()) -> str:
    """regular, sdh or forced – by the flags, the name and the text itself."""
    t = track or {}
    name = (t.get("name") or "").lower()
    lines = [c for c in cues if not only_sound(c[2])]
    most = max(siblings, default=0)
    if t.get("forced") or re.search(r"\bforced\b|signs|songs only|foreign parts", name) or (most > 60 and len(lines) < 0.3 * most):
        # a wrongly set forced flag on a full track is common; the number of lines decides
        if not (t.get("forced") and lines and (not most or len(lines) > 0.6 * most) and len(lines) > 200):
            return "forced"
    if t.get("hi") or re.search(r"\bsdh\b|\bcc\b|hearing", name) or (hi_share(cues) >= 0.04 and sum(is_cue_hi(c[2]) for c in cues) >= 6):
        return "sdh"
    return "regular"

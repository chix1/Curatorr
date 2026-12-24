"""Makes small real video files and subtitles with known faults. Nothing here comes from a real film."""
import random
import subprocess
from pathlib import Path

PAIRS = """Where have you been all night?|Var har du varit hela natten?
I was waiting for you at the station.|Jag väntade på dig vid stationen.
You should have called me first.|Du borde ha ringt mig först.
There is something I need to tell you.|Det är något jag måste berätta för dig.
We don't have much time left.|Vi har inte mycket tid kvar.
Did anyone see you leave the house?|Såg någon när du lämnade huset?
No, I made sure that nobody was there.|Nej, jag såg till att ingen var där.
Then why are you shaking like that?|Varför skakar du så där då?
Because I found the letter you were hiding.|För att jag hittade brevet som du gömde.
That letter was never meant for you.|Det brevet var aldrig menat för dig.
Everything he wrote was about my father.|Allt han skrev handlade om min pappa.
Your father was a good man, remember that.|Din pappa var en bra människa, kom ihåg det.
Close the door before somebody hears us.|Stäng dörren innan någon hör oss.
I can't keep doing this any longer.|Jag kan inte fortsätta med det här längre.
Nobody asked you to come with me.|Ingen bad dig att följa med mig.
The train leaves early in the morning.|Tåget går tidigt i morgon bitti.
Then we have to pack our things tonight.|Då måste vi packa våra saker i kväll.
What about the money under the floor?|Hur blir det med pengarna under golvet?
Leave it, they will be looking for it.|Lämna dem, de kommer att leta efter dem.
I have never been so afraid in my life.|Jag har aldrig varit så rädd i hela mitt liv.
Give me your hand and don't let go.|Ge mig din hand och släpp inte taget.
Do you think we will ever come back here?|Tror du att vi någonsin kommer tillbaka hit?
Maybe when the war is finally over.|Kanske när kriget äntligen är över.
Listen, somebody is walking on the stairs.|Lyssna, någon går i trappan.""".split("\n")
SOUNDS = ["[door slams]", "[footsteps approaching]", "(sighs)", "[thunder rumbling]", "♪♪"]


def timeline(minutes=20, seed=1, every=6.0):
    """When people speak: (start, end, line number)."""
    r, t, out = random.Random(seed), 8.0, []
    while t < minutes * 60 - 20:
        n = r.randint(2, 7)
        for _ in range(n):
            d = r.uniform(1.2, 3.8)
            out.append((t, t + d, r.randrange(len(PAIRS))))
            t += d + r.uniform(0.1, 1.2)
        t += r.expovariate(1 / every) + 1.5
    return [x for x in out if x[1] < minutes * 60 - 5]


def cues(times, lang="en", seed=2, sdh=False, loose=False, shift=0.0, scale=1.0, forced=False):
    """A subtitle for the timeline. loose: another translator, so lines are merged, left out and a bit off."""
    r, out = random.Random(seed), []
    col = 0 if lang == "en" else 1
    i = 0
    while i < len(times):
        a, b, n = times[i]
        text = PAIRS[n].split("|")[col]
        if loose:
            if r.random() < 0.10:
                i += 1
                continue
            if r.random() < 0.18 and i + 1 < len(times) and times[i + 1][0] - b < 1:
                i += 1
                b = times[i][1]
                text += "\n" + PAIRS[times[i][2]].split("|")[col]
            a, b = a + r.uniform(-.2, .25), b + r.uniform(-.2, .5)
        if sdh and r.random() < 0.2:
            text = r.choice(["MARTHA: ", "OLD MAN: ", "[whispering] "]) + text
        out.append((a, b, text))
        if sdh and r.random() < 0.15:
            out.append((b + .02, b + .09, r.choice(SOUNDS)))
        i += 1
    if forced:
        out = out[::20]
    return [(a * scale + shift, b * scale + shift, t) for a, b, t in out if a * scale + shift > 0]


def srt(rows) -> str:
    def ts(x):
        ms = round(x * 1000)
        return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"
    return "\n".join(f"{i}\n{ts(a)} --> {ts(b)}\n{t}\n" for i, (a, b, t) in enumerate(rows, 1))


def video(out, minutes=20, codec="libx264", colour=None, size="1280x720", hdr=False, cache={}):
    key = (minutes, codec, colour, size, hdr)
    if key not in cache:
        p = Path(out).parent / f"base-{abs(hash(key))}.mkv"
        cmd = ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"testsrc2=s={size}:r=2:d={minutes * 60}", "-c:v", codec, "-preset", "ultrafast",
               "-b:v", "400k", "-g", "20"]
        if codec == "libx265":
            x = "log-level=none"
            if hdr:
                x += (":colorprim=bt2020:transfer=smpte2084:colormatrix=bt2020nc:hdr10=1:repeat-headers=1:max-cll=1000,400:"
                      "master-display=G(13250,34500)B(7500,3000)R(34000,16000)WP(15635,16450)L(10000000,50)")
            cmd += ["-x265-params", x, "-pix_fmt", "yuv420p10le" if hdr else "yuv420p"]
        else:
            cmd += ["-pix_fmt", "yuv420p"]
        if colour:
            cmd += ["-color_primaries", colour, "-color_trc", colour, "-colorspace", colour]
        subprocess.run([*cmd, str(p)], check=True)
        cache[key] = p
    return cache[key]


def film(path, minutes=20, voice=None, audio=(("eng", "English", ""),), subs=(), title=None, tags=True, **kw):
    """audio: (language, name, flags). subs: (language, name, rows, flags)."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    base = video(path.parent.parent / "x", minutes, **kw)
    cmd = ["ffmpeg", "-v", "error", "-y", "-i", str(base)]
    for i, _ in enumerate(audio):
        cmd += ["-i", str(voice)] if voice else ["-f", "lavfi", "-i", f"sine=f={300 + 100 * i}:r=48000:d={minutes * 60}"]
    texts = []
    for n, s in enumerate(subs):
        p = path.parent / f"tmp{n}.srt"
        p.write_text(srt(s[2]), encoding="utf-8")
        texts.append(p)
        cmd += ["-i", str(p)]
    cmd += ["-map", "0:v"] + [x for i in range(len(audio) + len(subs)) for x in ("-map", str(i + 1))]
    mp4 = path.suffix == ".mp4"
    cmd += ["-c:v", "copy", "-c:a", "ac3", "-ac", "2", "-b:a", "64k", "-c:s", "mov_text" if mp4 else "srt"]
    for i, (lang, name, flags) in enumerate(audio):
        cmd += [f"-metadata:s:a:{i}", f"language={lang}", f"-metadata:s:a:{i}", f"title={name}", f"-disposition:a:{i}", flags or ("default" if i == 0 else "0")]
    for i, s in enumerate(subs):
        cmd += [f"-metadata:s:s:{i}", f"language={s[0]}", f"-metadata:s:s:{i}", f"title={s[1]}", f"-disposition:s:{i}", s[3] if len(s) > 3 else "0"]
    if title:
        cmd += ["-metadata", f"title={title}"]
    if tags:
        cmd += ["-metadata", "COMMENT=Ripped by somebody, www.example.com"]
    subprocess.run([*cmd, str(path)], check=True)
    for p in texts:
        p.unlink()
    return path


def sup(rows, path):
    """A picture subtitle (PGS): a small grey box for every line, with the timing of the lines."""
    import struct

    def seg(kind, at, body=b""):
        return b"PG" + struct.pack(">IIBH", int(at * 90000), 0, kind, len(body)) + body
    out, n = b"", 0
    rle = b"".join(b"\x01" * 60 + b"\x00\x00" for _ in range(20))
    for a, b, _ in rows:
        n += 1
        pcs = struct.pack(">HHBHBBBB", 1280, 720, 0x10, n, 0x80, 0, 0, 1) + struct.pack(">HBBHH", 0, 0, 0, 600, 650)
        wds = struct.pack(">BBHHHH", 1, 0, 600, 650, 60, 20)
        pds = struct.pack(">BB", 0, 0) + bytes([1, 180, 128, 128, 255])
        ods = struct.pack(">HBB", 0, 0, 0xC0) + (len(rle) + 4).to_bytes(3, "big") + struct.pack(">HH", 60, 20) + rle
        out += seg(0x16, a, pcs) + seg(0x17, a, wds) + seg(0x14, a, pds) + seg(0x15, a, ods) + seg(0x80, a)
        n += 1
        out += seg(0x16, b, struct.pack(">HHBHBBBB", 1280, 720, 0x10, n, 0, 0, 0, 0)) + seg(0x17, b, wds) + seg(0x80, b)
    Path(path).write_bytes(out)


def voice(times, minutes, path):
    """Sound that a speech detector takes for speech, whenever somebody speaks in the timeline."""
    import wave

    import numpy as np
    sr = 16000
    x = np.random.default_rng(0).normal(0, 30, minutes * 60 * sr)
    for a, b, _ in times:
        s = np.arange(int(a * sr), int(b * sr)) / sr
        ph = 2 * np.pi * np.cumsum(130 + 20 * np.sin(2 * np.pi * 3 * s)) / sr
        v = sum(np.sin(k * ph) / (1 + ((k * 130 - 600) / 300) ** 2 + 0.2 * k ** .5) for k in range(1, 25))
        x[int(a * sr):int(b * sr)] += 6000 * v * (0.6 + 0.4 * np.sin(2 * np.pi * 4 * s))
    with wave.open(str(path), "wb") as w:
        w.setparams((1, 2, sr, 0, "NONE", ""))
        w.writeframes(np.clip(x, -32000, 32000).astype("<i2").tobytes())
    return path

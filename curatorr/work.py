"""One visit to one file. Everything the file needs is done while its disk is awake, in one go."""
import json
import os
import re
import shutil
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

from . import clients, db, facts as F, paths, rules, settings, sidecars, subs, tools, translate, vault
from .langs import label, norm, same, three

DAY = 86400


class Later(Exception):
    """Not a failure: the file is left as it is and looked at again."""

    def __init__(self, reason, hours=24.0, state="waiting"):
        super().__init__(reason)
        self.reason, self.hours, self.state = reason, hours, state


class Ask(Exception):
    """Only the owner can decide this."""

    def __init__(self, reason, actions=(), key=""):
        super().__init__(reason)
        self.reason, self.actions, self.key = reason, list(actions), key      # key: what “It's fine” says yes to, and nothing else


class Visit:
    def __init__(self, file_id, step=lambda text, pct=None: None, force=False, for_real=False):
        self.s = settings.all_()
        self.auto = for_real or self.s["mode"] == "auto"      # for_real: this one file, while the rest is still in preview
        self.file = db.one("SELECT * FROM file WHERE id=?", (file_id,))
        for k in ("episodes", "episode_ids", "arr", "memo"):
            self.file[k] = db.js(self.file[k], {} if k in ("arr", "memo") else [])
        self.title = db.one("SELECT * FROM title WHERE id=?", (self.file["title_id"],))
        self.kind = self.title["kind"]
        self.memo = self.file["memo"]
        self.step, self.force = step, force
        self.owner = vault.owner(self.title, self.file)
        self.path = paths.local(self.file["path"], self.kind)
        self.plan: list[dict] = []      # what would be done, shown in preview and on the file's page
        self.f: dict = {}
        self.need, self.nice = rules.languages_needed(self.title, self.s)
        self.changed_video = False
        self.new_container = False
        self.touched_subs = False
        self.asked_bazarr: set[str] = set()       # languages Bazarr's own hook has just searched for

    # -- helpers ---------------------------------------------------------------------------------------------------

    def log(self, program, text, level="info", **detail):
        db.log(program, text, level, file=self.file, detail=detail or None)

    def will(self, what, why="", kind="", size=0):
        """kind and size: for adding up what the whole library would get."""
        self.plan.append({"what": what, "why": why, **({"kind": kind} if kind else {}), **({"size": size} if size else {})})

    def weight(self, index) -> int:
        """Bytes a track takes. Files that don't say are counted by their bitrate."""
        t = next(t for t in self.f["audio"] + self.f["subtitles"] if t["index"] == index)
        return t["bytes"] or int((t["bitrate"] or 0) * self.f["duration"] / 8)

    def ok(self, key) -> bool:
        return key in self.memo.get("accepted", [])

    def save(self, **kw):
        db.update("file", self.file["id"], memo=self.memo, updated=time.time(), **kw)
        db.notify("file", self.file["id"])

    @property
    def bazarr_id(self):
        return self.title["arr_id"] if self.kind == "movie" else (self.file["episode_ids"] or [None])[0]

    @property
    def bazarr_kind(self):
        return "movie" if self.kind == "movie" else "episode"

    @property
    def age_days(self):
        try:
            added = datetime.fromisoformat((self.file["added"] or "").replace("Z", "+00:00"))
            return (datetime.now(timezone.utc) - added).total_seconds() / DAY
        except (ValueError, TypeError):
            return 999

    def stamp(self):
        return f"{self.f['size']}:{self.f['mtime_ns']}"

    # -- the visit -------------------------------------------------------------------------------------------------

    def run(self):
        """Does the work and writes down how the file is left."""
        state, reason, actions, hours = "done", None, [], None
        try:
            self._run()
            if self.f.get("nlink", 1) > 1 and self.pending:
                raise Later("still seeding", 24, "seeding")
            if not self.auto and self.plan:
                state, reason = "planned", f"{len(self.plan)} things to do"
        except Later as e:
            state, reason, hours = e.state, e.reason, e.hours
        except Ask as e:
            state, reason, actions = "needs", e.reason, e.actions
            self.memo["asked"] = e.key
        except tools.Stopped:
            # stopped by hand: not the same file again right away. When everything stops, it is simply next.
            state, reason, hours = "queued", "stopped", 0 if settings.get("paused") or tools.closing() else 20
        except clients.Problem as e:
            state, reason, hours = "waiting", str(e), 1
            self.log("curatorr", str(e), "warning")
        except tools.ToolError as e:
            tries = self.file["tries"] + 1
            db.update("file", self.file["id"], tries=tries)
            self.log(e.tool, str(e), "error")
            state, reason, hours = ("needs", str(e), None) if tries >= 3 else ("waiting", str(e), 24 * tries)
            actions = ["retry"] if tries >= 3 else []
        flags = [x for x in self.memo.pop("quality", []) if not self.ok(f"flag:{x['text']}")]
        self.save(state=state, flags=flags or None, reason=reason, actions=actions, plan=self.plan, goal=self.goal(), rules=rules.signature(self.title, self.file, self.s),
                  next_at=time.time() + (hours or 0) * 3600 if hours is not None else 0, visited=time.time(),
                  **({"tries": 0} if state in ("done", "planned") else {}))
        return state, reason

    def _run(self):
        self.pending = False
        if not self.path or not os.path.exists(self.path):
            if paths.root_missing(self.file["path"], self.kind):
                raise Later("the media folder isn't there", 1)
            raise Later("the file isn't where Radarr/Sonarr says", 6)
        self.step("reading")
        self.f = F.read(self.path)
        self.remember()
        self.health()
        a = self.audio = rules.audio(self.f, self.title["original_language"], self.file["arr"].get("languages") or [], self.s)
        self.memo["quality"] = rules.quality(self.f, self.title, self.file["runtime"] or self.title["runtime"], a, self.s)
        if self.memo.get("glitches"):
            self.memo["quality"].insert(0, {"kind": "picture", "text": f"{self.memo['glitches']} picture errors"})
        self.secure()
        later = None
        try:
            self.subtitles()
        except Later as e:   # a missing subtitle doesn't stop the rest
            later = e
        except Ask as e:
            later = e
        self.finish()
        if self.touched_subs or self.changed_video:
            self.announce()
        self.remember()
        if later:
            raise later
        if a["problem"] and (not a["problem"].startswith("no ") or not self.f["audio"]) and not self.ok("audio"):
            raise Ask(a["problem"], ["replace", "fine"], key="audio")

    def remember(self):
        slim = json.loads(json.dumps(self.f))
        db.update("file", self.file["id"], facts=slim, size=self.f["size"], mtime_ns=self.f["mtime_ns"], nlink=self.f["nlink"],
                  seen_size=self.f["size"], disk=F.disk_of(self.path))

    # -- 1. is it whole? -------------------------------------------------------------------------------------------

    def health(self):
        if self.memo.get("health") == self.stamp() or self.ok("broken"):
            return
        self.step("checking that it plays")
        bad = damage(self.path, self.f)
        self.memo.pop("glitches", None)
        if bad:   # one sign is not proof. Read the whole file before calling it broken.
            self.step("reading the whole file, something looked wrong")
            proof, glitches = damage_proof(self.path, self.f)
            if proof:
                self.broken(proof)
            elif glitches:
                self.memo["glitches"] = glitches
            self.log("ffmpeg", f"Looked damaged at first ({bad}). Read the whole file: " + (
                f"{glitches} picture errors, but it plays to the end" if glitches else "it is fine"), "warning" if glitches else "info")
        self.memo["health"] = self.stamp()

    def broken(self, why):
        self.log("curatorr", f"Broken file: {why}", "error")
        self.secure_sidecars()
        if not self.auto:
            self.will("Block this release and get another one", why, "Broken files get another copy")
            raise Ask(f"broken: {why}", ["replace", "fine"], key="broken")
        if not self.s["replace_broken"]:
            raise Ask(f"broken: {why}", ["replace", "fine"], key="broken")
        from . import replace
        replace.start(self.file["id"], why, automatic=True)
        raise Later("a new copy is on its way", 24)

    def unreadable(self):
        """mkvtoolnix skipped damaged data. That may be a blink in the picture or half the film, so look before judging."""
        if self.ok("damaged"):
            return
        self.step("reading the whole file, part of it is damaged")
        proof, _ = damage_proof(self.path, self.f)
        if proof:
            self.broken(proof)
        raise Ask("a small part of the file is damaged, so a rewrite would lose it", ["replace", "fine"], key="damaged")

    # -- 2. nothing may be lost: copy every subtitle to the archive ------------------------------------------------

    def secure(self):
        self.secure_sidecars()
        self.tracks: dict[int, dict] = {}       # embedded track index -> archive row
        have = self.memo.get("vaulted") or {}
        rows = {r["id"]: r for r in vault.list_(self.owner)}
        if have.get("stamp") == self.stamp():
            self.tracks = {int(i): rows[v] for i, v in have["tracks"].items() if v in rows and os.path.exists(rows[v]["path"])}
            if len(self.tracks) == len(have["tracks"]):
                return
        text = [t for t in self.f["subtitles"] if t["text"]]
        mine = [t for t in text if not t["language"] or any(same(t["language"], x) for x in self.s["languages"])]
        if not mine and text:
            mine = [max(text, key=lambda t: t["count"] or 0)]     # any language tells when people speak
        if not mine:
            if self.auto and not text and self.f["subtitles"]:
                self.picture_timing()
            return
        if not self.auto:
            self.will("Copy the subtitles inside the file to the archive", f"{len(mine)} tracks")
            return
        self.step("copying the subtitles inside the file to the archive")
        with tempfile.TemporaryDirectory(dir=db.CONFIG) as tmp:
            try:
                got = extract(self.path, self.f["container"], mine, tmp)
            except tools.ToolError as e:
                if not e.damaged:
                    raise
                self.unreadable()
                return          # accepted as it is: nothing is archived, so nothing will be removed either
            counts = {t["index"]: len([c for c in subs.read(p) if not subs.only_sound(c[2])]) for t, p, _ in got}
            for t, p, original in got:
                cues = subs.read(p)
                others = [counts[o["index"]] for o in mine if o is not t and o["language"] == t["language"]]
                role = subs.role(cues, t, others)
                lang = t["language"] or subs.language(cues)[0]
                if original:    # styled subtitles: the archive also keeps them the way they were
                    vault.put_file(self.owner, lang, role, "embedded", original, source=self.stamp(), note=t["name"] or "")
                self.tracks[t["index"]] = vault.put_file(self.owner, lang, role, "embedded", p, source=self.stamp(), note=t["name"] or "")
        self.memo["vaulted"] = {"stamp": self.stamp(), "tracks": {i: r["id"] for i, r in self.tracks.items()}}
        self.memo["proof"] = [r["id"] for r in self.tracks.values()]
        self.save()
        self.log("mkvextract" if self.f["container"] == "mkv" else "ffmpeg", f"{len(self.tracks)} subtitles copied to the archive")

    def picture_timing(self):
        """Only picture subtitles inside: nobody can read them here, but when they are shown is proof enough for timing."""
        if self.memo.get("pictures") == self.stamp():
            return
        orig = self.title["original_language"]
        t = max((t for t in self.f["subtitles"] if t["image"] and not t["forced"]), default=None,
                key=lambda t: (same(t["language"], orig), any(same(t["language"], x) for x in self.s["languages"]), t["bytes"] or 0))
        self.memo["pictures"] = self.stamp()
        if not t:
            return
        self.step("reading when the picture subtitles are shown")
        cues = shown(self.path, t["index"])
        if len(cues) >= 12:
            data = "".join(f"{i}\n{srt_time(a)} --> {srt_time(b)}\n(picture {i}) shown\n\n" for i, (a, b) in enumerate(cues, 1)).encode()
            r = vault.put(self.owner, t["language"], "timing", "embedded", data, source=self.stamp(), note="when the picture subtitles are shown")
            self.memo["proof"] = [r["id"]]
            self.log("ffprobe", f"Timing taken from the picture subtitles ({len(cues)})")

    def secure_sidecars(self):
        """Also in preview: a copy in the archive changes nothing in the library, and saves what a replaced file would take with it."""
        for sc in sidecars.find(self.path):
            if os.path.getsize(sc["path"]) < 30_000_000:
                cues = subs.read(sc["path"]) if sc["ext"] == "srt" else []
                role = "forced" if sc["forced"] else "sdh" if sc["sdh"] else subs.role(cues) if cues else "regular"
                vault.put_file(self.owner, sc["language"], role, "next to the file", sc["path"], source=self.memo.get("vaulted", {}).get("stamp", ""),
                               note=sc["name"])

    # -- 3. one good subtitle per language -------------------------------------------------------------------------

    def reference(self, lang=None):
        """A subtitle that is certainly in time: one that came inside the video. Any language will do."""
        rows = list(self.tracks.values()) or [r for i in self.memo.get("proof", []) if (r := db.one("SELECT * FROM vault WHERE id=?", (i,)))]
        rows = [r for r in rows if r["role"] != "forced" and (r["cues"] or 0) >= 12 and r["codec"] == "srt" and os.path.exists(r["path"])]
        if rows:
            orig = self.title["original_language"]
            best = max(rows, key=lambda r: (same(r["lang"], lang), same(r["lang"], orig), r["cues"]))
            return subs.read(best["path"]), best
        # nothing inside the video: a subtitle already approved for this very file is the next best
        for other, got in self.approved.items():
            if other != lang and got and (got.get("sync") or {}).get("verdict") == "in_sync" and got.get("proof"):
                return subs.read(got["path"]), {"path": got["path"], "lang": other, "role": "regular"}
        return None, None

    def look(self, lang) -> dict | None:
        """The best subtitle next to the file for this language, judged."""
        found = []
        ref, row = self.reference(lang)
        for sc in sidecars.find(self.path):
            if sc["ext"] != "srt" or sc["forced"] or not same(sc["language"], lang):
                continue
            j = subs.judge(subs.read(sc["path"]), lang, self.f["duration"], ref)
            j.update(path=sc["path"], name=sc["name"], proof=bool(ref), tagged_sdh=sc["sdh"], plain=sc["plain"])
            if sc["sdh"] and "SDH" not in j["problems"]:
                j["mislabelled"] = True       # already a normal one, only the name says otherwise
            found.append(j)
        # Prefer no problems, then the plain name, then most lines.
        found.sort(key=lambda j: (len(j["problems"]), bool(j.get("tagged_sdh")), not j["plain"], -j["cues"]))
        self.beside[lang] = found
        return found[0] if found else None

    def subtitles(self):
        self.beside: dict[str, list] = {}
        self.approved: dict[str, dict | None] = {}
        wait: list[Exception] = []
        # the language with most to go on first: it proves the timing of the other, or is translated from
        for lang in sorted([*self.need, *self.nice], key=lambda x: (not any(same(r["lang"], x) for r in self.tracks.values()),
                                                                    not any(same(sc["language"], x) for sc in sidecars.find(self.path)))):
            self.step(f"{label(lang)} subtitle")
            try:
                self.approved[lang] = self.settle(lang)
            except (Later, Ask, clients.Problem) as e:
                self.approved[lang] = None
                if isinstance(e, clients.Problem):      # Bazarr is down or out of providers: the rest of the visit goes on
                    self.log("bazarr", str(e), "warning")
                    e = Later(f"no {label(lang)} subtitle yet. {e}", 12)
                if lang in self.need:
                    wait.append(e)
        if self.auto:
            if doubt := self.disagree():
                wait.append(doubt)
            else:
                self.surplus()
        self.save()
        asks = [e for e in wait if isinstance(e, Ask)]
        if asks:
            raise asks[0]
        if wait:
            raise wait[0]

    def disagree(self) -> Exception | None:
        """Two subtitles and nothing inside the file to measure them against: then they are measured against each other. When they
        don't follow each other, the sound decides which one is right, and the other is synced to it."""
        got = [(x, g) for x, g in self.approved.items() if g and g.get("path") and not g["problems"]]
        if len(got) < 2 or any(g.get("proof") for _, g in got) or self.ok("follow"):
            return None
        pair = "+".join(hash_(Path(g["path"]).read_bytes()) for _, g in got[:2])
        if self.memo.get("agree") == pair:
            return None
        (la, a), (lb, b) = got[:2]
        if subs.compare(subs.read(b["path"]), subs.read(a["path"]))["verdict"] in ("in_sync", "unclear"):
            self.memo["agree"] = pair
            return None
        self.step("two subtitles don't follow each other, listening to the film")
        right = [(x, g) for x, g in ((la, a), (lb, b)) if self.fits_sound(g["path"])]
        if len(right) == 1:
            good, bad = right[0][0], lb if right[0][0] == la else la
            fixed = self.synced(Path(self.approved[bad]["path"]).read_bytes(), {"path": right[0][1]["path"]})
            self.log("ffsubsync", f"{label(good)} follows the sound, {label(bad)} doesn't" + (". Synced" if fixed else ""), "success" if fixed else "warning")
            if fixed:
                self.approved[bad]["path"] = self.place(bad, fixed)
                self.tidy(bad, self.approved[bad])
                return None
        self.approved = {x: None if x in (la, lb) and x not in [r[0] for r in right] else g for x, g in self.approved.items()}
        return Ask(f"{label(la)} and {label(lb)} subtitles don't follow each other", ["fine", "wait"], key="follow")

    def fits_sound(self, path) -> bool:
        with tempfile.TemporaryDirectory(dir=db.CONFIG) as tmp:
            out = Path(tmp) / "out.srt"
            try:
                tools.run(["ffsubsync", self.path, "-i", path, "-o", out, "--max-offset-seconds", "120", "--reference-stream", "a:0"], timeout=3600)
            except tools.ToolError as e:
                self.log("ffsubsync", str(e), "warning")
                return False
            return out.exists() and subs.compare(subs.read(path), subs.read(out))["verdict"] == "in_sync"

    def settle(self, lang) -> dict:
        """The ladder. The first rung that gives a subtitle passing every check wins; a failed try changes nothing."""
        if self.auto and lang in self.memo.get("touched", []):
            self.bring_back(lang)
        cur = self.look(lang)
        if cur and not cur["problems"]:
            return self.tidy(lang, cur)
        if not self.auto:
            return self.preview(lang, cur)
        rows = [r for r in self.tracks.values() if same(r["lang"], lang) and r["codec"] == "srt"]
        for r in sorted((r for r in rows if r["role"] == "regular"), key=lambda r: -(r["cues"] or 0)):
            if got := self.try_text(lang, Path(r["path"]).read_bytes(), "taken from inside the file"):
                return self.tidy(lang, got)
        # an external one that only has the wrong timing, or sound descriptions left in it
        for j in self.beside[lang]:
            if j["problems"] == ["out of sync"] and (got := self.try_sync(lang, j["path"], "synced")):
                return self.tidy(lang, got)
        sdh = [Path(r["path"]).read_bytes() for r in sorted(rows, key=lambda r: -(r["cues"] or 0)) if r["role"] == "sdh"]
        sdh += [Path(j["path"]).read_bytes() for j in self.beside[lang] if set(j["problems"]) <= {"SDH", "out of sync"} and "SDH" in j["problems"]]
        for data in sdh:
            if got := self.from_sdh(lang, data):
                return self.tidy(lang, got)
        stamp = self.stamp()
        for r in reversed(vault.list_(self.owner)):      # the film was replaced: what the old file had may fit the new one
            if same(r["lang"], lang) and r["role"] == "regular" and r["codec"] == "srt" and r["source"] != stamp \
                    and not self.was_tried(f"vault:{r['sha'][:12]}:{stamp}"):
                self.tried(f"vault:{r['sha'][:12]}:{stamp}")
                if self.reference(lang)[0] and (got := self.try_text(lang, Path(r["path"]).read_bytes(), "from the archive", sync=True)):
                    return self.tidy(lang, got)
        return self.ask_bazarr(lang)

    def bring_back(self, lang):
        """Bazarr replaced an approved subtitle. The approved one comes back."""
        self.memo["touched"] = [x for x in self.memo["touched"] if x != lang]
        was, path = self.memo.get("approved", {}).get(lang), sidecars.name_for(self.path, lang)
        if not was or os.path.exists(path) and hash_(Path(path).read_bytes()) == was["sha"]:
            return
        r = db.one("SELECT * FROM vault WHERE owner=? AND sha LIKE ?", (self.owner, was["sha"] + "%"))
        if r and os.path.exists(r["path"]):
            self.place(lang, Path(r["path"]).read_bytes())
            self.log("curatorr", f"{label(lang)}: Bazarr had replaced the approved subtitle, it is back", "success")

    def preview(self, lang, cur):
        inside = [t for t in self.f["subtitles"] if same(t["language"], lang)]
        text = [t for t in inside if t["text"] and not t["forced"]]
        why = f"now: {', '.join(cur['problems'])}" if cur else ""
        if any(not t["hi"] for t in text):
            self.will(f"{label(lang)}: save the one inside the file", why, f"{label(lang)} subtitle taken from inside the file")
        elif text:
            self.will(f"{label(lang)}: make a normal one from the SDH inside the file", why, f"{label(lang)} subtitle made from SDH")
        elif cur and cur["problems"] == ["out of sync"]:
            self.will(f"{label(lang)}: sync it", why, f"{label(lang)} subtitle synced")
        elif cur and "SDH" in cur["problems"]:
            self.will(f"{label(lang)}: take the sound descriptions out", why, f"{label(lang)} subtitle made from SDH")
        else:
            self.will(f"{label(lang)}: get one through Bazarr", why, f"{label(lang)} subtitle looked for with Bazarr")
        return cur or {}

    # rungs

    def place(self, lang, data: bytes) -> str:
        path = sidecars.name_for(self.path, lang)
        if os.path.exists(path):
            vault.put_file(self.owner, lang, "regular", "next to the file", path, note=os.path.basename(path))
        sidecars.write(path, data, self.path)
        self.touched_subs = True
        return path

    def judged(self, lang, data: bytes, path=None):
        ref, _ = self.reference(lang)
        j = subs.judge(subs.parse(subs.decode(data)), lang, self.f["duration"], ref)
        j.update(path=path, proof=bool(ref), name=os.path.basename(path or ""), plain=True)
        return j

    def try_text(self, lang, data, how, sync=False):
        """Judge first, then write. Nothing lands next to the film that didn't pass."""
        j = self.judged(lang, data)
        if sync and j["problems"] == ["out of sync"]:
            data = self.synced(data, self.reference(lang)[1]) or data
            j = self.judged(lang, data)
        if j["problems"]:
            self.log("curatorr", f"{label(lang)} {how}: not used, {', '.join(j['problems'])}")
            return None
        j["path"] = self.place(lang, subs.decode(data).encode())
        j["name"] = os.path.basename(j["path"])
        self.log("curatorr", f"{label(lang)} subtitle {how}", "success", lines=j["cues"], sync=j["sync"])
        return j

    def synced(self, data, ref_row) -> bytes | None:
        """ffsubsync against the reference. Returns None when it made nothing usable."""
        if not ref_row:
            return None
        with tempfile.TemporaryDirectory(dir=db.CONFIG) as tmp:
            a, b = Path(tmp) / "in.srt", Path(tmp) / "out.srt"
            a.write_bytes(subs.decode(data).encode())
            ref = subs.read(ref_row["path"])
            for extra in ([], ["--gss"]):
                try:
                    tools.run(["ffsubsync", ref_row["path"], "-i", a, "-o", b, "--max-offset-seconds", "180", *extra], timeout=600)
                except tools.ToolError as e:
                    self.log("ffsubsync", str(e), "warning")
                    continue
                if b.exists() and subs.compare(subs.read(b), ref)["verdict"] == "in_sync":
                    return b.read_bytes()
        return None

    def try_sync(self, lang, path, how):
        _, ref = self.reference(lang)
        data = Path(path).read_bytes()
        out = self.synced(data, ref)
        if not out:
            self.log("ffsubsync", f"{label(lang)}: couldn't be synced for certain, left as it was")
            return None
        return self.try_text(lang, out, how)

    def from_sdh(self, lang, data):
        """Bazarr takes the sound descriptions out. It overwrites the file it works on, hence the archive first."""
        bz = clients.client("bazarr")
        if not bz:
            raise Later("Bazarr isn't connected, and only it can make a normal subtitle from an SDH one")
        plain_path, hi_path = sidecars.name_for(self.path, lang), sidecars.name_for(self.path, lang, "sdh")
        key = f"sdh:{lang}:{len(data)}:{self.stamp()}"
        if self.was_tried(key):
            return None
        before = {p: Path(p).read_bytes() for p in (plain_path, hi_path) if os.path.exists(p)}
        for p in before:
            vault.put_file(self.owner, lang, "sdh" if p == hi_path else "regular", "next to the file", p, note=os.path.basename(p))
        try:
            sidecars.write(hi_path, subs.decode(data).encode(), self.path)
            self.touched_subs = True
            theirs = self.bazarr_path(hi_path)
            if not theirs:
                raise clients.Problem("Bazarr doesn't see the subtitle Curatorr put next to the film")
            bz.tool("remove_HI", self.bazarr_kind, self.bazarr_id, lang, theirs, hi="True", forced="False")
            self.tried(key)         # not before: a Bazarr that is down must not cost the only try
            self.log("bazarr", f"{label(lang)}: sound descriptions taken out")
            if os.path.exists(plain_path):
                out = Path(plain_path).read_bytes()
                j = self.judged(lang, out, plain_path)
                if j["problems"] == ["out of sync"] and (fixed := self.synced(out, self.reference(lang)[1])):
                    sidecars.write(plain_path, fixed, self.path)
                    j = self.judged(lang, fixed, plain_path)
                if not j["problems"]:
                    if os.path.exists(hi_path):
                        os.remove(hi_path)
                    self.log("curatorr", f"{label(lang)} subtitle made from the SDH one", "success", lines=j["cues"])
                    return j
                self.log("curatorr", f"{label(lang)} from SDH: not used, {', '.join(j['problems'])}", "warning")
        except Exception:
            self.put_back(before, plain_path, hi_path)
            raise
        self.put_back(before, plain_path, hi_path)
        return None

    def put_back(self, before, *all_paths):
        for p in all_paths:
            if p in before:
                sidecars.write(p, before[p], self.path)
            elif os.path.exists(p):
                os.remove(p)

    def bazarr_path(self, local_path, wait=45):
        """The path Bazarr knows a subtitle by, once it has seen it."""
        bz, name = clients.client("bazarr"), os.path.basename(local_path)
        self.bazarr_look(bz)
        end = time.time() + wait
        while True:
            rec = bz.record(self.bazarr_kind, self.bazarr_id)
            for x in (rec or {}).get("subtitles", []):
                if x.get("path") and x["path"].replace("\\", "/").rsplit("/", 1)[-1] == name:
                    return x["path"]
            if time.time() > end:
                return None
            time.sleep(2)

    def bazarr_look(self, bz):
        if self.kind == "movie" and not self.changed_video:
            return bz.scan(self.title["arr_id"])
        bz.look(self.kind, self.title["arr_id"], self.file["arr_file_id"], self.file["episode_ids"])
        self.asked_bazarr.update(self.s["languages"])       # the hook also searches for whatever is missing
        end = time.time() + 90
        while bz.busy(self.title["name"]) and time.time() < end:      # let that land before anything is judged
            time.sleep(2)

    def ask_bazarr(self, lang):
        bz = clients.client("bazarr")
        name = label(lang)
        if not bz:
            raise Later(f"no {name} subtitle, and Bazarr isn't connected")
        rec = bz.record(self.bazarr_kind, self.bazarr_id)
        if not rec:
            raise Later(f"no {name} subtitle; Bazarr doesn't know this title yet", 12)
        key = f"{lang}:{self.file['arr_file_id']}"
        first = self.memo.setdefault("missing_since", {}).setdefault(lang, time.time())
        waited = max(self.age_days, (time.time() - first) / DAY)
        if waited < self.s["bazarr_wait_days"] and not self.force:
            raise Later(f"no {name} subtitle yet, Bazarr has the first days to itself", 24)
        if lang in self.asked_bazarr:           # its hook has searched a moment ago. Did that give anything?
            self.asked_bazarr.discard(lang)
            self.tried(f"search:{key}")
            cur = self.look(lang)
            if cur and not cur["problems"]:
                return self.tidy(lang, cur)
            if cur and cur["problems"] == ["out of sync"] and (got := self.try_sync(lang, cur["path"], "from Bazarr, synced")):
                return self.tidy(lang, got)
        # 1. an ordinary search, by Bazarr's own rules, at most once a week
        said_yes = self.memo.get("translate") == lang         # you were asked because Bazarr had looked already
        if not said_yes and self.budget() and not self.was_tried(f"search:{key}", 7 * DAY):
            before = self.listing()
            bz.search(self.kind, self.bazarr_id, lang, self.title["arr_id"])
            self.tried(f"search:{key}")
            self.spend()
            self.log("bazarr", f"Asked for a {name} subtitle")
            if self.wait_new(before) and (got := self.take_downloaded(lang, before, "from Bazarr")):
                return self.tidy(lang, got)
        # 2. a bit below Bazarr's limit, but only when there is something to prove the timing with
        if self.s["lower_score"] and not said_yes:
            _, ref = self.reference(lang)
            if ref and self.budget() and not self.was_tried(f"lower:{key}", 7 * DAY):
                got = self.lower(lang, bz, ref)
                self.tried(f"lower:{key}")      # after, so that a Bazarr that is down costs no turn
                if got:
                    return self.tidy(lang, got)
        # 3. translate the approved one
        main = next((l for l, g in self.approved.items() if l != lang and g and not g["problems"]), None)
        if main and self.s["translate"] != "off":
            if not clients.client("lingarr"):
                raise Later(f"no {name} subtitle yet. Lingarr isn't connected, so it can't be translated", 7 * 24)
            if self.s["translate"] == "auto" or said_yes:
                return self.tidy(lang, self.translate(lang, main, said_yes))
            elif self.s["translate"] == "ask" and not self.memo.get("keep_waiting"):
                raise Ask(f"no {name} subtitle anywhere", ["translate", "wait"])
        raise Later(f"no {name} subtitle yet", 7 * 24)

    def lower(self, lang, bz, ref):
        limit = bz.minimum(self.kind)
        floor = max(0, limit - self.s["lower_by"])
        self.step(f"{label(lang)}: looking a bit below Bazarr's limit")
        found = bz.candidates(self.bazarr_kind, self.bazarr_id)
        self.spend()
        good = [c for c in found if same((c.get("language") or "").split(":")[0], lang) and floor <= (c.get("score") or 0) < limit
                and str(c.get("forced")) != "True" and not str(c.get("language")).endswith(":forced")]
        ident = lambda c: f"cand:{c['provider']}:{c.get('url') or c.get('release_info') or c['subtitle']}"[:200]  # noqa: E731
        good = [c for c in good if not self.was_tried(ident(c))]
        good.sort(key=lambda c: (str(c.get("hearing_impaired")) == "True", -c["score"]))
        self.log("bazarr", f"{len(good)} {label(lang)} subtitles score {floor}–{limit - 1}")
        for c in good[:3]:
            if not self.budget():
                break
            before = self.listing()
            bz.download(self.bazarr_kind, self.bazarr_id, c, self.title["arr_id"])
            self.tried(ident(c))
            self.spend()
            if self.wait_new(before) and (got := self.take_downloaded(lang, before, f"from {c['provider']} (score {c['score']})")):
                return got
        return None

    def listing(self):
        return {s["path"]: Path(s["path"]).read_bytes() for s in sidecars.find(self.path)}

    def wait_new(self, before, seconds=150):
        """Bazarr downloads in its own queue. Wait until a file shows up, or its queue is empty again."""
        end, idle = time.time() + seconds, 0
        bz = clients.client("bazarr")
        while time.time() < end:
            time.sleep(2)
            if self.listing() != before:
                time.sleep(2)
                return True
            idle = idle + 1 if not bz.busy(self.title["name"]) else 0
            if idle >= 4:
                return False
        return False

    def take_downloaded(self, lang, before, how):
        """What Bazarr just fetched stays only when it passes; otherwise the folder is put back as it was."""
        after = self.listing()
        fresh = [p for p in after if after[p] != before.get(p)]
        for p in fresh:
            sc = sidecars.parse(self.path, os.path.basename(p))
            if not sc or sc["ext"] != "srt" or not same(sc["language"], lang):
                continue
            data = after[p]
            vault.put(self.owner, lang, "sdh" if sc["sdh"] else "regular", how, data, source=self.stamp(), note=sc["name"])
            j = self.judged(lang, data, p)
            if "SDH" in j["problems"] and set(j["problems"]) <= {"SDH", "out of sync"}:
                got = self.from_sdh(lang, data)
                if got:
                    if p != got["path"] and os.path.exists(p):
                        os.remove(p)
                    return got
            elif j["problems"] == ["out of sync"] or not j["problems"]:
                if got := self.try_text(lang, data, how, sync=True):
                    if p != got["path"] and os.path.exists(p):
                        os.remove(p)
                    return got
            else:
                self.log("curatorr", f"{label(lang)} {how}: not used, {', '.join(j['problems'])}")
        for p in fresh:
            if p in before:
                sidecars.write(p, before[p], self.path)
            elif os.path.exists(p):
                os.remove(p)
        self.touched_subs = True
        return None

    def translate(self, lang, source, said_yes):
        """Lingarr's work. The first visit orders it, and the one after the answer checks it like any other subtitle."""
        cues = subs.read(self.approved[source]["path"])
        key, how = translate.key_of(cues, source, lang), f"translated from {label(source)} by Lingarr"
        if translate.running(key):
            raise Later(f"Lingarr is translating to {label(lang)}", 2)
        if done := translate.finished(key, cues):
            data = subs.write(done).encode()
            if got := self.try_text(lang, data, how):
                vault.put(self.owner, lang, "regular", how, data, source=self.stamp(), note=got["name"])      # it cost something
                self.memo.pop("translate", None)
                translate.forget(key)
                return got
            translate.forget(key)
            self.memo.pop("translate", None)
            raise Ask("the translation from Lingarr isn't usable", ["translate", "wait"])
        if not said_yes:
            today = [t for t in db.get("translations", []) if t > time.time() - DAY]
            if len(today) >= self.s["translations_per_day"]:
                raise Later(f"no {label(lang)} subtitle yet. Enough translations for today", 24)
            db.put("translations", [*today, time.time()])
        title = rules.file_title(self.title, self.file)
        translate.order(key, self.file["id"], self.kind, self.bazarr_id, title, cues, source, lang, hand=self.force, real=self.auto and self.s["mode"] != "auto")
        self.log("lingarr", f"Asked for a translation from {label(source)} to {label(lang)}", lines=len(cues))
        raise Later(f"Lingarr is translating to {label(lang)}", 2)

    # tidying the chosen one

    def tidy(self, lang, j):
        """Ads out, right name. Each only once per version of the text."""
        if not self.auto:
            return j
        p = j["path"]
        if j.get("mislabelled") or not j.get("plain", True):
            want = sidecars.name_for(self.path, lang)
            data = Path(p).read_bytes()
            self.place(lang, data)
            if p != want and os.path.exists(p):
                os.remove(p)
            j.update(path=want, name=os.path.basename(want), plain=True)
            p = want
        data = Path(p).read_bytes()
        from . import ads
        if self.s["ads"] and not self.was_tried(f"ads:{hash_(data)}"):
            cleaned, gone = ads.clean(data, lang)
            if cleaned and gone:
                k = self.judged(lang, cleaned, p)
                if not k["problems"]:
                    vault.put(self.owner, lang, "regular", "before ads were removed", data, source=self.stamp(), note=j["name"])
                    sidecars.write(p, cleaned, self.path)
                    self.touched_subs = True
                    self.log("subcleaner", f"{label(lang)}: {len(gone)} ad lines removed", "success", removed=gone)
                    data = cleaned
                    j.update(k)
            self.tried(f"ads:{hash_(data)}")
        self.memo.get("missing_since", {}).pop(lang, None)
        self.memo.setdefault("approved", {})[lang] = {"sha": hash_(data), "at": time.time()}
        vault.put(self.owner, lang, "regular", "approved", data, source=self.stamp(), note=j["name"])
        return j

    def surplus(self):
        """Extra subtitle files go when the good one for every language is there. The archive has them all."""
        if not self.s["remove_surplus"] or not all(self.approved.get(x) and not self.approved[x]["problems"] for x in self.need):
            return
        keep = {g["path"] for g in self.approved.values() if g and g.get("path")}
        for sc in sidecars.find(self.path):
            mine = next((x for x in self.s["languages"] if same(sc["language"], x)), None)
            if sc["path"] in keep or sc["language"] is None:
                continue
            if mine and not (self.approved.get(mine) and not self.approved[mine]["problems"]):
                continue      # a nice-to-have language without a good one keeps what it has
            role = "forced" if sc["forced"] else "sdh" if sc["sdh"] else "regular"
            vault.put_file(self.owner, sc["language"], role, "next to the file", sc["path"], note=sc["name"])
            os.remove(sc["path"])
            self.touched_subs = True
            self.log("curatorr", f"Removed {sc['name']} (kept in the archive)")

    # small ledger of what was tried

    def was_tried(self, what, within=None):
        r = db.one("SELECT ts FROM tried WHERE owner=? AND what=?", (self.owner, what))
        return bool(r) and (within is None or time.time() - r["ts"] < within) and not (self.force and within)

    def tried(self, what):
        db.run("INSERT OR REPLACE INTO tried VALUES(?,?,?)", (self.owner, what, time.time()))

    def budget(self):
        b = db.get("searches", {})
        return self.force or b.get("day") != time.strftime("%F") or b["n"] < self.s["searches_per_day"]

    def spend(self):
        b = db.get("searches", {})
        day = time.strftime("%F")
        db.put("searches", {"day": day, "n": (b["n"] if b.get("day") == day else 0) + 1})

    # -- 4. the file itself ----------------------------------------------------------------------------------------

    def finish(self):
        state = {x: g for x, g in self.approved.items()}
        meta = rules.metadata(self.f, self.title, self.file, self.s)
        header = [x for x in meta["fixes"] + self.audio["fixes"] if x["how"] == "header"]
        self.memo["unknown"] = meta["unknown"]
        drop, block = rules.may_remove_embedded(self.f, state, self.need, set(self.tracks), self.s)
        patient = self.age_days > 30 and time.time() - min((self.memo.get("missing_since") or {"": time.time()}).values()) > 30 * DAY
        plan = rules.cut(self.f, self.audio, drop, block, meta, self.s, patient)
        if self.ok("damaged") or self.ok("newfile"):
            plan = None             # it can't be rewritten safely and the owner said to leave it. The header is still put right
        if not self.auto:
            self.describe(meta, header, plan, drop)
            return
        blocked = (plan or {}).get("blocked")
        if plan and not blocked:
            self.pending = True
            if self.f["nlink"] > 1:
                return
            if self.age_days < self.s["min_age_days"] and not self.force:
                raise Later("new file, left alone the first days", (self.s["min_age_days"] - self.age_days) * 24 + 1)
            self.can_touch()
            self.cut(plan, meta, drop)
            self.pending = False
            return
        if blocked:
            self.pending = True
            self.memo["blocked"] = blocked
        header = [x for x in header if self.may_edit(x)]
        if header:
            self.pending = True
            if self.f["nlink"] > 1:      # editing in place would change the file that is being seeded
                return
            self.can_touch()
            self.edit(self.path, header)
            self.f = F.read(self.path)
            self.memo["health"] = self.stamp()          # only the header changed: what was checked and archived still holds
            if self.memo.get("vaulted"):
                self.memo["vaulted"]["stamp"] = self.stamp()
            self.verify_header(header)
            self.changed_video = True
        self.pending = bool(blocked)

    def describe(self, meta, header, plan, drop):
        if plan:
            if "container" in plan["todo"]:
                self.will("Change the container to MKV", self.f["container"], "Changed to MKV")
            for d in self.audio["drop"] if "audio" in plan["todo"] else []:
                self.will(f"Remove audio: {d['why']}", "", "Other sound tracks removed", self.weight(d["index"]))
        if self.f["subtitles"] and self.s["remove_embedded"]:
            self.will(f"Remove {len(self.f['subtitles'])} subtitle tracks inside the file", "when both languages are approved",
                      "Subtitles taken out of the file", sum(self.weight(t["index"]) for t in self.f["subtitles"]))
        for x in meta["fixes"] + self.audio["fixes"]:
            if x["how"] not in ("cut-only", "stream-later") or plan:
                self.will(f"Set {x['field']}: {x['want']}", f"now: {x['now'] or 'missing'}",
                          {"colour": "Colour information written", "colour in the video": "Colour information written", "mastering display": "HDR details written",
                           "light level": "HDR details written", "Dolby Vision": "HDR details written", "audio language": "Sound gets its language"}.get(
                              x["field"], "Title, tags and names put right"))

    def can_touch(self):
        name = os.path.basename(self.path)
        plex, mux = clients.client("plex"), clients.client("muxarr")
        if plex:
            try:
                if name in plex.playing():
                    raise Later("somebody is watching it", 3)
            except clients.Problem:
                pass
        if mux and mux.active(name):
            raise Later("Muxarr is working on it", 1)
        arr = clients.arr_for(self.kind)
        if arr and not self.force and arr.fetching() & set([self.title["arr_id"]] if self.kind == "movie" else self.file["episode_ids"]):
            raise Later("a new release is on its way", 24)
        st = os.stat(self.path)
        if (st.st_size, st.st_mtime_ns) != (self.f["size"], self.f["mtime_ns"]):
            raise Later("the file changed while it was being looked at", 0.5)
        if st.st_nlink > 1:
            raise Later("still seeding", 24, "seeding")

    def may_edit(self, x):
        """Two programs that disagree would write the same field forever. After one lost round Curatorr gives in."""
        want = str(x["want"])
        r = db.one("SELECT * FROM edit WHERE file_id=? AND field=?", (self.file["id"], x["field"]))
        if r and r["value"] == want and r["count"] >= 2:
            if r["count"] == 2:
                db.run("UPDATE edit SET count=3 WHERE file_id=? AND field=?", (self.file["id"], x["field"]))
                self.log("curatorr", f"Another program keeps changing “{x['field']}” back. Curatorr leaves it alone from now on.", "warning")
            return False
        return True

    def count_edit(self, x):
        db.run("INSERT INTO edit VALUES(?,?,?,1) ON CONFLICT(file_id,field) DO UPDATE SET "
               "count=CASE WHEN value=excluded.value THEN count+1 ELSE 1 END, value=excluded.value",
               (self.file["id"], x["field"], str(x["want"])))

    def edit(self, path, fixes, index_map=None):
        """mkvpropedit: changes the header in place. Picture and sound are not touched."""
        args: list[str] = []
        with tempfile.NamedTemporaryFile("w", suffix=".xml", dir=db.CONFIG, encoding="utf-8") as xml:
            for x in fixes:
                args += self.edit_args(x, xml, index_map)
            if not args:
                return
            st = os.stat(path)
            tools.mkv(["mkvpropedit", path, *args])
            os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns))     # nobody should take this for a new file
        for x in fixes:
            self.count_edit(x)
        if path == self.path:
            self.log("mkvpropedit", "Metadata: " + ", ".join(x["field"] for x in fixes), "success",
                     changes=[{k: x[k] for k in ("field", "now", "want")} for x in fixes])

    def edit_args(self, x, xml, index_map=None):
        f, w = x["field"], x["want"]
        if f == "title":
            return ["--edit", "info", "--set", f"title={w}"]
        if f == "tags":
            xml.write(rules.tags_xml(x["values"]))
            xml.flush()
            return ["--tags", f"global:{xml.name}"]
        if f == "colour":
            p, t, m = x["values"]
            return ["--edit", "track:v1", "--set", f"color-primaries={p}", "--set", f"color-transfer-characteristics={t}",
                    "--set", f"color-matrix-coefficients={m}"]
        if f == "light level":
            return ["--edit", "track:v1", "--set", f"max-content-light={x['values']['max_cll']}", "--set",
                    f"max-frame-light={x['values']['max_fall']}"]
        if f == "mastering display":
            m = x["values"]
            names = {"max_luminance": "max-luminance", "min_luminance": "min-luminance", "white_point_x": "white-coordinates-x",
                     "white_point_y": "white-coordinates-y", **{f"{c}_{a}": f"chromaticity-coordinates-{c}-{a}"
                                                                for c in ("red", "green", "blue") for a in "xy"}}
            return ["--edit", "track:v1", *(a for k, n in names.items() if m.get(k) is not None for a in ("--set", f"{n}={m[k]}"))]
        if f == "video name":
            return ["--edit", "track:v1", "--delete", "name"]
        order = [t["index"] for t in self.f["audio"]] if index_map is None else index_map
        if x["index"] not in order:
            return []
        n = order.index(x["index"]) + 1
        if f == "audio language":
            return ["--edit", f"track:a{n}", "--set", f"language={w}"]
        if f == "default audio":
            return ["--edit", f"track:a{n}", "--set", "flag-default=1"]
        if f == "track name":
            return ["--edit", f"track:a{n}", "--delete", "name"]
        if f == "original flag":
            return ["--edit", f"track:a{n}", "--set", "flag-original=1"]
        return []

    def verify_header(self, fixes):
        left = rules.metadata(self.f, self.title, self.file, self.s)["fixes"]
        still = {x["field"] for x in left if x["how"] == "header"} & {x["field"] for x in fixes}
        if still:
            self.log("curatorr", f"Didn't stick: {', '.join(still)}", "warning")

    def cut(self, plan, meta, drop):
        """The only rewrite. A new file is made next to the old one, checked, and only then takes its place."""
        src = Path(self.path)
        final = src.with_suffix(".mkv")
        if final != src and final.exists():
            raise Ask(f"{final.name} already exists next to it", ["retry"])
        free = shutil.disk_usage(src.parent).free
        if free < self.f["size"] * (2 if plan["stream_colour"] else 1) + 2e9:
            raise Later("not enough free space to make the new file", 24)
        tmp, video = src.parent / f".{src.stem}.curatorr.tmp", src.parent / f".{src.stem}.curatorr-video.tmp"
        words = {"container": "MKV", "audio": "other audio out", "subtitles": "embedded subtitles out", "video": "colour information"}
        self.step(", ".join(words[t] for t in plan["todo"]), 0)
        db.put("unfinished", [str(tmp), str(video)])
        try:
            if plan["stream_colour"]:
                p, t, m = plan["stream_colour"]
                tools.run(["ffmpeg", "-v", "error", "-y", "-i", src, "-map", "0:v:0", "-c", "copy", "-bsf:v",
                           f"{self.f['video']['codec']}_metadata=colour_primaries={p}:transfer_characteristics={t}:matrix_coefficients={m}",
                           "-f", "matroska", video])
            tools.mkv(self.cut_command(plan, tmp, video), progress=lambda pc: self.step("writing the new file", pc))
            # header fixes go straight into the new file
            kept = [t["index"] for t in self.f["audio"] if t["index"] not in plan["drop_audio"]]
            fresh = F.read(str(tmp))
            order = {i: n for n, i in enumerate(kept)}
            # what the old file said about its colours still counts, also when the old container kept it where MKV doesn't
            colours = {k: self.f["video"].get(k) or fresh["video"].get(k) for k in ("primaries", "transfer", "matrix", "mastering", "light")}
            moved = {**self.f, "container": "mkv", "statistics": True, "title": fresh["title"], "tags": fresh["tags"], "video": {**fresh["video"], **colours}}
            fixes = [x for x in rules.metadata(moved, self.title, self.file, self.s)["fixes"] if x["how"] == "header"]
            fixes = [x for x in fixes if x["field"] != "track name" or x["index"] in order]
            fixes += [x for x in self.audio["fixes"] if x["index"] in order]
            for n, i in enumerate(kept):
                if same(self.f["audio"][[t["index"] for t in self.f["audio"]].index(i)]["language"], self.title["original_language"]) \
                        and not fresh["audio"][n]["original"] and not any(x["field"] == "original flag" and x["index"] == i for x in fixes):
                    fixes.append({"field": "original flag", "index": i, "now": "off", "want": "on", "how": "header"})
            fixes = [x for x in fixes if self.may_edit(x)]
            if fixes:
                self.edit(str(tmp), fixes, index_map=kept)
            self.step("checking the new file")
            new = F.read(str(tmp))
            wrong = rules.check_cut(self.f, new, plan)
            if plan["stream_colour"]:
                wrong = [w for w in wrong if not w.startswith("colour ")]
            if not wrong and (hurt := damage(str(tmp), new)):
                wrong = [hurt]
            if wrong:
                strikes = sorted({*(db.get("strikes") or []), self.file["id"]})
                db.put("strikes", strikes)
                self.log("curatorr", f"The new file wasn't right, the original is untouched: {'; '.join(wrong)}", "error")
                if len(strikes) >= 2:
                    db.put("settings", {**db.get("settings", {}), "paused": "Two new files in a row weren't right. Nothing was replaced."})
                raise Ask(f"the new file wasn't right, the old one is kept: {wrong[0]}", ["retry", "fine"], key="newfile")
            db.put("strikes", [])
            self.swap(tmp, final)
        except tools.ToolError as e:
            if e.damaged:
                self.unreadable()
            raise
        finally:
            for t in (tmp, video):
                t.unlink(missing_ok=True)
            db.put("unfinished", None)
        saved = self.f["size"] - os.path.getsize(final)
        self.log("mkvmerge", f"New file in place: {', '.join(words[t] for t in plan['todo'])}"
                 + (f" (−{saved / 1e6:.0f} MB)" if saved > 1e6 else ""), "success",
                 saved=max(0, saved), removed=[d["why"] for d in self.audio["drop"] if d["index"] in plan["drop_audio"]] + [f"subtitles: {d['why']}" for d in drop],
                 changes=[{k: x.get(k) for k in ("field", "now", "want")} for x in meta["fixes"]])
        db.put("saved", db.get("saved", 0) + max(0, saved))
        if str(final) != self.path:
            self.new_container = True
            self.path = str(final)
        self.f = F.read(self.path)
        self.memo["health"] = self.stamp()
        self.memo["vaulted"] = {"stamp": self.stamp(), "tracks": {}}
        self.changed_video = True

    def cut_command(self, plan, out, video):
        f = self.f
        # ffprobe and mkvmerge number tracks the same way in MKV; for MP4 they don't, so ask mkvmerge by order within each kind
        ids = {"audio": [], "subtitles": [], "video": []}
        for t in tools.identify(self.path)["tracks"]:
            ids.setdefault(t["type"], []).append(t["id"])
        if len(ids["audio"]) != len(f["audio"]):
            raise Ask("mkvmerge and ffprobe don't see the same audio tracks")
        sub_ids = dict(zip([t["index"] for t in f["subtitles"]], ids["subtitles"])) if len(ids["subtitles"]) == len(f["subtitles"]) else None
        keep_audio = [i for t, i in zip(f["audio"], ids["audio"]) if t["index"] not in plan["drop_audio"]]
        left = [t["index"] for t in f["subtitles"] if t["index"] not in plan["drop_subs"]]
        if left and sub_ids is None:
            raise Ask("mkvmerge and ffprobe don't see the same subtitle tracks")
        cmd = ["mkvmerge", "-o", out, "--no-global-tags", "--no-track-tags"]       # mkvmerge writes the sizes per track itself
        cmd += ["--audio-tracks", ",".join(map(str, keep_audio))] if keep_audio else ["--no-audio"]
        cmd += ["--subtitle-tracks", ",".join(str(sub_ids[i]) for i in left)] if left else ["--no-subtitles"]
        if not plan["keep_attachments"]:
            cmd += ["--no-attachments"]
        if f["container"] != "mkv":      # MP4 handler names are the muxer's, not the film's
            for i in [*ids["video"][:1], *keep_audio]:
                cmd += ["--track-name", f"{i}:"]
        if plan["stream_colour"]:
            return [*cmd, "--no-video", self.path, "--no-audio", "--no-subtitles", "--no-chapters", "--no-global-tags", "--no-track-tags",
                    "--track-name", "0:", video, "--track-order", "1:0"]
        return [*cmd, self.path]

    def swap(self, tmp, final):
        src = Path(self.path)
        st = os.stat(src)
        if (st.st_size, st.st_mtime_ns, st.st_nlink) != (self.f["size"], self.f["mtime_ns"], 1):
            raise Later("the file changed meanwhile, the new one was thrown away", 1)
        with open(tmp, "rb+") as fh:
            os.fsync(fh.fileno())
        try:
            os.chown(tmp, st.st_uid, st.st_gid)
        except OSError:
            pass
        os.chmod(tmp, st.st_mode & 0o777)
        os.utime(tmp, ns=(st.st_atime_ns, st.st_mtime_ns))
        self.secure_sidecars()
        # Unraid's /mnt/user can hold two files with one name on two disks, so the old one is moved away instead of written over.
        old = src.with_name(f".{src.name}.curatorr-old")
        db.put("swap", {"old": str(old), "src": str(src), "final": str(final)})
        os.replace(src, old)
        try:
            os.replace(tmp, final)
            if os.path.getsize(final) <= 0:
                raise OSError("the new file didn't arrive")
        except OSError:
            os.replace(old, src)
            raise
        os.remove(old)
        db.put("swap", None)
        fd = os.open(final.parent, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

    # -- 5. tell the others ----------------------------------------------------------------------------------------

    def announce(self):
        from . import intake
        self.step("telling the other programs")
        arr, bz, mux, plex = clients.arr_for(self.kind), clients.client("bazarr"), clients.client("muxarr"), clients.client("plex")
        beside = self.listing()
        if arr and self.changed_video and self.kind != "movie" and not self.new_container:
            # Sonarr can only read a whole series again. Once, when its last episode for now is done; see loop.close_series
            due = db.get("series_due", {})
            due[str(self.title["id"])] = sorted({*due.get(str(self.title["id"]), []), self.file["id"]})
            db.put("series_due", due)
            arr = mux = None
        if arr and self.changed_video:
            intake.after_change(self, arr, beside)
        if arr and self.changed_video and self.s["rename_after"]:
            try:
                intake.rename(arr, self.kind, self.title["arr_id"], [self.file])
                self.path = paths.local(self.file["path"], self.kind)
            except clients.Problem as e:
                self.log(arr.name, str(e), "warning")
        if mux and self.changed_video and self.s["muxarr_after"]:
            self.hand_to_muxarr(mux)
        if bz:
            try:
                self.bazarr_look(bz)
            except clients.Problem as e:
                self.log("bazarr", str(e), "warning")
        if plex and self.title["plex_key"]:
            try:
                intake.refresh_plex(self, plex)
            except clients.Problem as e:
                self.log("plex", str(e), "warning")

    def hand_to_muxarr(self, mux):
        """Muxarr gets the finished file, for track names and everything else in its own profile. It takes a minute before
        it starts, so nobody waits for it here; loop.follow_up looks at the file again when Muxarr is done."""
        name = os.path.basename(self.path)
        lang = {"name": label(self.title["original_language"])} if self.title["original_language"] else None
        arr_path = paths.remote(self.path, self.file["path"])
        if self.kind == "movie":
            body = {"eventType": "Download", "movie": {"id": self.title["arr_id"], "title": self.title["name"], "originalLanguage": lang},
                    "movieFile": {"id": self.file["arr_file_id"], "path": arr_path}}
        else:
            body = {"eventType": "Download", "series": {"id": self.title["arr_id"], "title": self.title["name"], "originalLanguage": lang},
                    "episodes": [{"seasonNumber": self.file["season"], "episodeNumber": e, "title": self.file["ep_title"] or ""}
                                 for e in self.file["episodes"][:1]],
                    "episodeFile": {"id": self.file["arr_file_id"], "path": arr_path}}
        try:
            last = max((c["id"] for c in mux.conversions(25)), default=0)
            mux.take(body)
        except clients.Problem as e:
            self.log("muxarr", str(e), "warning")
            return
        db.put("handed", {**db.get("handed", {}), str(self.file["id"]): {"name": name, "after": last, "ts": time.time()}})
        self.log("muxarr", "Handed over to Muxarr")

    def after_muxarr(self):
        """Muxarr changed the header: what is known about the file is brought up to date, so it isn't taken for a new one."""
        if not self.path or not os.path.exists(self.path):
            return
        old = db.js(self.file["facts"], {})
        self.f = F.read(self.path)
        self.memo["health"] = self.stamp()
        self.memo["vaulted"] = {**self.memo.get("vaulted", {"tracks": {}}), "stamp": self.stamp()}
        want = rules.file_title(self.title, self.file)
        if self.s["write_title"] and old.get("title") == want != self.f["title"]:
            db.run("INSERT OR REPLACE INTO edit VALUES(?,?,?,9)", (self.file["id"], "title", want))
            self.log("muxarr", "Muxarr's profile clears the title inside the file. Curatorr leaves the title alone; turn off "
                     "“Clear file title” in Muxarr to keep it.", "warning")
        self.remember()
        self.save()

    # -- how far it is ---------------------------------------------------------------------------------------------

    def goal(self) -> dict:
        f = self.f
        if not f:
            return {}
        state = getattr(self, "approved", {})
        meta = rules.metadata(f, self.title, self.file, self.s) if f.get("video") else {"fixes": [], "unknown": []}
        a = rules.audio(f, self.title["original_language"], self.file["arr"].get("languages") or [], self.s)
        given_up = {r["field"] for r in db.q("SELECT field FROM edit WHERE file_id=? AND count>=3", (self.file["id"],))}
        have = {x: bool(g and g.get("path") and not g["problems"]) for x, g in state.items()}
        return {
            "mkv": f["container"] == "mkv",
            "audio": not a["drop"] and not a["problem"],
            "subs": {**{x: ok for x, ok in have.items() if ok}, **{x: have.get(x, False) for x in self.need}},
            "clean": not f["subtitles"],
            "metadata": not [x for x in meta["fixes"] if x["how"] not in ("cut-only", "stream-later") and x["field"] not in given_up] and not meta["unknown"],
            "whole": self.memo.get("health") == self.stamp(),
        }


def finish_swap():
    """The power went between two renames: put the old file back, or clear it away when the new one is in place."""
    w = db.get("swap")
    if not w:
        for p in db.get("unfinished") or []:        # gigabytes of a new file that never got ready
            if os.path.exists(p):
                os.remove(p)
                db.log("curatorr", "Cleared away a new file that was interrupted")
        db.put("unfinished", None)
        return
    if os.path.exists(w["old"]):
        if os.path.exists(w["final"]):
            os.remove(w["old"])
        else:
            os.replace(w["old"], w["src"])
            db.log("curatorr", f"Put {os.path.basename(w['src'])} back after an interruption", "warning")
    db.put("swap", None)


# ---- small tools ---------------------------------------------------------------------------------------------------

def hash_(data: bytes) -> str:
    import hashlib
    return hashlib.sha256(data).hexdigest()[:16]


SEVERE = re.compile(r"Invalid data found|error while decoding MB|Invalid NAL|EBML|moov atom not found|partial file|corrupt|"
                    r"End of file|cabac_|slice header|Truncat", re.I)


def damage(path, f) -> str | None:
    """A quick look: four seconds of picture at four places, and whether the end is there."""
    if not f["video"]:
        return "no picture"
    d = f["duration"]
    if d <= 0:
        return "no length"
    for at in ([0.05, 0.35, 0.65, 0.93] if d > 60 else [0, 0.5]):
        try:
            _, out, err = tools.run(["ffmpeg", "-v", "error", "-nostats", "-ss", f"{d * at:.1f}", "-t", "4", "-i", path, "-map", "0:v:0",
                                     "-f", "null", "-progress", "-", "-"], ok=range(256), timeout=240)
        except tools.ToolError as e:
            return str(e)
        frames = re.findall(r"^frame=\s*(\d+)", out, re.M)
        if not frames or int(frames[-1]) == 0:
            return f"no picture at {d * at / 60:.0f} min"
        severe = [x for x in err.splitlines() if SEVERE.search(x)]
        if len(severe) >= 3:
            return f"damaged picture at {d * at / 60:.0f} min"
    return None


def damage_proof(path, f) -> tuple[str | None, int]:
    """Reads and decodes everything. Slow, and only done when the quick look found something.

    Broken means that it can't be watched: it ends early, or errors all the way. A film with a few glitches is only listed.
    """
    _, out, err = tools.run(["ffmpeg", "-v", "error", "-nostats", "-i", path, "-map", "0:v:0", "-map", "0:a:0?", "-f", "null",
                             "-progress", "-", "-"], ok=range(256), timeout=4 * 3600)
    times = re.findall(r"^out_time_us=(\d+)", out, re.M) or re.findall(r"^out_time_ms=(\d+)", out, re.M)
    end = int(times[-1]) / 1e6 if times else 0
    severe = [x for x in err.splitlines() if SEVERE.search(x)]
    if f["duration"] and end < f["duration"] * 0.97 - 5:
        return f"stops after {end / 60:.0f} of {f['duration'] / 60:.0f} min", 0
    if len(severe) >= max(300, f["duration"] / 5):
        return f"{len(severe)} picture errors", 0
    return None, len(severe) if len(severe) >= 10 else 0


def srt_time(x) -> str:
    ms = round(x * 1000)
    return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"


def shown(path, index) -> list[tuple[float, float]]:
    """When a picture subtitle is on screen. A picture is a big packet, taking it away is a small one."""
    _, out, _ = tools.run(["ffprobe", "-v", "error", "-select_streams", str(index), "-show_entries", "packet=pts_time,duration_time,size",
                           "-of", "json", path], timeout=3600)
    p = [(float(x["pts_time"]), float(x.get("duration_time") or 0), int(x["size"])) for x in json.loads(out or "{}").get("packets", []) if x.get("pts_time")]
    cues = []
    for i, (at, dur, size) in enumerate(p):
        if size < 150:
            continue
        end = p[i + 1][0] if i + 1 < len(p) else at + (dur or 3)
        cues.append((at, max(at + 0.3, min(end, at + 10))))
    return cues


def extract(path, container, tracks, folder) -> list[tuple[dict, str, str | None]]:
    """[(track, srt file, styled original or None)]. One pass over the file however many tracks there are."""
    out, raw = [], {}
    for t in tracks:
        styled = t["codec"] in ("ass", "ssa")
        raw[t["index"]] = (f"{folder}/{t['index']}.{'ass' if styled else 'vtt' if t['codec'] == 'webvtt' and container == 'mkv' else 'srt'}", styled)
    if container == "mkv":
        tools.mkv(["mkvextract", path, "tracks", *(f"{i}:{p}" for i, (p, _) in raw.items())])
    else:
        cmd = ["ffmpeg", "-v", "error", "-y", "-i", path]
        for i, (p, _) in raw.items():
            cmd += ["-map", f"0:{i}", p]
        tools.run(cmd)
    for t in tracks:
        p, styled = raw[t["index"]]
        if not os.path.exists(p):
            raise tools.ToolError("mkvextract", f"track {t['index']} didn't come out")
        srt = f"{folder}/{t['index']}.srt"
        if p != srt:
            tools.run(["ffmpeg", "-v", "error", "-y", "-i", p, srt])
        if not os.path.exists(srt):
            Path(srt).write_text("")
        out.append((t, srt, p if styled else None))
    return out

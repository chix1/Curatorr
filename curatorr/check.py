"""Is everything set up the way the rules need it? Wrong settings elsewhere otherwise show up as subtitles that never come."""
import os
import shutil

from . import clients, db, paths, settings
from .langs import label, same


def run() -> list[dict]:
    """[{ok, where, what, fix}]. ok None: worth knowing, nothing wrong."""
    out: list[dict] = []

    def add(ok, where, what, fix=""):
        out.append({"ok": ok, "where": where, "what": what, "fix": "" if ok else fix})

    for name, fn in (("Files", files), ("Bazarr", bazarr), ("Radarr", radarr), ("Sonarr", sonarr), ("Muxarr", muxarr), ("Lingarr", lingarr), ("Plex", plex)):
        try:
            fn(lambda ok, what, fix="", where=name: add(ok, where, what, fix))
        except clients.Problem as e:
            add(False, name, str(e), "Look at its address and key above")
        except (KeyError, TypeError, AttributeError, OSError) as e:
            add(None, name, f"Couldn't be checked ({type(e).__name__})")
    return sorted(out, key=lambda x: (x["ok"] is not False, x["ok"] is not None))


def files(add):
    for kind, words in (("movie", "films"), ("show", "series")):
        r = db.one("SELECT f.path FROM file f JOIN title t ON t.id=f.title_id WHERE t.kind=? ORDER BY f.id DESC LIMIT 1", (kind,))
        if not r:
            continue
        here = paths.local(r["path"], kind)
        if paths.root_missing(r["path"], kind) or db.get("mappings", {}).get(kind) is None:
            add(False, f"The {words} can't be found here", f"Give this container the same media folder as Radarr and Sonarr. They say {r['path']}")
            continue
        folder = os.path.dirname(here)
        while folder != "/" and not os.path.isdir(folder):
            folder = os.path.dirname(folder)
        w = os.access(folder, os.W_OK)
        add(w, f"The {words} can be written to" if w else f"The {words} can't be written to", "Set the media folder to read/write, and PUID/PGID to the owner of the files")
        free = shutil.disk_usage(folder).free
        big = db.one("SELECT max(f.size) n FROM file f JOIN title t ON t.id=f.title_id WHERE t.kind=?", (kind,))["n"] or 0
        add(free > big * 2 + 2e9, f"{free / 1e9:,.0f} GB free where the {words} are, and the biggest file is {big / 1e9:,.0f} GB",
            "A file needs room for its new copy while it is rewritten")
    if db.one("SELECT 1 FROM file"):
        n = db.one("SELECT count(*) n FROM file WHERE disk IS NOT NULL")["n"]
        if n:
            add(True, "The server tells which disk a file is on, so one disk at a time is used")


def bazarr(add):
    bz = clients.client("bazarr")
    if not bz:
        return add(False, "Isn't connected", "Without Bazarr no subtitle can be fetched, and none made from SDH")
    g = bz.get("/api/system/settings")
    general, langs = g["general"], settings.get("languages")
    beside = general.get("subfolder", "current") == "current"
    add(beside, "Saves subtitles next to the film" if beside else "Saves subtitles in another folder than the film",
        "Bazarr → Settings → Subtitles → Subtitle folder: Alongside media file")
    single = general.get("single_language")
    add(not single, "Puts the language in the file name" if not single else "Leaves the language out of the file name", "Bazarr → Settings → Languages: turn off Single language")
    n = len([p for p in general.get("enabled_providers") or [] if p != "embeddedsubtitles"])
    add(n > 0, f"Has {n} subtitle sites" if n else "Has no subtitle sites", "Bazarr → Settings → Providers")
    profiles = bz.get("/api/system/languages/profiles")
    good = [p for p in profiles if all(any(same(i["language"], x) and str(i.get("forced")) != "True" for i in p["items"]) for x in langs)]
    names = " and ".join(label(x) for x in langs)
    add(bool(good), f"Has a language profile with {names}" if good else f"Has no language profile with both {names}" if len(langs) > 1 else f"Has no profile with {names}", "Bazarr → Settings → Languages → Languages profiles")
    ids = {p["profileId"] for p in good}
    films = bz.call("GET", "/api/movies", timeout=180)["data"]
    without = [x for x in films if x.get("profileId") not in ids]
    if films and ids:
        add(not without, f"Looks for {names} for every film" if not without else f"{len(without)} of {len(films)} films have no profile with {names}, so nothing is looked for",
            "Bazarr → Movies → Mass edit")
    shows = bz.call("GET", "/api/series", timeout=180)["data"]
    without = [x for x in shows if x.get("profileId") not in ids]
    if shows and ids:
        add(not without, f"Looks for {names} for every series" if not without else f"{len(without)} of {len(shows)} series have no profile with {names}, so nothing is looked for",
            "Bazarr → Series → Mass edit")


def _arr(add, name, rename):
    a = clients.client(name)
    if not a:
        return add(None, "Isn't connected")
    hook = next((n for n in a.get("/api/v3/notification") if n["name"] == "Curatorr"), None)
    add(bool(hook), "Tells Curatorr about new files" if hook else "Doesn't tell Curatorr about new files",
        "Press Add to Radarr and Sonarr above. Until then new files are found every six hours")
    if not a.get("/api/v3/config/naming").get(rename):
        add(None, "Doesn't rename files, so names may still mention sound that was removed")
    if not a.get("/api/v3/config/mediamanagement").get("recycleBin"):
        add(None, "Has no recycling bin. A broken file that is replaced is gone at once")
    return a


def radarr(add):
    _arr(add, "radarr", "renameMovies")


def sonarr(add):
    _arr(add, "sonarr", "renameEpisodes")


def muxarr(add):
    m = clients.client("muxarr")
    if not m:
        return add(None, "Isn't connected. Track names are left as they are")
    m.test()
    add(True, "Is connected")
    lost = db.one("SELECT count(*) n FROM edit WHERE field='title' AND count>=9")["n"]
    if lost:
        add(False, f"Clears the title Curatorr writes ({lost} files)", "Muxarr → Profiles: turn off Clear file title")


def lingarr(add):
    x = clients.client("lingarr")
    if not x:
        return add(None, "Isn't connected. What Bazarr can't find isn't translated")
    names = x.services()
    add(bool(names), f"Translates with {', then '.join(names)}" if names else "Has no translator", "Lingarr → Settings → Services")
    o = x.options("use_batch_translation", "automation_enabled")
    batch = o.get("use_batch_translation") == "true"
    add(batch, "Translates many lines together" if batch else "Translates one line at a time, which is slower, dearer and worse with an AI",
        "Lingarr → Settings → Services → Translation Request: turn on Use batch translation")
    alone = o.get("automation_enabled") == "true"
    add(not alone, "Leaves it to Curatorr what is translated" if not alone else "Also translates on its own, before Bazarr has had its chance",
        "Lingarr → Settings → Automation: turn it off")


def plex(add):
    p = clients.client("plex")
    if not p:
        return add(None, "Isn't connected. Wrong matches can't be corrected")
    p.playing()
    add(True, f"Is connected, with {len(p.sections())} film and series libraries")

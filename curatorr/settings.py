"""Settings with their defaults. Anything not listed here can't be set."""
import os

from . import db

RULES_VERSION = 1   # raised when a rule changes what a finished file should look like

DEFAULTS = {
    "mode": "preview",                 # preview: only looks and tells. auto: does it.
    "paused": None,                    # a reason, or null
    # when
    "window_on": True, "window_from": "01:00", "window_to": "07:00",
    "fresh_right_away": True,          # files just imported are handled while their disk is awake anyway
    "settle_minutes": 15,
    "min_age_days": 2,                 # a file is never cut before it has been in the library this long
    # subtitles
    "languages": ["sv", "en"],         # first one is the main language
    "remove_embedded": True, "remove_surplus": True,
    "lower_score": True, "lower_by": 20, "bazarr_wait_days": 2, "searches_per_day": 40,
    "translate": "ask",                # off | ask | auto. By Lingarr
    "translations_per_day": 10,        # only for auto: what you say yes to yourself isn't counted
    "ads": True,                       # subcleaner
    # audio
    "audio_original_only": True,
    # metadata
    "to_mkv": True, "write_title": True, "write_tags": True, "write_colour": True, "colour_rewrite": False,           # rewrite a whole file only to say SDR inside the video stream
    "rename_after": True,
    # plex matching
    "plex_match": True, "plex_libraries": [],   # empty: every movie and show library
    # quality
    "replace_broken": True, "replacements_per_day": 3,
    "unwanted_hdr": ["dv5"], "unwanted_audio": ["mp2", "mp3", "wma", "vorbis", "cook"],
    "unwanted_video": ["mpeg2video", "mpeg4", "msmpeg4v3", "wmv3", "vc1"],
    "exclude": [],                     # folders that are left alone
    # hand-over
    "muxarr_after": True,
}
CONNECTIONS = ("radarr", "sonarr", "bazarr", "plex", "muxarr", "lingarr")


def all_() -> dict:
    return {**DEFAULTS, **db.get("settings", {})}


def get(key):
    return db.get("settings", {}).get(key, DEFAULTS[key])


def save(changes: dict) -> dict:
    cur = db.get("settings", {})
    for k, v in changes.items():
        if k not in DEFAULTS:
            raise ValueError(f"Unknown setting: {k}")
        want = DEFAULTS[k]
        if want is not None and v is not None and not isinstance(v, type(want)):
            raise ValueError(f"{k} should be {type(want).__name__}")
        cur[k] = v
    if not cur.get("languages", DEFAULTS["languages"]):
        raise ValueError("At least one subtitle language is needed")
    db.put("settings", cur)
    db.notify("settings")
    return all_()


def connections() -> dict:
    saved = db.get("connections", {})
    for name in CONNECTIONS:   # environment variables win over nothing, never over what was saved
        url = os.environ.get(f"{name.upper()}_URL")
        if url and name not in saved:
            saved[name] = {"url": url.rstrip("/"), "key": os.environ.get(f"{name.upper()}_KEY", "")}
    return saved


def set_connection(name, url, key):
    if name not in CONNECTIONS:
        raise ValueError("Unknown program")
    saved = db.get("connections", {})
    if not url:
        saved.pop(name, None)
    else:
        saved[name] = {"url": url.rstrip("/"), "key": key or saved.get(name, {}).get("key", "")}
    db.put("connections", saved)

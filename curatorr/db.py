"""One SQLite file in /config. One lock, plain functions."""
import json
import os
import sqlite3
import threading
import time
from pathlib import Path

CONFIG = Path(os.environ.get("CURATORR_CONFIG", "/config"))
_lock = threading.RLock()
_con: sqlite3.Connection | None = None

SCHEMA = """
CREATE TABLE IF NOT EXISTS kv(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS title(
  id INTEGER PRIMARY KEY, kind TEXT, arr_id INTEGER, name TEXT, year INTEGER, tmdb TEXT, imdb TEXT, tvdb TEXT,
  original_language TEXT, runtime INTEGER, monitored INTEGER, folder TEXT, poster TEXT, stamp TEXT,
  plex_key TEXT, match TEXT, UNIQUE(kind, arr_id));
CREATE TABLE IF NOT EXISTS file(
  id INTEGER PRIMARY KEY, title_id INTEGER REFERENCES title(id) ON DELETE CASCADE, arr_file_id INTEGER,
  season INTEGER, episodes TEXT, episode_ids TEXT, ep_title TEXT, runtime INTEGER, monitored INTEGER DEFAULT 1,
  path TEXT, size INTEGER, added TEXT, arr TEXT,
  mtime_ns INTEGER, nlink INTEGER, disk TEXT, seen_size INTEGER,
  facts TEXT, plan TEXT, goal TEXT,
  state TEXT DEFAULT 'queued', reason TEXT, actions TEXT, next_at REAL DEFAULT 0, priority INTEGER DEFAULT 0,
  rules INTEGER DEFAULT 0, tries INTEGER DEFAULT 0, visited REAL, updated REAL, ignored INTEGER DEFAULT 0,
  memo TEXT DEFAULT '{}', flags TEXT, look TEXT, UNIQUE(title_id, arr_file_id));
CREATE INDEX IF NOT EXISTS file_state ON file(state, next_at);
CREATE TABLE IF NOT EXISTS vault(
  id INTEGER PRIMARY KEY, owner TEXT, lang TEXT, role TEXT, origin TEXT, codec TEXT, sha TEXT, path TEXT,
  cues INTEGER, source TEXT, note TEXT, created REAL, UNIQUE(owner, sha));
CREATE INDEX IF NOT EXISTS vault_owner ON vault(owner);
CREATE TABLE IF NOT EXISTS event(
  id INTEGER PRIMARY KEY, ts REAL, file_id INTEGER, title_id INTEGER, level TEXT, program TEXT, text TEXT, detail TEXT);
CREATE INDEX IF NOT EXISTS event_file ON event(file_id);
CREATE INDEX IF NOT EXISTS event_ts ON event(ts);
CREATE TABLE IF NOT EXISTS edit(file_id INTEGER, field TEXT, value TEXT, count INTEGER, PRIMARY KEY(file_id, field));
CREATE TABLE IF NOT EXISTS tried(owner TEXT, what TEXT, ts REAL, PRIMARY KEY(owner, what));
"""


def con() -> sqlite3.Connection:
    global _con
    with _lock:
        if _con is None:
            CONFIG.mkdir(parents=True, exist_ok=True)
            _con = sqlite3.connect(CONFIG / "curatorr.db", check_same_thread=False, isolation_level=None)
            _con.row_factory = sqlite3.Row
            _con.execute("PRAGMA journal_mode=WAL")
            _con.execute("PRAGMA foreign_keys=ON")
            _con.executescript(SCHEMA)
            have = {r[1] for r in _con.execute("PRAGMA table_info(file)")}
            for col in ("flags", "look"):
                if col not in have:
                    _con.execute(f"ALTER TABLE file ADD COLUMN {col} TEXT")
        return _con


def close():
    global _con
    with _lock:
        if _con:
            _con.close()
        _con = None


def q(sql, args=()) -> list[dict]:
    with _lock:
        return [dict(r) for r in con().execute(sql, args).fetchall()]


def one(sql, args=()) -> dict | None:
    with _lock:
        r = con().execute(sql, args).fetchone()
        return dict(r) if r else None


def run(sql, args=()) -> int:
    with _lock:
        cur = con().execute(sql, args)
        return cur.lastrowid if sql.lstrip()[:6].upper() == "INSERT" else cur.rowcount


def get(key, default=None):
    r = one("SELECT value FROM kv WHERE key=?", (key,))
    return json.loads(r["value"]) if r else default


def put(key, value):
    run("INSERT INTO kv VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, json.dumps(value)))


def js(v, default=None):
    return json.loads(v) if v else default


def update(table, id_, **values):
    values = {k: json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else v for k, v in values.items()}
    run(f"UPDATE {table} SET {','.join(f'{k}=?' for k in values)} WHERE id=?", (*values.values(), id_))


_listeners: list = []


def listen(fn):
    _listeners.append(fn)
    return lambda: _listeners.remove(fn) if fn in _listeners else None


def notify(kind, data=None):
    for fn in list(_listeners):
        try:
            fn(kind, data)
        except Exception:  # noqa: BLE001 - a gone browser must never stop the work
            pass


def log(program, text, level="info", file=None, title=None, detail=None):
    """Everything Curatorr does or asks another program to do ends up here, and live in the browser."""
    fid = file["id"] if file else None
    tid = title["id"] if title else (file["title_id"] if file else None)
    ts = time.time()
    eid = run("INSERT INTO event(ts,file_id,title_id,level,program,text,detail) VALUES(?,?,?,?,?,?,?)",
              (ts, fid, tid, level, program, text, json.dumps(detail, ensure_ascii=False) if detail else None))
    notify("event", {"id": eid, "ts": ts, "file_id": fid, "title_id": tid, "level": level, "program": program, "text": text})

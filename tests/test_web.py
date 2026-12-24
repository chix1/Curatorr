"""The page's API: what it gives away, and who may press the buttons."""
import pytest
from fastapi.testclient import TestClient

from curatorr import db, loop, settings
from tests import make


@pytest.fixture
def web(world):
    from curatorr.web import app
    p = make.film(world.root / "Alpha (2001)" / "Alpha (2001).mkv", subs=[("eng", "", make.cues(make.timeline(20), "en"))])
    world.add_movie(1, "Alpha", 2001, p)
    loop._tasks.clear()
    with TestClient(app) as c:
        yield c


GO = {"x-curatorr": "1"}


def test_every_page_answers(web, go):
    go()
    for u in ("overview", "files", "files?missing=sub_sv", "files?missing=mkv&state=needs&q=al", "needs", "file/1", "events", "events?level=problems", "settings"):
        r = web.get("/api/" + u)
        assert r.status_code == 200, (u, r.text)
    assert web.get("/library").status_code == 200 and web.get("/api/nothing").status_code == 404
    assert web.get("/api/files?missing=sub_sv").json()["total"] == 1


def test_keys_never_leave(web):
    assert '"k"' not in web.get("/api/settings").text and web.get("/api/settings").json()["connections"]["radarr"]["has_key"]


def test_other_pages_cant_press_buttons(web):
    assert web.post("/api/do/pause").status_code == 403
    assert web.post("/api/do/pause", headers=GO).status_code == 200 and settings.get("paused")
    assert web.post("/api/settings", headers=GO, json={"nonsense": 1}).status_code == 400
    assert web.post("/api/settings", headers=GO, json={"languages": []}).status_code == 400


def test_webhook(web):
    assert web.post("/api/webhook?key=wrong", json={}).status_code == 401
    body = {"eventType": "Download", "movie": {"id": 1}}
    assert web.post(f"/api/webhook?key={db.get('webhook_key')}", json=body).status_code == 200
    assert ("sync_one", ("movie", 1, True)) in loop._tasks


def test_password(web, monkeypatch):
    monkeypatch.setenv("CURATORR_PASSWORD", "hemligt")
    assert web.get("/api/overview").status_code == 401 and web.get("/api/health").status_code == 200
    assert web.get("/api/overview", auth=("x", "hemligt")).status_code == 200


def test_restore(web, go, world):
    go()
    a = web.get("/api/file/1").json()["archive"]
    row = next(x for x in a if x["lang"] == "en")
    from pathlib import Path
    srt = Path(world.movies[1]["path"]) / "Alpha (2001).en.srt"
    srt.write_text("1\n00:00:01,000 --> 00:00:02,000\nx\n")
    assert web.post(f"/api/archive/{row['id']}/restore?file_id=1", headers=GO).status_code == 200
    assert srt.read_bytes() == Path(row["path"]).read_bytes()
    assert web.get(f"/api/archive/{row['id']}").json()["text"]


def test_after_the_switch_to_automatic(web, go):
    settings.save({"mode": "preview"})
    go()
    assert db.one("SELECT state FROM file")["state"] == "planned"
    web.post("/api/settings", headers=GO, json={"mode": "auto"})
    assert db.one("SELECT state FROM file")["state"] == "queued"

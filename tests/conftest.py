import os
import time

import pytest

os.environ["CURATORR_WORKER"] = "0"


@pytest.fixture
def world(tmp_path, monkeypatch):
    """A library in a temporary folder, the five programs around it, and an empty Curatorr."""
    from curatorr import clients, db, loop, settings, work
    from tests import fakes
    monkeypatch.setattr(db, "CONFIG", tmp_path / "config")
    monkeypatch.setenv("CURATORR_MEDIA", str(tmp_path / "media"))
    db.close()
    clients._cache.clear()
    w = fakes.World(tmp_path / "media")
    w.root.mkdir()
    server, url = fakes.serve(w)
    for n in settings.CONNECTIONS:
        settings.set_connection(n, f"{url}/{n}", "k")
    settings.save({"mode": "auto", "window_on": False, "ads": bool(os.environ.get("CURATORR_SUBCLEANER"))})
    monkeypatch.setattr(work, "FAST", True, raising=False)
    real = work.time.sleep
    monkeypatch.setattr(work.time, "sleep", lambda s: real(min(s, 0.01)))
    loop._last_disk = None
    yield w
    server.shutdown()
    db.close()


@pytest.fixture
def go(world):
    from curatorr import db, intake, loop, translate

    def answers():
        """Translations run beside the worker; here they are waited for."""
        end = time.time() + 20
        while (translate._known or translate._thread) and time.time() < end:
            time.sleep(0.01)
        for t in [t for t in loop._tasks if t[0] == "translated"]:
            loop._tasks.remove(t)
            loop._task(*t)

    def run(**force):
        intake.sync()
        intake.match_plex()
        for _ in range(60):
            answers()
            f = loop.pick()
            if not f:
                break
            loop.visit(f, **force)
            loop.close_series(but=(loop.pick() or {}).get("title_id"))
            loop.follow_up()
        return {r["name"]: r for r in db.q("SELECT f.*, t.name FROM file f JOIN title t ON t.id=f.title_id")}
    return run

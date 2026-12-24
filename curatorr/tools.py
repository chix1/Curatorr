"""Runs mkvtoolnix, ffmpeg, ffsubsync and subcleaner, always at the lowest priority."""
import json
import re
import shutil
import subprocess
import threading

DAMAGE = ("Error in the Matroska file structure", "before the error was encountered", "Resync failed", "Resyncing successful")
_current: subprocess.Popen | None = None
_stop = threading.Event()
_closing = threading.Event()


class ToolError(Exception):
    def __init__(self, tool, text, damaged=False):
        super().__init__(f"{tool}: {text}")
        self.tool, self.damaged = tool, damaged


class Stopped(Exception):
    pass


def stop():
    """Ends the tool that is running. The file it worked on is untouched, only the temporary copy goes."""
    _stop.set()
    if _current and _current.poll() is None:
        _current.terminate()


def close():
    """The program is ending: what is stopped now is simply next when it starts again."""
    _closing.set()
    stop()


def closing() -> bool:
    return _closing.is_set()


def clear_stop():
    _stop.clear()
    _closing.clear()


def _nice(cmd):
    pre = []
    if shutil.which("ionice"):
        pre += ["ionice", "-c3"]
    if shutil.which("nice"):
        pre += ["nice", "-n", "19"]
    return pre + [str(c) for c in cmd]


def run(cmd, ok=(0,), timeout=7200, progress=None, cwd=None, env=None) -> tuple[int, str, str]:
    global _current
    if _stop.is_set():
        raise Stopped()
    tool = str(cmd[0]).rsplit("/", 1)[-1]
    p = subprocess.Popen(_nice(cmd), stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL,
                         text=True, errors="replace", cwd=cwd, env=env)
    _current = p
    timer = threading.Timer(timeout, p.kill)
    timer.start()
    err: list[str] = []
    t = threading.Thread(target=lambda: err.append(p.stderr.read()), daemon=True)
    t.start()
    out = []
    try:
        for line in p.stdout:
            out.append(line)
            m = progress and re.match(r"(?:#GUI#progress|Progress:)\s*(\d+)%", line)
            if m:
                progress(int(m[1]))
        p.wait()
        t.join(5)
    finally:
        timer.cancel()
        _current = None
    if _stop.is_set():
        raise Stopped()
    o, e = "".join(out), "".join(err)
    if p.returncode not in ok:
        raise ToolError(tool, (e.strip() or o.strip())[-400:] or f"exit code {p.returncode}")
    return p.returncode, o, e


def mkv(cmd, **kw):
    """mkvtoolnix: 1 means warnings. A warning about damaged data means data is missing, which is a failure here."""
    code, out, _ = run([*cmd, "--gui-mode"] if cmd[0] in ("mkvmerge", "mkvextract") else cmd, ok=(0, 1), **kw)
    if code == 1 and any(d in out for d in DAMAGE):
        raise ToolError(cmd[0], "part of the file can't be read, it is damaged", damaged=True)
    return out


def ffprobe(path, *args):
    _, out, _ = run(["ffprobe", "-v", "error", "-of", "json", *args, path], timeout=180)
    return json.loads(out or "{}")


def identify(path):
    _, out, _ = run(["mkvmerge", "-J", path], ok=(0, 1), timeout=180)
    return json.loads(out)

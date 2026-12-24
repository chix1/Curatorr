"""A small world for the real run: an indexer with made-up releases, and a language model that knows twenty sentences."""
import hashlib
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, urlparse
from xml.sax.saxutils import escape

PORT = 9117
OFFERS: list[dict] = []       # {title, path, size, imdb}
ASKED: list[int] = []         # lines per question to the model


def ben(x) -> bytes:
    if isinstance(x, int):
        return b"i%de" % x
    if isinstance(x, str):
        x = x.encode()
    if isinstance(x, bytes):
        return b"%d:%s" % (len(x), x)
    if isinstance(x, list):
        return b"l" + b"".join(map(ben, x)) + b"e"
    return b"d" + b"".join(ben(k) + ben(x[k]) for k in sorted(x)) + b"e"


def torrent(path) -> bytes:
    size, data = 1 << 20, Path(path).read_bytes()
    pieces = b"".join(hashlib.sha1(data[i:i + size]).digest() for i in range(0, len(data), size))
    return ben({"announce": "http://127.0.0.1:1/announce", "info": {"name": Path(path).name, "length": len(data), "piece length": size, "pieces": pieces, "private": 1}})


class Indexer(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_POST(self):
        """The part of OpenAI's API that Lingarr uses."""
        from tests import make
        d = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        rows = json.loads(d["messages"][-1]["content"])
        ASKED.append(len(rows))
        out = []
        for r in rows:
            r = {k.lower(): v for k, v in r.items()}
            for en, sv in (x.split("|") for x in make.PAIRS):
                r["line"] = r["line"].replace(en, sv)
            out.append({"position": r["position"], "line": r["line"]})
        body = json.dumps({"id": "1", "object": "chat.completion", "created": 1, "model": "lab", "choices": [
            {"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": json.dumps({"translations": out})}}]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        u, q = urlparse(self.path), {k: v[0] for k, v in parse_qs(urlparse(self.path).query).items()}
        host = self.headers["Host"]
        if u.path == "/get":
            body, kind = torrent(next(o["path"] for o in OFFERS if o["title"] == q["t"])), "application/x-bittorrent"
        elif q.get("t") == "caps":
            body, kind = b"""<?xml version="1.0"?><caps><limits max="100" default="100"/><searching><search available="yes" supportedParams="q"/>
<movie-search available="yes" supportedParams="q,imdbid"/></searching><categories><category id="2000" name="Movies"/></categories></caps>""", "application/xml"
        else:
            items = "".join(
                f"""<item><title>{escape(o['title'])}</title><guid>{escape(o['title'])}</guid><link>http://{host}/get?t={quote(o['title'])}</link>
<pubDate>Thu, 01 Oct 2026 00:00:00 +0000</pubDate><size>{o['size']}</size><enclosure url="http://{host}/get?t={quote(o['title'])}" length="{o['size']}"
type="application/x-bittorrent"/><torznab:attr name="category" value="2000"/><torznab:attr name="seeders" value="9"/><torznab:attr name="peers" value="9"/>
<torznab:attr name="downloadvolumefactor" value="0"/><torznab:attr name="imdb" value="{o['imdb']}"/></item>""" for o in OFFERS)
            body, kind = f"""<?xml version="1.0"?><rss version="2.0" xmlns:torznab="http://torznab.com/schemas/2015/feed"><channel><title>lab</title>{items}
</channel></rss>""".encode(), "application/rss+xml"
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def serve():
    s = ThreadingHTTPServer(("0.0.0.0", PORT), Indexer)
    threading.Thread(target=s.serve_forever, daemon=True).start()

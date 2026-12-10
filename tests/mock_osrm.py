"""A tiny stand-in for the OSRM /table API, for testing the pipeline without real roads.

Travel time = straight-line distance x 1.3 (detour factor) at 60 km/h.
Snap distance is a deterministic pseudo-random value, so some cells exceed snap_max_m
and the snap filter gets exercised. Every 50th source/destination pair is 'unreachable'.

Run:  python tests/mock_osrm.py 5055
"""
import json
import math
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlsplit


def hav(a, b):
    (lo1, la1), (lo2, la2) = a, b
    p1, p2 = math.radians(la1), math.radians(la2)
    dp, dl = p2 - p1, math.radians(lo2 - lo1)
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * 6371.0088 * math.asin(math.sqrt(h))


def snap(pt):
    return (abs(hash((round(pt[0], 4), round(pt[1], 4)))) % 1300)  # 0..1299 m


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        u = urlsplit(self.path)
        if not u.path.startswith("/table/v1/driving/"):
            self.send_response(400); self.end_headers()
            self.wfile.write(b'{"code":"InvalidUrl"}'); return
        pts = [tuple(map(float, p.split(","))) for p in unquote(u.path.split("/")[-1]).split(";")]
        q = parse_qs(u.query)
        si = [int(x) for x in q["sources"][0].split(";")]
        di = [int(x) for x in q["destinations"][0].split(";")]
        dur = []
        for a in si:
            row = []
            for b in di:
                if (a * 31 + b) % 50 == 0:
                    row.append(None)
                else:
                    row.append(hav(pts[a], pts[b]) * 1.3 / 60 * 3600)
            dur.append(row)
        body = {"code": "Ok", "durations": dur,
                "sources": [{"location": list(pts[a]), "distance": snap(pts[a])} for a in si],
                "destinations": [{"location": list(pts[b]), "distance": snap(pts[b]) / 10} for b in di]}
        data = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(data)


if __name__ == "__main__":
    ThreadingHTTPServer(("127.0.0.1", int(sys.argv[1])), H).serve_forever()

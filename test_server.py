"""Test pentru API, fără telefoane și fără TLS: python3 test_server.py"""
import json
import threading
from urllib.request import urlopen

import server

httpd = server.Server(("127.0.0.1", 0), server.Handler)
threading.Thread(target=httpd.serve_forever, daemon=True).start()
base = f"http://127.0.0.1:{httpd.server_port}"


def post(path, body=b""):
    return json.load(urlopen(base + path, data=body, timeout=5))


def cameras():
    server.tick(0.5)
    return json.load(urlopen(base + "/cameras", timeout=5))


assert post("/frame?cam=1&level=0.01", b"unu")["command"] is None
post("/frame?cam=2&level=0.01", b"doi")
assert [c["id"] for c in cameras()["cameras"]] == [1, 2]

post("/live?cam=2")
state = cameras()
assert state["live"] == 2 and state["mode"] == "manual"
assert state["cameras"][1]["screen_time"] >= 0.5
assert urlopen(base + "/live.jpg", timeout=5).read() == b"doi"
post("/live?cam=auto")
assert cameras()["mode"] == "auto"

post("/command?cam=1&action=flip")
assert post("/frame?cam=1&level=nan-gresit&rtt=x", b"unu")["command"] == "flip"

server.senders[1] = ("10.0.0.9", server.time.monotonic())  # alt telefon pe cam=1
post("/frame?cam=1", b"unu")
assert cameras()["cameras"][0]["conflict"] is True

# redare întârziată: nu cel mai nou cadru, ci cel de acum `delay` secunde
server.cameras[3] = {"frames": [(server.time.monotonic() - 2, b"vechi"), (server.time.monotonic(), b"nou")]}
assert server.frame_at(3) == b"vechi"
del server.cameras[3]

# ping mare: calitate mai mică pentru toți; revine abia după liniște
server.adapt([80, 700], 100.0)
assert server.profile == "low"
server.adapt([80], 101.0)
assert server.profile == "low"
server.adapt([80], 110.0)
assert server.profile == "good"

httpd.shutdown()
print("ok")

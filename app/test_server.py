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
assert urlopen(base + "/live.jpg?w=480", timeout=5).read() == b"doi"  # nu e JPEG: rămâne originalul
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

# export: cronologia e testată în nle.py
from pathlib import Path
import recorder

try:
    import cv2
    import numpy as np
except ImportError:
    print("înregistrarea netestată: lipsește OpenCV")
else:
    import tempfile
    import time
    import zipfile

    jpeg = cv2.imencode(".jpg", np.full((640, 360, 3), 200, np.uint8))[1].tobytes()  # verticală
    recorder.ROOT = Path(tempfile.mkdtemp())
    recorder.FX_TAIL = 0
    rec = recorder.Recorder(lambda: (1, {1: jpeg}, ({1: 0.9}, {1: None}, None)))
    rec.start()
    time.sleep(1.2)
    done = rec.stop(wait=True)
    assert done["download"] and not done["error"], done
    names = zipfile.ZipFile(rec.folder.with_suffix(".zip")).namelist()
    assert sorted(n.split("/")[1] for n in names) == ["CITESTE.txt", "cam1.mp4", "cuts.csv", "final.mp4", "final.xml", "fx_events.json",
                                                    "markers.csv", "markers_resolve.edl", "program.mp4",
                                                    "scores.json", "timeline.edl", "timeline.xml"]
    assert "1,1,0.0," in (rec.folder / "cuts.csv").read_text()
    assert "00:00:00:00" in (rec.folder / "timeline.edl").read_text()

    server.recorder = rec  # fiecare format, cerut prin HTTP
    for fmt in ["zip", *(f for f in recorder.FILES if f not in ("captions.srt", "audio_fx.wav"))]:  # fără sunet și fără subtitrări; testate în test_export_fx.py
        assert len(urlopen(f"{base}/recording.{fmt}", timeout=60).read()) > 20, fmt
    for name, size in [("program.mov", recorder.SIZE), ("program.webm", recorder.SIZE), ("vertical.mp4", (720, 1280))]:
        video = cv2.VideoCapture(str(rec.folder / name))
        ok, frame = video.read()
        assert ok and (frame.shape[1], frame.shape[0]) == size, name
    print("formate: ok")
    video = cv2.VideoCapture(str(rec.folder / "program.mp4"))
    assert video.get(cv2.CAP_PROP_FRAME_COUNT) >= 10 and video.read()[0]
    code = int(video.get(cv2.CAP_PROP_FOURCC))
    print("codec:", "".join(chr((code >> 8 * i) & 0xFF) for i in range(4)))

# microfon mort: fața singură dă scor, ca regia să nu rămână blocată
post("/frame?cam=7&level=0", b"sapte")
server.faces[7] = 1.0
assert next(c for c in cameras()["cameras"] if c["id"] == 7)["score"] >= 0.75  # director.combine
post("/frame?cam=7&level=0.02", b"sapte")
assert next(c for c in cameras()["cameras"] if c["id"] == 7)["mic"] is True

# WebRTC: cadrele intră prin ingest(), comenzile merg pe data channel
class FakeRtc:
    sent = []

    def offer(self, cam, sdp, type):
        return {"sdp": f"raspuns-{cam}-{sdp}", "type": "answer"}

    def command(self, cam, text):
        self.sent.append((cam, text))
        return True


server.rtc = FakeRtc()
assert post("/offer?cam=2", json.dumps({"sdp": "x", "type": "offer"}).encode()) == {"sdp": "raspuns-2-x", "type": "answer"}
server.ingest(8, b"opt", 0.02, 0)
assert urlopen(base + "/frame/8.jpg", timeout=5).read() == b"opt"
post("/command?cam=8&action=flip")
assert FakeRtc.sent == [(8, "flip")] and 8 not in server.commands

# oricâte camere: /join dă numere libere, unul după altul
import http.client

# înregistrare cu sursa reală din server, nu cu una inventată
if "cv2" in globals():
    server.cameras.pop(1)  # fără cadrele false de mai sus: cu buffer de LAG s, s-ar înregistra ele
    server.ingest(1, jpeg, 0.02, 0)
    cameras()
    real = recorder.Recorder(server.record_sources)
    real.start()
    time.sleep(0.6)
    done = real.stop(wait=True)
    assert done["download"] and not done["error"], done
    assert (real.folder / "final.mp4").stat().st_size > 500

server.cameras.clear()
server.reserved.clear()


def joined(path="/join"):
    c = http.client.HTTPConnection("127.0.0.1", httpd.server_port, timeout=5)
    c.request("GET", path)
    return c.getresponse().getheader("Location")


assert [joined() for _ in range(5)] == [f"/camera-rtc?cam={n}" for n in range(1, 6)]  # WebRTC implicit
assert joined("/join?jpeg=1") == "/camera?cam=6"
assert joined("/join?wide=1&rtc=1") == "/camera-rtc?cam=7" and server.wide == 7
for n in range(1, 13):
    post(f"/frame?cam={n}&level=0.01", b"x")
assert len(cameras()["cameras"]) == 12 and server.snapshot["profile"] == "low"
post("/wide?cam=0")
assert server.wide is None

httpd.shutdown()
print("ok")

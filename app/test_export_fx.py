"""Export cu efecte: python3 test_export_fx.py (o înregistrare scurtă, evenimente injectate în fx.timeline)."""
import re
import tempfile
import threading
import time
import zipfile
from pathlib import Path
from urllib.request import urlopen

import av
import cv2
import numpy as np

import recorder
import server
from fx import timeline

recorder.ROOT = Path(tempfile.mkdtemp())
recorder.FX_TAIL = 0
httpd = server.Server(("127.0.0.1", 0), server.Handler)
threading.Thread(target=httpd.serve_forever, daemon=True).start()
base = f"http://127.0.0.1:{httpd.server_port}"

rng = np.random.default_rng(0)
img = cv2.GaussianBlur(rng.integers(0, 255, (720, 1280, 3), dtype=np.uint8), (0, 0), 1.5)
jpeg = cv2.imencode(".jpg", img)[1].tobytes()
RATE, SECONDS = 48000, 10
voice = (rng.normal(0, 3000, RATE * SECONDS) * (1 + np.sin(np.arange(RATE * SECONDS) * 2 * np.pi * 4 / RATE) * .5)).astype(np.int16)

rec = recorder.Recorder(lambda: (1, {1: jpeg}, ({1: 0.9}, {1: None}, None)),
                        lambda start, end: {1: [(start + k * 0.1, voice[k * 4800:(k + 1) * 4800], RATE) for k in range(SECONDS * 10)]})
server.recorder = rec
timeline.clear()
rec.start()
t0 = rec.started_at
timeline.add("blur", 1, t0 + 3, t0 + 7, box=(.3, .3, .3, .3))
timeline.add("caption", None, t0 + 4, t0 + 6, data={"text": "salut f***** lume"})
timeline.add("bleep", None, t0 + 5, t0 + 5.4)
time.sleep(SECONDS)
done = rec.stop(wait=True)
assert done["download"] and not done["error"], done
assert (rec.folder / "fx_events.json").exists()
assert "fx_events.json" in [n.split("/")[1] for n in zipfile.ZipFile(rec.folder.with_suffix(".zip")).namelist()]

s = time.perf_counter()
fx = urlopen(base + "/recording.final_fx.mp4", timeout=300).read()
took = time.perf_counter() - s
srt = urlopen(base + "/recording.captions.srt", timeout=30).read().decode()
assert len(fx) > 1000
m = re.search(r"(\d+):(\d+):(\d+),(\d+) --> (\d+):(\d+):(\d+),(\d+)\n(.*)", srt)
a, b = [int(m[i]) * 3600 + int(m[i + 1]) * 60 + int(m[i + 2]) + int(m[i + 3]) / 1000 for i in (1, 5)]
assert m[9] == "salut f***** lume" and abs(a - 4) < .1 and abs(b - 6) < .1, srt


def frame(path, sec):
    v = cv2.VideoCapture(str(path))
    v.set(cv2.CAP_PROP_POS_FRAMES, int(sec * recorder.FPS))
    return v.read()[1].astype(float)


fx_path = rec.folder / "final_fx.mp4"
for sec, blur, cap in [(1, False, False), (3.5, True, False), (5.5, True, True)]:
    d = np.abs(frame(fx_path, sec) - frame(rec.folder / "final.mp4", sec))
    h, w = d.shape[:2]
    # camera 1 e 16:9 pe canvas 16:9: dreptunghiul întreg
    region = d[int(h * .3):int(h * .6), int(w * .3):int(w * .6)].mean()
    bottom = d[int(h * .8):].mean()
    print(f"t={sec}: blur-region diff {region:.1f}, bottom diff {bottom:.1f}")
    assert (region > 5) == blur and (bottom > 5) == cap, (sec, region, bottom)

c = av.open(str(fx_path))
pcm = np.concatenate([f.to_ndarray().reshape(-1) for f in c.decode(audio=0)]).astype(float)
rate = c.streams.audio[0].rate
seg = pcm[int(5.1 * rate):int(5.3 * rate)]
spec = np.abs(np.fft.rfft(seg * np.hanning(len(seg))))
peak = np.argmax(spec) * rate / len(seg)
assert abs(peak - 1000) < 30, peak
ref = np.abs(pcm[int(2 * rate):int(2.2 * rate)]).mean()
print('beep max', np.abs(seg).max(), 'voice', ref)
assert .4 < np.abs(seg).max() < .6 and ref > .02  # bip -6 dBFS, restul e vocea
print(f"export final_fx.mp4 pentru {SECONDS} s: {took:.1f} s; bip la {peak:.0f} Hz")
assert len(urlopen(base + "/recording.fx.zip", timeout=60).read()) > 1000
assert len(urlopen(base + "/recording.final_fx.mp4?captions=0", timeout=300).read()) > 1000
httpd.shutdown()
print("ok")

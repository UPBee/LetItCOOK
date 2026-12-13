"""Efectele în server: /live.jpg cu și fără ?fx=0, GET /fx. Rulare: python test_fx.py (< 60 s)"""
import json
import threading
import time
from urllib.request import urlopen

import cv2
import numpy as np

import server

def main():  # spawn re-importă acest fișier în worker: fără cod la nivel de modul
    global httpd
    assert server.fx_engine, server.FX_OFF
    httpd = server.Server(("127.0.0.1", 0), server.Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_port}"
    get = lambda path: urlopen(base + path, timeout=10).read()

    frame = np.full((360, 640, 3), 120, np.uint8)
    jpeg = cv2.imencode(".jpg", frame)[1].tobytes()
    server.ingest(1, jpeg, 0.02, 0)
    server.tick(0.5)
    server.manual = 1
    server.tick(0.5)

    assert get("/live.jpg") == jpeg  # fără evenimente: aceiași octeți
    now = time.monotonic()
    server.fx_engine.on_vision(1, now, {"hands": [{"gesture": "middle", "box": (.4, .4, .2, .2), "tip": None, "dir": None, "score": 1}], "nsfw": []})
    server.fx_timeline.add("caption", None, now - 10, now + 100, data={"text": "salut test"})
    fx, raw = get("/live.jpg"), get("/live.jpg?fx=0")
    assert raw == jpeg and fx != jpeg and fx[:2] == b"\xff\xd8"
    post = lambda q: json.loads(urlopen(base + "/fx?" + q, data=b"", timeout=10).read())
    cap = get("/live.jpg")
    assert post("censor=0")["enabled"]["censor"] is False  # rămâne doar caption-ul
    assert post("captions=0")["enabled"]["captions"] is False and json.loads(get("/fx"))["enabled"]["captions"] is False
    assert get("/live.jpg") == jpeg and cap != jpeg  # captions off: octeți bruți
    assert post("captions=1")["enabled"]["captions"] is True and get("/live.jpg") != jpeg
    assert post("censor=1")["enabled"] == {"captions": True, "censor": True, "edits": True}
    assert get("/frame/1.jpg?fx=0") == jpeg and get("/frame/1.jpg") != jpeg
    small = cv2.imdecode(np.frombuffer(get("/live.jpg?w=320"), np.uint8), cv2.IMREAD_COLOR)
    assert small.shape[1] == 320  # efectele, apoi micșorarea
    info = json.loads(get("/fx"))
    kinds = {e["kind"] for e in info["events"]}
    assert {"blur", "caption"} <= kinds and info["status"]["events"]["blur"] == 1, info
    assert "transcribe" in info["status"]
    t = time.perf_counter()
    for _ in range(20):
        get("/live.jpg")
    print(f"{(time.perf_counter() - t) / 20 * 1000:.1f} ms/GET /live.jpg cu efecte")

    # analyze_fx pe cadre reale: 2 workeri (cam % 2), camera 1 = live/hot, camera 2 = rest
    server.FX_WORKERS, server.FX_FPS_HI, server.FX_FPS_LO = 2, 15, 4
    server.fx_timeline.clear()
    server.fx_engine.reset()
    real_hot, server.hot_cams = server.hot_cams, lambda: {1}
    threading.Thread(target=server.analyze_fx, daemon=True).start()
    t0 = time.time()
    for _ in range(150):  # prima rulare încarcă modelele (câteva secunde)
        for cam in (1, 2):
            server.ingest(cam, jpeg, 0.02, 0)
        time.sleep(0.1)
        if server.fx_engine.status()["last"].get("vision") and all(server.analysis_count["fx"].get(c) for c in (1, 2)):
            break
    print(f"primul rezultat vision după {time.time() - t0:.1f} s")
    assert server.fx_engine.status()["last"].get("vision"), "analyze_fx nu a dat rezultat"
    time.sleep(1.0)  # ambii workeri încălziți
    c0 = dict(server.analysis_count["fx"])
    for _ in range(75):  # ~3 s
        for cam in (1, 2):
            server.ingest(cam, jpeg, 0.02, 0)
        time.sleep(0.04)
    n1, n2 = (server.analysis_count["fx"][c] - c0.get(c, 0) for c in (1, 2))
    print(f"fx în 3 s: cam1 (hot) {n1}, cam2 (lo) {n2}")
    assert n1 > n2 >= 1, (n1, n2)
    server.hot_cams = real_hot  # cu 2 camere: live + cealaltă
    server.manual = 1
    server.tick(0.1)
    assert server.hot_cams() == {1, 2}

    # "lost" pe camera ne-live: taie pe ea cât ține evenimentul; /live manual câștigă
    server.manual = None
    server.fx_timeline.clear()
    for cam in (1, 2):
        server.ingest(cam, jpeg, 0.02, 0)
    now = time.monotonic()
    server.fx_timeline.add("lost", 2, now - server.delay - 0.5, now + 5)
    server.tick(0.1)
    cams = json.loads(get("/cameras"))
    assert cams["live"] == 2 and cams["override"] == "lost", cams
    assert json.loads(get("/brain"))["reason"]["rule"] == "lost"
    server.manual = 1
    server.tick(0.1)
    assert json.loads(get("/cameras"))["live"] == 1  # manualul câștigă
    server.manual = None
    server.fx_timeline.clear()
    server.tick(0.1)
    assert json.loads(get("/cameras"))["override"] is None
    server.fx_timeline.clear()
    httpd.shutdown()
    print("ok", flush=True)

    import multiprocessing
    import os
    for p in multiprocessing.active_children():  # workerii de analiză
        p.kill()
    os._exit(0)  # firul analyze_fx e în buclă infinită


if __name__ == "__main__":
    main()

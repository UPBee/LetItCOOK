"""Detecții -> evenimente pe fx.timeline. Stare mică per cameră, sub un singur lock.

on_vision(cam, stamp, result)  mâini/NSFW: blur, sticker 👍, memorează degetul arătător
on_faces(cam, stamp, result, w, h)  "pare pierdut" (lost) față de repausul fiecărei fețe
on_words(words)  subtitrări, bleep, logo (cu deget arătător sau în colț), declanșatori
Toate timpurile sunt pe ceasul serverului (cel al cadrelor); testele rulează pe un ceas inventat.
Test: .venv/bin/python -m fx.engine
"""
import statistics
import threading
from collections import Counter, deque

from . import timeline, words as W

# --- blur
BLUR_PAD = 0.20          # cutia mâinii/regiunii se mărește cu atât pe fiecare parte
BLUR_BEFORE, BLUR_AFTER = 0.4, 0.6   # s: blur-ul pornește puțin înainte de detecție (cadrele sunt întârziate) și ține după
BLUR_GAP = 0.5           # s: aceeași regiune văzută din nou în atât timp prelungește evenimentul, nu pune altul
BLUR_IOU = 0.15          # suprapunere minimă ca două cutii să fie "aceeași regiune"
# --- sticker / arătat
THUMB_FOR, THUMB_COOLDOWN = 1.5, 5.0
POINT_KEEP = 15.0        # s: cât ținem degetele arătătoare; Whisper e final abia după 3-5 s, deci trebuie să acoperim lag-ul
POINT_MATCH = 2.0        # s: brandul și degetul se potrivesc dacă sunt la mai puțin de atât
LOGO_AHEAD, LOGO_SIZE = 0.12, 0.18   # logo-ul stă la atât din cadru de vârf, în direcția degetului; lățime ca fracție din cadru
LOGO_FOR, CORNER_FOR, CORNER_SIZE = 3.0, 2.5, 0.14
# --- "pare pierdut" (lost)
BASE_SECONDS, BASE_MIN = 30.0, 5.0   # repausul = mediana ultimelor 30 s; sub 5 s de istoric nu decidem
BROWS_UP = 0.20          # sprâncene peste repaus cu atât (0..1, blendshape) = ridicate
YAW_OFF = 20.0           # grade: capul întors/înclinat față de repaus
GAZE_OFF = 0.35          # privirea (gaze_x) departe de repaus cu atât
SPEAK_STD = 0.04         # abaterea standard a gurii (open) într-o secundă peste care omul vorbește: atunci nu e "pierdut"
LOST_HOLD = 1.5          # s: expresia trebuie ținută atât
LOST_GAP = 0.4           # s: o pauză mai scurtă de atât în expresie nu o resetează
LOST_FOR, LOST_COOLDOWN = 3.0, 20.0
# --- cuvinte
WORDS_KEEP = 25.0        # s de cuvinte finale păstrate pentru subtitrări/branduri
CAPTION_TAIL = 0.3
LAUGH_FOR, LAUGH_COOLDOWN = 1.5, 3.0

_lock = threading.RLock()
_count = Counter()
_seen = {}                       # moment: ultima vedere (vision / faces / words)
_blur = {}                       # cam -> [eveniment blur încă prelungibil]
_points = deque()                # (cam, stamp, tip, dir, box)
_thumb = {}                      # cam -> ultimul sticker 👍
_faces = {}                      # cam -> {"t", "w", "h", "faces": [{id, box}]}
_hist = {}                       # (cam, id) -> deque[(t, brows, yaw, gaze, open)]
_since = {}                      # (cam, id) -> (început expresie, ultima dată văzută)
_lost_t = {}                     # cam -> t0 ultimului lost
_laugh_t = -1e9
_words = []
_caps = {}                       # round(t0, 2) -> eveniment caption
_done = set()                    # chei (brand/bleep) deja trecute pe axă
live = lambda: None              # server.py pune aici camera din emisie


def reset():
    global _laugh_t, _words
    with _lock:
        for d in (_count, _seen, _blur, _thumb, _faces, _hist, _since, _lost_t, _caps):
            d.clear()
        _points.clear()
        _done.clear()
        _words = []
        _laugh_t = -1e9


def _add(kind, cam, t0, t1, box=None, data=None):
    _count[kind] += 1
    return timeline.add(kind, cam, t0, t1, box, data)


def _clamp(b):
    x, y, w, h = b
    w, h = min(w, 1.0), min(h, 1.0)
    return (min(max(x, 0.0), 1 - w), min(max(y, 0.0), 1 - h), w, h)


def _pad(b, k):
    x, y, w, h = b
    return _clamp((x - w * k, y - h * k, w * (1 + 2 * k), h * (1 + 2 * k)))


def _iou(a, b):
    ix = max(0.0, min(a[0] + a[2], b[0] + b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[1] + a[3], b[1] + b[3]) - max(a[1], b[1]))
    i = ix * iy
    u = a[2] * a[3] + b[2] * b[3] - i
    return i / u if u > 0 else 0.0


def on_vision(cam, stamp, result):
    with _lock:
        _seen["vision"] = stamp
        regions = [h["box"] for h in result.get("hands", ()) if h.get("gesture") == "middle"]
        regions += [r["box"] for r in result.get("nsfw", ())]
        mine = _blur.setdefault(cam, [])
        mine[:] = [e for e in mine if e["t1"] >= stamp - BLUR_GAP]
        for box in regions:
            box = _pad(box, BLUR_PAD)
            e = next((e for e in mine if _iou(e["box"], box) > BLUR_IOU), None)
            if e:  # aceeași regiune: prelungim și urmărim cutia
                e["box"], e["t1"] = tuple(box), stamp + BLUR_AFTER
            else:
                mine.append(_add("blur", cam, stamp - BLUR_BEFORE, stamp + BLUR_AFTER, box))
        for h in result.get("hands", ()):
            g = h.get("gesture")
            if g == "point" and h.get("tip") and h.get("dir"):
                _points.append((cam, stamp, tuple(h["tip"]), tuple(h["dir"]), tuple(h["box"])))
            elif g == "thumbs_up" and stamp - _thumb.get(cam, -1e9) >= THUMB_COOLDOWN:
                _thumb[cam] = stamp
                x, y, w, hh = h["box"]
                cx, cy = x + w / 2, y - 0.06
                _add("sticker", cam, stamp, stamp + THUMB_FOR, _clamp((cx - .05, cy - .05, .1, .1)), {"text": "👍"})
        while _points and _points[0][1] < stamp - POINT_KEEP:
            _points.popleft()


def _speaking(cam, fid, h):
    try:  # opțional: scene știe cine vorbește (voce + gură)
        from ai import scene
        if scene._faces.get((cam, fid), {}).get("state"):
            return True
    except Exception:
        pass
    o = [v[4] for v in h if v[0] >= h[-1][0] - 1.0 and v[4] is not None]
    return len(o) > 3 and statistics.pstdev(o) > SPEAK_STD


def on_faces(cam, stamp, result, frame_w, frame_h):
    with _lock:
        _seen["faces"] = stamp
        seen = []
        for f in result.get("faces", ()):
            if f.get("stale") or not f.get("box"):
                continue
            x, y, w, h = f["box"]
            box = _clamp((x / frame_w, y / frame_h, w / frame_w, h / frame_h))
            seen.append({"id": f["id"], "box": box})
            key = (cam, f["id"])
            hist = _hist.setdefault(key, deque())
            g = lambda k: f.get(k)
            hist.append((stamp, g("brows"), g("yaw"), g("gaze_x"), g("open")))
            while hist and hist[0][0] < stamp - BASE_SECONDS:
                hist.popleft()
            _judge(cam, stamp, key, hist, box)
        _faces[cam] = {"t": stamp, "w": frame_w, "h": frame_h, "faces": seen}
        for key in [k for k in _hist if k[0] == cam and k[1] not in {s["id"] for s in seen}
                    and _hist[k][-1][0] < stamp - BASE_SECONDS]:
            del _hist[key]
            _since.pop(key, None)


def _med(h, i):
    v = [x[i] for x in h if x[i] is not None]
    return statistics.median(v) if v else None


def _judge(cam, stamp, key, hist, box):
    if stamp - hist[0][0] < BASE_MIN:
        return
    cur = hist[-1]
    d = lambda i: None if cur[i] is None or _med(hist, i) is None else cur[i] - _med(hist, i)
    brows, yaw, gaze = d(1), d(2), d(3)
    odd = ((brows or 0) > BROWS_UP or abs(yaw or 0) > YAW_OFF or abs(gaze or 0) > GAZE_OFF) \
        and not _speaking(cam, key[1], hist)
    start, last = _since.get(key, (None, None))
    if odd:
        if start is None or stamp - last > LOST_GAP:
            start = stamp
        _since[key] = (start, stamp)
        if stamp - start >= LOST_HOLD and start - _lost_t.get(cam, -1e9) >= LOST_COOLDOWN:
            _lost_t[cam] = start
            _add("lost", cam, start, stamp + LOST_FOR, box)
    elif start is not None and stamp - last > LOST_GAP:
        del _since[key]


def _biggest(cam):
    f = _faces.get(cam)
    return max(f["faces"], key=lambda s: s["box"][2] * s["box"][3]) if f and f["faces"] else None


def _point_near(t):
    c = [p for p in _points if abs(p[1] - t) <= POINT_MATCH]
    return min(c, key=lambda p: abs(p[1] - t)) if c else None


def _aspect(cam):
    f = _faces.get(cam)
    return f["w"] / f["h"] if f else 16 / 9


def on_words(new):
    global _words, _laugh_t
    with _lock:
        if not new:
            return
        _seen["words"] = new[-1]["t1"]
        _words = [w for w in _words + list(new) if w["t1"] >= new[-1]["t1"] - WORDS_KEEP]
        for ln in W.caption_lines(_words):  # (a) subtitrări: o linie = un eveniment, cheia = t0
            k = round(ln["t0"], 2)
            e = _caps.get(k)
            if e:
                e["t1"], e["data"]["text"] = ln["t1"] + CAPTION_TAIL, ln["text"]
            else:
                _caps[k] = _add("caption", None, ln["t0"], ln["t1"] + CAPTION_TAIL, None, {"text": ln["text"]})
        for k in [k for k in _caps if _caps[k]["t1"] < new[-1]["t1"] - WORDS_KEEP - 5]:
            del _caps[k]
        for w in new:  # (b) bleep
            if W.profanity(w["text"]):
                _add("bleep", None, w["t0"], w["t1"])
        for b in W.brands(_words):  # (c) branduri; dedup: același brand la același t0
            k = ("brand", b["brand"], round(b["t0"], 1))
            if k in _done or b["t0"] < new[0]["t0"] - 3.0:
                continue
            _done.add(k)
            p = _point_near(b["t0"])
            if p:
                cam, _, tip, dr, _b = p
                a = _aspect(cam)
                w_, h_ = LOGO_SIZE, LOGO_SIZE * a
                cx, cy = tip[0] + dr[0] * LOGO_AHEAD, tip[1] + dr[1] * LOGO_AHEAD * a
                _add("logo", cam, b["t0"], b["t0"] + LOGO_FOR, _clamp((cx - w_ / 2, cy - h_ / 2, w_, h_)), {"brand": b["brand"]})
            else:  # fără deget: colț dreapta-sus pe toate camerele
                s = CORNER_SIZE
                _add("logo", None, b["t0"], b["t0"] + CORNER_FOR, (1 - s - .02, .03, s, s), {"brand": b["brand"]})
        trig = W.triggers(" ".join(w["text"] for w in new))  # (d) fraza ruptă între două loturi nu declanșează
        t = new[0]["t0"]
        if "lost" in trig:
            cam = live()
            if cam not in _faces or not _biggest(cam):
                cam = next((c for c in _faces if _biggest(c)), None)
            f = _biggest(cam) if cam is not None else None
            if f and t - _lost_t.get(cam, -1e9) >= LOST_COOLDOWN:
                _lost_t[cam] = t
                _add("lost", cam, t, t + LOST_FOR, f["box"])
        if "laugh" in trig and t - _laugh_t >= LAUGH_COOLDOWN:
            _laugh_t = t
            for cam in sorted(_faces):
                f = _biggest(cam)
                if f:
                    x, y, w, h = f["box"]
                    c = (min(x + w * .9, .95), max(y, .08))
                    _add("sticker", cam, t, t + LAUGH_FOR, _clamp((c[0] - .05, c[1] - .05, .1, .1)), {"text": "😂"})


def status():
    with _lock:
        out = {"events": dict(_count), "last": dict(_seen), "lost_cooldown": dict(_lost_t),
               "faces": {c: len(f["faces"]) for c, f in _faces.items()}, "points": len(_points)}
    try:
        from . import transcribe
        out["transcribe"] = transcribe.status()
    except Exception as e:
        out["transcribe"] = repr(e)
    return out


def _test():
    import time
    timeline.clear()
    reset()
    t = time.monotonic()
    ev = lambda kind: [e for e in timeline.recent(1e6) if e["kind"] == kind]
    hand = lambda g, box=(.4, .4, .1, .1), **k: {"gesture": g, "box": box, "tip": None, "dir": None, "score": 1.0, **k}
    # blur: același loc, 5 cadre -> un singur eveniment prelungit
    for i in range(5):
        on_vision(1, t + i * .2, {"hands": [hand("middle", (.4 + i * .005, .4, .1, .1))], "nsfw": []})
    b = ev("blur")
    assert len(b) == 1 and abs(b[0]["t1"] - (t + .8 + BLUR_AFTER)) < 1e-6 and b[0]["t0"] == t - BLUR_BEFORE, b
    on_vision(1, t + 5, {"hands": [], "nsfw": [{"label": "x", "box": (.1, .1, .2, .2), "score": .9}]})  # regiune nouă, mai târziu
    assert len(ev("blur")) == 2
    assert tuple(ev("blur")[1]["box"])[0] < .1  # padded
    # thumbs_up: cooldown
    on_vision(1, t, {"hands": [hand("thumbs_up")], "nsfw": []})
    on_vision(1, t + 2, {"hands": [hand("thumbs_up")], "nsfw": []})
    on_vision(1, t + 6, {"hands": [hand("thumbs_up")], "nsfw": []})
    assert len(ev("sticker")) == 2
    # lost: față calmă 10 s, apoi sprâncene ridicate 2 s -> un singur lost, cooldown 20 s
    timeline.clear()
    reset()
    face = lambda brows, op=.1: {"faces": [{"id": 1, "box": (400, 200, 200, 250), "brows": brows, "yaw": 0.0, "gaze_x": 0.0, "open": op}]}
    for i in range(100):
        on_faces(1, t + i * .1, face(.05), 1280, 720)
    assert not ev("lost")
    for i in range(100, 130):
        on_faces(1, t + i * .1, face(.5), 1280, 720)
    lo = ev("lost")
    assert len(lo) == 1 and abs(lo[0]["box"][0] - 400 / 1280) < 1e-6 and abs(lo[0]["t0"] - (t + 10)) < .2, lo
    for i in range(130, 150):
        on_faces(1, t + i * .1, face(.05), 1280, 720)
    for i in range(150, 180):  # a doua expresie, în cooldown (20 s)
        on_faces(1, t + i * .1, face(.5), 1280, 720)
    assert len(ev("lost")) == 1
    for i in range(180, 330):
        on_faces(1, t + i * .1, face(.05), 1280, 720)
    for i in range(330, 360):  # după cooldown
        on_faces(1, t + i * .1, face(.5), 1280, 720)
    assert len(ev("lost")) == 2, len(ev("lost"))
    # vorbește (gura se mișcă) -> nu e pierdut
    timeline.clear()
    reset()
    for i in range(100):
        on_faces(1, t + i * .1, face(.05), 1280, 720)
    for i in range(100, 140):
        on_faces(1, t + i * .1, face(.5, .1 + .4 * (i % 2)), 1280, 720)
    assert not ev("lost")
    # cuvinte: subtitrare mascată + bleep + brand cu deget + brand fără deget + declanșatori
    timeline.clear()
    reset()
    on_faces(1, t, face(.05), 1280, 720)
    on_faces(2, t, {"faces": [{"id": 1, "box": (100, 100, 100, 100)}]}, 1280, 720)
    on_vision(1, t + 10, {"hands": [hand("point", (.5, .5, .1, .1), tip=(.5, .5), dir=(1.0, 0.0))], "nsfw": []})
    w = lambda t0, text, cam=1: {"t0": t + t0, "t1": t + t0 + .4, "text": text, "cam": cam}
    on_words([w(9.5, "this"), w(9.9, "fucking"), w(10.3, "Nike"), w(10.7, "rocks.")])
    assert "f******" in ev("caption")[0]["data"]["text"] and ev("caption")[0]["cam"] is None
    assert len(ev("bleep")) == 1 and abs(ev("bleep")[0]["t0"] - (t + 9.9)) < 1e-6
    lg = ev("logo")
    assert len(lg) == 1 and lg[0]["cam"] == 1 and lg[0]["data"]["brand"] == "nike", lg
    assert lg[0]["box"][0] + lg[0]["box"][2] / 2 > .5  # în direcția degetului
    on_words([w(30, "Adidas"), w(30.5, "is")])  # niciun deget în ±2 s -> colț, toate camerele
    lg = ev("logo")
    assert len(lg) == 2 and lg[1]["cam"] is None and lg[1]["box"][0] > .7
    on_words([w(30.5, "is"), w(31, "great.")])  # recitit din tamponul rulant: fără duplicate la subtitrare
    assert len(ev("caption")) == 2, ev("caption")
    live_before = len(ev("lost"))
    on_words([w(40, "What?")])
    assert len(ev("lost")) == live_before + 1 and ev("lost")[-1]["cam"] in (1, 2)
    on_words([w(45, "hahaha")])
    st = [e for e in ev("sticker") if e["data"]["text"] == "😂"]
    assert {e["cam"] for e in st} == {1, 2}
    on_words([w(46, "lol")])  # cooldown 3 s
    assert len([e for e in ev("sticker") if e["data"]["text"] == "😂"]) == 2
    s = status()
    assert s["events"]["bleep"] == 1 and "transcribe" in s
    timeline.clear()
    reset()
    print("ok")


if __name__ == "__main__":
    _test()

"""Detecții -> evenimente pe fx.timeline. Stare mică per cameră, sub un singur lock.

on_vision(cam, stamp, result)  mâini/NSFW: blur, sticker 👍, memorează degetul arătător
on_faces(cam, stamp, result, w, h)  "pare pierdut" (lost) față de repausul fiecărei fețe
on_words(words)  subtitrări, bleep, logo (cu deget arătător sau în colț), declanșatori
Toate timpurile sunt pe ceasul serverului (cel al cadrelor); testele rulează pe un ceas inventat.
Test: .venv/bin/python -m fx.engine
"""
import difflib
import re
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
POINT_MATCH = 1.5        # s: brandul și degetul se potrivesc dacă sunt la mai puțin de atât
POINT_CONFIRM, POINT_CLOSE = 0.6, 0.15   # deget arătător valid: văzut în >=2 probe în 0.6 s, aceeași cameră, vârfurile aproape
BRAND_P = 0.6            # probabilitatea Whisper minimă a cuvintelor unui brand
LOGO_AHEAD, LOGO_SIZE = 0.12, 0.18   # logo-ul stă la atât din cadru de vârf, în direcția degetului; lățime ca fracție din cadru
LOGO_FOR, CORNER_FOR, CORNER_SIZE = 3.0, 2.5, 0.14
LOGO_WITHOUT_POINT = False   # specificația: logo-ul apare unde arată omul; fără deget nu punem nimic (True = colț pe toate camerele)
MONEY_FOR, MONEY_COOLDOWN = 1.5, 5.0
# --- "pare pierdut" (lost)
BASE_SECONDS, BASE_MIN = 30.0, 3.0   # repausul = mediana ultimelor 30 s; o față rece (sub 3 s de istoric) nu e judecată
BROWS_UP = 0.20          # sprâncene peste repaus cu atât (0..1, blendshape) = ridicate
YAW_OFF = 20.0           # grade: capul întors/înclinat față de repaus
GAZE_OFF = 0.35          # privirea (gaze_x) departe de repaus cu atât
SPEAK_STD = 0.04         # abaterea standard a gurii (open) într-o secundă peste care omul vorbește: atunci nu e "pierdut"
LOST_HOLD = 1.2          # s: expresia trebuie ținută atât
LOST_GAP = 0.4           # s: o pauză mai scurtă de atât în expresie nu o resetează
LOST_FOR, LOST_COOLDOWN = 3.0, 15.0
WARM_SAMPLES = 12        # un chip e judecat abia după atâtea mostre (și BASE_MIN s) de istoric: după tăietură repausul nu e cald
JUMP_POS, JUMP_SIZE, JUMP_GAP = 0.25, 1.6, 2.0   # tăietură/față nouă: centrul sare cu atât din cadru, aria de atâtea ori, sau pauză > 2 s -> istoricul se șterge
SMILE_UP = 0.25          # zâmbet/obraji peste repaus cu atât = zâmbește (și "lost" nu se declanșează)
# --- râs pe față
LAUGH_MOUTH_UP = 0.15    # gura (open/jaw) peste repaus cu atât
LAUGH_HOLD, LAUGH_GAP = 0.4, 0.3   # s: zâmbet + gură deschisă ținute atât; pauze mai scurte nu resetează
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
_laugh_cam = {}                  # cam -> t ultimului 😂 (față sau cuvânt)
_lsince = {}                     # (cam, id) -> (început râs, ultima dată văzută)
_money_t = -1e9
_words = []
_logos = []                      # evenimente logo recente (dedup același brand/cameră)
_caps = {}                       # round(t0, 2) -> eveniment caption
_done = set()                    # chei (brand/bleep) deja trecute pe axă
live = lambda: None              # server.py pune aici camera din emisie


def reset():
    global _laugh_t, _words, _money_t
    with _lock:
        _money_t = -1e9
        for d in (_count, _seen, _blur, _thumb, _faces, _hist, _since, _lost_t, _caps, _laugh_cam, _lsince):
            d.clear()
        _points.clear()
        _logos.clear()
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
            if hist and _cut(hist[-1], stamp, box):  # alt cadru/față nouă cu același id: repaus nou
                hist.clear()
                _since.pop(key, None)
                _lsince.pop(key, None)
            g = lambda k: f.get(k)
            hist.append((stamp, g("brows"), g("yaw"), g("gaze_x"), g("open"), g("smile"), g("cheek"), g("jaw"), box))
            while hist and hist[0][0] < stamp - BASE_SECONDS:
                hist.popleft()
            _judge(cam, stamp, key, hist, box)
            _laugh_face(cam, stamp, key, hist, box)
        _faces[cam] = {"t": stamp, "w": frame_w, "h": frame_h, "faces": seen}
        for key in [k for k in _hist if k[0] == cam and k[1] not in {s["id"] for s in seen}
                    and _hist[k][-1][0] < stamp - BASE_SECONDS]:
            del _hist[key]
            _since.pop(key, None)
            _lsince.pop(key, None)


def _cut(prev, stamp, box):
    pb = prev[8]
    if stamp - prev[0] > JUMP_GAP:
        return True
    jump = abs(box[0] + box[2] / 2 - pb[0] - pb[2] / 2) > JUMP_POS or abs(box[1] + box[3] / 2 - pb[1] - pb[3] / 2) > JUMP_POS
    ratio = (box[2] * box[3]) / max(pb[2] * pb[3], 1e-6)
    return jump or ratio > JUMP_SIZE or ratio < 1 / JUMP_SIZE


def _up(hist, *idx, ref=None):
    """Cel mai mare salt peste repaus al câmpurilor idx în ultima mostră (None dacă nu avem date); ref = mostrele pentru repaus (implicit hist)."""
    out = []
    for i in idx:
        m = _med(ref or hist, i)
        if hist[-1][i] is not None and m is not None:
            out.append(hist[-1][i] - m)
    return max(out) if out else None


def _warm(hist):
    return len(hist) >= WARM_SAMPLES and hist[-1][0] - hist[0][0] >= BASE_MIN


def _laugh_face(cam, stamp, key, hist, box):
    """Zâmbet (sau obraji) + gură deschisă, ambele peste repausul feței, ținute LAUGH_HOLD -> 😂 lângă față."""
    if not _warm(hist):
        return
    on = (_up(hist, 5, 6) or 0) > SMILE_UP and (_up(hist, 4, 7) or 0) > LAUGH_MOUTH_UP
    start, last = _lsince.get(key, (None, None))
    if not on:
        if start is not None and stamp - last > LAUGH_GAP:
            del _lsince[key]
        return
    if start is None or stamp - last > LAUGH_GAP:
        start = stamp
    _lsince[key] = (start, stamp)
    if stamp - start >= LAUGH_HOLD and stamp - _laugh_cam.get(cam, -1e9) >= LAUGH_COOLDOWN:
        _laugh_cam[cam] = stamp
        _add("sticker", cam, stamp, stamp + LAUGH_FOR, _laugh_box(box), {"text": "😂"})


def _laugh_box(face):
    x, y, w, h = face
    c = (min(x + w * .9, .95), max(y, .08))
    return _clamp((c[0] - .05, c[1] - .05, .1, .1))


def _med(h, i):
    v = [x[i] for x in h if x[i] is not None]
    return statistics.median(v) if v else None


def _judge(cam, stamp, key, hist, box):
    if not _warm(hist):  # față rece: nu o judecăm
        return
    ref = hist
    cur = hist[-1]
    d = lambda i: None if cur[i] is None or _med(ref, i) is None else cur[i] - _med(ref, i)
    brows, yaw, gaze = d(1), d(2), d(3)
    cues = (brows or 0) > BROWS_UP, abs(yaw or 0) > YAW_OFF, abs(gaze or 0) > GAZE_OFF
    odd = sum(cues) >= 2 \
        and not _speaking(cam, key[1], hist) and (_up(hist, 5, 6, ref=ref) or 0) <= SMILE_UP  # zâmbet = nu e pierdut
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
    def sure(p):  # confirmat: altă probă (alt stamp) pe aceeași cameră în 0.6 s, vârf apropiat
        return any(q[0] == p[0] and q[1] != p[1] and abs(q[1] - p[1]) <= POINT_CONFIRM
                   and abs(q[2][0] - p[2][0]) + abs(q[2][1] - p[2][1]) <= POINT_CLOSE for q in _points)
    c = [p for p in _points if abs(p[1] - t) <= POINT_MATCH and sure(p)]
    return min(c, key=lambda p: abs(p[1] - t)) if c else None


def _aspect(cam):
    f = _faces.get(cam)
    return f["w"] / f["h"] if f else 16 / 9


def _same_caption(ln):
    """Subtitrarea existentă care se suprapune în timp cu linia și are text la fel/inclus (fraza re-segmentată de Whisper)."""
    a = re.sub(r"\W+", " ", W.fold(ln["text"])).strip()
    for e in _caps.values():
        if e["t0"] < ln["t1"] + CAPTION_TAIL and ln["t0"] < e["t1"]:
            b = re.sub(r"\W+", " ", W.fold(e["data"]["text"])).strip()
            if a in b or b in a or difflib.SequenceMatcher(None, a, b).ratio() >= .6:
                return e


def on_words(new):
    global _words, _laugh_t, _money_t
    with _lock:
        if not new:
            return
        _seen["words"] = new[-1]["t1"]
        _words = [w for w in _words + list(new) if w["t1"] >= new[-1]["t1"] - WORDS_KEEP]
        for ln in W.caption_lines(_words):  # (a) subtitrări: o linie = un eveniment; Whisper re-segmentează -> aceeași frază, alt t0
            e = _same_caption(ln)
            if e:
                if len(ln["text"]) >= len(e["data"]["text"]):
                    e["data"]["text"] = ln["text"]
                e["t0"], e["t1"] = min(e["t0"], ln["t0"]), max(e["t1"], ln["t1"] + CAPTION_TAIL)
            else:
                _caps[round(ln["t0"], 2)] = _add("caption", None, ln["t0"], ln["t1"] + CAPTION_TAIL, None, {"text": ln["text"]})
        for k in [k for k in _caps if _caps[k]["t1"] < new[-1]["t1"] - WORDS_KEEP - 5]:
            del _caps[k]
        bad = dict(zip(map(id, _words), W.flags([w["text"] for w in _words])))  # context: "pe mă-ta"
        for w in new:  # (b) bleep
            k = ("bleep", round(w["t0"], 1), W.fold(w["text"]))  # Whisper re-emite cuvinte: un bleep per cuvânt
            if bad.get(id(w), W.profanity(w["text"])) and k not in _done:
                _done.add(k)
                _add("bleep", None, w["t0"], w["t1"])
        for b in W.brands(_words):  # (c) branduri; dedup: același brand la același t0
            k = ("brand", b["brand"], round(b["t0"], 1))
            if k in _done or b["t0"] < new[0]["t0"] - 3.0:
                continue
            if b["p"] < BRAND_P:  # Whisper nesigur: poate fi un cuvânt inventat
                continue
            _done.add(k)
            p = _point_near(b["t0"])
            if p:
                cam, _, tip, dr, _b = p
                a = _aspect(cam)
                w_, h_ = LOGO_SIZE, LOGO_SIZE * a
                cx, cy = tip[0] + dr[0] * LOGO_AHEAD, tip[1] + dr[1] * LOGO_AHEAD * a
                box, t1 = _clamp((cx - w_ / 2, cy - h_ / 2, w_, h_)), b["t0"] + LOGO_FOR
                _logos[:] = [e for e in _logos if e["t1"] >= b["t0"] - 10.0]
                e = next((e for e in _logos if e["cam"] == cam and e["data"]["brand"] == b["brand"]
                          and e["t0"] < t1 and b["t0"] < e["t1"]), None)  # același brand, aceeași cameră, suprapus: prelungim, nu dublăm
                if e:
                    e["t1"], e["box"] = max(e["t1"], t1), tuple(box)
                else:
                    _logos.append(_add("logo", cam, b["t0"], t1, box, {"brand": b["brand"]}))
            elif LOGO_WITHOUT_POINT:  # fără deget: colț dreapta-sus pe toate camerele
                s = CORNER_SIZE
                _add("logo", None, b["t0"], b["t0"] + CORNER_FOR, (1 - s - .02, .03, s, s), {"brand": b["brand"]})
        trig = W.triggers(" ".join(w["text"] for w in new))  # (d) fraza ruptă între două loturi nu declanșează
        t = new[0]["t0"]
        if "lost" in trig:
            cam = live()  # doar cea mai mare față de pe camera live, nu alegem altă cameră
            f = _biggest(cam) if cam in _faces else None
            if f and t - _lost_t.get(cam, -1e9) >= LOST_COOLDOWN:
                _lost_t[cam] = t
                _add("lost", cam, t, t + LOST_FOR, f["box"])
        if "money" in trig and t - _money_t >= MONEY_COOLDOWN:
            _money_t = t
            cam = live()
            if cam not in _faces or not _biggest(cam):
                cam = next((c for c in _faces if _biggest(c)), None)
            f = _biggest(cam) if cam is not None else None
            if f:
                _add("sticker", cam, t, t + MONEY_FOR, _laugh_box(f["box"]), {"text": "💰"})
        if "laugh" in trig and t - _laugh_t >= LAUGH_COOLDOWN:
            _laugh_t = t
            for cam in sorted(_faces):
                f = _biggest(cam)
                if f:
                    _laugh_cam[cam] = t
                    _add("sticker", cam, t, t + LAUGH_FOR, _laugh_box(f["box"]), {"text": "😂"})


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
    face = lambda brows, op=.1: {"faces": [{"id": 1, "box": (400, 200, 200, 250), "brows": brows, "yaw": 30.0 if brows > .3 else 0.0, "gaze_x": 0.0, "open": op}]}  # sprâncene sus + cap întors = 2 indicii
    for i in range(100):
        on_faces(1, t + i * .1, face(.05), 1280, 720)
    assert not ev("lost")
    for i in range(100, 130):
        on_faces(1, t + i * .1, face(.5), 1280, 720)
    lo = ev("lost")
    assert len(lo) == 1 and abs(lo[0]["box"][0] - 400 / 1280) < 1e-6 and abs(lo[0]["t0"] - (t + 10)) < .2, lo
    for i in range(130, 150):
        on_faces(1, t + i * .1, face(.05), 1280, 720)
    for i in range(150, 180):  # a doua expresie, în cooldown (15 s)
        on_faces(1, t + i * .1, face(.5), 1280, 720)
    assert len(ev("lost")) == 1
    for i in range(180, 330):
        on_faces(1, t + i * .1, face(.05), 1280, 720)
    for i in range(330, 360):  # după cooldown
        on_faces(1, t + i * .1, face(.5), 1280, 720)
    assert len(ev("lost")) == 2, len(ev("lost"))
    # lost rapid: 3 s calm (warm-up scurt), apoi sprâncene sus -> lost în ~1 s
    timeline.clear()
    reset()
    for i in range(30):
        on_faces(1, t + i * .1, face(.05), 1280, 720)
    for i in range(30, 45):
        on_faces(1, t + i * .1, face(.5), 1280, 720)
    lo = ev("lost")
    assert len(lo) == 1 and lo[0]["t0"] - (t + 3) < .2 and lo[0]["t1"] - LOST_FOR - (t + 3) < 1.5, lo
    # față cu ID nou (rece): nu e judecată, fără repaus împrumutat
    timeline.clear()
    reset()
    idf = lambda fid, brows: {"faces": [{**face(brows)["faces"][0], "id": fid}]}
    for i in range(100):
        on_faces(1, t + i * .1, idf(1, .05), 1280, 720)
    for i in range(100, 120):
        on_faces(1, t + i * .1, idf(2, .5), 1280, 720)
    assert not ev("lost")
    # un singur indiciu (doar capul întors) nu e "pierdut"
    timeline.clear()
    reset()
    one = lambda **k: {"faces": [{**face(.05)["faces"][0], **k}]}
    for i in range(100):
        on_faces(1, t + i * .1, one(), 1280, 720)
    for i in range(100, 140):
        on_faces(1, t + i * .1, one(yaw=40.0), 1280, 720)
    assert not ev("lost")
    for i in range(140, 170):  # cap întors + privire departe = 2 indicii
        on_faces(1, t + i * .1, one(yaw=40.0, gaze_x=.6), 1280, 720)
    assert len(ev("lost")) == 1
    # vorbește (gura se mișcă) -> nu e pierdut
    timeline.clear()
    reset()
    for i in range(100):
        on_faces(1, t + i * .1, face(.05), 1280, 720)
    for i in range(100, 140):
        on_faces(1, t + i * .1, face(.5, .1 + .4 * (i % 2)), 1280, 720)
    assert not ev("lost")
    # hard cut: aceeași față (id 1) reapare în alt loc/mărime după calm; "lost" nu merge pe repaus rece
    timeline.clear()
    reset()
    for i in range(100):
        on_faces(1, t + i * .1, face(.05), 1280, 720)
    cut = lambda brows: {"faces": [{"id": 1, "box": (50, 50, 80, 100), "brows": brows, "yaw": 0.0, "gaze_x": 0.0, "open": .1}]}
    for i in range(100, 130):
        on_faces(1, t + i * .1, cut(.5), 1280, 720)
    assert not ev("lost") and len(_hist[(1, 1)]) == 30
    # zâmbește + sprâncene sus după repaus cald -> nu e pierdut
    timeline.clear()
    reset()
    sm = lambda: {"faces": [{"id": 1, "box": (400, 200, 200, 250), "brows": .5, "yaw": 0.0, "gaze_x": 0.0, "open": .1, "smile": .8, "cheek": .1}]}
    for i in range(100):
        on_faces(1, t + i * .1, face(.05) if False else {"faces": [{**face(.05)["faces"][0], "smile": .1, "cheek": .1}]}, 1280, 720)
    for i in range(100, 130):
        on_faces(1, t + i * .1, sm(), 1280, 720)
    assert not ev("lost")
    # râs pe față: zâmbet + gură deschisă ținute 0.4 s -> un 😂 lângă față, cooldown pe cameră
    timeline.clear()
    reset()
    calm = lambda: {"faces": [{**face(.05)["faces"][0], "smile": .1, "cheek": .1, "jaw": .05}]}
    lau = lambda: {"faces": [{**face(.05)["faces"][0], "smile": .7, "cheek": .5, "open": .6, "jaw": .6}]}
    for i in range(100):
        on_faces(1, t + i * .1, calm(), 1280, 720)
    for i in range(100, 103):  # 0.2 s: prea scurt
        on_faces(1, t + i * .1, lau(), 1280, 720)
    assert not ev("sticker")
    for i in range(103, 110):
        on_faces(1, t + i * .1, lau(), 1280, 720)
    st = ev("sticker")
    assert len(st) == 1 and st[0]["data"]["text"] == "😂" and st[0]["cam"] == 1, st
    # cuvinte: subtitrare mascată + bleep + brand cu deget + brand fără deget + declanșatori
    timeline.clear()
    reset()
    on_faces(1, t, face(.05), 1280, 720)
    on_faces(2, t, {"faces": [{"id": 1, "box": (100, 100, 100, 100)}]}, 1280, 720)
    w = lambda t0, text, cam=1: {"t0": t + t0, "t1": t + t0 + .4, "text": text, "cam": cam}
    on_vision(1, t + 10, {"hands": [hand("point", (.5, .5, .1, .1), tip=(.5, .5), dir=(1.0, 0.0))], "nsfw": []})
    on_vision(1, t + 10.3, {"hands": [hand("point", (.5, .5, .1, .1), tip=(.5, .5), dir=(1.0, 0.0))], "nsfw": []})
    on_words([w(9.5, "this"), w(9.9, "fucking"), w(10.3, "Nike"), w(10.7, "rocks.")])
    assert "f******" in ev("caption")[0]["data"]["text"] and ev("caption")[0]["cam"] is None
    assert len(ev("bleep")) == 1 and abs(ev("bleep")[0]["t0"] - (t + 9.9)) < 1e-6
    lg = ev("logo")
    assert len(lg) == 1 and lg[0]["cam"] == 1 and lg[0]["data"]["brand"] == "nike", lg
    assert lg[0]["box"][0] + lg[0]["box"][2] / 2 > .5  # în direcția degetului
    on_words([w(30, "Adidas"), w(30.5, "is")])  # niciun deget în ±2 s -> nimic (LOGO_WITHOUT_POINT=False)
    assert len(ev("logo")) == 1
    on_words([w(30.5, "is"), w(31, "great.")])  # recitit din tamponul rulant: fără duplicate la subtitrare
    assert len(ev("caption")) == 2, ev("caption")
    live_before = len(ev("lost"))
    global live
    on_words([w(40, "What?")])  # live() = None: nu alegem altă cameră
    assert len(ev("lost")) == live_before
    live = lambda: 2
    on_words([w(40, "What?")])
    assert len(ev("lost")) == live_before + 1 and ev("lost")[-1]["cam"] == 2
    on_words([w(35, "fucking")])
    on_words([w(35, "fucking"), w(35.5, "x")])  # re-emis: tot un singur bleep nou
    assert len(ev("bleep")) == 2
    on_words([w(42, "bani")])
    assert [e["data"]["text"] for e in ev("sticker")].count("💰") == 1
    on_words([w(45, "hahaha")])
    st = [e for e in ev("sticker") if e["data"]["text"] == "😂"]
    assert {e["cam"] for e in st} == {1, 2}
    on_words([w(46, "lol")])  # cooldown 3 s
    assert len([e for e in ev("sticker") if e["data"]["text"] == "😂"]) == 2
    on_words([w(50, "bun"), w(50.5, "venit"), w(51, "la"), w(51.5, "podcastul"), w(52, "nostru"), w(52.5, "de"), w(53, "astăzi.")])
    on_words([w(60, "Salut,"), w(60.5, "tuturor,")])  # două linii cu text diferit, chiar suprapuse în timp: rămân două
    on_words([w(77, "mulțumim.")])  # tamponul pierde începutul frazei -> liniile se rup altfel: aceeași frază, alt t0, fără subtitrare nouă
    cp = [e["data"]["text"] for e in ev("caption") if t + 50 <= e["t0"] < t + 56]
    assert len(cp) == 1 and cp[0] == "bun venit la podcastul nostru de astăzi.", cp
    assert len([e for e in ev("caption") if t + 60 <= e["t0"] < t + 62]) == 2
    for dt in (80, 80.2):
        on_vision(1, t + dt, {"hands": [hand("point", (.5, .5, .1, .1), tip=(.3, .5), dir=(1.0, 0.0))], "nsfw": []})
    n0 = len(ev("logo"))
    on_words([w(80, "Beach,"), w(80.4, "please!")])  # două cuvinte Whisper -> brand beachplease
    on_words([w(81, "beach"), w(81.4, "please")])  # repetat la 1 s: același logo, prelungit
    bp = [e for e in ev("logo") if e["data"]["brand"] == "beachplease"]
    assert len(ev("logo")) == n0 + 1 and len(bp) == 1 and bp[0]["cam"] == 1 and abs(bp[0]["t1"] - (t + 81 + LOGO_FOR)) < 1e-6, bp
    n0 = len(ev("logo"))  # deget văzut o singură dată (neconfirmat) -> niciun logo
    on_vision(1, t + 100, {"hands": [hand("point", (.5, .5, .1, .1), tip=(.3, .5), dir=(1.0, 0.0))], "nsfw": []})
    on_words([w(100, "Adidas")])
    assert len(ev("logo")) == n0
    on_vision(1, t + 100.2, {"hands": [hand("point", (.5, .5, .1, .1), tip=(.3, .5), dir=(1.0, 0.0))], "nsfw": []})
    on_words([{**w(100.5, "Adidas"), "p": .4}])  # deget confirmat, dar Whisper nesigur -> niciun logo
    assert len(ev("logo")) == n0
    on_words([w(101, "Adidas")])
    assert len(ev("logo")) == n0 + 1
    s = status()
    assert s["events"]["bleep"] == 2 and "transcribe" in s
    timeline.clear()
    reset()
    print("ok")


if __name__ == "__main__":
    _test()

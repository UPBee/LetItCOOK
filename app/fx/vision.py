"""Gesturi de mână și regiuni NSFW dintr-un cadru. Rulează în procesele de analiză ale serverului.

analyze(cam, jpeg, stamp=None) -> {"hands": [...], "nsfw": [...]}
hand = {"gesture": middle|point|thumbs_up|open|fist|None, "box": (x,y,w,h) 0..1, "tip", "dir", "score"}
region = {"label", "box": (x,y,w,h) 0..1, "score"}
Mâini: MediaPipe HandLandmarker + reguli geometrice. NSFW: NudeNet 320n (YOLOv8 ONNX), cel mult la 0,5 s per cameră.
Test: .venv/bin/python -m fx.vision
"""
import math
import os
import time
from collections import deque
import urllib.request
from pathlib import Path

import cv2
import mediapipe as mp
import numpy as np
from mediapipe.tasks.python import BaseOptions, vision

MODELS = Path(__file__).with_name("models")
HAND_MODEL = MODELS / "hand_landmarker.task"
HAND_URL = "https://storage.googleapis.com/mediapipe-models/hand_landmarker/hand_landmarker/float16/latest/hand_landmarker.task"
NSFW_MODEL = MODELS / "320n.onnx"  # din roata pip `nudenet` 3.4.2 (GitHub releases cere login fără browser)
MAX_W = 960         # lățimea maximă pentru mâini
NSFW_EVERY = 0.5    # secunde între două rulări NSFW per cameră
NSFW_SCORE = 0.45
NSFW_SIZE = 320
EXTEND = 1.1        # deget întins: vârful e cu 10% mai departe de încheietură decât PIP
THUMB = 1.2         # degetul mare: vârful față de baza arătătorului vs IP
UP = 0.5            # thumbs_up: vârful peste MCP cu cel puțin 0,5 x palma
PAD = 0.15
NSFW_LABELS = [
    "FEMALE_GENITALIA_COVERED", "FACE_FEMALE", "BUTTOCKS_EXPOSED", "FEMALE_BREAST_EXPOSED",
    "FEMALE_GENITALIA_EXPOSED", "MALE_BREAST_EXPOSED", "ANUS_EXPOSED", "FEET_EXPOSED", "BELLY_COVERED",
    "FEET_COVERED", "ARMPITS_COVERED", "ARMPITS_EXPOSED", "FACE_MALE", "BELLY_EXPOSED",
    "MALE_GENITALIA_EXPOSED", "ANUS_COVERED", "FEMALE_BREAST_COVERED", "BUTTOCKS_COVERED"]
SHOWN = {"FEMALE_BREAST_EXPOSED", "FEMALE_GENITALIA_EXPOSED", "MALE_GENITALIA_EXPOSED", "BUTTOCKS_EXPOSED", "ANUS_EXPOSED"}
VIDEO = os.environ.get("HANDS_MODE", "video") != "image"  # VIDEO = urmărire între cadre (mai rapid, mai stabil)
CONFIRM_WINDOW = 0.6  # s: gestul "middle" trebuie văzut în >=2 din ultimele 3 probe ale camerei, din această fereastră

_hands = {}         # cam -> HandLandmarker (VIDEO: starea de urmărire e per cameră, deci per proces o cameră = un obiect)
_ts = {}            # cam -> ultimul timestamp_ms dat landmarker-ului (strict crescător)
_votes = {}         # cam -> deque[(stamp, bool middle)] ultimele 3 probe
_nsfw = None        # ("ort", sesiune, nume intrare) | ("cv", net) | False = indisponibil
_cache = {}         # cam -> (moment, regiuni)
_warned = set()


def _warn(key, msg):
    if key not in _warned:
        _warned.add(key)
        print("[fx.vision]", msg)


def _hand_landmarker(cam=0):
    key = cam if VIDEO else None
    if key not in _hands:
        if not HAND_MODEL.exists():
            print("[fx.vision] descarc hand_landmarker.task ...")
            MODELS.mkdir(exist_ok=True)
            urllib.request.urlretrieve(HAND_URL, HAND_MODEL)  # ridică excepție dacă pică: prinsă în analyze
        _hands[key] = vision.HandLandmarker.create_from_options(vision.HandLandmarkerOptions(
            base_options=BaseOptions(model_asset_path=str(HAND_MODEL)),
            running_mode=vision.RunningMode.VIDEO if VIDEO else vision.RunningMode.IMAGE, num_hands=4))
    return _hands[key]


def classify(p):
    """p: 21 puncte (x, y) în pixeli sau normalizate -> gest. Reguli independente de rotație, în afară de thumbs_up."""
    p = np.asarray(p, float)[:, :2]
    d = lambda a, b: float(np.linalg.norm(p[a] - p[b]))
    palm = d(0, 9) or 1e-6
    ext = [d(t, 0) > d(t - 2, 0) * EXTEND for t in (8, 12, 16, 20)]  # PIP = vârf - 2
    index, middle, ring, pinky = ext
    thumb = d(4, 5) > d(3, 5) * THUMB and d(4, 5) > 0.3 * palm
    if middle and not (index or ring or pinky):
        return "middle"
    if index and not (middle or ring or pinky):
        return "point"
    if not any(ext):
        return "thumbs_up" if thumb and (p[2][1] - p[4][1]) > UP * palm else "fist"
    if all(ext):
        return "open"
    return None


def _hand(p, score):
    gesture = classify(p)
    x0, y0, x1, y1 = p[:, 0].min(), p[:, 1].min(), p[:, 0].max(), p[:, 1].max()
    w, h = (x1 - x0) * (1 + 2 * PAD), (y1 - y0) * (1 + 2 * PAD)
    x, y = max(0.0, x0 - (x1 - x0) * PAD), max(0.0, y0 - (y1 - y0) * PAD)
    hand = {"gesture": gesture, "box": (float(x), float(y), float(min(w, 1 - x)), float(min(h, 1 - y))),
            "tip": None, "dir": None, "score": float(score)}
    if gesture == "point":
        v = p[8] - p[5]
        n = float(np.linalg.norm(v)) or 1e-6
        hand["tip"] = (float(p[8][0]), float(p[8][1]))
        hand["dir"] = (float(v[0] / n), float(v[1] / n))
    return hand


def _find_hands(bgr, cam=0, stamp=None):
    h, w = bgr.shape[:2]
    if w > MAX_W:
        bgr = cv2.resize(bgr, (MAX_W, round(h * MAX_W / w)), interpolation=cv2.INTER_AREA)
    rgb = np.ascontiguousarray(cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB))
    img = mp.Image(image_format=mp.ImageFormat.SRGB, data=rgb)
    if VIDEO:
        ms = int((time.monotonic() if stamp is None else stamp) * 1000)
        ms = _ts[cam] = ms if ms > _ts.get(cam, -1) else _ts[cam] + 1  # strict crescător per cameră
        res = _hand_landmarker(cam).detect_for_video(img, ms)
    else:
        res = _hand_landmarker().detect(img)
    out = []
    for lm, cat in zip(res.hand_landmarks, res.handedness):
        out.append(_hand(np.array([(q.x, q.y) for q in lm]), cat[0].score))
    return out


def _confirm(cam, stamp, hands):
    """Middle finger: doar dacă e văzut în >=2 din ultimele 3 probe ale camerei. Pune "raw_gesture" și "since"
    (primul stamp al seriei, ca blur-ul să acopere și începutul)."""
    v = _votes.setdefault(cam, deque(maxlen=3))
    mid = any(h["gesture"] == "middle" for h in hands)
    v.append((stamp, mid))
    seen = [t for t, m in v if m and 0 <= stamp - t <= CONFIRM_WINDOW]
    ok = len(seen) >= 2
    for h in hands:
        h["raw_gesture"] = h["gesture"]
        if h["gesture"] == "middle":
            h["since"] = min(seen)
            if not ok:
                h["gesture"] = None


def _nsfw_model():
    """onnxruntime (CUDA dacă există) altfel cv2.dnn pe procesor; False dacă lipsește modelul."""
    global _nsfw
    if _nsfw is not None:
        return _nsfw
    _nsfw = False
    if not NSFW_MODEL.exists():
        print("[fx.vision] lipsește", NSFW_MODEL, "- NSFW oprit")
        return _nsfw
    try:
        import onnxruntime as ort
        if hasattr(ort, "preload_dlls"):
            try:
                ort.preload_dlls()
            except Exception:
                pass
        prov = [p for p in ("CUDAExecutionProvider", "CPUExecutionProvider") if p in ort.get_available_providers()]
        s = ort.InferenceSession(str(NSFW_MODEL), providers=prov)
        print("[fx.vision] NSFW pe", s.get_providers()[0])
        _nsfw = ("ort", s, s.get_inputs()[0].name)
    except Exception as e:
        print("[fx.vision] NSFW fără onnxruntime, cv2.dnn pe procesor:", e)
        try:
            _nsfw = ("cv", cv2.dnn.readNetFromONNX(str(NSFW_MODEL)))
        except Exception as e2:
            print("[fx.vision] NSFW oprit:", e2)
    return _nsfw


def decode(out, size, score_min=NSFW_SCORE):
    """Ieșire YOLOv8 (1, 4+18, N) pe cadru pătrat `size` -> [(label, (x,y,w,h) 0..1, scor)] doar clase EXPOSED."""
    rows = np.asarray(out).reshape(4 + len(NSFW_LABELS), -1).T
    cls = rows[:, 4:]
    ids, scores = cls.argmax(1), cls.max(1)
    keep = np.nonzero((scores >= score_min) & np.isin(ids, [i for i, n in enumerate(NSFW_LABELS) if n in SHOWN]))[0]
    if not len(keep):
        return []
    b = rows[keep, :4]
    boxes = np.stack([b[:, 0] - b[:, 2] / 2, b[:, 1] - b[:, 3] / 2, b[:, 2], b[:, 3]], 1) / NSFW_SIZE
    picked = cv2.dnn.NMSBoxes(boxes.tolist(), scores[keep].tolist(), score_min, 0.45)
    res = []
    for i in np.array(picked).reshape(-1):
        x, y, w, h = np.clip(boxes[i], 0, 1)
        res.append({"label": NSFW_LABELS[ids[keep[i]]], "box": (float(x), float(y), float(min(w, 1 - x)), float(min(h, 1 - y))),
                    "score": float(scores[keep[i]])})
    return res


def _find_nsfw(bgr):
    m = _nsfw_model()
    if not m:
        return []
    h, w = bgr.shape[:2]
    side = max(h, w)  # ca NudeNet: padding jos/dreapta până la pătrat
    sq = cv2.copyMakeBorder(bgr, 0, side - h, 0, side - w, cv2.BORDER_CONSTANT)
    blob = cv2.dnn.blobFromImage(sq, 1 / 255.0, (NSFW_SIZE, NSFW_SIZE), swapRB=True)
    if m[0] == "ort":
        out = m[1].run(None, {m[2]: blob})[0]
    else:
        m[1].setInput(blob)
        out = m[1].forward()
    res = decode(out, side)
    for r in res:  # din pătratul cu padding înapoi în coordonatele cadrului
        x, y, bw, bh = r["box"]
        x, y, bw, bh = x * side / w, y * side / h, bw * side / w, bh * side / h
        x, y = min(x, 1.0), min(y, 1.0)
        r["box"] = (x, y, min(bw, 1 - x), min(bh, 1 - y))
    return res


def analyze(cam, jpeg, stamp=None):
    """Nu ridică niciodată: cadru prost -> {"hands": [], "nsfw": []}."""
    try:
        bgr = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)
        if bgr is None:
            raise ValueError("jpeg nedecodabil")
    except Exception as e:
        _warn("decode", f"cadru prost: {e}")
        return {"hands": [], "nsfw": []}
    out = {"hands": [], "nsfw": []}
    now = stamp if stamp is not None else time.monotonic()
    try:
        out["hands"] = _find_hands(bgr, cam, now)
        _confirm(cam, now, out["hands"])
    except Exception as e:
        _warn("hands", f"mâini: {e!r}")
    last = _cache.get(cam)
    if last and 0 <= now - last[0] < NSFW_EVERY:
        out["nsfw"] = last[1]
        return out
    try:
        out["nsfw"] = _find_nsfw(bgr)
    except Exception as e:
        _warn("nsfw", f"nsfw: {e!r}")
    _cache[cam] = (now, out["nsfw"])
    return out


def _synthetic(fingers, thumb, angle=0.0):
    """Mână sintetică, 21 puncte, palma în sus (y în jos). fingers: 4 bool (întins?); thumb: 'up'|'curl'|'out'."""
    P = np.zeros((21, 2))
    xs = [0.15, 0.05, -0.05, -0.15]  # arătătorul pe partea degetului mare
    for k, (x, ext) in enumerate(zip(xs, fingers)):
        base = 5 + 4 * k
        P[base] = (x, -1.0)                      # MCP
        P[base + 1] = (x, -1.4)                  # PIP
        if ext:
            P[base + 2], P[base + 3] = (x, -1.65), (x, -1.9)
        else:
            P[base + 2], P[base + 3] = (x, -1.3), (x, -1.1)  # îndoit înapoi spre palmă
    P[1], P[2] = (0.15, -0.2), (0.3, -0.5)
    if thumb == "up":      # întins în sus, peste MCP
        P[2], P[3], P[4] = (0.35, -0.6), (0.4, -1.0), (0.4, -1.35)
    elif thumb == "out":   # întins lateral
        P[3], P[4] = (0.55, -0.6), (0.85, -0.65)
    else:                  # peste palmă
        P[3], P[4] = (0.15, -0.75), (0.0, -0.8)
    c, s = math.cos(angle), math.sin(angle)
    return P @ np.array([[c, -s], [s, c]]).T


def _selftest():
    for ang in (0.0, 0.8, -1.2, 2.5, math.pi):
        t = lambda f, th, g, ang=ang: (classify(_synthetic(f, th, ang)), g)
        for got, want in (t([0, 1, 0, 0], "curl", "middle"), t([0, 1, 0, 0], "out", "middle"),
                          t([1, 0, 0, 0], "curl", "point"), t([1, 1, 1, 1], "out", "open"),
                          t([0, 0, 0, 0], "curl", "fist")):
            assert got == want, (ang, got, want)
    assert classify(_synthetic([0, 0, 0, 0], "up")) == "thumbs_up"
    assert classify(_synthetic([0, 0, 0, 0], "up", math.pi)) == "fist"  # thumbs_up doar cu degetul în sus în imagine
    assert classify(_synthetic([1, 1, 0, 0], "curl")) is None
    print("classify sintetic ok")
    assert analyze(0, b"garbage") == {"hands": [], "nsfw": []}
    assert analyze(0, b"") == {"hands": [], "nsfw": []}
    print("garbage ok")
    mid = lambda: [{"gesture": "middle"}]
    _votes.pop(77, None)
    a, b, c = mid(), mid(), [{"gesture": "open"}]
    _confirm(77, 1.0, a)
    assert a[0]["gesture"] is None and a[0]["raw_gesture"] == "middle"  # prima probă: nu încă
    _confirm(77, 1.1, b)
    assert b[0]["gesture"] == "middle" and b[0]["since"] == 1.0, b  # a doua: confirmat, începe de la prima
    _confirm(77, 1.2, c)
    assert c[0]["gesture"] == "open"
    print("confirm ok")

    S = Path("/tmp/claude-1000/s/293033130241/scratchpad")
    for cam, (name, want) in enumerate((("pointing_up", "point"), ("thumbs_up", "thumbs_up")), 10):
        f = S / f"{name}.jpg"
        if not f.exists():
            urllib.request.urlretrieve(f"https://storage.googleapis.com/mediapipe-tasks/gesture_recognizer/{name}.jpg", f)
        r = analyze(cam, f.read_bytes())
        print(name, r["hands"])
        assert r["hands"] and r["hands"][0]["gesture"] == want, (name, r)
    p = analyze(2, (S / "pointing_up.jpg").read_bytes())["hands"][0]
    assert p["tip"] and p["dir"] and p["dir"][1] < -0.5, p  # arată în sus în imagine

    img = np.random.default_rng(0).integers(0, 255, (720, 1280, 3), np.uint8)
    jpg = cv2.imencode(".jpg", img)[1].tobytes()
    analyze(3, jpg), analyze(3, jpg, stamp=1.0)
    n = 10
    t = time.perf_counter()
    for _ in range(n):
        _find_hands(img)
    print(f"hands {1000 * (time.perf_counter() - t) / n:.1f} ms / 1280x720")
    t = time.perf_counter()
    for _ in range(n):
        _find_nsfw(img)
    print(f"nsfw  {1000 * (time.perf_counter() - t) / n:.1f} ms / 1280x720 ({'on' if _nsfw else 'OFF'})")
    a = analyze(5, jpg, stamp=10.0)
    assert analyze(5, jpg, stamp=10.2)["nsfw"] is _cache[5][1]  # cache sub 0,5 s
    print(analyze(5, jpg, stamp=11.0))
    print("ok")


if __name__ == "__main__":
    _selftest()

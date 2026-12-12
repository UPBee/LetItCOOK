"""Trăsăturile fețelor dintr-un cadru. Rulează în procesele de analiză ale serverului.

features(cam, jpeg) -> {"faces": [...], "scene": 0..1}: câte un dict pe față, cu ID stabil între cadre.
Legarea în timp și cu sunetul (cine vorbește) e în ai/scene.py, în procesul principal.
analyze(cam, jpeg) -> 0..1 rămâne pentru serverul vechi, până trece pe features + scene.
Test: .venv/bin/python -m ai.face [poza.jpg]
"""
import itertools
import math
import time
from collections import deque
from pathlib import Path

import cv2
import mediapipe as mp
import numpy as np
from mediapipe.tasks.python import BaseOptions, vision

MODEL = Path(__file__).with_name("face_landmarker.task")
MAX_FACES = 6     # cadrul larg: toți oamenii din platou
MATCH = 0.15      # cât se poate muta o față între două cadre analizate (fracție din cadru)
KEEP = 1.5        # secunde cât își păstrează o față ID-ul după ce n-a mai fost găsită (ratări scurte)
DETECT = 0.25     # pragurile MediaPipe (implicit 0.5): pe lumină slabă/colorată fața scăpa des
STILL, BUSY = 3, 15  # diferența medie între cadre (0..255): zgomot de cameră / mișcare multă

# formele gurii care se schimbă când vorbești, nu când mesteci sau caști (articulația)
MOUTH_SHAPES = ("mouthFunnel", "mouthPucker", "mouthPressLeft", "mouthPressRight", "mouthRollLower",
                "mouthRollUpper", "mouthLowerDownLeft", "mouthLowerDownRight", "mouthUpperUpLeft",
                "mouthUpperUpRight", "mouthStretchLeft", "mouthStretchRight", "mouthClose")

# repere MediaPipe: interiorul buzelor, înălțimea feței, nasul și colțurile ochilor
UPPER_LIP, LOWER_LIP, FOREHEAD, CHIN, NOSE, EYE_R, EYE_L = 13, 14, 10, 152, 1, 33, 263

_landmarker = vision.FaceLandmarker.create_from_options(vision.FaceLandmarkerOptions(
    base_options=BaseOptions(model_asset_path=str(MODEL)),
    running_mode=vision.RunningMode.IMAGE,
    num_faces=MAX_FACES,
    min_face_detection_confidence=DETECT,
    min_face_presence_confidence=DETECT,
    output_face_blendshapes=True,
    output_facial_transformation_matrixes=True,
))
_tracks = {}    # cam -> {id: (x, y, ultima dată văzută)}
_ids = itertools.count(1)
_previous = {}  # cam -> cadrul anterior, mic și gri


def openness(landmarks, shapes):
    """0..1: AU25 din distanța dintre buze (raportată la față), AU26 din blendshape-ul jawOpen."""
    face = abs(landmarks[CHIN].y - landmarks[FOREHEAD].y) or 1.0
    au25 = min(1.0, abs(landmarks[LOWER_LIP].y - landmarks[UPPER_LIP].y) / face / 0.1)
    return 0.5 * au25 + 0.5 * shapes.get("jawOpen", 0.0)


def head_pose(matrix, landmarks):
    """(yaw, pitch) în grade; 0, 0 = privește drept în cameră."""
    if matrix is not None:
        r = np.asarray(matrix)[:3, :3]
        return math.degrees(math.atan2(r[0, 2], r[2, 2])), math.degrees(math.asin(max(-1.0, min(1.0, -r[1, 2]))))
    # fără matrice: nasul față de mijlocul ochilor (aproximativ)
    eyes = abs(landmarks[EYE_L].x - landmarks[EYE_R].x) or 1.0
    return 90 * (landmarks[NOSE].x - (landmarks[EYE_L].x + landmarks[EYE_R].x) / 2) / eyes, 0.0


def face_features(landmarks, shapes, matrix):
    s = lambda name: shapes.get(name, 0.0)
    pair = lambda name: (s(name + "Left") + s(name + "Right")) / 2
    yaw, pitch = head_pose(matrix, landmarks)
    return {
        "x": (landmarks[EYE_L].x + landmarks[EYE_R].x) / 2,
        "y": landmarks[NOSE].y,
        "size": abs(landmarks[CHIN].y - landmarks[FOREHEAD].y),  # fracție din înălțimea cadrului
        "open": openness(landmarks, shapes),
        "jaw": s("jawOpen"),
        "mouth": [s(name) for name in MOUTH_SHAPES],
        "smile": pair("mouthSmile"),
        "cheek": pair("cheekSquint"),     # AU6
        "brows": (s("browInnerUp") + pair("browOuterUp")) / 2,  # AU1+AU2
        "wide": pair("eyeWide"),          # AU5
        "blink": pair("eyeBlink"),
        "yaw": yaw,
        "pitch": pitch,
        # privirea: pozitiv = spre dreapta / în sus, din punctul de vedere al camerei (aproximativ)
        "gaze_x": (s("eyeLookOutLeft") - s("eyeLookInLeft") + s("eyeLookInRight") - s("eyeLookOutRight")) / 2,
        "gaze_y": (s("eyeLookUpLeft") + s("eyeLookUpRight") - s("eyeLookDownLeft") - s("eyeLookDownRight")) / 2,
    }


def track(cam, faces, now=None):
    """Dă fiecărei fețe ID-ul celei mai apropiate fețe văzute în ultimele KEEP secunde, sau unul nou."""
    now = time.monotonic() if now is None else now
    old = {fid: v for fid, v in _tracks.get(cam, {}).items() if now - v[2] <= KEEP}
    pairs = sorted((math.dist((f["x"], f["y"]), v[:2]), i, fid) for i, f in enumerate(faces) for fid, v in old.items())
    free = dict(old)
    for dist, i, fid in pairs:
        if dist <= MATCH and "id" not in faces[i] and fid in free:
            faces[i]["id"] = fid
            del free[fid]
    for f in faces:
        f.setdefault("id", next(_ids))
    # fețele negăsite acum rămân ținute minte până expiră KEEP
    _tracks[cam] = old | {f["id"]: (f["x"], f["y"], now) for f in faces}


def scene(cam, pixels):
    """0..1: cât se mișcă în cadru față de cadrul analizat anterior."""
    small = cv2.cvtColor(cv2.resize(pixels, (80, 45), interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2GRAY)
    previous = _previous.get(cam)
    _previous[cam] = small
    if previous is None:
        return 0.0
    diff = float(cv2.absdiff(small, previous).mean())
    return min(1.0, max(0.0, (diff - STILL) / (BUSY - STILL)))


def features(cam, jpeg):
    pixels = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)
    if pixels is None:
        raise ValueError("cadru JPEG invalid")
    image = mp.Image(image_format=mp.ImageFormat.SRGB, data=cv2.cvtColor(pixels, cv2.COLOR_BGR2RGB))
    result = _landmarker.detect(image)
    matrices = result.facial_transformation_matrixes or [None] * len(result.face_landmarks)
    faces = [face_features(marks, {b.category_name: b.score for b in shapes}, matrix)
             for marks, shapes, matrix in zip(result.face_landmarks, result.face_blendshapes, matrices)]
    track(cam, faces)
    return {"faces": faces, "scene": scene(cam, pixels)}


# --- calea veche: un singur număr pe cameră, până când serverul folosește features + scene ---
_history = {}  # cam -> deque[(timp, deschiderea gurii feței celei mai mari)]


def analyze(cam, jpeg):
    """0..1: mișcarea gurii feței celei mai mari în ultima secundă, plus puțin platou."""
    data = features(cam, jpeg)
    now = time.monotonic()
    history = _history.setdefault(cam, deque(maxlen=64))
    if data["faces"]:
        history.append((now, max(data["faces"], key=lambda f: f["size"])["open"]))
    recent = [v for t, v in history if now - t <= 1.0]
    talk = 0.0 if not history or now - history[-1][0] > 0.5 or len(recent) < 2 else min(1.0, (max(recent) - min(recent)) / 0.25)
    return 0.8 * talk + 0.2 * data["scene"]


if __name__ == "__main__":
    import sys

    black = np.zeros((360, 640, 3), np.uint8)
    jpeg = lambda pixels: cv2.imencode(".jpg", pixels)[1].tobytes()
    assert features(99, jpeg(black)) == {"faces": [], "scene": 0.0}
    moved = black.copy()
    moved[:, :320] = 200
    assert features(99, jpeg(moved))["scene"] > 0       # mișcare în platou
    assert analyze(99, jpeg(black)) > 0                 # calea veche merge (platoul s-a schimbat)
    # ID-uri: fața care se mută puțin își păstrează ID-ul, una nouă primește altul
    a, b = {"x": 0.3, "y": 0.5}, {"x": 0.7, "y": 0.5}
    track(7, [a, b])
    a2, b2, c2 = {"x": 0.32, "y": 0.5}, {"x": 0.69, "y": 0.52}, {"x": 0.5, "y": 0.2}
    track(7, [b2, c2, a2])
    assert (a2["id"], b2["id"]) == (a["id"], b["id"]) and c2["id"] not in (a["id"], b["id"])
    # o ratare scurtă nu schimbă ID-ul; după KEEP secunde, fața e una nouă
    t0 = time.monotonic()
    track(8, [x := {"x": 0.5, "y": 0.5}], t0)
    track(8, [], t0 + 0.5)
    track(8, [y := {"x": 0.51, "y": 0.5}], t0 + 1.0)
    track(8, [], t0 + 1.2)
    track(8, [z := {"x": 0.51, "y": 0.5}], t0 + 1.0 + KEEP + 0.1)
    assert x["id"] == y["id"] != z["id"]
    if len(sys.argv) > 1:
        photo = Path(sys.argv[1]).read_bytes()
        start = time.perf_counter()
        for _ in range(5):
            data = features(98, photo)
        print(f"{1000 * (time.perf_counter() - start) / 5:.0f} ms/cadru, {len(data['faces'])} fețe")
        for f in data["faces"]:
            print({k: (round(v, 2) if isinstance(v, float) else v) for k, v in f.items() if k != "mouth"})
        assert len({f["id"] for f in data["faces"]}) == len(data["faces"])
    print("ok")

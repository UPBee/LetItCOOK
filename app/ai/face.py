"""Trăsăturile fețelor dintr-un cadru. Rulează în procesele de analiză ale serverului.

features(cam, jpeg) -> {"faces": [...], "scene": 0..1}: câte un dict pe față, cu ID stabil între cadre.
Fiecare față are și "box" (x, y, w, h în pixeli) și "crop" (gri 224x224 pentru modelul de vorbit).
Detecția: lumină corectată, fețe găsite de YuNet, repere FaceLandmarker pe tăietura fiecărei fețe.
Legarea în timp și cu sunetul (cine vorbește) e în ai/scene.py, în procesul principal.
analyze(cam, jpeg) -> 0..1 rămâne pentru serverul vechi, până trece pe features + scene.
Test: .venv/bin/python -m ai.face [poza.jpg]
"""
import itertools
import math
import os
import time
from collections import deque, namedtuple
from pathlib import Path

import cv2
import mediapipe as mp
import numpy as np
from mediapipe.tasks.python import BaseOptions, vision

MODEL = Path(__file__).with_name("face_landmarker.task")
YUNET = Path(__file__).with_name("face_detection_yunet_2023mar.onnx")
# același model, cu intrarea declarată dinamic: originalul cere fix 640x640, OpenCV ignoră asta, onnxruntime nu
YUNET_DYN = Path(__file__).with_name("face_detection_yunet_2023mar_dyn.onnx")
DETECTOR = "yunet"  # "mediapipe" = calea veche, detectorul MediaPipe pe tot cadrul
YUNET_SCORE = 0.6   # pragul YuNet; sub el nu e față
MARGIN = 0.4        # marginea tăieturii pentru FaceLandmarker (fracție din fața YuNet)
CROP = 256          # latura tăieturii dată FaceLandmarker
ASD = 224           # latura tăieturii gri pentru modelul de vorbit (TalkNet / Light-ASD)
MAX_FACES = 6     # cadrul larg: toți oamenii din platou
WORK = 1280       # lățimea pe care lucrăm: lumina pe 1080p costa 28 ms, YuNet 20 ms (la 960 se pierd fețe în larg)
MATCH = 0.15      # cât se poate muta o față între două cadre analizate (fracție din cadru)
KEEP = 2.5        # secunde cât își păstrează o față ID-ul după ce n-a mai fost găsită (ratări scurte; era 1,5:
                  # în sală, fețele mici primeau ~9 ID-uri pe minut și Light-ASD o lua mereu de la zero)
BOX_TO_FACE = 0.79  # măsurat: înălțimea casetei YuNet -> „size” din repere (frunte-bărbie), pentru fețele fără repere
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
# al doilea FaceLandmarker: o singură față pe tăietura de la YuNet
_crop_landmarker = vision.FaceLandmarker.create_from_options(vision.FaceLandmarkerOptions(
    base_options=BaseOptions(model_asset_path=str(MODEL)),
    running_mode=vision.RunningMode.IMAGE,
    num_faces=1,
    min_face_detection_confidence=DETECT,
    min_face_presence_confidence=DETECT,
    output_face_blendshapes=True,
    output_facial_transformation_matrixes=True,
))
# YuNet lipsește sau OpenCV e prea vechi: cădem pe calea veche
_yunet = (cv2.FaceDetectorYN.create(str(YUNET), "", (320, 320), YUNET_SCORE, 0.3, 5000)
          if hasattr(cv2, "FaceDetectorYN") and YUNET.exists() else None)
Point = namedtuple("Point", "x y")
_tracks = {}    # cam -> {id: (x, y, ultima dată văzută)}
_ids = itertools.count(1)
_previous = {}  # cam -> cadrul anterior, mic și gri
_last = {}      # cam -> {id: ultimele trăsături cu repere}, pentru fețele la care reperele ratează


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


def light(pixels):
    """Corectează lumina înainte de detecție: balans de alb gray-world (scoate dominanta albastră) + CLAHE pe L."""
    means = pixels.reshape(-1, 3).mean(0)
    balanced = np.clip(pixels * (means.mean() / np.maximum(means, 1e-3)), 0, 255).astype(np.uint8)
    l, a, b = cv2.split(cv2.cvtColor(balanced, cv2.COLOR_BGR2LAB))
    l = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8)).apply(l)
    return cv2.cvtColor(cv2.merge((l, a, b)), cv2.COLOR_LAB2BGR)


def asd_crop(gray, box):
    """Tăietura gri 224x224 în convenția TalkNet / Light-ASD, din cadrul gri original și caseta (x, y, w, h)."""
    x, y, w, h = box
    bs, cs = max(w, h) / 2, 0.4
    bsi = int(bs * (1 + 2 * cs))
    padded = cv2.copyMakeBorder(gray, bsi, bsi, bsi, bsi, cv2.BORDER_CONSTANT, value=110)
    mx, my = x + w / 2 + bsi, y + h / 2 + bsi
    face = padded[max(0, int(my - bs)):int(my + bs * (1 + 2 * cs)), max(0, int(mx - bs * (1 + cs))):int(mx + bs * (1 + cs))]
    return cv2.resize(face, (ASD, ASD))


def _gpu_session():
    """YuNet pe placa video (CUDA) prin onnxruntime-gpu; None = rămânem pe OpenCV (procesor).
    OpenCV din pip nu știe CUDA, onnxruntime-gpu da. FACE_DEVICE=cpu îl oprește."""
    if os.environ.get("FACE_DEVICE", "auto") == "cpu" or not YUNET_DYN.exists():
        return None
    try:
        import onnxruntime as ort
    except ImportError:
        return None
    if hasattr(ort, "preload_dlls"):  # Windows: CUDA/cuDNN din pachetele nvidia-* (onnxruntime-gpu[cuda,cudnn])
        try:
            ort.preload_dlls()
        except Exception:
            pass
    if "CUDAExecutionProvider" not in ort.get_available_providers():
        print("[face] onnxruntime fără CUDA: YuNet rămâne pe procesor")
        return None
    try:
        session = ort.InferenceSession(str(YUNET_DYN), providers=["CUDAExecutionProvider", "CPUExecutionProvider"])
    except Exception as e:
        print("[face] YuNet pe CUDA nu pornește, rămâne pe procesor:", e)
        return None
    if "CUDAExecutionProvider" not in session.get_providers():
        return None
    print("[face] YuNet pe CUDA")
    return session


_yunet_gpu = None
_gpu_tried = False


def _gpu():
    """Sesiunea CUDA se face la primul cadru, nu la import: procesul principal importă modulul doar pentru
    features (ProcessPoolExecutor), iar preload_dlls de acolo încărca cuDNN-ul lui onnxruntime (CUDA 13)
    peste cel al lui torch (cu128) și Light-ASD nu mai pornea pe placă (WinError 127, cudnn_cnn64_9.dll)."""
    global _yunet_gpu, _gpu_tried
    if not _gpu_tried:
        _gpu_tried = True
        _yunet_gpu = _gpu_session()
    return _yunet_gpu


def yunet_decode(outputs, w, h, score_min=YUNET_SCORE, nms=0.3):
    """Ieșirile brute YuNet 2023mar (cls/obj/bbox pe pașii 8, 16, 32) -> casete (x, y, w, h, scor).
    Aceeași decodare ca în OpenCV (modules/objdetect/src/face_detect.cpp), ca CUDA și procesorul să dea la fel."""
    pad_w = (w - 1) // 32 * 32 + 32
    boxes, scores = [], []
    for stride in (8, 16, 32):
        cols, rows = pad_w // stride, len(outputs[f"cls_{stride}"].reshape(-1)) // (pad_w // stride)
        cls = np.clip(outputs[f"cls_{stride}"].reshape(-1), 0, 1)
        obj = np.clip(outputs[f"obj_{stride}"].reshape(-1), 0, 1)
        score = np.sqrt(cls * obj)
        keep = np.nonzero(score >= score_min)[0]
        if not len(keep):
            continue
        bbox = outputs[f"bbox_{stride}"].reshape(-1, 4)[keep]
        r, c = keep // cols, keep % cols
        cx, cy = (c + bbox[:, 0]) * stride, (r + bbox[:, 1]) * stride
        bw, bh = np.exp(bbox[:, 2]) * stride, np.exp(bbox[:, 3]) * stride
        boxes += np.stack([cx - bw / 2, cy - bh / 2, bw, bh], 1).tolist()
        scores += score[keep].tolist()
    picked = cv2.dnn.NMSBoxes(boxes, scores, score_min, nms) if boxes else []
    return [(*boxes[i], scores[i]) for i in np.array(picked).reshape(-1)]


def _yunet_raw_gpu(pixels):
    h, w = pixels.shape[:2]
    pad = np.zeros(((h - 1) // 32 * 32 + 32, (w - 1) // 32 * 32 + 32, 3), np.uint8)
    pad[:h, :w] = pixels
    blob = pad.transpose(2, 0, 1)[None].astype(np.float32)  # BGR 0-255, ca blobFromImage
    names = [o.name for o in _yunet_gpu.get_outputs()]
    return dict(zip(names, _yunet_gpu.run(names, {_yunet_gpu.get_inputs()[0].name: blob})))


def yunet_boxes(pixels):
    """Cele mai mari MAX_FACES fețe găsite de YuNet, ca (x, y, w, h) în pixeli."""
    h, w = pixels.shape[:2]
    if _gpu() is not None:
        found = [row[:4] for row in yunet_decode(_yunet_raw_gpu(pixels), w, h)]
    else:
        _yunet.setInputSize((w, h))
        found = _yunet.detect(pixels)[1]
        found = [row[:4] for row in found] if found is not None else []
    boxes = [tuple(int(v) for v in row) for row in found]
    return sorted((b for b in boxes if b[2] > 0 and b[3] > 0), key=lambda b: -b[2] * b[3])[:MAX_FACES]


def landmark_crop(corrected, box):
    """FaceLandmarker pe tăietura pătrată din jurul casetei; reperele revin în coordonate normalizate pe tot cadrul."""
    h, w = corrected.shape[:2]
    x, y, bw, bh = box
    side = min(int(max(bw, bh) * (1 + 2 * MARGIN)), w, h)
    x0 = min(max(int(x + bw / 2 - side / 2), 0), w - side)
    y0 = min(max(int(y + bh / 2 - side / 2), 0), h - side)
    crop = cv2.resize(corrected[y0:y0 + side, x0:x0 + side], (CROP, CROP))
    result = _crop_landmarker.detect(mp.Image(image_format=mp.ImageFormat.SRGB, data=cv2.cvtColor(crop, cv2.COLOR_BGR2RGB)))
    if not result.face_landmarks:
        return None
    marks = [Point((x0 + m.x * side) / w, (y0 + m.y * side) / h) for m in result.face_landmarks[0]]
    matrix = result.facial_transformation_matrixes[0] if result.facial_transformation_matrixes else None
    return marks, {b.category_name: b.score for b in result.face_blendshapes[0]}, matrix


def features(cam, jpeg, stamp=None):
    """stamp = momentul cadrului (ceasul serverului). Urmărirea fețelor merge după el, nu după ceasul de acum:
    altfel, când analiza rămâne în urmă (procesor plin), fiecare față primea alt ID și Light-ASD o lua de la zero."""
    pixels = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)
    if pixels is None:
        raise ValueError("cadru JPEG invalid")
    if pixels.shape[1] > WORK:  # coordonatele ies normalizate, deci restul nu se schimbă
        pixels = cv2.resize(pixels, (WORK, round(pixels.shape[0] * WORK / pixels.shape[1])), interpolation=cv2.INTER_AREA)
    h, w = pixels.shape[:2]
    gray = cv2.cvtColor(pixels, cv2.COLOR_BGR2GRAY)
    corrected = light(pixels)
    faces = []
    if DETECTOR == "yunet" and _yunet is not None:
        for box in yunet_boxes(corrected):
            found = landmark_crop(corrected, box)
            if found:
                faces.append(face_features(*found) | {"box": box, "crop": asd_crop(gray, box)})
            else:  # YuNet a văzut fața, reperele nu: o păstrăm (ID + tăietura pentru Light-ASD), vezi _fill
                x, y, bw, bh = box
                faces.append({"x": (x + bw / 2) / w, "y": (y + bh / 2) / h, "size": bh / h * BOX_TO_FACE,
                              "box": box, "crop": asd_crop(gray, box), "_box_only": True})
    else:
        image = mp.Image(image_format=mp.ImageFormat.SRGB, data=cv2.cvtColor(pixels, cv2.COLOR_BGR2RGB))
        result = _landmarker.detect(image)
        matrices = result.facial_transformation_matrixes or [None] * len(result.face_landmarks)
        for marks, shapes, matrix in zip(result.face_landmarks, result.face_blendshapes, matrices):
            xs, ys = [m.x * w for m in marks], [m.y * h for m in marks]
            box = (int(min(xs)), int(min(ys)), int(max(xs) - min(xs)), int(max(ys) - min(ys)))
            faces.append(face_features(marks, {b.category_name: b.score for b in shapes}, matrix)
                         | {"box": box, "crop": asd_crop(gray, box)})
    track(cam, faces, stamp)
    faces = _fill(cam, faces)
    return {"faces": faces, "scene": scene(cam, pixels)}


def _fill(cam, faces):
    """Fețele fără repere (FaceLandmarker a ratat pe tăietură, ~1/3 din fețele mici) iau trăsăturile ultimei
    analize reușite a aceluiași om (același ID), ca istoricul și Light-ASD să nu se rupă. Fără nicio analiză
    reușită încă, fața nu are ce trăsături să dea și o lăsăm deoparte."""
    last = _last.setdefault(cam, {})
    out = []
    for f in faces:
        if f.pop("_box_only", False):
            prev = last.get(f["id"])
            if prev is None:
                continue
            f = prev | {k: f[k] for k in ("id", "x", "y", "box", "crop")} | {"stale": True}
        else:
            last[f["id"]] = {k: v for k, v in f.items() if k not in ("crop", "box")}
        out.append(f)
    alive = _tracks.get(cam, {})
    for fid in [fid for fid in last if fid not in alive]:
        del last[fid]
    return out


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
    # reperele ratează la o analiză din trei (fețe mici): fața rămâne, cu același ID și trăsăturile de dinainte
    full = lambda t: {"x": 0.3, "y": 0.5, "size": 0.15, "open": 0.2 + t, "smile": 0.1, "box": (0, 0, 1, 1), "crop": 1}
    boxed = lambda: {"x": 0.31, "y": 0.5, "size": 0.15, "box": (0, 0, 1, 1), "crop": 2, "_box_only": True}
    seen = []
    for k in range(30):
        t = t0 + 10 + k * 0.1
        fs = [boxed() if k % 3 == 2 else full(k / 100)]
        track(9, fs, t)
        seen += _fill(9, fs)
    assert len(seen) == 30 and len({f["id"] for f in seen}) == 1, seen
    stale = [f for f in seen if f.get("stale")]
    assert len(stale) == 10 and all(f["crop"] == 2 and "open" in f for f in stale), stale
    # fără nicio analiză reușită încă, fața fără repere nu are trăsături: rămâne deoparte
    fs = [boxed()]
    track(10, fs, t0)
    assert _fill(10, fs) == []
    if len(sys.argv) > 1:
        photo = Path(sys.argv[1]).read_bytes()
        start = time.perf_counter()
        for _ in range(5):
            data = features(98, photo)
        print(f"{1000 * (time.perf_counter() - start) / 5:.0f} ms/cadru, {len(data['faces'])} fețe")
        for f in data["faces"]:
            print({k: (round(v, 2) if isinstance(v, float) else v) for k, v in f.items() if k not in ("mouth", "crop")})
        assert len({f["id"] for f in data["faces"]}) == len(data["faces"])
    print("ok")

"""Cât de interesant e cadrul unei camere, 0..1: întâi fețele, apoi ce se întâmplă în platou.

- vorbire: mișcarea gurii feței celei mai mari (FACS: AU25 buze deschise, AU26 maxilar coborât)
- atenție: o față mare, cu privirea spre cameră
- reacție: zâmbet / râs (AU12) sau surpriză (AU1+AU2, AU5)
- platou: mișcare în cadru (oameni care se mișcă, gesturi)
Test: .venv/bin/python -m ai.face [poza.jpg]
"""
import time
from collections import deque
from pathlib import Path

import cv2
import mediapipe as mp
import numpy as np
from mediapipe.tasks.python import BaseOptions, vision

MODEL = Path(__file__).with_name("face_landmarker.task")
WINDOW = 1.0      # secunde de istoric pentru mișcarea gurii
LOST = 0.5        # după atât fără față, vorbirea e 0
FULL_MOTION = 0.25  # amplitudinea deschiderii gurii (0..1) care dă vorbire 1
CLOSE_UP = 0.35   # fața ocupă atât din înălțimea cadrului: prim-plan complet
STILL, BUSY = 3, 15  # diferența medie între cadre (0..255): zgomot de cameră / mișcare multă

WEIGHTS = {"talk": 0.55, "attention": 0.15, "reaction": 0.1, "scene": 0.2}  # o față nemișcată (max 0.25) rămâne sub MIN_SCORE

# repere MediaPipe: interiorul buzelor, înălțimea feței, nasul și colțurile ochilor
UPPER_LIP, LOWER_LIP, FOREHEAD, CHIN, NOSE, EYE_R, EYE_L = 13, 14, 10, 152, 1, 33, 263

_landmarker = vision.FaceLandmarker.create_from_options(vision.FaceLandmarkerOptions(
    base_options=BaseOptions(model_asset_path=str(MODEL)),
    running_mode=vision.RunningMode.IMAGE,
    num_faces=4,
    output_face_blendshapes=True,
))
_history = {}  # cam -> deque[(timp, deschiderea gurii)]
_previous = {}  # cam -> cadrul anterior, mic și gri
_slow = {}     # cam -> {componentă: valoare netezită}
last = {}      # cam -> componentele ultimului cadru, pentru depanare


def openness(landmarks, shapes):
    """0..1: AU25 din distanța dintre buze (raportată la față), AU26 din blendshape-ul jawOpen."""
    face = abs(landmarks[CHIN].y - landmarks[FOREHEAD].y) or 1.0
    au25 = min(1.0, abs(landmarks[LOWER_LIP].y - landmarks[UPPER_LIP].y) / face / 0.1)
    return 0.5 * au25 + 0.5 * shapes.get("jawOpen", 0.0)


def attention(landmarks):
    """0..1: fața e mare și privește spre cameră (nasul la mijloc între ochi)."""
    eyes = abs(landmarks[EYE_L].x - landmarks[EYE_R].x) or 1.0
    turned = abs(landmarks[NOSE].x - (landmarks[EYE_L].x + landmarks[EYE_R].x) / 2) / eyes
    frontal = max(0.0, 1 - 2.5 * turned)
    size = min(1.0, abs(landmarks[CHIN].y - landmarks[FOREHEAD].y) / CLOSE_UP)
    return frontal * (0.4 + 0.6 * size)


def reaction(shapes):
    """0..1: zâmbet / râs sau surpriză."""
    smile = (shapes.get("mouthSmileLeft", 0.0) + shapes.get("mouthSmileRight", 0.0)) / 2
    surprise = (shapes.get("browInnerUp", 0.0) + (shapes.get("eyeWideLeft", 0.0) + shapes.get("eyeWideRight", 0.0)) / 2) / 2
    return min(1.0, max(smile, surprise))


def motion(history, now):
    """Amplitudinea deschiderii gurii în ultima fereastră, 0..1."""
    recent = [v for t, v in history if now - t <= WINDOW]
    if not history or now - history[-1][0] > LOST or len(recent) < 2:
        return 0.0
    return min(1.0, (max(recent) - min(recent)) / FULL_MOTION)


def scene(cam, pixels):
    """0..1: cât se mișcă în cadru față de cadrul anterior."""
    small = cv2.cvtColor(cv2.resize(pixels, (80, 45), interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2GRAY)
    previous = _previous.get(cam)
    _previous[cam] = small
    if previous is None:
        return 0.0
    diff = float(cv2.absdiff(small, previous).mean())
    return min(1.0, max(0.0, (diff - STILL) / (BUSY - STILL)))


def interest(parts):
    return sum(WEIGHTS[k] * v for k, v in parts.items())


def analyze(cam, jpeg):
    pixels = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)
    if pixels is None:
        raise ValueError("cadru JPEG invalid")
    image = mp.Image(image_format=mp.ImageFormat.SRGB, data=cv2.cvtColor(pixels, cv2.COLOR_BGR2RGB))
    result = _landmarker.detect(image)
    now = time.monotonic()
    history = _history.setdefault(cam, deque(maxlen=64))
    faces = [(marks, {b.category_name: b.score for b in shapes})
             for marks, shapes in zip(result.face_landmarks, result.face_blendshapes)]
    if faces:
        # vorbirea se urmărește pe fața cea mai mare: ordinea fețelor se poate schimba între cadre
        marks, shapes = max(faces, key=lambda f: abs(f[0][CHIN].y - f[0][FOREHEAD].y))
        history.append((now, openness(marks, shapes)))
    raw = {
        "attention": max((attention(m) for m, _ in faces), default=0.0),
        "reaction": max((reaction(s) for _, s in faces), default=0.0),
        "scene": scene(cam, pixels),
    }
    # netezite, ca o clipă de zâmbet sau o tremurătură să nu mute camera
    slow = _slow.setdefault(cam, dict.fromkeys(raw, 0.0))
    for k, v in raw.items():
        slow[k] += (v - slow[k]) * 0.3
    last[cam] = {"talk": motion(history, now), **slow}
    return interest(last[cam])


if __name__ == "__main__":
    import sys

    # mișcarea gurii, pe valori simulate
    talking = deque((t * 0.1, 0.1 + 0.3 * (t % 2)) for t in range(10))
    assert motion(talking, 0.9) == 1.0
    still = deque((t * 0.1, 0.4) for t in range(10))
    assert motion(still, 0.9) == 0.0                    # gură deschisă, nemișcată
    assert motion(talking, 0.9 + LOST + 0.1) == 0.0     # fața a dispărut
    assert motion(deque(), 0.0) == 0.0
    # ponderile: cineva care vorbește bate un cadru gol cu mișcare
    assert interest({"talk": 1, "attention": 0.5, "reaction": 0, "scene": 0}) > \
        interest({"talk": 0, "attention": 0, "reaction": 0, "scene": 1})
    assert abs(sum(WEIGHTS.values()) - 1) < 1e-9
    # cadru gol: nimic; același cadru din nou: fără mișcare; cadru schimbat: mișcare în platou
    black = np.zeros((360, 640, 3), np.uint8)
    jpeg = lambda pixels: cv2.imencode(".jpg", pixels)[1].tobytes()
    assert analyze(99, jpeg(black)) == 0.0
    assert analyze(99, jpeg(black)) == 0.0
    moved = black.copy()
    moved[:, :320] = 200
    assert analyze(99, jpeg(moved)) > 0 and last[99]["scene"] > 0
    if len(sys.argv) > 1:
        photo = Path(sys.argv[1]).read_bytes()
        start = time.perf_counter()
        for _ in range(5):
            value = analyze(98, photo)
        print(f"{1000 * (time.perf_counter() - start) / 5:.0f} ms/cadru | interes {value:.2f} |",
              " ".join(f"{k} {v:.2f}" for k, v in last[98].items()))
    print("ok")

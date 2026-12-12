"""Cât de mult vorbește fața din cadru (FACS: AU25 buze deschise, AU26 maxilar coborât).

Contează mișcarea gurii în ultima secundă, nu cât de deschisă e: o gură căscată nemișcată dă 0.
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
WINDOW = 1.0      # secunde de istoric pentru mișcare
LOST = 0.5        # după atât fără față, scorul e 0
FULL_MOTION = 0.25  # amplitudinea deschiderii (0..1) care dă scor 1

# repere MediaPipe: interiorul buzelor și înălțimea feței
UPPER_LIP, LOWER_LIP, FOREHEAD, CHIN = 13, 14, 10, 152

_landmarker = vision.FaceLandmarker.create_from_options(vision.FaceLandmarkerOptions(
    base_options=BaseOptions(model_asset_path=str(MODEL)),
    running_mode=vision.RunningMode.IMAGE,
    num_faces=1,
    output_face_blendshapes=True,
))
_history = {}  # cam -> deque[(timp, deschidere)]


def openness(landmarks, blendshapes):
    """0..1: AU25 din distanța dintre buze (raportată la față), AU26 din blendshape-ul jawOpen."""
    face = abs(landmarks[CHIN].y - landmarks[FOREHEAD].y) or 1.0
    au25 = min(1.0, abs(landmarks[LOWER_LIP].y - landmarks[UPPER_LIP].y) / face / 0.1)
    au26 = next((b.score for b in blendshapes if b.category_name == "jawOpen"), 0.0)
    return 0.5 * au25 + 0.5 * au26


def motion(history, now):
    """Amplitudinea deschiderii gurii în ultima fereastră, 0..1."""
    recent = [v for t, v in history if now - t <= WINDOW]
    if not history or now - history[-1][0] > LOST or len(recent) < 2:
        return 0.0
    return min(1.0, (max(recent) - min(recent)) / FULL_MOTION)


def analyze(cam, jpeg):
    pixels = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)
    if pixels is None:
        raise ValueError("cadru JPEG invalid")
    image = mp.Image(image_format=mp.ImageFormat.SRGB, data=cv2.cvtColor(pixels, cv2.COLOR_BGR2RGB))
    result = _landmarker.detect(image)
    now = time.monotonic()
    history = _history.setdefault(cam, deque(maxlen=64))
    if result.face_landmarks:
        history.append((now, openness(result.face_landmarks[0], result.face_blendshapes[0])))
    return motion(history, now)


if __name__ == "__main__":
    import sys

    # mișcarea, pe valori simulate
    talking = deque((t * 0.1, 0.1 + 0.3 * (t % 2)) for t in range(10))
    assert motion(talking, 0.9) == 1.0
    still = deque((t * 0.1, 0.4) for t in range(10))
    assert motion(still, 0.9) == 0.0                    # gură deschisă, nemișcată
    assert motion(talking, 0.9 + LOST + 0.1) == 0.0     # fața a dispărut
    assert motion(deque(), 0.0) == 0.0
    # cadru fără față
    _, blank = cv2.imencode(".jpg", np.zeros((360, 640, 3), np.uint8))
    assert analyze(99, blank.tobytes()) == 0.0
    if len(sys.argv) > 1:
        jpeg = Path(sys.argv[1]).read_bytes()
        start = time.perf_counter()
        analyze(98, jpeg)
        result = _landmarker.detect(mp.Image.create_from_file(sys.argv[1]))
        print("față găsită:", bool(result.face_landmarks),
              f"| {1000 * (time.perf_counter() - start) / 2:.0f} ms/cadru")
        if result.face_landmarks:
            print(f"deschidere: {openness(result.face_landmarks[0], result.face_blendshapes[0]):.2f}")
    print("ok")

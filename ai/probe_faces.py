"""Compară detecția veche (MediaPipe pe tot cadrul) cu cea nouă (YuNet + tăieturi).

Rulare: .venv/bin/python -m ai.probe_faces [--degrade] [--max N] poze/clipuri/foldere...
--degrade: dominantă albastră, întuneric x0.4, față mică într-un cadru larg.
"""
import argparse
import time
from pathlib import Path

import cv2
import numpy as np

from ai import face

IMG = {".jpg", ".jpeg", ".png", ".bmp"}
VID = {".mp4", ".avi", ".mov", ".mkv", ".webm"}


def degrade(pixels):
    p = pixels.astype(np.float32) * np.array([1.6, 0.6, 0.5], np.float32) * 0.4  # B sus, G/R jos, întunecat
    p = np.clip(p, 0, 255).astype(np.uint8)
    h, w = p.shape[:2]
    small = cv2.resize(p, (w // 4, h // 4), interpolation=cv2.INTER_AREA)
    wide = np.full_like(p, 20)  # cadru larg: fața devine mică
    wide[(h - h // 4) // 2:(h - h // 4) // 2 + h // 4, (w - w // 4) // 2:(w - w // 4) // 2 + w // 4] = small
    return wide


def frames(path, step, limit):
    if path.suffix.lower() in IMG:
        yield cv2.imread(str(path))
        return
    cap = cv2.VideoCapture(str(path))
    i = n = 0
    while n < limit:
        ok, frame = cap.read()
        if not ok:
            break
        if i % step == 0:
            n += 1
            yield frame
        i += 1


def run(path, detector, bad, step, limit):
    face.DETECTOR = detector
    hits = count = n = 0
    spent = 0.0
    for frame in frames(path, step, limit):
        jpeg = cv2.imencode(".jpg", degrade(frame) if bad else frame)[1].tobytes()
        start = time.perf_counter()
        faces = face.features(1, jpeg)["faces"]
        spent += time.perf_counter() - start
        n += 1
        hits += bool(faces)
        count += len(faces)
    return 100 * hits / max(n, 1), count / max(n, 1), 1000 * spent / max(n, 1), n


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("paths", nargs="+")
    ap.add_argument("--degrade", action="store_true")
    ap.add_argument("--step", type=int, default=5, help="un cadru din N la clipuri")
    ap.add_argument("--max", type=int, default=100, help="cadre maxime pe clip")
    a = ap.parse_args()
    files = [f for p in map(Path, a.paths) for f in (sorted(p.iterdir()) if p.is_dir() else [p])
             if f.suffix.lower() in IMG | VID]
    print(f"{'input':24} {'detector':10} {'frames':>6} {'%face':>6} {'faces':>6} {'ms/fr':>7}")
    for f in files:
        for det in ("mediapipe", "yunet"):
            pct, avg, ms, n = run(f, det, a.degrade, a.step, a.max)
            print(f"{f.name[:24]:24} {det:10} {n:6d} {pct:6.0f} {avg:6.2f} {ms:7.1f}")

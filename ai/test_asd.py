"""Self-test ai/asd.py pe un clip real.
Rulare (din radacina repo-ului):
  .venv-asd/bin/python -m ai.test_asd CLIP.avi [YUNET.onnx]
Compara: audio real vs audio dintr-un alt segment vs liniste, plus ms/apel score().
"""
import subprocess
import sys
import time

import cv2
import numpy as np

from . import asd

cap_path = sys.argv[1]
onnx = sys.argv[2] if len(sys.argv) > 2 else "ai/face_detection_yunet_2023mar.onnx"
ANALYSIS_FPS = 12  # simulam analiza mai lenta decat 25 fps, cu jitter
MAX_S = float(sys.argv[3]) if len(sys.argv) > 3 else 40


def audio48(path):
    import imageio_ffmpeg
    raw = subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(), "-v", "quiet", "-i", path, "-f", "s16le", "-ac", "1", "-ar", "48000", "-"],
                         capture_output=True, check=True).stdout
    return np.frombuffer(raw, np.int16)


def crop224(img, box):  # conventia TalkNet
    x, y, w, h = box
    bs = max(w, h) / 2
    cs = 0.4
    g = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    pad = int(bs * (1 + 2 * cs)) + 2
    g = np.pad(g, ((pad, pad), (pad, pad)), "constant", constant_values=110)
    my, mx = y + h / 2 + pad, x + w / 2 + pad
    f = g[int(my - bs):int(my + bs * (1 + 2 * cs)), int(mx - bs * (1 + cs)):int(mx + bs * (1 + cs))]
    return cv2.resize(f, (224, 224))


def load_faces():
    cap = cv2.VideoCapture(cap_path)
    fps = cap.get(cv2.CAP_PROP_FPS)
    det = cv2.FaceDetectorYN.create(onnx, "", (320, 320), 0.7)
    rng = np.random.default_rng(0)
    out, tracks, i, nxt = [], [], 0, 0.0  # out: (t, fid, crop)
    while True:
        ok, img = cap.read()
        if not ok or i / fps > MAX_S:
            break
        t = i / fps
        i += 1
        if t < nxt:
            continue
        nxt = t + (1 / ANALYSIS_FPS) * rng.uniform(0.6, 1.4)
        det.setInputSize((img.shape[1], img.shape[0]))
        _, faces = det.detect(img)
        for f in (faces if faces is not None else []):
            box = f[:4]
            c = np.array([box[0] + box[2] / 2, box[1] + box[3] / 2])
            best = min(tracks, key=lambda tr: np.linalg.norm(tr["c"] - c), default=None)
            if best is None or np.linalg.norm(best["c"] - c) > box[2]:
                best = {"id": nxt_id(tracks), "c": c}
                tracks.append(best)
            best["c"] = c
            out.append((t, best["id"], crop224(img, box)))
    return out, fps


def nxt_id(tracks):
    return len(tracks)


def run(faces, audio, label):
    asd.reset()
    res, ms = {}, []
    ci, ai, tend = 0, 0, faces[-1][0]
    step = 960  # 20 ms @48k
    t = 0.0
    nextscore = 1.5
    while t < tend:
        t += 0.02
        while ci < len(faces) and faces[ci][0] <= t:
            asd.add_face("c", faces[ci][1], faces[ci][0], faces[ci][2])
            ci += 1
        while (ai + step) / 48000 <= t:
            asd.add_audio("c", ai / 48000, audio[ai:ai + step], 48000)
            ai += step
        if t >= nextscore:
            nextscore += 0.25
            for fid in {f for _, f, _ in faces}:
                t0 = time.perf_counter()
                s = asd.score("c", fid, t)
                if s is not None:
                    ms.append((time.perf_counter() - t0) * 1000)
                    res.setdefault(fid, []).append((t, s))
    print(f"== {label}")
    for fid, v in sorted(res.items()):
        a = np.array([s for _, s in v])
        print(f"  fid {fid}: n={len(a)} mean={a.mean():.2f} frac>0.5={np.mean(a > 0.5):.2f}")
    return res, ms


if __name__ == "__main__":
    print("available:", asd.available())
    faces, fps = load_faces()
    print("video fps", fps, "crops", len(faces), "faces", sorted({f for _, f, _ in faces}))
    aud = audio48(cap_path)
    dur = len(aud) / 48000
    r1, ms = run(faces, aud, "audio real")
    shift = int(dur / 2 * 48000)
    r2, _ = run(faces, np.roll(aud, shift), f"audio nepotrivit (rotit {dur / 2:.1f}s)")
    r3, _ = run(faces, np.zeros_like(aud), "liniste")
    print(f"score() ms: mean {np.mean(ms):.1f}  p50 {np.median(ms):.1f}  max {np.max(ms):.1f}  (apeluri calculate, n={len(ms)})")
    print("timeline fid0 (t: real/nepotrivit):")
    for (t, s), (_, s2) in list(zip(r1.get(0, []), r2.get(0, [])))[::4]:
        print(f"  {t:5.1f}s {s:.2f} / {s2:.2f}")

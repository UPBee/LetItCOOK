"""Verificare offline pe filmări reale, fără telefoane.

  python -m ai.replay <folder_înregistrare | video> [--fps 10] [--seconds N]

Folder = ce scrie recorder.py: cam*.mp4 + audio_cam*.wav (48 kHz mono), toate pornesc în același moment.
Video simplu = o singură cameră; audioul se extrage cu ffmpeg (sau imageio_ffmpeg), altfel se sare.
Timp sintetic: t = nr_cadru / fps pentru video, t0 = 0 pentru audio.
"""
import argparse
import shutil
import subprocess
import sys
import tempfile
import wave
from collections import defaultdict
from pathlib import Path

import cv2
import numpy as np

from . import face, scene

STEP = 0.5


def _ffmpeg():
    if shutil.which("ffmpeg"):
        return "ffmpeg"
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except ImportError:
        return None


def read_wav(path):
    with wave.open(str(path), "rb") as w:
        return np.frombuffer(w.readframes(w.getnframes()), np.int16), w.getframerate()


def extract_audio(video):
    exe = _ffmpeg()
    if not exe:
        return None
    out = Path(tempfile.mkdtemp()) / "a.wav"
    r = subprocess.run([exe, "-loglevel", "error", "-y", "-i", str(video), "-vn", "-ac", "1", "-ar", "16000", str(out)])
    return out if r.returncode == 0 and out.exists() else None  # fără pistă audio -> None


def sources(path):
    """{cam: (video, wav sau None)}"""
    p = Path(path)
    if p.is_dir():
        out = {}
        for v in sorted(p.glob("cam*.mp4")):
            cam = int(v.stem[3:])
            w = p / f"audio_cam{cam}.wav"
            out[cam] = (v, w if w.exists() else None)
        return out
    return {1: (p, extract_audio(p))}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("path")
    ap.add_argument("--fps", type=float, default=10)
    ap.add_argument("--seconds", type=float, default=None)
    a = ap.parse_args()
    src = sources(a.path)
    if not src:
        sys.exit("nu am găsit cam*.mp4")

    use_asd = False
    try:
        from . import asd
        use_asd = asd.available()
    except Exception as e:
        print("asd indisponibil:", e)
    print("ASD:", "pornit" if use_asd else "oprit (A=None)")

    caps, audio, native = {}, {}, {}
    for cam, (v, w) in src.items():
        caps[cam] = cv2.VideoCapture(str(v))
        native[cam] = caps[cam].get(cv2.CAP_PROP_FPS) or 30
        if w and use_asd:
            audio[cam] = read_wav(w)
    scene.reset()
    seen = defaultdict(int)     # cam -> cadre analizate
    with_face = defaultdict(int)
    speak = defaultdict(int)    # "cam:id" -> pași cu vorbire
    steps = 0
    idx = {cam: 0 for cam in caps}
    done = set()
    t_end = a.seconds if a.seconds is not None else float("inf")
    k = 0
    while len(done) < len(caps):
        lo, hi = k * STEP, (k + 1) * STEP
        if lo >= t_end:
            break
        k += 1
        line = {}
        for cam, cap in caps.items():
            if cam in done:
                continue
            if cam in audio:
                x, rate = audio[cam]
                asd.add_audio(cam, lo, x[int(lo * rate):int(hi * rate)], rate)
            while idx[cam] / a.fps < hi:
                t = idx[cam] / a.fps
                want = int(round(t * native[cam]))  # cadrul nativ cel mai apropiat de t
                cap.set(cv2.CAP_PROP_POS_FRAMES, want)
                ok, frame = cap.read()
                if not ok:
                    done.add(cam)
                    break
                ok, buf = cv2.imencode(".jpg", frame)
                data = face.features(cam, buf.tobytes())
                scene.add(cam, t, data)
                seen[cam] += 1
                with_face[cam] += bool(data["faces"])
                line[cam] = len(data["faces"])
                idx[cam] += 1
        snap = scene.snapshot()
        steps += 1
        parts = []
        for cam in caps:
            fs = [e for e in snap.values() if e["cam"] == cam]
            for e in fs:
                speak[f"{cam}:{e['id']}"] += bool(e["speaking"])
            faces = " ".join(f"#{e['id']} p={e['p']} A={e['A']} {'VORBESTE' if e['speaking'] else '-'}" for e in fs)
            parts.append(f"cam{cam} fețe={line.get(cam, 0)} [{faces}] scor={scene.score(cam)}")
        print(f"t={hi:5.1f}s  " + " | ".join(parts))

    print("\n--- sumar ---")
    for cam in caps:
        n = seen[cam] or 1
        print(f"cam{cam}: {seen[cam]} cadre, {100 * with_face[cam] / n:.0f}% cu cel puțin o față")
    for key, n in sorted(speak.items()):
        print(f"față {key}: vorbește {100 * n / max(steps, 1):.0f}% din timp")


if __name__ == "__main__":
    main()

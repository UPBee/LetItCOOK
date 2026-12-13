"""Verificare offline a efectelor, fără telefoane: video (+ audio) -> același motor ca în server -> out.mp4.

python -m fx.replay <video sau folder> [-o out.mp4] [--seconds N] [--cam 1] [--model base]
Ceas inventat: t = T0 + timpul cadrului. Fețe ~10 fps, mâini/NSFW ~5 fps, cuvintele ajung în motor cu 4 s întârziere
(ca Whisper live), apoi fiecare cadru se desenează cu render.draw; bip de 1 kHz peste înjurături dacă PyAV e prezent.
Un singur proces, pe rând (Whisper, apoi analiza, apoi desenul): merge în ~1-2 GB.
"""
import argparse
import gc
import os
import sys
import time
from collections import Counter
from pathlib import Path

import cv2
import numpy as np

from . import engine, render, timeline
from . import words as W

FACE_FPS, VISION_FPS = 10.0, 5.0
WORD_LAG = 4.0       # s: cât după vorbire ajunge cuvântul final în motor (Whisper pe CPU: 3-5 s)
MAX_W = 1280
VIDEOS = (".mp4", ".mov", ".webm", ".mkv", ".avi", ".m4v")


def pick_video(path, cam):
    p = Path(path)
    if p.is_file():
        return p
    vids = sorted(f for f in p.rglob("*") if f.suffix.lower() in VIDEOS)
    if not vids:
        sys.exit(f"niciun video în {p}")
    return next((f for f in vids if f.stem in (f"cam{cam}", f"cam_{cam}", str(cam))), vids[0])


def read_audio(path, seconds):
    """-> (int16 mono, rate) sau (None, motivul). Doar PyAV."""
    try:
        import av
    except ImportError:
        return None, "PyAV lipsește (pip install av): rulez fără transcriere și fără sunet"
    try:
        c = av.open(str(path))
        if not c.streams.audio:
            return None, "videoul n-are pistă audio"
        rs = av.AudioResampler(format="s16", layout="mono", rate=c.streams.audio[0].rate or 44100)
        parts, n, rate = [], 0, rs.rate
        for fr in c.decode(audio=0):
            for f in rs.resample(fr):
                a = f.to_ndarray().reshape(-1)
                parts.append(a)
                n += len(a)
            if n >= seconds * rate:
                break
        c.close()
        return np.concatenate(parts)[:int(seconds * rate)], rate
    except Exception as e:
        return None, f"audio ilizibil: {e!r}"


def transcribe(audio, rate, t0, cam, model):
    from . import transcribe as T
    if not T.available():
        return [], "faster-whisper lipsește"
    s = time.perf_counter()
    ws = T.transcribe_file(audio, rate, t0, cam, model)
    return ws, time.perf_counter() - s


def beep_audio(audio, rate, T0):
    out = audio.copy()
    for e in timeline.recent(1e6):
        if e["kind"] == "bleep":
            a, b = max(0, int((e["t0"] - T0 - .05) * rate)), min(len(out), int((e["t1"] - T0 + .05) * rate))
            if b > a:
                out[a:b] = (np.sin(2 * np.pi * 1000 * np.arange(b - a) / rate) * 9000).astype(np.int16)
    return out


def mux(video, audio, rate, dest):
    import av
    src, out = av.open(str(video)), av.open(str(dest), "w")
    vs = out.add_stream_from_template(src.streams.video[0])
    au = out.add_stream("aac", rate=rate, layout="mono")
    for pkt in src.demux(src.streams.video[0]):
        if pkt.dts is not None:
            pkt.stream = vs
            out.mux(pkt)
    for i in range(0, len(audio), 1024):
        fr = av.AudioFrame.from_ndarray(audio[i:i + 1024].reshape(1, -1), format="s16", layout="mono")
        fr.sample_rate, fr.pts = rate, i
        out.mux(au.encode(fr))
    out.mux(au.encode(None))
    out.close()
    src.close()


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("source")
    ap.add_argument("-o", "--out", default="out.mp4")
    ap.add_argument("--seconds", type=float, default=20)
    ap.add_argument("--cam", type=int, default=1)
    ap.add_argument("--model", default=os.environ.get("WHISPER_MODEL", "base"))
    ap.add_argument("--no-audio", action="store_true", help="fără transcriere")
    a = ap.parse_args(argv)
    path = pick_video(a.source, a.cam)
    cap = cv2.VideoCapture(str(path))
    fps = cap.get(cv2.CAP_PROP_FPS) or 25.0
    nframes = int(min(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 1e9, a.seconds * fps))
    print(f"video: {path} ({nframes} cadre @ {fps:.1f} fps, max {a.seconds:g} s)")
    T0 = time.monotonic()  # timeline.add taie evenimentele mai vechi de 120 s față de ceasul real: începem de acum
    timeline.clear()
    engine.reset()
    engine.live = lambda: a.cam
    timing = {}

    # 1) audio -> cuvinte (înainte de analiză: un singur model mare în memorie odată)
    audio, rate, words = None, None, []
    if not a.no_audio:
        audio, rate = read_audio(path, nframes / fps)
        if audio is None:
            print("AUDIO:", rate)
        else:
            words, took = transcribe(audio, rate, T0, a.cam, a.model)
            if isinstance(took, str):
                print("TRANSCRIERE oprită:", took)
            else:
                timing["whisper"] = f"{took:.1f} s pentru {len(audio) / rate:.1f} s audio (x{took / (len(audio) / rate):.2f} timp real, model {a.model})"
            gc.collect()

    # 2) analiza, cadru cu cadru, pe ceasul inventat
    from ai.face import WORK, features
    from . import vision
    gestures, nface, nvis, ms_f, ms_v = Counter(), 0, 0, 0.0, 0.0
    nextw, nf, nv = 0, 0.0, 0.0
    for i in range(nframes):
        ok, img = cap.read()
        if not ok:
            nframes = i
            break
        t = T0 + i / fps
        if img.shape[1] > MAX_W:
            img = cv2.resize(img, (MAX_W, round(img.shape[0] * MAX_W / img.shape[1])), interpolation=cv2.INTER_AREA)
        jpeg = None
        if t - T0 >= nf:
            nf += 1 / FACE_FPS
            jpeg = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 85])[1].tobytes()
            s = time.perf_counter()
            res = features(a.cam, jpeg, t)
            ms_f += time.perf_counter() - s
            nface += 1
            fw = min(img.shape[1], WORK)
            engine.on_faces(a.cam, t, res, fw, round(img.shape[0] * fw / img.shape[1]))
        if t - T0 >= nv:
            nv += 1 / VISION_FPS
            jpeg = jpeg or cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 85])[1].tobytes()
            s = time.perf_counter()
            res = vision.analyze(a.cam, jpeg, t)
            ms_v += time.perf_counter() - s
            nvis += 1
            gestures.update(h["gesture"] for h in res["hands"] if h["gesture"])
            engine.on_vision(a.cam, t, res)
        batch = []
        while nextw < len(words) and words[nextw]["t1"] + WORD_LAG <= t:
            batch.append(words[nextw])
            nextw += 1
        if batch:
            engine.on_words(batch)
    if nextw < len(words):
        engine.on_words(words[nextw:])
    cap.release()
    timing["face"] = f"{ms_f / max(nface, 1) * 1000:.0f} ms/analiză, {nface} analize"
    timing["vision"] = f"{ms_v / max(nvis, 1) * 1000:.0f} ms/analiză, {nvis} analize"

    # 3) desen
    tmp = Path(a.out).with_suffix(".silent.mp4")
    cap = cv2.VideoCapture(str(path))
    wr, ms_r = None, 0.0
    for i in range(nframes):
        ok, img = cap.read()
        if not ok:
            break
        if img.shape[1] > MAX_W:
            img = cv2.resize(img, (MAX_W, round(img.shape[0] * MAX_W / img.shape[1])), interpolation=cv2.INTER_AREA)
        t = T0 + i / fps
        s = time.perf_counter()
        img = render.draw(img, timeline.at(a.cam, t), t)
        ms_r += time.perf_counter() - s
        if wr is None:
            wr = cv2.VideoWriter(str(tmp), cv2.VideoWriter_fourcc(*"mp4v"), fps, (img.shape[1], img.shape[0]))
        wr.write(img)
    cap.release()
    wr.release()
    timing["render"] = f"{ms_r / max(nframes, 1) * 1000:.1f} ms/cadru"
    muxed = False
    if audio is not None:
        try:
            mux(tmp, beep_audio(audio, rate, T0), rate, a.out)
            tmp.unlink()
            muxed = True
        except Exception as e:
            print("mux audio eșuat:", repr(e))
    if not muxed:
        os.replace(tmp, a.out)

    # 4) rezumat
    print(f"\n== {a.out} ({'cu sunet + bip' if muxed else 'fără sunet'})")
    evs = sorted(timeline.recent(1e6), key=lambda e: e["t0"])
    for kind in ("blur", "logo", "lost", "caption", "bleep", "sticker"):
        k = [e for e in evs if e["kind"] == kind]
        print(f"{kind}: {len(k)}" + "".join(
            f"\n   {e['t0'] - T0:6.1f}-{e['t1'] - T0:5.1f}s cam={e['cam']} {e['data'] or ''}" for e in k[:12]))
    print("gesturi văzute (analize):", dict(gestures) or "-")
    print("transcriere:", " ".join(w["text"] for w in words) or "-")
    print("înjurături:", [(round(w["t0"] - T0, 1), w["text"]) for w in words if W.profanity(w["text"])] or "-")
    print("branduri:", [(round(b["t0"] - T0, 1), b["brand"]) for b in W.brands(words)] or "-")
    print("timpi:", timing)
    return evs, T0


if __name__ == "__main__":
    main()

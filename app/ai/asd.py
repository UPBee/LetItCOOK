"""Scorer de vorbitor activ (Light-ASD, Liao et al. CVPR 2023, MIT), doar inferenta.

Preprocesare identica cu Columbia_test.py din repo:
  - fata: gri uint8 224x224 -> centru 112x112 (crop-ul vine deja 224 din pipeline-ul de fata)
  - video 25 fps, audio 16 kHz, MFCC(numcep=13, winlen=0.025, winstep=0.010) -> 4 cadre audio / cadru video
  - scor = logit-ul clasei "vorbeste" (FC[:,1]); >0 inseamna vorbeste, deci probabilitatea = sigmoid(logit)
"""
import os
import threading
from collections import deque

import numpy as np

_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "light_asd")
WEIGHTS = os.path.join(_DIR, os.environ.get("ASD_WEIGHTS", "pretrain_AVA_CVPR.model"))

FPS = 25
SR = 16000
AUDIO_KEEP = 5.0   # s de audio pastrate per camera
FACE_KEEP = 2.0    # s de crop-uri pastrate per fata
MIN_COVER = 0.6    # fractia minima din fereastra acoperita de cadre de fata
GAP_TOL = 0.25     # s: un pas din grila e "acoperit" daca cel mai apropiat crop e mai aproape de atat
                   # (era 0,15: la 10 analize/s, o singura analiza ratata lasa un gol de 0,2 s)
CACHE_DT = 0.25    # s: nu recalcula (cam, fid) mai des
TAIL = 0.3         # s: media scorurilor din coada ferestrei

_lock = threading.RLock()
_infer_lock = threading.Lock()
_net = None        # (model, device, torch, mfcc) sau False daca nu merge
_audio = {}        # cam -> {"t0": float, "buf": float32 (16k, scara int16), "rest": float32}
_faces = {}        # (cam, fid) -> deque[(t, crop)]
_cache = {}        # (cam, fid) -> (now, scor)


def _load():
    global _net
    with _lock:
        if _net is not None:
            return _net
        try:
            import torch
            from python_speech_features import mfcc
            from .light_asd.model import LightASD
            m = LightASD()
            sd = torch.load(WEIGHTS, map_location="cpu")
            sd = {k.replace("module.", "", 1): v for k, v in sd.items()}
            miss, _ = m.load_state_dict(sd, strict=False)
            if miss:
                raise RuntimeError(f"chei lipsa in checkpoint: {miss[:3]}")
            m.eval()
            dev = "cpu"
            for cand in ("cuda", "mps"):
                ok = torch.cuda.is_available() if cand == "cuda" else torch.backends.mps.is_available()
                if ok:
                    try:  # proba rapida; daca backend-ul nu stie un op, ramanem pe CPU
                        m.to(cand).logits(torch.zeros(1, 100, 13, device=cand), torch.zeros(1, 25, 112, 112, device=cand))
                        dev = cand
                        break
                    except Exception as e:  # ex. RTX 50xx cu un torch fără sm_120: trebuie torch cu cu128
                        print(f"[asd] {cand} nu merge ({str(e).splitlines()[0][:120]}), încerc altceva")
                        m.to("cpu")
            if dev == "cpu":
                torch.set_num_threads(min(4, torch.get_num_threads()))  # nu luăm tot procesorul serverului
            name = torch.cuda.get_device_name(0) if dev == "cuda" else dev
            print(f"[asd] Light-ASD pe {name}")
            _net = (m, dev, torch, mfcc)
        except Exception as e:  # torch / weights lipsa
            print(f"[asd] indisponibil: {e}")
            _net = False
        return _net


def available():
    return bool(_load())


def _resample(cam_state, x, rate):
    # factor intreg (48k->16k): medie pe blocuri (low-pass brut); altfel interpolare liniara
    if rate == SR:
        return x
    if rate % SR == 0:
        k = rate // SR
        x = np.concatenate([cam_state["rest"], x])
        n = len(x) // k * k
        cam_state["rest"] = x[n:]
        return x[:n].reshape(-1, k).mean(1)
    n = int(round(len(x) * SR / rate))
    return np.interp(np.linspace(0, len(x) - 1, n), np.arange(len(x)), x).astype(np.float32) if len(x) > 1 else x


def add_audio(cam, t0, samples, rate):
    """t0 = timestamp monoton (s) al primului esantion; samples = mono PCM (int16 sau float -1..1)."""
    x = np.asarray(samples)
    if x.ndim > 1:
        x = x.mean(-1)
    # modelul a fost antrenat pe wav int16: pastram scara int16
    x = x.astype(np.float32) * (32768.0 if x.dtype.kind == "f" else 1.0)
    with _lock:
        st = _audio.get(cam)
        if st is None:
            st = _audio[cam] = {"t0": t0, "buf": np.zeros(0, np.float32), "rest": np.zeros(0, np.float32)}
        y = _resample(st, x, int(rate))
        end = st["t0"] + len(st["buf"]) / SR
        if len(st["buf"]) and t0 - end > 0.1:  # gol in flux: umplem cu liniste ca axa timpului sa ramana corecta
            st["buf"] = np.concatenate([st["buf"], np.zeros(int((t0 - end) * SR), np.float32)])
        elif not len(st["buf"]):
            st["t0"] = t0
        st["buf"] = np.concatenate([st["buf"], y])
        extra = len(st["buf"]) - int(AUDIO_KEEP * SR)
        if extra > 0:
            st["buf"] = st["buf"][extra:]
            st["t0"] += extra / SR


def add_face(cam, fid, t, crop):
    with _lock:
        d = _faces.setdefault((cam, fid), deque())
        d.append((t, crop))
        while d and t - d[0][0] > FACE_KEEP:
            d.popleft()


def forget(cam, fid):
    with _lock:
        _faces.pop((cam, fid), None)
        _cache.pop((cam, fid), None)


def reset():
    with _lock:
        _audio.clear()
        _faces.clear()
        _cache.clear()


def why(cam, fid, now, window=1.0):
    """De ce score() nu dă (încă) un scor pentru față: text scurt pentru /debug/scene, sau "ok"."""
    if not _load():
        return "model indisponibil"
    with _lock:
        d, a = _faces.get((cam, fid)), _audio.get(cam)
        if a is None or not len(a["buf"]):
            return "fără sunet PCM de la cameră"
        if not d:
            return "fără tăieturi de față"
        end = a["t0"] + len(a["buf"]) / SR
        if end < now - 0.05:
            return f"sunetul se termină cu {now - end:.2f} s înaintea cadrului"
        if a["t0"] > now - window:
            return f"sunet doar de {end - a['t0']:.2f} s"
        T = int(round(window * FPS))
        grid = now - window + (np.arange(T) + 1) / FPS
        ts = np.array([t for t, _ in d])
        cover = float((np.abs(ts[np.abs(ts[None, :] - grid[:, None]).argmin(1)] - grid) <= GAP_TOL).mean())
        return "ok" if cover >= MIN_COVER else f"fața acoperă doar {cover:.0%} din fereastră"


def score(cam, fid, now, window=1.0):
    """Probabilitatea (0..1) ca fata vorbeste acum, sau None daca lipsesc date / modelul."""
    net = _load()
    if not net:
        return None
    key = (cam, fid)
    with _lock:
        c = _cache.get(key)
        if c and 0 <= now - c[0] < CACHE_DT:
            return c[1]
        d = _faces.get(key)
        a = _audio.get(cam)
        if not d or a is None:
            return None
        T = int(round(window * FPS))
        grid = now - window + (np.arange(T) + 1) / FPS
        ts = np.array([t for t, _ in d])
        idx = np.abs(ts[None, :] - grid[:, None]).argmin(1)  # cel mai apropiat crop (nearest-neighbour)
        if (np.abs(ts[idx] - grid) <= GAP_TOL).mean() < MIN_COVER:
            return None
        faces = np.stack([d[i][1][56:168, 56:168] for i in idx]).astype(np.float32)
        # audio [now-window, now+15ms]: +15 ms ca MFCC sa dea exact 4*T cadre (1+ceil((N-400)/160))
        a0 = a["t0"]
        i0 = int(round((now - window - a0) * SR))
        i1 = i0 + T * 640 + 240
        buf = a["buf"]
        if i0 < -0.05 * SR or len(buf) < i1 - 0.05 * SR:  # audio lipsa la capete (>50 ms)
            return None
        seg = buf[max(i0, 0):i1]
        seg = np.concatenate([np.zeros(max(-i0, 0), np.float32), seg, np.zeros(max(i1 - max(i0, 0) - len(seg) - max(-i0, 0), 0), np.float32)])
    m, dev, torch, mfcc = net
    f = mfcc(seg, SR, numcep=13, winlen=0.025, winstep=0.010)[: 4 * T]
    if len(f) < 4 * T:
        f = np.concatenate([f, np.repeat(f[-1:], 4 * T - len(f), 0)])
    with _infer_lock, torch.no_grad():
        lg = m.logits(torch.from_numpy(f.astype(np.float32))[None].to(dev), torch.from_numpy(faces)[None].to(dev))
        p = torch.sigmoid(lg).cpu().numpy()
    s = float(p[-max(1, int(round(TAIL * FPS))):].mean())
    with _lock:
        _cache[key] = (now, s)
    return s

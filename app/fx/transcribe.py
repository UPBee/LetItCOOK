"""Transcriere live (faster-whisper): un singur flux per fereastră, cuvinte FINALE prin acord între două treceri."""
import math
import os
import re
import threading
import time
from collections import deque
from math import gcd

import numpy as np

SR = 16000
WINDOW = 8.0        # s de audio per trecere
STEP = 1.0          # s între treceri
KEEP = 30.0         # s păstrate per cameră
FLOOR = 0.003       # RMS sub care fereastra e liniște (Whisper halucinează pe liniște)
SURE = 1.5          # un cuvânt care se termină cu atât înainte de capătul ferestrei e final și fără acord
# Limba forțată (auto-detecția greșește pe ferestre scurte); WHISPER_LANG=auto o lasă liberă per fereastră.
# Hotwords (nu initial_prompt: un prompt lung a făcut modelul să sară propoziții întregi): branduri + înjurături,
# măsurat pe base: WER 0.47 -> 0.40, înjurături 3 -> 5 din 8, fără halucinații pe liniște (filtru FLOOR + VAD).
LANG = os.environ.get("WHISPER_LANG", "ro")
# Pe CUDA (large) hotwords inventau cuvinte: implicit niciunul; pe procesor (base) lista de mai jos; WHISPER_HOTWORDS suprascrie.
HOTWORDS = os.environ.get("WHISPER_HOTWORDS")
CPU_HOTWORDS = "Lidl, Lay's, Coca-Cola, Selly, eMAG, Beach Please, pula, pizda, muie, futu-ți, curva, bulangiu, coaie, căcat"
_HALLU = re.compile(r"mul[tț]umesc pentru vizion|thanks? for watching|thank you for watching|"
                    r"subtitr|amara\.org|abonea[zț]i-?v[aă]|subscribe|like and subscribe|^\W*you\W*$", re.I)

_lock = threading.Lock()
_audio = {}         # cam -> deque[(taken, mono float32, rate, rms)]
_lags = deque(maxlen=50)
_st = {"model": None, "device": None, "words": 0, "error": None}
_started = False


def available():
    try:
        import faster_whisper  # noqa: F401
        return True
    except Exception:
        return False


def add_audio(cam, taken, samples, sample_rate):
    """Doar pune în coadă; reeșantionarea se face în firul de lucru."""
    x = np.asarray(samples)
    if x.ndim > 1:
        x = x.mean(-1)
    x = x.astype(np.float32) / (32768.0 if x.dtype.kind in "iu" else 1.0)
    if not len(x):
        return
    rms = float(np.sqrt(np.mean(x * x)))
    with _lock:
        q = _audio.setdefault(cam, deque())
        q.append((taken, x, int(sample_rate), rms))
        while q and q[0][0] < taken - KEEP:
            q.popleft()


def _name():
    """Modelul ales: WHISPER_MODEL, altfel large-v3-turbo pe CUDA și base pe procesor.
    Măsurat pe CPU aarch64 (int8, fereastră 8 s, română TTS, 13 propoziții, beam 1): WER-ish / înjurături / s per fereastră / RAM
      tiny 0.62 / 3 din 8 / 1.5 s / 0.4 GB;  base 0.47 (0.40 cu hotwords) / 5 din 8 / 2.9 s / 0.6 GB;
      small 0.26 / 6 din 8 / 6.8 s / 1.3 GB -> mai lent decât fereastra de 8 s permite cu LAG 5 s.
    base = cel mai bun compromis; tiny doar dacă procesorul e foarte slab (WHISPER_MODEL=tiny)."""
    n = os.environ.get("WHISPER_MODEL")
    if n:
        return n
    try:
        import ctranslate2
        return "large-v3-turbo" if ctranslate2.get_cuda_device_count() > 0 else "base"
    except Exception:
        return "base"


def cuda():
    try:
        import ctranslate2
        return ctranslate2.get_cuda_device_count() > 0
    except Exception:
        return False


def status():
    lag = sum(_lags) / len(_lags) * 1000 if _lags else None
    return {**_st, "model": _st["model"] or _name(), "lag_ms": lag}


def _to16k(x, rate):
    if rate == SR:
        return x
    g = gcd(SR, rate)
    from scipy.signal import resample_poly
    return resample_poly(x, SR // g, rate // g).astype(np.float32)


def _window(cam, t_from):
    """Audio al camerei de la t_from încolo -> (t0, float32 16 kHz). Golurile se umplu cu liniște."""
    with _lock:
        chunks = [c for c in _audio.get(cam, ()) if c[0] + len(c[1]) / c[2] > t_from]
    if not chunks:
        return None, None
    parts, end, t0 = [], None, chunks[0][0]
    for taken, x, rate, _ in chunks:
        if end is not None and taken - end > 0.1:
            parts.append(np.zeros(int((taken - end) * rate), np.float32))
        parts.append(x)
        end = taken + len(x) / rate
    rate = chunks[0][2]
    y = _to16k(np.concatenate(parts), rate)
    skip = max(0, int((t_from - t0) * SR))
    return t0 + skip / SR, y[skip:]


def _pick(t_from, last):
    """Camera cu RMS maxim în fereastră (cu histerezis, ca să nu sară între telefoane)."""
    with _lock:
        lv = {c: math.sqrt(sum(r * r for t, x, s, r in q if t >= t_from) / max(1, sum(1 for e in q if e[0] >= t_from)))
              for c, q in _audio.items()}
    if not lv:
        return None, 0.0
    best = max(lv, key=lv.get)
    if last in lv and lv[last] * 1.5 >= lv[best]:
        best = last
    return best, lv[best]


def _newest():
    with _lock:
        return max((q[-1][0] + len(q[-1][1]) / q[-1][2] for q in _audio.values() if q), default=None)


def _key(t):
    return re.sub(r"\W+", "", t.lower())


def _load(name=None):
    import ctranslate2
    from faster_whisper import WhisperModel
    cuda = ctranslate2.get_cuda_device_count() > 0
    name = name or _name()
    m = WhisperModel(name, device="cuda" if cuda else "cpu", compute_type="float16" if cuda else "int8",
                     cpu_threads=os.cpu_count() or 4)
    _st.update(model=name, device="cuda" if cuda else "cpu")
    return m


def _transcribe(model, y, t0, cam):
    """-> listă de cuvinte cu timp absolut; segmentele de liniște/halucinații sunt eliminate."""
    segs, info = model.transcribe(y, word_timestamps=True, vad_filter=True, beam_size=1,
                                  condition_on_previous_text=False, temperature=0.0,
                                  language=None if LANG == "auto" else LANG, hotwords=(HOTWORDS if HOTWORDS is not None else "" if cuda() else CPU_HOTWORDS) or None,
                                  max_new_tokens=100)  # fără acesta o buclă de repetiție ("e a fără, e a fără...") a blocat 25 s
    lang = info.language if info.language in ("ro", "en") else ("ro" if info.language == "ro" else "en")
    out = []
    for s in segs:
        if s.no_speech_prob > 0.6 or s.compression_ratio > 2.4 or _HALLU.search(s.text):
            continue
        for w in s.words or ():
            t = w.word.strip()
            if t:
                out.append({"t0": t0 + w.start, "t1": t0 + w.end, "text": t, "cam": cam,
                            "lang": lang, "p": round(float(w.probability), 3)})
    return out


def transcribe_file(samples, rate, t_offset=0.0, cam=1, model=None):
    """Offline (fx.replay): tot audio-ul deodată, fără fire -> cuvinte cu t0/t1 = t_offset + secunde din fișier."""
    x = np.asarray(samples)
    if x.ndim > 1:
        x = x.mean(-1)
    x = x.astype(np.float32) / (32768.0 if x.dtype.kind in "iu" else 1.0)
    return _transcribe(_load(model), _to16k(x, int(rate)), t_offset, cam)


def _loop(on_words):
    model, fails, done, prev, last, announced = None, 0, 0.0, [], None, None
    while True:
        t_loop = time.monotonic()
        try:
            if model is None:
                model = _load()
            end = _newest()
            if end is not None:
                t_from = max(done, end - WINDOW)  # rămas în urmă -> sărim înainte, nu facem coadă
                cam, level = _pick(max(t_from, end - 2.0), last)
                if level < FLOOR:  # liniște: ce a rămas în așteptare e final
                    final, prev = prev, []
                else:
                    last = cam
                    t0, y = _window(cam, t_from)
                    cur = [w for w in _transcribe(model, y, t0, cam) if (w["t0"] + w["t1"]) / 2 > done]
                    wend = t0 + len(y) / SR
                    n = 0
                    while n < min(len(prev), len(cur)) and _key(prev[n]["text"]) == _key(cur[n]["text"]):
                        n += 1
                    while n < len(cur) and cur[n]["t1"] < wend - SURE:
                        n += 1
                    final, prev = cur[:n], cur[n:]
                if final:
                    done = final[-1]["t1"]
                    now = time.monotonic()
                    for w in final:
                        _lags.append(now - w["t1"])
                    _st["words"] += len(final)
                    on_words(final)
            fails = 0
        except Exception as e:
            fails += 1
            msg = f"{type(e).__name__}: {e}"
            if _st["error"] != msg:
                print(f"transcribe: {msg}")
            _st["error"] = msg
            model = model if model is not None and fails < 3 else None
            time.sleep(min(30, 2 ** fails))
        time.sleep(max(0.0, STEP - (time.monotonic() - t_loop)))


def start(on_words):
    global _started
    if _started:
        return
    _started = True
    threading.Thread(target=_loop, args=(on_words,), daemon=True, name="transcribe").start()


def _test():
    import sys
    import av
    S = "/tmp/claude-1000/s/293033130241/scratchpad/jfk.flac"
    os.environ["WHISPER_MODEL"] = "base"
    global LANG, HOTWORDS
    LANG, HOTWORDS = "auto", ""  # fișierul de test e engleză (JFK)
    c = av.open(S)
    rs = av.AudioResampler(format="s16", layout="mono", rate=44100)
    pcm = np.concatenate([f.to_ndarray().reshape(-1) for fr in c.decode(audio=0) for f in rs.resample(fr)])
    rate, got = 44100, []
    start(got.extend)
    while not _st["model"] and not _st["error"]:  # descărcare/încărcare model
        time.sleep(0.5)
    assert not _st["error"], _st
    assert status()["model"] == "base"
    n = int(rate * 0.02)
    t_start = time.monotonic()
    for i in range(0, len(pcm), n):
        taken = t_start + i / rate
        chunk = pcm[i:i + n]
        add_audio(1, taken, chunk, rate)
        add_audio(2, taken, (chunk * 0.3).astype(np.int16), rate)
        time.sleep(max(0, taken + 0.02 - time.monotonic()))
    dur = len(pcm) / rate
    time.sleep(6)
    text = " ".join(w["text"] for w in got).lower()
    print(text, status(), sep="\n")
    assert "what your country can do for you" in re.sub(r"[^\w ]", "", text), text
    assert {w["cam"] for w in got} == {1}, "cam"
    t0s = [w["t0"] for w in got]
    assert t0s == sorted(t0s) and len(set(map(id, got))) == len(got)
    assert all(-0.5 <= w["t0"] - t_start <= dur + 0.5 for w in got)
    keys = [(round(w["t0"], 1), _key(w["text"])) for w in got]
    assert len(keys) == len(set(keys)), "duplicate words"
    ask = next(w for w in got if _key(w["text"]) in ("ask", "as"))
    assert abs(ask['t0'] - t_start - 2.76) < 1.0, ask  # referință: transcriere pe tot fișierul
    import resource
    print('maxrss MB', resource.getrusage(resource.RUSAGE_SELF).ru_maxrss // 1024)
    print(f"'ask' t0={ask['t0'] - t_start:.2f}s  lag_ms={status()['lag_ms']:.0f}")
    print("ok")
    sys.stdout.flush()
    os._exit(0)  # firul daemon e blocat în sleep/model


if __name__ == "__main__":
    _test()

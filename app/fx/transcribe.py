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
WINDOW = 8.0        # s de audio per trecere (pe CUDA vezi _CUDA: 15 s)
STEP = 1.0          # s între treceri
KEEP = 30.0         # s păstrate per cameră
FLOOR = 0.003       # RMS sub care fereastra e liniște (Whisper halucinează pe liniște)
SURE = 1.5          # un cuvânt care se termină cu atât înainte de capătul ferestrei e final și fără acord
# Limba forțată (auto-detecția greșește pe ferestre scurte); WHISPER_LANG=auto o lasă liberă per fereastră.
# Hotwords (nu initial_prompt: un prompt lung a făcut modelul să sară propoziții întregi): branduri + înjurături,
# măsurat pe base: WER 0.47 -> 0.40, înjurături 3 -> 5 din 8, fără halucinații pe liniște (filtru FLOOR + VAD).
LANG = os.environ.get("WHISPER_LANG", "ro")
HOTWORDS = os.environ.get("WHISPER_HOTWORDS")  # None = implicit per dispozitiv (_CPU/_CUDA); orice valoare (și "") le înlocuiește
_BRANDS = "Lidl, Lay's, Coca-Cola, Selly, eMAG, Beach Please"
# Setări per dispozitiv, alese o dată în _load(). CPU = exact cum a fost reglat și măsurat pe base.
# CUDA (nemăsurat, fără GPU aici): large-v3 + beam 5, fereastră 15 s, ultimele ~25 cuvinte finale ca initial_prompt,
# hotwords doar branduri (modelul mare știe înjurăturile; dacă le listăm, le inserează), VAD mai blând la margini.
# În faster-whisper hotwords și initial_prompt merg împreună (hotwords stau în fața promptului în același bloc
# <|startofprev|>); hotwords sunt ignorate DOAR cu prefix, pe care nu-l folosim.
_CPU = {"model": "base", "compute": "int8", "beam": 1, "window": 8.0, "ctx_words": 0,
        "hotwords": _BRANDS + ", pula, pizda, muie, futu-ți, curva, bulangiu, coaie, căcat", "vad": None}
_CUDA = {"model": "eek/whisper-turbo-ro-en", "compute": "int8_float16", "beam": 5, "window": 15.0, "ctx_words": 25,
         "hotwords": _BRANDS, "vad": {"min_silence_duration_ms": 500, "speech_pad_ms": 200}}
# Modelul românesc (MIT, gated pe Hugging Face: huggingface-cli login + accept termeni): repo -> (subfolder CTranslate2, revizie).
# Cardul cere condition_on_previous_text=False și suppress_blank=False (altfel "Mulțumesc pentru vizionare!" pe liniște).
_KNOWN = {"eek/whisper-turbo-ro-en": ("ctranslate2-int8", "ft-w12")}
# WHISPER_CONTEXT = nr. de cuvinte din initial_prompt (0 = oprit, dacă modelul sare propoziții); None = implicit per dispozitiv.
CTX = os.environ.get("WHISPER_CONTEXT")
_cfg = dict(_CPU)   # înlocuit în _load()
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
    """Modelul ales: WHISPER_MODEL, altfel large-v3 pe CUDA și base pe procesor.
    CUDA: eek/whisper-turbo-ro-en (large-v3-turbo fine-tunat pe română, WER ro 7.2 vs 12.1 large-v3 după autor, neverificat de noi);
    dacă nu se poate descărca, cade pe large-v3 float16 (~3-4 GB VRAM). Nemăsurat, fără GPU în dezvoltare.
    Cifrele de mai jos sunt doar CPU:
    Măsurat pe CPU aarch64 (int8, fereastră 8 s, română TTS, 13 propoziții, beam 1): WER-ish / înjurături / s per fereastră / RAM
      tiny 0.62 / 3 din 8 / 1.5 s / 0.4 GB;  base 0.47 (0.40 cu hotwords) / 5 din 8 / 2.9 s / 0.6 GB;
      small 0.26 / 6 din 8 / 6.8 s / 1.3 GB -> mai lent decât fereastra de 8 s permite cu LAG 5 s.
    base = cel mai bun compromis; tiny doar dacă procesorul e foarte slab (WHISPER_MODEL=tiny)."""
    n = os.environ.get("WHISPER_MODEL")
    if n:
        return n
    try:
        import ctranslate2
        return (_CUDA if ctranslate2.get_cuda_device_count() > 0 else _CPU)["model"]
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


def _resolve(name):
    """Repo cunoscut -> calea locală a subfolderului CTranslate2 (descarcă o dată); altfel numele rămâne."""
    if name not in _KNOWN:
        return name
    from huggingface_hub import snapshot_download
    sub, rev = _KNOWN[name]
    return snapshot_download(name, revision=rev, allow_patterns=[sub + "/*"]) + "/" + sub


def _load(name=None):
    import ctranslate2
    from faster_whisper import WhisperModel
    cuda = ctranslate2.get_cuda_device_count() > 0
    dev = "cuda" if cuda else "cpu"
    _cfg.update(_CUDA if cuda else _CPU)
    if CTX is not None:
        _cfg["ctx_words"] = int(CTX)
    name = name or _name()
    kw = {"device": dev, "cpu_threads": os.cpu_count() or 4}
    try:
        # modelele CT2 int8 ale repo-urilor cunoscute: int8_float16 pe GPU, int8 pe CPU; large-v3 etc.: setarea dispozitivului
        comp = (_cfg["compute"] if cuda else "int8") if name in _KNOWN else ("float16" if cuda else "int8")
        m = WhisperModel(_resolve(name), compute_type=comp, **kw)
    except Exception as e:
        if name not in _KNOWN:
            raise
        print(f"transcribe: modelul românesc {name} nu s-a putut descărca/încărcat ({type(e).__name__}) "
              f"(cere login Hugging Face: huggingface-cli login + accept pe https://huggingface.co/{name}). Folosesc large-v3.")
        name = "large-v3"
        m = WhisperModel(name, compute_type="float16" if cuda else "int8", **kw)
    _st.update(model=name, device=dev)
    return m


def _transcribe(model, y, t0, cam, context=""):
    """-> listă de cuvinte cu timp absolut; segmentele de liniște/halucinații sunt eliminate.
    context = ultimele cuvinte finale (initial_prompt), doar dacă setările o cer."""
    hw = _cfg["hotwords"] if HOTWORDS is None else HOTWORDS
    segs, info = model.transcribe(y, word_timestamps=True, vad_filter=True, vad_parameters=_cfg["vad"],
                                  beam_size=_cfg["beam"],
                                  condition_on_previous_text=False, temperature=0.0,
                                  language=None if LANG == "auto" else LANG, hotwords=hw or None,
                                  initial_prompt=context or None, suppress_blank=_st["model"] not in _KNOWN,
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
    return _transcribe(_load(model), _to16k(x, int(rate)), t_offset, cam)  # aceleași setări CUDA/CPU ca live (fără context)


def _loop(on_words):
    model, fails, done, prev, last, announced = None, 0, 0.0, [], None, None
    tail = deque(maxlen=60)  # ultimele cuvinte finale -> initial_prompt
    while True:
        t_loop = time.monotonic()
        try:
            if model is None:
                model = _load()
            end = _newest()
            if end is not None:
                t_from = max(done, end - _cfg["window"])  # rămas în urmă -> sărim înainte, nu facem coadă
                cam, level = _pick(max(t_from, end - 2.0), last)
                if level < FLOOR:  # liniște: ce a rămas în așteptare e final
                    final, prev = prev, []
                else:
                    last = cam
                    t0, y = _window(cam, t_from)
                    ctx = " ".join(list(tail)[-_cfg["ctx_words"]:]) if _cfg["ctx_words"] else ""
                    cur = [w for w in _transcribe(model, y, t0, cam, ctx) if (w["t0"] + w["t1"]) / 2 > done]
                    wend = t0 + len(y) / SR
                    n = 0
                    while n < min(len(prev), len(cur)) and _key(prev[n]["text"]) == _key(cur[n]["text"]):
                        n += 1
                    while n < len(cur) and cur[n]["t1"] < wend - SURE:
                        n += 1
                    final, prev = cur[:n], cur[n:]
                if final:
                    done = final[-1]["t1"]
                    tail.extend(w["text"] for w in final)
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


def _selftest_ro():
    """Fără descărcări: resolve/fallback/suppress_blank/WHISPER_CONTEXT cu falsuri."""
    import contextlib
    import io
    import sys
    import types
    import ctranslate2
    import faster_whisper
    import huggingface_hub
    R = "eek/whisper-turbo-ro-en"
    calls, loads = [], []

    class FakeWM:
        def __init__(self, path, **kw):
            loads.append((path, kw.get("compute_type")))
            if self.fail and path != "large-v3":
                raise RuntimeError("GatedRepoError")
        fail = False

        def transcribe(self, y, **kw):
            calls.append(kw)
            return [], types.SimpleNamespace(language="ro")

    saved = (ctranslate2.get_cuda_device_count, huggingface_hub.snapshot_download, faster_whisper.WhisperModel,
             dict(_st), dict(_cfg), os.environ.get("WHISPER_MODEL"), globals()["CTX"])
    try:
        ctranslate2.get_cuda_device_count = lambda: 1
        faster_whisper.WhisperModel = FakeWM
        os.environ.pop("WHISPER_MODEL", None)

        def snap(repo, **kw):
            calls.append((repo, kw))
            if FakeWM.fail:
                raise RuntimeError("GatedRepoError")
            return "/snap"
        huggingface_hub.snapshot_download = snap
        m = _load()
        assert calls[0] == (R, {"revision": "ft-w12", "allow_patterns": ["ctranslate2-int8/*"]}), calls
        assert loads[-1] == ("/snap/ctranslate2-int8", "int8_float16") and status()["model"] == R, loads
        calls.clear()
        _transcribe(m, None, 0, 1)
        assert calls[0]["suppress_blank"] is False
        FakeWM.fail = True
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            m = _load()
        assert buf.getvalue().count("\n") == 1 and "large-v3" in buf.getvalue(), buf.getvalue()
        assert loads[-1] == ("large-v3", "float16") and status()["model"] == "large-v3"
        calls.clear()
        _transcribe(m, None, 0, 1)
        assert calls[0]["suppress_blank"] is True
        globals()["CTX"] = "0"
        _load()
        assert _cfg["ctx_words"] == 0
    finally:
        (ctranslate2.get_cuda_device_count, huggingface_hub.snapshot_download, faster_whisper.WhisperModel) = saved[:3]
        _st.clear(); _st.update(saved[3]); _cfg.clear(); _cfg.update(saved[4])
        if saved[5]:
            os.environ["WHISPER_MODEL"] = saved[5]
        globals()["CTX"] = saved[6]
    print("ro selftest ok")


def _test():
    import sys
    _selftest_ro()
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

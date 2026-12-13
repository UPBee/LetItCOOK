"""Bip-ul de cenzură generat de noi: sinus 1 kHz, -6 dBFS, margini cosinus (8 ms), înlocuiește sunetul.

apply(samples, rate, intervals, pad=.12, align=True) -> același dtype/formă (mono sau [n, canale]).
align: marginile se potrivesc cuvântului real după energia RMS (cadre de 10 ms): taie liniștea de la margini, extinde cel mult ±0.7 s
peste goluri < 120 ms, nu trece de o pauză > 250 ms; în total cel mult cuvântul + 0.8 s.
Test: .venv/bin/python -m fx.bleep
"""
import numpy as np

FREQ, LEVEL_DB, FADE = 1000.0, -6.0, 0.008
SEARCH, EXT_L, EXT_R, MAX_EXTRA, FRAME = 0.7, 0.2, 0.12, 0.8, 0.010  # Whisper greșește începutul spre liniște, sfârșitul spre interior
GAP, BRIDGE, MARGIN = 0.25, 0.12, 0.02  # pauză care oprește bipul; gol (între silabe) peste care mergem; marjă


def _envelope(mono, rate):
    n = max(1, round(FRAME * rate))
    k = len(mono) // n
    return np.sqrt((mono[:k * n].reshape(k, n) ** 2).mean(axis=1)) if k else np.zeros(0)


def _fit(v, lo, hi, t0, t1):
    """v: mască de vorbire pe cadre de 10 ms. Taie liniștea de la margini, păstrează grupul (goluri < GAP) cel mai suprapus cu
    cuvântul Whisper, îl extinde peste goluri scurte (< BRIDGE) cel mult EXT_L/EXT_R dincolo de lo/hi. Nu trece de o pauză > GAP."""
    fr = FRAME
    i0, i1 = int(lo / fr), min(len(v), int(hi / fr) + 1)
    idx = np.flatnonzero(v[i0:i1]) + i0
    if not len(idx):  # Whisper a nimerit în liniște: cel mai apropiat grup de vorbire în ±SEARCH
        i0, i1 = max(0, int((t0 - SEARCH) / fr)), min(len(v), int((t1 + SEARCH) / fr) + 1)
        idx = np.flatnonzero(v[i0:i1]) + i0
        if not len(idx):
            return lo, hi
    groups = np.split(idx, np.flatnonzero(np.diff(idx) > round(GAP / fr)) + 1)
    c0, c1 = t0 / fr, t1 / fr
    g = max(groups, key=lambda g: (min(g[-1] + 1, c1) - max(g[0], c0), -abs((g[0] + g[-1]) / 2 - (c0 + c1) / 2)))
    a, b = int(g[0]), int(g[-1])
    k, gap = a - 1, 0
    while k >= max(0, int((lo - EXT_L) / fr)) and gap <= BRIDGE / fr:
        gap, a = (0, k) if v[k] else (gap + 1, a)
        k -= 1
    k, gap = b + 1, 0
    while k < min(len(v), int((hi + EXT_R) / fr) + 1) and gap <= BRIDGE / fr:
        gap, b = (0, k) if v[k] else (gap + 1, b)
        k += 1
    return max(0.0, a * fr - MARGIN), (b + 1) * fr + MARGIN


def refine(samples, rate, intervals, pad=.12, align=True):
    """[(t0, t1)] în secunde -> [(a, b)] în eșantioane, îmbinate. Cu align marginile urmează vorbirea reală (_fit), cel mult cuvântul + 0.8 s."""
    x = np.asarray(samples, np.float32)
    mono = np.abs(x).mean(axis=1) if x.ndim > 1 else x
    mono = mono.astype(np.float64)
    env = _envelope(mono, rate) if align else None
    fr = FRAME
    out = []
    for t0, t1 in sorted(intervals):
        lo, hi = max(0.0, t0 - pad), t1 + pad
        if align and env is not None and len(env) > 3:
            w0, w1 = max(0, int((t0 - SEARCH) / fr)), min(len(env), int((t1 + SEARCH) / fr) + 1)
            win = env[w0:w1]
            if len(win) > 3:
                floor, peak = np.percentile(win, 10), np.percentile(win, 90)
                if peak > floor * 1.5 + 1e-9:
                    lo, hi = _fit(env > floor + .1 * (peak - floor), lo, hi, t0, t1)
                    lo, hi = max(lo, t0 - MAX_EXTRA / 2), min(hi, t1 + MAX_EXTRA / 2)  # plafon: cuvântul + 0.8 s în total
        a, b = max(0, round(lo * rate)), min(len(x), round(hi * rate))
        if b > a:
            if out and a <= out[-1][1]:
                out[-1] = (out[-1][0], max(out[-1][1], b))
            else:
                out.append((a, b))
    return out


def apply(samples, rate, intervals, pad=.12, align=True, freq=FREQ, level_db=LEVEL_DB):
    """Înlocuiește (cu fade 8 ms la margini) sunetul din intervale cu bip. Faza e legată de eșantionul 0."""
    src = np.asarray(samples)
    dtype = src.dtype
    full = 32767.0 if np.issubdtype(dtype, np.integer) else 1.0
    out = src.astype(np.float64)
    amp = full * 10 ** (level_db / 20)
    nf = max(1, round(FADE * rate))
    for a, b in refine(src, rate, intervals, pad, align):
        n = np.arange(a, b)
        tone = amp * np.sin(2 * np.pi * freq * n / rate)
        env = np.ones(b - a)
        f = min(nf, (b - a) // 2)
        if f:
            ramp = .5 * (1 - np.cos(np.pi * (np.arange(f) + .5) / f))
            env[:f], env[b - a - f:] = ramp, ramp[::-1]
        if out.ndim > 1:
            tone, env = tone[:, None], env[:, None]
        out[a:b] = out[a:b] * (1 - env) + tone * env
    if np.issubdtype(dtype, np.integer):
        out = np.clip(np.rint(out), np.iinfo(dtype).min, np.iinfo(dtype).max)
    return out.astype(dtype)


if __name__ == "__main__":
    rate = 16000
    t = np.arange(rate * 3) / rate
    rng = np.random.default_rng(1)
    speech = rng.normal(0, 2500, len(t)) * ((t > 1.0) & (t < 1.5)) + 40 * rng.normal(size=len(t))
    x = (speech * (1 + .5 * np.sin(2 * np.pi * 150 * t))).astype(np.int16)
    y = apply(x, rate, [(1.3, 1.6)])  # Whisper cu 0.3 s întârziere: align trebuie să acopere tot cuvântul
    assert y.dtype == x.dtype and y.shape == x.shape
    a, b = round(.95 * rate), round(1.78 * rate)
    assert not np.array_equal(y[round(1.02 * rate):round(1.48 * rate)], x[round(1.02 * rate):round(1.48 * rate)])
    assert np.array_equal(y[:round(.9 * rate)], x[:round(.9 * rate)]) and np.array_equal(y[round(1.9 * rate):], x[round(1.9 * rate):])
    mid = y[round(1.1 * rate):round(1.4 * rate)].astype(float)
    spec = np.abs(np.fft.rfft(mid * np.hanning(len(mid))))
    assert abs(np.argmax(spec) * rate / len(mid) - 1000) < 10, np.argmax(spec) * rate / len(mid)
    assert abs(np.abs(mid).max() / 32767 - 10 ** (-6 / 20)) < .03
    (ra, rb), = refine(x, rate, [(1.3, 1.6)])
    assert ra / rate < 1.03 and rb / rate > 1.5 and (rb - ra) / rate <= .3 + MAX_EXTRA + 1e-6, (ra / rate, rb / rate)
    assert abs(int(y[ra])) < 3000 and abs(int(y[rb - 1])) < 3000  # margini cu fade (încrucișat)
    (ta, tb), = refine(x, rate, [(.2, 1.3)])  # Whisper începe prea devreme (în liniște): bipul pornește la vorbire, nu la 0.08
    assert .9 < ta / rate < 1.03, ta / rate
    f = apply(np.stack([x, x], 1).astype(np.float32) / 32768, rate, [(1.3, 1.6)], align=False)
    assert f.dtype == np.float32 and f.shape == (len(x), 2) and np.abs(f).max() < 1
    print("ok")

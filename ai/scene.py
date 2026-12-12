"""Cine vorbește, cine reacționează și când e plictisitor. Rulează în procesul principal.

Leagă în timp trăsăturile fețelor (ai/face.py, din procesele de analiză) cu sunetul fiecărui telefon:
  vorbește = 0.4·L + 0.4·S + 0.2·V
  L = microfonul propriu e cel mai tare (doar prim-planurile; microfoanele aliniate în timp)
  S = gura se mișcă în ritmul sunetului (corelație, gura vine cu 0-300 ms înaintea vocii)
  V = ritmul gurii în banda silabelor (2-7 Hz) + articulație; căscatul și mestecatul nu contează
Fără L (un singur microfon, cadru larg) sau fără sunet, ponderile rămase se rescalează.
Surse: Chandrasekaran 2009 (2-7 Hz, 100-300 ms), Tao 2015 (VAD vizual), Stivers 2009 (pauze ~200 ms).
Test: python3 -m ai.scene
"""
import math
import threading
from collections import deque

import numpy as np

WINDOW = 2.0          # secunde analizate pentru ritm și corelație
RATE = 20             # Hz, grila pe care se compară gura și sunetul
LEAD = 0.3            # gura vine cu până la atât înaintea vocii
BAND = (2.0, 7.0)     # Hz, ritmul silabelor
CHEW = (0.7, 2.0)     # Hz, ritmul mestecatului
RHYTHM_FULL = 0.03    # amplitudinea (RMS) gurii în banda silabelor care dă ritm 1
ARTIC_NOISE, ARTIC_FULL = 0.03, 0.2  # RMS-ul formelor gurii în banda silabelor: tremurul modelului / vorbire clară
YAWN_OPEN, YAWN_TIME = 0.35, 0.8  # gură deschisă peste repaus atât de mult, atât de lung = căscat
FRONT_OK, FRONT_ZERO = 30, 60     # grade: până la 30 contează tot, de la 60 deloc
ON, OFF = 0.5, 0.35   # pragurile stării "vorbește"
ON_TIME, OFF_TIME = 0.3, 0.7      # pauzele dintre cuvinte (sub 0,7 s) nu opresc vorbirea
DETECT_LAG = ON_TIME + 0.8        # vorbirea începe cu atât înainte s-o confirmăm (fereastra se umple)
HOLD_SCORE = 0.6      # cât rămâne scorul celui care vorbește, în pauzele dintre cuvinte
WIDE_SIZE = 0.3       # fețe mai mici de atât (fracție din cadru), cel puțin 2 = cadru larg
BORING, MARGIN = 5.0, 0.5         # plictisitor: atâtea secunde fără nimic; păstrăm atât la capete
REACTION_ON = 0.4     # reacție peste atât = se întâmplă ceva
LOST = 2.0            # o față nevăzută atâta timp e uitată

_lock = threading.Lock()
_faces = {}     # (cam, id) -> {"hist": deque[(t, trăsături)], "state": bool, "since": t, ...}
_audio = {}     # cam -> deque[(t, nivel RMS, voce 0..1)]
_cams = {}      # cam -> {"t", "faces": [id], "scene", "score", "wide_guess"}
_wide = None    # camera marcată manual ca largă
_offsets = {}   # cam -> secunde de întârziere a microfonului față de referință
_quiet_since = None
_boring = []    # [(început, sfârșit)] momente plictisitoare, în timpul serverului (monotonic)
_offsets_at = 0.0


def add_audio(cam, t, level, voice):
    """Un nivel nou de la microfonul camerei (apelat din director.loudness)."""
    with _lock:
        _audio.setdefault(cam, deque(maxlen=RATE * 30)).append((t, level, voice))


def set_wide(cam):
    """Camera marcată manual ca largă (None = niciuna). Are prioritate față de ghicit."""
    global _wide
    _wide = cam


def wide_cams():
    """Camerele de ansamblu: cea marcată manual sau, dacă lipsește, cele cu ≥ 2 fețe mici."""
    if _wide is not None:
        return {_wide}
    return {cam for cam, c in _cams.items() if c.get("wide_guess")}


def grid(now):
    return np.arange(now - WINDOW, now + 1e-9, 1 / RATE)


def series(points, times):
    """Valorile (t, v) interpolate pe grilă; None dacă nu acoperă destul din fereastră."""
    if len(points) < 6:
        return None
    t = np.fromiter((p[0] for p in points), float)
    if t[-1] - t[0] < 0.6 * WINDOW or times[0] < t[0] - 0.5 * WINDOW:
        return None
    return np.interp(times, t, np.fromiter((p[1] for p in points), float))


def band_rms(x, low, high):
    """RMS-ul semnalului în banda [low, high] Hz, după scoaterea trendului."""
    x = x - np.polyval(np.polyfit(np.arange(len(x)), x, 1), np.arange(len(x)))
    spectrum = np.fft.rfft(x * np.hanning(len(x)))
    freqs = np.fft.rfftfreq(len(x), 1 / RATE)
    spectrum[(freqs < low) | (freqs > high)] = 0
    return float(np.sqrt(np.mean(np.fft.irfft(spectrum, len(x)) ** 2)))


def sync(mouth, sound):
    """Corelația maximă gură-sunet, cu sunetul întârziat 0..LEAD s față de gură. 0..1."""
    best = 0.0
    for lag in range(int(LEAD * RATE) + 1):
        a, b = mouth[:len(mouth) - lag], sound[lag:]
        if a.std() > 1e-6 and b.std() > 1e-6:
            best = max(best, float(np.corrcoef(a, b)[0, 1]))
    return best


def align(now):
    """Întârzierea fiecărui microfon față de cel cu cele mai multe date (același sunet, momente diferite)."""
    times = np.arange(now - 10, now - LEAD, 1 / RATE)
    envelopes = {}
    for cam, points in _audio.items():
        if len(points) > RATE * 5 and points[0][0] < times[0]:
            t = np.fromiter((p[0] for p in points), float)
            envelopes[cam] = np.interp(times, t, np.log10(np.maximum(1e-4, [p[1] for p in points])))
    if len(envelopes) < 2:
        return
    ref = max(envelopes, key=lambda c: len(_audio[c]))
    for cam, env in envelopes.items():
        if cam == ref or env.std() < 0.05:
            continue
        lags = range(-RATE // 2, RATE // 2 + 1)  # ±0,5 s
        corr = [np.corrcoef(envelopes[ref][max(0, -k):len(env) - max(0, k)], env[max(0, k):len(env) - max(0, -k)])[0, 1]
                for k in lags]
        if max(corr) > 0.5:
            _offsets[cam] = lags[int(np.argmax(corr))] / RATE


def voice_at(cam, t):
    """Vocea microfonului la momentul t, corectată cu întârzierea lui."""
    points = _audio.get(cam)
    if not points:
        return 0.0
    t += _offsets.get(cam, 0.0)
    return float(np.interp(t, [p[0] for p in points], [p[2] for p in points]))


def source(cam, now):
    """Microfonul cu care comparăm gura: al camerei, altfel al cadrului larg, altfel cel mai tare."""
    alive = {c: pts for c, pts in _audio.items() if pts and now - pts[-1][0] < 5 and any(l > 0 for _, l, _ in list(pts)[-RATE:])}
    if cam in alive:
        return cam
    for c in wide_cams():
        if c in alive:
            return c
    return max(alive, key=lambda c: alive[c][-1][2], default=None)


def speaking(cam, entry, now, times, close_mics):
    """Probabilitatea că fața vorbește acum, 0..1, plus detaliile (pentru depanare și calibrare)."""
    hist = entry["hist"]
    f = hist[-1][1]
    mouth = series([(t, x["open"]) for t, x in hist], times)
    if mouth is None:
        return 0.0, {}
    rest = entry["rest"]
    # căscat: gura mult peste repaus, fără pauză, mai mult de YAWN_TIME
    recent = [x["open"] - rest for t, x in hist if now - t <= YAWN_TIME]
    yawn = len(recent) >= 3 and min(recent) > YAWN_OPEN
    rhythm = min(1.0, band_rms(mouth, *BAND) / RHYTHM_FULL)
    # articulația: formele gurii se schimbă în ritmul silabelor (zgomotul modelului e scăzut)
    t_hist = np.fromiter((t for t, _ in hist), float)
    shapes = np.array([x["mouth"] for _, x in hist])
    energy = math.sqrt(sum(band_rms(np.interp(times, t_hist, shapes[:, k]), *BAND) ** 2 for k in range(shapes.shape[1])))
    artic = min(1.0, max(0.0, (energy - ARTIC_NOISE) / (ARTIC_FULL - ARTIC_NOISE)))
    visual = 0.6 * rhythm + 0.4 * artic
    slow = band_rms(mouth, *CHEW)
    chew = slow > 0.3 * RHYTHM_FULL and slow > 1.5 * band_rms(mouth, *BAND) and artic < 0.3
    if yawn:
        visual = 0.0
    elif chew:
        visual *= 0.3

    points = _audio.get(source(cam, now), ())
    sound = series([(t + _offsets.get(source(cam, now), 0.0), math.log10(max(1e-4, lvl))) for t, lvl, _ in points], times)
    heard = sound is not None and max(v for _, _, v in list(points)[-RATE * 2:]) > 0.2
    s = sync(mouth, sound) if heard else 0.0
    loud = 0.0
    if heard and cam in close_mics and len(close_mics) >= 2:
        mine = voice_at(cam, now - LEAD)
        loudest = max(voice_at(c, now - LEAD) for c in close_mics)
        loud = mine * mine / loudest if loudest > 0 else 0.0

    if heard and cam in close_mics and len(close_mics) >= 2:
        p = 0.4 * loud + 0.4 * s + 0.2 * visual
    elif heard:
        p = (0.4 * s + 0.2 * visual) / 0.6
    else:
        p = visual
    front = min(1.0, max(0.0, (FRONT_ZERO - abs(f["yaw"])) / (FRONT_ZERO - FRONT_OK)))
    return p * front, {"L": loud, "S": s, "V": visual, "rhythm": rhythm, "artic": artic,
                       "yawn": yawn, "chew": chew, "front": front}


def reaction(hist, now):
    """0..1: râs (zâmbet + gură deschisă + obraji), surpriză (sprâncene + ochi mari), dat din cap."""
    f = hist[-1][1]
    laugh = f["smile"] * (0.6 + 0.4 * f["cheek"]) * min(1.0, max(0.0, (f["jaw"] - 0.08) / 0.25)) * 1.5
    surprise = (f["brows"] + f["wide"]) / 2 * 1.5
    pitch = [x["pitch"] for t, x in hist if now - t <= 1.5]
    nod = min(1.0, float(np.std(np.diff(pitch))) / 3) if len(pitch) > 5 else 0.0
    return min(1.0, max(laugh, surprise, 0.6 * nod)), laugh


def add(cam, stamp, data):
    """Trăsăturile unui cadru (ai/face.features) filmat la `stamp`. Întoarce interesul camerei, 0..1."""
    global _quiet_since, _offsets_at
    with _lock:
        now = stamp
        if now - _offsets_at > 2.0:
            _offsets_at = now
            align(now)
        seen = []
        for f in data["faces"]:
            key = (cam, f["id"])
            entry = _faces.setdefault(key, {"hist": deque(maxlen=RATE * 3 * 2), "state": False, "since": now,
                                            "p": 0.0, "reaction": 0.0})
            entry["hist"].append((now, f))
            seen.append(f["id"])
        for key in [k for k, e in _faces.items() if now - e["hist"][-1][0] > LOST]:
            del _faces[key]

        small = [f for f in data["faces"] if f["size"] < WIDE_SIZE]
        cam_state = _cams.setdefault(cam, {"wide_votes": deque(maxlen=RATE * 2)})
        cam_state["wide_votes"].append(len(small) >= 2)
        cam_state.update(t=now, faces=seen, scene=data["scene"],
                         wide_guess=sum(cam_state["wide_votes"]) > len(cam_state["wide_votes"]) / 2)

        wides = wide_cams()
        close_mics = {c for c, pts in _audio.items() if c not in wides and pts and now - pts[-1][0] < 5
                      and any(lvl > 0 for _, lvl, _ in list(pts)[-RATE:])}
        times = grid(now)
        best_p, best_reaction = 0.0, 0.0
        for fid in seen:
            entry = _faces[(cam, fid)]
            # gura în repaus a fiecărui om: coboară imediat, urcă foarte încet (un căscat nu o mută)
            mouth = entry["hist"][-1][1]["open"]
            entry["rest"] = min(mouth, entry.get("rest", mouth) + (mouth - entry.get("rest", mouth)) * 0.002)
            p, detail = speaking(cam, entry, now, times, close_mics)
            # starea "vorbește", cu prag de intrare și de ieșire
            want = p >= ON if not entry["state"] else p >= OFF
            if want == entry["state"]:
                entry["since"] = now
            elif now - entry["since"] >= (ON_TIME if want else OFF_TIME):
                entry["state"], entry["since"] = want, now
                if want:
                    entry["onset"] = now - DETECT_LAG  # când a început probabil să vorbească (pentru tăietură)
            entry["p"], entry["detail"] = p, detail
            react, laugh = reaction(entry["hist"], now)
            entry["reaction"] += (react - entry["reaction"]) * 0.3
            entry["laugh"] = laugh
            best_p = max(best_p, max(p, HOLD_SCORE) if entry["state"] else p)
            best_reaction = max(best_reaction, entry["reaction"])
        # interesul camerei: cine vorbește înainte de toate; reacția singură nu bate un vorbitor
        cam_state["score"] = max(best_p, 0.45 * best_reaction)

        # plictisitor: nimeni nu vorbește, nicio reacție, puțină mișcare, în toate camerele
        active = any(e["state"] or e["reaction"] > REACTION_ON for e in _faces.values()) or \
            any(c.get("scene", 0) > 0.5 and now - c["t"] < 1 for c in _cams.values())
        if active:
            end = now - DETECT_LAG - MARGIN  # vorbirea a început deja de ceva vreme: nu o tăiem
            if _quiet_since is not None and end - _quiet_since - MARGIN >= BORING - 2 * MARGIN:
                _boring.append((_quiet_since + MARGIN, end))
            _quiet_since = None
        elif _quiet_since is None:
            _quiet_since = now
        return cam_state["score"]


def score(cam, now=None):
    """Ultimul interes calculat pentru cameră; None dacă nu avem analiză (sau e mai veche de LOST, cu `now`)."""
    c = _cams.get(cam)
    if c is None or "score" not in c or (now is not None and now - c["t"] > LOST):
        return None
    return c["score"]


def boring(now=None):
    """Momentele plictisitoare încheiate, plus cel în curs dacă ține deja ≥ BORING: [(început, sfârșit)]."""
    with _lock:
        out = list(_boring)
        if now is not None and _quiet_since is not None and now - _quiet_since >= BORING:
            out.append((_quiet_since + MARGIN, now - MARGIN))
        return out


def snapshot():
    """Starea pentru depanare și calibrare: fiecare față cu p, L, S, V, reacție."""
    with _lock:
        return {f"{cam}:{fid}": {"p": round(e["p"], 2), "speaking": e["state"], "reaction": round(e["reaction"], 2),
                                **{k: (round(v, 2) if isinstance(v, float) else v) for k, v in e.get("detail", {}).items()}}
                for (cam, fid), e in _faces.items()}


def reset():
    global _wide, _quiet_since, _offsets_at
    with _lock:
        for d in (_faces, _audio, _cams, _offsets):
            d.clear()
        _boring.clear()
        _wide, _quiet_since, _offsets_at = None, None, 0.0


if __name__ == "__main__":
    rng = np.random.default_rng(1)

    def face(fid, mouth, x=0.5, size=0.5, yaw=0.0, smile=0.0, jaw=None, shapes=None):
        return {"id": fid, "x": x, "y": 0.5, "size": size, "open": mouth, "jaw": mouth if jaw is None else jaw,
                "mouth": shapes if shapes is not None else [mouth * 0.5] * 13, "smile": smile, "cheek": 0.0,
                "brows": 0.0, "wide": 0.0, "blink": 0.0, "yaw": yaw, "pitch": 0.0, "gaze_x": 0.0, "gaze_y": 0.0}

    def talk(t, hz=4.5):
        return 0.15 + 0.12 * max(0.0, math.sin(2 * math.pi * hz * t)) + 0.01 * rng.standard_normal()

    def run(seconds, frame, audio, fps=25, start=0.0):
        for i in range(int(seconds * fps)):
            t = start + i / fps
            for cam, (level, voice) in audio(t).items():
                add_audio(cam, t, level, voice)
            for cam, faces in frame(t).items():
                add(cam, t, {"faces": faces, "scene": 0.0})
        return start + seconds

    # 1) un singur microfon (cam 4, larg): vorbește omul din cam 1, cel din cam 2 tace
    reset()
    set_wide(4)
    envelope = lambda t: 0.02 + 0.2 * max(0.0, math.sin(2 * math.pi * 4.5 * (t - 0.15)))  # vocea, după gură
    run(4, lambda t: {1: [face(1, talk(t))], 2: [face(2, 0.12 + 0.005 * rng.standard_normal())]},
        lambda t: {4: (envelope(t), 0.8)})
    s = snapshot()
    assert s["1:1"]["speaking"] and not s["2:2"]["speaking"], s
    assert s["1:1"]["S"] > 0.5 and score(1) > score(2) + 0.3, s

    # 2) căscat (gură deschisă mult, lin) și mestecat (1,5 Hz, fără articulație): nu vorbesc
    reset()
    yawn = lambda t: 0.1 + 0.6 * min(1.0, t / 0.4) if t < 3 else 0.1
    chew = lambda t: 0.15 + 0.1 * math.sin(2 * math.pi * 1.5 * t)
    run(3, lambda t: {1: [face(1, yawn(t))], 2: [face(2, chew(t), shapes=[0.1] * 13)]}, lambda t: {})
    s = snapshot()
    assert not s["1:1"]["speaking"] and s["1:1"]["yawn"], s
    assert not s["2:2"]["speaking"] and s["2:2"]["p"] < ON, s

    # 3) fără sunet, doar imaginea: vorbirea tot se vede; cu capul întors 70° nu mai contează
    reset()
    run(3, lambda t: {1: [face(1, talk(t), shapes=[talk(t)] * 13)], 2: [face(2, talk(t), yaw=70)]}, lambda t: {})
    s = snapshot()
    assert s["1:1"]["speaking"] and not s["2:2"]["speaking"], s

    # 4) microfon pe fiecare prim-plan: cel mai tare + sincron câștigă, chiar dacă ambii mișcă gura
    reset()
    set_wide(4)
    run(4, lambda t: {1: [face(1, talk(t))], 2: [face(2, talk(t + 0.37, hz=2.7))]},
        lambda t: {1: (envelope(t), 0.9), 2: (envelope(t) / 4, 0.4)})
    s = snapshot()
    assert s["1:1"]["L"] > s["2:2"]["L"] and score(1) > score(2), s

    # 5) cadrul larg ghicit: 3 fețe mici; plictisitor după 5 s de nimic, cu 0,5 s păstrate la capete
    reset()
    end = run(1, lambda t: {3: [face(i, 0.1, x=i / 4, size=0.15) for i in (1, 2, 3)]}, lambda t: {})
    assert wide_cams() == {3}
    end = run(7, lambda t: {3: [face(i, 0.1, x=i / 4, size=0.15) for i in (1, 2, 3)]}, lambda t: {}, start=end)
    end = run(3, lambda t: {3: [face(1, talk(t), x=0.25, size=0.15, shapes=[talk(t)] * 13),
                                face(2, 0.1, x=0.5, size=0.15), face(3, 0.1, x=0.75, size=0.15)]},
              lambda t: {}, start=end)
    (b0, b1), = boring()
    assert b0 < 1.0 and 6.5 < b1 < 8.5, boring()
    print("ok")

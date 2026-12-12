"""Cine vorbește, cine reacționează și când e plictisitor. Rulează în procesul principal. Doar imagine.

Leagă în timp trăsăturile fețelor (ai/face.py, din procesele de analiză):
  vorbește = ritmul gurii în banda silabelor (2-7 Hz) + articulația; căscatul și mestecatul nu contează;
  contează doar fețele întoarse spre cameră.
Leagă între camere același om (gura lui se mișcă la fel în prim-plan și în cadrul larg): fața din fundal
a unui prim-plan care e filmată mai de aproape de altă cameră contează acolo, nu aici; un prim-plan care
își pierde fața ia scorul omului din cadrul larg.
Sunetul nu intră în alegerea camerei (decizia echipei); merge doar la monitorizare și export.
Surse: Chandrasekaran 2009 (2-7 Hz), Tao 2015 (VAD vizual), Stivers 2009 (pauze ~200 ms).
Test: python3 -m ai.scene
"""
import math
import threading
import time
from collections import deque

import numpy as np

try:  # Light-ASD (audio+față); fără torch totul merge ca înainte
    from ai import asd
except Exception:
    asd = None

WINDOW = 2.0          # secunde analizate pentru ritm și corelație
RATE = 20             # Hz, grila pe care se compară gura și sunetul
LEAD = 0.3            # gura vine cu până la atât înaintea vocii
BAND = (2.0, 7.0)     # Hz, ritmul silabelor
CHEW = (0.7, 2.0)     # Hz, ritmul mestecatului
RHYTHM_FULL = 0.03    # amplitudinea (RMS) gurii în banda silabelor care dă ritm 1
ARTIC_NOISE, ARTIC_FULL = 0.03, 0.2  # RMS-ul formelor gurii în banda silabelor: tremurul modelului / vorbire clară
YAWN_OPEN, YAWN_TIME = 0.35, 0.8  # gură deschisă peste repaus atât de mult, atât de lung = căscat
FRONT_OK, FRONT_ZERO = 30, 60     # grade: până la 30 contează tot, de la 60 deloc
ON, OFF = 0.45, 0.28  # pragurile stării "vorbește" (doar imagine)
ON_TIME, OFF_TIME = 0.3, 0.7      # pauzele dintre cuvinte (sub 0,7 s) nu opresc vorbirea
DETECT_LAG = ON_TIME + 0.8        # vorbirea începe cu atât înainte s-o confirmăm (fereastra se umple)
HOLD_SCORE = 0.6      # cât rămâne scorul celui care vorbește, în pauzele dintre cuvinte
WIDE_SIZE = 0.3       # fețe mai mici de atât (fracție din cadru), cel puțin 2 = cadru larg
BORING, MARGIN = 5.0, 0.5         # plictisitor: atâtea secunde fără nimic; păstrăm atât la capete
REACTION_ON = 0.4     # reacție peste atât = se întâmplă ceva
REACT_KEYS = ("smile", "cheek", "jaw", "brows", "wide")
BASE_DOWN, BASE_UP = 0.2, 0.003     # repausul feței: coboară repede, urcă încet (~30 s la 10 analize/s)
SMILE_FULL, CHEEK_FULL, JAW_FULL = 0.35, 0.3, 0.25   # cât peste repaus = reacție plină
BROWS_FULL, WIDE_FULL = 0.25, 0.3
SMILE_WEIGHT = 0.75   # zâmbetul fără râs valorează atât
REACT_HOLD = 1.5      # s: vârful reacției se ține atât, ca regizorul (cadru minim 2 s) să apuce să taie pe ea
REACT_WEIGHT = 0.45   # interesul camerei din reacție: sub pragul „vorbește” (edit.TALKING = 0.5), ca reacția
                      # să nu fie numărată ca vorbire; regizorul o vede separat, prin reacting()
LOST = 2.0            # o față nevăzută atâta timp e uitată
W_RHYTHM = 0.6        # în V: ritmul gurii față de articulație
CHEW_RATIO = 1.5      # mestecat: banda lentă mai puternică de atâtea ori decât banda silabelor
LINK_EVERY, LINK_WINDOW = 0.5, 3.0  # secunde: cât de des legăm fețele între camere / câtă gură comparăm
LINK_SHIFT = 0.3      # telefoanele pot fi decalate între ele cu atât
LINK_ON, LINK_OFF = 0.6, 0.3        # corelația gurilor (netezită) peste care legăm / sub care dezlegăm
LINK_MOVE = 0.01      # gura trebuie să se miște (abatere standard) ca să le comparăm
FALLBACK, KEEP_PERSON = 0.8, 10.0   # prim-planul fără față ia 0.8 din scorul omului lui din cadrul larg, 10 s

_lock = threading.Lock()
_faces = {}     # (cam, id) -> {"hist": deque[(t, trăsături)], "state": bool, "since": t, ...}
_cams = {}      # cam -> {"t", "faces": [id], "scene", "score", "wide_guess"}
_wide = None    # camera marcată manual ca largă
_guess = None   # camera ghicită ca largă (doar dacă nu e marcată manual)
_guess_rival = None  # (cameră, de când) altă cameră care pare mai largă
GUESS_VOTES = 30.0    # s: pe atâtea secunde numărăm cadrele cu ≥ 2 fețe mici
GUESS_MIN = 0.4       # fracția de cadre cu ≥ 2 fețe mici ca o cameră să poată fi ghicită largă
GUESS_MARGIN, GUESS_HOLD = 0.25, 10.0  # altă cameră o înlocuiește doar dacă e mai largă cu atât, atâtea secunde
_quiet_since = None
_boring = []    # [(început, sfârșit)] momente plictisitoare, în timpul serverului (monotonic)

# Light-ASD dă pe telefoanele noastre scoruri mai mici decât pe datele lui de antrenare (la 20:23: max 0,41,
# deci pragul ON nu era atins niciodată și regia credea că e liniște). Îl raportăm la scorurile acestei săli.
CAL_WINDOW = 60.0     # s de scoruri A din care învățăm scala
CAL_MIN = 40          # până la atâtea scoruri, A rămâne cum e
CAL_LOW, CAL_HIGH = 30, 90   # percentilele: „gură care nu vorbește” și „vorbește clar”
CAL_SPREAD = 0.12     # hi - lo cel puțin atât, ca zgomotul să nu fie umflat
VOICE_ON = 0.35       # vocea unui microfon (director.loudness, 0..1 peste fondul lui) peste atât = vorbește cineva
VOICE_HOLD = 0.6      # s: pauzele dintre cuvinte nu sunt liniște
SILENT_FACTOR = 0.5   # niciun microfon nu aude voce: gura care se mișcă (mestecat, zâmbet) contează pe jumătate
_a_hist = deque()     # (t, A brut)
_voice = {}           # cam -> (t, nivel) ultimul nivel de voce
_voice_on = -math.inf # ultimul moment în care un microfon a auzit voce
_pairs = {}     # ((cam, id), (cam, id)) -> corelația netezită a gurilor
_linked = set() # perechile legate acum (același om)
_link_t = -math.inf


def set_wide(cam):
    """Camera marcată manual ca largă (None = niciuna). Are prioritate față de ghicit."""
    global _wide
    _wide = cam


def wide_cams():
    """Camera de ansamblu: cea marcată manual sau, dacă lipsește, una singură ghicită (cele mai multe fețe mici)."""
    if _wide is not None:
        return {_wide}
    return {_guess} if _guess is not None else set()


def _update_guess(now):
    """Ghicitul cadrului larg, stabil: în sală toate camerele prind uneori ≥ 2 fețe mici, iar ghicitul sărea
    între ele (un prim-plan luat drept larg = regizorul credea că stă pe larg în liniște). Schimbăm doar dacă
    altă cameră e clar mai largă (GUESS_MARGIN) de cel puțin GUESS_HOLD secunde."""
    global _guess, _guess_rival
    ratio = {cam: sum(c["wide_votes"]) / len(c["wide_votes"]) for cam, c in _cams.items()
             if c.get("wide_votes") and now - c["t"] <= LOST}
    if _guess not in ratio:
        _guess = None
    best = max(ratio, key=ratio.get, default=None)
    if best is None or ratio[best] < GUESS_MIN:
        if _guess is not None and ratio.get(_guess, 0.0) < GUESS_MIN / 2:
            _guess = None
        return
    if _guess is None:
        _guess = best
    elif best != _guess and ratio[best] - ratio.get(_guess, 0.0) >= GUESS_MARGIN:
        if _guess_rival is None or _guess_rival[0] != best:
            _guess_rival = (best, now)
        elif now - _guess_rival[1] >= GUESS_HOLD:
            _guess, _guess_rival = best, None
    else:
        _guess_rival = None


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


def measure(entry, now, times):
    """Măsurătorile brute ale feței, care nu depind de praguri."""
    hist = entry["hist"]
    mouth = series([(t, x["open"]) for t, x in hist], times)
    if mouth is None:
        return None
    recent = [x["open"] - entry["rest"] for t, x in hist if now - t <= YAWN_TIME]
    # articulația: formele gurii se schimbă în ritmul silabelor
    t_hist = np.fromiter((t for t, _ in hist), float)
    shapes = np.array([x["mouth"] for _, x in hist])
    energy = math.sqrt(sum(band_rms(np.interp(times, t_hist, shapes[:, k]), *BAND) ** 2 for k in range(shapes.shape[1])))
    return {"rhythm_rms": band_rms(mouth, *BAND), "chew_rms": band_rms(mouth, *CHEW), "energy": energy,
            "yawn_margin": min(recent) if len(recent) >= 3 else None, "yaw": hist[-1][1]["yaw"]}


def voice(cam, level, now=None):
    """Nivelul vocii de la microfonul camerei (0..1 peste zgomotul lui de fond), din server."""
    global _voice_on
    now = time.monotonic() if now is None else now
    with _lock:
        _voice[cam] = (now, level)
        if level >= VOICE_ON:
            _voice_on = now


def voice_active(now):
    """True = cineva vorbește (un microfon aude voce); None = nu avem microfoane, nu știm."""
    if not any(now - t < 5 for t, _ in _voice.values()):
        return None
    return now - _voice_on <= VOICE_HOLD


def calibrate(a, now):
    """A (Light-ASD) pe scara acestei săli: tăcut ~0, vorbește clar ~1."""
    _a_hist.append((now, a))
    while _a_hist and now - _a_hist[0][0] > CAL_WINDOW:
        _a_hist.popleft()
    if len(_a_hist) < CAL_MIN:
        return a
    values = np.array([v for _, v in _a_hist])
    lo, hi = np.percentile(values, CAL_LOW), np.percentile(values, CAL_HIGH)
    return float(np.clip((a - lo) / max(CAL_SPREAD, hi - lo), 0.0, 1.0))


def _asd_ok():
    try:
        return asd is not None and asd.available()
    except Exception:
        return False


def probability(raw, a=None):
    """Probabilitatea că fața vorbește, 0..1, din măsurătorile brute și pragurile curente.
    `a` = scorul Light-ASD (0..1) sau None; dacă există, înlocuiește dovada vizuală făcută de mână."""
    if raw is None:
        return 0.0, {}
    rhythm = min(1.0, raw["rhythm_rms"] / RHYTHM_FULL)
    artic = min(1.0, max(0.0, (raw["energy"] - ARTIC_NOISE) / max(1e-6, ARTIC_FULL - ARTIC_NOISE)))
    visual = W_RHYTHM * rhythm + (1 - W_RHYTHM) * artic
    yawn = raw["yawn_margin"] is not None and raw["yawn_margin"] > YAWN_OPEN
    chew = raw["chew_rms"] > 0.3 * RHYTHM_FULL and raw["chew_rms"] > CHEW_RATIO * raw["rhythm_rms"] and artic < 0.3
    if a is not None:
        visual = a
    elif yawn:
        visual = 0.0
    elif chew:
        visual *= 0.3
    front = min(1.0, max(0.0, (FRONT_ZERO - abs(raw["yaw"])) / max(1e-6, FRONT_ZERO - FRONT_OK)))
    return visual * front, {"V": visual, "A": a, "rhythm": rhythm, "artic": artic, "yawn": yawn, "chew": chew, "front": front}


def _mouth(entry, times):
    """Deschiderea gurii pe grilă, fără trend; None dacă nu acoperă fereastra sau gura stă."""
    t = np.fromiter((p[0] for p in entry["hist"]), float)
    if len(t) < 10 or t[0] > times[0] + 0.5 or t[-1] < times[-1] - 0.3:
        return None
    x = np.interp(times, t, np.fromiter((p[1]["open"] for p in entry["hist"]), float))
    x = x - np.polyval(np.polyfit(np.arange(len(x)), x, 1), np.arange(len(x)))
    return x if x.std() > LINK_MOVE else None


def similarity(a, b):
    """Corelația cea mai mare a două guri, cu decalaj de până la LINK_SHIFT."""
    k = int(LINK_SHIFT * RATE)
    return max(float(np.corrcoef(a[k + s:len(a) - k + s], b[k:len(b) - k])[0, 1]) for s in range(-k, k + 1))


def _link(now):
    """Leagă fețele din camere diferite care sunt același om; pune pe fiecare "person" și "owner"."""
    global _linked
    times = np.arange(now - LINK_WINDOW, now, 1 / RATE)
    mouths = {}
    for k, e in _faces.items():
        if now - e["hist"][-1][0] < 0.5 and (m := _mouth(e, times)) is not None:
            mouths[k] = m
    keys = sorted(mouths)
    for i, a in enumerate(keys):
        for b in keys[i + 1:]:
            if a[0] != b[0]:
                old = _pairs.get((a, b), 0.0)
                _pairs[(a, b)] = old + (similarity(mouths[a], mouths[b]) - old) * 0.3
    for pair in [p for p in _pairs if p[0] not in _faces or p[1] not in _faces]:
        del _pairs[pair]
    # cel mult o legătură pe față spre fiecare altă cameră, cele mai sigure întâi
    linked, used = set(), set()
    for (a, b), v in sorted(_pairs.items(), key=lambda kv: -kv[1]):
        if v >= (LINK_OFF if (a, b) in _linked else LINK_ON) and (a, b[0]) not in used and (b, a[0]) not in used:
            linked.add((a, b))
            used |= {(a, b[0]), (b, a[0])}
    _linked = linked
    parent = {k: k for k in _faces}

    def root(k):
        while parent[k] != k:
            k = parent[k]
        return k
    for a, b in _linked:
        parent[root(a)] = root(b)
    groups = {}
    for k in _faces:
        groups.setdefault(root(k), []).append(k)
    wides = wide_cams()
    for members in groups.values():
        close = [k for k in members if k[0] not in wides and now - _faces[k]["hist"][-1][0] < 0.5]
        owner = max(close, key=lambda k: _faces[k]["hist"][-1][1]["size"])[0] if close else None
        person = "%d:%d" % min(members)
        for k in members:
            _faces[k]["person"], _faces[k]["owner"] = person, owner


def hysteresis(state, since, p, now):
    """Starea "vorbește" cu prag de intrare și de ieșire: (stare, de când e candidat/stabil, s-a schimbat?)."""
    want = p >= ON if not state else p >= OFF
    if want == state:
        return state, now, False
    if now - since >= (ON_TIME if want else OFF_TIME):
        return want, now, True
    return state, since, False


def baseline(entry, f):
    """Fața în repaus a fiecărui om (zâmbet, obraji, sprâncene, ochi, maxilar): coboară repede, urcă încet,
    ca o reacție de câteva secunde să nu devină „normalul” lui, dar un om care zâmbește mereu să nu pară că reacționează."""
    base = entry.setdefault("base", {k: f[k] for k in REACT_KEYS})
    for k in REACT_KEYS:
        v, b = f[k], base[k]
        base[k] = b + (v - b) * (BASE_DOWN if v < b else BASE_UP)
    return base


def reaction(hist, now, base=None):
    """0..1 și râsul: zâmbet (și cu gura închisă), râs (zâmbet + gură deschisă / obraji), surpriză
    (sprâncene + ochi mari), dat din cap. Măsurat față de repausul omului; vârful se ține REACT_HOLD s."""
    f = hist[-1][1]
    base = base or {k: 0.0 for k in REACT_KEYS}
    up = lambda k, full: min(1.0, max(0.0, f[k] - base[k]) / full)
    smile, cheek, jaw = up("smile", SMILE_FULL), up("cheek", CHEEK_FULL), up("jaw", JAW_FULL)
    laugh = smile * max(jaw, cheek)                   # râs: zâmbet + gură deschisă sau obraji ridicați
    grin = SMILE_WEIGHT * smile                       # zâmbet larg, chiar cu gura închisă
    surprise = (up("brows", BROWS_FULL) + up("wide", WIDE_FULL)) / 2
    pitch = [x["pitch"] for t, x in hist if now - t <= 1.5]
    nod = min(1.0, float(np.std(np.diff(pitch))) / 3) if len(pitch) > 5 else 0.0
    return min(1.0, max(laugh, grin, surprise, 0.6 * nod)), laugh


def add(cam, stamp, data):
    """Trăsăturile unui cadru (ai/face.features) filmat la `stamp`. Întoarce interesul camerei, 0..1."""
    global _quiet_since, _link_t
    with _lock:
        now = stamp
        seen = []
        asd_on = _asd_ok()
        for f in data["faces"]:
            key = (cam, f["id"])
            entry = _faces.setdefault(key, {"hist": deque(maxlen=RATE * 3 * 2), "state": False, "since": now,
                                            "p": 0.0, "reaction": 0.0})
            crop = f.pop("crop", None)  # 50 KB: nu intră în istoric
            entry["hist"].append((now, f))
            if crop is not None and asd_on:
                asd.add_face(cam, f["id"], now, crop)
            seen.append(f["id"])
        for key in [k for k, e in _faces.items() if now - e["hist"][-1][0] > LOST]:
            del _faces[key]
            if asd_on:
                asd.forget(*key)

        small = [f for f in data["faces"] if f["size"] < WIDE_SIZE]
        cam_state = _cams.setdefault(cam, {"wide_votes": deque(maxlen=int(GUESS_VOTES * 10))})  # ~10 analize/s
        cam_state["wide_votes"].append(len(small) >= 2)
        cam_state.update(t=now, faces=seen, scene=data["scene"],
                         wide_guess=sum(cam_state["wide_votes"]) > len(cam_state["wide_votes"]) / 2)
        _update_guess(now)

        if now - _link_t >= LINK_EVERY:
            _link(now)
            _link_t = now
        wides = wide_cams()
        times = grid(now)
        best_p, best_reaction, mine = 0.0, 0.0, []
        for fid in seen:
            entry = _faces[(cam, fid)]
            # gura în repaus a fiecărui om: coboară imediat, urcă foarte încet (un căscat nu o mută)
            mouth = entry["hist"][-1][1]["open"]
            entry["rest"] = min(mouth, entry.get("rest", mouth) + (mouth - entry.get("rest", mouth)) * 0.002)
            raw = measure(entry, now, times)
            a = asd.score(cam, fid, now) if asd_on else None
            p, detail = probability(raw, None if a is None else calibrate(a, now))
            detail["A_raw"] = a
            if asd_on and a is None:
                try:
                    detail["A_why"] = asd.why(cam, fid, now)
                except Exception as e:
                    detail["A_why"] = str(e)[:80]
            if voice_active(now) is False:
                p *= SILENT_FACTOR
            entry["state"], entry["since"], changed = hysteresis(entry["state"], entry["since"], p, now)
            if changed and entry["state"]:
                entry["onset"] = now - DETECT_LAG  # când a început probabil să vorbească (pentru tăietură)
            entry["p"], entry["detail"], entry["raw"] = p, detail, raw
            react, laugh = reaction(entry["hist"], now, entry.get("base"))
            baseline(entry, entry["hist"][-1][1])  # după măsurare: reacția de acum nu-și mută singură repausul
            # vârful se ține REACT_HOLD s, apoi scade; urcarea e netezită puțin (un cadru ciudat nu e reacție)
            if react >= entry["reaction"]:
                entry["reaction"] += (react - entry["reaction"]) * 0.5
                entry["react_t"] = now
            elif now - entry.get("react_t", now) > REACT_HOLD:
                entry["reaction"] += (react - entry["reaction"]) * 0.15
            entry["laugh"] = max(laugh, entry.get("laugh", 0.0) * (1.0 if now - entry.get("react_t", now) <= REACT_HOLD else 0.85))
            # omul din fundal, filmat mai de aproape de alt prim-plan, contează acolo
            if cam not in wides and entry.get("owner", cam) not in (None, cam):
                continue
            mine.append(entry)
            best_p = max(best_p, max(p, HOLD_SCORE) if entry["state"] else p)
            best_reaction = max(best_reaction, entry["reaction"])
        if cam not in wides:
            if mine:  # ținem minte omul acestui prim-plan, așa cum apare în cadrul larg
                person = max(mine, key=lambda e: e["hist"][-1][1]["size"]).get("person")
                twin = next((k for k, e in _faces.items() if k[0] in wides and person and e.get("person") == person), None)
                if twin:
                    cam_state["twin"] = (twin, now)
            elif "twin" in cam_state and now - cam_state["twin"][1] < KEEP_PERSON and cam_state["twin"][0] in _faces:
                e = _faces[cam_state["twin"][0]]
                best_p = FALLBACK * (max(e["p"], HOLD_SCORE) if e["state"] else e["p"])
        # interesul camerei: cine vorbește înainte de toate; reacția singură nu bate un vorbitor
        cam_state["score"] = max(best_p, REACT_WEIGHT * best_reaction)
        cam_state["reaction"] = best_reaction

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


def reacting(now=None):
    """Camerele pe care omul lor reacționează acum (râde, zâmbește, e surprins), ca regizorul să taie pe reacție."""
    with _lock:
        return frozenset(cam for cam, c in _cams.items() if c.get("reaction", 0.0) > REACTION_ON
                         and (now is None or now - c["t"] <= LOST))


def boring(now=None):
    """Momentele plictisitoare încheiate, plus cel în curs dacă ține deja ≥ BORING: [(început, sfârșit)]."""
    with _lock:
        out = list(_boring)
        if now is not None and _quiet_since is not None and now - _quiet_since >= BORING:
            out.append((_quiet_since + MARGIN, now - MARGIN))
        return out


def snapshot():
    """Starea pentru depanare: fiecare față cu p, starea, L, S, V, reacție și măsurătorile brute."""
    r = lambda v: round(v, 3) if isinstance(v, float) else v
    with _lock:
        out = {}
        for (cam, fid), e in _faces.items():
            f = e["hist"][-1][1]
            out[f"{cam}:{fid}"] = {"cam": cam, "id": fid, "size": r(f["size"]), "x": r(f["x"]), "p": r(e["p"]),
                                   "speaking": e["state"], "reaction": r(e["reaction"]), "laugh": r(e.get("laugh", 0.0)),
                                   "blink": r(f["blink"]), "yaw": r(f["yaw"]),
                                   "face_now": {k: r(f[k]) for k in REACT_KEYS},
                                   "face_rest": {k: r(v) for k, v in e.get("base", {}).items()},
                                   "person": e.get("person"), "A": e.get("detail", {}).get("A"), "owner": e.get("owner"),
                                   **{k: r(v) for k, v in e.get("detail", {}).items()},
                                   "raw": {k: r(v) for k, v in (e.get("raw") or {}).items()}}
        return out


def reset():
    global _wide, _quiet_since, _linked, _link_t
    with _lock:
        for d in (_faces, _cams, _pairs):
            d.clear()
        _boring.clear()
        if _asd_ok():
            asd.reset()
        _wide, _quiet_since, _linked, _link_t = None, None, set(), -math.inf
        global _guess, _guess_rival
        _guess, _guess_rival = None, None
        _a_hist.clear()
        _voice.clear()
        global _voice_on
        _voice_on = -math.inf


if __name__ == "__main__":
    rng = np.random.default_rng(1)

    def face(fid, mouth, x=0.5, size=0.5, yaw=0.0, smile=0.0, jaw=None, shapes=None):
        return {"id": fid, "x": x, "y": 0.5, "size": size, "open": mouth, "jaw": mouth if jaw is None else jaw,
                "mouth": shapes if shapes is not None else [mouth * 0.5] * 13, "smile": smile, "cheek": 0.0,
                "brows": 0.0, "wide": 0.0, "blink": 0.0, "yaw": yaw, "pitch": 0.0, "gaze_x": 0.0, "gaze_y": 0.0}

    def talk(t, hz=4.5):
        return 0.15 + 0.12 * max(0.0, math.sin(2 * math.pi * hz * t)) + 0.01 * rng.standard_normal()

    def run(seconds, frame, fps=25, start=0.0):
        for i in range(int(seconds * fps)):
            t = start + i / fps
            for cam, faces in frame(t).items():
                add(cam, t, {"faces": faces, "scene": 0.0})
        return start + seconds

    # 1) vorbește omul din cam 1 (gura în ritmul silabelor), cel din cam 2 tace
    reset()
    set_wide(4)
    run(4, lambda t: {1: [face(1, talk(t), shapes=[talk(t)] * 13)], 2: [face(2, 0.12 + 0.005 * rng.standard_normal())]})
    s = snapshot()
    assert s["1:1"]["speaking"] and not s["2:2"]["speaking"], s
    assert s["1:1"]["V"] > s["2:2"]["V"] and score(1) > score(2) + 0.3, s

    # 2) căscat (gură deschisă mult, lin) și mestecat (1,5 Hz, fără articulație): nu vorbesc
    reset()
    yawn = lambda t: 0.1 + 0.6 * min(1.0, t / 0.4) if t < 3 else 0.1
    chew = lambda t: 0.15 + 0.1 * math.sin(2 * math.pi * 1.5 * t)
    run(3, lambda t: {1: [face(1, yawn(t))], 2: [face(2, chew(t), shapes=[0.1] * 13)]})
    s = snapshot()
    assert not s["1:1"]["speaking"] and s["1:1"]["yawn"], s
    assert not s["2:2"]["speaking"] and s["2:2"]["p"] < ON, s

    # 3) fără sunet, doar imaginea: vorbirea tot se vede; cu capul întors 70° nu mai contează
    reset()
    run(3, lambda t: {1: [face(1, talk(t), shapes=[talk(t)] * 13)], 2: [face(2, talk(t), yaw=70)]})
    s = snapshot()
    assert s["1:1"]["speaking"] and not s["2:2"]["speaking"], s

    # 5) cadrul larg ghicit: 3 fețe mici; plictisitor după 5 s de nimic, cu 0,5 s păstrate la capete
    reset()
    end = run(1, lambda t: {3: [face(i, 0.1, x=i / 4, size=0.15) for i in (1, 2, 3)]})
    assert wide_cams() == {3}
    end = run(7, lambda t: {3: [face(i, 0.1, x=i / 4, size=0.15) for i in (1, 2, 3)]}, start=end)
    end = run(3, lambda t: {3: [face(1, talk(t), x=0.25, size=0.15, shapes=[talk(t)] * 13),
                                face(2, 0.1, x=0.5, size=0.15), face(3, 0.1, x=0.75, size=0.15)]}, start=end)
    (b0, b1), = boring()
    assert b0 < 1.0 and 6.5 < b1 < 8.5, boring()

    # 5b) ghicitul largului e stabil: cam 3 e larg; cam 1 prinde și ea uneori 2 fețe mici, dar nu-l fură;
    #     doar dacă cam 1 devine clar mai largă de peste 10 s
    reset()
    group = lambda: [face(i, 0.1, x=i / 4, size=0.15) for i in (1, 2, 3)]
    end = run(5, lambda t: {3: group(), 1: group() if int(t * 2) % 3 == 0 else [face(9, 0.1, size=0.5)]})
    assert wide_cams() == {3}, wide_cams()
    end = run(5, lambda t: {3: group(), 1: group()}, start=end)       # amândouă par largi: rămâne cam 3
    assert wide_cams() == {3}, wide_cams()
    end = run(25, lambda t: {3: [face(9, 0.1, size=0.5)], 1: group()}, start=end)  # cam 3 a devenit prim-plan
    assert wide_cams() == {1}, wide_cams()

    # 6) legarea: A în cam 1 și mic în cadrul larg (cam 4), B în cam 2 și mic în cam 4; fețele mici au mai mult zgomot
    #    (open e raportat la față, deci aceeași amplitudine).
    #    A apare și în fundalul cam 2. Vorbesc pe rând, apoi deodată: nu se amestecă.
    reset()
    set_wide(4)
    noise = lambda: 0.008 * rng.standard_normal()
    quiet = lambda: 0.12 + 0.004 * rng.standard_normal()

    def studio(a, b, cam1=True):
        ma, mb = a, b
        shots = {2: [face(2, mb + noise(), size=0.5), face(3, ma + noise(), x=0.8, size=0.12)],
                 4: [face(1, ma + 2 * noise(), x=0.3, size=0.15), face(2, mb + 2 * noise(), x=0.7, size=0.15)]}
        shots[1] = [face(1, ma + noise(), size=0.5)] if cam1 else []  # cam 1 trimite cadre, dar fără față
        return shots
    end = run(4, lambda t: studio(talk(t - 0.1, 4.5), quiet()))
    s = snapshot()
    assert s["1:1"]["person"] == s["4:1"]["person"] == s["2:3"]["person"], s
    assert s["2:2"]["person"] != s["1:1"]["person"], s
    assert score(1) > 0.5 and score(2) < 0.3, (score(1), score(2))  # A din fundalul cam 2 nu contează acolo
    end = run(4, lambda t: studio(quiet(), talk(t, 3.3)), start=end)
    end = run(4, lambda t: studio(talk(t, 4.5), talk(t + 0.37, 3.7)), start=end)
    s = snapshot()
    assert s["2:2"]["person"] == s["4:2"]["person"] != s["1:1"]["person"] == s["4:1"]["person"], s
    assert score(1) > 0.5 and score(2) > 0.5, (score(1), score(2))
    # 7) cam 1 pierde fața, A vorbește în continuare în cadrul larg: cam 1 ia scorul lui
    end = run(3, lambda t: studio(talk(t, 4.5), quiet(), cam1=False), start=end)
    assert score(1) > 0.4, score(1)
    # 9) reacții, față de repausul fiecărui om
    reset()
    calm = lambda fid, **k: face(fid, quiet(), **k)
    end = run(5, lambda t: {1: [calm(1)], 2: [calm(2, smile=0.5)]})          # cam 2: om care zâmbește mereu
    assert score(1) < 0.2 and score(2) < 0.2, (score(1), score(2))           # zâmbetul lui obișnuit nu e reacție
    end = run(0.8, lambda t: {1: [calm(1, smile=0.6)], 2: [calm(2, smile=0.5)]}, start=end)  # zâmbet, gura închisă
    s = snapshot()
    assert s["1:1"]["reaction"] > REACTION_ON and score(1) >= 0.3 and score(2) < 0.2, (s["1:1"], score(1), score(2))
    end = run(1.2, lambda t: {1: [calm(1)], 2: [calm(2, smile=0.5)]}, start=end)   # s-a terminat, dar se ține
    assert score(1) >= 0.3, score(1)
    end = run(3, lambda t: {1: [calm(1)], 2: [calm(2, smile=0.5)]}, start=end)     # apoi se stinge
    assert score(1) < 0.2, score(1)
    surprised = face(1, quiet())
    surprised.update(brows=0.35, wide=0.4)
    end = run(0.8, lambda t: {1: [dict(surprised)], 2: [calm(2, smile=0.5)]}, start=end)
    assert score(1) >= 0.3, score(1)
    # râsul (zâmbet + gură deschisă) contează la râsul de grup
    end = run(0.8, lambda t: {1: [face(1, 0.4, smile=0.7, jaw=0.4)], 2: [calm(2, smile=0.5)]}, start=end)
    assert snapshot()["1:1"]["laugh"] > 0.4, snapshot()["1:1"]

    # 8) cu ASD: scorul modelului decide, nu gura (aceeași mișcare a gurii la ambele fețe)
    class Fake:
        available = staticmethod(lambda: True)
        score = staticmethod(lambda cam, fid, now, window=1.0: 0.9 if fid == 1 else 0.05)
        add_face = forget = reset = staticmethod(lambda *a, **k: None)
    real, asd = asd, Fake
    try:
        reset()
        run(3, lambda t: {1: [face(1, talk(t), shapes=[talk(t)] * 13)], 2: [face(2, talk(t), shapes=[talk(t)] * 13)]})
        s = snapshot()
        assert s["1:1"]["speaking"] and not s["2:2"]["speaking"] and s["1:1"]["A_raw"] == 0.9, s  # A = calibrat
    finally:
        asd = real
        reset()
    print("ok")

"""Regizorul cu buffer: alege camera cu LAG secunde în urmă, văzând ce urmează (Viterbi cu întârziere fixă).

Aceeași logică pentru live (LAG = 5 s acum, 1-2 min la final) și pentru export (tot filmul, refine).
Fiecare pas de DT secunde primește un câștig pe cameră; o tăietură costă CUT. Se caută drumul cu
câștigul total cel mai mare, cu reguli „moi” (EditIQ 2025, Hu & Huang 2024) în loc de if-uri:
  - prim-planul celui care vorbește; tăietura vine puțin ÎNAINTE să înceapă să vorbească (SHIFT);
  - cadru minim MIN_SHOT; prim-plan peste MAX_SHOT devine tot mai scump (respirație pe larg / reacție);
  - larg: doi vorbesc deodată, râs de grup, liniște de peste QUIET s, început și sfârșit.
Interfața e cea din montage.Editor / montage.refine, ca serverul să schimbe doar importul.
Test: python3 -m ai.edit
"""
import math
from collections import deque

import numpy as np

try:
    from ai import scene
except ImportError:  # fără numpy/scene: merge, doar fără râsul de grup
    scene = None

LAG = 5.0           # secunde: live-ul arată cu atât în urmă, deciziile văd atât în viitor
DT = 0.1            # pasul deciziilor (serverul apelează step la 0,1 s)
MIN_SHOT = 2.0      # niciun cadru mai scurt
MAX_SHOT = 10.0     # prim-plan mai lung de atât începe să coste
LONG_RAMP = 0.6     # cât crește costul pe fiecare secundă peste MAX_SHOT
CUT = 0.5           # costul unei tăieturi (câștig·secunde): replicile scurte nu merită tăiate
SHIFT = (scene.DETECT_LAG if scene else 1.1) + 0.2  # vorbirea e confirmată târziu; tăiem ~0,2 s înainte de ea
TALKING = 0.5       # scor peste atât = vorbește (ca montage.TALKING_FACE)
ACTIVE = 0.3        # scor peste atât = se întâmplă ceva pe cameră (ca director.MIN_SCORE)
QUIET = 4.0         # după atâta liniște (nimeni nu vorbește și nu reacționează pe prim-planuri), larg
WIDE_BASE, WIDE_QUIET = 0.15, 0.3   # larg: câștig de bază + cât crește în liniște (era 0,2 + 0,35 după 3 s:
                                    # în sală stătea prea mult pe larg; un prim-plan cu ceva activ (≥ 0,3) îl bate)
WIDE_TWO, WIDE_LAUGH = 1.0, 0.6     # larg: bonus când vorbesc doi / râd cel puțin doi
OPENING = 3.0       # secunde de larg la început (și la sfârșit, în export)
LAUGH = 0.4         # râs peste atât (ai/scene.py) contează la râsul de grup
REACT_BONUS = 0.35  # cât în plus primește prim-planul cu o reacție (scene.reacting) când nu vorbește nimeni:
                    # dus-întors înseamnă 2 tăieturi (2·CUT), deci o reacție de ~2,5 s trebuie să le acopere
NEG = -1e9


def rewards(sample, cams, wide, quiet, since_start, until_end=None):
    """Câștigul fiecărei camere la un pas. sample = (scoruri, câți vorbesc, câți râd, camere cu reacție)."""
    scores, talking, laughing, reacting = sample
    out = np.array([scores.get(c, 0.0) or 0.0 for c in cams], dtype=float)
    if not talking:
        for i, c in enumerate(cams):
            if c in reacting and c != wide:
                out[i] += REACT_BONUS
    if wide in cams:
        r = WIDE_BASE + WIDE_QUIET * min(1.0, quiet / QUIET)
        r += WIDE_TWO * (talking >= 2) + WIDE_LAUGH * (laughing >= 2)
        if since_start < OPENING or (until_end is not None and until_end < OPENING):
            r += 0.6
        out[cams.index(wide)] = r
    return out


def active(sample, wide):
    """Se întâmplă ceva pe un prim-plan: scor ≥ ACTIVE sau o reacție (altfel crește liniștea și vine largul)."""
    scores, _, _, reacting = sample
    return max([v or 0.0 for c, v in scores.items() if c != wide] or [0.0]) >= ACTIVE or bool(reacting - {wide})


def viterbi(steps, cams, wide, start=None, t0=0.0, total=None):
    """Drumul cel mai bun pe pașii dați. start = (cameră, durată în pași) impusă la primul pas, sau liber.

    Starea = (cameră, de câți pași e pe ea), ca să putem cere cadrul minim și să scumpim prim-planul lung.
    """
    n_cams, cap = len(cams), int(round((MAX_SHOT + 5) / DT))
    min_d = int(round(MIN_SHOT / DT))
    long_pen = np.zeros((n_cams, cap + 1))
    over = np.maximum(0.0, np.arange(cap + 1) * DT - MAX_SHOT)
    for i, c in enumerate(cams):
        if c != wide:
            long_pen[i] = LONG_RAMP * over * DT
    delta = np.full((n_cams, cap + 1), NEG)
    if start is not None and start[0] in cams:
        delta[cams.index(start[0]), min(start[1], cap)] = 0.0
    else:
        delta[:, 0] = 0.0
    back, quiet, last_active = [], 0.0, None
    for k, (t, sample, future) in enumerate(steps):
        if active(sample, wide):
            last_active = t
        quiet = t - last_active if last_active is not None else t - t0
        r = rewards(future, cams, wide, quiet, t - t0, None if total is None else total - t)
        new = np.full_like(delta, NEG)
        from_d = np.zeros(delta.shape, dtype=np.int32)    # de unde vine fiecare stare: durată
        from_c = np.tile(np.arange(n_cams)[:, None], (1, cap + 1)).astype(np.int32)
        # rămâi pe aceeași cameră: durata crește (plafonată)
        new[:, 1:] = delta[:, :-1]
        from_d[:, 1:] = np.arange(cap)
        better = delta[:, cap] > new[:, cap]
        new[better, cap] = delta[better, cap]
        from_d[better, cap] = cap
        # treci pe altă cameră: doar după cadrul minim, cu costul tăieturii
        if n_cams > 1:
            ok = delta[:, min_d:]
            best_d = ok.argmax(1) + min_d
            best_v = ok.max(1)
            order = np.argsort(-best_v)
            for j in range(n_cams):
                src = order[0] if order[0] != j else order[1]
                value = best_v[src] - CUT
                if value > new[j, 0]:
                    new[j, 0], from_c[j, 0], from_d[j, 0] = value, src, best_d[src]
        new += r[:, None] * DT - long_pen  # câștigul e pe secundă, pasul durează DT
        delta = new
        back.append((from_c, from_d))
    if not back:
        return []
    c, d = np.unravel_index(int(delta.argmax()), delta.shape)
    path = []
    for from_c, from_d in reversed(back):
        path.append((cams[c], int(d)))
        c, d = from_c[c, d], from_d[c, d]
    return path[::-1]


def counts(scores, wide):
    """Câți vorbesc (scor ≥ TALKING, fără cadrul larg), câți râd și pe ce camere e o reacție (din ai/scene.py)."""
    talking = sum((v or 0.0) >= TALKING for c, v in scores.items() if c != wide)
    if not scene:
        return talking, 0, frozenset()
    with scene._lock:  # același om în prim-plan și în cadrul larg râde o singură dată
        laughing = len({e.get("person", k) for k, e in scene._faces.items() if e.get("laugh", 0.0) > LAUGH})
    return talking, laughing, scene.reacting() & set(scores)


class Editor:
    """Ca montage.Editor, dar step() întoarce camera pentru momentul now - LAG (cadrul afișat acum)."""

    def __init__(self, lag=LAG):
        self.lag = lag
        self.samples = deque()   # (t, (scoruri, vorbesc, râd, camere cu reacție))
        self.committed = None    # (t, cameră, durată în pași) ultima decizie fixată
        self.t0 = None
        self.current = None
        self.plan = []           # [(t, cameră, durată în pași)] ce plănuiește pentru LAG secundele care urmează

    def step(self, scores, faces, wide, now):
        if not scores:
            self.samples.clear()
            self.committed, self.current = None, None
            return None
        if self.t0 is None:
            self.t0 = now
        self.samples.append((now, (dict(scores), *counts(scores, wide))))
        cams = sorted(scores, key=lambda c: (c == wide, c))
        if self.committed and self.committed[1] not in scores:
            self.committed = None  # camera fixată a dispărut: o luăm de la capăt
        while self.samples and self.samples[0][0] < now - self.lag - MAX_SHOT - 5:
            self.samples.popleft()
        # pașii de decis: după ultima decizie fixată; fiecare vede scorurile de peste SHIFT secunde
        todo = [s for s in self.samples if self.committed is None or s[0] > self.committed[0]]
        times = [s[0] for s in todo]
        steps = []
        for i, (t, sample) in enumerate(todo):
            j = i
            while j + 1 < len(todo) and times[j + 1] <= t + SHIFT:
                j += 1
            steps.append((t, sample, todo[j][1]))
        start = (self.committed[1], self.committed[2]) if self.committed else None
        path = viterbi(steps, cams, wide, start, self.t0)
        self.wide = wide
        self.plan = []
        for (t, _, _), (cam, d) in zip(steps, path):
            if t <= now - self.lag:
                self.committed = (t, cam, d)
            else:
                self.plan.append((t, cam, d))
        if self.committed:
            self.current = self.committed[1]
        elif self.current not in scores:
            self.current = max(scores, key=lambda c: scores[c] or 0.0)  # primele LAG secunde: cel mai bun acum
        return self.current

    # --- explicații pentru pagina /regie: același calcul, spus în cuvinte ---

    def _sample(self, t):
        """Scorurile cele mai apropiate de momentul t (dinainte)."""
        best = None
        for when, sample in self.samples:
            if when > t:
                break
            best = sample
        return best or ({}, 0, 0, frozenset())

    def _quiet(self, t):
        """De câte secunde nu e nimic activ pe prim-planuri, la momentul t."""
        last = None
        for when, sample in self.samples:
            if when > t:
                break
            if active(sample, getattr(self, "wide", None)):
                last = when
        start = self.samples[0][0] if self.samples else t
        return t - (last if last is not None else start)

    def why(self, cam, t, steps_on):
        """De ce e `cam` aleasă la momentul t, după `steps_on` pași pe ea: {"rule": cheie, "text": propoziție}."""
        wide = getattr(self, "wide", None)
        scores, *_ = self._sample(t)
        ahead, talking, laughing, reacting = self._sample(t + SHIFT)
        on = steps_on * DT
        if cam == wide:
            if talking >= 2:
                return {"rule": "doi", "text": "vorbesc doi deodată, se văd amândoi pe cadrul larg"}
            if laughing >= 2:
                return {"rule": "rad", "text": "râd mai mulți, cadrul larg prinde reacția"}
            if self.t0 is not None and t - self.t0 < OPENING:
                return {"rule": "inceput", "text": "începutul: întâi toată lumea, pe cadrul larg"}
            quiet = self._quiet(t)
            if quiet >= 1.0:
                return {"rule": "liniste", "text": f"nu vorbește nimeni de {quiet:.0f} s, cadrul larg"}
            return {"rule": "liniste", "text": "nimeni nu vorbește clar, cadrul larg"}
        now_v, ahead_v = scores.get(cam) or 0.0, ahead.get(cam) or 0.0
        if on > MAX_SHOT:
            return {"rule": "lung", "text": f"CAM {cam} e de {on:.0f} s pe ecran, caută o schimbare"}
        if now_v >= TALKING:
            return {"rule": "vorbeste", "text": f"pe CAM {cam} vorbește cineva (scor {now_v:.2f})"}
        if ahead_v >= TALKING:
            return {"rule": "incepe", "text": f"pe CAM {cam} începe să vorbească: taie puțin înainte"}
        if cam in reacting and not talking:
            return {"rule": "reactie", "text": f"pe CAM {cam} cineva reacționează (râde, zâmbește, e surprins)"}
        if on < MIN_SHOT:
            return {"rule": "minim", "text": f"rămâne pe CAM {cam}: un cadru ține cel puțin {MIN_SHOT:.0f} s"}
        return {"rule": "activ", "text": f"CAM {cam} e cea mai activă acum (scor {max(now_v, ahead_v):.2f})"}

    def upcoming(self):
        """Prima schimbare plănuită după cadrul din emisie: (moment, cameră, motiv) sau None."""
        current = self.committed[1] if self.committed else self.current
        for t, cam, d in self.plan:
            if cam != current:
                return t, cam, self.why(cam, t, int(round(MIN_SHOT / DT)))  # motivul schimbării, nu „cadru minim”
        return None


def refine(log, fps):
    """Ca montage.refine: log[i] = (scoruri, fețe, larg) la cadrul i. Întoarce tăieturile [(cadru, cameră)].

    Exportul: același Viterbi, dar pe tot filmul dintr-o dată (vede tot viitorul).
    """
    if not log:
        return []
    every = max(1, int(round(fps * DT)))
    picked = list(range(0, len(log), every))
    total = (len(log) - 1) / fps
    cams = sorted({c for scores, _, _ in log for c in scores})
    cuts, start = [], 0
    # pe bucăți în care setul de camere și cadrul larg rămân aceleași
    while start < len(picked):
        i0 = picked[start]
        key = (set(log[i0][0]), log[i0][2])
        end = start
        while end + 1 < len(picked) and (set(log[picked[end + 1]][0]), log[picked[end + 1]][2]) == key:
            end += 1
        wide = key[1]
        cams = sorted(key[0], key=lambda c: (c == wide, c))
        idx = picked[start:end + 1]
        samples = [(i / fps, (log[i][0], sum((v or 0.0) >= TALKING for c, v in log[i][0].items() if c != wide), 0,
                              frozenset())) for i in idx]
        shift = int(round(SHIFT / DT))
        steps = [(t, s, samples[min(k + shift, len(samples) - 1)][1]) for k, (t, s) in enumerate(samples)]
        path = viterbi(steps, cams, wide, None, samples[0][0], total) if cams else []
        for i, (cam, _) in zip(idx, path):
            if not cuts or cuts[-1][1] != cam:
                cuts.append((i, cam))
        start = end + 1
    return cuts


if __name__ == "__main__":
    import time

    WIDE = 4

    def detected(talks, t):
        """Scorurile cum le dă scene: vorbirea e confirmată cu DETECT_LAG întârziere, ține ~0,7 s după."""
        lag = scene.DETECT_LAG if scene else 1.1
        out = {c: 0.1 for c in (1, 2, 3)}
        for cam, a, b in talks:
            if a + lag <= t < b + 0.7:
                out[cam] = 0.8
        out[WIDE] = 0.1
        return out

    def live(talks, seconds):
        """Rulează Editor ca serverul (la 0,1 s) și întoarce [(momentul afișat, camera)]."""
        e, shown = Editor(), []
        for k in range(int(seconds / DT)):
            now = k * DT
            cam = e.step(detected(talks, now), {}, WIDE, now)
            if now >= LAG:
                shown.append((round(now - LAG, 1), cam))
        return shown

    def cam_at(shown, t):
        return min(shown, key=lambda x: abs(x[0] - t))[1]

    def cut_times(shown):
        return [(t, c) for (t, c), (_, p) in zip(shown[1:], shown) if c != p]

    # 1) replici alternative: tăietura vine puțin înainte să înceapă al doilea (la ~8 s)
    shown = live([(1, 3, 8), (2, 8, 16), (1, 16, 24)], 30)
    cuts = cut_times(shown)
    to2 = [t for t, c in cuts if c == 2]
    assert to2 and 7.3 <= to2[0] <= 8.05, cuts
    assert cam_at(shown, 12) == 2 and cam_at(shown, 20) == 1, cuts
    # 2) un „mhm” de 0,5 s nu produce tăietură
    shown = live([(1, 3, 20), (2, 10, 10.5)], 25)
    assert all(c != 2 for _, c in shown), cut_times(shown)
    # 3) doi vorbesc deodată: larg
    shown = live([(1, 3, 15), (2, 8, 15)], 20)
    assert cam_at(shown, 11) == WIDE, cut_times(shown)
    # 4) liniște lungă: larg; și la început, larg
    shown = live([(1, 4, 8)], 20)
    assert cam_at(shown, 1) == WIDE and cam_at(shown, 6) == 1 and cam_at(shown, 15) == WIDE, cut_times(shown)
    # 5) monolog lung: o respirație după ~10 s, apoi înapoi; niciun cadru sub MIN_SHOT
    shown = live([(1, 3, 40)], 45)
    cams_seq = [c for _, c in shown if 4 < _ < 38]
    assert WIDE in cams_seq and cam_at(shown, 37) == 1, cut_times(shown)
    times = [t for t, _ in cut_times(shown)]
    assert all(b - a >= MIN_SHOT - 0.05 for a, b in zip(times, times[1:])), times
    # 5b) după replică, fețele rămân în cadru dar nimeni nu face nimic (scor 0,25 < ACTIVE): larg în ~2-3 s
    def idle(talks, reacts, t):
        out = detected(talks, t)
        for c in (1, 2, 3):
            out[c] = max(out[c], 0.25)
        for cam, a, b in reacts:
            if a <= t < b:
                out[cam] = max(out[cam], 0.3)   # reacție medie (scene: REACT_WEIGHT 0,45 · reacție 0,67)
        return out

    def live_with(talks, reacts, seconds):
        """Ca live, cu fețe nemișcate în cadru și reacții anunțate prin scene.reacting (ca în server)."""
        e, shown, real = Editor(), [], scene.reacting
        try:
            for k in range(int(seconds / DT)):
                now = k * DT
                scene.reacting = lambda now=None, t=now: frozenset(c for c, a, b in reacts if a <= t < b)
                cam = e.step(idle(talks, reacts, now), {}, WIDE, now)
                if now >= LAG:
                    shown.append((round(now - LAG, 1), cam))
        finally:
            scene.reacting = real
        return shown
    shown = live_with([(1, 3, 10)], [], 25)
    assert cam_at(shown, 8) == 1 and cam_at(shown, 13.5) == WIDE, cut_times(shown)
    # 5c) în liniște, cineva râde ~2,5 s (cu ținerea vârfului) pe cam 2: tăiem pe el, apoi înapoi pe larg
    shown = live_with([(1, 3, 8)], [(2, 15, 17.5)], 30)
    assert cam_at(shown, 13) == WIDE and cam_at(shown, 16) == 2 and cam_at(shown, 24) == WIDE, cut_times(shown)
    # 5d) cineva reacționează în timp ce altul vorbește de puțin timp: rămânem pe vorbitor
    #     (după MAX_SHOT, o reacție e o „respirație” bună, deci acolo tăietura e voită)
    shown = live_with([(1, 3, 20)], [(2, 6, 8.5)], 25)
    assert all(c != 2 for t, c in shown if 5 < t < 10), cut_times(shown)

    # 6) export: același rezultat pe tot filmul, cu tăieturi în cadre
    log = [(detected([(1, 3, 8), (2, 8, 16)], i / 30), {}, WIDE) for i in range(30 * 20)]
    cuts = refine(log, 30)
    assert [c for _, c in cuts][:3] == [WIDE, 1, 2] and 7.3 * 30 <= cuts[2][0] <= 8.05 * 30, cuts
    # 7) destul de rapid pentru 10 pași pe secundă
    e, start = Editor(), time.perf_counter()
    for k in range(600):
        e.step(detected([(1, 3, 30), (2, 30, 60)], k * DT), {}, WIDE, k * DT)
    per = (time.perf_counter() - start) / 600 * 1000
    assert per < 20, per
    print(f"ok ({per:.1f} ms/pas)")

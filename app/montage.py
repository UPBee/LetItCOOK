"""Regizorul de montaj: aceleași reguli live și la rafinarea de după filmare.

Merge cu oricâte camere. Una poate fi "largă" (cu toți în cadru).
Test: python3 montage.py
"""
from ai.director import HOLD, MARGIN, MIN_SCORE  # pragurile rămân într-un singur loc

QUIET = 3.0         # după atâta liniște trecem pe cadrul larg
LONG = 12.0         # prim-plan prea lung: o respirație pe cadrul larg
BREATHER = 3.0
TALKING_FACE = 0.5  # două peste atât = vorbesc deodată (fără vorbire, ai/face.py dă cel mult 0,45)
SMOOTH = 0.5        # rafinare: media pe ±0,5 s, adică regia "vede" și puțin în viitor
MIN_SHOT = 2.0      # rafinare: fără cadre mai scurte de atât


class Editor:
    def __init__(self):
        self.current = None
        self.since = 0.0
        self.quiet_since = None
        self.breathing = False

    def step(self, scores, faces, wide, now):
        """scores = {camera: 0..1} pentru camerele active. Întoarce camera de pus pe ecran."""
        if not scores:
            self.current = None
            return None
        close = {c: s for c, s in scores.items() if c != wide} or scores
        best = max(close, key=close.get)
        talking = [c for c in close if close[c] >= MIN_SCORE]
        self.quiet_since = None if talking else (now if self.quiet_since is None else self.quiet_since)
        keep = self.current if self.current in close else None
        # nu sărim între doi care vorbesc la fel de tare
        if keep is not None and (close[best] < MIN_SCORE or close[best] < close[keep] + MARGIN):
            best = keep

        want, breathing = best, False
        if wide in scores:
            if sum((faces.get(c) or 0) >= TALKING_FACE for c in talking) >= 2:
                want = wide
            elif not talking:
                quiet_long = self.current is None or now - self.quiet_since >= QUIET
                want = wide if quiet_long else self.current
            elif self.breathing and now - self.since < BREATHER:
                want, breathing = wide, True
            elif self.current == best and now - self.since >= LONG:
                want, breathing = wide, True

        if self.current not in scores or (want != self.current and now - self.since >= HOLD):
            self.current, self.since = want, now
        self.breathing = breathing and self.current == wide
        return self.current


def refine(log, fps):
    """log[i] = (scores, faces, wide) la cadrul i. Întoarce tăieturile [(cadru, camera)].

    Spre deosebire de live, are tot filmul: netezește în ambele direcții (taie puțin înainte
    de replică, nu după) și scoate cadrele prea scurte.
    """
    half = int(SMOOTH * fps)
    editor, picks = Editor(), []
    for i, (scores, faces, wide) in enumerate(log):
        around = log[max(0, i - half):i + half + 1]
        smooth = {}
        for cam in scores:
            values = [s[cam] for s, _, _ in around if cam in s]
            smooth[cam] = sum(values) / len(values)
        picks.append(editor.step(smooth, faces, wide, i / fps))

    cuts = []
    for i, cam in enumerate(picks):
        if cam is not None and (not cuts or cuts[-1][1] != cam):
            cuts.append((i, cam))

    merged = []
    for n, (start, cam) in enumerate(cuts):
        end = cuts[n + 1][0] if n + 1 < len(cuts) else len(log)
        # cadrul scurt e înghițit de cel dinainte, dacă acea cameră există pe toată durata lui
        if merged and end - start < MIN_SHOT * fps and all(merged[-1][1] in log[i][0] for i in range(start, end)):
            continue
        if not merged or merged[-1][1] != cam:
            merged.append((start, cam))
    return merged


if __name__ == "__main__":
    e = Editor()
    assert e.step({1: 0.0, 2: 0.0, 4: 0.0}, {}, 4, 0.0) == 4                  # deschidem larg
    assert e.step({1: 0.8, 2: 0.0, 4: 0.0}, {}, 4, 2.0) == 1                  # vorbește 1
    assert e.step({1: 0.8, 2: 0.0, 4: 0.0}, {}, 4, 14.5) == 4                 # respirație
    assert e.step({1: 0.8, 2: 0.0, 4: 0.0}, {}, 4, 16.0) == 4
    assert e.step({1: 0.8, 2: 0.0, 4: 0.0}, {}, 4, 18.0) == 1                 # înapoi
    assert e.step({1: 0.8, 2: 0.8, 4: 0.0}, {1: 0.9, 2: 0.9}, 4, 20.0) == 4   # amândoi
    assert Editor().step({7: 0.0, 9: 0.9}, {}, None, 0.0) == 9                # fără cadru larg
    many = {c: 0.0 for c in range(1, 41)} | {33: 0.9}
    assert Editor().step(many, {}, None, 0.0) == 33                           # 40 de camere

    log = ([({1: 0.9, 2: 0.0}, {}, None)] * 40 + [({1: 0.0, 2: 0.9}, {}, None)] * 5
           + [({1: 0.9, 2: 0.0}, {}, None)] * 40)
    assert [c for _, c in refine(log, 10)] == [1]                             # tresărirea dispare
    log = [({1: 0.9, 2: 0.0}, {}, None)] * 40 + [({1: 0.0, 2: 0.9}, {}, None)] * 40
    (_, first), (at, second) = refine(log, 10)
    assert (first, second) == (1, 2) and 36 <= at <= 41                       # tăietură la replică
    print("ok")

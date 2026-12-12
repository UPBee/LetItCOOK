"""Vocea fiecărei camere și scorul final (față + platou înainte de voce).

Decizia de montaj e în montage.py; de aici ia doar pragurile.
Test: python3 -m ai.director
"""
import math
import time
from collections import deque

from ai import scene

HOLD = 1.5        # secunde minime pe o cameră, ca imaginea să nu sară
MIN_SCORE = 0.3   # sub atât considerăm că pe cameră nu se întâmplă nimic (fața nemișcată dă cel mult 0.25)
MARGIN = 0.1      # cât trebuie să fie mai bună altă cameră ca să preia

FACE_WEIGHT = 0.75  # imaginea (fețe, reacții, mișcare în platou) contează primul
NO_MIC = 5.0        # secunde fără sunet după care microfonul nu mai contează
FLOOR_FRAMES = 120  # ~10-15 s de istoric pentru zgomotul de fond

_levels = {}   # cam -> ultimele niveluri reale (> 0)
_smooth = {}   # cam -> voce netezită
_heard = {}    # cam -> momentul ultimului nivel > 0


def loudness(cam, level):
    """level = RMS 0..1 de la telefon. Întoarce 0..1 peste zgomotul de fond al lui."""
    old = _smooth.get(cam, 0.0)
    if level <= 0:  # microfon oprit sau încă nepornit: nu e "liniște", nu atinge fondul
        _smooth[cam] = old * 0.85
        return _smooth[cam]
    _heard[cam] = time.monotonic()
    levels = _levels.setdefault(cam, deque(maxlen=FLOOR_FRAMES))
    levels.append(max(level, 1e-4))
    # fondul = cele mai liniștite 10% din ultimele secunde: se reface singur, oricum a pornit
    floor = sorted(levels)[len(levels) // 10]
    raw = min(1.0, max(0.0, (20 * math.log10(levels[-1] / floor) - 6) / 24))
    # urcă repede, coboară încet, ca pauzele dintre cuvinte să nu conteze
    _smooth[cam] = old + (raw - old) * (0.5 if raw > old else 0.15)
    scene.add_audio(cam, _heard[cam], level, _smooth[cam])
    return _smooth[cam]


def combine(cam, voice, face):
    """Scorul camerei, 0..1. face = cât de interesant e cadrul (ai/face.py), None dacă nu rulează."""
    detailed = scene.score(cam, time.monotonic())
    if detailed is not None:
        return detailed  # ai/scene.py: vorbire din sunet + gură (serverul trimite features)
    if face is None:
        return voice  # fără analiza imaginii rămâne doar vocea
    now = time.monotonic()
    mics = {c: _smooth.get(c, 0.0) for c, t in _heard.items() if now - t < NO_MIC}
    # vocea arată unde e vorbitorul doar dacă avem cu ce compara: un singur microfon aude toată camera
    if len(mics) < 2:
        return face
    loudest = max(mics.values())
    voice = voice * voice / loudest if cam in mics and loudest > 0 else 0.0  # cel mai tare păstrează tot
    return FACE_WEIGHT * face + (1 - FACE_WEIGHT) * voice


if __name__ == "__main__":
    # pornire cu microfonul încă oprit, apoi zgomot de fond: nu trebuie să sară la 100%
    for _ in range(10):
        loudness(1, 0.0)
    for _ in range(100):
        background = loudness(1, 0.005)
    assert background < 0.1, background
    for _ in range(10):
        talk = loudness(1, 0.15)
    assert talk > 0.5, talk
    for _ in range(20):
        loudness(2, 0.0)
    assert loudness(2, 0.0) == 0.0                 # fără microfon
    # un singur microfon: vocea nu contează, decide imaginea
    assert combine(1, 0.9, 0.2) == 0.2
    assert combine(2, 0.0, 0.6) == 0.6
    assert combine(3, 0.7, None) == 0.7            # fără analiza imaginii
    # două microfoane: cel mai tare primește tot, celălalt mult mai puțin
    for _ in range(20):
        loudness(2, 0.01)
    for _ in range(10):
        quiet2 = loudness(2, 0.03)
    loud1 = loudness(1, 0.15)
    assert combine(1, loud1, 0.5) > combine(2, quiet2, 0.5)
    assert combine(1, loud1, 0.0) <= 1 - FACE_WEIGHT
    print("ok")

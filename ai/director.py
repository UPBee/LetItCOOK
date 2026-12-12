"""Alege camera live după cine vorbește (nivel audio trimis de telefoane).

Test: python3 -m ai.director
"""
import math

HOLD = 1.5        # secunde minime pe o cameră, ca imaginea să nu sară
MIN_SCORE = 0.2   # sub atât considerăm că nu vorbește nimeni
MARGIN = 0.1      # cât trebuie să fie mai tare altă cameră ca să preia

_floor = {}    # cam -> zgomotul de fond al microfonului
_smooth = {}   # cam -> scor netezit
_since = 0.0   # momentul ultimei comutări


def loudness(cam, level):
    """level = RMS 0..1 de la telefon. Întoarce 0..1 peste zgomotul de fond al lui."""
    level = max(level, 1e-4)
    floor = _floor.get(cam, level)
    # coboară imediat, urcă încet: vorbirea nu devine "zgomot de fond"
    floor = level if level < floor else floor * 1.002
    _floor[cam] = floor
    raw = min(1.0, max(0.0, (20 * math.log10(level / floor) - 6) / 24))
    old = _smooth.get(cam, 0.0)
    # urcă repede, coboară încet, ca pauzele dintre cuvinte să nu conteze
    _smooth[cam] = old + (raw - old) * (0.5 if raw > old else 0.15)
    return _smooth[cam]


def choose(scores, current, now):
    global _since
    if not scores:
        return None
    best = max(scores, key=scores.get)
    if current not in scores:
        _since = now
        return best
    if (best != current and now - _since >= HOLD and scores[best] >= MIN_SCORE
            and scores[best] >= scores[current] + MARGIN):
        _since = now
        return best
    return current


if __name__ == "__main__":
    for _ in range(20):
        quiet = loudness(1, 0.01), loudness(2, 0.01)
    assert quiet == (0.0, 0.0)
    for _ in range(10):
        talk = {1: loudness(1, 0.01), 2: loudness(2, 0.15)}
    assert talk[2] > 0.5 and talk[1] == 0.0
    assert choose(talk, None, 0.0) == 2
    assert choose({1: 0.9, 2: 0.1}, 2, 1.0) == 2    # prea devreme
    assert choose({1: 0.9, 2: 0.1}, 2, 2.0) == 1
    assert choose({1: 0.1, 2: 0.0}, 2, 9.0) == 2    # liniște: rămâne
    print("ok")

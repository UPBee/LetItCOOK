"""Axa de timp comună a efectelor: detectoarele scriu evenimente, render.py le desenează.

add(kind, cam, t0, t1, box=None, data=None) -> event; at(cam, t) -> evenimente active;
recent(seconds) pentru debug; clear(). Ceasul = time.monotonic() al serverului.
Test: .venv/bin/python -m fx.timeline
"""
import itertools
import json
import threading
import time

KEEP = 120  # secunde de istoric
_lock = threading.Lock()
_events = []
_ids = itertools.count(1)
_rec = []         # TOATE evenimentele de la record(True) (referințe: motorul le mai modifică, ex. subtitrarea)
_rec_on = False


def add(kind, cam, t0, t1, box=None, data=None):
    """cam None = toate camerele; box = (x, y, w, h) normalizat 0..1 sau None."""
    ev = {"id": next(_ids), "kind": kind, "cam": cam, "t0": float(t0), "t1": float(t1),
          "box": tuple(float(v) for v in box) if box is not None else None, "data": dict(data or {})}
    cut = time.monotonic() - KEEP
    with _lock:
        _events.append(ev)
        if _rec_on:
            _rec.append(ev)
        _events[:] = [e for e in _events if e["t1"] >= cut]
    return ev


def record(on):
    """True: păstrăm tot de acum (și ce e deja pe axă); False: oprim. recorded() rămâne până la următorul True."""
    global _rec_on
    with _lock:
        if on:
            _rec[:] = _events
        _rec_on = bool(on)


def recorded():
    """Copie JSON-safe a evenimentelor păstrate de record()."""
    with _lock:
        return json.loads(json.dumps(_rec, default=str))


def at(cam, t):
    with _lock:
        return [e for e in _events if e["t0"] <= t <= e["t1"] and e["cam"] in (None, cam)]


def recent(seconds=30, now=None):
    now = time.monotonic() if now is None else now
    with _lock:
        out = [e for e in _events if e["t1"] >= now - seconds]
    return json.loads(json.dumps(out, default=str))  # fără numpy, gata de JSON


def clear():
    with _lock:
        _events.clear()


if __name__ == "__main__":
    import numpy as np
    clear()
    now = time.monotonic()
    a = add("blur", 0, now, now + 2, box=(np.float32(.1), .1, .2, .2))
    b = add("caption", None, now + 1, now + 3, data={"text": "salut"})
    assert [e["id"] for e in at(0, now + 1.5)] == [a["id"], b["id"]]
    assert [e["id"] for e in at(1, now + 1.5)] == [b["id"]]
    assert at(0, now + 5) == [] and len(recent(30)) == 2
    add("blur", 0, now - 500, now - 400)  # prea vechi: tăiat la următorul add
    add("blur", 0, now, now + 1)
    assert len(recent(1000)) == 3
    record(True)
    add("blur", 0, now - 500, now - 400)
    add("blur", 0, now, now + 1)
    add("blur", 0, now, now + 1)  # taie vechiul de 120 s din _events, dar nu din _rec
    record(False)
    add("blur", 0, now, now + 1)
    r = recorded()
    assert any(e["t1"] < now - 300 for e in r)
    n = len(r)
    add("blur", 0, now, now + 1)  # după record(False)
    assert len(recorded()) == n
    clear()
    assert at(0, now) == []
    print("ok")

"""Desenează efectele active (fx.timeline) peste un cadru JPEG înainte să fie servit.

apply(jpeg, cam, t) -> jpeg: fără evenimente întoarce ACELAȘI obiect bytes, fără decodare.
draw(image_bgr, events, t) -> image: pură, o folosește și exportul offline.
Ordine: lost (zoom) -> blur -> logo -> sticker -> caption -> bleep.
Test: .venv/bin/python -m fx.render
"""
import os
import threading
import time
from collections import OrderedDict
from pathlib import Path

import cv2
import numpy as np

from . import logos, timeline
from .words import fold

try:
    from PIL import Image, ImageDraw, ImageFont
except ImportError:  # fără Pillow: Hershey + diacritice transliterate
    Image = None

KINDS = {"lost", "blur", "logo", "sticker", "caption", "bleep"}
FONTS = ["DejaVuSans-Bold.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
         "/System/Library/Fonts/Supplemental/Arial Bold.ttf", "/Library/Fonts/Arial Bold.ttf",
         "C:/Windows/Fonts/arialbd.ttf"]
EMOJI = {"😂": "LOL", "🤣": "LOL", "👍": "+1", "👏": "clap", "🔥": "fire", "😮": "wow", "💰": "$"}  # fallback text: fontul nu are emoji
EMOJI_DIR = Path(__file__).parent / "assets" / "emoji"   # Twemoji 72px (CC-BY 4.0), numit după codepoint
EMOJI_SIZE = 160   # px: 72 mărit cu INTER_CUBIC, ca să nu fie pixelat pe cadre mari
CACHE_MAX = 64     # cadre randate ținute (mai mulți privitori cer același cadru)
ZOOM = 1.0       # lost: zoom final = 1 + ZOOM (2x)
FADE = 0.25      # logo/sticker: intrare/ieșire, secunde
_fonts = {}
_pngs = {}
_outl = {}
_last_err = 0.0
_cache = OrderedDict()
_cache_lock = threading.Lock()
GROUPS = {"caption": "captions", "blur": "censor", "bleep": "censor", "lost": "edits", "logo": "edits", "sticker": "edits"}
enabled = {g: g not in os.environ.get("FX_OFF", "").replace(" ", "").split(",") for g in ("captions", "censor", "edits")}


def _font(size):
    size = int(size)
    if size not in _fonts:
        for p in FONTS:
            try:
                _fonts[size] = ImageFont.truetype(p, size)
                break
            except OSError:
                pass
        else:
            _fonts[size] = ImageFont.load_default(size)
    return _fonts[size]


def _ascii(s):
    return fold(s, False).encode("ascii", "ignore").decode()


def _width(text, size):
    if Image:
        return _font(size).getlength(text)
    return cv2.getTextSize(_ascii(text), cv2.FONT_HERSHEY_DUPLEX, size / 30, max(1, round(size / 12)))[0][0]


def _wrap(text, size, maxw):
    """Maxim 2 rânduri; dacă e mai lung, rămân ultimele (subtitrare live)."""
    lines, cur = [], ""
    for w in text.split():
        nxt = (cur + " " + w).strip()
        if cur and _width(nxt, size) > maxw:
            lines.append(cur)
            cur = w
        else:
            cur = nxt
    return (lines + [cur])[-2:]


def _label(img, lines, cx, y, size, bottom=False):
    """Text alb cu contur negru pe o cutie întunecată rotunjită; întoarce y-ul de sus al cutiei."""
    H, W = img.shape[:2]
    lh, pad = int(size * 1.3), int(size * .45)
    bw = min(W, int(max(_width(l, size) for l in lines)) + 2 * pad)
    bh = lh * len(lines) + pad
    x0 = int(min(max(cx - bw / 2, 0), W - bw))
    y0 = int(max(0, min(y - bh if bottom else y - bh / 2, H - bh)))
    roi = img[y0:y0 + bh, x0:x0 + bw]
    r = min(pad * 2, bh // 2, bw // 2)
    m = np.zeros((bh, bw), np.uint8)
    cv2.rectangle(m, (r, 0), (bw - r - 1, bh - 1), 255, -1)
    cv2.rectangle(m, (0, r), (bw - 1, bh - r - 1), 255, -1)
    for c in ((r, r), (bw - r - 1, r), (r, bh - r - 1), (bw - r - 1, bh - r - 1)):
        cv2.circle(m, c, r, 255, -1)
    cv2.copyTo(cv2.convertScaleAbs(roi, alpha=.4), m, roi)  # întunecă doar în rotunjire
    if Image:
        im = Image.fromarray(roi)  # doar alb/negru: BGR vs RGB nu contează
        d = ImageDraw.Draw(im)
        for i, l in enumerate(lines):
            d.text((bw / 2, pad / 2 + lh * (i + .5)), l, font=_font(size), fill=(255, 255, 255),
                   anchor="mm", stroke_width=max(1, int(size / 14)), stroke_fill=(0, 0, 0))
        roi[:] = np.asarray(im)
    else:
        sc, th = size / 30, max(1, round(size / 12))
        for i, l in enumerate(lines):
            l = _ascii(l)
            w = cv2.getTextSize(l, cv2.FONT_HERSHEY_DUPLEX, sc, th)[0][0]
            o = (int((bw - w) / 2), int(pad / 2 + lh * (i + .5) + size * .3))
            cv2.putText(roi, l, o, cv2.FONT_HERSHEY_DUPLEX, sc, (0, 0, 0), th + 2, cv2.LINE_AA)
            cv2.putText(roi, l, o, cv2.FONT_HERSHEY_DUPLEX, sc, (255, 255, 255), th, cv2.LINE_AA)
    return y0


def _overlay(img, bgra, cx, cy, w, alpha=1.0):
    """Lipește un BGRA centrat în (cx, cy), lățime w px, cu alpha; decupat la marginile cadrului."""
    w = int(w)
    if w < 2 or alpha <= 0:
        return
    h = max(1, int(bgra.shape[0] * w / bgra.shape[1]))
    s = cv2.resize(bgra, (w, h), interpolation=cv2.INTER_AREA if w < bgra.shape[1] else cv2.INTER_LINEAR)
    x0, y0 = int(cx - w / 2), int(cy - h / 2)
    H, W = img.shape[:2]
    ax0, ay0, ax1, ay1 = max(x0, 0), max(y0, 0), min(x0 + w, W), min(y0 + h, H)
    if ax1 <= ax0 or ay1 <= ay0:
        return
    s = s[ay0 - y0:ay1 - y0, ax0 - x0:ax1 - x0]
    a = s[..., 3:4].astype(np.float32) * (alpha / 255)
    roi = img[ay0:ay1, ax0:ax1]
    roi[:] = (roi * (1 - a) + s[..., :3] * a).astype(np.uint8)


def _outlined(key, pic, w):
    """BGRA la lățime w + contur alb moale (alpha dilatat ~3% w, blur, 0.85); cache pe (key, w)."""
    k = (key, w)
    if k not in _outl:
        if len(_outl) > 64:
            _outl.clear()
        h = max(1, int(pic.shape[0] * w / pic.shape[1]))
        s = cv2.resize(pic, (w, h), interpolation=cv2.INTER_AREA if w < pic.shape[1] else cv2.INTER_LINEAR)
        r = max(1, round(w * .03))
        p = 3 * r
        s = cv2.copyMakeBorder(s, p, p, p, p, cv2.BORDER_CONSTANT, value=(0, 0, 0, 0))
        a = s[..., 3]
        glow = cv2.GaussianBlur(cv2.dilate(a, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * r + 1, 2 * r + 1))),
                                (0, 0), r).astype(np.float32) / 255 * .85
        la = a.astype(np.float32) / 255
        oa = la + glow * (1 - la)
        col = (s[..., :3] * la[..., None] + 255 * (glow * (1 - la))[..., None]) / np.maximum(oa, 1e-3)[..., None]
        _outl[k] = np.dstack([col, oa * 255]).clip(0, 255).astype(np.uint8)
    return _outl[k]


def _fade(e, t):
    return float(min(1, max(0, min((t - e["t0"]) / FADE, (e["t1"] - t) / FADE))))


def _pop(e, t):
    """Scară 0.5 -> ~1.05 -> 1 (easeOutBack) în prima FADE secundă."""
    u = min(1, max(0, (t - e["t0"]) / FADE)) - 1
    return 0.5 + 0.5 * (1 + 2.70158 * u ** 3 + 1.70158 * u ** 2)


def _emoji(text):
    """BGRA din assets/emoji/<codepoint>.png sau None (atunci rămâne insigna text)."""
    k = "e:" + text
    if k not in _pngs:
        cps = "-".join(f"{ord(c):x}" for c in text.replace("\ufe0f", ""))
        f = EMOJI_DIR / f"{cps}.png"
        img = cv2.imread(str(f), cv2.IMREAD_UNCHANGED) if f.exists() else None
        if img is not None and img.ndim == 3 and img.shape[2] == 4:
            img = cv2.resize(img, (EMOJI_SIZE, EMOJI_SIZE), interpolation=cv2.INTER_CUBIC)
        else:
            img = None
        _pngs[k] = img
    return _pngs[k]


def _loaded_png(e):
    """BGRA pentru event: data['png'] sau logo-ul brandului."""
    d = e["data"]
    if not d.get("png") and not d.get("brand") and d.get("text"):  # sticker emoji -> Twemoji PNG
        return _emoji(d["text"])
    if d.get("png"):
        if d["png"] not in _pngs:  # cache simplu pe cale
            img = cv2.imread(str(d["png"]), cv2.IMREAD_UNCHANGED)
            if img is not None and img.ndim == 3 and img.shape[2] == 3:
                img = cv2.cvtColor(img, cv2.COLOR_BGR2BGRA)
            _pngs[d["png"]] = img
        return _pngs[d["png"]]
    return logos.png(d.get("brand", "")) if d.get("brand") else None


def _lost(img, e, t):
    """Zoom spre față + spinner. Întoarce (img, transformare_box)."""
    H, W = img.shape[:2]
    k = min(1, max(0, min((t - e["t0"]) / .4, (e["t1"] - t) / .3)))
    k = k * k * (3 - 2 * k)
    if k <= 0:
        return img, lambda b: b
    bx, by, bw, bh = e["box"] or (.4, .3, .2, .3)
    cw = 1 / (1 + ZOOM * k)  # crop-ul e pătrat în coordonate normalizate: păstrează aspectul
    ox = min(max(bx + bw / 2 - cw / 2, 0), 1 - cw)
    oy = min(max(by + bh / 2 - cw / 2, 0), 1 - cw)
    img = cv2.resize(img[int(oy * H):int((oy + cw) * H), int(ox * W):int((ox + cw) * W)], (W, H))
    g = cv2.cvtColor(cv2.cvtColor(img, cv2.COLOR_BGR2GRAY), cv2.COLOR_GRAY2BGR)
    img = cv2.addWeighted(img, 1 - .35 * k, g, .35 * k, 0)

    def tr(b):
        return ((b[0] - ox) / cw, (b[1] - oy) / cw, b[2] / cw, b[3] / cw)

    fx, fy, fw, fh = tr((bx, by, bw, bh))
    r = int(min(max(.3 * fw * W, W * .025), W * .1))  # diametru ~0.6 x lățimea feței
    # pe capul persoanei: centrat pe față, peste marginea de sus (puțin pe frunte); în cadru dacă capul e sus
    cx = int(min(max((fx + fw / 2) * W, r + 6), W - r - 6))
    cy = int(max(fy * H - r * .6, r + 6))
    ang, th = int(t * 540) % 360, max(3, int(r * .28))
    cv2.ellipse(img, (cx + 2, cy + 3), (r, r), 0, ang, ang + 270, (0, 0, 0), th + 3, cv2.LINE_AA)
    cv2.ellipse(img, (cx, cy), (r, r), 0, ang, ang + 270, (255, 255, 255), th, cv2.LINE_AA)
    return img, tr


def _plain(text):
    for k, v in EMOJI.items():
        text = text.replace(k, v)
    return "".join(c for c in text if ord(c) <= 0xFFFF).strip() or "!"


def _draw(img, events, t):
    H, W = img.shape[:2]
    by = lambda kind: [e for e in events if e["kind"] == kind]
    tr = lambda b: b
    if by("lost"):
        img, tr = _lost(img, by("lost")[0], t)
    for e in by("blur"):
        if not e["box"]:
            continue
        x, y, w, h = tr(e["box"])
        x0, y0, x1, y1 = (max(0, int((x - w * .08) * W)), max(0, int((y - h * .08) * H)),
                          min(W, int((x + w * 1.08) * W)), min(H, int((y + h * 1.08) * H)))
        if x1 - x0 < 2 or y1 - y0 < 2:
            continue
        roi = img[y0:y1, x0:x1]
        blk = max(8, W // 70)
        small = cv2.resize(roi, (max(1, (x1 - x0) // blk), max(1, (y1 - y0) // blk)), interpolation=cv2.INTER_AREA)
        roi[:] = cv2.GaussianBlur(cv2.resize(small, (x1 - x0, y1 - y0), interpolation=cv2.INTER_NEAREST), (0, 0), blk / 2)
    for e in by("logo") + by("sticker"):
        b = tr(e["box"]) if e["box"] else (.45, .45, .1, .1)
        cx, cy = (b[0] + b[2] / 2) * W, (b[1] + b[3] / 2) * H
        pic = _loaded_png(e)
        if e["kind"] == "logo":
            if pic is not None:
                w = int(max(b[2], .12) * W * _pop(e, t))
                if w >= 2:
                    pic = _outlined(e["data"].get("png") or e["data"].get("brand"), pic, w)
                    _overlay(img, pic, cx, cy, pic.shape[1], _fade(e, t))
        elif pic is not None or e["data"].get("text"):
            if pic is not None:
                _overlay(img, pic, cx, cy, max(b[2], .1) * W * _pop(e, t), _fade(e, t))
            else:
                _label(img, [_plain(e["data"]["text"])], cx, cy, W * .045 * _pop(e, t))
    top = H * .94
    caps = by("caption")
    if caps:
        e = max(caps, key=lambda e: e["t0"])
        size = max(14, W * .038)
        text = str(e["data"].get("text", "")).strip()
        if text:
            top = _label(img, _wrap(text, size, W * .88), W / 2, H * .94, size, bottom=True)
    if by("bleep"):
        _label(img, ["[ BEEP ]"], W / 2, top - H * .01, max(11, W * .02), bottom=True)
    return img


def draw(image, events, t):
    return _draw(image.copy(), [e for e in events if e["kind"] in KINDS], t)


def apply(jpeg, cam, t, quality=88):
    global _last_err
    try:
        events = [e for e in timeline.at(cam, t) if e["kind"] in KINDS and enabled[GROUPS[e["kind"]]]]
        if not events:
            return jpeg
        # cheia: bytes-ul cadrului + cam + t + semnătura evenimentelor (timeline.py nu are versiune)
        key = (jpeg, cam, t, quality, tuple((e["id"], e["t1"]) for e in events))
        with _cache_lock:
            if key in _cache:
                _cache.move_to_end(key)
                return _cache[key]
        img = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)
        ok, buf = cv2.imencode(".jpg", _draw(img, events, t), [cv2.IMWRITE_JPEG_QUALITY, quality])
        if not ok:
            return jpeg
        out = buf.tobytes()
        with _cache_lock:
            _cache[key] = out
            while len(_cache) > CACHE_MAX:
                _cache.popitem(last=False)
        return out
    except Exception as err:  # niciodată nu stricăm fluxul live
        if time.monotonic() - _last_err > 10:
            _last_err = time.monotonic()
            print("fx.render:", repr(err))
        return jpeg


if __name__ == "__main__":
    W, H = 1280, 720
    frame = np.zeros((H, W, 3), np.uint8)
    frame[:] = np.linspace(60, 200, W, dtype=np.uint8)[None, :, None]
    cv2.circle(frame, (640, 300), 110, (150, 190, 230), -1)   # "față"
    cv2.circle(frame, (600, 270), 12, (30, 30, 30), -1)
    cv2.circle(frame, (680, 270), 12, (30, 30, 30), -1)
    cv2.rectangle(frame, (900, 400, 160, 140), (80, 80, 220), -1)  # "mână"
    cv2.putText(frame, "TEST", (80, 400), cv2.FONT_HERSHEY_SIMPLEX, 4, (255, 255, 255), 8)
    jpeg = cv2.imencode(".jpg", frame)[1].tobytes()

    timeline.clear()
    t0 = time.monotonic()
    assert apply(jpeg, 0, t0) is jpeg
    timeline.add("lost", 0, t0, t0 + 5, box=(640 / W - .1, 190 / H, .2, .3))
    timeline.add("blur", 0, t0, t0 + 5, box=(.7, .56, .125, .2))
    timeline.add("logo", 0, t0, t0 + 5, box=(.1, .1, .1, .1), data={"brand": "nike"})
    timeline.add("sticker", 0, t0, t0 + 5, box=(.85, .1, .1, .1), data={"text": "😂"})
    timeline.add("caption", None, t0, t0 + 5, data={"text": "Bună ziua, ce faci? Mă bucur să te văd la f*** emisiunea noastră de azi, ș ț î â ă"})
    timeline.add("bleep", 0, t0, t0 + 5)
    timeline.add("nonsense", 0, t0, t0 + 5)
    t = t0 + 1.0
    out = apply(jpeg, 0, t)
    assert out is not jpeg and out[:2] == b"\xff\xd8"
    back = cv2.imdecode(np.frombuffer(out, np.uint8), cv2.IMREAD_COLOR)
    assert back.shape == frame.shape
    assert apply(jpeg, 1, t0 + 9) is jpeg and apply(jpeg, 0, t0 - 1) is jpeg
    assert apply(b"garbage", 0, t) == b"garbage"  # nu aruncă
    n = 40
    s = time.perf_counter()
    for i in range(n):
        apply(jpeg, 0, t + i * .01)
    ms = (time.perf_counter() - s) / n * 1000
    s = time.perf_counter()
    for i in range(n):
        apply(jpeg, 0, t0 + 9)
    ms0 = (time.perf_counter() - s) / n * 1000
    print(f"{ms:.1f} ms/frame all effects, {ms0:.3f} ms no events")
    if os.environ.get("FX_PREVIEW"):  # doar la cerere
        Path(os.environ["FX_PREVIEW"]).write_bytes(out)
    assert apply(jpeg, 0, t) is apply(jpeg, 0, t)  # a doua cerere vine din cache
    assert _emoji("😂") is not None and _emoji("🤷") is None and _emoji("😂").shape[:2] == (EMOJI_SIZE, EMOJI_SIZE)
    gray = np.full((H, W, 3), 50, np.uint8)  # spinner-ul pe cap: centrat pe față, deasupra centrului ei
    ev = {"t0": t0, "t1": t0 + 5, "box": (640 / W - .1, 190 / H, .2, .3)}
    z, tr = _lost(gray, ev, t0 + 1)
    ys, xs = np.where((z == 255).all(2))
    fx, fy, fw, fh = tr(ev["box"])
    assert fx * W <= (xs.min() + xs.max()) / 2 <= (fx + fw) * W and (ys.min() + ys.max()) / 2 < (fy + fh / 2) * H
    cv2.imwrite("/tmp/claude-1000/s/293033130241/scratchpad/lost_head.jpg", _lost(frame, ev, t0 + 1)[0])
    assert fold("Ăș", False) == "As"
    timeline.clear()
    print("ok")

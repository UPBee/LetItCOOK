"""Baza de logo-uri (sqlite3, fx/logos/logos.db) + PNG-uri în fx/logos/png/<brand>.png.

find(text) -> brand | None; brands(); png(brand) -> BGRA | None; add(brand, name, aliases, png_path).
La primul import creează DB-ul și logo-uri provizorii (insignă colorată) pentru brandurile lipsă;
un PNG real pus în png/ are prioritate. Test: .venv/bin/python -m fx.logos
"""
import re
import shutil
import sys
import sqlite3
from pathlib import Path

import cv2
import numpy as np

from . import words as W

DIR = Path(__file__).with_name("logos")
PNG = DIR / "png"
DB = DIR / "logos.db"

# brand, nume, aliasuri (inclusiv grafii românești), culoare fundal, culoare text
SEED = [
    ("nike", "Nike", ["naiki", "najk"], "#111111", "#ffffff"),
    ("adidas", "Adidas", ["adidasi"], "#000000", "#ffffff"),
    ("apple", "Apple", ["iphone", "epl", "macbook"], "#555555", "#ffffff"),
    ("samsung", "Samsung", ["samsung galaxy"], "#1428a0", "#ffffff"),
    ("google", "Google", ["gugal", "gogle"], "#4285f4", "#ffffff"),
    ("cocacola", "Coca-Cola", ["coca cola", "coke", "cola", "coca-cola"], "#e61a27", "#ffffff"),
    ("pepsi", "Pepsi", ["pepsi cola"], "#0b3d91", "#ffffff"),
    ("redbull", "Red Bull", ["red bull", "redbul", "red bul"], "#1e2a5a", "#ffcc00"),
    ("monster", "Monster", ["monster energy"], "#111111", "#7ac943"),
    ("mcdonalds", "McDonald's", ["mecdonalds", "mc donalds", "macdonalds", "mcdonald", "mec"], "#da291c", "#ffc72c"),
    ("kfc", "KFC", ["kei ef si", "kentucky"], "#e4002b", "#ffffff"),
    ("netflix", "Netflix", ["netflics"], "#141414", "#e50914"),
    ("youtube", "YouTube", ["you tube", "iutub", "iutiub"], "#ff0000", "#ffffff"),
    ("twitch", "Twitch", ["tuich", "twich"], "#9146ff", "#ffffff"),
    ("playstation", "PlayStation", ["play station", "ps5", "ps4", "plei steișăn"], "#003791", "#ffffff"),
    ("xbox", "Xbox", ["x box", "xbox one"], "#107c10", "#ffffff"),
    ("nintendo", "Nintendo", ["nintendo switch", "ninten do"], "#e60012", "#ffffff"),
    ("steam", "Steam", ["stim"], "#171a21", "#ffffff"),
    ("emag", "eMAG", ["e mag", "e-mag", "emag.ro"], "#005bbb", "#ffffff"),
    ("dacia", "Dacia", ["dacia logan", "duster"], "#0f3d2e", "#ffffff"),
    ("bitcoin", "Bitcoin", ["btc", "bitcoini", "bit coin"], "#f7931a", "#ffffff"),
    # logo-uri reale (PNG-urile din png/ au prioritate; culorile de mai jos sunt doar pentru insigna provizorie)
    # nu "sally" (nume comun) și nu "global" singur
    ("selly", "Selly Media Network", ["seli", "selly media"], "#0a0a14", "#ffffff"),
    ("vidra", "Vidra Productions", ["vidra production"], "#000000", "#ffffff"),
    ("chio", "Chio", ["chio chips", "kio"], "#c8102e", "#ffffff"),
    ("lays", "Lay's", ["leis", "lais", "lay s", "lays chips"], "#f7c600", "#c8102e"),
    ("globalrecords", "Global Records", ["global record"], "#000000", "#ffffff"),
    ("lidl", "Lidl", ["lidel", "lidlul"], "#0050aa", "#fff000"),
    ("beachplease", "Beach, Please!", ["beach please", "beach, please", "beachplease", "bici plis", "bici pliz", "biciplis", "beach plis", "bici please"], "#00e000", "#ffffff"),
]

_cache = {}


def _norm(s):
    return re.sub(r"[^a-z0-9]", "", W.fold(s))


def _rgb(h):
    return tuple(int(h[i:i + 2], 16) for i in (1, 3, 5))


def _placeholder(path, name, bg, fg):
    """Insignă rotunjită 512x256, fundal transparent, numele brandului cu alb gros."""
    w, h = 512, 256
    try:
        from PIL import Image, ImageDraw, ImageFont
        im = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        d = ImageDraw.Draw(im)
        d.rounded_rectangle((4, 4, w - 5, h - 5), 48, fill=_rgb(bg) + (255,))
        size = 120
        while size > 20:
            try:
                f = ImageFont.truetype("DejaVuSans-Bold.ttf", size)
            except OSError:
                f = ImageFont.load_default(size)
            if d.textlength(name, font=f) <= w - 56:
                break
            size -= 6
        d.text((w / 2, h / 2), name, font=f, fill=_rgb(fg) + (255,), anchor="mm")
        im.save(path)
    except ImportError:  # fără Pillow: Hershey, mai subțire dar merge
        img = np.zeros((h, w, 4), np.uint8)
        m = np.zeros((h, w), np.uint8)
        cv2.rectangle(m, (28, 4), (w - 29, h - 5), 255, -1)
        cv2.rectangle(m, (4, 28), (w - 5, h - 29), 255, -1)
        for c in ((28, 28), (w - 29, 28), (28, h - 29), (w - 29, h - 29)):
            cv2.circle(m, c, 24, 255, -1)
        img[..., :3] = _rgb(bg)[::-1]
        img[..., 3] = m
        txt = W.fold(name, False).encode("ascii", "ignore").decode()
        sc = 2.4
        while cv2.getTextSize(txt, cv2.FONT_HERSHEY_DUPLEX, sc, 6)[0][0] > w - 56:
            sc -= .2
        (tw, th), _ = cv2.getTextSize(txt, cv2.FONT_HERSHEY_DUPLEX, sc, 6)
        cv2.putText(img, txt, ((w - tw) // 2, (h + th) // 2), cv2.FONT_HERSHEY_DUPLEX, sc, _rgb(fg)[::-1] + (255,), 6, cv2.LINE_AA)
        cv2.imwrite(str(path), img)


def _connect():
    return sqlite3.connect(DB)


def _put(db, brand, name, aliases, mode="REPLACE"):
    db.execute(f"INSERT OR {mode} INTO brands VALUES (?, ?)", (brand, name))
    for a in {brand, name, *aliases}:
        db.execute(f"INSERT OR {mode} INTO aliases VALUES (?, ?, ?)", (_norm(a), a, brand))


def _init():
    PNG.mkdir(parents=True, exist_ok=True)
    with _connect() as db:
        db.execute("CREATE TABLE IF NOT EXISTS brands (brand TEXT PRIMARY KEY, name TEXT)")
        db.execute("CREATE TABLE IF NOT EXISTS aliases (norm TEXT PRIMARY KEY, alias TEXT, brand TEXT)")
        for brand, name, aliases, bg, fg in SEED:
            _put(db, brand, name, aliases, "IGNORE")  # la fiecare start: DB-uri vechi primesc brandurile noi, editările rămân
            if not (PNG / f"{brand}.png").exists():
                _placeholder(PNG / f"{brand}.png", name, bg, fg)
    db.close()


def find(word_or_phrase):
    key = _norm(word_or_phrase)
    if not key:
        return None
    with _connect() as db:
        row = db.execute("SELECT brand FROM aliases WHERE norm = ?", (key,)).fetchone()
    return row[0] if row else None


def brands():
    with _connect() as db:
        rows = db.execute("SELECT brand, name FROM brands ORDER BY brand").fetchall()
        al = db.execute("SELECT brand, alias FROM aliases ORDER BY alias").fetchall()
    return [{"brand": b, "name": n, "aliases": [a for bb, a in al if bb == b and a not in (b, n)],
             "png": str((PNG / f"{b}.png").resolve())} for b, n in rows]


def png(brand):
    """BGRA (cache); None dacă nu există fișierul."""
    if brand not in _cache:
        f = PNG / f"{brand}.png"
        img = cv2.imread(str(f), cv2.IMREAD_UNCHANGED) if f.exists() else None
        if img is not None and img.ndim == 3 and img.shape[2] == 3:
            img = cv2.cvtColor(img, cv2.COLOR_BGR2BGRA)
        _cache[brand] = img
    return _cache[brand]


def add(brand, name, aliases, png_path):
    dest = PNG / f"{brand}.png"
    if Path(png_path).resolve() != dest.resolve():
        shutil.copyfile(png_path, dest)
    with _connect() as db:
        _put(db, brand, name, aliases)
    _cache.pop(brand, None)


def _alpha_bg(img, border):
    """Fundalul = pixeli apropiați de culoarea marginii (alb/gri-deschis pentru damier, sau negru) conectați la margine."""
    mx, mn = img.max(2), img.min(2)
    dark = np.median(border) < 128
    cand = (mx < 45) if dark else ((mn > 205) & (mx - mn < 18))
    n, lab = cv2.connectedComponents(cand.astype(np.uint8), connectivity=4)
    edge = np.unique(np.concatenate([lab[0], lab[-1], lab[:, 0], lab[:, -1]]))
    return np.isin(lab, edge[edge > 0])


def _card(w, h, r):
    m = np.zeros((h * 4, w * 4), np.uint8)
    cv2.rectangle(m, (r * 4, 0), (w * 4 - r * 4, h * 4), 255, -1)
    cv2.rectangle(m, (0, r * 4), (w * 4, h * 4 - r * 4), 255, -1)
    for cx in (r, w - r):
        for cy in (r, h - r):
            cv2.circle(m, (cx * 4, cy * 4), r * 4, 255, -1)
    return cv2.resize(m, (w, h), interpolation=cv2.INTER_AREA)


def import_image(src, brand, name, aliases=(), card=False, ink=False, main=False, zoom=0.0):
    """Imagine fără transparență -> RGBA 512px în png/<brand>.png + DB.
    card: păstrează fundalul ca placă rotunjită (zoom>0: taie strâns în jurul conținutului);
    ink: logo negru pe alb -> alfa din luminanță; main: logo rotund: umple cercul minim care înconjoară componentele mari (scoate ™ etc.)."""
    img = cv2.imread(str(src), cv2.IMREAD_COLOR)
    h, w = img.shape[:2]
    border = np.concatenate([img[0], img[-1], img[:, 0], img[:, -1]])
    if card:
        if zoom:  # conținut = pixeli diferiți de culoarea marginii
            ys, xs = np.where(np.abs(img.astype(int) - np.median(border, 0)).max(2) > 90)
            cx, cy = (xs.min() + xs.max()) / 2, (ys.min() + ys.max()) / 2
            bw, bh = (xs.max() - xs.min()) * zoom, (ys.max() - ys.min()) * zoom
            x0, x1, y0, y1 = max(0, int(cx - bw / 2)), min(w, int(cx + bw / 2)), max(0, int(cy - bh / 2)), min(h, int(cy + bh / 2))
            img = img[y0:y1, x0:x1]
        while min(img[0].min(), img[-1].min(), img[:, 0].min(), img[:, -1].min()) > 200 and min(img.shape[:2]) > 20:
            img = img[1:-1, 1:-1]  # margine albă a sursei
        alpha = np.full(img.shape[:2], 255, np.uint8)
    elif ink:
        g = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY).astype(np.float32)
        alpha = np.clip((255 - g - 8) * 255 / 232, 0, 255).astype(np.uint8)
        img = np.zeros_like(img)
    else:
        bg = _alpha_bg(img, border)
        fg = (~bg).astype(np.uint8)
        if main:  # logo rotund: cerc minim în jurul componentelor mari (alb interior rămâne, ™ dispare)
            n, lab, st, _ = cv2.connectedComponentsWithStats(fg, connectivity=8)
            big = [i for i in range(1, n) if st[i, cv2.CC_STAT_AREA] > .05 * st[1:, cv2.CC_STAT_AREA].max()]
            (cx, cy), r = cv2.minEnclosingCircle(np.argwhere(np.isin(lab, big))[:, ::-1].astype(np.float32))
            fg = cv2.circle(np.zeros_like(fg), (round(cx), round(cy)), round(r) - 1, 1, -1)
        fg = cv2.erode(fg, np.ones((3, 3), np.uint8))  # mănâncă haloul alb
        alpha = cv2.GaussianBlur(fg * 255, (0, 0), 0.8)
    ys, xs = np.where(alpha > 8)
    m = 4
    y0, y1, x0, x1 = max(0, ys.min() - m), ys.max() + 1 + m, max(0, xs.min() - m), xs.max() + 1 + m
    img, alpha = img[y0:y1, x0:x1], alpha[y0:y1, x0:x1]
    s = 512 / max(alpha.shape)
    size = (max(1, round(alpha.shape[1] * s)), max(1, round(alpha.shape[0] * s)))
    interp = cv2.INTER_AREA if s < 1 else cv2.INTER_CUBIC
    a = cv2.resize(alpha, size, interpolation=interp).astype(np.float32) / 255
    c = cv2.resize(img.astype(np.float32) * (alpha.astype(np.float32) / 255)[..., None], size, interpolation=interp)  # premultiplicat: fără halo
    c = c / np.maximum(a[..., None], 1e-3)
    if card:
        a = a * _card(size[0], size[1], round(min(size) * .12)) / 255
    out = np.dstack([np.clip(c, 0, 255), a * 255]).astype(np.uint8)
    PNG.mkdir(parents=True, exist_ok=True)
    dest = PNG / f"{brand}.png"
    cv2.imwrite(str(dest), out, [cv2.IMWRITE_PNG_COMPRESSION, 9])
    while dest.stat().st_size > 150_000:  # fișiere mici: micșorează până încape
        out = cv2.resize(out, None, fx=.88, fy=.88, interpolation=cv2.INTER_AREA)
        cv2.imwrite(str(dest), out, [cv2.IMWRITE_PNG_COMPRESSION, 9])
    add(brand, name, aliases, dest)
    return dest


_init()

if __name__ == "__main__" and sys.argv[1:2] == ["import"]:
    a = [x for x in sys.argv[2:] if not x.startswith("--")]
    z = next((float(x[7:]) for x in sys.argv if x.startswith("--zoom=")), 0.0)
    f = {k: f"--{k}" in sys.argv for k in ("card", "ink", "main")}
    print(import_image(a[0], a[1], a[2], [x for x in (a[3].split(",") if len(a) > 3 else []) if x], zoom=z, **f))
elif __name__ == "__main__":
    for q, want in [("Coca Cola", "cocacola"), ("coca-cola", "cocacola"), ("coke", "cocacola"),
                    ("MECDONALDS", "mcdonalds"), ("Red Bull", "redbull"), ("plei steișăn", "playstation"),
                    ("Lay's", "lays"), ("Global Records", "globalrecords"), ("selly", "selly"),
                    ("lidl", "lidl"), ("chio", "chio"), ("vidra", "vidra"), ("Beach, please!", "beachplease"), ("bici plis", "beachplease"), ("global", None), ("sally", None),
                    ("zzz", None), ("", None)]:
        assert find(q) == want, (q, find(q))
    assert len(brands()) >= 28 and all(Path(b["png"]).exists() for b in brands())
    p = png("nike")
    assert p.shape[2] == 4 and p[0, 0, 3] == 0 and png("nope") is None
    assert all(png(b)[..., 3].max() == 255 and png(b)[..., 3].min() < 255 for b in ("lays", "nike", "pepsi", "cocacola"))
    tmp = PNG / "_t.png"
    shutil.copyfile(PNG / "nike.png", tmp)
    add("_t", "Test Brand", ["tbrand"], tmp)
    assert find("t brand") == "_t" and find("tbrand") == "_t"
    with _connect() as db:
        db.execute("DELETE FROM brands WHERE brand='_t'")
        db.execute("DELETE FROM aliases WHERE brand='_t'")
    tmp.unlink()
    (PNG / "_t.png").unlink(missing_ok=True)
    print("ok")

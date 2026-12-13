"""Baza de logo-uri (sqlite3, fx/logos/logos.db) + PNG-uri în fx/logos/png/<brand>.png.

find(text) -> brand | None; brands(); png(brand) -> BGRA | None; add(brand, name, aliases, png_path).
La primul import creează DB-ul și logo-uri provizorii (insignă colorată) pentru brandurile lipsă;
un PNG real pus în png/ are prioritate. Test: .venv/bin/python -m fx.logos
"""
import re
import shutil
import sqlite3
import unicodedata
from pathlib import Path

import cv2
import numpy as np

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
]

_cache = {}


def _norm(s):
    s = unicodedata.normalize("NFKD", s.lower())
    return re.sub(r"[^a-z0-9]", "", "".join(c for c in s if not unicodedata.combining(c)))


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
        txt = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
        sc = 2.4
        while cv2.getTextSize(txt, cv2.FONT_HERSHEY_DUPLEX, sc, 6)[0][0] > w - 56:
            sc -= .2
        (tw, th), _ = cv2.getTextSize(txt, cv2.FONT_HERSHEY_DUPLEX, sc, 6)
        cv2.putText(img, txt, ((w - tw) // 2, (h + th) // 2), cv2.FONT_HERSHEY_DUPLEX, sc, _rgb(fg)[::-1] + (255,), 6, cv2.LINE_AA)
        cv2.imwrite(str(path), img)


def _connect():
    return sqlite3.connect(DB)


def _put(db, brand, name, aliases):
    db.execute("INSERT OR REPLACE INTO brands VALUES (?, ?)", (brand, name))
    for a in {brand, name, *aliases}:
        db.execute("INSERT OR REPLACE INTO aliases VALUES (?, ?, ?)", (_norm(a), a, brand))


def _init():
    PNG.mkdir(parents=True, exist_ok=True)
    fresh = not DB.exists()
    with _connect() as db:
        db.execute("CREATE TABLE IF NOT EXISTS brands (brand TEXT PRIMARY KEY, name TEXT)")
        db.execute("CREATE TABLE IF NOT EXISTS aliases (norm TEXT PRIMARY KEY, alias TEXT, brand TEXT)")
        for brand, name, aliases, bg, fg in SEED:
            if fresh:
                _put(db, brand, name, aliases)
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


_init()

if __name__ == "__main__":
    for q, want in [("Coca Cola", "cocacola"), ("coca-cola", "cocacola"), ("coke", "cocacola"),
                    ("MECDONALDS", "mcdonalds"), ("Red Bull", "redbull"), ("plei steișăn", "playstation"),
                    ("zzz", None), ("", None)]:
        assert find(q) == want, (q, find(q))
    assert len(brands()) >= 21 and all(Path(b["png"]).exists() for b in brands())
    p = png("nike")
    assert p.shape[2] == 4 and p[0, 0, 3] == 0 and p[128, 256, 3] == 255 and png("nope") is None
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

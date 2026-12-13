"""Imaginile din README.md: fiecare secțiune a site-ului (site/index.html), fotografiată cu Chrome.

GitHub nu aplică stilurile unei pagini în README, deci README-ul e făcut din aceste imagini.
Rulați după ce schimbați site-ul:  python site/readme/make.py   (cere Google Chrome, opencv-python și Pillow); face și documente/LetItCOOK.pdf
"""
import functools, http.server, json, os, re, shutil, subprocess, sys, tempfile, threading
from pathlib import Path

import cv2

HERE = Path(__file__).parent
SITE = HERE.parent
WIDTH, SCALE = 1280, 1.5
CHROME = next((p for p in (os.environ.get("CHROME"), "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
                           shutil.which("google-chrome"), shutil.which("chrome"), shutil.which("chromium"),
                           r"C:\Program Files\Google\Chrome\Application\chrome.exe") if p and Path(p).exists()), None)


def chrome(url, height, *extra):
    profile = tempfile.mkdtemp()
    cmd = [CHROME, "--headless=new", "--disable-gpu", "--hide-scrollbars", f"--user-data-dir={profile}",
           f"--window-size={WIDTH},{height}", "--virtual-time-budget=9000", *extra, url]
    return subprocess.run(cmd, capture_output=True, text=True, timeout=120).stdout


def main():
    if not CHROME:
        sys.exit("nu găsesc Google Chrome (setați CHROME=calea)")
    class Quiet(http.server.SimpleHTTPRequestHandler):
        def log_message(self, *args):
            pass
    handler = functools.partial(Quiet, directory=str(SITE))
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    url = f"http://localhost:{httpd.server_address[1]}/index.html?readme=1"  # localhost: YouTube merge, file:// nu
    dom = chrome(url, 9000, "--dump-dom")
    info = json.loads(re.search(r'<pre id="readme-offsets"[^>]*>(.*?)</pre>', dom, re.S).group(1))
    shot = Path(tempfile.mkdtemp()) / "page.png"
    chrome(url, int(info["height"]) + 2, f"--force-device-scale-factor={SCALE}", f"--screenshot={shot}")
    page = cv2.imread(str(shot))
    for i, part in enumerate(info["parts"], 1):
        top, bottom = round(part["top"] * SCALE), round(part["bottom"] * SCALE)
        out = HERE / f"{i:02d}-{part['name']}.jpg"
        cv2.imwrite(str(out), page[top:bottom], [cv2.IMWRITE_JPEG_QUALITY, 84])
        print(out.relative_to(SITE.parent), page[top:bottom].shape[1], "x", page[top:bottom].shape[0])
    httpd.shutdown()
    pdf(sorted(HERE.glob("[0-9][0-9]-*.jpg")))


def pdf(images):
    """Aceleași secțiuni, câte una pe pagină: documente/LetItCOOK.pdf (de trimis sau de prezentat fără internet)."""
    from PIL import Image
    pages = [Image.open(p).convert("RGB") for p in images]
    out = SITE.parent / "documente" / "LetItCOOK.pdf"
    pages[0].save(out, save_all=True, append_images=pages[1:], resolution=144, quality=84)
    print(out.relative_to(SITE.parent), len(pages), "pagini", f"{out.stat().st_size / 1e6:.1f} MB")


if __name__ == "__main__":
    main()

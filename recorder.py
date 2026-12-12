"""Înregistrare și export pentru editare (Premiere, DaVinci). Fără sunet.

Într-o înregistrare:
  cam1.mp4, cam2.mp4 ...  câte un fișier pe cameră, toate pornesc în același moment
  program.mp4             montajul regizorului (mereu camera live)
  timeline.xml, final.xml secvențe editabile pentru Premiere: piste multiple și marcaje (nle.py)
  markers*.*, timeline.edl, cuts.csv   marcaje și tăieturi pentru Resolve/Avid și ca tabel
La cerere, din program.mp4: mov, webm, gif și vertical 9:16.
"""
import json
import threading
import time
import zipfile
from datetime import datetime
from pathlib import Path

import nle
from montage import refine

FPS = 30
SIZE = (1920, 1080)  # master Full HD; camerele care nu pot 1080p sunt scalate în acest canvas
ROOT = Path(__file__).parent / "recordings"

# format din adresă -> fișierul din folderul înregistrării
FILES = {"mp4": "program.mp4", "mov": "program.mov", "webm": "program.webm", "gif": "program.gif",
         "vertical.mp4": "vertical.mp4", "edl": "timeline.edl", "csv": "cuts.csv",
         "final.mp4": "final.mp4", "final.xml": "final.xml",
         "markers.csv": "markers.csv", "markers.edl": "markers_resolve.edl"}
MADE_AT_STOP = ("mp4", "edl", "csv", "final.mp4", "final.xml", "markers.csv", "markers.edl")
VERTICAL = (720, 1280)  # TikTok / Reels
GIF_SECONDS = 10


def csv(cuts, total):
    rows = ["taietura,camera,start_s,end_s,durata_s"]
    for i, (start, end, cam) in enumerate(nle.segments(cuts, total), 1):
        rows.append(f"{i},{cam},{start / FPS:.1f},{end / FPS:.1f},{(end - start) / FPS:.1f}")
    return "\n".join(rows) + "\n"


def frames_of(path):
    import cv2

    video = cv2.VideoCapture(str(path))
    try:
        while True:
            ok, frame = video.read()
            if not ok:
                return
            yield frame
    finally:
        video.release()


def open_writer(path, size):
    import cv2

    for codec in ("avc1", "mp4v"):  # H.264 dacă se poate (pe Linux, OpenCV nu îl are)
        out = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*codec), FPS, size)
        if out.isOpened():
            return out
    raise RuntimeError("nu pot scrie " + Path(path).name)


def render(folder, cuts, total):
    """Montajul rafinat, din fișierele camerelor (toate pornesc în același moment)."""
    readers = {cam: frames_of(folder / f"cam{cam}.mp4") for cam in {cam for _, cam in cuts}}
    out = open_writer(folder / "final.mp4", SIZE)
    starts, live, last = dict(cuts), None, None
    for i in range(total):
        live = starts.get(i, live)
        for cam, reader in readers.items():
            frame = next(reader, None)
            if cam == live and frame is not None:
                last = frame
        if last is not None:
            out.write(last)
    out.release()


def convert(source, target, fmt):
    """Face din program.mp4 formatul cerut. Scrie întâi alături, ca să nu rămână fișiere pe jumătate."""
    import cv2

    partial = target.with_name("tmp-" + target.name)
    if fmt == "gif":  # scurt și mic: primele secunde, 5 cadre/s
        from PIL import Image

        images = []
        for i, frame in enumerate(frames_of(source)):
            if i >= GIF_SECONDS * FPS:
                break
            if i % 2 == 0:
                images.append(Image.fromarray(cv2.cvtColor(cv2.resize(frame, (320, 180)), cv2.COLOR_BGR2RGB)))
        images[0].save(partial, save_all=True, append_images=images[1:], duration=round(2000 / FPS), loop=0)
    else:
        size = VERTICAL if fmt == "vertical.mp4" else SIZE
        if fmt == "webm":
            out = cv2.VideoWriter(str(partial), cv2.VideoWriter_fourcc(*"VP80"), FPS, size)
            if not out.isOpened():
                raise RuntimeError("nu pot scrie webm")
        else:
            out = open_writer(partial, size)
        for frame in frames_of(source):
            if fmt == "vertical.mp4":  # decupăm mijlocul 9:16
                height, width = frame.shape[:2]
                crop = height * 9 // 16
                left = (width - crop) // 2
                frame = cv2.resize(frame[:, left:left + crop], size)
            out.write(frame)
        out.release()
    partial.replace(target)


class Recorder:
    def __init__(self, sources):
        """sources() -> (camera_live, {camera: jpeg}, (scoruri, fețe, camera_largă))"""
        self.sources = sources
        self.lock = threading.Lock()
        self.stopping = threading.Event()
        self.thread = None
        # după o repornire, ultima înregistrare rămâne descărcabilă
        previous = sorted(ROOT.glob("*.zip"))
        self.folder = previous[-1].with_suffix("") if previous else None
        self.frames = 0
        self.error = None

    def export(self, fmt):
        """Calea fișierului în formatul cerut (convertit la prima cerere) sau None."""
        with self.lock:
            if self.status()["recording"] or not self.folder:
                return None
            if fmt == "zip":
                archive = self.folder.with_suffix(".zip")
                return archive if archive.exists() else None
            target, source = self.folder / FILES[fmt], self.folder / FILES["mp4"]
            if not target.exists() and fmt not in MADE_AT_STOP and source.exists():
                convert(source, target, fmt)
            return target if target.exists() else None

    def status(self):
        active = bool(self.thread and self.thread.is_alive())
        done = not active and self.folder and (self.folder.with_suffix(".zip")).exists()
        return {"recording": active, "seconds": round(self.frames / FPS, 1),
                "download": "/recording.zip" if done else None, "error": self.error}

    def start(self):
        with self.lock:
            if not self.status()["recording"]:
                import cv2  # noqa: F401  (eroare clară dacă lipsește)
                self.folder = ROOT / datetime.now().strftime("%Y%m%d-%H%M%S")
                self.folder.mkdir(parents=True, exist_ok=True)
                self.frames, self.error = 0, None
                self.stopping.clear()
                self.thread = threading.Thread(target=self._run, daemon=True)
                self.thread.start()
        return self.status()

    def stop(self):
        with self.lock:
            if self.thread:
                self.stopping.set()
                self.thread.join()
        return self.status()

    def _run(self):
        import cv2
        import numpy as np

        black = np.zeros((SIZE[1], SIZE[0], 3), np.uint8)
        writers, last, cuts, log = {}, {}, [], []

        def writer(name):
            return open_writer(self.folder / name, SIZE)

        def fit(jpeg):
            """Încadrează imaginea (și cea verticală) în SIZE, cu benzi negre."""
            image = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)
            if image is None:
                return None
            h, w = image.shape[:2]
            scale = min(SIZE[0] / w, SIZE[1] / h)
            image = cv2.resize(image, (int(w * scale), int(h * scale)))
            h, w = image.shape[:2]
            frame = black.copy()
            top, left = (SIZE[1] - h) // 2, (SIZE[0] - w) // 2
            frame[top:top + h, left:left + w] = image
            return frame

        try:
            writers["program"] = writer("program.mp4")
            started = time.monotonic()
            while not self.stopping.is_set():
                live, jpegs, (scores, faces, wide) = self.sources()
                for cam, jpeg in jpegs.items():
                    frame = fit(jpeg)
                    if frame is None:
                        continue
                    last[cam] = frame
                    if cam not in writers:  # cameră intrată mai târziu: negru până acum
                        writers[cam] = writer(f"cam{cam}.mp4")
                        for _ in range(self.frames):
                            writers[cam].write(black)
                # dacă am rămas în urmă, repetăm cadrul: durata rămâne cea reală
                due = int((time.monotonic() - started) * FPS) + 1
                while self.frames < due:
                    if live in last and (not cuts or cuts[-1][1] != live):
                        cuts.append((self.frames, live))
                    for cam, out in writers.items():
                        out.write(last.get(live if cam == "program" else cam, black))
                    log.append(({c: s for c, s in scores.items() if c in writers}, faces, wide))
                    self.frames += 1
                self.stopping.wait(1 / FPS)
        except Exception as e:
            self.error = repr(e)
            print("înregistrare:", self.error)
        finally:
            for out in writers.values():
                out.release()

        def save(name, text):
            (self.folder / name).write_text(text, encoding="utf-8")

        try:
            total, title = len(log), self.folder.name
            save("scores.json", json.dumps(log))  # primul: rămâne chiar dacă restul eșuează
            save("cuts.csv", csv(cuts, total))
            save("timeline.edl", nle.edl(title, cuts, total, FPS))
            save("timeline.xml", nle.premiere_xml(self.folder, title + " live", cuts, log, FPS, SIZE))
            final = refine(log, FPS)  # rafinarea: aceleași reguli, dar cu tot filmul în față
            marks = nle.markers(final, log, FPS)
            save("final.xml", nle.premiere_xml(self.folder, title + " final", final, log, FPS, SIZE))
            save("markers.csv", nle.markers_csv(marks, FPS))
            save("markers_resolve.edl", nle.resolve_markers(title, marks, FPS))
            save("CITESTE.txt", nle.GUIDE)
            render(self.folder, final, total)
        except Exception as e:
            self.error = repr(e)
            print("export:", self.error)
        archive = self.folder.with_suffix(".zip")
        partial = self.folder.with_suffix(".part")
        with zipfile.ZipFile(partial, "w") as z:  # fără compresie: MP4 e deja comprimat
            for file in sorted(self.folder.iterdir()):
                z.write(file, f"{self.folder.name}/{file.name}")
        partial.rename(archive)

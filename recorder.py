"""Înregistrare și export pentru editare (Premiere, DaVinci). Fără sunet.

Într-o înregistrare:
  cam1.mp4, cam2.mp4 ...  câte un fișier pe cameră, toate pornesc în același moment
  program.mp4             montajul regizorului (mereu camera live)
  timeline.xml            aceleași tăieturi, ca secvență editabilă (Final Cut Pro XML)
"""
import threading
import time
import zipfile
from datetime import datetime
from pathlib import Path
from xml.sax.saxutils import escape

FPS = 10
SIZE = (640, 360)
ROOT = Path(__file__).parent / "recordings"


def timeline_xml(folder, cuts, total):
    """cuts = [(cadrul de început, camera)]; întoarce XML pe care Premiere îl importă."""
    rate = f"<rate><timebase>{FPS}</timebase><ntsc>FALSE</ntsc></rate>"
    clips, seen = [], set()
    for i, (start, cam) in enumerate(cuts):
        end = cuts[i + 1][0] if i + 1 < len(cuts) else total
        name = f"cam{cam}.mp4"
        if cam in seen:
            source = f'<file id="file{cam}"/>'
        else:
            seen.add(cam)
            url = escape((folder / name).resolve().as_uri())
            source = (f'<file id="file{cam}"><name>{name}</name><pathurl>{url}</pathurl>{rate}'
                      f'<duration>{total}</duration><media><video/></media></file>')
        clips.append(f'<clipitem id="cut{i + 1}"><name>{name}</name><duration>{total}</duration>{rate}'
                     f'<start>{start}</start><end>{end}</end><in>{start}</in><out>{end}</out>{source}</clipitem>')
    return ('<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE xmeml>\n<xmeml version="4">'
            f'<sequence id="program"><name>{escape(folder.name)}</name><duration>{total}</duration>{rate}'
            f'<media><video><format><samplecharacteristics><width>{SIZE[0]}</width><height>{SIZE[1]}</height>'
            '</samplecharacteristics></format>'
            f'<track>{"".join(clips)}</track></video></media></sequence></xmeml>\n')


class Recorder:
    def __init__(self, sources):
        """sources() -> (camera_live, {camera: jpeg})"""
        self.sources = sources
        self.lock = threading.Lock()
        self.stopping = threading.Event()
        self.thread = None
        # după o repornire, ultima înregistrare rămâne descărcabilă
        previous = sorted(ROOT.glob("*.zip"))
        self.folder = previous[-1].with_suffix("") if previous else None
        self.frames = 0
        self.error = None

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
        writers, last, cuts = {}, {}, []

        def writer(name):
            path = str(self.folder / name)
            for codec in ("avc1", "mp4v"):  # H.264 dacă se poate
                out = cv2.VideoWriter(path, cv2.VideoWriter_fourcc(*codec), FPS, SIZE)
                if out.isOpened():
                    return out
            raise RuntimeError("nu pot scrie MP4")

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
                live, jpegs = self.sources()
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
                    self.frames += 1
                self.stopping.wait(1 / FPS)
        except Exception as e:
            self.error = repr(e)
            print("înregistrare:", self.error)
        finally:
            for out in writers.values():
                out.release()

        (self.folder / "timeline.xml").write_text(timeline_xml(self.folder, cuts, self.frames), encoding="utf-8")
        archive = self.folder.with_suffix(".zip")
        partial = self.folder.with_suffix(".part")
        with zipfile.ZipFile(partial, "w") as z:  # fără compresie: MP4 e deja comprimat
            for file in sorted(self.folder.iterdir()):
                z.write(file, f"{self.folder.name}/{file.name}")
        partial.rename(archive)

"""Înregistrare și export pentru editare (Premiere, DaVinci), cu audio sincronizat.

Într-o înregistrare:
  cam1.mp4, cam2.mp4 ...  câte un fișier pe cameră, toate pornesc în același moment
  program.mp4             montajul regizorului (mereu camera live)
  timeline.xml, final.xml secvențe editabile pentru Premiere: piste multiple și marcaje (nle.py)
  audio_cam*.wav, audio_program.wav, audio_final.wav piste PCM 48 kHz mono pentru editare
  markers*.*, timeline.edl, cuts.csv   marcaje și tăieturi pentru Resolve/Avid și ca tabel
La cerere, din program.mp4: mov, webm, gif și vertical 9:16.
"""
import json
import os
import shutil
import subprocess
import threading
import time
import wave
import zipfile
from datetime import datetime
from pathlib import Path

import nle
try:
    from fx import bleep as fx_bleep, render as fx_render, timeline as fx_timeline
except ImportError:  # fără numpy/OpenCV
    fx_bleep = fx_render = fx_timeline = None
try:
    from ai.edit import refine  # același regizor ca în live, pe tot filmul
except ImportError:  # fără numpy
    from montage import refine

FPS = 30
SIZE = (1920, 1080)  # master Full HD; camerele care nu pot 1080p sunt scalate în acest canvas
AUDIO_RATE = 48000
ROOT = Path(__file__).parent.parent / "recordings"  # în rădăcina repo-ului, ca înainte de mutarea în app/

# format din adresă -> fișierul din folderul înregistrării
FILES = {"mp4": "program.mp4", "mov": "program.mov", "webm": "program.webm", "gif": "program.gif",
         "vertical.mp4": "vertical.mp4", "edl": "timeline.edl", "csv": "cuts.csv",
         "final.mp4": "final.mp4", "final.xml": "final.xml",
         "markers.csv": "markers.csv", "markers.edl": "markers_resolve.edl",
         # cu efecte (generate la cerere din fx_events.json, ?captions=0&censor=0&edits=0 le scot)
         "final_fx.mp4": "final_fx.mp4", "captions.srt": "captions.srt", "audio_fx.wav": "audio_final_fx.wav",
         "fx.zip": "recording_fx.zip"}
MADE_AT_STOP = ("mp4", "edl", "csv", "final.mp4", "final.xml", "markers.csv", "markers.edl")
VERTICAL = (720, 1280)  # TikTok / Reels
GIF_SECONDS = 10
FX_TAIL = float(os.environ.get("FX_TAIL", 12.0))  # s după oprire în care mai strângem evenimente: Whisper pe CPU livrează cuvintele cu ~7 s întârziere medie, p90 12 s
FX_GROUPS = ("captions", "censor", "edits")


def _fx_events(folder):
    return json.loads((folder / "fx_events.json").read_text(encoding="utf-8"))


def _fx_variant(groups):
    return "".join(f"_no{g}" for g in FX_GROUPS if not groups.get(g, True))


def srt(data):
    """Subtitrări mascate (evenimentele "caption") din fx_events.json."""
    caps = sorted((e for e in data["events"] if e["kind"] == "caption" and e["data"].get("text")), key=lambda e: e["t0"])
    dur, rows = data["total"] / data["fps"], []

    def ts(t):
        ms = round(max(0, t) * 1000)
        return f"{ms // 3600000:02}:{ms // 60000 % 60:02}:{ms // 1000 % 60:02},{ms % 1000:03}"
    for i, e in enumerate(caps):
        a, b = e["t0"], min(e["t1"], dur)
        if i + 1 < len(caps) and caps[i + 1]["t0"] > a:  # fără suprapuneri
            b = min(b, caps[i + 1]["t0"])
        if a < dur and b > a:
            rows.append(f"{len(rows) + 1}\n{ts(a)} --> {ts(b)}\n{e['data']['text']}\n")
    return "\n".join(rows)


def _active(events, t, cam):
    return [e for e in events if e["t0"] <= t <= e["t1"] and e["cam"] == cam]


def render_fx(folder, groups, target):
    """final.mp4 + efectele din fx_events.json (render.draw pe fiecare cadru, bip peste "bleep") -> target."""
    data = _fx_events(folder)
    fps, total = data["fps"], data["total"]
    events = [e for e in data["events"] if e["kind"] in fx_render.KINDS and groups.get(fx_render.GROUPS[e["kind"]], True)]
    starts, live = dict(data["cuts"]), None
    partial = target.with_name("tmp-" + target.name)
    out = open_writer(partial, SIZE)
    for i, frame in enumerate(frames_of(folder / "final.mp4")):
        live = starts.get(i, live)
        t = i / fps
        cam_ev, all_ev = _active(events, t, live), _active(events, t, None)
        if cam_ev and str(live) in data["rects"]:  # imaginea camerei e doar în dreptunghiul ei (benzi negre în jur)
            x, y, w, h = data["rects"][str(live)]
            frame = frame.copy()
            frame[y:y + h, x:x + w] = fx_render.draw(frame[y:y + h, x:x + w], cam_ev, t)
        elif cam_ev:
            frame = fx_render.draw(frame, cam_ev, t)
        if all_ev:
            frame = fx_render.draw(frame, all_ev, t)
        out.write(frame)
    out.release()
    import numpy as np

    wav = folder / "audio_final.wav"
    if wav.exists():
        with wave.open(str(wav)) as w:
            rate = w.getframerate()
            pcm = np.frombuffer(w.readframes(w.getnframes()), np.int16)
        beeps = [(e["t0"], e["t1"]) for e in events if e["kind"] == "bleep"]
        pcm = fx_bleep.apply(pcm, rate, beeps, align=True)
        fx_wav = folder / ("audio_final_fx" + _fx_variant(groups) + ".wav")
        _write_wav(fx_wav, pcm)
        _mux_audio(partial, fx_wav)
    partial.replace(target)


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


def _audio_tracks(chunks_by_cam, started, ended):
    """Pune chunk-urile PCM pe aceeași axă temporală cu filmarea."""
    import numpy as np

    total = max(0, round((ended - started) * AUDIO_RATE))
    tracks = {}
    for cam, chunks in chunks_by_cam.items():
        out = np.zeros(total, dtype=np.int16)
        previous_end = 0
        for taken, samples, rate in sorted(chunks, key=lambda item: item[0]):
            samples = np.asarray(samples, dtype=np.int16).reshape(-1)
            if rate != AUDIO_RATE and len(samples):
                x = np.linspace(0, 1, len(samples), endpoint=False)
                y = np.linspace(0, 1, round(len(samples) * AUDIO_RATE / rate), endpoint=False)
                samples = np.interp(y, x, samples).astype(np.int16)
            a = round((taken - started) * AUDIO_RATE)
            b = a + len(samples)
            # PTS-urile sunt continue. Dacă există un mic gol, interpolăm între margini
            # în loc să inserăm tăcere digitală; asta elimină pocniturile/robotizarea.
            if a > previous_end and previous_end > 0 and a - previous_end <= round(.25 * AUDIO_RATE) and a <= total:
                gap = a - previous_end
                out[previous_end:a] = np.linspace(out[previous_end - 1], samples[0], gap, dtype=np.float64).astype(np.int16)
            if a < previous_end:
                samples = samples[previous_end - a:]
                a = previous_end
                b = a + len(samples)
            lo, hi = max(0, a), min(total, b)
            if hi > lo:
                out[lo:hi] = samples[lo - a:hi - a]
                previous_end = max(previous_end, hi)
        tracks[cam] = out
    return tracks


def _write_wav(path, samples):
    import numpy as np

    samples = np.asarray(samples, dtype=np.int16)
    with wave.open(str(path), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(AUDIO_RATE)
        out.writeframes(samples.tobytes())


def _program_audio(tracks, cuts, total_frames):
    import numpy as np

    out = np.zeros(round(total_frames / FPS * AUDIO_RATE), dtype=np.int16)
    fade = round(0.02 * AUDIO_RATE)  # 20 ms: fără click între camere
    for start, end, cam in nle.segments(cuts, total_frames):
        source = tracks.get(cam)
        if source is None:
            continue
        a, b = round(start / FPS * AUDIO_RATE), round(end / FPS * AUDIO_RATE)
        b = min(b, len(out))
        if b <= a:
            continue
        length = min(b - a, len(source) - a)
        if length <= 0:
            continue
        out[a:a + length] = source[a:a + length]
        edge = min(fade, length // 2)
        if edge:
            out[a:a + edge] = (out[a:a + edge].astype(np.float32) * np.linspace(0, 1, edge)).astype(np.int16)
            out[a + length - edge:a + length] = (out[a + length - edge:a + length].astype(np.float32) * np.linspace(1, 0, edge)).astype(np.int16)
    return out


def _mux_audio(video, audio):
    """Mux AAC peste video-ul deja encodat, fără să recodeze imaginea."""
    if not audio.exists() or not video.exists():
        return
    temp = video.with_name("tmp-audio-" + video.name)
    if not shutil.which("ffmpeg"):  # fără ffmpeg instalat: PyAV (vine cu aiortc)
        try:
            _mux_av(video, audio, temp)
            temp.replace(video)
        except ImportError:
            print("ATENȚIE: video fără sunet; lipsesc și ffmpeg și PyAV (pip install av). Sunetul e în audio_*.wav")
        finally:
            temp.unlink(missing_ok=True)
        return
    try:
        subprocess.run([
            "ffmpeg", "-loglevel", "error", "-y", "-i", str(video), "-i", str(audio),
            "-map", "0:v:0", "-map", "1:a:0", "-c:v", "copy", "-c:a", "aac",
            "-b:a", "192k", "-ar", str(AUDIO_RATE), "-ac", "1",
            "-af", "aresample=async=1:first_pts=0", "-shortest", str(temp),
        ], check=True, capture_output=True)
        temp.replace(video)
    finally:
        temp.unlink(missing_ok=True)


def _mux_av(video, audio, temp):
    """Ca ffmpeg mai sus: imaginea copiată fără recodare, sunetul din WAV codat AAC."""
    import wave

    import av
    import numpy as np

    with wave.open(str(audio)) as w:
        rate = w.getframerate()
        pcm = np.frombuffer(w.readframes(w.getnframes()), np.int16)
    with av.open(str(video)) as src, av.open(str(temp), "w", format="mov" if video.suffix == ".mov" else "mp4") as dst:
        vin = src.streams.video[0]
        vout = dst.add_stream_from_template(vin)
        aout = dst.add_stream("aac", rate=rate, layout="mono")
        aout.bit_rate = 192000
        seconds = float(vin.duration * vin.time_base) if vin.duration else len(pcm) / rate
        pcm = pcm[:round(seconds * rate)]  # ca -shortest
        packets = (p for p in src.demux(vin) if p.dts is not None)
        step, sent = 1024, 0
        for packet in packets:
            # sunetul merge alături de imagine (intercalat), nu tot la final
            until = min(len(pcm), round(float(packet.dts * packet.time_base) * rate) + rate)
            while sent < until:
                frame = av.AudioFrame.from_ndarray(pcm[sent:sent + step].reshape(1, -1), format="s16", layout="mono")
                frame.sample_rate, frame.pts = rate, sent
                for out in aout.encode(frame):
                    dst.mux(out)
                sent += step
            packet.stream = vout
            dst.mux(packet)
        while sent < len(pcm):
            frame = av.AudioFrame.from_ndarray(pcm[sent:sent + step].reshape(1, -1), format="s16", layout="mono")
            frame.sample_rate, frame.pts = rate, sent
            for out in aout.encode(frame):
                dst.mux(out)
            sent += step
        for out in aout.encode(None):
            dst.mux(out)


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
    def __init__(self, sources, audio_sources=None, boring_source=None, audio_start=None, fx_shift=None):
        """sources() -> video; audio_sources(start, end) -> PCM chunk-uri pe cameră."""
        self.sources = sources
        self.audio_sources = audio_sources
        self.boring_source = boring_source  # boring(now) -> [(început, sfârșit)] în ceasul monotonic
        self.audio_start = audio_start
        self.fx_shift = fx_shift or (lambda: 0.0)  # imaginea înregistrată la t e filmată la t - shift (ceasul evenimentelor)
        self.lock = threading.Lock()
        self.stopping = threading.Event()
        self.thread = None
        # după o repornire, ultima înregistrare rămâne descărcabilă
        previous = sorted(ROOT.glob("*.zip"))
        self.folder = previous[-1].with_suffix("") if previous else None
        self.frames = 0
        self.error = None
        self.started_at = 0.0

    def export(self, fmt, groups=None):
        """Calea fișierului în formatul cerut (convertit la prima cerere) sau None. groups: {"captions": False, ...} doar pentru final_fx.mp4."""
        with self.lock:
            if (self.thread and self.thread.is_alive()) or not self.folder:  # nici cât se salvează
                return None
            if fmt == "zip":
                archive = self.folder.with_suffix(".zip")
                return archive if archive.exists() else None
            if fmt in ("final_fx.mp4", "captions.srt", "audio_fx.wav", "fx.zip"):
                return self._export_fx(fmt, groups or {})
            target, source = self.folder / FILES[fmt], self.folder / FILES["mp4"]
            if not target.exists() and fmt not in MADE_AT_STOP and source.exists():
                convert(source, target, fmt)
                if fmt in ("mov", "vertical.mp4"):  # OpenCV scrie doar imaginea
                    _mux_audio(target, self.folder / "audio_program.wav")
            return target if target.exists() else None

    def _export_fx(self, fmt, groups):
        folder = self.folder
        if not fx_render or not (folder / "fx_events.json").exists() or not (folder / "final.mp4").exists():
            return None
        var = _fx_variant(groups)
        mp4 = folder / f"final_fx{var}.mp4"
        if fmt == "captions.srt":
            target = folder / "captions.srt"
            if not target.exists():
                target.write_text(srt(_fx_events(folder)), encoding="utf-8")
            return target
        if not mp4.exists():
            render_fx(folder, groups, mp4)
        if fmt == "final_fx.mp4":
            return mp4
        if fmt == "audio_fx.wav":
            wav = folder / f"audio_final_fx{var}.wav"
            return wav if wav.exists() else None
        target = folder / "recording_fx.zip"
        if not target.exists():
            self._export_fx("captions.srt", {})
            with zipfile.ZipFile(target.with_name("tmp-" + target.name), "w") as z:
                for name in (mp4.name, "captions.srt", "fx_events.json", f"audio_final_fx{var}.wav"):
                    if (folder / name).exists():
                        z.write(folder / name, f"{folder.name}/{name}")
            target.with_name("tmp-" + target.name).replace(target)
        return target

    def status(self):
        active = bool(self.thread and self.thread.is_alive())
        done = not active and self.folder and (self.folder.with_suffix(".zip")).exists()
        saving = active and self.stopping.is_set()  # filmarea s-a oprit, exportul încă lucrează
        return {"recording": active and not saving, "saving": saving, "seconds": round(self.frames / FPS, 1),
                "download": "/recording.zip" if done else None, "error": self.error}

    def start(self):
        with self.lock:
            if not (self.thread and self.thread.is_alive()):  # nici în timpul salvării
                import cv2  # noqa: F401  (eroare clară dacă lipsește)
                self.folder = ROOT / datetime.now().strftime("%Y%m%d-%H%M%S")
                self.folder.mkdir(parents=True, exist_ok=True)
                self.frames, self.error = 0, None
                self.started_at = time.monotonic()
                if fx_timeline:
                    fx_timeline.record(True)
                if self.audio_start:
                    self.audio_start(self.started_at)
                self.stopping.clear()
                self.thread = threading.Thread(target=self._run, daemon=True)
                self.thread.start()
        return self.status()

    def stop(self, wait=False):
        """Oprește filmarea; salvarea (montaj, sunet, zip) continuă în fundal. status()["saving"] cât lucrează."""
        with self.lock:
            if self.thread:
                self.stopping.set()
                if wait:
                    self.thread.join()
        return self.status()

    def _save_fx(self, stopped, final, log, cuts, rects):
        """Toate evenimentele fx din timpul filmării, în secunde de la începutul filmului, pentru exporturi refăcute oricând."""
        if not fx_timeline:
            return
        time.sleep(max(0.0, stopped + FX_TAIL - time.monotonic()))  # cuvintele întârziate (Whisper) ajung pe axă
        shift, total = self.fx_shift(), len(log)
        dur = total / FPS
        events = []
        for e in fx_timeline.recorded():
            a, b = e["t0"] - self.started_at + shift, e["t1"] - self.started_at + shift
            if b >= 0 and a <= dur:
                events.append({**e, "mono_t0": e["t0"], "mono_t1": e["t1"], "t0": a, "t1": b})
        data = {"started": self.started_at, "shift": shift, "fps": FPS, "total": total, "cuts": final or cuts,
                "live_cuts": cuts, "rects": {str(c): r for c, r in rects.items()}, "events": events}
        (self.folder / "fx_events.json").write_text(json.dumps(data), encoding="utf-8")

    def _run(self):
        import cv2
        import numpy as np

        black = np.zeros((SIZE[1], SIZE[0], 3), np.uint8)
        writers, last, cuts, log, rects, final = {}, {}, [], [], {}, None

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
            return frame, [left, top, w, h]

        try:
            writers["program"] = writer("program.mp4")
            started = self.started_at
            while not self.stopping.is_set():
                live, jpegs, (scores, faces, wide) = self.sources()
                for cam, jpeg in jpegs.items():
                    fitted = fit(jpeg)
                    if fitted is None:
                        continue
                    frame, rects[cam] = fitted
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
            stopped = time.monotonic()
            for out in writers.values():
                out.release()

        # Audio-ul este scris după ce avem durata video, apoi este muxat fără să atingem imaginea.
        audio_tracks = {}
        if self.audio_sources:
            try:
                chunks = self.audio_sources(self.started_at, time.monotonic())
                audio_tracks = _audio_tracks(chunks, self.started_at, time.monotonic())
                for cam, samples in audio_tracks.items():
                    _write_wav(self.folder / f"audio_cam{cam}.wav", samples)
                if audio_tracks:
                    live_audio = _program_audio(audio_tracks, cuts, self.frames)
                    _write_wav(self.folder / "audio_program.wav", live_audio)
                    for cam in audio_tracks:
                        _mux_audio(self.folder / f"cam{cam}.mp4", self.folder / f"audio_cam{cam}.wav")
                    _mux_audio(self.folder / "program.mp4", self.folder / "audio_program.wav")
            except Exception as e:
                print("audio export:", repr(e))

        def save(name, text):
            (self.folder / name).write_text(text, encoding="utf-8")

        try:
            total, title = len(log), self.folder.name
            save("scores.json", json.dumps(log))  # primul: rămâne chiar dacă restul eșuează
            save("cuts.csv", csv(cuts, total))
            save("timeline.edl", nle.edl(title, cuts, total, FPS))
            save("timeline.xml", nle.premiere_xml(self.folder, title + " live", cuts, log, FPS, SIZE, "audio_program.wav"))
            final = refine(log, FPS)  # rafinarea: aceleași reguli, dar cu tot filmul în față
            boring = []
            if self.boring_source:  # în cadre, doar partea din timpul înregistrării
                for a, b in self.boring_source(stopped):
                    a, b = max(0, round((a - self.started_at) * FPS)), min(total, round((b - self.started_at) * FPS))
                    if b - a >= FPS:
                        boring.append((a, b))
            marks = nle.markers(final, log, FPS, boring)
            if audio_tracks:  # înaintea XML-ului, ca să-l poată pune pe pistă
                _write_wav(self.folder / "audio_final.wav", _program_audio(audio_tracks, final, total))
            save("final.xml", nle.premiere_xml(self.folder, title + " final", final, log, FPS, SIZE, "audio_final.wav", boring))
            save("markers.csv", nle.markers_csv(marks, FPS))
            save("markers_resolve.edl", nle.resolve_markers(title, marks, FPS))
            save("CITESTE.txt", nle.GUIDE)
            render(self.folder, final, total)
            if audio_tracks:
                _mux_audio(self.folder / "final.mp4", self.folder / "audio_final.wav")
        except Exception as e:
            self.error = repr(e)
            print("export:", self.error)
        try:
            self._save_fx(stopped, final, log, cuts, rects)
        except Exception as e:
            print("fx_events:", repr(e))
        if fx_timeline:
            fx_timeline.record(False)
        archive = self.folder.with_suffix(".zip")
        partial = self.folder.with_suffix(".part")
        with zipfile.ZipFile(partial, "w") as z:  # fără compresie: MP4 e deja comprimat
            for file in sorted(self.folder.iterdir()):
                z.write(file, f"{self.folder.name}/{file.name}")
        partial.rename(archive)

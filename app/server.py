"""Server HTTPS: primește cadre de la telefoane și le arată pe dashboard.

Rulare: python3 server.py   (contractul API e în PLAN.md)
"""
import json
import mimetypes
import multiprocessing
import os
import shutil
import socket
import ssl
import subprocess
import sys
import threading
import time
from collections import deque
from concurrent.futures import ProcessPoolExecutor
from functools import lru_cache
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from ai import director
try:
    from ai import scene  # cere numpy; fără .venv serverul merge fără analiza feței
except ModuleNotFoundError:
    scene = None
try:
    from ai.edit import LAG, Editor  # regizorul cu buffer (ai/edit.py): decide pentru acum - LAG, văzând LAG s în viitor
except ImportError:  # fără numpy: regizorul vechi, fără buffer
    from montage import Editor
    LAG = 0.0
LAG = float(os.environ.get("LAG", LAG))  # LAG=60 python server.py pentru un buffer mai lung
from recorder import FILES, Recorder

try:
    import rtc  # WebRTC (WEBRTC.md); serverul merge și fără el
except ImportError as e:
    rtc = None
    if e.name != "rtc":
        print("WebRTC e oprit, lipsește:", e.name)

try:  # efecte live (fx/): dacă lipsesc dependențele sau FX=0, serverul merge fără ele
    if os.environ.get("FX", "1") == "0":
        raise ImportError("FX=0")
    from fx import engine as fx_engine, render as fx_render, timeline as fx_timeline, transcribe as fx_transcribe
except Exception as e:
    fx_engine = fx_render = fx_timeline = fx_transcribe = None
    FX_OFF = repr(e)
else:
    FX_OFF = None

ROOT = Path(__file__).parent
HOST = os.environ.get("HOST", "0.0.0.0")
PORT = int(os.environ.get("PORT", "8443"))
MAX_FRAME = 2_000_000
STALE_MS = 3000
FACE_WORKERS = max(1, min(4, (os.cpu_count() or 2) - 4))  # lăsăm loc pentru video și server
FX_WORKERS = max(1, int(os.environ.get("FX_WORKERS", "2")))
# analize pe secundă pe cameră: HI = camera live și următoarea aleasă de regie, LO = restul (mai des doar arde procesorul)
FACE_FPS_HI = float(os.environ.get("FACE_FPS_HI", "25"))
FACE_FPS_LO = float(os.environ.get("FACE_FPS_LO") or os.environ.get("ANALYSIS_FPS", "8"))
FX_FPS_HI = float(os.environ.get("FX_FPS_HI", "15"))
FX_FPS_LO = float(os.environ.get("FX_FPS_LO") or os.environ.get("FX_FPS", "4"))
ANALYSIS_FPS, FX_FPS = FACE_FPS_LO, FX_FPS_LO  # nume vechi
analysis_count = {"faces": {}, "fx": {}}  # cam -> câte cadre trimise la analiză (debug/test)


def _worker_init():
    """Fiecare proces de analiză cu un singur fir: 4 procese x toate nucleele = procesor sufocat."""
    for name in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "VECLIB_MAXIMUM_THREADS"):
        os.environ[name] = "1"
    try:
        import cv2
        cv2.setNumThreads(1)
    except ImportError:
        pass
RESERVE = 60  # secunde cât un număr dat prin /join rămâne al acelui telefon

# sincronizare: toate camerele sunt redate cu aceeași întârziere, după cea mai lentă
MIN_DELAY, MAX_DELAY = 0.15, 0.6 # secunde; sincronizare fără senzația de video întârziat
JITTER = 0.08                    # rezervă mică peste drumul telefon -> server
WEAK_RTT = 1200                  # ms; peste atât camera e "slabă" și nu le mai trage pe celelalte
# calitatea cerută tuturor telefoanelor, aleasă după cel mai mare ping
PROFILES = {
    "good":   {"width": 640, "quality": 0.6,  "interval": 125},
    "medium": {"width": 480, "quality": 0.5,  "interval": 150},
    "low":    {"width": 360, "quality": 0.45, "interval": 200},
}

lock = threading.Lock()
cameras = {}  # id -> {"jpeg", "voice", "time"}
audio_history = {}  # id -> PCM chunks (timestamp, int16 mono, sample rate)
audio_capture = False
faces = {}    # id -> 0..1, cât de mult vorbește fața (din ai/face.py)
manual = None  # camera aleasă de om; None = automat
commands = {}  # id -> comandă în așteptare
live = None
editor = Editor(LAG) if LAG else Editor()
wide = None   # camera cu cadrul larg (toți în imagine), aleasă de om
wide_guess = None  # ghicită de ai/scene (≥2 fețe mici), folosită doar dacă omul n-a ales
reserved = {}  # id -> când a fost dat prin /join
snapshot = {"live": None, "mode": "auto", "cameras": []}
screen_time = {}  # id -> secunde petrecute live
senders = {}      # id -> (ip, moment), ca să prindem două telefoane pe același număr
conflicts = {}    # id -> momentul ultimului conflict
delay = LAG or MIN_DELAY  # cu buffer: fix, ca imaginea să se potrivească cu decizia regizorului
FRAME_KEEP = int((max(LAG, MAX_DELAY) + 1.5) * 30)  # cadre păstrate pe cameră (30 fps)
history = deque(maxlen=int((LAG + 3) / 0.1))
BRAIN_SECONDS = 30
brain = deque(maxlen=int(BRAIN_SECONDS / 0.1))  # (moment, scoruri, voce pe cameră, camera din emisie) pentru /regie  # (moment, scoruri, fețe, larg) la fiecare tick
profile = "good"
calm_since = 0.0  # de când ping-ul permite o calitate mai bună
heard = {}        # id -> ultimul moment cu sunet (volum > 0)
NO_MIC = 5        # secunde de volum 0 după care considerăm microfonul mort
muted = set()     # camere despre care am avertizat deja
silent_since = {} # id -> de când vine doar volum 0


def frame_and_time(cam):
    """Ca frame_at, dar cu momentul filmării (ceasul efectelor): (jpeg, taken) sau None."""
    c = cameras.get(cam)
    if not c:
        return None
    target = time.monotonic() - delay
    with lock:
        frames = list(c["frames"])
    taken, jpeg = next(((t, j) for t, j in reversed(frames) if t <= target), frames[0])
    return jpeg, taken


def frame_at(cam):
    """Cel mai nou cadru mai vechi de `delay`, ca toate camerele să arate același moment."""
    found = frame_and_time(cam)
    return found[0] if found else None


def jpeg_size(jpeg):
    """(lățime, înălțime) din antetul JPEG, fără să decodăm imaginea."""
    i = 2
    while i + 9 < len(jpeg) and jpeg[i] == 0xFF:
        marker, length = jpeg[i + 1], int.from_bytes(jpeg[i + 2:i + 4], "big")
        if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
            return int.from_bytes(jpeg[i + 7:i + 9], "big"), int.from_bytes(jpeg[i + 5:i + 7], "big")
        i += 2 + length
    return None


@lru_cache(maxsize=64)
def preview(jpeg, width, quality):
    """Cadrul micșorat pentru regie: pe alt laptop, JPEG-urile 1080p umplu Wi-Fi-ul telefoanelor."""
    size = jpeg_size(jpeg)
    if not size or size[0] <= width:
        return jpeg
    try:
        import cv2
        import numpy as np
    except ImportError:
        return jpeg  # fără .venv trimitem originalul
    image = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_REDUCED_COLOR_2 if size[0] >= 2 * width else cv2.IMREAD_COLOR)
    height = round(image.shape[0] * width / image.shape[1])
    ok, small = cv2.imencode(".jpg", cv2.resize(image, (width, height), interpolation=cv2.INTER_AREA), [cv2.IMWRITE_JPEG_QUALITY, quality])
    return small.tobytes() if ok else jpeg


def record_sources():
    """Cadrele de acum `delay` secunde, cu scorurile de atunci: montajul final le vrea aliniate."""
    shot = snapshot
    jpegs = {c["id"]: frame_at(c["id"]) for c in shot["cameras"]}
    now_scores, now_faces = {c["id"]: c["score"] for c in shot["cameras"]}, {c["id"]: c["face"] for c in shot["cameras"]}
    target = time.monotonic() - delay
    with lock:
        past = next((h for h in reversed(history) if h[0] <= target), None)
    if past:  # o cameră venită de mai puțin de `delay` secunde ia scorul de acum
        info = ({**now_scores, **past[1]}, {**now_faces, **past[2]}, past[3])
    else:
        info = (now_scores, now_faces, shot["wide"])
    return shot["live"], {cam: jpeg for cam, jpeg in jpegs.items() if jpeg}, info


def record_audio(start, end):
    """Returnează audio-ul primit în timpul înregistrării, fără să-l consume."""
    global audio_capture
    with lock:
        # mutat cu `delay`, ca imaginea: cadrul înregistrat la t e filmat la t - delay
        result = {cam: [(taken + delay, pcm, rate) for taken, pcm, rate in chunks
                        if start - 0.25 <= taken + delay <= end + 0.25] for cam, chunks in audio_history.items()}
        result = {cam: chunks for cam, chunks in result.items() if chunks}
        audio_capture = False
        return result


def begin_audio_recording(start):
    """Pornește o captură audio nouă; păstrăm doar ultimele `delay` secunde, cele ale primelor cadre."""
    global audio_capture
    with lock:
        for chunks in audio_history.values():
            while chunks and chunks[0][0] < start - delay - 0.25:
                chunks.popleft()
        audio_capture = True


def record_boring(now):
    """Momentele plictisitoare, mutate cu întârzierea cu care sunt redate (și înregistrate) cadrele."""
    if scene is None:
        return []
    return [(a + delay, b + delay) for a, b in scene.boring(now)]


recorder = Recorder(record_sources, record_audio, record_boring, begin_audio_recording, lambda: delay)


def ingest(cam, jpeg, level, rtt, ip="webrtc", taken=None):
    """Un cadru nou de la o cameră, fie din POST /frame, fie din WebRTC (rtc.py)."""
    now = time.monotonic()
    with lock:
        last_ip, seen = senders.get(cam, (ip, now))
        if last_ip != ip and now - seen < STALE_MS / 1000:
            if now - conflicts.get(cam, -STALE_MS) >= STALE_MS / 1000:
                print(f"ATENȚIE: două telefoane folosesc cam={cam} ({last_ip} și {ip})")
            conflicts[cam] = now
        senders[cam] = (ip, now)
        voice = director.loudness(cam, level)
        if scene:
            scene.voice(cam, voice, now)  # microfonul spune dacă vorbește cineva; imaginea spune cine
        if level > 0:
            heard[cam] = now
            silent_since.pop(cam, None)
        elif now - silent_since.setdefault(cam, now) >= NO_MIC and cam not in muted:
            muted.add(cam)
            print(f"ATENȚIE: camera {cam} nu trimite sunet. Redeschideți pagina și permiteți microfonul.")
        old = cameras.get(cam)
        frames = old["frames"] if old else deque(maxlen=FRAME_KEEP)
        frames.append((taken if taken is not None else now - rtt / 2000, jpeg))  # momentul filmării (pts din rtc.py, altfel aproximat)
        smooth = rtt if not old else old["rtt"] + (rtt - old["rtt"]) * 0.2
        size = jpeg_size(jpeg)
        if old and size != old.get("size"):
            print(f"camera {cam}: rezoluția primită s-a schimbat {old.get('size')} -> {size}")
        cameras[cam] = {"jpeg": jpeg, "voice": voice, "time": now, "rtt": smooth, "frames": frames, "size": size}


def ingest_audio(cam, samples, sample_rate, taken):
    """Păstrează PCM-ul original pentru export; nivelul RMS rămâne separat pentru regie."""
    try:  # Light-ASD: t0 = momentul primului eșantion, același ceas monotonic ca stamp-ul cadrelor
        from ai import asd
        if asd.available():
            asd.add_audio(cam, taken, samples, sample_rate)
    except Exception:
        pass
    if fx_transcribe:  # Whisper: doar pune în coadă, firul lui reeșantionează
        try:
            if fx_transcribe.available():
                fx_transcribe.add_audio(cam, taken, samples, sample_rate)
        except Exception:
            pass
    with lock:
        # Fără maxlen în timpul REC: durata audio trebuie să fie egală cu durata video.
        # În rest păstrăm ultimele `delay` secunde: primele cadre ale unei înregistrări sunt de atunci.
        chunks = audio_history.setdefault(cam, deque())
        chunks.append((taken, samples.copy(), int(sample_rate)))
        while not audio_capture and chunks and chunks[0][0] < taken - delay - 1:
            chunks.popleft()


def adapt(rtts, now):
    """Reglează întârzierea și calitatea după cel mai mare ping dintre camerele bune."""
    global delay, profile, calm_since
    worst = max(rtts, default=0)
    target = min(MAX_DELAY, max(MIN_DELAY, worst / 2000 + JITTER))
    if not LAG:  # cu buffer, întârzierea rămâne LAG
        delay += (target - delay) * 0.05  # schimbare lină, fără salturi în video
    wanted = "low" if worst > 500 or len(rtts) > 8 else "medium" if worst > 250 or len(rtts) > 4 else "good"
    order = list(PROFILES)
    if order.index(wanted) >= order.index(profile):  # mai slab: imediat
        profile, calm_since = wanted, now
    elif now - calm_since > 5:                       # mai bun: după 5 s de liniște
        profile, calm_since = wanted, now


def tick(dt=0.0):
    """Alege camera live și adună timpul pe ecran. Merge și fără dashboard deschis."""
    global live, snapshot
    now = time.monotonic()
    with lock:
        active = []
        for cam, c in sorted(cameras.items()):
            age = int((now - c["time"]) * 1000)
            if age >= STALE_MS:
                faces.pop(cam, None)
                continue
            weak = c["rtt"] > WEAK_RTT or age > WEAK_RTT
            face = faces.get(cam)
            score = director.combine(cam, c["voice"], face)  # imaginea înaintea vocii
            mic = now - heard.get(cam, -NO_MIC) < NO_MIC
            if weak:
                score = 0.0  # regia nu trece pe o cameră care sacadează
            active.append({"rtt": round(c["rtt"]), "weak": weak, "mic": mic, "id": cam, "voice": c["voice"], "face": face, "score": score, "age": age,
                           "conflict": now - conflicts.get(cam, -STALE_MS) < STALE_MS / 1000,
                           "res": "x".join(map(str, c["size"])) if c.get("size") else None})
        adapt([c["rtt"] for c in active if not c["weak"]], now)
        scores = {c["id"]: c["score"] for c in active}
        wide_now = wide if wide is not None else wide_guess if wide_guess in scores else None
        live = editor.step(scores, {c["id"]: c["face"] for c in active}, wide_now, now)
        override = None
        if manual in scores:
            live = manual
        elif fx_timeline and fx_render.enabled["edits"]:  # "pare pierdut" activ la cadrul servit acum: taie pe el
            lost = next((cam for cam in scores if any(e["kind"] == "lost" and e["cam"] == cam
                                                     for e in fx_timeline.at(cam, now - delay))), None)
            if lost is not None:
                live, override = lost, "lost"
        if live is not None:
            screen_time[live] = screen_time.get(live, 0.0) + dt
        for c in active:
            c["screen_time"] = round(screen_time.get(c["id"], 0.0), 1)
        history.append((now, scores, {c["id"]: c["face"] for c in active}, wide_now))
        brain.append((now, scores, {c["id"]: c["voice"] if c["mic"] else None for c in active}, live))
        snapshot = {"live": live, "mode": "auto" if manual is None else "manual", "override": override,
                    "wide": wide_now, "delay_ms": round(delay * 1000), "profile": profile, "cameras": active}


def cut_reason(cam, t, d):
    """Motivul cadrului din emisie pentru /regie. Imediat după o tăietură, why() spune des doar „rămâne cel puțin
    2 s”, deși s-a tăiat pentru că cineva vorbea sau urma să vorbească: atunci arătăm motivul tăieturii.
    Se apelează sub lock (editor se schimbă în tick)."""
    reason = editor.why(cam, t, d)
    if reason.get("rule") != "minim":
        return reason
    import ai.edit as rules
    full = int(round(rules.MIN_SHOT / rules.DT))     # ca why() să nu mai răspundă „minim”
    start = t - d * rules.DT                          # momentul tăieturii
    first = editor.why(cam, start, full)
    if first.get("rule") in ("vorbeste", "incepe", "reactie"):
        return first
    # regizorul vede înainte: poate a trecut din timp pe cineva care vorbește mai încolo, cât rămâne pe camera asta
    # în planul lui (ca să nu taie de două ori: larg, apoi înapoi)
    until = t + rules.MIN_SHOT + rules.SHIFT
    for when, planned, _ in getattr(editor, "plan", []):
        if planned != cam:
            break
        until = max(until, when)
    for when, sample in editor.samples:
        if t < when <= until and (sample[0].get(cam) or 0.0) >= rules.TALKING:
            return {"rule": "incepe", "text": f"pe CAM {cam} urmează să vorbească în {when - t:.1f} s: trece din timp"}
    return reason


def regie():
    """Pentru pagina /regie: ce vede regizorul acum, ce e în emisie, ce plănuiește și de ce."""
    now = time.monotonic()
    with lock:  # editor se schimbă în tick, tot sub lock
        shot, rows, lag = snapshot, list(brain), delay
        plan = list(getattr(editor, "plan", None) or []) if shot.get("mode") == "auto" else []
        reason = nxt = None
        if plan or getattr(editor, "committed", None):
            if editor.committed:
                t, cam, d = editor.committed
                reason = cut_reason(cam, t, d)
            nxt = editor.upcoming()
    out = {"lag": round(lag, 2), "mode": shot.get("mode"), "live": shot.get("live"), "wide": shot.get("wide"),
           "window": BRAIN_SECONDS, "rules": {}, "reason": None, "next": None, "cams": [], "plan": []}
    try:
        import ai.edit as edit_rules
        out["rules"] = {"talking": edit_rules.TALKING, "active": edit_rules.ACTIVE, "quiet": edit_rules.QUIET,
                        "min_shot": edit_rules.MIN_SHOT, "max_shot": edit_rules.MAX_SHOT}
    except ImportError:
        pass
    if scene:
        out["rules"]["voice"] = scene.VOICE_ON
    # fețele văzute acum (ultima jumătate de secundă), cu probabilitatea că vorbesc
    faces_by_cam = {}
    if scene:
        with scene._lock:
            for (cam, fid), e in scene._faces.items():
                t, f = e["hist"][-1]
                if now - t < 0.6:
                    faces_by_cam.setdefault(cam, []).append(
                        {"id": fid, "x": round(f["x"], 3), "y": round(f["y"], 3), "size": round(f["size"], 3),
                         "p": round(e["p"], 2), "speaking": bool(e["state"])})
    for c in shot.get("cameras", []):
        out["cams"].append({"id": c["id"], "score": round(c["score"] or 0.0, 3),
                            "voice": None if not c["mic"] else round(c["voice"] or 0.0, 3), "weak": c["weak"],
                            "faces": faces_by_cam.get(c["id"], [])})
    # banda de timp: momente față de acum (negative); camera din emisie la momentul t = live de la t + lag
    out["t"] = [round(t - now, 2) for t, *_ in rows[::2]]
    cams = sorted({c for _, scores, _, _ in rows for c in scores})
    out["scores"] = {c: [round(scores.get(c) or 0.0, 3) for _, scores, _, _ in rows[::2]] for c in cams}
    out["voice"] = {c: [v.get(c) for _, _, v, _ in rows[::2]] for c in cams}
    out["aired"] = [[round(t - lag - now, 2), cam] for t, _, _, cam in rows[::2]]
    if shot.get("mode") == "auto":
        out["plan"] = [[round(t - now, 2), cam] for t, cam, _ in plan[::2]]
        out["reason"] = reason
        if nxt:
            out["next"] = {"in": round(nxt[0] - (now - lag), 1), "cam": nxt[1], **nxt[2]}
    elif shot.get("mode") == "manual":
        out["reason"] = {"rule": "manual", "text": f"ai ales tu CAM {shot.get('live')} (MANUAL)"}
    if shot.get("override") == "lost":
        out["reason"] = {"rule": "lost", "text": f"CAM {shot.get('live')}: cineva pare pierdut (tăiere automată)"}
    return out


def direct():
    last = time.monotonic()
    while True:
        time.sleep(0.1)
        now = time.monotonic()
        tick(now - last)
        last = now


def hot_cams():
    """Camera live și următoarea aleasă de regie (altfel cea cu scorul cel mai mare). Sub lock."""
    nxt = None
    try:
        up = editor.upcoming() if manual is None else None
        nxt = up[1] if up else None
    except Exception:
        pass
    if nxt is None:
        rest = [(c["score"] or 0.0, c["id"]) for c in snapshot.get("cameras", []) if c["id"] != live]
        nxt = max(rest)[1] if rest else None
    return {live, nxt}


def due(now, done, last, hi, lo):
    """[(cam, jpeg, taken)] pentru camerele cu cadru nou și rata lor la zi (hi pentru hot_cams, altfel lo).
    `taken` e momentul filmării, același ceas ca la randare. Sub lock."""
    hot = hot_cams()
    out = []
    for cam, c in cameras.items():
        taken, jpeg = c["frames"][-1]
        if done.get(cam) != taken and now - last.get(cam, 0.0) >= 1 / (hi if cam in hot else lo):
            out.append((cam, jpeg, taken))
    return out


def analyze_faces():
    """Analiza feței în procese separate, pe cel mai nou cadru al fiecărei camere.

    Cu multe camere, fiecare e analizată mai rar, dar nimic nu se adună în coadă.
    """
    global wide_guess
    try:
        from ai.face import features
        if scene is None:
            raise ModuleNotFoundError(name="numpy")
    except ModuleNotFoundError as e:
        if e.name != "ai.face":
            print("Analiza feței e oprită, lipsește:", e.name)
        return
    from concurrent.futures.process import BrokenProcessPool

    def worker():
        return ProcessPoolExecutor(max_workers=1, initializer=_worker_init)

    # câte un proces per grup de camere: o cameră ajunge mereu la același, care îi ține istoricul
    workers = [worker() for _ in range(FACE_WORKERS)]
    done, running, last, jpeg_of = {}, {}, {}, {}  # jpeg_of: dimensiunea cadrului trimis, pentru fx
    while True:
        now = time.monotonic()
        with lock:
            new = due(now, done, last, FACE_FPS_HI, FACE_FPS_LO)
        for cam, jpeg, stamp in new:
            if cam in running:
                continue
            slot = cam % len(workers)
            try:
                running[cam] = workers[slot].submit(features, cam, jpeg, stamp), stamp, workers[slot]
            except BrokenProcessPool:
                print(f"ai.face: procesul camerei {cam} a murit, pornesc altul")
                workers[slot] = worker()  # analiza continuă
                continue
            except RuntimeError:  # serverul se oprește
                return
            done[cam], last[cam] = stamp, now
            analysis_count["faces"][cam] = analysis_count["faces"].get(cam, 0) + 1
            jpeg_of[cam] = jpeg
        for cam, (job, stamp, pool) in list(running.items()):
            if job.done():
                del running[cam]
                try:
                    result = job.result()
                    if fx_engine:  # coordonatele fețelor sunt în cadrul redus la lățimea WORK
                        try:
                            from ai.face import WORK
                            size = jpeg_size(jpeg_of.get(cam) or b"") or (WORK, WORK)
                            fw = min(size[0], WORK)
                            fx_engine.on_faces(cam, stamp, result, fw, round(size[1] * fw / size[0]))
                        except Exception as e:
                            print("fx.on_faces:", repr(e))
                    value = scene.add(cam, stamp, result)  # stamp = când a sosit cadrul, ca și sunetul
                    wide_guess = next(iter(scene.wide_cams()), None)
                except BrokenProcessPool:
                    slot = cam % len(workers)
                    if workers[slot] is pool:  # alte camere de pe același proces nu-l mai repornesc o dată
                        print(f"ai.face: procesul camerei {cam} a murit, pornesc altul")
                        pool.shutdown(wait=False, cancel_futures=True)
                        workers[slot] = worker()
                    continue
                except Exception as e:
                    print(f"ai.face, camera {cam}: {e!r}")
                    time.sleep(1)
                    continue
                with lock:
                    faces[cam] = value
        time.sleep(0.01)


def _fx_analyze(cam, jpeg, stamp):
    """Rulează în procesul worker (importul aici: MediaPipe nu se încarcă în procesul serverului)."""
    from fx.vision import analyze
    return analyze(cam, jpeg, stamp)


def analyze_fx():
    """Mâini/NSFW pe cel mai nou cadru al fiecărei camere, cel mult FX_FPS pe cameră, fără coadă."""
    from concurrent.futures.process import BrokenProcessPool

    def pool():  # spawn, nu fork: firele serverului (OpenCV în /live.jpg) pot bloca un proces copiat în mijlocul lor
        return ProcessPoolExecutor(max_workers=1, initializer=_worker_init, mp_context=multiprocessing.get_context("spawn"))

    # câte un proces per grup de camere (cam % FX_WORKERS): urmărirea mâinilor (VIDEO) ține starea per cameră
    exs = [pool() for _ in range(FX_WORKERS)]
    done, running, last = {}, {}, {}
    while True:
        now = time.monotonic()
        with lock:
            new = due(now, done, last, FX_FPS_HI, FX_FPS_LO)
        for cam, jpeg, stamp in new:
            slot = cam % len(exs)
            if cam in running or any(c % len(exs) == slot for c in running):  # slot ocupat: sărim, fără coadă
                continue
            try:
                running[cam] = exs[slot].submit(_fx_analyze, cam, jpeg, stamp), stamp
            except BrokenProcessPool:
                print("[fx] procesul vision a murit, pornesc altul")
                exs[slot] = pool()
                continue
            except RuntimeError:  # serverul se oprește
                return
            done[cam], last[cam] = stamp, now
            analysis_count["fx"][cam] = analysis_count["fx"].get(cam, 0) + 1
        for cam, (job, stamp) in list(running.items()):
            if job.done():
                del running[cam]
                try:
                    fx_engine.on_vision(cam, stamp, job.result())
                except BrokenProcessPool:
                    print("[fx] procesul vision a murit, pornesc altul")
                    exs[cam % len(exs)].shutdown(wait=False, cancel_futures=True)
                    exs[cam % len(exs)] = pool()
                except Exception as e:
                    print(f"[fx] vision, camera {cam}: {e!r}")
                    time.sleep(1)
        time.sleep(0.01)


def join():
    """Primul număr de cameră liber: un singur link pentru oricâte telefoane."""
    now = time.monotonic()
    with lock:
        cam = 1
        while ((cam in cameras and now - cameras[cam]["time"] < STALE_MS / 1000)
               or now - reserved.get(cam, -RESERVE) < RESERVE):
            cam += 1
        reserved[cam] = now
    return cam


class Server(ThreadingHTTPServer):
    def handle_error(self, request, client_address):
        # telefoane care închid conexiunea sau refuză certificatul: normal, fără traceback
        if not isinstance(sys.exc_info()[1], (ssl.SSLError, ConnectionError, TimeoutError)):
            super().handle_error(request, client_address)


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"  # keep-alive: fără un handshake TLS la fiecare cadru
    timeout = 30

    def reply(self, body, ctype="application/json", status=200):
        if not isinstance(body, bytes):
            body = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def download(self, path, ctype):
        if not path or not path.is_file():
            return self.reply({"error": "nu există încă o înregistrare"}, status=404)
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(path.stat().st_size))
        self.send_header("Content-Disposition", f'attachment; filename="{path.name}"')
        self.end_headers()
        with path.open("rb") as f:
            shutil.copyfileobj(f, self.wfile)

    def do_GET(self):
        path = urlparse(self.path).path
        pages = {"/": "index.html", "/camera": "camera.html", "/export": "export.html",
                 "/camera-rtc": "camera_rtc.html", "/pitch": "pitch.html",
                 "/regie": "regie.html"}
        if path == "/letitcook-logo.png":
            return self.reply((ROOT / "web" / "assets" / "letitcook-logo.png").read_bytes(), "image/png")
        if path.startswith("/assets/"):
            asset = (ROOT / "web" / "assets" / path.removeprefix("/assets/")).resolve()
            assets_root = (ROOT / "web" / "assets").resolve()
            if assets_root in asset.parents and asset.is_file():
                content_types = {".glb": "model/gltf-binary", ".js": "text/javascript", ".png": "image/png"}
                return self.reply(asset.read_bytes(), content_types.get(asset.suffix.lower(), "application/octet-stream"))
            return self.reply({"error": "asset not found"}, status=404)
        if path in pages:
            return self.reply((ROOT / "web" / pages[path]).read_bytes(), "text/html; charset=utf-8")
        if path == "/rtc-config":
            # Configurația ajunge la telefon fără să hardcodăm IP-ul laptopului în HTML.
            # TURN_URLS poate conține mai multe URL-uri separate prin virgulă (UDP/TCP).
            turn_urls = [u.strip() for u in os.environ.get("TURN_URLS", os.environ.get("TURN_URL", "")).split(",") if u.strip()]
            ice_servers = []
            if turn_urls:
                ice_servers.append({
                    "urls": turn_urls,
                    "username": os.environ.get("TURN_USERNAME", "regizor"),
                    "credential": os.environ.get("TURN_PASSWORD", "regizor-turn"),
                })
            return self.reply({"iceServers": ice_servers})
        if path == "/debug/scene":  # pentru reglat pragurile: fiecare față cu p, L, S, V, reacție
            return self.reply(scene.snapshot() if scene else {})
        if path == "/join":  # linkul unic pentru telefoane; ?wide=1 pentru cadrul larg
            global wide
            query = parse_qs(urlparse(self.path).query)
            cam = join()
            if "wide" in query:
                wide = cam
                if scene:
                    scene.set_wide(wide)
            # WebRTC este calea normală: numai ea transportă sunetul real.
            # JPEG rămâne fallback explicit pentru telefoane/browser-e incompatibile.
            page = "camera" if "jpeg" in query else "camera-rtc"
            self.send_response(302)
            self.send_header("Location", f"/{page}?cam={cam}")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if path == "/record":
            return self.reply(recorder.status())
        fmt = path.removeprefix("/recording.")
        if fmt != path and (fmt == "zip" or fmt in FILES):
            try:
                flags = parse_qs(urlparse(self.path).query)  # ?captions=0&censor=0&edits=0 pentru final_fx.mp4
                file = recorder.export(fmt, {g: flags[g][0] != "0" for g in ("captions", "censor", "edits") if g in flags})
            except Exception as e:
                return self.reply({"error": f"conversia a eșuat: {e}"}, status=500)
            return self.download(file, mimetypes.guess_type(path)[0] or "application/octet-stream")
        if path == "/brain":
            return self.reply(regie())
        if path == "/fx":
            if not fx_engine:
                return self.reply({"events": [], "status": {"off": FX_OFF}})
            return self.reply({"events": fx_timeline.recent(30), "status": fx_engine.status(), "enabled": fx_render.enabled})
        if path == "/cameras":
            return self.reply(snapshot)
        if path == "/live.jpg" or path.startswith("/frame/") and path.endswith(".jpg"):
            # /live.jpg = mereu camera live; ?w=1280&q=75 dă o copie micșorată (implicit: originalul)
            cam = path[len("/frame/"):-len(".jpg")]
            which = live if path == "/live.jpg" else int(cam) if cam.isdigit() else None
            found = frame_and_time(which) if which is not None else None
            if found:
                jpeg, taken = found
                query = {k: v[0] for k, v in parse_qs(urlparse(self.path).query).items()}
                if fx_render and query.get("fx") != "0":  # efectele se desenează pe original, înainte de micșorare
                    jpeg = fx_render.apply(jpeg, which, taken)
                width = query.get("w", "")
                if width.isdigit() and 64 <= int(width) < 4096:
                    quality = int(query["q"]) if query.get("q", "").isdigit() else 75
                    jpeg = preview(jpeg, int(width), max(30, min(95, quality)))
                return self.reply(jpeg, "image/jpeg")
        self.reply({"error": "not found"}, status=404)

    def do_POST(self):
        global manual, wide
        url = urlparse(self.path)
        query = {k: v[0] for k, v in parse_qs(url.query).items()}
        length = int(self.headers.get("Content-Length") or 0)
        if not 0 <= length <= MAX_FRAME:
            self.close_connection = True
            return self.reply({"error": "frame too big"}, status=413)
        body = self.rfile.read(length)
        cam = query.get("cam", "")
        if url.path == "/record" and query.get("action") in ("start", "stop"):
            try:
                return self.reply(recorder.start() if query["action"] == "start" else recorder.stop())
            except ImportError:
                return self.reply({"error": "lipsește OpenCV: porniți cu .venv/bin/python server.py"}, status=503)
        if url.path == "/offer" and cam.isdigit():
            if rtc is None:
                return self.reply({"error": "WebRTC nu e pornit; folosiți /camera"}, status=503)
            try:
                offer = json.loads(body)
                return self.reply(rtc.offer(int(cam), offer["sdp"], offer["type"]))
            except Exception as e:
                print(f"webrtc, camera {cam}: {e!r}")
                return self.reply({"error": "conectarea WebRTC a eșuat"}, status=500)
        if url.path == "/live" and (cam == "auto" or cam.isdigit()):
            with lock:
                manual = None if cam == "auto" else int(cam)
            return self.reply({"ok": True})
        if url.path == "/fx":
            if not fx_render:
                return self.reply({"off": FX_OFF}, status=404)
            for g in fx_render.enabled:
                if query.get(g) in ("0", "1"):
                    fx_render.enabled[g] = query[g] == "1"
            return self.reply({"enabled": fx_render.enabled})
        if url.path == "/wide" and cam.isdigit():  # cam=0: fără cadru larg
            wide = int(cam) or None
            if scene:
                scene.set_wide(wide)
            return self.reply({"ok": True})
        if not cam.isdigit():
            return self.reply({"error": "cam must be a number"}, status=400)
        cam = int(cam)
        if url.path == "/frame" and body:
            try:
                level = min(1.0, max(0.0, float(query.get("level", 0))))
            except ValueError:
                level = 0.0
            try:
                rtt = min(10000.0, max(0.0, float(query.get("rtt", 0))))
            except ValueError:
                rtt = 0.0
            ingest(cam, body, level, rtt, self.client_address[0])
            with lock:
                command = commands.pop(cam, None)
            return self.reply({"command": command, "profile": PROFILES[profile]})
        if url.path == "/command" and query.get("action") == "flip":
            if not (rtc and rtc.command(cam, "flip")):  # telefon pe calea veche
                with lock:
                    commands[cam] = "flip"
            return self.reply({"ok": True})
        self.reply({"error": "not found"}, status=404)

    def log_message(self, *args):
        pass  # ~25 de cereri pe secundă ar umple terminalul


def lan_ip():
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        try:
            s.connect(("10.255.255.255", 1))  # nu trimite nimic, doar alege interfața
            return s.getsockname()[0]
        except OSError:
            return "127.0.0.1"


def certificate():
    cert, key = ROOT.parent / "certs" / "cert.pem", ROOT.parent / "certs" / "key.pem"  # rădăcina repo-ului
    if not (cert.exists() and key.exists()):
        cert.parent.mkdir(exist_ok=True)
        if shutil.which("openssl"):
            subprocess.run(
                ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "7",
                 "-subj", "/CN=hackstage", "-keyout", str(key), "-out", str(cert)],
                check=True, capture_output=True,
            )
        else:  # Windows de obicei n-are openssl; cryptography vine cu aiortc
            _self_signed(cert, key)
    return cert, key


def _self_signed(cert, key):
    import datetime

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID

    private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "hackstage")])
    now = datetime.datetime.now(datetime.timezone.utc)
    certificate = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(private.public_key())
                   .serial_number(x509.random_serial_number()).not_valid_before(now)
                   .not_valid_after(now + datetime.timedelta(days=7)).sign(private, hashes.SHA256()))
    key.write_bytes(private.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL,
                                          serialization.NoEncryption()))
    cert.write_bytes(certificate.public_bytes(serialization.Encoding.PEM))


def start_fx():
    """Pornește efectele (transcriere + mâini); o linie spune ce merge sau de ce nu."""
    if not fx_engine:
        return print("[fx] efecte oprite:", FX_OFF)
    fx_engine.live = lambda: live
    try:
        whisper = fx_transcribe.available()
        if whisper:
            fx_transcribe.start(fx_engine.on_words)
        threading.Thread(target=analyze_fx, daemon=True).start()
    except Exception as e:
        return print("[fx] efecte oprite:", repr(e))
    model = fx_transcribe.status().get("model") or fx_transcribe._name()
    if whisper and LAG < 8 and not fx_transcribe.cuda():
        print(f"[fx] ATENȚIE: transcrierea rulează pe procesor (întârziere medie ~7 s): subtitrările/bip-urile pot sosi după ce cadrul a fost arătat. "
              f"Pornește cu LAG=8 (acum {LAG:g}) ca buffer-ul să le acopere.")
    print(f"[fx] efecte pornite: vision x{FX_WORKERS} @{FX_FPS_HI:g}/{FX_FPS_LO:g}fps (hi/lo), " +
          (f"whisper {model}/cpu (CUDA dacă există)" if whisper else "fără transcriere (lipsește faster-whisper)"))


def main():
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(*certificate())
    server = Server((HOST, PORT), Handler)
    if rtc:
        rtc.start(ingest, ingest_audio)
    for job in (analyze_faces, direct):
        threading.Thread(target=job, daemon=True).start()
    start_fx()
    # handshake-ul se face în firul cererii, ca un telefon lent să nu blocheze restul
    server.socket = context.wrap_socket(server.socket, server_side=True, do_handshake_on_connect=False)
    ip = lan_ip()
    print(f"Dashboard:  https://localhost:{PORT}/")
    print(f"Telefoane:  https://{ip}:{PORT}/join?rtc=1")
    print(f"Cadru larg: https://{ip}:{PORT}/join?wide=1&rtc=1")
    if rtc:
        print(f"WebRTC:     https://{ip}:{PORT}/camera-rtc?cam=1")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("Opresc…")
    finally:
        recorder.stop(wait=True)  # o înregistrare în curs se salvează, nu se pierde


if __name__ == "__main__":
    main()

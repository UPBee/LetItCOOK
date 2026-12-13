"""WebRTC: primește video + audio de la telefoane; JPEG pentru regie, PCM timestamp-uit pentru export (WEBRTC.md).

Test: .venv/bin/python test_rtc.py
"""
import asyncio
import os
import re
import threading
import time

import cv2  # vine cu mediapipe (requirements.txt)
import numpy as np
from aiortc import RTCPeerConnection, RTCConfiguration, RTCIceServer, RTCSessionDescription
from aiortc.mediastreams import MediaStreamError

FPS = 30          # video fluid; ai.face poate sări cadre separat dacă rămâne în urmă
JPEG_QUALITY = 88 # WebRTC -> JPEG pentru dashboard, AI și recorder HD
OFFER_TIMEOUT = 15
OPUS = "maxaveragebitrate=128000;stereo=0;useinbandfec=1;usedtx=0"  # vocea înaintea pixelilor: Opus la 128 kbps, nu ~32


def _ice_configuration():
    """Use TURN when configured; an empty config still works on a local LAN."""
    urls = [u.strip() for u in os.environ.get("TURN_URLS", os.environ.get("TURN_URL", "")).split(",") if u.strip()]
    if not urls:
        return RTCConfiguration()
    return RTCConfiguration(iceServers=[RTCIceServer(
        urls=urls,
        username=os.environ.get("TURN_USERNAME", "regizor"),
        credential=os.environ.get("TURN_PASSWORD", "regizor-turn"),
    )])

_loop = None
_on_frame = None
_on_audio = None
_peers = {}     # cam -> RTCPeerConnection
_channels = {}  # cam -> data channel "control"
_audio = {}     # cam -> [suma pătratelor, număr de eșantioane] de la ultimul cadru
_audio_epoch = {}  # cam -> ceas monotonic pentru pts=0 al track-ului audio


def start(on_frame, on_audio=None):
    """Pornește bucla asyncio. Audio-ul e PCM mono timestamp-uit pentru recorder."""
    global _loop, _on_frame, _on_audio
    _on_frame = on_frame
    _on_audio = on_audio
    _loop = asyncio.new_event_loop()
    threading.Thread(target=_loop.run_forever, daemon=True, name="rtc").start()


def offer(cam, sdp, type):
    """Primește oferta telefonului, întoarce răspunsul. Blochează până e gata."""
    return asyncio.run_coroutine_threadsafe(_offer(cam, sdp, type), _loop).result(OFFER_TIMEOUT)


def command(cam, text):
    channel = _channels.get(cam)
    if channel is None or channel.readyState != "open":
        return False
    _loop.call_soon_threadsafe(channel.send, text)
    return True


async def _offer(cam, sdp, type):
    old = _peers.pop(cam, None)
    if old:
        await old.close()  # telefonul s-a reconectat
    pc = _peers[cam] = RTCPeerConnection(configuration=_ice_configuration())
    _audio[cam] = [0.0, 0]
    _audio_epoch.pop(cam, None)

    @pc.on("datachannel")
    def on_channel(channel):
        if channel.label == "control":
            _channels[cam] = channel

    @pc.on("track")
    def on_track(track):
        asyncio.ensure_future(_video(cam, track) if track.kind == "video" else _sound(cam, track))

    @pc.on("connectionstatechange")
    async def on_state():
        if pc.connectionState in ("failed", "closed"):
            await pc.close()
            if _peers.get(cam) is pc:
                del _peers[cam]
                _channels.pop(cam, None)

    await pc.setRemoteDescription(RTCSessionDescription(sdp=sdp, type=type))
    await pc.setLocalDescription(await pc.createAnswer())  # aiortc așteaptă aici adunarea ICE
    return {"sdp": _opus_quality(pc.localDescription.sdp), "type": pc.localDescription.type}


def _opus_quality(sdp):
    """Cere telefonului Opus la bitrate mare: browserul codează după fmtp-ul din răspuns."""
    pt = re.search(r"a=rtpmap:(\d+) opus/", sdp)
    if not pt:
        return sdp
    fmtp = re.compile(rf"^a=fmtp:{pt[1]} (.*)$", re.M)
    if fmtp.search(sdp):
        return fmtp.sub(lambda m: f"a=fmtp:{pt[1]} {m[1]};{OPUS}", sdp, count=1)
    return sdp.replace(pt[0], f"a=fmtp:{pt[1]} {OPUS}\r\n" + pt[0], 1)


def _encode(frame):
    ok, jpeg = cv2.imencode(".jpg", frame.to_ndarray(format="bgr24"), [cv2.IMWRITE_JPEG_QUALITY, JPEG_QUALITY])
    return jpeg.tobytes() if ok else None


def video_clock(state, arrival, pts):
    """Ora filmării dintr-un pts: epoca = minimul (sosire - pts), deci pachetul cel mai puțin întârziat ancorează ceasul.
    state = [epoca, ultimul pts]; resetat la pts înapoi sau salt > 2 s (stream nou / telefon reconectat)."""
    offset = arrival - pts
    if state[0] is None or pts < state[1] or offset - state[0] > 2.0:
        state[0] = offset
    state[0] = min(state[0], offset)
    state[1] = pts
    return state[0] + pts


async def _video(cam, track):
    clock = [None, 0.0]
    last_pts = -1e9      # limitatorul de FPS merge pe ceasul media, nu pe sosire
    sent = -1e9          # ultimul cadru livrat (ordine pts)
    busy = 0             # codări în zbor pentru camera asta
    tasks = set()        # bucla ține doar referințe slabe la task-uri
    stat = {"in": 0, "out": 0, "drop": 0, "gap": 0.0, "t": time.monotonic()}

    async def encode(frame, taken):
        nonlocal sent, busy
        try:
            jpeg = await _loop.run_in_executor(None, _encode, frame)
        finally:
            busy -= 1
        if jpeg and taken > sent:  # unul vechi care termină târziu se aruncă, nu se reordonează
            if sent > -1e8:
                stat["gap"] = max(stat["gap"], taken - sent)
            sent = taken
            stat["out"] += 1
            total, count = _audio.get(cam, (0.0, 0))
            _audio[cam] = [0.0, 0]
            level = (total / count) ** 0.5 if count else 0.0
            _on_frame(cam, jpeg, level, 0.0, taken=taken)  # shortcut: rtt 0, aiortc nu îl dă pe partea de primire
        elif jpeg:
            stat["drop"] += 1

    while True:
        try:
            frame = await track.recv()  # citim tot, ca să nu se adune întârziere
        except MediaStreamError:
            return
        now = time.monotonic()
        stat["in"] += 1
        if frame.pts is None or not frame.time_base:
            pts, taken = now, now
        else:
            pts = float(frame.pts * frame.time_base)
            taken = video_clock(clock, now, pts)
        if now - stat["t"] >= 10:
            if stat["drop"] or stat["gap"] > 0.5:
                print(f"camera {cam}: {stat['in'] / 10:.0f} fps primite, {stat['out'] / 10:.0f} codate, "
                      f"{stat['drop']} aruncate, gol max {stat['gap'] * 1000:.0f} ms")
            stat.update({"in": 0, "out": 0, "drop": 0, "gap": 0.0, "t": now})
        if pts - last_pts < 0.8 / FPS:  # toleranță: la 30 fps rotunjirea float nu aruncă fiecare al doilea cadru
            continue
        if busy >= 2:
            stat["drop"] += 1
            continue
        last_pts = pts
        busy += 1
        task = asyncio.ensure_future(encode(frame, taken))
        tasks.add(task)
        task.add_done_callback(tasks.discard)


async def _sound(cam, track):
    while True:
        try:
            frame = await track.recv()
        except MediaStreamError:
            return
        raw = frame.to_ndarray()
        samples = raw.astype(np.float32)
        if not frame.format.name.startswith("s16"):
            samples *= 32767
        # Un singur canal pentru voce: mai puțin zgomot, aceeași fază la toate telefoanele.
        # aiortc dă Opus ca stereo intercalat (1, 2·n): L R L R; planar e (canale, n)
        if frame.format.is_planar:
            samples = samples.mean(axis=0)
        else:
            samples = samples.reshape(-1, len(frame.layout.channels)).mean(axis=1)
        pcm = np.clip(samples, -32768, 32767).astype(np.int16)
        normalized = pcm.astype(np.float32) / 32768
        acc = _audio.setdefault(cam, [0.0, 0])
        acc[0] += float(np.square(normalized).sum())
        acc[1] += normalized.size
        if _on_audio:
            # Nu folosim momentul sosirii: jitter-ul de rețea ar introduce goluri și dubluri.
            # RTP/PTS este ceasul media stabil al track-ului.
            pts_time = float(frame.pts * frame.time_base) if frame.pts is not None and frame.time_base else None
            if pts_time is None:
                taken = time.monotonic()
            else:
                epoch = _audio_epoch.setdefault(cam, time.monotonic() - pts_time)
                taken = epoch + pts_time
            _on_audio(cam, pcm, frame.sample_rate, taken)

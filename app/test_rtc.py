"""Test rtc.py fără telefon: un client aiortc trimite video și un ton, ca un telefon.

Rulare: .venv/bin/python test_rtc.py
"""
import asyncio
import fractions
import time

import cv2
import numpy as np
from aiortc import RTCPeerConnection, RTCSessionDescription
from aiortc.mediastreams import AudioStreamTrack, VideoStreamTrack
from av import AudioFrame, VideoFrame

import rtc


class Video(VideoStreamTrack):
    """Ca telefonul: 1280x720, 30 de cadre pe secundă."""
    async def recv(self):
        pts, time_base = await self.next_timestamp()
        pixels = np.full((720, 1280, 3), (pts // 3000) % 255, np.uint8)
        frame = VideoFrame.from_ndarray(pixels, format="bgr24")
        frame.pts, frame.time_base = pts, time_base
        return frame


class Tone(AudioStreamTrack):
    """Ton de 440 Hz cu amplitudine 0.5 (RMS ≈ 0.35)."""
    async def recv(self):
        frame = await super().recv()  # tăcere, cu ritmul corect
        t = (frame.pts + np.arange(frame.samples)) / frame.sample_rate
        tone = (0.5 * 32767 * np.sin(2 * np.pi * 440 * t)).astype(np.int16)
        out = AudioFrame.from_ndarray(tone.reshape(1, -1), format="s16", layout="mono")
        out.pts, out.sample_rate, out.time_base = frame.pts, frame.sample_rate, fractions.Fraction(1, frame.sample_rate)
        return out


def test_video_clock():
    st = [None, 0.0]
    out = []
    for i in range(30):  # pts constant la 1/30 s, sosire în rafale de 10 cadre
        arrival = 100 + (i // 10) * 10 / 30
        out.append((rtc.video_clock(st, arrival, i / 30), arrival))
    assert all(t <= a + 1e-9 for t, a in out), "taken depășește sosirea"
    gaps = [b[0] - a[0] for a, b in zip(out[10:], out[11:])]  # prima rafală încă ancorează epoca
    assert all(abs(g - 1 / 30) < 1e-9 for g in gaps), "cadre neuniforme"
    assert all((i + 1) / 30 - i / 30 >= 0.8 / rtc.FPS for i in range(100000)), "limitatorul aruncă cadre la 30 fps"
    before = rtc.video_clock(st, 200, 5.0)
    assert rtc.video_clock(st, 200.1, 1.0) == 200.1, "pts înapoi trebuie să reseteze epoca"
    assert before <= 200


async def main():
    test_video_clock()
    got = []
    audio = []
    rtc.start(
        lambda cam, jpeg, level, rtt, taken=None: got.append((time.monotonic(), cam, jpeg, level, rtt)),
        lambda cam, samples, rate, taken: audio.append((cam, samples, rate, taken)),
    )

    phone = RTCPeerConnection()
    phone.addTrack(Video())
    phone.addTrack(Tone())
    control = phone.createDataChannel("control")
    flips = []
    control.on("message", flips.append)

    await phone.setLocalDescription(await phone.createOffer())
    answer = await asyncio.to_thread(rtc.offer, 1, phone.localDescription.sdp, phone.localDescription.type)
    assert answer["type"] == "answer"
    await phone.setRemoteDescription(RTCSessionDescription(**answer))

    await asyncio.sleep(4)
    assert await asyncio.to_thread(rtc.command, 1, "flip")
    assert not rtc.command(2, "flip")  # camera 2 nu e conectată
    await asyncio.sleep(1)
    await phone.close()

    assert flips == ["flip"], flips
    assert len(got) > 10, f"doar {len(got)} cadre"
    recent = [g for g in got if g[0] > got[-1][0] - 2]
    fps = (len(recent) - 1) / (recent[-1][0] - recent[0][0])
    assert fps <= rtc.FPS + 1, f"{fps:.1f} cadre/s"
    _, cam, jpeg, level, rtt = got[-1]
    image = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)
    assert cam == 1 and image is not None, "JPEG invalid"
    levels = [g[3] for g in got[5:]]
    assert 0.2 < np.median(levels) < 0.5, f"volum {np.median(levels):.2f}, aștept ~0.35"
    assert audio and audio[-1][1].dtype == np.int16 and audio[-1][2] > 0, "nu au ajuns PCM-urile audio"
    span = audio[-1][3] - audio[10][3]
    heard = sum(len(a[1]) for a in audio[10:-1]) / audio[-1][2]
    assert abs(heard - span) < 0.1 * span, f"{heard:.2f} s de sunet în {span:.2f} s (stereo citit ca mono?)"
    print(f"ok: {len(got)} cadre, {fps:.1f}/s, {image.shape[1]}x{image.shape[0]}, "
          f"volum {np.median(levels):.2f}, audio {len(audio)} chunk-uri, {len(jpeg) // 1024} KB/cadru")


if __name__ == "__main__":
    asyncio.run(main())

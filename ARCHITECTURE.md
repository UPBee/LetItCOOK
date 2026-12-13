# LetItCOOK: architecture, memory, latency

How the system is built, what it costs in RAM/VRAM, and where the time goes. Every number is tagged:
**measured (here)** = run in the dev container (CPU aarch64, Romanian TTS audio for the Whisper figures), **team note (MESAJE.md HH:MM)**, or **estimate** (reasoned, not run).

Measurement machine: Linux aarch64 VM (Apple virtual CPU, `lscpu` model name empty), 8 CPUs, 3.9 GB RAM (about 2.3 GB free), no GPU, Python 3.11.2, numpy 1.26, opencv-headless 5.1, mediapipe 0.10.18, onnxruntime 1.32 (CPU), faster-whisper 1.2.1 (int8, CPU). torch and aiortc are not installed here, so Light-ASD and WebRTC were not run. Test frame: a real video frame resized to 1280x720 and 1920x1080 (JPEG q88; the source is 768x432, so the JPEG sizes here are smaller than real phone frames).

## 1. Overview

Phones open a web page, stream video and audio over WebRTC (`rtc.py`, aiortc) to one Python server (`server.py`). The server converts each video frame to JPEG, keeps the last ~6.5 s of frames per camera, and analyses the newest frame in separate processes. Everything is shown **LAG = 5 s late** (`ai/edit.py`), so the director and the effect detectors can look up to 5 s into the future of the frame being served. `/live.jpg` serves the frame of the camera the director chose, with effects (captions, blur, logos, zoom) drawn on it at request time. The server also serves the app logo at `/letitcook-logo.png` and effect events and status at `/fx`. The recorder writes the same aligned stream to disk for export (Premiere XML, MP4).

```
phones (browser) --WebRTC (VP8 + Opus), HTTPS signalling /offer-->  rtc.py (asyncio thread)
        |                                                             |  decode, JPEG q88 (<=30 fps)   PCM int16 mono 48 kHz
        |                                                             v                                 v
        |                                server.ingest(cam,jpeg,level,rtt)              server.ingest_audio(cam,pcm,rate,taken)
        |                                  cameras[cam]["frames"] deque(195)               |-> audio_history (export)
        |                                  (frame buffer, LAG window)                      |-> ai.asd.add_audio  (Light-ASD)
        |                                        |                                         '-> fx.transcribe.add_audio (Whisper)
        |        +-------------------------------+--------------------+
        |        v                               v                    |
        |  analyze_faces thread          analyze_fx thread            |
        |  FACE_WORKERS procs            FX_WORKERS procs (spawn)     |
        |  ai.face.features              fx.vision.analyze            |
        |  (YuNet + landmarks, 25 Hz hot / 8 Hz others)    (hands + NSFW, 15 Hz hot / 4 Hz others)         |
        |        |                          |                         |
        |   ai.scene.add (+Light-ASD)   fx.engine.on_vision      fx.transcribe thread (Whisper, window 8 s CPU / 15 s GPU, 1 s step)
        |        |   fx.engine.on_faces ----+                         |  words
        |        v                          v                         v
        |  direct thread, tick() 10 Hz   fx.engine (rules: blur, lost, logo, caption, bleep)
        |  scene -> director.combine -> ai.edit.Editor.step()                 |
        |  = who is on air for (now - LAG)                                    v
        |        |                                              fx.timeline (events, clock = time.monotonic())
        |        v                                                            |
        |   live = camera id                                                  |
        '--> GET /live.jpg : frame_and_time(live) -> (jpeg, taken) -> fx.render.apply(jpeg, cam, taken) --> browser / projector
             recorder.Recorder (30 fps, 1920x1080 per cam) -> recording.zip / final.mp4 / timeline.xml (nle.py)
```

## 2. Components

| Module | What it does | Runs in | Rate | Owner |
|---|---|---|---|---|
| `rtc.py` (`start`, `offer`, `_video`, `_audio`) | WebRTC receive, VP8 decode, JPEG q88, Opus to PCM mono 48 kHz | asyncio thread in main process; JPEG encode in executor | video up to `FPS=30`; audio 20 ms chunks | Claudiu (PLAN.md / MESAJE.md) |
| `server.py` (`ingest`, `ingest_audio`, `tick`, HTTP handler) | frame buffer, camera selection plumbing, HTTP API, `/live.jpg` | main process; `ThreadingHTTPServer` thread per request; `direct` thread | `tick` 10 Hz; frames up to 30 fps/cam | Victor |
| `ai/face.py` `features` | YuNet face boxes (1280 px wide), FaceLandmarker blendshapes, tracking IDs, ASD crops | `FACE_WORKERS` single-thread processes (`ProcessPoolExecutor`, one per cam slot `cam % workers`) | `FACE_FPS_HI` 25 Hz on hot cams (live + next the director picks), `FACE_FPS_LO` 8 Hz on the others (`due()`, `hot_cams()` in `server.py`); newest frame only, no queue | Patrick (took over AI at 18:55), edits by Claudiu/Victor |
| `ai/asd.py` | Light-ASD speaking score (torch, CUDA if present) | main process (called from `ai.scene`) | per scene update | Patrick |
| `ai/scene.py`, `ai/director.py` | per-face speaking/reaction scores, wide-camera guess, `combine` | main process (`analyze_faces` thread, `tick`) | with each analysis; tick 10 Hz | Patrick |
| `ai/edit.py` `Editor.step`, `LAG=5.0` | Viterbi director with fixed delay; "who is on air" for `now - LAG` | `direct` thread | 10 Hz, 1 ms/step (team note 16:46) | Patrick |
| `fx/vision.py` `analyze` | MediaPipe hands/gestures + NudeNet 320n NSFW boxes | `FX_WORKERS` spawn processes (`analyze_fx` thread) | `FX_FPS_HI` 15 Hz hot cams / `FX_FPS_LO` 4 Hz others (NSFW every 0.5 s) | Patrick (fx) |
| `fx/transcribe.py` | faster-whisper, one pass per second (window 8 s CPU / 15 s GPU, settings per device `_CPU`/`_CUDA`, see section 6.1), words final by two-pass agreement | one daemon thread in main process | 1 pass/s | Patrick (fx) |
| `fx/words.py` | profanity, brand, caption line grouping, trigger words | called from engine | per word batch | Patrick (fx) |
| `fx/engine.py` | rules turning detections and words into events (blur, lost, logo, sticker, caption, bleep) | callers' threads (vision / faces / whisper) | event-driven | Patrick (fx) |
| `fx/timeline.py` | shared event store, `KEEP=120` s, same clock as frames | main process | n/a | Patrick (fx) |
| `fx/render.py` `apply` | draw active events on the JPEG; returns the same bytes if none | HTTP request thread | per `/live.jpg` request, no cache | Patrick (fx) |
| `fx/logos.py` | SQLite logo index (`fx/logos/logos.db`), 28 brands in `SEED` incl. real logos (Selly, Vidra, Chio, Lay's, Global Records, Lidl, Beach Please with aliases such as "bici plis"); a missing PNG gets a placeholder badge | main process | on demand | Patrick (fx) |
| `recorder.py`, `nle.py` | 30 fps video per cam to disk, audio WAV/AAC, export zip/mp4/xml; original formats unchanged, plus edited `final_fx.mp4`, `captions.srt`, `audio_fx.wav`, `recording_fx.zip`, `fx_events.json` (bleep = generated 1 kHz sine, -6 dBFS, fitted to the word; export waits `FX_TAIL` = 12 s after stop for late words) | recorder thread + export on request | 30 fps | Victor |

Note: `PLAN.md` still lists the original split (Victor backend, Frantu UI, Claudiu AI). Later messages moved AI to Patrick and the server host to Claudiu's laptop.

## 3. Data flow and clocks

- **One clock.** All timestamps are the server's `time.monotonic()`. Frames are stamped on arrival in `ingest` (`now - rtt/2000`, and `rtt=0` from WebRTC, so arrival time). Audio chunks carry `taken` from `rtc.py` on the same clock. Detections carry the `stamp` of the frame they analysed (not the time the result arrived). Events in `fx.timeline` use that clock, so no conversion is needed.
- **LAG.** `delay = LAG = 5 s` (fixed). `frame_and_time(cam)` returns the newest frame with `taken <= now - delay` and its `taken` time. So the picture on screen is always 5 s old, and every detector has had 5 s of wall-clock to finish before that frame is served.
- **Which frame `/live.jpg` shows.** `live` (camera chosen by `Editor.step` for `now - LAG`) -> `frame_and_time(live)` -> `(jpeg, taken)`.
- **How render picks events.** `fx.render.apply(jpeg, cam, taken)` calls `timeline.at(cam, taken)`: events whose `[t0, t1]` contains the **frame's own** time, not the request time. An event that is added late (for example a caption committed 4 s after the word) still lands on the correct frames, as long as those frames have not been served yet.
- **Late events.** If an event arrives after its frames were served, only the part of `[t0, t1]` still in the future is drawn (a caption starts late; a blur starts mid-gesture).
- **Audio.** Whisper and Light-ASD take audio from the same `ingest_audio` call. Exported audio is shifted by `delay` to match the delayed video (team note 19:27: 7 ms alignment measured).
- **Frame size seen by analysis.** Face analysis works on a 1280-wide copy (`WORK=1280`); `fx.engine.on_faces` gets coordinates in that frame, normalised to 0..1 for drawing.

## 4. Memory requirements

### 4.1 Per process, measured here (CPU, no GPU)

| Process | Count | RSS steady | Peak | Source |
|---|---|---|---|---|
| Main server, bare `import server`, FX=1 | 1 | 62 MB | 62 MB | measured (here) |
| Main server, bare `import server`, FX=0 | 1 | 55 MB | 55 MB | measured (here) |
| Whisper `tiny` (int8) loaded in main thread | +1 model | 228 MB total process (+173 MB over 55 MB base) | 310 MB (load peak 249 MB) | measured (here) |
| Whisper `base` (int8) | +1 model | 359 MB total (+304 MB); about 0.6 GB in the Romanian test run | 427 MB | measured (here) |
| Face worker (`ai.face.features`, CPU, 1280x720 frame) | `FACE_WORKERS` (4 on 8 CPUs) | about 262 MB (earlier run here: 292 MB; peak 335 MB) | 335 MB | measured (here) |
| FX vision worker (`fx.vision.analyze`, hands + NudeNet CPU) | `FX_WORKERS` (default 2) | 263 MB | 263 MB | measured (here) |
| `fx.render.apply` in main (3 effects, 1080p) | n/a | +9 MB over 55 MB base (64 MB) | n/a | measured (here) |
| `test_fx.py` run: server + 1 vision worker, sampled `/proc` | 2 processes | about 300 MB total (sampler also matched its own shell, so treat as upper bound) | 309 MB | measured (here) |

Worker counts: `FACE_WORKERS = max(1, min(4, cpu_count - 4))` (hard-coded in `server.py`, no env var); `FX_WORKERS` from env (default 2).

Dev container sum for 3 cameras, FX=1, Whisper base: main 62 + Whisper 304 + 4 x 292 (faces) + 2 x 263 (vision) + buffers about 130 = **about 2.2 GB** (estimate from the measured parts). Free RAM at test time was about 2.3 GB, so this is the limit; use `FX_WORKERS=1`, Whisper `tiny`, or `FX=0` here. Light-ASD (torch) would add more and cannot be tested here.

### 4.2 Buffers that grow with time or cameras

| Buffer | Formula | Value | Tag |
|---|---|---|---|
| Frame buffer (`cameras[cam]["frames"]`) | `FRAME_KEEP = int((max(LAG, 0.6) + 1.5) * 30)` = **195 frames/cam** at LAG 5 | 195 x 150-300 KB (1080p JPEG q88) = **29-57 MB/cam**; 3 cams 86-171 MB; 4 cams 114-229 MB | frames count from code; JPEG size is an estimate (team figure; the synthetic frame here was only 73 KB) |
| Same at 720p | 195 x ~80-150 KB | 15-29 MB/cam | estimate |
| Frame buffer if `LAG=60` | `(60+1.5)*30` = 1845 frames/cam | 1845 x 150-300 KB = **270-540 MB/cam** | estimate; do not run long LAG with many cams on small RAM |
| Audio, idle | last `delay + 1` = 6 s of int16 mono 48 kHz = 96 KB/s | 0.56 MB/cam | computed from `rtc.py` + `ingest_audio` |
| Audio while recording (`audio_history`, no maxlen) | 48000 x 2 B = 96 KB/s = **5.76 MB per minute per cam** | 1 h: 346 MB/cam; 3 cams 1.0 GB; 4 cams 1.4 GB | computed; grows until stop |
| Audio at recording stop | `_audio_tracks`, `_program_audio` build full arrays and WAVs | transient 2-3x the audio size | estimate |
| Whisper audio (`fx.transcribe._audio`) | `KEEP = 30 s` float32 at the phone rate (48 kHz) = 192 KB/s | 5.6 MB/cam | computed |
| Light-ASD buffers | audio 5 s x 16 kHz float32 = 0.3 MB/cam; face crops 224x224 gray, 2 s at 10 Hz = about 1 MB/face | a few MB for 3 cams | estimate |
| `fx.timeline` | events for the last 120 s | well under 1 MB | estimate |
| Recorder video | frames go straight to `cv2.VideoWriter` files on disk | no RAM growth | from code; disk usage not measured |

### 4.3 Expected on the production laptop (Windows, RTX 5060 8 GB, CUDA). All estimates, not measured.

| Item | Host RAM | VRAM |
|---|---|---|
| Main process with torch + CUDA (Light-ASD, 4 MB weights) | 2-3 GB (CUDA runtime + torch libs) | 0.3-0.5 GB (context + tiny model) |
| Whisper `eek/whisper-turbo-ro-en` int8_float16 (ctranslate2 CUDA, `fx.transcribe._load`; about 820 MB download); fallback `large-v3` float16 (about 3-4 GB VRAM per the code comment) | 1-2 GB transient while loading | not measured; turbo-size model about 1-2.5 GB, `large-v3` fallback about 3-4 GB |
| Face workers, 4 x (onnxruntime-gpu YuNet + cv2 + mediapipe landmarks on CPU) | 4 x 0.5-0.8 GB | 4 x about 0.3 GB CUDA context = about 1.2 GB |
| FX vision workers, 2 x (CPU, as measured here) | 2 x 0.26 GB | 0 |
| Frame buffers, 3 cams, 1080p | 0.09-0.17 GB | 0 |
| Audio during recording | 5.76 MB/min/cam (see 4.2) | 0 |
| **Total, 3 cameras** | **about 6-9 GB** | **about 4-4.5 GB of 8 GB** |

Recommended for 3 cameras: **16 GB RAM, 8 GB VRAM**. Minimum: about **8 GB free RAM and 6 GB VRAM** with `FX_WORKERS=1` and a recording of at most 30-60 min. Each extra camera adds 30-57 MB of frames plus 5.76 MB/min of audio while recording. Face workers do not scale with cameras (cams share workers by `cam % FACE_WORKERS`), but each worker's per-camera rate drops.

Dev container (3.9 GB, 8 CPUs, no GPU): only Whisper `tiny` or `base` is usable (set `WHISPER_MODEL`). Torch/Light-ASD and WebRTC are not installed here.

## 5. Latency

### 5.1 Per-stage numbers

| Stage | Value | Tag |
|---|---|---|
| Phone capture + encode + Wi-Fi to server | 30-100 ms | estimate |
| Server VP8 1080p decode + convert + JPEG q88 | 2.7 + 0.2 + 3.2 = **6.1 ms/frame** (4 phones x 30 fps about 0.7 core) | team note (MESAJE.md 19:37, Mac) |
| Face analysis, 1280 px frame, CPU | **155 ms median** (129-309 ms), first call 222 ms | measured (here, 8 ARM cores, 1 thread/worker) |
| Face analysis, production | 33 ms/frame (was 61 ms), YuNet on CUDA 65 ms at 1080p before the 1280 cut | team note (MESAJE.md 21:04, 20:15) |
| Face analysis wait for next slot | up to `1/ANALYSIS_FPS` = 100 ms | from code |
| Vision (`fx.vision.analyze`), 1280x720, CPU, back to back (NSFW runs every 0.5 s inside) | **205 ms median** (122-407 ms), first call 452 ms | measured (here) |
| Vision wait for next slot | up to `1/FX_FPS` = **200 ms** | from code |
| Whisper `tiny`, 8 s window, int8 CPU | **1.48 s median** (1.25-1.67); model load 1.9 s | measured (here, JFK clip looped to 8 s) |
| Whisper `base`, 8 s window, int8 CPU | **2.62 s median** (2.48-3.05); model load 1.2 s | measured (here) |
| Whisper `eek/whisper-turbo-ro-en` CUDA, 15 s window, beam 5 | not measured (earlier guess for plain turbo: 0.2-0.5 s) | not measured |
| Whisper `base` int8 CPU, beam 1, 8 s window, Romanian TTS, hotwords on | commit lag (word end to commit) mean **about 7.5 s**, p90 **about 12.5 s**, max **about 14.5 s**, so above `LAG` 5 s: live captions/bleep are late on CPU | measured (here, Romanian TTS audio) |
| Hands (MediaPipe), per frame | **about 177 ms**; the live camera reached **6.7 fps** against the `FX_FPS_HI` target of 15 | measured (here, this CPU) |
| Whisper commit rule | a word is final when the next pass agrees on it, or when it ended more than `SURE = 1.5 s` before the window end; passes every `STEP = 1 s` | from `fx/transcribe.py` |
| Whisper word lag (word end to event in timeline) | **about 3.2 s tiny, about 5 s base on CPU** (figures given with the task; they match 1.5 + 0..1 + inference from the rows above); GPU about 2.3-3 s | measured earlier by the team (not re-run here: `status()["lag_ms"]`); GPU is an estimate |
| `fx.engine` rules + `timeline.add` | well under 1 ms | estimate |
| `fx.render.apply`, 1280x720: 0 effects / 1 caption / 3 effects | **0 ms** (same bytes, no decode) / **14.1 ms** / **18-24 ms** | measured (here) |
| `fx.render.apply`, 1920x1080: 0 effects / 1 caption / 3 effects | **0 ms** / **31 ms** / **41-52 ms** | measured (here) |
| Full `GET /live.jpg` with effects, 640x360 test frame, loopback | 4.4 ms | measured (here, `test_fx.py`) |
| Director decision | 1 ms/step; cut placed about 0.2 s before the speech; speech confirmed after `DETECT_LAG` about 1.1 s, compensated by `SHIFT` | team note (MESAJE.md 16:46) and code |
| Served with a fixed delay | **5.0 s** (`LAG`) | from code |

### 5.2 End-to-end: event happens to effect visible on `/live.jpg`

| Event | Chain | Total, dev CPU (measured parts) | Total, production GPU | Margin vs LAG = 5 s |
|---|---|---|---|---|
| Middle finger, gesture, NSFW (blur) | network 0.1 + wait 0.2 + vision 0.2 + engine | **about 0.5 s** | about 0.4 s (vision stays on CPU) | 4.5 s |
| "Lost" face (zoom + loading wheel on the head) | expression hold `LOST_HOLD` 0.8 s + face wait 0.04-0.12 (25/8 Hz) + face 0.155 | **about 1.0-1.1 s** (sum of measured/configured parts; end to end not measured) | not measured | about 4 s |
| Caption / profanity bleep, Whisper `tiny` CPU | 0.1 + `SURE` 1.5 + step 0..1 + 1.5 | **about 3.2-4.1 s** | n/a | about 0.9-1.8 s |
| Caption / profanity bleep, Whisper `base` CPU | 0.1 + 1.5 + 0..1 + 2.6 | **about 4.2-5.2 s** | n/a | **-0.2 to +0.8 s (can be negative)** |
| Caption / profanity, `eek/whisper-turbo-ro-en` CUDA | 0.1 + 1.5 + 0..1 + inference (not measured) | n/a | not measured (earlier guess for a turbo model: 1.8-3.1 s) | not measured |
| Brand + pointing finger | word lag as above; fingers kept `POINT_KEEP` 15 s, match window `POINT_MATCH` 2 s | same as captions | same as captions | same as captions |
| Camera cut (who speaks) | decided at `now - LAG` with 5 s of future | n/a | n/a | by design |

Render adds 14-52 ms per served frame on top, not to the event latency.

### 5.3 What breaks if the margin is exceeded

- **Captions late or truncated.** The caption event is added after its first frames were already served, so the start of each phrase is missing and the text appears about (lag - 5 s) late. With Whisper `base` on this CPU class the measured commit lag (mean about 7.5 s, p90 about 12.5 s, Romanian TTS audio) is above 5 s, so captions and bleeps come late there; on CPU the export waits `FX_TAIL` = 12 s for late words.
- **Profanity/bleep and mask.** A word can go out un-bleeped if its frames leave before the word is final. This is the most sensitive effect.
- **Effects drawn after the frame went out.** `render.apply` uses the frame's own time, so only frames still to be served get the effect. Nothing already sent is fixed.
- **Raising `LAG`** buys margin but costs RAM (frame buffer scales with `LAG`, see 4.2) and makes the live image later.
- **Slow analysis does not queue.** `analyze_faces` and `analyze_fx` skip frames when workers are busy, so slow hardware lowers the analysis rate instead of adding delay. Whisper does the same (`t_from = max(done, end - WINDOW)` jumps forward) but then drops words.

### 5.4 Serving cost and throughput

- `/live.jpg` without events: no decode, the stored bytes are returned (measured: identical bytes). With effects: decode + draw + encode **14-24 ms at 720p, 31-52 ms at 1080p** (measured here). There is no cache, so every request and every viewer pays it again. A dashboard polling at about 30 requests/s (MESAJE.md 15:00) with effects on 1080p would need about 1-1.5 cores per viewer on this CPU class (computed from 31-52 ms). `?w=` resize and `?fx=0` reduce the cost.
- Analysis throughput, this CPU class (measured per-call numbers): one face worker handles about 6 frames/s (155 ms), so 3 cameras on 4 workers cannot reach the 25 Hz hot / 8 Hz other targets here (about 6 Hz each at best). Hands cost about 177 ms/frame and the live camera reached 6.7 fps instead of 15 (measured here); the priority (hot cams first) only decides who gets the free slots. With a GPU laptop the face stage is about 30 frames/s per worker (team note, 33 ms).
- CPU contention: Whisper uses `cpu_threads = os.cpu_count()` (all cores) while 4 face + 2 vision + decode threads also run; on 8 cores this slows every stage (not measured together here).
- Ingest: 1080p VP8 decode + JPEG is 6.1 ms/frame (team note), so about 0.7 core for 4 phones at 30 fps.

## 6. Configuration

| Variable | Default | Where | Effect |
|---|---|---|---|
| `LAG` | `5.0` (from `ai/edit.py`; 0 if numpy missing) | `server.py` | live delay and director look-ahead; sets `FRAME_KEEP` |
| `FX` | `1` (`0` turns all effects off) | `server.py` | imports `fx.*`; `FX=0` saves about 7 MB and all fx workers |
| `FX_WORKERS` | `2` | `server.py` | vision worker processes (about 263 MB each here) |
| `FX_FPS_HI` / `FX_FPS_LO` | `15` / `4` (`FX_FPS` is the old name for LO) | `server.py` | vision analyses per second per camera: hot cams (live + next) / others |
| `FACE_FPS_HI` / `FACE_FPS_LO` | `25` / `8` (`ANALYSIS_FPS` is the old name for LO) | `server.py` | face analyses per second per camera: hot cams / others |
| `WHISPER_MODEL` | GPU: `eek/whisper-turbo-ro-en`; CPU: `base` | `fx/transcribe.py` | model name; overrides the device default (`large-v3` forces the standard model) |
| `WHISPER_CONTEXT` | 25 on GPU, 0 on CPU | `fx/transcribe.py` | words of `initial_prompt` taken from the last committed words; `0` disables |
| `WHISPER_LANG`, `WHISPER_HOTWORDS` | `ro`, per device | `fx/transcribe.py` | forced language (`auto` = free); hotwords override |
| `HOST` / `PORT` | `0.0.0.0` / `8443` | `server.py` | HTTPS listener |
| `TURN_URLS` (or `TURN_URL`), `TURN_USERNAME`, `TURN_PASSWORD` | empty / `regizor` / `regizor-turn` | `server.py`, `rtc.py` | TURN relay for blocked UDP |
| `FACE_DEVICE` | `auto` (`cpu` forces YuNet on CPU) | `ai/face.py` | face detector device |
| `ASD_WEIGHTS` | `pretrain_AVA_CVPR.model` | `ai/asd.py` | Light-ASD checkpoint |
| (no env var) `FACE_WORKERS` | `max(1, min(4, cpu_count - 4))` | `server.py` | face processes |
| (no env var) `rtc.FPS`, `rtc.JPEG_QUALITY` | 30, 88 | `rtc.py` | frame rate cap and JPEG quality |
| (no env var) `STEP`, `SURE`, `KEEP` | 1 s, 1.5 s, 30 s | `fx/transcribe.py` | Whisper pass interval, commit margin, audio kept (window is per device, 6.1) |

### 6.1 Whisper settings per device (`fx/transcribe.py`)

| | GPU (`_CUDA`) | CPU (`_CPU`) |
|---|---|---|
| Model | `eek/whisper-turbo-ro-en` (Romanian fine-tune of large-v3-turbo, MIT, CTranslate2 int8 in subfolder `ctranslate2-int8`, revision `ft-w12`; gated: Hugging Face login + accepting the terms, see `PORNIRE.md`; about 820 MB download) | `base` |
| Compute | `int8_float16` | `int8` |
| Beam / window | 5 / 15 s | 1 / 8 s |
| `initial_prompt` | last 25 committed words (`WHISPER_CONTEXT`) | none |
| Hotwords | brands only | brands + curse words |
| VAD | `min_silence_duration_ms` 500, `speech_pad_ms` 200 | default |
| `suppress_blank` | `False` for the eek model (card says otherwise silence yields "Mulțumesc pentru vizionare!"), else `True` | `True` |

- **Fallback.** If the eek download or load fails (no login, no network), `_load` prints one terminal line (`transcribe: modelul românesc ... Folosesc large-v3.`) and loads `large-v3` float16. A start-up `[fx]` line shows the name before loading, so it is no proof the eek model is running.
- **Accuracy, GPU model.** The author reports average Romanian WER 7.2 vs 12.1 (large-v3) vs 14.3 (turbo) over 9 public sets. **Not verified by us.** GPU latency and VRAM: not measured.
- **Accuracy, CPU (measured here, Romanian TTS audio, 13 sentences, 8 curse words).** WER-like score: tiny 0.62, base 0.47, base + hotwords 0.40, small 0.26 (small takes 6.8 s per 8 s window, too slow with `LAG` 5 s). `base` + hotwords catches 6-8 of 8 curse words (usually 6); "coaie" is always missed. RAM: tiny 228 MB, base about 359 MB (about 0.6 GB in the Romanian test).

## 7. Known limits and risks

- **Whisper margin on CPU.** `base` commits words with a mean lag of about 7.5 s (p90 about 12.5 s, max about 14.5 s; measured here, Romanian TTS), above `LAG` 5 s, so live captions and bleeps are late on CPU. `tiny` has less lag but is less accurate. The production plan (the eek Romanian model on CUDA, fallback `large-v3`) is not measured, and the author's WER figures are not verified by us.
- **Render is per request, no cache.** Each viewer repeats decode + draw + encode (14-52 ms). Several dashboards on one 1080p stream can saturate a core.
- **Spawn worker start cost.** Vision workers use `spawn` (re-import, load MediaPipe + ONNX): first result about 1.4 s in `test_fx.py`, first call 452 ms. On Windows `spawn` is the only mode and a dead worker restarts with the same cost. Face workers on Windows also reload models per process (YuNet CUDA context per worker).
- **Memory.** Each face and vision worker holds its own copy of the models (about 260-290 MB each on CPU). `FACE_WORKERS` is not configurable. A large `LAG` multiplies the frame buffer.
- **Audio buffer growth.** `audio_history` has no limit during recording: 5.76 MB/min/cam, plus a 2-3x transient at stop (estimate). A multi-hour show on 4 cams needs several GB.
- **Logos.** A repeated mention of the same brand on the same camera extends the existing logo instead of stacking a new one (`fx/engine.py`).
- **NudeNet license.** The installed wheel metadata says MIT (checked in `nn/nudenet-3.4.2.dist-info`); the upstream project and the YOLOv8-derived weights are reported as AGPL-3.0 (task note, not verified here). Needs a legal check before any product use.
- **Untested on real hardware since the pivot.** Nothing was tested on real footage, on a GPU or with real Romanian speakers. The fx pipeline ran here only on CPU with synthetic frames, clips and Romanian TTS audio. Light-ASD, WebRTC, CUDA YuNet, the eek model and the VRAM figures in 4.3 are not measured in this document.
- **Faster "lost" trigger.** `BASE_MIN` 2 s, `WARM_SAMPLES` 8, `LOST_HOLD` 0.8 s, `BROWS_UP` 0.15, `YAW_OFF` 15, `GAZE_OFF` 0.28, `LOST_COOLDOWN` 8 s; faces without own history use the baseline of other faces on the same camera. This may raise false positives (not measured). The effect is a 2x zoom (`ZOOM` = 1.0) with the loading wheel drawn on top of the head, no text; the director cuts to that camera (`tick()`, rule `lost`; a manual camera wins). The 5 s margin must be re-checked with `status()["lag_ms"]` from `GET /fx` on the production laptop.
- **Measurement caveats.** Face and vision timings were taken back to back on one synthetic frame, one process at a time; real scenes (more faces, hands in view) cost more. The JFK clip is clean speech; Whisper timings on noisy room audio were not measured.

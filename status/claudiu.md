# claudiu (AI)
- Merge: `ai/face.py` (FACS: AU25 din distanța dintre buze, AU26 din `jawOpen`). Scorul vine din mișcarea gurii în ultima secundă, deci o gură deschisă și nemișcată dă 0. Fără față, scorul e 0 după 0,5 s. Durează ~30 ms pe cadru pe CPU.
- Testat: autotest (`python -m ai.face poza.jpg`) și serverul cu cadre trimise prin `curl`. Nu e testat încă cu telefoane și oameni care vorbesc.
- Victor: pe Mac trebuie `pip install -r requirements.txt` (MediaPipe 1.4.0, merge și pe Python 3.14). Fără el, serverul merge mai departe doar pe voce. Modelul `ai/face_landmarker.task` (3,7 MB) e în repo, ca să meargă fără internet.
- Urmează: reglez pragurile (`FULL_MOTION` în `face.py`, `HOLD`/`MIN_SCORE`/`MARGIN` în `director.py`) la testul cu telefoanele.
- WebRTC (WEBRTC.md, pașii 1–3): `rtc.py` + `test_rtc.py` gata și testate, inclusiv cap-coadă cu `server.py`. `rtt` e 0 pe calea WebRTC. Urmează: CPU cu 3 fluxuri 720p.
- Scor nou: `ai/face.py` dă interesul cadrului (vorbire, față spre cameră, reacție, mișcare în platou); `director.combine()` pune imaginea înaintea vocii. Așteaptă linia din `server.py` (cerută lui Victor în MESAJE.md). Bug „voice 100%” reparat în `director.loudness`.
- Detecție nouă (16:00): `ai/face.features` + `ai/scene.py` (0.4·L + 0.4·S + 0.2·V, căscat/mestecat, reacții, plictisitor ≥ 5 s, cadru larg ghicit). Testat pe semnale simulate și printr-un proces de analiză, nu încă pe oameni. Activ după schimbarea din `server.py` cerută lui Victor. Urmează: `ai/edit.py` (Viterbi), calibrare.
- `ai/edit.py` (Viterbi cu întârziere fixă, LAG = 5 s): gata și testat pe scenarii simulate; așteaptă legarea în `server.py`/`recorder.py` (cerută lui Victor). Calibrarea: branch `calibrare`, `ai/calibrare/` (server interactiv pe 8444, protocol ghidat, `fit.py`).

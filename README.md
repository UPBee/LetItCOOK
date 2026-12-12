<p align="center"><img src="site/assets/patricut-logo.png" height="90" alt="PatriCut"></p>

<h1 align="center">PatriCut · Shoot now. Edit already.</h1>

<p align="center">
Phones become a multi-camera studio. An AI director cuts to whoever is speaking, live,<br>
and when the shoot ends you already have the video and an editor-ready Premiere / DaVinci project.
</p>

<p align="center">
<a href="https://clenci21.github.io/hackstage-hackathon/"><b>🌐 Website</b></a> ·
<a href="https://clenci21.github.io/hackstage-hackathon/#idea"><b>▶ The idea (video)</b></a> ·
<a href="https://clenci21.github.io/hackstage-hackathon/#demo"><b>▶ Live demo (video)</b></a>
</p>

<p align="center"><img src="site/assets/dashboard.jpg" alt="PatriCut Studio: three phone cameras, the program monitor and the director inspector"></p>

<table>
<tr>
<td width="50%"><img src="site/assets/regie.jpg" alt="How the director decides, live"><br><b>How the director decides, live</b>: the reason for every cut, faces that speak, and the plan for the next 5 s.</td>
<td width="50%"><img src="site/assets/cut-wide.jpg" alt="Wide shot"><br><img src="site/assets/cut-closeup.jpg" alt="Close-up"><br><b>Nobody talks → wide. Someone talks → close-up.</b></td>
</tr>
</table>

**How it works:** phones join with a link (WebRTC, 1080p + mic) → faces (YuNet, MediaPipe) → AI director (Light-ASD lip + voice, Viterbi plan 5 s ahead) → live cut recorded in sync → export MP4, vertical 9:16, Premiere XML, DaVinci EDL and markers.

---

# hackstage-hackathon

Regizor automat cu camere de telefon. Planul și contractul API: `PLAN.md`.

## Pornire

1. Mac-ul și telefoanele pe același hotspot.
2. Prima dată: `python3 -m venv .venv && .venv/bin/pip install -r requirements.txt`
   Pentru telefoane din rețele cu UDP blocat, instalați TURN o singură dată: `brew install coturn`, apoi porniți-l din rădăcina proiectului: `/opt/homebrew/opt/coturn/bin/turnserver -c turnserver.conf -n`.
   În alt terminal porniți aplicația cu `TURN_URLS='turn:IP_MAC:3478?transport=udp,turn:IP_MAC:3478?transport=tcp' TURN_USERNAME='regizor' TURN_PASSWORD='regizor-turn' .venv314/bin/python server.py`.
   Fără TURN: `.venv/bin/python server.py` (fără pachete, `python3 server.py` merge doar pe voce)
3. Pe Mac: `https://localhost:8443/`
4. Pe fiecare telefon: adresa WebRTC „Telefon 1/2/3” afișată de server. Acceptați avertismentul de certificat, apoi „Pornește camera”. WebRTC este obligatoriu pentru sunet; JPEG se deschide doar cu `?jpeg=1` și este fallback fără pistă audio.

### Windows cu placă NVIDIA (laptopul lui Claudiu, RTX 5060)

Totul rulează pe laptop: telefoanele se conectează la el, modelul de vorbire (Light-ASD) și detectorul de fețe (YuNet) merg pe CUDA.

1. Python 3.12 de pe python.org (bifați „Add python.exe to PATH”). Driver NVIDIA la zi: `nvidia-smi` trebuie să arate „CUDA Version” 12.8 sau mai mare (RTX 50xx nu merge cu torch mai vechi de cu128).
2. În folderul proiectului, în PowerShell:
   ```
   git switch main
   git pull
   py -3.12 -m venv .venv
   .venv\Scripts\python -m pip install --upgrade pip
   .venv\Scripts\pip install torch --index-url https://download.pytorch.org/whl/cu128
   .venv\Scripts\pip install -r requirements.txt
   ```
3. Verificare rapidă, trebuie să scrie `True NVIDIA GeForce RTX 5060` și `CUDAExecutionProvider` în listă:
   ```
   .venv\Scripts\python -c "import torch; print(torch.cuda.is_available(), torch.cuda.get_device_name(0))"
   .venv\Scripts\python -c "import onnxruntime as o; o.preload_dlls(); print(o.get_available_providers())"
   ```
4. Pornire: `.venv\Scripts\python server.py`. În terminal trebuie să apară `[asd] Light-ASD pe NVIDIA GeForce RTX 5060` (la prima voce primită) și `[face] YuNet pe CUDA` (o dată pe fiecare proces de analiză).
5. Firewall: la prima pornire Windows întreabă dacă Python poate primi conexiuni: bifați „Private networks” și „Allow”. Fără asta telefoanele nu se conectează (8443 TCP, plus UDP pentru WebRTC).
6. Laptopul pe același hotspot / Wi-Fi cu telefoanele; adresa pentru telefoane o scrie serverul la pornire.

Fără `openssl` instalat, certificatul HTTPS se face cu biblioteca `cryptography` (vine cu aiortc). Fără `ffmpeg`, sunetul se lipește în video cu PyAV (tot din aiortc).
Reglaje din mediu: `ANALYSIS_FPS` (implicit 10 analize/s pe cameră), `LAG` (implicit 5 s), `FACE_DEVICE=cpu` (YuNet pe procesor).

Înregistrare și export pentru Premiere: `https://localhost:8443/export`. Dezarhivați, apoi în Premiere: File → Import → `timeline.xml`.

WebRTC încearcă Full HD `1920×1080/30fps`; dacă telefonul nu oferă profilul, trece automat la `1280×720/30fps`. Masterul exportat este `1920×1080/30fps`.

Dacă macOS întreabă dacă Python poate primi conexiuni, alegeți „Allow”.
Oricine din aceeași rețea poate vedea camerele, deci folosiți hotspotul vostru.

# Pornire și instalare

Pentru echipă: cum pornim LetItCOOK pentru demo. Tot codul e în `app/`; comenzile de mai jos se dau din rădăcina repo-ului. Prezentarea proiectului e în `README.md`; planul și contractul API în `PLAN.md`.

## Pornire

1. Mac-ul și telefoanele pe același hotspot.
2. Prima dată: `python3 -m venv .venv && .venv/bin/pip install -r requirements.txt`
   Pentru telefoane din rețele cu UDP blocat, instalați TURN o singură dată: `brew install coturn`, apoi porniți-l din rădăcina proiectului: `/opt/homebrew/opt/coturn/bin/turnserver -c app/turnserver.conf -n`.
   În alt terminal porniți aplicația cu `TURN_URLS='turn:IP_MAC:3478?transport=udp,turn:IP_MAC:3478?transport=tcp' TURN_USERNAME='regizor' TURN_PASSWORD='regizor-turn' .venv314/bin/python app/server.py`.
   Fără TURN: `.venv/bin/python app/server.py` (fără pachete, `python3 app/server.py` merge doar pe voce)
   Teste: `.venv/bin/python app/test_server.py`. Unelte din `app/ai`, din folderul `app`: `cd app && ../.venv/bin/python -m ai.replay ../recordings/<folder>`.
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
4. Pornire: `.venv\Scripts\python app\server.py`. În terminal trebuie să apară `[asd] Light-ASD pe NVIDIA GeForce RTX 5060` (la prima voce primită) și `[face] YuNet pe CUDA` (o dată pe fiecare proces de analiză).
5. Firewall: la prima pornire Windows întreabă dacă Python poate primi conexiuni: bifați „Private networks” și „Allow”. Fără asta telefoanele nu se conectează (8443 TCP, plus UDP pentru WebRTC).
6. Laptopul pe același hotspot / Wi-Fi cu telefoanele; adresa pentru telefoane o scrie serverul la pornire.

Fără `openssl` instalat, certificatul HTTPS se face cu biblioteca `cryptography` (vine cu aiortc). Fără `ffmpeg`, sunetul se lipește în video cu PyAV (tot din aiortc).
Reglaje din mediu: `ANALYSIS_FPS` (implicit 10 analize/s pe cameră), `LAG` (implicit 5 s), `FACE_DEVICE=cpu` (YuNet pe procesor).

Înregistrare și export pentru Premiere: `https://localhost:8443/export`. Dezarhivați, apoi în Premiere: File → Import → `timeline.xml`.

WebRTC încearcă Full HD `1920×1080/30fps`; dacă telefonul nu oferă profilul, trece automat la `1280×720/30fps`. Masterul exportat este `1920×1080/30fps`.

Dacă macOS întreabă dacă Python poate primi conexiuni, alegeți „Allow”.
Oricine din aceeași rețea poate vedea camerele, deci folosiți hotspotul vostru.

## Model românesc pentru subtitrări (GPU)

Pe GPU subtitrările folosesc `eek/whisper-turbo-ro-en` (Whisper turbo adaptat pe română, licență MIT). Modelul cere cont Hugging Face:
1. `.venv\Scripts\huggingface-cli login` (token cu drept de citire de la huggingface.co/settings/tokens).
2. Deschideți https://huggingface.co/eek/whisper-turbo-ro-en și acceptați termenii.
3. Reporniți serverul. Prima pornire descarcă ~820 MB. Verificați în terminal că NU apare linia de mai jos și că `GET /fx` arată `eek/whisper-turbo-ro-en` la model (linia `[fx]` de la start arată numele dinainte de încărcare, nu e o dovadă).

Fără login sau fără internet scrie o linie `transcribe: modelul românesc ... Folosesc large-v3.` și continuă cu large-v3.
Reglaje: `WHISPER_MODEL=large-v3` forțează modelul standard; `WHISPER_CONTEXT=0` oprește promptul de context (dacă sare propoziții).

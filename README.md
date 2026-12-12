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

Înregistrare și export pentru Premiere: `https://localhost:8443/export`. Dezarhivați, apoi în Premiere: File → Import → `timeline.xml`.

WebRTC încearcă Full HD `1920×1080/30fps`; dacă telefonul nu oferă profilul, trece automat la `1280×720/30fps`. Masterul exportat este `1920×1080/30fps`.

Dacă macOS întreabă dacă Python poate primi conexiuni, alegeți „Allow”.
Oricine din aceeași rețea poate vedea camerele, deci folosiți hotspotul vostru.

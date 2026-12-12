# frantu (interfață)
- Dashboard refăcut pe contractul nou al lui Victor: mod Auto/Manual, selectare cameră live, flip, stare conexiune și metrice voce/față.
- Adăugat buffer vizual de 10 secunde cu timeline și scrubber; click pe un cadru îl afișează, „Înapoi la live” revine la flux.
- Responsive pentru laptop și telefon, cu controale accesibile și jurnal de activitate.
- De testat cu telefoanele reale: comenzi `/live`, refresh rapid `/cameras` și comportamentul timeline-ului când se schimbă camera live.
- Update sincronizat din `main`: backendul are acum delay comun, profil de calitate, `rtt`, camere `weak`, conflicte și `screen_time`; interfața noastră păstrează timeline-ul liniar și nu mai suprascrie un frame selectat.
- Lucrez doar în `web/index.html` și `web/camera.html`; nu modific `server.py` sau `ai/`.
- Următorul pas este testul cu telefoane reale și, separat, conectarea unui recorder/muxer pentru export MP4 din raw frames.

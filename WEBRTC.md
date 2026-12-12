# Trecerea la WebRTC: Victor + Claudiu

> Codul e acum în `app/`: căile de mai jos sunt relative la `app/` (de ex. `server.py` = `app/server.py`).

Scop: video fluid și mai clar, cu sunet, de la telefoane la Mac. Început 14:20, demo 20:00.

WebRTC comprimă și el imaginea: **nu dă raw**. Pentru colorizare rămâne separat filmarea locală pe telefon.

## Regula de siguranță

Calea veche (`/camera`, cadre JPEG) **rămâne și merge** până când cea nouă e testată.
La **17:00** decidem: dacă 3 telefoane nu merg stabil pe WebRTC, facem demo-ul pe calea veche.

## Cum arată

```
telefon (/camera-rtc) ── POST /offer (semnalizare, HTTPS) ──> server.py ──> rtc.py
telefon ═══ video + audio (WebRTC, direct în rețea) ═════════════════════> rtc.py
rtc.py ── on_frame(...) ──> server.ingest() ──> regie, FACS, dashboard
     └── PCM mono 48 kHz + timestamp ──> recorder ──> WAV/AAC sincronizat cu exportul
```

Restul aplicației nu se schimbă: tot ce vine după `ingest()` e ca acum. Biblioteca: `aiortc` (Python),
are pachete pentru macOS arm64 cu Python 3.15 (verificat pe PyPI, încă neinstalat).

## Interfața dintre voi (se stabilește acum, nu se schimbă fără mesaj)

```python
# rtc.py  (Claudiu)
def start(on_frame): ...                       # pornește bucla asyncio într-un fir separat
def offer(cam: int, sdp: str, type: str) -> dict:   # {"sdp": ..., "type": "answer"}; blochează până e gata
def command(cam: int, text: str) -> bool:      # trimite "flip" pe data channel; False dacă nu e conectat

# on_frame(cam: int, jpeg: bytes, level: float, rtt: float)
#   jpeg: cel mult 12 pe secundă; level: RMS 0..1 din audio de la ultimul cadru; rtt: ms (0 dacă nu se știe)
```

Semnalizare: `POST /offer?cam=1`, corp JSON `{"sdp": "...", "type": "offer"}`, răspuns la fel cu `answer`.
Telefonul așteaptă terminarea ICE gathering înainte să trimită oferta. Pentru rețele în care UDP direct este blocat, serverul poate porni coturn și seta `TURN_URLS`, `TURN_USERNAME`, `TURN_PASSWORD`; pagina citește automat `/rtc-config`, iar aiortc folosește aceeași configurație.

Captura cere `1920x1080 la 30 fps`; la `OverconstrainedError` sau lipsă de cameră compatibilă revine automat la `1280x720 la 30 fps`. Audio-ul este mono 48 kHz neprocesat în browser (fără AGC/NS/EC care pot robotiza vocea); serverul păstrează PCM-ul cu timestamp RTP, repară doar golurile de jitter, generează piste separate pe cameră și face crossfade de 20 ms la tăieturi. Recorderul scrie masterul la `1920x1080/30 fps` fără să piardă sincronizarea.
Data channel: îl creează telefonul, cu numele `control`.

## Cine ce face

| Pas | Victor (`victor`) | Claudiu (`claudiu`) |
|---|---|---|
| Fișiere | `server.py`, `web/camera_rtc.html`, `test_server.py` | `rtc.py`, `test_rtc.py`, `requirements.txt` |
| 1 (până la 15:00) | `ingest()` scos din `do_POST`; ruta `/offer`; ruta `/camera-rtc` | `aiortc` în `requirements.txt`; `rtc.offer()` primește video și audio |
| 2 (până la 15:30) | pagina de telefon WebRTC | cadre → JPEG, audio → RMS, apel `on_frame` |
| 3 (până la 16:00) | legare în server, un telefon real | `test_rtc.py`: un client aiortc trimite video fals, fără telefon |
| 4 (până la 16:30) | 3 telefoane, `flip` | măsoară CPU la 720p x 3; reglează rezoluția și ritmul |
| după 17:00 | export HD | sunet în înregistrare |

Fiecare poate lucra fără celălalt până la pasul 3: Claudiu testează cu un `on_frame` care doar numără,
Victor cu un `rtc.py` care încă nu există (serverul pornește și fără el).

Frantu: `web/index.html` și `web/camera.html` rămân ale tale, neschimbate.

## De verificat devreme

1. `pip install aiortc` reușește pe ambele laptopuri.
2. iPhone (Safari) se conectează la server pe rețeaua voastră.
3. CPU cu 3 fluxuri: dacă e prea mult, 640x360 în loc de 720p.

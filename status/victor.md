# victor (backend)
- Merge: server HTTPS, telefoane conectate, comutare pe voce, mod manual (`POST /live`), loc pentru `ai/face.py`. Comutarea pe voce e testată doar cu niveluri simulate.
- Frantu: `web/` e al tău de acum. Contractul are câmpuri noi (`mode`, `voice`, `face`).
- Claudiu: `ai/` e al tău. `ai/director.py` există; adaugă `ai/face.py` și `requirements.txt`. MediaPipe 1.4.0 are pachet pentru macOS arm64 (neinstalat încă).
- Nou: regizorul rulează și fără dashboard; `/cameras` are `conflict` și `screen_time`; `GET /live.jpg`. Test: `python3 test_server.py`.
- Sincronizare: buffer comun, calitate după cea mai slabă cameră, `rtt`/`weak`/`delay_ms`/`profile` în `/cameras`.
- Frantu: am modificat puțin `web/camera.html` (ping + calitate) și `web/index.html` (imaginea mare la 100 ms; timeline-ul nu mai e suprascris). Luați `main` înainte să continuați.

Mesajele sunt acum în `MESAJE.md`.

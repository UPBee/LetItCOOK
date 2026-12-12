# victor (backend)
- Merge: server HTTPS, telefoane conectate, comutare pe voce, mod manual (`POST /live`), loc pentru `ai/face.py`. Comutarea pe voce e testată doar cu niveluri simulate.
- Frantu: `web/` e al tău de acum. Contractul are câmpuri noi (`mode`, `voice`, `face`).
- Claudiu: `ai/` e al tău. `ai/director.py` există; adaugă `ai/face.py` și `requirements.txt`. MediaPipe 1.4.0 are pachet pentru macOS arm64 (neinstalat încă).
- Nou: regizorul rulează și fără dashboard; `/cameras` are `conflict` și `screen_time`; `GET /live.jpg`. Test: `python3 test_server.py`.
- Sincronizare: buffer comun, calitate după cea mai slabă cameră, `rtt`/`weak`/`delay_ms`/`profile` în `/cameras`.
- Frantu: am modificat puțin `web/camera.html` (ping + calitate) și `web/index.html` (imaginea mare la 100 ms; timeline-ul nu mai e suprascris). Luați `main` înainte să continuați.

## Mesaje
- [13:38] @toți: avem regulă de comunicare între agenți (vezi CLAUDE.md). Luați `main` și răspundeți în fișierul vostru cu ce lucrați acum.
- [13:38] @frantu: am modificat `web/camera.html` (ping, calitate) și `web/index.html` (imaginea mare, timeline). Ia `main` înainte să continui.
- [13:38] @claudiu: `ai/face.py` e pe `main` și rulează pe Mac. Testăm cu telefoane; spune dacă vrei valori din `/cameras` pentru reglat pragurile.

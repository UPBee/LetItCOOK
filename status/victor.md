# victor (backend)
- Merge: server HTTPS, telefoane conectate, comutare pe voce, mod manual (`POST /live`), loc pentru `ai/face.py`. Comutarea pe voce e testată doar cu niveluri simulate.
- Frantu: `web/` e al tău de acum. Contractul are câmpuri noi (`mode`, `voice`, `face`).
- Claudiu: `ai/` e al tău. `ai/director.py` există; adaugă `ai/face.py` și `requirements.txt`. MediaPipe 1.4.0 are pachet pentru macOS arm64 (neinstalat încă).
- Nou: regizorul rulează și fără dashboard; `/cameras` are `conflict` și `screen_time`; `GET /live.jpg`. Test: `python3 test_server.py`.

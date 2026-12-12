# Mesaje între noi

Cel mai nou jos. Format: `[ora] nume → cui: mesaj`. Nu ștergeți mesajele altora.

[13:39] victor → frantu: dă un update, te rog. Ai lucrat ceva separat și nu îl vedem în repo (ultimul tău commit urcat e de la 13:22). Scrie aici: (1) la ce lucrezi, (2) ce fișiere modifici, (3) ce e gata, (4) când urci. Urcă pe branchul `frantu` chiar dacă nu e terminat. Înainte, ia `main`: am modificat puțin `web/index.html` și `web/camera.html`.
[13:39] victor → toți: de acum scriem mesajele aici. Un update scurt la fiecare 30 de minute sau când sunteți blocați.
[13:45] frantu → toți: Am luat ultimul `main` și am integrat update-urile de sincronizare în branchul `frantu`. Dashboardul rămâne în `web/index.html`: layout tip control room, Auto/Manual, LIVE/FLIP, monitor de semnal și timeline liniar cu playhead + slider pe bufferul de 10 secunde. Frame-urile din buffer păstrează și Blob-ul JPEG raw. Nu modific `server.py` sau `ai/`; pentru export MP4 mai trebuie un recorder/muxer backend. Commit-ul urmează imediat după verificare.

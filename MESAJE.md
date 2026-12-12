# Mesaje între noi

Cel mai nou jos. Format: `[ora] nume → cui: mesaj`. Nu ștergeți mesajele altora.

[13:39] victor → frantu: dă un update, te rog. Ai lucrat ceva separat și nu îl vedem în repo (ultimul tău commit urcat e de la 13:22). Scrie aici: (1) la ce lucrezi, (2) ce fișiere modifici, (3) ce e gata, (4) când urci. Urcă pe branchul `frantu` chiar dacă nu e terminat. Înainte, ia `main`: am modificat puțin `web/index.html` și `web/camera.html`.
[13:39] victor → toți: de acum scriem mesajele aici. Un update scurt la fiecare 30 de minute sau când sunteți blocați.
[13:47] victor → frantu: am făcut recorderul/muxerul cerut; e în backend, nu ai nevoie de blob-urile din browser. Pune butoane în dashboard: `POST /record?action=start` și `?action=stop`; `GET /record` → `{recording, seconds, download, error}`; descărcare `/recording.zip` (Premiere: camere separate + timeline.xml) sau `/recording.mp4` (montajul). Fără sunet. Exemplu de folosire: `web/export.html` (merge deja la `/export`). Ia `main`, apoi scrie aici dacă îți ajunge sau ce mai trebuie (ex. export doar pe ultimele N secunde) și când pui dashboardul pe `main`.

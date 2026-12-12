# patrick (AI / vorbitor activ)
Branch `patrick`:
- `ai/face.py`: detector YuNet + corecție de lumină (în loc de MediaPipe pe tot cadrul); fiecare față are `box` și `crop` 224 gri.
- `ai/asd.py` + `ai/light_asd/`: Light-ASD (audio+față) dă scor de vorbire per față; `ai/scene.py` îl folosește ca dovadă principală (câmpul `A` în `/debug/scene`), altfel regulile vechi.
- Audio revine în decizia de vorbitor (anulează decizia de la 16:40, doar imagine). `server.py` trimite PCM-ul fiecărei camere la `asd.add_audio`.

## Pe Mac-ul cu serverul
1. `git fetch && git switch patrick`
2. În `.venv314`: `pip install -r requirements.txt` (torch CPU/MPS)
3. Repornește `server.py`; telefoanele pe WebRTC: `/join` (wide: `/join?wide=1`)
4. Verifică `/debug/scene`: `A` trebuie să fie număr, nu `null`.

## Replay pe o filmare (fără telefoane)
`python -m ai.replay recordings/<folder> [--fps 10] [--seconds N]` (folder cu `cam*.mp4` + `audio_cam*.wav`, sau un video simplu). Printează la 0,5 s fețele, p, A, vorbește, scorul camerei, apoi sumar.

## Fallback
`DETECTOR = "mediapipe"` în `ai/face.py`, sau dezinstalează torch: revine comportamentul vechi (A = None).

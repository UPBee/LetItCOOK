# patrick (AI, efecte PIVOT)

Branch `patrick`, ultimul commit a954148. Nu e încă pe `main`.

## Ce e gata
- `app/fx/`: strat de efecte peste `/live.jpg`, cu bufferul de 5 s.
  - `vision.py`: mâini cu MediaPipe (deget mijlociu, arătat cu degetul, 👍) și NudeNet.
  - `transcribe.py`: faster-whisper în română. Pe CUDA folosește large-v3-turbo, pe CPU base.
  - `words.py`: înjurături în română, branduri, declanșatoare.
  - `engine.py`: transformă detecțiile în evenimente. `timeline.py` le păstrează, `render.py` le desenează.
  - `logos.py`: DB SQLite cu 21 de branduri (10 cu logo real). Import: `python -m fx.logos import <img> <brand> "<Nume>" alias1,alias2`.
  - `bleep.py`: beep de 1 kHz generat în cod.
  - `replay.py`: efectele pe un video, offline.
- Exportul are și formate cu efecte: `final_fx.mp4`, `captions.srt`, `audio_fx.wav`, `recording_fx.zip`.
- Butoane: Captions, Censor, Edits (`POST /fx`, `FX_OFF`). `FX=0` oprește tot stratul.

## Limite cunoscute
- Pe CPU, Whisper base vine cu ~7,5 s în urmă (max ~14 s). Live, subtitrările și beep-ul vin târziu. Exportul așteaptă 12 s (`FX_TAIL`).
- Prinde 6-8 din 8 înjurături pe voce sintetică. „coaie” nu e prins.
- Netestat: imagini reale, GPU, telefoane după pivot, butoanele în browser.

## Pornire
`pip install -r requirements.txt`, apoi `python app/server.py`. La pornire apare rândul `[fx]` cu modelul și fps-ul.

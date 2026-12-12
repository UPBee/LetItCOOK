# Plan: regizor automat cu camere de telefon

> Codul e acum în `app/`: căile de mai jos sunt relative la `app/` (de ex. `server.py` = `app/server.py`).

Telefoanele filmează, laptopul adună imaginile și comută singur pe camera cea mai interesantă.

**Primul demo: azi la 20:00.** 3 telefoane (iPhone + Android), toate pe hotspot propriu.

## Cum se leagă

```
telefoane ── HTTPS: cadre JPEG + volum ──> Mac (server Python) ──> dashboard în browser
          <── comenzi (ex. "flip") ──
```

- Telefonul deschide o pagină web; nu se instalează nimic. Camera și microfonul cer **HTTPS**, deci certificat local (acceptat o dată).
- Aceeași rețea pentru toate. Sunetul nu pleacă de pe telefon, doar volumul.
- Preprocesarea se face pe server, în timp real.

## Cine vorbește primește ecranul

1. **Sunet** (gata): volumul fiecărui telefon peste zgomotul lui de fond.
2. **FACS** (de făcut): mișcarea gurii din unitățile de acțiune AU25 (buze deschise) și AU26 (maxilar coborât), cu MediaPipe Face Landmarker. Contează mișcarea, nu doar gura deschisă.
3. `score = director.combine(...)`: imaginea (vorbire, față spre cameră, reacție, mișcare) contează 0,75, vocea 0,25; cu un singur microfon decide doar imaginea. Camera se schimbă cel mult o dată la 1,5 s.

## Sincronizare

- Toate camerele sunt redate cu aceeași întârziere (0,3–1 s), aleasă după cel mai mare ping.
- Toate telefoanele primesc aceeași calitate (`good` / `medium` / `low`), după cel mai slab.
- O cameră cu peste 1,2 s întârziere e `weak`: nu mai e aleasă automat și nu le trage în jos pe celelalte.
- `/cameras` are în plus `delay_ms`, `profile`, iar fiecare cameră `rtt`, `weak` și `mic` (false = nu vine sunet; atunci contează doar fața).

## Montaj (`montage.py`)

- Live: cine vorbește primește ecranul; cu cameră largă, trece pe ea la liniște, când vorbesc doi deodată și ca respirație după 12 s.
- La oprirea înregistrării, aceleași reguli se aplică din nou pe tot filmul (netezire în ambele direcții, fără cadre sub 2 s) → `final.mp4`, `final.xml`.

## Cine ce face

Fiecare fișier are un singur proprietar. Așa nu apar conflicte.

| Cine | Branch | Fișiere | Ce urmează |
|---|---|---|---|
| **Victor**: backend | `victor` | `server.py`, `recorder.py`, `web/export.html`, `test_server.py`, `README.md`, `PORNIRE.md`, `PLAN.md`, `CLAUDE.md` | stabilitate, integrare |
| **Frantu**: interfață | `frantu` | `web/index.html`, `web/camera.html` | dashboard frumos, butoane Auto / manual |
| **Claudiu**: AI | `claudiu` | `ai/`, `requirements.txt` | `ai/face.py` (FACS), reglat `ai/director.py` |

## Contractul (nu se schimbă fără să anunțați în `status/`)

| Cerere | Ce face |
|---|---|
| `POST /frame?cam=1&level=0.05&rtt=90` (corp: JPEG) | cadru, volum (RMS), ping în ms; răspuns: `{"command": null sau "flip", "profile": {"width": 640, "quality": 0.6, "interval": 125}}` |
| `GET /cameras` | `{"live": 1, "mode": "auto", "cameras": [{"id": 1, "voice": 0.8, "face": null, "score": 0.8, "age": 40, "conflict": false, "screen_time": 12.5}]}` (`conflict` = două telefoane pe același număr; `screen_time` = secunde live) |
| `GET /frame/1.jpg` | ultimul cadru al camerei 1 |
| `GET /live.jpg` | cadrul camerei live (pentru proiector) |
| `POST /record?action=start` / `stop` | pornește / oprește înregistrarea; exportul include audio AAC și pistele WAV separate |
| `GET /record` | `{"recording": false, "seconds": 12.3, "download": "/recording.zip", "error": null}` |
| `GET /join` (`?wide=1`, `?rtc=1`) | dă telefonului primul număr liber; un link pentru oricâte camere |
| `POST /wide?cam=4` | camera cu cadrul larg (`0` = niciuna) |
| `GET /recording.<format>` | `final.mp4`, `final.xml` (rafinate), `markers.csv`, `markers.edl`, `zip`, `mp4`, `mov`, `webm`, `gif`, `vertical.mp4`, `edl`, `csv` |
| `POST /live?cam=2` / `POST /live?cam=auto` | alege manual camera live / revine la automat |
| `POST /command?cam=1&action=flip` | camera față / spate |

Pentru AI (Python, apelate de server):

```python
# ai/face.py  (Claudiu; serverul îl încarcă singur la repornire)
def analyze(cam: int, jpeg: bytes) -> float: ...   # 0..1: cât de mult vorbește fața

# ai/director.py
def loudness(cam: int, level: float) -> float: ...
def choose(scores: dict[int, float], current: int | None, now: float) -> int | None: ...
```

`analyze` rulează pe un fir separat, pe cel mai nou cadru: dacă e lentă, sare cadre, nu blochează video-ul.

## Până la 20:00

| Până la | Ce trebuie să meargă |
|---|---|
| 16:00 | 3 telefoane simultan, comutare pe voce |
| 18:00 | FACS + interfața nouă |
| 19:00 | totul pe `main`, test de la zero |
| 20:00 | demo; după 19:00 doar reparații |

## Git: cum comunică laptopurile

`main` = codul tuturor, mereu funcțional. Fiecare lucrează pe branchul cu numele lui.

Prima dată (Claudiu pune `claudiu` în loc de `frantu`):

```bash
git clone https://github.com/clenci21/hackstage-hackathon.git
cd hackstage-hackathon
git switch -c frantu
```

La fiecare bucată care merge (cam la 30–45 de minute):

```bash
git add -A && git commit -m "ce am făcut"
git fetch origin && git merge origin/main     # iei ce au făcut ceilalți
git push -u origin HEAD                       # salvezi branchul tău
git switch main && git pull
git merge --no-ff frantu && git push          # pui munca ta în main
git switch frantu
```

Toți trebuie să fie colaboratori pe repo (GitHub → Settings → Collaborators).

## Mesaje între laptopuri

`status/victor.md`, `status/frantu.md`, `status/claudiu.md`. Scrieți scurt: ce merge, la ce lucrați, ce vă trebuie de la ceilalți.

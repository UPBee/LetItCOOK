# Plan: regizor automat cu camere de telefon

Telefoanele filmează, laptopul adună imaginile și comută singur pe camera cea mai interesantă.

**Primul demo: azi la 20:00.** 3 telefoane (iPhone + Android), toate pe hotspot propriu.

## Cum se leagă

```
telefon 1 ─┐
telefon 2 ─┼─ HTTPS (cadre JPEG) ──> Mac (server Python) ──> dashboard în browser
telefon 3 ─┘ <── comenzi (ex. "flip") ──┘
```

- Telefonul deschide o pagină web. Nu se instalează nimic.
- Browserul dă acces la cameră doar pe **HTTPS**. Folosim un certificat generat local; pe telefon apare un avertisment pe care îl acceptați o dată.
- Pe același hotspot nu e nevoie de tunel. Plan B dacă telefoanele nu văd laptopul: tunel `cloudflared` (trebuie instalat, folosește date mobile).
- Trimitem cadre JPEG (640x360, ~8 pe secundă), nu WebRTC. E mai simplu și merge și prin tunel. Nu avem sunet în prima versiune.
- Server în Python, pe Mac-ul principal. **Preprocesarea se face pe server**, în timp real; întâi mișcare, apoi fețe și reacții.
- Pentru MediaPipe (reacții) probabil trebuie Python 3.12; pe Mac e acum doar 3.15.

## Contractul (nu se schimbă fără să anunțați în `status/`)

| Cerere | Ce face |
|---|---|
| `POST /frame?cam=1` (corp: JPEG) | telefonul trimite un cadru; răspuns: `{"command": null}` sau `{"command": "flip"}` |
| `GET /cameras` | `{"live": 1, "cameras": [{"id": 1, "score": 0.42, "age": 120}]}` (`age` = ms de la ultimul cadru) |
| `GET /frame/1.jpg` | ultimul cadru al camerei 1 |
| `POST /command?cam=1&action=flip` | dashboardul cere o comandă |

Funcțiile de AI (Python, apelate de server):

```python
# ai/score.py
def score(cam: int, jpeg: bytes) -> float: ...   # între 0 și 1

# ai/director.py
def choose(scores: dict[int, float], current: int | None) -> int | None: ...   # camera de pus live
```

## Cine ce face

Fiecare fișier are un singur proprietar. Așa nu apar conflicte.

| Laptop | Branch | Fișiere | Primul rezultat |
|---|---|---|---|
| Main / server | `laptop/server` | `server.py`, `web/index.html`, `README.md` | server HTTPS + dashboard cu 3 imagini |
| Camere | `laptop/camera` | `web/camera.html` | telefonul trimite cadre, face flip la comandă |
| AI | `laptop/ai` | `ai/score.py`, `ai/director.py`, `requirements.txt` | scor din mișcare + alegerea camerei |

Dacă sunteți doar 2, laptopul de server ia și camerele.

## Etape până la 20:00

| Până la | Ce trebuie să meargă |
|---|---|
| 14:00 | un telefon apare pe dashboard |
| 16:00 | 3 telefoane simultan, pe hotspot |
| 18:00 | scor din mișcare și comutare automată |
| 19:00 | totul pe `main`, test de la zero |
| 20:00 | demo; după 19:00 doar reparații |

După demo: reacții pe față (zâmbet, surpriză) cu MediaPipe, sunet, zoom, mai multe camere.

## Git: cum comunică laptopurile

`main` = codul tuturor, mereu funcțional. Nimeni nu scrie direct în el; fiecare lucrează pe branchul lui.

Prima dată, pe fiecare laptop (înlocuiți cu branchul vostru):

```bash
git clone https://github.com/clenci21/hackstage-hackathon.git
cd hackstage-hackathon
git switch -c laptop/camera
```

Ciclul, la fiecare bucată care merge (cam la 30–45 de minute):

```bash
git add -A && git commit -m "ce am făcut"
git fetch origin && git merge origin/main     # iei ce au făcut ceilalți
git push -u origin HEAD                       # salvezi branchul tău
git switch main && git pull
git merge --no-ff laptop/camera && git push   # pui munca ta în main
git switch laptop/camera
```

Toți trebuie să fie colaboratori pe repo (GitHub → Settings → Collaborators).

## Mesaje între laptopuri

Fiecare are fișierul lui: `status/server.md`, `status/camera.md`, `status/ai.md`.
Scrieți scurt: ce merge, la ce lucrați, ce vă trebuie de la ceilalți. Ajunge la ei prin `main`.

## Riscuri de verificat devreme

1. Telefoanele pe hotspot pot ajunge la laptop? Testați în prima oră.
2. Safari pe iPhone acceptă certificatul și pornește camera? Testați în prima oră.
3. Ecranul telefonului se stinge și oprește camera: opriți blocarea automată.

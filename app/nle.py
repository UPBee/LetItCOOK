"""Cronologia pentru editare, gândită întâi pentru Premiere (Final Cut Pro 7 XML; o citește și Resolve).

Piste video, de jos în sus:
  V1..Vn   fiecare cameră, întreagă (materialul brut, sincron)
  Vn+1     MONTAJ: tăieturile regizorului. Fiecare clip e tăiat din fișierul întreg,
           deci editorul poate trage de capete în ambele direcții.
  Vn+2     ALTERNATIVE: dezactivate; acolo unde altă cameră avea și ea ceva, cu rezervă în jur.
Marcaje pe secvență: fiecare tăietură (cu zona de ±1 s) și zonele unde merită lucrat.

Test: python3 nle.py
"""
from pathlib import Path
from urllib.parse import quote
from xml.sax.saxutils import escape

CUT_BUFFER = 1.0    # zona marcată în jurul unei tăieturi (±)
ALT_BUFFER = 2.0    # rezerva de la capetele unui clip alternativ
INTERESTING = 0.5   # scor de la care o cameră nefolosită merită văzută
MIN_ZONE = 0.7      # secunde; sub atât e doar o tresărire
LONG_SHOT = 12.0
SHORT_SHOT = 2.5
LABELS = ["Iris", "Caribbean", "Lavender", "Cerulean", "Forest", "Rose", "Mango", "Violet"]
RESOLVE_COLORS = {"cut": "Blue", "both": "Yellow", "missed": "Red", "long": "Green", "short": "Purple", "join": "Cyan",
                  "boring": "Pink"}
BORING_LABEL = "Yellow"


def segments(cuts, total):
    """[(start, end, camera)] în cadre."""
    ends = [start for start, _ in cuts[1:]] + [total]
    return [(start, end, cam) for (start, cam), end in zip(cuts, ends)]


def pieces(start, end, boring):
    """Bucata [start, end) tăiată la marginile zonelor plictisitoare: [(a, b, e_plictisitoare)]."""
    edges = sorted({start, end} | {e for zone in boring for e in zone if start < e < end})
    return [(a, b, any(x <= a and b <= y for x, y in boring)) for a, b in zip(edges, edges[1:])]


def timecode(frame, fps):
    return f"{frame // (fps * 3600):02}:{frame // (fps * 60) % 60:02}:{frame // fps % 60:02}:{frame % fps:02}"


def unused_moments(cuts, log, fps):
    """Zone în care o cameră care NU e în montaj avea scor mare: [(start, end, camera, și_cea_din_montaj)]."""
    shown = {}
    for start, end, cam in segments(cuts, len(log)):
        for i in range(start, end):
            shown[i] = cam
    zones, run = [], None  # run = [start, camera, câte cadre au vorbit ambele]
    for i in range(len(log) + 1):
        cam, both = None, False
        if i < len(log) and i in shown:
            scores, _, wide = log[i]
            others = {c: s for c, s in scores.items() if c not in (shown[i], wide) and s >= INTERESTING}
            if others:
                cam = run[1] if run and run[1] in others else max(others, key=others.get)
                both = scores.get(shown[i], 0) >= INTERESTING and shown[i] != wide
        if run and cam != run[1]:
            start, previous, together = run
            if i - start >= MIN_ZONE * fps:
                zones.append((start, i, previous, together > (i - start) / 2))
            run = None
        if cam is not None:
            run = run or [i, cam, 0]
            run[2] += both
    return zones


def markers(cuts, log, fps, boring=()):
    """[{kind, name, comment, start, end}] sortate în timp."""
    total, found = len(log), []

    def add(kind, start, end, name, comment):
        found.append({"kind": kind, "start": max(0, int(start)), "end": min(total, int(end)),
                      "name": name, "comment": comment})

    parts = segments(cuts, total)
    for n, (start, end, cam) in enumerate(parts):
        length = (end - start) / fps
        if n:
            before = parts[n - 1][2]
            after = log[start:start + fps]  # regia finală taie puțin înainte, deci ne uităm după tăietură
            scores = {c: sum(s.get(c, 0) for s, _, _ in after) / len(after) for c in (before, cam)} if after else {}
            add("cut", start - CUT_BUFFER * fps, start + CUT_BUFFER * fps, f"Tăietura {n}: CAM {before} → CAM {cam}",
                f"scor mediu în secunda de după: CAM {before} {scores.get(before, 0):.2f}, CAM {cam} {scores.get(cam, 0):.2f}. "
                f"Zona de ±{CUT_BUFFER:g} s: aici se poate muta tăietura.")
        if length > LONG_SHOT:
            add("long", start, end, f"Cadru lung ({length:.0f} s)", "Se poate sparge cu un cadru de reacție sau larg.")
        elif length < SHORT_SHOT and 0 < n < len(parts) - 1:
            add("short", start, end, f"Cadru scurt ({length:.1f} s)", "De lungit sau de scos.")
    for start, end, cam, both in unused_moments(cuts, log, fps):
        if both:
            add("both", start, end, f"Doi deodată: și CAM {cam}", "Alternativa e pe pista de sus, dezactivată.")
        else:
            add("missed", start, end, f"Moment nefolosit: CAM {cam}", "Alternativa e pe pista de sus, dezactivată.")
    for start, end in boring:
        add("boring", start, end, f"PLICTISITOR ({(end - start) / fps:.0f} s)",
            "Fără vorbă, reacție sau mișcare. Toate pistele sunt tăiate aici: Label > Select Label Group, apoi Ripple Delete.")
    cameras = sorted({c for scores, _, _ in log for c in scores})
    for cam in cameras:
        first = next(i for i, (scores, _, _) in enumerate(log) if cam in scores)
        if first > fps:
            add("join", first, first + fps, f"CAM {cam} intră aici", "Înainte de asta fișierul ei e negru.")
    return sorted(found, key=lambda m: (m["start"], m["end"]))


def alternative_clips(cuts, log, fps):
    """Clipurile de pe pista ALTERNATIVE: zona plus rezerva, fără suprapuneri."""
    clips = []
    for start, end, cam, _ in unused_moments(cuts, log, fps):
        start = max(0, int(start - ALT_BUFFER * fps))
        end = min(len(log), int(end + ALT_BUFFER * fps))
        if clips and start < clips[-1][1]:
            if clips[-1][2] == cam:
                clips[-1] = (clips[-1][0], end, cam)
                continue
            start = clips[-1][1]
        if end > start:
            clips.append((start, end, cam))
    return clips


def file_url(path):
    """Calea unui clip pentru Premiere/Resolve, ca pe Mac și pe Windows: file://localhost/C%3A/hs/cam1.mp4
    (cu bare /, nu C%3A%5Chs%5C..., pe care Premiere nu-l găsește pe alt calculator decât dacă îl cauți de mână)."""
    p = path.as_posix()
    return "file://localhost" + quote(p if p.startswith("/") else "/" + p)


def audio_xml(folder, mix, cameras, total, fps, rate, boring=()):
    """Pistele de sunet: întâi mixul montajului (pornit), apoi câte una pe cameră (oprite, ca să nu facă ecou)."""
    wanted = [("audio-mix", mix, "SUNET MONTAJ", True)]
    wanted += [(f"audio-{cam}", f"audio_cam{cam}.wav", f"SUNET CAM {cam}", False) for cam in cameras]
    look = "<samplecharacteristics><depth>16</depth><samplerate>48000</samplerate></samplecharacteristics>"
    tracks = []
    for key, name, label, enabled in wanted:
        if not name or not (Path(folder) / name).exists():
            continue
        url = file_url((Path(folder) / name).resolve())
        on = "TRUE" if enabled else "FALSE"
        source = (f'<file id="file-{key}"><name>{name}</name><pathurl>{escape(url)}</pathurl>{rate}'
                  f"<duration>{total}</duration><media><audio>{look}<channelcount>1</channelcount></audio></media></file>")
        clips = []
        for i, (start, end, dull) in enumerate(pieces(0, total, boring)):
            tag = f"<labels><label2>{BORING_LABEL}</label2></labels>" if dull else ""
            clips.append(
                f'<clipitem id="clip-{key}-{i}"><masterclipid>master-{key}</masterclipid>'
                f"<name>{'PLICTISITOR ' if dull else ''}{label}</name><enabled>{on}</enabled><duration>{total}</duration>{rate}"
                f"<start>{start}</start><end>{end}</end><in>{start}</in><out>{end}</out>"
                + (source if i == 0 else f'<file id="file-{key}"/>')
                + f"<sourcetrack><mediatype>audio</mediatype><trackindex>1</trackindex></sourcetrack>{tag}</clipitem>")
        tracks.append(f'<track MZ.TrackName="{label}">{"".join(clips)}<enabled>{on}</enabled><locked>FALSE</locked></track>')
    if not tracks:
        return ""
    return f"<audio><numOutputChannels>2</numOutputChannels><format>{look}</format>{''.join(tracks)}</audio>"


def premiere_xml(folder, title, cuts, log, fps, size, mix=None, boring=()):
    total = len(log)
    width, height = size
    rate = f"<rate><timebase>{fps}</timebase><ntsc>FALSE</ntsc></rate>"
    look = (f"<samplecharacteristics>{rate}<width>{width}</width><height>{height}</height>"
            "<anamorphic>FALSE</anamorphic><pixelaspectratio>square</pixelaspectratio>"
            "<fielddominance>none</fielddominance></samplecharacteristics>")
    cameras = sorted({c for scores, _, _ in log for c in scores} | {c for _, c in cuts})
    defined, count = set(), 0

    def clip(cam, start, end, enabled=True):
        """Unul sau mai multe clipuri: tăiat la zonele plictisitoare, ca să se poată șterge pe toate pistele."""
        return "".join(part(cam, a, b, enabled, dull) for a, b, dull in pieces(start, end, boring))

    def part(cam, start, end, enabled, dull):
        nonlocal count
        count += 1
        name = f"cam{cam}.mp4"
        if cam in defined:
            source = f'<file id="file-{cam}"/>'
        else:  # prima apariție descrie fișierul, restul doar îl numesc
            defined.add(cam)
            url = file_url((Path(folder) / name).resolve())
            source = (f'<file id="file-{cam}"><name>{name}</name><pathurl>{escape(url)}</pathurl>{rate}'
                      f"<duration>{total}</duration><media><video>{look}</video></media></file>")
        clip_name = f"{'PLICTISITOR ' if dull else ''}CAM {cam}"
        return (f'<clipitem id="clip-{count}"><masterclipid>master-{cam}</masterclipid><name>{clip_name}</name>'
                f"<enabled>{'TRUE' if enabled else 'FALSE'}</enabled><duration>{total}</duration>{rate}"
                f"<start>{start}</start><end>{end}</end><in>{start}</in><out>{end}</out>{source}"
                f"<labels><label2>{BORING_LABEL if dull else LABELS[cameras.index(cam) % len(LABELS)]}</label2></labels></clipitem>")

    def track(name, clips):
        return (f'<track MZ.TrackName="{name}">{"".join(clips)}'
                "<enabled>TRUE</enabled><locked>FALSE</locked></track>")

    tracks = [track(f"CAM {cam}", [clip(cam, 0, total)]) for cam in cameras] if total else []
    tracks.append(track("MONTAJ", [clip(cam, start, end) for start, end, cam in segments(cuts, total) if end > start]))
    alternatives = [clip(cam, start, end, enabled=False) for start, end, cam in alternative_clips(cuts, log, fps)]
    if alternatives:
        tracks.append(track("ALTERNATIVE", alternatives))
    marks = "".join(f"<marker><name>{escape(m['name'])}</name><comment>{escape(m['comment'])}</comment>"
                    f"<in>{m['start']}</in><out>{m['end']}</out></marker>" for m in markers(cuts, log, fps, boring))
    return ('<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE xmeml>\n<xmeml version="4">'
            f'<sequence id="sequence-1"><name>{escape(title)}</name><duration>{total}</duration>{rate}'
            f"<timecode>{rate}<string>00:00:00:00</string><frame>0</frame><displayformat>NDF</displayformat></timecode>"
            f"<media><video><format>{look}</format>{''.join(tracks)}</video>"
            f"{audio_xml(folder, mix, cameras, total, fps, rate, boring)}</media>{marks}</sequence></xmeml>\n")


def edl(title, cuts, total, fps):
    """CMX3600 simplu. Sursa și montajul au același timecode, fiindcă fișierele sunt sincrone."""
    lines = [f"TITLE: {title}", "FCM: NON-DROP FRAME", ""]
    for i, (start, end, cam) in enumerate(segments(cuts, total), 1):
        a, b = timecode(start, fps), timecode(end, fps)
        lines += [f"{i:03}  AX       V     C        {a} {b} {a} {b}", f"* FROM CLIP NAME: cam{cam}.mp4"]
    return "\n".join(lines) + "\n"


def resolve_markers(title, marks, fps):
    """Marcaje colorate pentru DaVinci Resolve (Timelines → Import → Timeline Markers from EDL)."""
    lines = [f"TITLE: {title}", "FCM: NON-DROP FRAME", ""]
    for i, m in enumerate(marks, 1):
        a, b = timecode(m["start"], fps), timecode(m["start"] + 1, fps)
        lines += [f"{i:03}  001      V     C        {a} {b} {a} {b}",
                  f" |C:ResolveColor{RESOLVE_COLORS[m['kind']]} |M:{m['name']} |D:{max(1, m['end'] - m['start'])}", ""]
    return "\n".join(lines)


def markers_csv(marks, fps):
    rows = ["de_la,pana_la,tip,nume,comentariu"]
    for m in marks:
        comment = m["comment"].replace('"', "'")
        rows.append(f'{timecode(m["start"], fps)},{timecode(m["end"], fps)},{m["kind"]},"{m["name"]}","{comment}"')
    return "\n".join(rows) + "\n"


GUIDE = """CUM DESCHIDEȚI MONTAJUL ÎN PREMIERE PRO
1. Dezarhivați tot folderul și lăsați fișierele împreună.
2. File > Import > final.xml  (montajul rafinat)  sau  timeline.xml (exact cum s-a comutat live).
3. Dacă Premiere cere fișierele, alegeți cam1.mp4 din acest folder; restul se leagă singure.

PISTE, de jos în sus: câte una pe cameră (material întreg), apoi MONTAJ, apoi ALTERNATIVE
(clipuri dezactivate: clic dreapta > Enable ca să le folosiți).
MARCAJE: fereastra Markers. Fiecare tăietură are zona de +/-1 s, plus zonele unde merită lucrat.

MOMENTE PLICTISITOARE (galben, nume PLICTISITOR): sunt tăiate pe toate pistele, dar nu șterse.
Ca să le scoateți: clic dreapta pe unul > Label > Select Label Group, apoi Shift+Delete (Ripple Delete).

CUM CORECTAȚI
- Tăietura e prea devreme sau prea târziu: unealta Rolling Edit (tasta N), trageți tăietura.
- Vreți altă cameră într-o bucată: pe pista camerei dorite tăiați cu Razor (tasta C) la aceleași capete,
  apoi Alt + trageți bucata drept în sus, peste clipul din MONTAJ (cu Snap pornit, tasta S).
- Materialul continuă în ambele direcții: puteți trage de capetele oricărui clip din MONTAJ.
SUNET (numai de la telefoanele pe WebRTC): pista SUNET MONTAJ e pornită; pistele SUNET CAM sunt
oprite, ca să nu facă ecou. Sunetul din montaj NU se mută singur dacă mutați o tăietură.

DAVINCI RESOLVE: File > Import > Timeline > final.xml, apoi pe cronologie
Timelines > Import > Timeline Markers from EDL > markers_resolve.edl.
"""


if __name__ == "__main__":
    from pathlib import PureWindowsPath
    from xml.dom.minidom import parseString

    # căile clipurilor: pe Windows cu bare /, ca Premiere să le găsească și după ce copiezi folderul
    assert file_url(PureWindowsPath(r"C:\hs\rec\cam1.mp4")) == "file://localhost/C%3A/hs/rec/cam1.mp4"
    assert file_url(Path("/Users/x/a b/cam1.mp4")) == "file://localhost/Users/x/a%20b/cam1.mp4"

    fps = 10
    quiet, one, two = {1: 0.0, 2: 0.0}, {1: 0.9, 2: 0.0}, {1: 0.9, 2: 0.8}
    log = [(quiet, {}, None)] * 30 + [(one, {}, None)] * 30 + [(two, {}, None)] * 30 + [({**quiet, 3: 0.0}, {}, None)] * 30
    cuts = [(0, 2), (30, 1)]
    assert unused_moments(cuts, log, fps) == [(60, 90, 2, True)]
    assert alternative_clips(cuts, log, fps) == [(40, 110, 2)]
    kinds = {m["kind"] for m in markers(cuts, log, fps)}
    assert kinds == {"cut", "both", "join"}, kinds

    xml = parseString(premiere_xml("/tmp/a b & c", "test", cuts, log, fps, (1280, 720)))
    tracks = xml.getElementsByTagName("track")
    assert len(tracks) == 5                                        # 3 camere + montaj + alternative
    value = lambda node, tag: node.getElementsByTagName(tag)[0].firstChild.data
    for track in tracks:
        end = 0
        for item in track.getElementsByTagName("clipitem"):
            start, stop = int(value(item, "start")), int(value(item, "end"))
            assert end <= start < stop <= len(log)                 # fără suprapuneri
            end = stop
    files = xml.getElementsByTagName("file")
    assert len([f for f in files if f.hasChildNodes()]) == 3       # fiecare fișier descris o dată
    assert value(tracks[4].getElementsByTagName("clipitem")[0], "enabled") == "FALSE"
    assert timecode(3599 * fps + 5, fps) == "00:59:59:05"
    import tempfile
    folder = Path(tempfile.mkdtemp())
    (folder / "audio_final.wav").touch()
    (folder / "audio_cam1.wav").touch()
    sound = parseString(premiere_xml(folder, "t", cuts, log, fps, (1280, 720), mix="audio_final.wav"))
    audio = sound.getElementsByTagName("media")[0].getElementsByTagName("audio")[0]
    names = [t.getAttribute("MZ.TrackName") for t in audio.getElementsByTagName("track")]
    assert names == ["SUNET MONTAJ", "SUNET CAM 1"], names
    assert pieces(0, 100, [(20, 40)]) == [(0, 20, False), (20, 40, True), (40, 100, False)]
    cut = parseString(premiere_xml(folder, "t", cuts, log, fps, (1280, 720), mix="audio_final.wav", boring=[(5, 25)]))
    for track in cut.getElementsByTagName("track"):                # fiecare pistă are tăieturile zonei
        spans = [(int(value(i, "start")), int(value(i, "end"))) for i in track.getElementsByTagName("clipitem")]
        assert all(b <= 5 or a >= 25 or (a >= 5 and b <= 25) for a, b in spans), spans
    assert any(m["kind"] == "boring" for m in markers(cuts, log, fps, [(5, 25)]))
    assert "|C:ResolveColorBlue" in resolve_markers("t", markers(cuts, log, fps), fps)
    print("ok")

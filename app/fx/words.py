"""Potrivire de tipare pe cuvinte finale: înjurături, branduri, subtitrări, declanșatori. Fără ML."""
import re
import unicodedata

_TOK = re.compile(r"[\w*@#$]+")
_P = "[*@#$]"

# Potrivire pe token întreg: "class", "assess", "futbol" nu pot fi false pozitive.
_HARD = re.compile("|".join([
    r"(mother|bull)?f+u+c+k\w*", rf"f{_P}+c?k\w*", r"fck(ing)?", r"mf",
    r"(bull|dip|horse)?shit\w*", rf"sh{_P}+t\w*",
    r"bitch\w*", rf"b{_P}+tch\w*", r"asshole\w*", r"dumbass\w*", r"jackass\w*",
    r"cunt\w*", r"pussy|pussies", r"dickhead\w*", r"dick", r"cock", r"twat", r"wanker\w*",
    r"bastard\w*", r"slut\w*", r"whore\w*",
    r"pul[aei]|pulii|pulamea|pulica", r"pizd\w*", r"muie\w*", r"fut|futu|futui|futut\w*|fute|futem|futeti",
    r"cacat\w*", r"coaie\w*", r"curv[aei]\w*", r"sugi", r"labagiu\w*", r"pizdamati",
]) .join(["^(?:", ")$"]))
# Cuvinte blânde, oprite implicit.
_MILD = re.compile(r"^(?:damn\w*|hell|crap\w*|piss\w*|ass|dracu\w*|drac|naiba|naibii|belea|nenorocit\w*|jeg)$")


def _norm(tok):
    s = unicodedata.normalize("NFKD", tok.lower())
    return "".join(c for c in s if not unicodedata.combining(c))


def _bad(tok, mild=False):
    n = _norm(tok)
    return bool(_HARD.match(n) or (mild and _MILD.match(n)))


def profanity(text, mild=False):
    return any(_bad(t, mild) for t in _TOK.findall(text))


def mask(text, mild=False):
    """'fuck' -> 'f***': prima literă rămâne, punctuația nu e atinsă."""
    return _TOK.sub(lambda m: m.group()[0] + "*" * (len(m.group()) - 1) if _bad(m.group(), mild) and len(m.group()) > 1 and "*" not in m.group() else m.group(), text)


def _find(phrase):
    try:  # lazy: logos.py e scris de alt modul
        from fx import logos
        return logos.find(phrase)
    except ImportError:
        return None


def _clean(w):
    return " ".join(_TOK.findall(_norm(w["text"])))


def brands(words):
    """Caută n-grame de 3, 2, apoi 1 cuvinte; un cuvânt consumat nu mai intră în alt brand."""
    out, i = [], 0
    while i < len(words):
        for n in (3, 2, 1):
            seg = words[i:i + n]
            if len(seg) < n:
                continue
            b = _find(" ".join(_clean(w) for w in seg))
            if b:
                out.append({"brand": b, "t0": seg[0]["t0"], "t1": seg[-1]["t1"], "cam": seg[0].get("cam")})
                i += n
                break
        else:
            i += 1
    return out


def caption_lines(words, max_chars=42, max_gap=0.8):
    lines, cur = [], []

    def flush():
        if cur:
            t0, t1 = cur[0]["t0"], max(cur[-1]["t1"], cur[0]["t0"] + 1.2)  # minim lizibil
            lines.append({"t0": t0, "t1": t1, "text": mask(" ".join(w["text"] for w in cur))})
            cur.clear()

    for w in words:
        if cur and (w["t0"] - cur[-1]["t1"] > max_gap
                    or len(" ".join(x["text"] for x in cur + [w])) > max_chars):
            flush()
        cur.append(w)
        if re.search(r"[.!?,;:…]$", w["text"]):
            flush()
    flush()
    return lines


_TRIG = {
    "lost": re.compile(r"\b(what|huh|ce)\s*\?|\bhuh\b|nu inteleg|stai,? ce\b|i don'?t (get|understand)|habar n-?am"),
    "laugh": re.compile(r"\b(ha){2,}h?\b|\bhah+a[ha]*\b|\blol\b|\bhihi+\b|\blmao\b"),
    "money": re.compile(r"\b(bani|banii|money|dollars?|dolari|euro|lei|cash)\b|\$"),
}


def triggers(text):
    t = _norm(text)
    return [k for k, rx in _TRIG.items() if rx.search(t)]


def _test():
    for s in ["fuck", "Fucking hell", "f*ck", "f**k", "What the shit", "bitch", "asshole", "motherfucker",
              "pula mea", "Pizdă", "muie", "futu-ți", "căcat", "coaie", "bullshit"]:
        assert profanity(s), s
    for s in ["class", "assess", "Scunthorpe", "futbol", "fuel", "pulover", "shiitake", "Cockburn", "pizza",
              "classic", "assistant", "push", "mass", "f***"]:
        assert not profanity(s), s
    assert not profanity("dracu") and profanity("dracu", mild=True) and profanity("Damn it", mild=True)
    assert mask("Fuck, this shit!") == "F***, this s***!", mask("Fuck, this shit!")
    assert mask("class assess") == "class assess"
    assert mask("căcat") == "c****"

    global _find
    _find = {"red bull": "redbull", "coca cola": "cocacola", "nike": "nike", "red": "wrong"}.get
    ws = [{"t0": i, "t1": i + .5, "text": t, "cam": 1} for i, t in
          enumerate(["I", "drink", "Red", "Bull,", "not", "Coca", "Cola", "or", "Nike."])]
    assert [b["brand"] for b in brands(ws)] == ["redbull", "cocacola", "nike"]
    b = brands(ws)[0]
    assert (b["t0"], b["t1"], b["cam"]) == (2, 3.5, 1)

    def w(t0, t1, text):
        return {"t0": t0, "t1": t1, "text": text, "cam": 1}
    cl = caption_lines([w(0, .3, "Hello"), w(.4, .7, "there."), w(.8, 1, "This"), w(1, 1.2, "is"),
                        w(3, 3.3, "fucking"), w(3.3, 3.6, "great"),
                        w(3.6, 4, "x" * 30), w(4, 4.2, "y" * 20)])
    assert [c["text"] for c in cl][:2] == ["Hello there.", "This is"], cl
    assert cl[0]["t1"] == 1.2 and cl[1]["t0"] == .8 and cl[2]["text"].startswith("f******")
    assert len(cl) == 5 and cl[-1]["text"] == "y" * 20, cl

    assert triggers("What? I don't get it") == ["lost"]
    assert triggers("Nu înțeleg, haha") == ["lost", "laugh"]
    assert triggers("hahaha lol, bani și money") == ["laugh", "money"]
    assert triggers("I like dolphins") == [] and triggers("whatever") == []
    print("ok")


if __name__ == "__main__":
    _test()

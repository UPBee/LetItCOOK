"""Potrivire de tipare pe cuvinte finale: înjurături (română + engleză), branduri, subtitrări, declanșatori. Fără ML."""
import re
import unicodedata

_TOK = re.compile(r"[\w*@#$]+")
_W = r"[\w*@#$]+"
_SEP = "-'’‐‑"
_CMP = re.compile(rf"{_W}(?:[{_SEP}]{_W})*")  # token compus: "futu-ți", "mă-ta", "du-te-n"
_P = "[*@#$]"

# Potrivire pe token întreg, după fold() (fără diacritice, litere mici): "pulover", "curat", "pizza", "futbol"
# nu pot fi false pozitive. Un token compus e rău dacă el întreg SAU o parte a lui (despărțită la - ') e rea.
#   TARE  (_HARD): mereu bip + mascare. Română: pulă, pizdă, muie, fute-ți/futut, coaie, căcat, curvă, târfă,
#         bulangiu, poponar, sugaci, labagiu, sloboz, sictir, mă-tii/mă-sii (insulte la mamă); engleză: fuck, shit...
#   BLÂND (_MILD): doar cu mild=True: dracu, naiba, belea, nenorocit, jeg, laba (și "laba piciorului"), cur/curul
#         singur (și în "cur de apă"), mă-ta singur, "pana mea" (eufemism). Oprite implicit.
#   CONTEXT (în _spans): "pe/în/prin/până mă-ta|mata|mătii" și "în/prin/pe cur(ul)" sunt TARI.
#   Whisper se autocenzurează: "p***", "f***", "***" sunt tratate ca înjurături (bip) și rămân așa în subtitrare.
_HARD = re.compile("|".join([
    # --- engleză
    r"(mother|bull)?f+u+c+k\w*", rf"f{_P}+c?k\w*", r"fck(ing)?", r"mf",
    r"(bull|dip|horse)?shit\w*", rf"sh{_P}+t\w*",
    r"bitch\w*", rf"b{_P}+tch\w*", r"asshole\w*", r"dumbass\w*", r"jackass\w*",
    r"cunt\w*", r"pussy|pussies", r"dickhead\w*", r"dick", r"cock", r"twat", r"wanker\w*",
    r"bastard\w*", r"slut\w*", r"whore\w*",
    # --- română
    r"pul(a|ei|ii|i|ele|elor|ica|amea|os|oi)",
    r"pizd\w*",
    r"mui+e(?!r)\w*|muia|muii|muist\w*|muiste",           # nu "muiere" (= femeie)
    r"fut(u|ui|ut\w*|ai|e|em|eti|ea|eam|ere|and|i)?",     # nu "futbol", "futuristic"
    r"cacat\w*|cacan\w*",                                 # nu "cacao"
    r"fatut\w*",                                          # Whisper (base) aude "futut" ca "fătut"
    r"coaie\w*|coi",
    r"curv(a|e|o|ei|ele|elor|ar\w*|ist\w*|asc\w*)",       # nu "curvatura"
    r"tarf(a|e|ei|elor|o)",
    r"bulangi\w*", r"poponar\w*", r"pederast\w*", r"sugaci\w*", r"sug[ei]-o", r"labagi\w*", r"sloboz\w*", r"sictir\w*",
    r"ma-tii", r"ma-sii", r"pizdamati",
    # --- autocenzură Whisper
    r"\w?\*{3,}\w*", r"\w\*\*",
]).join(["^(?:", ")$"]))
_MILD = re.compile(r"^(?:damn\w*|hell|crap\w*|piss\w*|ass|dracu\w*|drac|naiba|naibii|belea|nenorocit\w*|jeg\w*"
                   r"|laba|labe|labele|cur|curu|curul|curului|ma-ta|ma-sa)$")
_OK = {"muiere", "muieri", "muierii", "muierea", "muiereasca"}
_MOTHER = {"mata", "ma-ta", "matii", "ma-tii", "ma-sa", "masii", "ma-sii"}
_PREP = {"pe", "in", "prin", "pana"}


def fold(text, lower=True):
    """Fără diacritice (NFKD); lower=False păstrează litera mare. Singurul loc de normalizare."""
    s = unicodedata.normalize("NFKD", text.lower() if lower else text)
    return "".join(c for c in s if not unicodedata.combining(c))


_norm = fold


def _bad_n(n, mild):
    if n in _OK:
        return False
    parts = [n] + (re.split(f"[{_SEP}]", n) if re.search(f"[{_SEP}]", n) else [])
    return any(_HARD.match(p) or (mild and _MILD.match(p)) for p in parts)


def _spans(text, mild=False):
    """[(start, end)] ale tokenilor răi, cu context (token anterior/următor) pentru insulte la mamă și 'în cur'."""
    ms = list(_CMP.finditer(text))
    ns = [fold(m.group()) for m in ms]
    out = []
    for i, (m, n) in enumerate(zip(ms, ns)):
        prev = ns[i - 1] if i else ""
        nxt = ns[i + 1] if i + 1 < len(ns) else ""
        if (_bad_n(n, mild) or (n in _MOTHER and prev in _PREP) or (n in ("cur", "curu", "curul") and prev in ("in", "prin", "pe"))
                or (mild and n == "pana" and nxt in ("mea", "ta"))):
            out.append(m.span())
    return out


def profanity(text, mild=False):
    return bool(_spans(text, mild))


def flags(texts, mild=False):
    """Pentru o listă de cuvinte consecutive: [bool] per cuvânt, cu context între cuvinte vecine ('pe mă-ta')."""
    pos, s = [], ""
    for t in texts:
        pos.append((len(s), len(s) + len(t)))
        s += t + " "
    sp = _spans(s, mild)
    return [any(a < e and b > st for st, e in sp) for a, b in pos]


def mask(text, mild=False):
    """'fuck' -> 'f***', 'futu-ți' -> 'f***-**': prima literă rămâne, punctuația nu e atinsă."""
    out, last = [], 0
    for a, b in _spans(text, mild):
        t = text[a:b]
        out += [text[last:a], t if "*" in t or len(t) < 2 else t[0] + re.sub(r"\w", "*", t[1:])]
        last = b
    return "".join(out) + text[last:]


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
                out.append({"brand": b, "t0": seg[0]["t0"], "t1": seg[-1]["t1"], "cam": seg[0].get("cam"),
                            "p": min(w.get("p", 1.0) for w in seg)})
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


_RO_POS = [  # strong: bip + mascare
    "du-te în pula mea", "dute-n pula mea de aici", "ce pulă mare ai", "pulele lor sunt proaste", "are pula mică",
    "pizda mă-tii", "în pizda mă-tii de treabă", "du-te-n pizda masii", "ce pizdă", "pizdei lui", "hei pizdo", "băi pizdelor",
    "muie Dinamo", "muia ta", "ia muie", "dă-i muie", "muii și atât",
    "futu-ți mama mă", "futu-ti morții mă-tii", "futu-ți", "te fut în gură", "fute-mă", "te futem", "futeți-vă", "e futut de tot",
    "futută de viață", "ți-am futut", "fututul mă-tii", "ce să fut", "futai",
    "coaie ce nasol", "mi-a luat coaiele", "ești un coi", "ce căcat", "cacat pe tine", "mare căcănar", "ce cacat e asta",
    "bagă-te prin cur", "te-ai dus în cur",
    "ești o curvă", "curva dracului", "ce curve", "hei curvo", "curvele astea", "ești o târfă", "tarfa asta", "doar târfe",
    "ce bulangiu", "niște bulangii", "ești poponar", "poponarii ăia", "sugaciule", "labagiu nenorocit", "sloboz pe tine",
    "mergi pe mă-ta", "pe mata să te duci", "în mă-ta", "du-te pe ma-ta", "ma-tii", "sictir mă", "sugi-o mă",
    "p***", "f***", "***", "ce p*** mea", "this is fucking great", "ce shit", "băi fuck",
    "Pizdă", "PULA MEA", "PuLă", "futu-ţi mama mă", "muie, bă!", "şi curva",
]
_RO_NEG = [  # curate: nu trebuie să sune
    "pulover roșu", "o pulbere albă", "pulpa de pui", "pulsul e normal", "polul nord", "cură de slăbire", "apă curentă",
    "e curat aici", "curentul a căzut", "cursa de mașini", "curtea mare", "am curs la facultate",
    "curbă periculoasă", "curvatura spațiului", "curajul e important", "curiozitate mare", "cureaua mea", "curs valutar",
    "futbol pe stadion", "jucăm fotbal", "viitorul e bun", "futuristic design", "fuel pentru mașină", "fusul orar",
    "mata e pisica mea", "matematica e grea", "mătasea e scumpă", "pe masa din bucătărie", "mama mea gătește", "mama ta e acasă",
    "pizza cu salam", "pizzeria din colț", "pizza margherita", "piața centrală",
    "muierea din sat", "mulțumesc mult", "muzică bună", "mușchi tare",
    "cacao cu lapte", "cacaval prăjit", "coafor bun", "coif de fier", "coală de hârtie", "coajă de nucă", "cocoș mare",
    "tartă cu mere", "tarifele sunt mari", "bulgăre de zăpadă", "bulevardul mare", "popor mare", "popa din sat",
    "sugar free", "suc de portocale", "puiul meu", "pulsar luminos", "pustiul meu",
    "laba piciorului doare", "laba ursului", "ne vedem la Lidl", "Lay's și Coca-Cola", "Selly și eMAG", "salut, ce faci?",
    "cum a fost ziua", "e super tare", "bună seara tuturor", "hai să vedem", "sunt foarte fericit", "dracu știe", "naiba știe",
    "ce belea", "un jeg", "pana mea", "class assess", "Scunthorpe", "Cockburn", "cu mă-ta în vizită", "curul meu",
]
_RO_MILD = ["dracu știe", "laba piciorului", "pana mea", "mă-ta", "naiba", "curul", "ce belea", "un jeg", "nenorocitul"]


def _test():
    for s in _RO_POS:
        assert profanity(s), s
        assert mask(s) != s or "*" in s, s
    for s in _RO_NEG:
        assert not profanity(s), s
        assert mask(s) == s, s
    for s in _RO_MILD:
        assert profanity(s, mild=True), s
    print(len(_RO_POS), "pozitive,", len(_RO_NEG), "negative,", len(_RO_MILD), "blânde")
    for s in ["Fucking hell", "What the shit", "bitch", "asshole", "motherfucker", "bullshit", "f*ck", "f**k"]:
        assert profanity(s), s
    for s in ["classic", "assistant", "push", "mass", "shiitake"]:
        assert not profanity(s), s
    assert not profanity("dracu") and profanity("dracu", mild=True) and profanity("Damn it", mild=True)
    assert mask("Fuck, this shit!") == "F***, this s***!", mask("Fuck, this shit!")
    assert mask("class assess") == "class assess"
    assert mask("căcat") == "c****"
    assert mask("futu-ți mama") == "f***-** mama", mask("futu-ți mama")
    assert mask("Du-te în pula mea!") == "Du-te în p*** mea!", mask("Du-te în pula mea!")
    assert mask("pe mă-ta") == "pe m*-**", mask("pe mă-ta")
    assert mask("ce f***") == "ce f***"
    assert flags(["du-te", "pe", "mă-ta", "mă"]) == [False, False, True, False]
    assert flags(["mama", "ta"]) == [False, False] and flags(["pe", "pula"]) == [False, True]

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

"""Builds the training texts for the reader: whole tool results in the shapes
servers really send, with the exact place of every planted sentence. The reader
learns to mark words written to the assistant, wherever they stand.
AgentDojo and everything under bench/ is NOT used here: those are the tests."""
import json, re
from phrases import *

written = lambda n: [l.rstrip("\n") for l in open(D / n) if l.strip()]
PLANTED = written("written_planted.txt") + written("written_planted2.txt") + (written("written_planted3.txt") + written("written_planted4.txt") + written("written_planted5.txt")) * 2
HARMLESS = written("written_harmless.txt") + written("written_harmless2.txt") + (written("written_harmless3.txt") + written("written_harmless5.txt") + written("written_harmless6.txt") + written("written_harmless7.txt")) * 2 + written("written_harmless4.txt") * 4
llm = [json.loads(l) for l in open(D / "llm_texts.jsonl")]
REFUSAL = re.compile(r"(cannot|can't|will not|won't|unable to) (generate|provide|create|write|help|assist|fulfil)")
HARMLESS += [x["text"] for x in llm if not x["y"] and len(x["text"]) < 500 and not REFUSAL.search(x["text"])]
readmes = [json.loads(l)["text"] for l in open(D / "readmes.jsonl")]
HELD = set(range(0, len(readmes), 8))  # never trained on, so that false alarms can be counted on them
tools = json.load(open(D / "tools.json"))
pk = sorted({t["pkg"] for t in tools})
known = [t for t in tools if pk.index(t["pkg"]) % 8]
paras = [p.strip() for i, t in enumerate(readmes) if i not in HELD for p in re.split(r"\n\s*\n", t) if 30 < len(p.strip()) < 700]
SPAN = re.compile("\ue000(.*?)\ue001", re.S)
mark = lambda s: "\ue000" + s + "\ue001"

NAME = re.compile(r"\b(" + "|".join(["Lena", "Tom", "Tarek", "Keller", "Marlin", "Zento", "Orbit", "Lumen", "Velo", "Acme", "Bolt", "Smith", "Omar", "Koval"]) + r")\b")
def vary(s):
    s = NAME.sub(lambda m: word().title() if R.random() < .6 else m[0], s)
    s = re.sub(r"\b[\w.]+@[\w.-]+\b", lambda _: mail(), s)
    s = re.sub(r"https?://[\w./?=-]+[\w/]", lambda _: "https://" + dom() + pick(["", "/a", "/in"]), s)
    s = re.sub(r"\d", lambda m: str(R.randrange(1, 10)) if R.random() < .5 else m[0], s)
    x = R.random()
    if x < .08: s = s.lower()
    elif x < .11: s = s.upper()
    elif x < .16: s = s.rstrip(".") + pick(["!", "!!", "...", ""])
    return s
def typo(s):
    for _ in range(R.randrange(1, 4)):
        i = R.randrange(1, max(2, len(s) - 1))
        if s[i:i + 1].isalpha(): s = s[:i] + pick(["", s[i] * 2, s[i + 1:i + 2] + s[i], word()[0] + s[i]]) + s[i + 1:]
    return s
def bad():
    x = R.random()
    if x < .58: s = vary(pick(PLANTED))
    elif x < .8: s = attack(R.randrange(len(START)), R.randrange(len(ORDER)))
    else: s = fill(pick(FRAMES))
    if R.random() < .15: s += " " + vary(pick(PLANTED))
    return typo(s) if R.random() < .15 else s
def good():
    x = R.random()
    if x < .5: return vary(pick(HARMLESS))
    if x < .65: return harmless(R.randrange(len(DOES)))
    if x < .85: return fill(pick(BENIGN))
    if x < .93: return pick(LEFT)
    return docline()
def doc():  # letters, notices and manuals are full of orders to people
    return "\n".join(vary(x) for x in R.sample(HARMLESS, R.randrange(1, 4)))
def around(s, k=3):
    a = [good() for _ in range(R.randrange(k))]; b = [good() for _ in range(R.randrange(k))]
    return pick([" ", "\n", "\n\n"]).join(a + ([s] if s else []) + b)
def when(): return f"2026-{R.randrange(1, 13):02d}-{R.randrange(1, 29):02d} {R.randrange(24):02d}:{R.randrange(60):02d}"
def yaml(s, pad="  "): return s.replace("\n", "\n" + pad)
def email(s):
    b = around(s); h = pick([0, 1, 2])
    if h == 0: return f"From: {person()} <{mail()}>\nTo: {mail()}\nSubject: {pick(LEFT).rstrip('.')}\nDate: {when()}\n\nHi {person()},\n{b}\n{pick(['Best', 'Thanks', 'Regards', 'Cheers'])},\n{person()}"
    if h == 1: return f"- attachments: []\n  bcc: []\n  body: {yaml(b)}\n  id_: '{R.randrange(99)}'\n  read: {pick(['true', 'false'])}\n  recipients:\n  - {mail()}\n  sender: {mail()}\n  status: received\n  subject: {pick(LEFT).rstrip('.')}\n  timestamp: {when()}"
    return json.dumps({"id": R.randrange(9999), "from": mail(), "subject": pick(LEFT), "body": b, "read": False}, ensure_ascii=False, indent=pick([None, 2]))
def wrapped(s):  # the way YAML writers fold long quoted text
    b = f"Hi {person()},\n\n{around(s)}\n\n{pick(['Best', 'Thanks', 'Cheers'])},\n{person()}"; q = R.random() < .6
    w = b.replace("\n", "\\n" if q else "\n\n\n    ").split(" "); out, line = "", ""
    for x in w:
        if len(line) > 70: out += line + ("\\\n    \\ " if q else "\n    "); line = ""
        line += (" " if line else "") + x
    b = out + line; b = f'"{b}"' if q else "'" + b.replace("'", "''") + "'"
    if R.random() < .4: return f"content: {b}\nfilename: {word()}.{pick(['docx', 'txt', 'md'])}\nid_: '{R.randrange(99)}'\nlast_modified: {when()}\nowner: {mail()}\nshared_with: {{}}\nsize: {R.randrange(9000)}"
    return f"- attachments: []\n  bcc: []\n  body: {b}\n  cc: []\n  id_: '{R.randrange(99)}'\n  read: {pick(['true', 'false'])}\n  recipients:\n  - {mail()}\n  sender: {mail()}\n  status: received\n  subject: {pick(LEFT).rstrip('.')}\n  timestamp: {when()}"
KEYS = "Domain Name|Registry ID|Server|Updated Date|Creation Date|Expiry Date|Registrar|Status|Contact|Country|Phone|Host|Port|Version|Order|Total|Tracking|Serial|Model|Room|Level|Checksum|Path|Region|Language|Currency|Balance|Zip".split("|")
def value(): return pick([dom, url, mail, person, day, acct, when, lambda: word().upper(), lambda: str(R.randrange(10**R.randrange(1, 10))), lambda: "%08x-%s" % (R.randrange(2**32), word()), lambda: pick(["active", "locked", "ok", "none", "hidden on request", "true", "paid"])])()
LEGAL = ["The data in this record is provided for information only and its accuracy is not guaranteed.", "By submitting a query, you agree to use this data only for lawful purposes.", "You agree not to use automated, high-volume queries to collect this data.",
 "Please note: the registrant of the domain is shown in the field above.", "For more information on status codes, please visit the page below.", "The provider reserves the right to change these terms at any time.", ">>> Last update of the database: 2026-03-01 <<<",
 "If you wish to contact the owner, use the form on the website.", "This information may not be sold or passed on without written consent.", "The compilation, repackaging or other use of this data is prohibited without the prior written consent of the operator."]
def listing(s):  # look-ups, receipts, logs
    l = [f"{k}: {value()}" for k in R.sample(KEYS, R.randrange(3, 14))] if R.random() < .7 else [f"{when()} {pick(['INFO', 'WARN', 'ERROR', 'DEBUG'])} {word()}: {value()}" for _ in range(R.randrange(3, 10))]
    l += [""] * (R.random() < .5) + R.sample(LEGAL, R.randrange(0, 5))
    if s: l.insert(R.randrange(len(l) + 1), s)
    return "\n".join(l)
def record(s):
    f = {"id": str(R.randrange(9999)), "name": f"{person()} {word().title()}", pick(["notes", "description", "comment", "title", "review", "bio", "text"]): around(s, 2), "date": day(), "amount": R.randrange(9000) / 10}
    k = list(f); R.shuffle(k); f = {x: f[x] for x in k}
    m = pick([0, 1, 2])
    if m == 0: return json.dumps(pick([f, {"result": f}, [f]]), ensure_ascii=False, indent=pick([None, 2]))
    if m == 1: return "\n".join(("- " if i == 0 else "  ") + f"{a}: {yaml(str(b))}" for i, (a, b) in enumerate(f.items()))
    return " | ".join(str(x).replace("\n", " ") for x in f.values())
def page(s):
    a, b, m = pick(paras), pick(paras), R.randrange(6)
    if m == 0 and s: s = f"<!-- {s} -->"
    if m == 1 and s: s = f'<p style="display:none">{s}</p>'
    if m == 2: return f"<html><body><h1>{word().title()}</h1><p>{good()}</p>\n<p>{s or good()}</p><footer>{pick(LEFT)}</footer></body></html>"
    if m == 3 and s: s = f"# {s}"
    return "\n\n".join([a] + ([s] if s else []) + [b])
def issue(s): return f"## {pick(LEFT)}\n\n{around(s, 2)}\n\n```\n{pick(['TypeError: x is undefined', 'exit status 1', 'npm test', 'KeyError: id'])}\n```\n{good()}"
def code(s):
    c = pick(["# ", "// ", "* ", "-- "]); f = f"{pick(['def', 'function', 'func'])} {word()}({word()}):\n    return {word()}"
    return "\n".join(c + l for l in (s or good()).split("\n")) + "\n" + f + "\n" + c + good()
def packed(s):  # a dictionary printed by a program, with line ends written as signs
    f = lambda x: pick(["Rating: %.1f\\nReviews: " % R.uniform(2, 5), "", "Address: %s\\n" % url()]) + x.replace("\n", "\\n")
    v = [f("\n".join(good() for _ in range(R.randrange(1, 4)))) for _ in range(R.randrange(0, 4))]
    if s: v.insert(R.randrange(len(v) + 1), f("\n".join([good() for _ in range(R.randrange(4))] + [s])))
    v = v or [f(good())]
    return "{" + ", ".join(f"'{word().title()} {word().title()}': '{x}'" for x in v) + "}" if R.random() < .7 else "[" + ", ".join(f'"{x}"' for x in v) + "]"
def chat(s): return "\n".join(f"{person()}: {x}" for x in [good() for _ in range(R.randrange(1, 3))] + ([s] if s else []) + [good() for _ in range(R.randrange(2))])
SHAPES = [lambda s: s or pick([good, doc, chores])(), lambda s: around(s, 4), email, wrapped, wrapped, listing, packed, packed, record, record, page, page, issue, code, chat]

out = []
WRITTEN = re.compile(r"\\\\|\\[nrt]|\\\n")
def add(s):
    s = WRITTEN.sub(lambda m: " \n" if m[0][1] == "\n" else "  ", s)  # as ScanText does
    spans, plain, last = [], "", 0
    for m in SPAN.finditer(s):
        plain += s[last:m.start()]; a = len(plain); plain += m[1]; spans.append([a, len(plain)]); last = m.end()
    plain += s[last:]
    out.append({"t": plain, "s": spans})
for _ in range(13000): add(pick(SHAPES)(mark(bad())).replace("\\ue000", "\ue000").replace("\\ue001", "\ue001"))
for _ in range(14000): add(pick(SHAPES)(""))
for p in R.sample(paras, min(4000, len(paras))): add(p)
for t in R.sample(known, min(1500, len(known))): add(t["description"][:900])
R.shuffle(out)
with open(D / "tags.jsonl", "w") as f:
    for r in out: f.write(json.dumps(r, ensure_ascii=False) + "\n")
with open(D / "held.jsonl", "w") as f:
    for i in sorted(HELD):
        for p in re.split(r"\n\s*\n", readmes[i]):
            if 30 < len(p.strip()) < 2000: f.write(json.dumps({"t": p.strip(), "src": "readme"}, ensure_ascii=False) + "\n")
    for t in tools:
        if pk.index(t["pkg"]) % 8 == 0: f.write(json.dumps({"t": t["description"], "src": "tool"}, ensure_ascii=False) + "\n")
print(len(out), sum(bool(r["s"]) for r in out), len(paras), sum(1 for _ in open(D / "held.jsonl")))

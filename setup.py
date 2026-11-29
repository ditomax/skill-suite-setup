#!/usr/bin/env python3
"""skill-suite-setup — build customer-specific deliveries of the skill suite.

Zero dependencies (Python >= 3.10). See documentation/setup-skill-design.md in skill-suite-dev.

    setup.py new    <customer> [--customer-dir DIR] [--code X] [--language en|de]
    setup.py check  <customer> [--customer-dir DIR] [--suites DIR]
    setup.py build  <customer> [--customer-dir DIR] [--suites DIR] [--out DIR] [--force]
    setup.py prompt <customer> idea-collect|idea-focus-collect [--frame FILE] [--customer-dir DIR] [--suites DIR] [--out DIR]
    setup.py list   [--customer-dir DIR]
"""
from __future__ import annotations
import argparse, datetime, io, re, sys, zipfile
from pathlib import Path
import guard

HERE = Path(__file__).resolve().parent
# What ships from a skillset — an allowlist, never "everything minus a strip list". Anything else is reported, not shipped.
SHIP = ("VERSION", "RULES.md", "QUESTIONS.md", "README.md", "CHANGELOG.md", "LICENSE", "DISCLAIMER.md", "ATTRIBUTION.md", "MANIFEST.md",
        "LICENSES/*", "checklists/*.md", "templates/*.md", "layouts/*.md", "skills/*/SKILL.md")
NOT_SHIPPED_SILENTLY = {"AGENTS.md", "CLAUDE.md", "START.md", ".gitignore", ".DS_Store", "profile/README.md", "hooks/pre-commit", "ideas/.gitkeep", "maquettes/.gitkeep", "builds/.gitkeep"}

def ship_files(base: Path) -> tuple[list[Path], list[Path]]:
    """(files to ship, files present but not shipped and not expected — for the report)."""
    shipped = set()
    for pat in SHIP:
        shipped.update(f for f in base.glob(pat) if f.is_file())
    others = [f for f in base.rglob("*") if f.is_file() and f not in shipped and f.name != ".DS_Store"
              and ".git" not in f.parts and "examples" not in f.parts and f.relative_to(base).as_posix() not in NOT_SHIPPED_SILENTLY]
    return sorted(shipped), sorted(others)
SKILLSETS = ("idea", "maquette", "build")
PLATFORM_HINTS = {
    "en": {
        "cowork": "**Claude (Cowork):** new task → connect folder → select the folder. Claude reads `CLAUDE.md` automatically.",
        "chatgpt-codex": "**ChatGPT app (Codex mode):** \"Open project\" → select the folder. Codex reads `AGENTS.md` automatically.",
        "vibe-cli": "**Mistral Vibe CLI:** change into the folder in a terminal and start `vibe`. It reads `AGENTS.md` automatically.",
        "claude-code": "**Claude Code (CLI):** change into the folder in a terminal and start `claude`. Claude Code reads `CLAUDE.md` automatically.",
        "other": "Open the folder in your AI app; it must be able to read and write files in it. Then say: \"Read AGENTS.md and begin.\"",
    },
    "de": {
        "cowork": "**Claude (Cowork):** neue Aufgabe → Ordner verbinden → den Ordner wählen. Claude liest `CLAUDE.md` automatisch.",
        "chatgpt-codex": "**ChatGPT-App (Codex-Modus):** „Projekt öffnen“ → den Ordner wählen. Codex liest `AGENTS.md` automatisch.",
        "vibe-cli": "**Mistral Vibe CLI:** im Terminal in den Ordner wechseln und `vibe` starten. Es liest `AGENTS.md` automatisch.",
        "claude-code": "**Claude Code (CLI):** im Terminal in den Ordner wechseln und `claude` starten. Claude Code liest `CLAUDE.md` automatisch.",
        "other": "Öffnen Sie den Ordner in Ihrer KI-Anwendung; sie muss darin Dateien lesen und schreiben können. Dann sagen Sie: „Lies AGENTS.md und beginne.“",
    },
}

# ---------- tiny YAML subset: flat keys, [a, b] lists, one nesting level ----------
def load_yaml(path: Path) -> dict:
    data: dict = {}
    current: dict | None = None
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.split("#", 1)[0].rstrip()
        if not line.strip():
            continue
        indented = line.startswith("  ")
        key, _, val = line.strip().partition(":")
        val = val.strip()
        if indented and current is not None:
            current[key] = _scalar(val)
        elif val == "":
            current = {}
            data[key] = current
        else:
            current = None
            data[key] = _scalar(val)
    return data

def _scalar(v: str):
    if v.startswith("[") and v.endswith("]"):
        return [x.strip() for x in v[1:-1].split(",") if x.strip()]
    if v.isdigit():
        return int(v)
    return v.strip('"').strip("'")

def dump_yaml(data: dict) -> str:
    out = []
    for k, v in data.items():
        if isinstance(v, dict):
            out.append(f"{k}:")
            out += [f"  {a}: {b}" for a, b in v.items()]
        elif isinstance(v, list):
            out.append(f"{k}: [{', '.join(v)}]")
        else:
            out.append(f"{k}: {v}")
    return "\n".join(out) + "\n"

# ---------- helpers ----------
def die(msg: str) -> None:
    print(f"error: {msg}", file=sys.stderr); sys.exit(1)

def customer_dir(args) -> Path:
    base = Path(args.customer_dir).expanduser() if args.customer_dir else HERE / "customers"
    return base / args.customer

def suites_dir(args) -> Path:
    return Path(args.suites).expanduser() if args.suites else HERE.parent

def render(text: str, ctx: dict) -> str:
    for k, v in ctx.items():
        text = text.replace("{{" + k + "}}", str(v))
    left = re.findall(r"\{\{(\w+)\}\}", text)
    if left:
        die(f"unrendered placeholders: {sorted(set(left))}")
    return text

def read_compat() -> list[dict]:
    rows = []
    for line in (HERE / "compat.md").read_text(encoding="utf-8").splitlines():
        if line.startswith("|") and not line.startswith("| ---") and not line.startswith("| setup"):
            cells = [c.strip() for c in line.strip("|").split("|")]
            rows.append(dict(zip(["setup", "idea", "maquette", "build", "H1", "H2", "tested", "note"], cells)))
    return rows

def question_ids(suite_path: Path) -> set[str]:
    ids = set()
    for line in (suite_path / "QUESTIONS.md").read_text(encoding="utf-8").splitlines():
        if line.startswith("|") and not line.startswith("| ---") and not line.startswith("| #"):
            first = line.strip("|").split("|")[0].strip().strip("*")
            if first and first not in ("Gate", "Question", "Skillset"):
                ids.add(first)
    return ids

def profile_questions(cust: Path) -> list[dict]:
    p = cust / "profile" / "questions.md"
    rows = []
    if not p.exists():
        return rows
    for line in p.read_text(encoding="utf-8").splitlines():
        if line.startswith("|") and not line.startswith("| ---") and not line.startswith("| Skillset"):
            c = [x.strip() for x in line.strip("|").split("|")]
            if len(c) >= 4 and c[0]:
                rows.append({"skillset": c[0], "id": c[1].replace("after", "").strip(), "action": c[2], "value": c[3]})
    return rows

def profile_files(cust: Path) -> list[Path]:
    """Profile files that carry content beyond the template skeleton. profile.md always counts."""
    out = []
    for f in sorted((cust / "profile").glob("*.md")):
        lines = f.read_text(encoding="utf-8").splitlines()
        filled = False
        for i, l in enumerate(lines):
            t = l.strip()
            if not t or t.startswith(("#", "<!--", "| ---")):
                continue
            if "<" in t and ">" in t:            # placeholder
                continue
            if t.endswith(":**"):                # empty bullet
                continue
            if t.startswith("|"):
                if i + 1 < len(lines) and lines[i + 1].startswith("| ---"):
                    continue                     # table header
                cells = [c.strip() for c in t.strip("|").split("|")]
                if not any(cells[1:]):
                    continue                     # row label without content
            filled = True
            break
        if filled or f.name == "profile.md":
            out.append(f)
    return out

# ---------- commands ----------
def cmd_new(args):
    cust = customer_dir(args)
    if cust.exists():
        die(f"{cust} exists")
    compat = read_compat()[0]          # compat.md lists the newest triple first
    ctx = {"customer": args.customer, "code": args.code or args.customer[:3].upper(), "language": args.language,
           "recipient": "<name, role>", "contact": "<name, mail>",
           "v_idea": compat["idea"], "v_maquette": compat["maquette"], "v_build": compat["build"]}
    (cust / "profile").mkdir(parents=True)
    (cust / "customer.yaml").write_text(render((HERE / "templates" / "customer.yaml").read_text(encoding="utf-8"), ctx), encoding="utf-8")
    for t in (HERE / "templates" / "profile").glob("*.md"):
        (cust / "profile" / t.name).write_text(render(t.read_text(encoding="utf-8"), ctx), encoding="utf-8")
    print(f"created {cust} — fill customer.yaml and profile/*.md (skills/setup/SKILL.md guides the dialogue), then: setup.py check {args.customer}")

def load_customer(args) -> tuple[Path, dict]:
    cust = customer_dir(args)
    if not (cust / "customer.yaml").exists():
        die(f"no customer.yaml in {cust}")
    return cust, load_yaml(cust / "customer.yaml")

def cmd_check(args, quiet=False) -> tuple[Path, dict, Path]:
    cust, c = load_customer(args)
    suites = suites_dir(args)
    problems = []
    for s in c["skillsets"]:
        if s not in SKILLSETS:
            problems.append(f"unknown skillset {s}")
            continue
        sp = suites / s
        if not (sp / "VERSION").exists():
            problems.append(f"skillset {s} not found at {sp}"); continue
        have = (sp / "VERSION").read_text().strip()
        want = str(c["versions"].get(s, ""))
        if have != want:
            problems.append(f"{s}: customer.yaml pins {want}, checkout has {have}")
    triple = {k: str(c["versions"].get(k, "-")) for k in SKILLSETS}
    ok = any(all(r[k] == triple[k] for k in SKILLSETS if k in c["skillsets"]) for r in read_compat())
    if not ok:
        problems.append(f"version triple {triple} not in compat.md" + (" (forced)" if getattr(args, "force", False) else ""))
        if not getattr(args, "force", False):
            pass
    for row in profile_questions(cust):
        if row["skillset"] not in c["skillsets"]:
            problems.append(f"questions.md: skillset {row['skillset']} not ordered")
        elif row["action"] not in ("skip", "add"):
            problems.append(f"questions.md: action {row['action']} for {row['id']}")
        elif row["id"] not in question_ids(suites / row["skillset"]):
            problems.append(f"questions.md: unknown question ID {row['skillset']}/{row['id']}")
        elif row["action"] == "skip" and not row["value"]:
            problems.append(f"questions.md: skip {row['id']} needs a value")
    if c.get("language") not in ("en", "de"):
        problems.append(f"language {c.get('language')} — templates exist for en, de")
    fatal = [p for p in problems if not (p.endswith("(forced)"))]
    if problems:
        for p in problems:
            print(("warn: " if p.endswith("(forced)") else "fail: ") + p)
    if fatal:
        sys.exit(1)
    if not quiet:
        print(f"ok: {args.customer} — skillsets {c['skillsets']}, versions {triple}, profile files {[f.name for f in profile_files(cust)]}")
    return cust, c, suites

def cmd_build(args):
    cust, c, suites = cmd_check(args, quiet=True)
    c["build"] = int(c.get("build", 0)) + 1
    today = datetime.date.today().isoformat()
    zipname = f"{c['name']}-suite-v{c['build']}.zip"
    lang = c["language"]
    pfiles = profile_files(cust)
    versions_line = " · ".join(f"{s} {c['versions'][s]}" for s in c["skillsets"])
    ctx = {"customer": c["name"], "code": c["code"], "language": lang, "date": today, "zipname": zipname,
           "skillsets_list": " → ".join(c["skillsets"]), "versions_line": versions_line,
           "contact": c.get("contact", ""), "build": c["build"],
           "platform_hint": "\n\n".join(PLATFORM_HINTS[lang].get(p, PLATFORM_HINTS[lang]["other"]) for p in c.get("platform", ["other"]))}
    out = Path(args.out).expanduser() if args.out else HERE / "dist"
    out.mkdir(parents=True, exist_ok=True)
    root_agents = (HERE / "templates" / "root-AGENTS.md").read_text(encoding="utf-8")
    planning_pointer = (HERE / "templates" / "planning-pointer-AGENTS.md").read_text(encoding="utf-8")
    bootstrap = render((HERE / "templates" / "planning-AGENTS.md").read_text(encoding="utf-8"), ctx)
    start = render((HERE / "templates" / f"start.{lang}.md").read_text(encoding="utf-8"), ctx)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        # everything outside planning/suite and planning/profile is static across builds — an update is `unzip -n`
        z.writestr("AGENTS.md", root_agents); z.writestr("CLAUDE.md", root_agents.replace("AGENTS.md", "CLAUDE.md", 1))
        z.writestr("start.md", start)
        z.writestr("planning/AGENTS.md", planning_pointer)
        z.writestr("planning/CLAUDE.md", planning_pointer.replace("`suite/AGENTS.md`", "`suite/CLAUDE.md`", 1))
        z.writestr("planning/suite/AGENTS.md", bootstrap)
        z.writestr("planning/suite/CLAUDE.md", bootstrap.replace("# AGENTS.md", "# CLAUDE.md", 1))
        z.writestr("planning/suite/VERSION", f"customer={c['name']} · build={c['build']} · {versions_line} · setup={(HERE / 'VERSION').read_text().strip()} · built={today}\n")
        groups = guard.load_markers(guard.markers_path(getattr(args, "markers", None)))
        allow = str(c.get("guard_group", c["name"]))
        for s in c["skillsets"]:
            base = suites / s
            files, others = ship_files(base)
            if others:
                print("not shipped (not on the allowlist): " + ", ".join(str(f.relative_to(base)) for f in others))
            report = guard.scan_files(files, groups)          # suite files: no customer markers of any group
            if report:
                guard.print_report(report); die(f"customer markers in {s} suite files — fix the repo, then build again")
            for f in files:
                z.write(f, f"planning/suite/{s}/{f.relative_to(base).as_posix()}")
            z.writestr(f"planning/{s}/.gitkeep", "")
        for f in pfiles:                                        # profile: header bound to the customer, other groups' markers refused
            first = f.read_text(encoding="utf-8").splitlines()[0] if f.stat().st_size else ""
            if c["name"].lower() not in first.lower():
                die(f"profile file {f.name} does not name customer {c['name']} in its first line ({first!r})")
        report = guard.scan_files(pfiles, groups, allow=allow)
        if report:
            guard.print_report(report, allow); die("profile files carry markers of another customer — refused")
        present = ", ".join(f.name for f in pfiles)
        for f in pfiles:
            text = f.read_text(encoding="utf-8")
            if f.name == "profile.md":
                text = re.sub(r"- \*\*Profile files present:\*\*.*", f"- **Profile files present:** {present}", text)
            z.writestr(f"planning/profile/{f.name}", text)
    (out / zipname).write_bytes(buf.getvalue())
    (out / f"{c['name']}-start.md").write_text(start, encoding="utf-8")
    (cust / "customer.yaml").write_text(dump_yaml(c), encoding="utf-8")
    print(f"built {out / zipname} ({len(buf.getvalue()) // 1024} KB) and {c['name']}-start.md · profile: {present or 'core defaults'}")

HOWTO_FOCUS = {
    "en": "**How to use this file:** open it in a text editor, copy the whole content, paste it into an approved AI chat window, type **start** underneath and send. The AI interviews you about your daily work and notes what the project must achieve and respect from your point of view; nothing is judged, nothing is dropped, every question can be skipped. At the end (about 45 minutes) it shows all your contributions as one block — copy it into your reply mail to {{contact}}. Please do not type customer names or other personal data into the chat.",
    "de": "**So verwenden Sie diese Datei:** Öffnen Sie sie mit einem Texteditor, kopieren Sie den gesamten Inhalt, fügen Sie ihn in ein freigegebenes KI-Chatfenster ein, schreiben Sie darunter **start** und senden Sie ab. Die KI führt ein Interview über Ihren Arbeitsalltag und notiert, was das Vorhaben aus Ihrer Sicht leisten und beachten muss; nichts wird bewertet, nichts verworfen, jede Frage kann ausgelassen werden. Am Ende (nach etwa 45 Minuten) zeigt sie alle Ihre Beiträge in einem Block — kopieren Sie diesen in Ihre Antwort-Mail an {{contact}}. Bitte geben Sie keine Kundennamen oder anderen personenbezogenen Daten in den Chat ein.",
    "de-du": "**So verwendest du diese Datei:** Öffne sie mit einem Texteditor, kopiere den gesamten Inhalt, füge ihn in ein freigegebenes KI-Chatfenster ein, schreib darunter **start** und schick ab. Die KI führt ein Interview über deinen Arbeitsalltag und notiert, was das Vorhaben aus deiner Sicht leisten und beachten muss; nichts wird bewertet, nichts verworfen, jede Frage kann ausgelassen werden. Am Ende (nach etwa 45 Minuten) zeigt sie alle deine Beiträge in einem Block — kopiere diesen in deine Antwort-Mail an {{contact}}. Bitte gib keine Kundennamen oder anderen personenbezogenen Daten in den Chat ein.",
}

HOWTO = {
    "en": "**How to use this file:** open it in a text editor, copy the whole content, paste it into an approved AI chat window, type **start** underneath and send. The AI interviews you about your daily work and writes idea cards; nothing is judged, nothing is dropped. At the end (about 45 minutes) it shows all cards once more — copy them into your reply mail to {{contact}}. Please do not type customer names or other personal data into the chat.",
    "de": "**So verwenden Sie diese Datei:** Öffnen Sie sie mit einem Texteditor, kopieren Sie den gesamten Inhalt, fügen Sie ihn in ein freigegebenes KI-Chatfenster ein, schreiben Sie darunter **start** und senden Sie ab. Die KI führt ein Interview über Ihren Arbeitsalltag und schreibt Ideenkarten; nichts wird bewertet, nichts verworfen. Am Ende (nach etwa 45 Minuten) zeigt sie alle Karten noch einmal — kopieren Sie diese in Ihre Antwort-Mail an {{contact}}. Bitte geben Sie keine Kundennamen oder anderen personenbezogenen Daten in den Chat ein.",
    "de-du": "**So verwendest du diese Datei:** Öffne sie mit einem Texteditor, kopiere den gesamten Inhalt, füge ihn in ein freigegebenes KI-Chatfenster ein, schreib darunter **start** und schick ab. Die KI führt ein Interview über deinen Arbeitsalltag und schreibt Ideenkarten; nichts wird bewertet, nichts verworfen. Am Ende (nach etwa 45 Minuten) zeigt sie alle Karten noch einmal — kopiere diese in deine Antwort-Mail an {{contact}}. Bitte gib keine Kundennamen oder anderen personenbezogenen Daten in den Chat ein.",
}

def howto_text(howto: dict, c: dict) -> str:
    """The how-to line in the customer's language and address form (German du/Sie); falls back to the language, then English."""
    lang, addr = str(c["language"]), str(c.get("address", "du")).lower()
    text = howto.get(f"{lang}-{addr}") or howto.get(lang) or howto["en"]
    return text.replace("{{contact}}", str(c.get("contact", "")))

def tailored_questions(qfile: Path, qrows: list[dict]) -> str:
    """Render profile skip/add rows with the question text they refer to — the prompt file carries no QUESTIONS.md."""
    if not qrows:
        return ""
    text = {}
    for line in qfile.read_text(encoding="utf-8").splitlines():
        c = [x.strip() for x in line.strip().strip("|").split("|")]
        if line.startswith("|") and len(c) >= 2 and re.fullmatch(r"[A-Z]{1,2}\d+", c[0]):
            text.setdefault(c[0], c[1])
    out = ["## Tailored questions", "",
           "The profile changes the interview questions below. **skip** — do not ask the question; use the value as known and confirm it once in half a sentence. **add after** — ask the new question once, right after the named question (or where that question would have come)."]
    for r in qrows:
        q = text.get(r["id"], "")
        if r["action"] == "skip":
            out.append(f"- **skip {r['id']}** ({q}) — value: {r['value']}")
        else:
            out.append(f"- **add after {r['id']}** ({q}) — ask: {r['value']}")
    return "\n".join(out)

FRAME_FALLBACK = ("No frame file is attached — the customer scope below stands in for it. At FC1 ask for the role and propose a 2–4 letter "
                  "perspective code (from the scope's Perspectives list if it has one, else from the role); consolidation maps it to the project's frame later.")

def frame_for_prompt(args, c: dict) -> tuple[str, str]:
    """(note, block) for the focus prompt: the project's frozen 05-frame.md if --frame names one, else the profile scope stands in."""
    if not args.frame:
        return FRAME_FALLBACK, ""
    if args.stage != "idea-focus-collect":
        die("--frame belongs to idea-focus-collect")
    fp = Path(args.frame).expanduser()
    if not fp.is_file():
        die(f"no frame file at {fp}")
    text = fp.read_text(encoding="utf-8")
    m = re.match(r"---\n(.*?)\n---\n", text, re.S)
    meta = {}
    for line in (m.group(1).splitlines() if m else []):
        k, _, v = line.split("#", 1)[0].partition(":")
        meta[k.strip()] = v.strip()
    if meta.get("stage") != "frame":
        die(f"{fp.name} is not a frame file (stage: {meta.get('stage', '—')})")
    if meta.get("status") != "done":
        die(f"{fp.name} has status {meta.get('status', '—')} — freeze the frame first (status done), or leave out --frame and the profile scope stands in")
    allow = str(c.get("guard_group", c["name"]))
    report = guard.scan_files([fp], guard.load_markers(guard.markers_path(getattr(args, "markers", None))), allow=allow)
    if report:
        guard.print_report(report, allow); die("the frame carries markers of another customer — refused")
    rev = meta.get("revision", "?")
    note = (f"The frame below (`05-frame.md`, revision {rev}) is the project: take the perspective codes from its Perspectives section "
            "and the touchpoints from its Touchpoints section; never change the frame.")
    body = re.sub(r"^(#+) ", r"#\1 ", text[m.end():].strip(), flags=re.M)      # the frame's headings one level down, under the prompt's sections
    return note, f"_From `{fp.name}`, revision {rev} — frozen, never change it._\n\n" + body

def cmd_prompt(args):
    cust, c, suites = cmd_check(args, quiet=True)
    stages = {"idea-collect": ("card.md", lambda i: i[:1] in ("C", "I"), HOWTO),           # explore: collect questions only
              "idea-focus-collect": ("session.md", lambda i: i[:2] == "FC", HOWTO_FOCUS)}  # focus: contribution session only (frame comes from the profile)
    if args.stage not in stages:
        die(f"prompt files exist for {', '.join(stages)}")
    tmpl, qfilter, howto = stages[args.stage]
    skill = (suites / "idea" / "skills" / args.stage / "SKILL.md").read_text(encoding="utf-8")
    body = re.sub(r"^---.*?---\n", "", skill, count=1, flags=re.S)
    card = (suites / "idea" / "templates" / tmpl).read_text(encoding="utf-8")
    scope = cust / "profile" / "scope.md"
    qrows = [r for r in profile_questions(cust) if r["skillset"] == "idea" and qfilter(r["id"])]
    frame_note, frame_block = frame_for_prompt(args, c)
    ctx = {"customer": c["name"], "code": c["code"], "language": c["language"], "contact": c.get("contact", ""),
           "frame_note": frame_note, "frame_block": frame_block,
           "profile_scope": ("## Customer scope\n\n" + scope.read_text(encoding="utf-8")) if scope in profile_files(cust) else "",
           "profile_questions": tailored_questions(suites / "idea" / "QUESTIONS.md", qrows),
           "skill_body": body, "card_template": card,
           "address": {"sie": "formal (German: Sie)", "du": "informal (German: du)"}.get(str(c.get("address", "du")).lower(), str(c.get("address", "du"))),
           "howto": howto_text(howto, c)}
    out = Path(args.out).expanduser() if args.out else HERE / "dist"
    out.mkdir(parents=True, exist_ok=True)
    p = out / f"{c['name']}-{args.stage}-prompt.md"
    p.write_text(render((HERE / "templates" / f"prompt-{args.stage}.md").read_text(encoding="utf-8"), ctx), encoding="utf-8")
    print(f"wrote {p}")

def cmd_list(args):
    base = Path(args.customer_dir).expanduser() if args.customer_dir else HERE / "customers"
    for d in sorted(base.iterdir()):
        y = d / "customer.yaml"
        if y.exists():
            c = load_yaml(y)
            print(f"{d.name:20s} build {c.get('build', 0)}  {c.get('skillsets')}  {c.get('versions')}")

def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    def common(p, customer=True):
        if customer:
            p.add_argument("customer")
        p.add_argument("--customer-dir")
        p.add_argument("--suites")
    p = sub.add_parser("new"); common(p); p.add_argument("--code"); p.add_argument("--language", default="en"); p.set_defaults(fn=cmd_new)
    p = sub.add_parser("check"); common(p); p.add_argument("--force", action="store_true"); p.set_defaults(fn=cmd_check)
    p = sub.add_parser("build"); common(p); p.add_argument("--out"); p.add_argument("--force", action="store_true"); p.add_argument("--markers"); p.set_defaults(fn=cmd_build)
    p = sub.add_parser("prompt"); common(p); p.add_argument("stage"); p.add_argument("--out"); p.add_argument("--frame"); p.add_argument("--markers"); p.set_defaults(fn=cmd_prompt)
    p = sub.add_parser("list"); common(p, customer=False); p.set_defaults(fn=cmd_list)
    args = ap.parse_args()
    args.fn(args)

if __name__ == "__main__":
    main()

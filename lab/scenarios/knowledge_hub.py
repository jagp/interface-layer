"""Behaviour checks for knowledge-hub: what its scripts, skills and documents promise.

The scripts are run the way the skills run them (python -I) on small made-up hubs,
browser profiles, chat logs and transcripts, and the output is compared with what the
documentation says. The skills are checked as shipped files: whatever a text tells
Claude to run, read or set must exist. Heavy packages, the network and the gh program
are replaced by small stand-ins written here.
"""
import ast
import contextlib
import csv
import datetime as dt
import hashlib
import io
import json
import os
import re
import sqlite3
import sys

import fake_model

AT = "@"                                     # samples are joined from pieces so this file never looks like a leak itself
SKILLS = ("add-new-resource", "backfill-source", "build-contact-log", "query-the-hub", "setup-hub",
          "sync-ecosystem-data", "tend-the-hub", "transcribe-recording", "weave-into-hub")
SCRIPTS = {"hub": "scripts/hub.py", "privacy_scan": "scripts/dev/privacy_scan.py",
           "digest_history": "skills/backfill-source/scripts/digest_history.py",
           "merge_bookmarks": "skills/backfill-source/scripts/merge_bookmarks.py",
           "transcribe": "skills/transcribe-recording/scripts/transcribe.py",
           "diarize": "skills/transcribe-recording/scripts/diarize.py",
           "turns": "skills/transcribe-recording/scripts/turns.py",
           "merge_contact_log": "skills/build-contact-log/scripts/merge_contact_log.py",
           "collect_stars": "skills/sync-ecosystem-data/scripts/collect_stars.py",
           "collect_browser": "skills/sync-ecosystem-data/scripts/collect_browser.py",
           "collect_transcripts": "skills/sync-ecosystem-data/scripts/collect_transcripts.py"}
COLLECTORS = ("collect_browser", "collect_stars", "collect_transcripts", "digest_history", "merge_bookmarks")


# ---------- helpers ----------

def script(ctx, name, *args, cwd=None, env=None, stdin=None, python=()):
    """Run one plugin script with python -I, as every skill does."""
    ctx.home.mkdir(parents=True, exist_ok=True)
    zone = {"TZ": os.environ["TZ"]} if "TZ" in os.environ else {}          # the lab drops it, but local times below are compared with ours
    return ctx.run([sys.executable, "-I", *python, ctx.root / SCRIPTS[name], *args], cwd or ctx.home, env={**zone, **(env or {})}, stdin=stdin)


def data(done):
    """The JSON a script printed; a clear message when it printed something else."""
    try:
        return json.loads(done["out"])
    except ValueError:
        raise AssertionError(f"exit {done['exit']}, not JSON: {done['out'][-300:]} {done['err'][-600:]}") from None


def compare(*rows):
    """First few differences among (what, got, wanted) rows, or None."""
    wrong = [f"{what}: got {str(got)[:500]!r}, expected {str(want)[:500]!r}" for what, got, want in rows if got != want]
    return "; ".join(wrong[:3]) or None


def write(folder, name, text="", newline="\n"):
    path = folder.joinpath(*name.split("/"))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text if isinstance(text, bytes) else text.replace("\n", newline).encode("utf-8"))
    return path


def read(path):
    return path.read_text("utf-8")


def snapshot(folder):
    """Every file with its content and time stamp, to prove that nothing was touched."""
    return {str(p.relative_to(folder)): (p.read_bytes(), p.stat().st_mtime_ns) for p in folder.rglob("*") if p.is_file()}


def slashes(path):
    return str(path).replace("\\", "/")


def old_console(ctx):
    """An environment and python options where text is not UTF-8 unless a script asks for it (Windows is like this by itself)."""
    return {"env": {"LC_ALL": "C", "LANG": "C"}, "python": ("-X", "utf8=0")} if ctx.system != "windows" else {}


def private_temp(ctx):
    """A temp folder of our own, so that copies left behind are easy to see."""
    folder = ctx.folder("temp")
    return folder, {"TMPDIR": str(folder), "TEMP": str(folder), "TMP": str(folder)}


def texts(ctx, pattern="**/*.md"):
    """The plugin's own documents: {relative path: text}. The changelog is history, so it is left out."""
    found = {slashes(p.relative_to(ctx.root)): read(p) for p in sorted(ctx.root.glob(pattern))}
    return {k: v for k, v in found.items() if k != "CHANGELOG.md" and not k.startswith((".git/", "node_modules/"))}


def skill_texts(ctx):
    return {name: read(ctx.root / "skills" / name / "SKILL.md") for name in SKILLS}


def code_spans(text):
    """Inline code and fenced blocks, with line continuations and table pipes undone."""
    fenced = re.findall(r"^\s*```\w*\n(.*?)^\s*```", text, re.M | re.S)
    rest = re.sub(r"^\s*```\w*\n.*?^\s*```", "", text, flags=re.M | re.S)
    spans = [line for block in fenced for line in re.sub(r"\\\n\s*", " ", block).splitlines()]
    spans += [re.sub(r"\s+", " ", s) for s in re.findall(r"`([^`]+)`", rest)]
    return [s.replace("\\|", "|") for s in spans]


def front(text):
    """Frontmatter as {key: raw value}, plus the body. Values must be safe one-line YAML."""
    match = re.match(r"---\n(.*?)\n---\n(.*)", text, re.S)
    if not match:
        raise AssertionError("no frontmatter block at the top of the file")
    out = {}
    for line in match[1].splitlines():
        key, colon, value = line.partition(":")
        value = value.strip()
        if not colon or not re.fullmatch(r"[a-z][a-z-]*", key) or key in out:
            raise AssertionError(f"frontmatter line is not 'key: value' or repeats a key: {line[:80]!r}")
        if value.startswith('"'):
            value = json.loads(value)                         # a quoted value must close and escape properly
        elif re.search(r": |\s#|:$", value) or value[:1] in "[{&*!|>%@`'#,?" or not value:
            raise AssertionError(f"frontmatter value of {key} breaks YAML without quotes: {value[:80]!r}")
        out[key] = value
    return out, match[2]


# ---------- hub.py: locate ----------

PROFILE = """---
name: "Ünï Hub"
owner: 'Sam'
conflicts: note-and-list   # settled later
# a whole-line comment
rules-file: RULES.md
state: .claude/state/own.json
layers:
  raw: originals
  # another comment
  written: notes
  output: made
spine:
  index: notes/home.md
  manifests: notes/runs
---

# Title

## Weave
Read first.

### Read first
x

## Ground rules  
None
"""


def hub_profile_is_read(ctx):
    """hub.py locate reads every profile setting, also with Windows line endings, a byte-order mark and from a deep subfolder"""
    for newline, mark in (("\n", ""), ("\r\n", ""), ("\n", "\ufeff"), ("\r\n", "\ufeff")):
        root = ctx.folder("my hüb")
        write(root, ".claude/knowledge-hub.md", mark + PROFILE, newline)
        write(root, "originals/a.txt", "x")
        write(root, "notes/home.md")
        deep = root / "notes" / "a b" / "ü"
        deep.mkdir(parents=True)
        done = script(ctx, "hub", "locate", deep)
        problem = compare(("exit code", done["exit"], 0), ("resolved hub", data(done), {
            "root": slashes(root), "profile": ".claude/knowledge-hub.md", "name": "Ünï Hub", "owner": "Sam", "conflicts": "note-and-list",
            "rulesFile": "RULES.md", "state": ".claude/state/own.json",
            "layers": {"raw": "originals", "written": "notes", "output": "made", "extractions": "made/extractions", "tools": "made/tools"},
            "spine": {"index": "notes/home.md", "manifests": "notes/runs", "changelog": "notes/changelog.md"},
            "sections": ["Ground rules", "Weave"], "missing": ["notes/changelog.md"]}))
        if problem:
            return f"line ending {newline!r}, mark {bool(mark)}: {problem}"


def hub_layout_is_inferred(ctx):
    """Without a profile, hub.py locate works the layout out from the folders"""
    root = ctx.folder("plain")
    for name in ("raw", "wiki"):
        (root / name).mkdir()
    base = {"root": slashes(root), "profile": None, "name": root.name, "owner": "the owner", "conflicts": "ask-now", "rulesFile": "wiki/index.md",
            "state": ".claude/state/sync-ecosystem.json",
            "layers": {"raw": "raw", "written": "wiki", "output": "output", "extractions": "output/extractions", "tools": "output/tools"},
            "spine": {"index": "wiki/index.md", "changelog": "wiki/changelog.md"}, "sections": [], "missing": ["wiki/index.md", "wiki/changelog.md"]}
    first = compare(("empty wiki hub", data(script(ctx, "hub", "locate", root)), base))
    # A pages/ hub that keeps its index at the top, with its rules in CLAUDE.md.
    other = ctx.folder("client")
    for name in ("raw/x.txt", "pages/changelog.md", "index.md", "CLAUDE.md"):
        write(other, name)
    got = data(script(ctx, "hub", "locate", cwd=other))                 # no path: the working folder
    second = compare(("root", got["root"], slashes(other)), ("written layer", got["layers"]["written"], "pages"),
                     ("spine", got["spine"], {"index": "index.md", "changelog": "pages/changelog.md"}), ("rules file", got["rulesFile"], "CLAUDE.md"),
                     ("missing", got["missing"], []))
    (other / "wiki").mkdir()
    third = compare(("wiki/ goes before pages/", data(script(ctx, "hub", "locate", other))["layers"]["written"], "wiki"))
    return first or second or third


def hub_search_walks_up(ctx):
    """hub.py locate finds the nearest hub above, and says so with exit code 2 when there is none"""
    outer = ctx.folder("outer")
    write(outer, "raw/a.txt")
    write(outer, "wiki/index.md")
    write(outer, "sub/inner/.claude/knowledge-hub.md", "---\nname: inner\n---\n")
    (outer / "sub/inner/deep").mkdir()
    lone = ctx.folder("lone")
    (lone / "raw").mkdir()                                             # raw/ alone is not a hub
    none = script(ctx, "hub", "locate", lone)
    return compare(("nearest hub", data(script(ctx, "hub", "locate", outer / "sub/inner/deep"))["name"], "inner"),
                   ("outer hub", data(script(ctx, "hub", "locate", outer / "sub"))["root"], slashes(outer)),
                   ("relative path", data(script(ctx, "hub", "locate", "sub", cwd=outer))["root"], slashes(outer)),
                   ("exit without a hub", none["exit"], 2), ("root without a hub", data(none)["root"], None),
                   ("message names the folder", str(lone) in data(none).get("error", ""), True))


def hub_odd_profiles(ctx):
    """hub.py locate copes with profiles that are empty, unclosed, without settings, or hold values with colons and hashes"""
    def at(profile):
        root = ctx.folder("odd")
        write(root, "raw/a.txt")
        write(root, "wiki/index.md")
        write(root, ".claude/knowledge-hub.md", profile)
        return data(script(ctx, "hub", "locate", root)), root.name
    empty, name = at("")
    unclosed, unclosed_name = at("---\nname: x\nnever closed\n")
    body, _ = at("## Query\nq\n### Not this\n#### nor this\n## Checks\n")
    values, _ = at("---\nname: C#: a tale\nowner:\nlayers:\n---\n")
    partial, _ = at("---\nlayers:\n  output: out\n---\n## Tend\n")
    return compare(("empty profile", (empty["name"], empty["sections"]), (name, [])), ("unclosed frontmatter", unclosed["name"], unclosed_name),
                   ("sections", body["sections"], ["Checks", "Query"]), ("profile found", body["profile"], ".claude/knowledge-hub.md"),
                   ("value with : and #", values["name"], "C#: a tale"), ("empty owner", values["owner"], "the owner"),
                   ("empty layers map", values["layers"]["raw"], "raw"), ("extractions follow output", partial["layers"]["extractions"], "out/extractions"),
                   ("written stays inferred", partial["layers"]["written"], "wiki"))


def hub_template_profile_works(ctx):
    """The blank profile and the profile example in the contract give a hub with nothing missing and the documented defaults"""
    contract = read(ctx.root / "references/hub-profile.md")
    example = re.search(r"```markdown\n(.*?)```", contract, re.S)
    if not example:
        return "the contract no longer shows a profile example"
    results = []
    for text in (read(ctx.root / "references/profile-template.md"), example[1]):
        root = ctx.folder("fresh")
        for name in ("raw/a.txt", "wiki/index.md", "wiki/changelog.md", "CLAUDE.md"):
            write(root, name)
        bare = data(script(ctx, "hub", "locate", root))
        write(root, ".claude/knowledge-hub.md", text)
        got = data(script(ctx, "hub", "locate", root))
        results.append(compare(("missing", got["missing"], []), ("conflict mode", got["conflicts"], "ask-now"), ("state file", got["state"], bare["state"]),
                               ("layers", got["layers"], bare["layers"]), ("rules file", got["rulesFile"], "CLAUDE.md"),
                               ("name", got["name"], "<hub name>"), ("manifests folder", got["spine"].get("manifests"), "wiki/sync-runs")))
    return results[0] or results[1]


# ---------- hub.py: manifest, verify, count ----------

def raw_hub(ctx):
    root = ctx.folder("raw hüb")
    write(root, "wiki/index.md")
    files = {"raw/a.txt": b"alpha", "raw/empty.bin": b"", "raw/sub/\u00e9 note.md": "ü\r\n".encode(), "raw/.hidden": b"h",
             "raw/big.bin": b"0" * (1 << 20) + b"tail"}                   # over 1 MB: hashed in pieces
    for name, content in files.items():
        write(root, name, content)
    write(root, "raw/.git/config", "not an original")                    # a repository inside raw/ is not part of the layer
    return root, files


def raw_manifest_is_exact(ctx):
    """hub.py manifest writes the SHA-256 of every raw file and changes nothing else"""
    root, files = raw_hub(ctx)
    before, out = snapshot(root), ctx.folder("scratch") / "raw before.json"
    done = script(ctx, "hub", "manifest", root, "--out", out)
    want = {k: hashlib.sha256(v).hexdigest() for k, v in files.items()}
    return compare(("exit code", done["exit"], 0), ("printed", data(done), {"files": 5, "out": str(out)}), ("manifest", json.loads(read(out)), want),
                   ("hub untouched", snapshot(root) == before, True),
                   ("verify", data(script(ctx, "hub", "verify", root, "--manifest", out)), {"ok": True, "before": 5, "after": 5, "changed": [], "removed": [], "added": []}))


def raw_changes_are_caught(ctx):
    """hub.py verify catches edits of the same size, removals, renames and additions, and exits 1"""
    root, _ = raw_hub(ctx)
    out = ctx.folder("scratch") / "m.json"
    script(ctx, "hub", "manifest", root, "--out", out)

    def verify(*more):
        done = script(ctx, "hub", "verify", root, "--manifest", out, *more)
        got = data(done)
        return done["exit"], got["ok"], got["changed"], got["removed"], got["added"], got["after"]
    write(root, "raw/new.txt", "n")
    rows = [("added file", verify(), (1, False, [], [], ["raw/new.txt"], 6)),
            ("added file, allowed", verify("--allow-added"), (0, True, [], [], ["raw/new.txt"], 6))]
    write(root, "raw/a.txt", "ALPHA")
    write(root, "raw/big.bin", b"0" * (1 << 20) + b"tAil")
    rows.append(("edits of the same size", verify("--allow-added"), (1, False, ["raw/a.txt", "raw/big.bin"], [], ["raw/new.txt"], 6)))
    write(root, "raw/a.txt", "alpha")
    write(root, "raw/big.bin", b"0" * (1 << 20) + b"tail")
    (root / "raw/sub/\u00e9 note.md").rename(root / "raw/sub/moved.md")
    rows.append(("rename", verify("--allow-added"), (1, False, [], ["raw/sub/\u00e9 note.md"], ["raw/new.txt", "raw/sub/moved.md"], 6)))
    return compare(*rows)


def raw_layer_name_is_respected(ctx):
    """hub.py manifest and count use the folder names from the profile, not raw/ and wiki/"""
    root = ctx.folder("named")
    write(root, ".claude/knowledge-hub.md", "---\nlayers:\n  raw: source/originals\n  written: pages\n  output: made\n---\n")
    for name in ("source/originals/a.txt", "source/originals/b/c.txt", "raw/decoy.txt", "pages/x.md", "pages/y.md", "pages/z/w.png", "output/decoy.txt"):
        write(root, name, "x")
    out = root / "m.json"
    script(ctx, "hub", "manifest", root, "--out", out)
    counted = script(ctx, "hub", "count", root)
    first = compare(("manifest names", list(json.loads(read(out))), ["source/originals/a.txt", "source/originals/b/c.txt"]),
                    ("count", data(counted), {"raw": 2, "written": 3, "output": 0}), ("count exit", counted["exit"], 0))
    write(root, "made/r.txt")
    empty = ctx.folder("empty")
    return first or compare(("count with output", data(script(ctx, "hub", "count", root)), {"raw": 2, "written": 3, "output": 1}),
                            ("count of an empty folder", data(script(ctx, "hub", "count", empty)), {"raw": 0, "written": 0, "output": 0}),
                            ("manifest of an empty folder", data(script(ctx, "hub", "manifest", empty, "--out", root / "e.json"))["files"], 0))


def hub_usage_errors(ctx):
    """hub.py refuses incomplete commands with a usage message, and its help names every command"""
    root = ctx.folder("usage")
    rows = []
    for args in ([], ["manifest", root], ["verify", root], ["lint"], ["count"], ["polish", root]):
        done = script(ctx, "hub", *args)
        rows.append((f"hub.py {' '.join(map(str, args))[:20]}", (done["exit"], "usage" in done["err"]), (2, True)))
    helped = script(ctx, "hub", "--help")
    rows.append(("help", (helped["exit"], [c for c in ("locate", "manifest", "verify", "lint", "count") if c not in helped["out"]]), (0, [])))
    return compare(*rows)


def hub_leaves_no_open_files(ctx):
    """hub.py closes every file it opens, because an open file is locked on Windows"""
    root, _ = raw_hub(ctx)
    write(root, "wiki/a.md", "[i](index.md)")
    write(root, ".claude/knowledge-hub.md", "---\nname: x\n---\n")
    out = root / "m.json"
    for args in (("locate", root), ("manifest", root, "--out", out), ("verify", root, "--manifest", out), ("lint", root), ("count", root)):
        done = script(ctx, "hub", *args, python=("-W", "always::ResourceWarning"))
        if done["exit"] or "ResourceWarning" in done["err"]:
            return f"{args[0]}: exit {done['exit']}, {done['err'][-400:]}"


def scripts_speak_utf8(ctx):
    """Every script reads and prints non-English text on a console that is not set to UTF-8"""
    old = old_console(ctx)
    root = ctx.folder("console")
    write(root, "raw/a.txt")
    write(root, "wiki/index.md", "→ [Zoë](missing.md)")
    write(root, "wiki/changelog.md")
    write(root, ".claude/knowledge-hub.md", "---\nname: Zoë 日本 Hub\n---\n## Purpose →\n")
    profile = browser(ctx)
    projects = ctx.folder("projects")
    session_file(projects, "p/one.jsonl", 90, [{"type": "user", "timestamp": "t", "cwd": "/w", "aiTitle": "Zoë 日本", "message": {"content": "Où est Zoë?"}}])
    out = ctx.folder("out")
    words = write(out, "w.jsonl", '["x"]\n'.replace('["x"]', '[0, 1, " déjà →", "Zoë"]'))
    build = ctx.folder("build")
    write(build, "rows-m.jsonl", '{"ts": "2025-01-02", "type": "email", "from": "Zoë", "to": ["日本"], "summary": "déjà vu"}\n')
    write(build, "log-config.json", '{"people": {"zoë": "Zoë M"}}')
    write(build, "log-header.md", "# Zoë → 日本")
    env = {**old.get("env", {})}
    python = old.get("python", ())
    located = data(script(ctx, "hub", "locate", root, env=env, python=python))
    linted = data(script(ctx, "hub", "lint", root, env=env, python=python))
    marks = script(ctx, "merge_bookmarks", "--profile", f"live={profile}", "--out-dir", out, env=env, python=python)
    history = script(ctx, "digest_history", "--profile", profile, "--month", "2024-03", env=env, python=python)
    browsed = script(ctx, "collect_browser", "--profile", profile, env=env, python=python)
    chats = script(ctx, "collect_transcripts", "--projects-dir", projects, env=env, python=python)
    turned = script(ctx, "turns", words, out / "t.md", "--header", "plain", env=env, python=python)
    logged = script(ctx, "merge_contact_log", build, out, env=env, python=python)
    stars = run_stars(ctx, [[star("a/b", "2024-01-01T00:00:00Z", "Zoë 日本")]], env=env, python=python)
    return compare(("hub name", located["name"], "Zoë 日本 Hub"), ("section", located["sections"], ["Purpose →"]), ("lint", linted["deadLinks"][0]["link"], "missing.md"),
                   ("bookmark folder", ["bookmark_bar/Bookmarks bar/Bücher/Café 日本", 1] in data(marks)["profiles"]["live"]["topFolders"], True),
                   ("bookmark export", "Café 日本" in read(out / "bookmarks - live.json"), True),
                   ("history title", any(p["title"] == "Zoë's café" for p in data(history)["topPages"]), True),
                   ("browser title", any(v["title"] == "Zoë's café" for v in data(browsed)["history"]["visits"]), True),
                   ("chat title", (data(chats)["candidates"][0]["title"], data(chats)["candidates"][0]["opening"]), ("Zoë 日本", "Où est Zoë?")),
                   ("turns", (turned["exit"], "**Zoë:** déjà →" in read(out / "t.md")), (0, True)),
                   ("contact log", (logged["exit"], "Zoë M → 日本 | déjà vu" in read(out / "communication-log.md")), (0, True)),
                   ("star text", data(stars)["stars"][0]["description"], "Zoë 日本"))


# ---------- hub.py: lint ----------

def lint(ctx, files, profile=None):
    root = ctx.folder("lint")
    (root / "raw").mkdir()
    (root / "wiki").mkdir()
    if profile:
        write(root, ".claude/knowledge-hub.md", profile)
    for name, text in files.items():
        write(root, name, text)
    before = snapshot(root)
    done = script(ctx, "hub", "lint", root)
    got = data(done)
    if done["exit"] != 0 or snapshot(root) != before:
        raise AssertionError(f"lint exit {done['exit']}, files changed: {snapshot(root) != before}")
    return got


def lint_clean_hub(ctx):
    """hub.py lint accepts every ordinary way to write a link"""
    got = lint(ctx, {
        "wiki/index.md": "[A](a.md) [B](<b page.md>) [C](people/ann.md)\n",
        "wiki/a.md": '[B](b%20page.md) [top](#top) [web](https://example.com/x.md) [mail](mailto:x) [t](people/ann.md "Ann\'s page") ![i](../raw/pic.png)\n',
        "wiki/b page.md": "[A](a.md#part) [folder](people) [raw](<../raw/my notes (1).txt>)\n",
        "wiki/people/ann.md": "[up](../a.md)\r\n", "wiki/changelog.md": "", "raw/pic.png": "", "raw/my notes (1).txt": ""})
    return compare(("report", got, {"pages": 5, "deadLinks": [], "notInIndex": [], "indexMissingPage": [], "orphans": []}))


def lint_dead_links(ctx):
    """hub.py lint reports links to missing pages and raw files, but never the changelog's old links"""
    got = lint(ctx, {"wiki/index.md": "[A](a.md) [gone](never.md)\n",
                     "wiki/a.md": '[x](gone.md#part) [y](../raw/lost%20file.txt) [z](<no such.md>) [t](old.md "Old") [w](http://example.com)\n',
                     "wiki/deep/b.md": "[a](a.md) [ok](../a.md)", "wiki/changelog.md": "[old](deleted.md)\n"})
    return compare(("dead links", sorted((d["page"], d["link"]) for d in got["deadLinks"]),
                    [("wiki/a.md", "../raw/lost%20file.txt"), ("wiki/a.md", "gone.md#part"), ("wiki/a.md", "no such.md"), ("wiki/a.md", "old.md"),
                     ("wiki/deep/b.md", "a.md"), ("wiki/index.md", "never.md")]))


def lint_orphans(ctx):
    """hub.py lint calls a page an orphan when only the index, the changelog or the page itself links to it"""
    got = lint(ctx, {"wiki/index.md": "[A](a.md) [B](b.md) [C](c.md) [R](rulings.md)\n", "wiki/a.md": "[B](b.md) [me](a.md)\n", "wiki/b.md": "",
                     "wiki/c.md": "", "wiki/rulings.md": "", "wiki/changelog.md": "[C](c.md)\n"},
               "---\nspine:\n  rulings: wiki/rulings.md\n---\n")
    return compare(("orphans", got["orphans"], ["wiki/a.md", "wiki/c.md", "wiki/rulings.md"]), ("pages", got["pages"], 6))


def lint_index_drift(ctx):
    """hub.py lint compares the index with the pages in both directions, by whole file name"""
    got = lint(ctx, {"wiki/index.md": "- [L](life-timeline.md), `b.md`\n- plain.md\n| `ghost-page.md` | gone |\n| other-ghost.md | (paren-ghost.md)\n"
                                      "notes/slash-ghost.md [bracket-ghost.md] **bold-ghost.md**\nline-ghost.md is planned\n"
                                      "2024-01-01 - full transcript.md\n`README.md` `source.md` `Some Page.md` `run-notes.md`\n",
                     "wiki/life-timeline.md": "", "wiki/timeline.md": "", "wiki/b.md": "", "wiki/plain.md": "", "raw/source.md": "", "output/Run-Notes.md": "",
                     "wiki/changelog.md": ""})
    return compare(("not in index", got["notInIndex"], ["wiki/timeline.md"]),
                   ("index entries without a page", got["indexMissingPage"],
                    ["bold-ghost.md", "bracket-ghost.md", "ghost-page.md", "line-ghost.md", "other-ghost.md", "paren-ghost.md", "slash-ghost.md"]))


def lint_run_manifests_exempt(ctx):
    """hub.py lint leaves sync run manifests out of the index and orphan reports, in the default or the profile's folder"""
    files = {"wiki/index.md": "", "wiki/changelog.md": "", "wiki/sync-runs/2026-11-01 - run manifest.md": "", "wiki/runs/r.md": "", "wiki/sync-runs-old/o.md": ""}
    default = lint(ctx, files)
    own = lint(ctx, files, "---\nspine:\n  manifests: wiki/runs\n---\n")
    run, r, old = "wiki/sync-runs/2026-11-01 - run manifest.md", "wiki/runs/r.md", "wiki/sync-runs-old/o.md"
    return compare(("default folder", (sorted(default["notInIndex"]), sorted(default["orphans"])), (sorted([r, old]),) * 2),
                   ("profile folder", (sorted(own["notInIndex"]), sorted(own["orphans"])), (sorted([run, old]),) * 2))


def lint_other_layouts(ctx):
    """hub.py lint works with an index at the top of a pages/ hub, without an index, on empty hubs and on text that is not UTF-8"""
    root = ctx.folder("client")
    for name, text in {"raw/s.txt": "", "index.md": "[P](pages/p.md) [Q](pages/gone.md)\n", "pages/changelog.md": "", "pages/p.md": b"[bad](x\xff.md) \xe9 [i](../index.md)",
                       "pages/pic.png": b"\x89PNG", "outside.md": "[no](nowhere.md)"}.items():
        write(root, name, text)
    got = data(script(ctx, "hub", "lint", root))
    bare = lint(ctx, {"wiki/a.md": "[B](b.md)", "wiki/b.md": "[A](a.md)"})
    empty = lint(ctx, {})
    return compare(("top-level index", (got["pages"], got["notInIndex"], got["indexMissingPage"], got["orphans"]), (3, [], ["gone.md"], ["pages/p.md"])),
                   ("its dead links", sorted(d["page"] for d in got["deadLinks"]), ["index.md", "pages/p.md"]),
                   ("no index", (bare["notInIndex"], bare["orphans"]), (["wiki/a.md", "wiki/b.md"], [])),
                   ("empty hub", empty, {"pages": 0, "deadLinks": [], "notInIndex": [], "indexMissingPage": [], "orphans": []}))


# ---------- privacy_scan.py ----------

def j(*parts):
    return "".join(parts)


LEAKS = {
    "email address": [j("mail alice", AT, "corp.io today"), j("<a.b+c", AT, "mail.corp.co>"), j("me", AT, "users.noreply.github.com.evil.io"),
                      j("x", AT, "example.com cc real", AT, "corp.io"), j("x", AT, "notexample.org.uk")],
    "home-directory path": [j("see C:", "\\Users\\", "bob\\notes.txt"), j("c:", "/users/", "bob/x"), j("C:", "\\\\Users\\\\", "bob"), j("cd /home", "/carol/projects"),
                            j("(/Users", "/dave)")],
    "mapped network drive": [j("copied to Z", ":\\Clients\\file.docx"), j("'M", ":/share/x'")],
    "phone number": [j("call 555", "-123-4567"), j("(555", ") 123-4567"), j("+1 555", ".123.4567"), j("555 ", "123 4567")],
    "private key": [j("-----BEGIN RSA ", "PRIVATE KEY-----"), j("-----BEGIN ", "PRIVATE KEY-----"), j("-----BEGIN OPENSSH ", "PRIVATE KEY-----")],
    "token": [j("ghp", "_", "a" * 36), j("gho", "_", "B" * 24), j("ghs", "_", "c" * 24), j("github", "_pat_", "A1_" * 10), j("sk", "-ant-api03-", "x" * 24),
              j("AKI", "A", "ABCDEFGH12345678"), j("xox", "b-", "1234567890-abc")],
}
CLEAN = ["Run hub.py lint against every live hub.", j("author: 123+me", AT, "users.noreply.github.com"), j("noreply", AT, "anthropic.com"), j("a", AT, "example.org b", AT, "EXAMPLE.net"),
         j("C:", "\\Users\\<you>\\.claude"), j("C:", "\\Users\\Public\\x"), j("C:", "\\Users\\%NAME%"), j("/home", "/<you>/x"), j("/Users", "/you/x"), j("/home", "/user/x"),
         "https://example.com/home", "sha 1234567890123", "date 2024-03-11", "sk-short", "ghp_short", "C:\\Program Files\\x", "version 1.2.3", "-----BEGIN CERTIFICATE-----"]


def scan_repo(ctx, files=()):
    """A repository that holds these files, staged but not committed."""
    repo = ctx.folder("scan", git=True)
    for name, text in dict(files).items():
        write(repo, name, text)
    ctx.run(["git", "add", "-A"], repo)
    return repo


def findings(done):
    """{(file, line, label)} from the scan's output."""
    found = set()
    for line in done["out"].splitlines():
        match = re.fullmatch(r"privacy-scan: (.+?)(?::(\d+))?: ([a-z -]+)", line)
        if match:
            found.add((match[1], int(match[2] or 0), match[3]))
    return found


def scan_finds_every_kind(ctx):
    """The privacy scan reports each kind of personal data once per line, with file and line, and exits 1"""
    lines, want = [], set()
    for label, samples in LEAKS.items():
        for sample in samples:
            lines += [sample, "fine"]
            want.add(("notes/a.md", len(lines) - 1, label))
    lines += [j("a", AT, "corp.io and b", AT, "corp.io"), j("C:", "\\Users\\", "bob and /home", "/carol")]
    want |= {("notes/a.md", len(lines) - 1, "email address"), ("notes/a.md", len(lines), "home-directory path")}
    repo = scan_repo(ctx, {"notes/a.md": "\n".join(lines) + "\n"})
    staged = script(ctx, "privacy_scan", "--staged", cwd=repo)
    ctx.run(["git", "commit", "-qm", "x"], repo)
    tree = script(ctx, "privacy_scan", "--all", cwd=repo)
    for name, done in (("--staged", staged), ("--all", tree)):
        got = findings(done)
        if got != want or done["exit"] != 1:
            return f"{name}: exit {done['exit']}, missed {sorted(want - got)[:6]}, extra {sorted(got - want)[:6]} {done['err'][-300:]}"
        if len(done["out"].splitlines()) != len(want) + 1 or f"{len(want)} finding(s)" not in done["out"] or "--no-verify" not in done["out"]:
            return f"{name}: summary or repeats are wrong: {done['out'][-300:]}"
    return compare(("nothing staged any more", script(ctx, "privacy_scan", "--staged", cwd=repo)["exit"], 0))


def scan_leaves_clean_text(ctx):
    """The privacy scan lets placeholders, noreply addresses and ordinary text through, and one marked line"""
    repo = scan_repo(ctx, {"a.md": "\n".join(CLEAN) + "\n", "b.md": j("call 555", "-123-4567  # privacy-scan", ": allow\n"), "empty": ""})
    staged = script(ctx, "privacy_scan", "--staged", cwd=repo)
    ctx.run(["git", "commit", "-qm", "x"], repo)
    tree = script(ctx, "privacy_scan", "--all", "HEAD", cwd=repo)
    return compare(("staged", (staged["exit"], staged["out"]), (0, "")), ("whole tree", (tree["exit"], tree["out"]), (0, "")))


def scan_private_terms(ctx):
    """The privacy scan finds private terms from both term files, in any case, also from a subfolder or second worktree, without repeating them"""
    repo = scan_repo(ctx, {"sub/a.md": "for ACME (Holdings) now\nabout falcon\nnothing\n# comment\n", "sub/acme (holdings).md": "x\n"})
    write(repo, ".git/info/private-terms", "\ufeffacme (holdings)\n\n# comment\n  \n", "\r\n")
    user = ctx.folder("user")
    write(user, ".config/privacy-scan/terms.txt", "Falcon\n")
    env = {"HOME": str(user), "USERPROFILE": str(user)}
    want = {("sub/a.md", 1, "private term"), ("sub/a.md", 2, "private term"), ("sub/acme (holdings).md", 0, "private term")}
    staged = script(ctx, "privacy_scan", "--staged", cwd=repo, env=env)
    ctx.run(["git", "commit", "-qm", "x"], repo)
    tree = script(ctx, "privacy_scan", "--all", cwd=repo, env=env)
    inside = script(ctx, "privacy_scan", "--all", cwd=repo / "sub", env=env)
    second = ctx.home / "second tree"
    ctx.run(["git", "worktree", "add", "-q", "-b", "two", second], repo)
    linked = script(ctx, "privacy_scan", "--all", cwd=second, env=env)
    told = staged["out"].lower().replace("sub/acme (holdings).md", "")
    return compare(("staged", findings(staged), want), ("whole tree", findings(tree), want), ("second worktree", findings(linked), want),
                   ("from a subfolder", inside["exit"], 1), ("terms repeated in the output", "falcon" in told or "acme" in told, False))


def scan_staged_only_added(ctx):
    """The staged scan looks at added lines and new file names only, with right line numbers, and skips the scanner itself"""
    leak = j("call 555", "-123-4567")
    repo = scan_repo(ctx, {"old.md": f"{leak}\ntwo\nthree\n", "gone.md": "was " + leak + " once\n" * 9, "move me.md": "a\nb\nc\nd\n"})
    ctx.run(["git", "commit", "-qm", "x"], repo)
    write(repo, "old.md", f"{leak}\ntwo\nnew\n{leak} again\n")
    (repo / "gone.md").unlink()
    (repo / "move me.md").rename(repo / j("call 555", "-123-4567 now.md"))
    write(repo, "scripts/dev/privacy_scan.py", leak)
    write(repo, "other/privacy_scan.py", leak)
    ctx.run(["git", "add", "-A"], repo)
    write(repo, "old.md", f"{leak}\n{leak}\n{leak}\n")                       # not staged, so not this commit's business
    got = script(ctx, "privacy_scan", "--staged", cwd=repo)
    return compare(("findings", findings(got), {("old.md", 4, "phone number"), (j("call 555", "-123-4567 now.md"), 0, "phone number"), ("other/privacy_scan.py", 1, "phone number")}))


def scan_tree_revisions(ctx):
    """The tree scan takes a revision, skips pictures and archives but not their names, and survives binary files"""
    leak = j("call 555", "-123-4567")
    repo = scan_repo(ctx, {"a.md": leak, "p.PNG": leak, "d.pdf": leak, "z.zip": leak, "bin.dat": b"\xff\x00\xfe" + leak.encode(), j("call 555", "-123-4567 now.png"): "x"})
    ctx.run(["git", "commit", "-qm", "bad"], repo)
    bad = ctx.run(["git", "rev-parse", "HEAD"], repo)["out"].strip()
    ctx.run(["git", "rm", "-rq", "--ignore-unmatch", "."], repo)
    ctx.run(["git", "commit", "-qm", "good"], repo)
    old = script(ctx, "privacy_scan", "--all", bad, cwd=repo)
    return compare(("latest", script(ctx, "privacy_scan", "--all", cwd=repo)["exit"], 0), ("older revision exit", old["exit"], 1),
                   ("older revision", findings(old), {("a.md", 1, "phone number"), ("bin.dat", 1, "phone number"), (j("call 555", "-123-4567 now.png"), 0, "phone number")}))


def scan_authors(ctx):
    """The author scan reports commits whose author or committer address is not a noreply address"""
    repo = ctx.folder("authors", git=True)
    good, bad = j("1+x", AT, "users.noreply.github.com"), j("someone", AT, "corp.io")
    for author, committer in ((good, good), (bad, good), (good, bad), (bad, bad)):
        ctx.run(["git", "commit", "-q", "--allow-empty", "-m", "x"], repo, env={"GIT_AUTHOR_EMAIL": author, "GIT_COMMITTER_EMAIL": committer})
    done = script(ctx, "privacy_scan", "--authors", "HEAD~4..HEAD", cwd=repo)
    fine = script(ctx, "privacy_scan", "--authors", "HEAD~4..HEAD~3", cwd=repo)
    neither, both = script(ctx, "privacy_scan", cwd=repo), script(ctx, "privacy_scan", "--staged", "--all", cwd=repo)
    return compare(("findings", (done["exit"], done["out"].count("commit email is not a noreply address"), "3 finding(s)" in done["out"]), (1, 3, True)),
                   ("address repeated in the output", "corp.io" in done["out"], False), ("noreply only", (fine["exit"], fine["out"]), (0, "")),
                   ("no mode", neither["exit"], 2), ("two modes", both["exit"], 2))


def git_hooks_block_leaks(ctx):
    """With core.hooksPath set, the repository's git hooks stop a commit and a push that hold personal data"""
    leak = j("call 555", "-123-4567\n")
    repo = ctx.folder("hooked", git=True)
    for name in ("scripts/dev/privacy_scan.py", ".githooks/pre-commit", ".githooks/pre-push"):
        source = ctx.root / name
        path = write(repo, name, source.read_bytes())
        if ctx.system != "windows":
            path.chmod(source.stat().st_mode & 0o777)                       # a hook without its execute bit is silently ignored
    remote = ctx.folder("remote")
    ctx.run(["git", "init", "-q", "--bare", "."], remote)
    ctx.run(["git", "remote", "add", "origin", remote], repo)
    ctx.run(["git", "config", "core.hooksPath", ".githooks"], repo)
    ctx.run(["git", "add", "-A"], repo)
    fine = ctx.run(["git", "commit", "-qm", "fine"], repo)
    pushed = ctx.run(["git", "push", "-q", "origin", "main"], repo)
    write(repo, "a.md", leak)
    ctx.run(["git", "add", "-A"], repo)
    blocked = ctx.run(["git", "commit", "-qm", "leak"], repo)
    ctx.run(["git", "commit", "-q", "--no-verify", "-m", "leak"], repo)
    stopped = ctx.run(["git", "push", "-q", "origin", "main"], repo)
    ctx.run(["git", "branch", "old", "HEAD~1"], repo)
    other = ctx.run(["git", "push", "-q", "origin", "old"], repo)            # the pushed ref counts, not the checked-out one
    removed = ctx.run(["git", "push", "-q", "origin", ":old"], repo)
    return compare(("clean commit", (fine["exit"], fine["err"][-200:]), (0, "")), ("clean push", pushed["exit"], 0), ("commit with a phone number", blocked["exit"] != 0, True),
                   ("reason given", "phone number" in blocked["out"] + blocked["err"], True), ("push with a phone number", stopped["exit"] != 0, True),
                   ("push of a clean branch", other["exit"], 0), ("removing a remote branch", removed["exit"], 0))


def shipped_files_pass_own_scan(ctx):
    """Nothing in the shipped plugin breaks its own rule against personal data, and hook scripts keep Unix line endings"""
    repo = ctx.folder("shipped", git=True)
    for path in sorted(ctx.root.rglob("*")):
        name = slashes(path.relative_to(ctx.root))
        if path.is_file() and not name.startswith(".git/") and "__pycache__" not in name:
            write(repo, name, path.read_bytes())
    ctx.run(["git", "add", "-A", "-f"], repo)
    ctx.run(["git", "commit", "-qm", "x"], repo)
    done = script(ctx, "privacy_scan", "--all", cwd=repo)
    if done["exit"]:
        return done["out"][-600:] + done["err"][-300:]
    for path in (ctx.root / ".githooks").glob("*"):
        if b"\r" in path.read_bytes() or not path.read_bytes().startswith(b"#!/bin/sh\n"):
            return f"{path.name} would not start: Windows line endings or no #!/bin/sh line"
    if "eol=lf" not in read(ctx.root / ".gitattributes"):
        return ".gitattributes no longer keeps the hooks' line endings"


# ---------- browser data ----------

EPOCH = dt.datetime(1601, 1, 1)


def webkit(text):
    return int((dt.datetime.fromisoformat(text) - EPOCH) // dt.timedelta(microseconds=1))


def mark(name, url, added="0", **more):
    return {"type": "url", "guid": "g-" + name, "name": name, "url": url, "date_added": added, **more}


def folder(name, *children):
    return {"type": "folder", "name": name, "children": list(children)}


BOOKMARKS = {"checksum": "x", "roots": {
    "bookmark_bar": folder("Bookmarks bar", mark("One", "https://one.example/", str(webkit("2024-01-05T10:00:00.900000")), date_last_used=str(webkit("2024-02-01T00:00:00"))),
                           folder("Bücher", folder("Café 日本", mark("Zoë", "https://two.example/ü", str(webkit("2024-03-01T12:30:00")))))),
    "other": folder("Other", mark("Undated", "https://three.example/"), mark("Broken date", "https://four.example/", "soon"),
                    mark("Far future", "https://five.example/", "9" * 25), {"name": "no type", "children": [mark("Inner", "https://six.example/", str(webkit("2023-06-01T00:00:00")))]}),
    "synced": folder("Mobile"), "trash": folder("Trash", mark("Deleted", "https://secret.example/", str(webkit("2025-01-01T00:00:00")))),
    "sync_transaction_version": "1"}}
VISITS = [  # url, title, time
    ("https://old.example/a", "Old", "2024-02-29T23:59:59.999999"), ("https://shop.example/x", None, "2024-03-01T00:00:00"),
    ("https://www.google.com/search?q=quiet++fans&hl=en", "quiet fans - Search", "2024-03-05T08:00:00"), ("https://www.google.com/search?q=quiet+fans", "quiet fans - Search", "2024-03-05T08:01:00"),
    ("https://duckduckgo.com/search?q=caf%C3%A9", "café", "2024-03-06T00:00:00"), ("https://www.youtube.com/watch?v=1&q=lathe", "lathe", "2024-03-06T01:00:00"),
    ("https://github.com/search?q=hub", "hub", "2024-03-06T02:00:00"), ("https://github.com/a/b?q=notasearch", "repo", "2024-03-06T03:00:00"),
    ("https://www.google.com/search?q=ab", "too short", "2024-03-06T04:00:00"), ("https://blog.example/z", "Zoë's café", "2024-03-07T00:00:00"),
    ("https://blog.example/z", "Zoë's café", "2024-03-08T00:00:00"), ("https://OLD.example/b", "Old again", "2024-03-31T23:59:59.999999"),
    ("https://new.example/", "April", "2024-04-01T00:00:00"), ("https://new.example/", "April", "2024-12-31T23:00:00")]


def history_db(path, visits, extra=()):
    path.parent.mkdir(parents=True, exist_ok=True)
    with contextlib.closing(sqlite3.connect(path)) as con:
        con.execute("CREATE TABLE urls (id INTEGER PRIMARY KEY, url TEXT, title TEXT, visit_count INTEGER)")
        con.execute("CREATE TABLE visits (id INTEGER PRIMARY KEY, url INTEGER, visit_time INTEGER)")
        ids = {}
        for url, title, when in visits:
            if (url, title) not in ids:
                ids[url, title] = con.execute("INSERT INTO urls (url, title, visit_count) VALUES (?, ?, 1)", (url, title)).lastrowid
            con.execute("INSERT INTO visits (url, visit_time) VALUES (?, ?)", (ids[url, title], webkit(when)))
        for value in extra:
            con.execute("INSERT INTO visits (url, visit_time) VALUES (1, ?)", (value,))
        con.commit()


def browser(ctx, bookmarks=BOOKMARKS, visits=VISITS):
    """A made-up Chromium profile folder, with a space in its path."""
    profile = ctx.folder("User Data") / "Default"
    profile.mkdir()
    if bookmarks is not None:
        write(profile, "Bookmarks", json.dumps(bookmarks, ensure_ascii=False))
    if visits is not None:
        history_db(profile / "History", visits)
    return profile


def bookmarks_are_collected(ctx):
    """collect_browser.py lists bookmarks with folder and date, keeps undated ones apart and never shows the trash"""
    profile = browser(ctx)
    before = snapshot(profile)
    done = script(ctx, "collect_browser", "--profile", profile, "--mode", "bookmarks")
    got = data(done)
    marks = got["bookmarks"]
    entry = {"guid": "g-One", "name": "One", "url": "https://one.example/", "folder": "bookmark_bar/Bookmarks bar", "dateAdded": "2024-01-05T10:00:00", "dateLastUsed": "2024-02-01T00:00:00"}
    return compare(("exit code", done["exit"], 0), ("heading", (got["source"], got["profile"], got["since"]), ("browser", str(profile), None)),
                   ("trash shown", "secret.example" in done["out"], False), ("history left out", "history" in got, False),
                   ("counts", marks["counts"], {"total": 6, "dated": 3, "undated": 3, "sinceMark": 3, "excludedRoots": ["trash"]}),
                   ("span", (marks["oldestDated"], marks["newestDated"]), ("2023-06-01T00:00:00", "2024-03-01T12:30:00")), ("first entry", marks["entries"][0], entry),
                   ("folders", [e["folder"] for e in marks["entries"]], ["bookmark_bar/Bookmarks bar", "bookmark_bar/Bookmarks bar/Bücher/Café 日本", "other/Other/no type"]),
                   ("undated", [(e["name"], e["dateAdded"]) for e in marks["undatedEntries"]], [("Undated", None), ("Broken date", None), ("Far future", None)]),
                   ("profile untouched", snapshot(profile) == before, True))


def bookmarks_since_mark(ctx):
    """collect_browser.py gives only bookmarks after the mark, and nothing when run again from the newest one"""
    profile = browser(ctx)
    some = data(script(ctx, "collect_browser", "--profile", profile, "--mode", "bookmarks", "--since", "2024-01-05T10:00:00Z"))["bookmarks"]
    again = data(script(ctx, "collect_browser", "--profile", profile, "--mode", "bookmarks", "--since", some["newestDated"]))["bookmarks"]
    return compare(("after the mark", [e["name"] for e in some["entries"]], ["Zoë"]), ("count", (some["counts"]["sinceMark"], some["counts"]["total"]), (1, 6)),
                   ("undated repeated", some["undatedEntries"], []), ("run again", (again["entries"], again["counts"]["sinceMark"], again["newestDated"]), ([], 0, "2024-03-01T12:30:00")))


def history_is_collected(ctx):
    """collect_browser.py lists visits after the mark from a copy of the history, and deletes the copy"""
    profile = browser(ctx, visits=VISITS + [("about:blank", "", "2024-05-01T00:00:00")])
    before = snapshot(profile)
    temp, env = private_temp(ctx)
    full = data(script(ctx, "collect_browser", "--profile", profile, "--mode", "history", env=env))
    some = data(script(ctx, "collect_browser", "--profile", profile, "--mode", "history", "--since", "2024-04-01T00:00:00+00:00", env=env))["history"]
    history = full["history"]
    return compare(("counts", history["counts"], {"visitsSinceMark": 15, "distinctDomains": 10}), ("bookmarks left out", "bookmarks" in full, False),
                   ("first visit", history["visits"][0], {"url": "https://old.example/a", "title": "Old", "visitTime": "2024-02-29T23:59:59"}),
                   ("order", [v["visitTime"] for v in history["visits"]], sorted(v["visitTime"] for v in history["visits"])),
                   ("busiest domain", history["topDomains"][0], {"domain": "www.google.com", "visits": 3}), ("address without a host", {"domain": "?", "visits": 1} in history["topDomains"], True),
                   ("span", (history["oldestVisit"], history["newestVisit"]), ("2024-02-29T23:59:59", "2024-12-31T23:00:00")),
                   ("after the mark", [v["visitTime"] for v in some["visits"]], ["2024-05-01T00:00:00", "2024-12-31T23:00:00"]),
                   ("span with a mark", some["oldestVisit"], "2024-02-29T23:59:59"),
                   ("copies left in the temp folder", os.listdir(temp), []), ("profile untouched", snapshot(profile) == before, True))


def browser_modes_and_problems(ctx):
    """collect_browser.py --summary hides single items, and missing or damaged files are reported without a crash"""
    profile = browser(ctx)
    summary = data(script(ctx, "collect_browser", "--profile", profile, "--summary"))
    half = data(script(ctx, "collect_browser", "--profile", browser(ctx, visits=None)))
    other = data(script(ctx, "collect_browser", "--profile", browser(ctx, bookmarks=None, visits=[])))
    bad = browser(ctx, visits=None)
    write(bad, "History", b"this is not a database" * 100)
    temp, env = private_temp(ctx)
    damaged = script(ctx, "collect_browser", "--profile", bad, env=env)
    missing = script(ctx, "collect_browser", "--profile", ctx.home / "no such")
    wrong = script(ctx, "collect_browser", "--profile", profile, "--mode", "cookies")
    return compare(("summary parts", (sorted(summary["bookmarks"]), sorted(summary["history"])),
                    (["counts", "newestDated", "oldestDated"], ["counts", "newestVisit", "oldestVisit", "topDomains"])),
                   ("no history file", (half["history"], half["bookmarks"]["counts"]["total"]), (None, 6)), ("no bookmarks file", other["bookmarks"], None),
                   ("empty history", (other["history"]["visits"], other["history"]["oldestVisit"]), ([], None)),
                   ("damaged history", (damaged["exit"], list(data(damaged)["history"])), (0, ["error"])), ("bookmarks still there", data(damaged)["bookmarks"]["counts"]["total"], 6),
                   ("copies left after damage", os.listdir(temp) if ctx.system != "windows" else [], []), ("missing profile", (missing["exit"], "no such profile dir" in data(missing).get("error", "")), (1, True)),
                   ("unknown mode", wrong["exit"], 2), ("no profile given", script(ctx, "collect_browser")["exit"], 2))


def history_months(ctx):
    """digest_history.py --list-months counts visits per month and ignores visits without a real date"""
    profile = browser(ctx, visits=None)
    history_db(profile / "History", VISITS, extra=(0, None, -5))
    done = script(ctx, "digest_history", "--profile", profile, "--list-months")
    return compare(("exit code", done["exit"], 0), ("months", data(done), {"profile": str(profile), "months": [
        {"month": "2024-02", "visits": 1}, {"month": "2024-03", "visits": 11}, {"month": "2024-04", "visits": 1}, {"month": "2024-12", "visits": 1}]}))


def history_month_digest(ctx):
    """digest_history.py --month sums up exactly one month: domains, new domains, pages and real searches, without addresses"""
    profile = browser(ctx)
    before = snapshot(profile)
    temp, env = private_temp(ctx)
    done = script(ctx, "digest_history", "--profile", profile, "--month", "2024-03", env=env)
    got = data(done)
    december = data(script(ctx, "digest_history", "--profile", profile, "--month", "2024-12", env=env))
    empty = data(script(ctx, "digest_history", "--profile", profile, "--month", "2020-01", env=env))
    return compare(("exit code", done["exit"], 0), ("counts", got["counts"], {"visits": 11, "distinctDomains": 7, "newDomains": 6, "searches": 3}),
                   ("searches", got["searches"], ["quiet fans", "café", "hub"]),
                   ("new domains", got["newDomains"], ["blog.example", "duckduckgo.com", "github.com", "shop.example", "www.google.com", "www.youtube.com"]),
                   ("busiest domain", got["topDomains"][0], {"domain": "www.google.com", "visits": 3}), ("domains with different case", {"domain": "old.example", "visits": 1} in got["topDomains"], True),
                   ("top pages", got["topPages"][:2], [{"domain": "www.google.com", "title": "quiet fans - Search", "visits": 2}, {"domain": "blog.example", "title": "Zoë's café", "visits": 2}]),
                   ("addresses in the output", "://" in done["out"], False), ("sections", sorted(got), ["counts", "month", "newDomains", "searches", "topDomains", "topPages"]),
                   ("december", (december["counts"]["visits"], december["newDomains"]), (1, [])), ("month without visits", empty["counts"]["visits"], 0),
                   ("copies left in the temp folder", os.listdir(temp), []), ("profile untouched", snapshot(profile) == before, True))


def history_digest_limits(ctx):
    """digest_history.py keeps the documented sizes: 30 domains, 40 pages, 150 searches, and full counts beside them"""
    visits = [(f"https://www.google.com/search?q=term+{i:03}", f"Page {i}", "2024-03-02T00:00:00") for i in range(160)]
    visits += [(f"https://d{i:02}.example/", "same", "2024-03-03T00:00:00") for i in range(45)]
    visits.append((f"https://www.google.com/search?q={'z' * 200}", None, "2024-03-04T00:00:00"))         # pasted text, not a search
    got = data(script(ctx, "digest_history", "--profile", browser(ctx, visits=visits), "--month", "2024-03"))
    return compare(("counts", got["counts"], {"visits": 206, "distinctDomains": 46, "newDomains": 46, "searches": 160}),
                   ("lengths", [len(got[k]) for k in ("topDomains", "newDomains", "topPages", "searches")], [30, 30, 40, 150]), ("order of searches", got["searches"][:2], ["term 000", "term 001"]))


def history_digest_problems(ctx):
    """digest_history.py exits 1 with a JSON message for a missing or damaged history, a bad month or no task"""
    profile, bad = browser(ctx), browser(ctx, visits=None)
    write(bad, "History", b"this is not a database" * 100)
    temp, env = private_temp(ctx)
    rows = []
    for name, args, says in (("missing history", (ctx.home / "nowhere", "--list-months"), "no History db"), ("damaged history", (bad, "--list-months"), "database"),
                             ("bad month", (profile, "--month", "March"), "March"), ("no task", (profile,), "--list-months")):
        done = script(ctx, "digest_history", "--profile", *args, env=env)
        rows.append((name, (done["exit"], says in data(done).get("error", "")), (1, True)))
    return compare(*rows, ("copies left in the temp folder", os.listdir(temp), []))


def bookmark_profiles_are_exported(ctx):
    """merge_bookmarks.py writes one export per profile, folds identical snapshots together and reports the overlap"""
    live, copy = browser(ctx, visits=None), browser(ctx, visits=None)
    old = browser(ctx, {"roots": {"bookmark_bar": folder("Bar", mark("One", "https://one.example/", str(webkit("2020-01-01T00:00:00"))), mark("Only here", "https://old.example/", "0")),
                                  "trash": folder("T", mark("Deleted", "https://secret.example/"))}}, None)
    out = ctx.folder("out") / "new folder"
    before = snapshot(live)
    args = ["--out-dir", out, "--profile", f"live={live}", "--profile", f"old/lap=top?={old / 'Bookmarks'}", "--profile", f"backup={copy}"]
    args[5] = f"old: laptop={old / 'Bookmarks'}"                              # a file copied out of a profile is accepted too
    done = script(ctx, "merge_bookmarks", *args)
    got, files = data(done), sorted(p.name for p in out.glob("*"))
    if done["exit"] or files != ["bookmarks - live.json", "bookmarks - old_ laptop.json"]:
        return f"exit {done['exit']}, exports {files}, {done['err'][-300:]}"
    export, first = json.loads(read(out / files[0])), snapshot(out)
    script(ctx, "merge_bookmarks", *args)
    return compare(("trash exported", any("secret.example" in read(p) for p in out.glob("*")) or "secret.example" in done["out"], False),
                   ("export head", {k: v for k, v in export.items() if k != "entries"},
                    {"profile": "live", "sourcePath": str(live), "alsoFoundAs": ["backup"], "excludedRoots": ["trash"], "counts": {"total": 6, "dated": 3},
                     "span": {"oldest": "2023-06-01T00:00:00", "newest": "2024-03-01T12:30:00"}}),
                   ("export entry", export["entries"][1], {"guid": "g-Zoë", "name": "Zoë", "url": "https://two.example/ü", "folder": "bookmark_bar/Bookmarks bar/Bücher/Café 日本", "dateAdded": "2024-03-01T12:30:00"}),
                   ("totals", [got[k] for k in ("profilesRequested", "profilesRead", "incompleteProfileSet", "unionUniqueUrls", "sharedByAll", "errors")], [3, 3, False, 7, 1, {}]),
                   ("written", got["written"], {"live": str(out / files[0]), "old: laptop": str(out / files[1])}),
                   ("live summary", {k: v for k, v in got["profiles"]["live"].items() if k != "topFolders"},
                    {"total": 6, "dated": 3, "uniqueToThisProfile": 5, "oldest": "2023-06-01T00:00:00", "newest": "2024-03-01T12:30:00", "duplicateSnapshots": ["backup"]}),
                   ("top folder", got["profiles"]["live"]["topFolders"][0], ["other/Other", 3]), ("profiles", list(got["profiles"]), ["live", "old: laptop"]),
                   ("second run", {k: v[0] for k, v in snapshot(out).items()} == {k: v[0] for k, v in first.items()}, True), ("source untouched", snapshot(live) == before, True))


def bookmark_partial_set_is_refused(ctx):
    """merge_bookmarks.py exits 2 and writes nothing when one profile cannot be read, and 1 when none can"""
    live, broken = browser(ctx, visits=None), browser(ctx, visits=None)
    write(broken, "Bookmarks", '{"roots": {')
    out = ctx.folder("out") / "exports"
    done = script(ctx, "merge_bookmarks", "--out-dir", out, "--profile", f"live={live}", "--profile", f"share={ctx.home / 'gone'}", "--profile", f"bad={broken}", "--profile", "nolabel")
    got = data(done)
    none = script(ctx, "merge_bookmarks", "--profile", f"share={ctx.home / 'gone'}")
    analysis = data(script(ctx, "merge_bookmarks", "--profile", f"live={live}"))
    return compare(("exit code", done["exit"], 2), ("marked incomplete", (got["incompleteProfileSet"], got["profilesRequested"], got["profilesRead"], got["written"]), (True, 4, 1, {})),
                   ("each problem named", sorted(got["errors"]), ["bad", "nolabel", "share"]), ("reason", "no Bookmarks file" in got["errors"]["share"], True),
                   ("reason for a missing label", "LABEL=PATH" in got["errors"]["nolabel"], True), ("exports", out.exists(), False), ("told on stderr", "incomplete" in done["err"], True),
                   ("no profile at all", (none["exit"], "error" in data(none)), (1, True)), ("analysis only", (analysis["written"], analysis["unionUniqueUrls"]), ({}, 6)),
                   ("no arguments", script(ctx, "merge_bookmarks")["exit"], 2))


# ---------- GitHub stars ----------

FAKE_GH = """import json, sys
pages, log = json.load(open(sys.argv[1], encoding="utf-8")), sys.argv[2]
with open(log, "a", encoding="utf-8") as fh:
    fh.write(json.dumps(sys.argv[3:]) + "\\n")
if pages == "fail":
    sys.stderr.write("HTTP 401: Bad credentials\\n"); sys.exit(1)
if pages == "junk":
    print("<html>"); sys.exit(0)
import re
page = int(re.search(r"[?&]page=(\\d+)", " ".join(sys.argv[3:]))[1])
sys.stdout.buffer.write(json.dumps(pages[page - 1] if page <= len(pages) else [], ensure_ascii=False).encode("utf-8"))
"""
# Stands in for the gh program on every system: the script's own subprocess call still happens, only the program is swapped.
WITH_GH = """import runpy, shutil, subprocess, sys
fake, pages, log, script, *args = sys.argv[1:]
shutil.which = lambda name, *a, **k: "FAKE-GH" if name == "gh" else None
real = subprocess.run
subprocess.run = lambda cmd, *a, **k: real([sys.executable, "-I", fake, pages, log, *cmd[1:]], *a, **k)
sys.argv = [script, *args]
runpy.run_path(script, run_name="__main__")
"""


def star(name, when, text=None):
    return {"starred_at": when, "repo": {"full_name": name, "html_url": f"https://github.com/{name}", "description": text, "language": "C", "topics": None, "private": False}}


def run_stars(ctx, pages, *args, env=None, python=()):
    folder_ = ctx.folder("gh")
    write(folder_, "gh.py", FAKE_GH)
    write(folder_, "with.py", WITH_GH)
    write(folder_, "pages.json", json.dumps(pages, ensure_ascii=False))
    done = ctx.run([sys.executable, "-I", *python, folder_ / "with.py", folder_ / "gh.py", folder_ / "pages.json", folder_ / "log", ctx.root / SCRIPTS["collect_stars"], *args], folder_, env=env)
    done["calls"] = [json.loads(line) for line in read(folder_ / "log").splitlines()] if (folder_ / "log").exists() else []
    return done


def stars_are_collected(ctx):
    """collect_stars.py reads all pages of stars, sorts them by date and keeps only those after the mark"""
    pages = [[star(f"o/r{i}", f"2024-01-{i % 28 + 1:02}T00:00:00Z") for i in range(100)], [star("o/last", "2024-03-01T00:00:00Z", "newest"), star("o/mark", "2024-02-01T00:00:00Z")]]
    done = run_stars(ctx, pages)
    got = data(done)
    some = data(run_stars(ctx, pages, "--since", "2024-02-01T00:00:00Z"))
    again = data(run_stars(ctx, pages, "--since", some["newestIngestable"]))
    call = done["calls"][0] if done["calls"] else []
    return compare(("exit code", done["exit"], 0), ("counts", got["counts"], {"scanned": 102, "sinceMark": 102}), ("newest", got["newestIngestable"], "2024-03-01T00:00:00Z"),
                   ("order", [s["starredAt"] for s in got["stars"]] == sorted(s["starredAt"] for s in got["stars"]), True),
                   ("entry", got["stars"][-1], {"repo": "o/last", "url": "https://github.com/o/last", "description": "newest", "language": "C", "topics": [], "starredAt": "2024-03-01T00:00:00Z"}),
                   ("pages asked for", len(done["calls"]), 2), ("star dates asked for", "Accept: application/vnd.github.star+json" in call and "api" in call, True),
                   ("page size", "per_page=100" in " ".join(call), True), ("after the mark", ([s["repo"] for s in some["stars"]], some["counts"], some["since"]), (["o/last"], {"scanned": 102, "sinceMark": 1}, "2024-02-01T00:00:00Z")),
                   ("run again", (again["stars"], again["newestIngestable"]), ([], None)))


def stars_problems(ctx):
    """collect_stars.py exits 1 with a JSON message when gh is missing, refuses or answers nonsense, and handles no stars"""
    empty = ctx.folder("empty")
    missing = script(ctx, "collect_stars", cwd=empty, env={"PATH": str(empty)})
    refused, junk, none = run_stars(ctx, "fail"), run_stars(ctx, "junk"), run_stars(ctx, [])
    full = run_stars(ctx, [[star(f"o/r{i}", "2024-01-01T00:00:00Z") for i in range(100)]])
    return compare(("gh missing", (missing["exit"], data(missing).get("error")), (1, "gh CLI not found on PATH")),
                   ("gh refuses", (refused["exit"], data(refused).get("error")), (1, "HTTP 401: Bad credentials")), ("nonsense", (junk["exit"], "error" in data(junk)), (1, True)),
                   ("no stars", (none["exit"], data(none)["counts"], data(none)["newestIngestable"]), (0, {"scanned": 0, "sinceMark": 0}, None)),
                   ("exactly one full page", (full["exit"], data(full)["counts"]["scanned"]), (0, 100)))


# ---------- Claude Code transcripts ----------

def session_file(folder_, name, hours_old, records):
    lines = [r if isinstance(r, str) else json.dumps(r, ensure_ascii=False) for r in records]
    path = write(folder_, name, "\n".join(lines) + "\n")
    stamp = int(dt.datetime.now().timestamp() - hours_old * 3600)
    os.utime(path, (stamp, stamp))
    return stamp


def said(text, **more):
    return {"type": "user", "timestamp": "2024-01-01T00:00:00Z", "cwd": "/work/x", "message": {"role": "user", "content": text}, **more}


def local(stamp):
    return dt.datetime.fromtimestamp(stamp).isoformat()


def transcripts_are_collected(ctx):
    """collect_transcripts.py lists settled sessions with title, first words, folder and times, oldest first"""
    projects = ctx.folder("projects")
    new = session_file(projects, "-work-x/new.jsonl", 60, [
        {"type": "summary"}, "", "{broken", {"type": "assistant", "message": {"content": "Claude speaking"}}, said("<command-name>/clear</command-name>"), said([{"type": "tool_result", "content": "no"}]),
        said([{"type": "text", "text": "  Plan the\n garden "}, {"type": "image"}, "loose text"]), said("And a second question"), *[{"type": "assistant", "message": {"content": "x"}}] * 300, {"type": "ai-title", "aiTitle": "Garden ü"}])
    old = session_file(projects, "-work-x/deep/sub/old.jsonl", 200, [said("y" * 400, cwd=None)])
    session_file(projects, "-work-x/fresh.jsonl", 44, [said("still going")])
    blank = session_file(projects, "plain/blank.jsonl", 100, ["{}"])
    write(projects, "plain/notes.txt", "not a session")
    before = snapshot(projects)
    done = script(ctx, "collect_transcripts", "--projects-dir", projects)
    got = data(done)
    path = projects / "-work-x" / "new.jsonl"
    return compare(("exit code", done["exit"], 0), ("counts", got["counts"], {"scanned": 4, "before_mark": 0, "unsettled": 1, "candidates": 3, "human": 2, "dispatch": 0, "unknown": 1}),
                   ("order", [c["sessionId"] for c in got["candidates"]], ["old", "blank", "new"]), ("settle time", got["settleHours"], 48), ("newest", got["newestIngestable"], local(new)),
                   ("session", got["candidates"][2], {"sessionId": "new", "title": "Garden ü", "opening": "Plan the garden", "authorship": "human", "project": "/work/x", "path": str(path),
                                                      "sizeBytes": path.stat().st_size, "firstActivity": "2024-01-01T00:00:00Z", "lastActivity": local(new)}),
                   ("long opening", got["candidates"][0]["opening"], "y" * 300), ("folder without cwd", got["candidates"][0]["project"], "sub"),
                   ("blank session", [got["candidates"][1][k] for k in ("title", "opening", "firstActivity", "authorship", "lastActivity")], [None, None, None, "unknown", local(blank)]),
                   ("old time", got["candidates"][0]["lastActivity"], local(old)), ("files untouched", snapshot(projects) == before, True))


def transcripts_marks(ctx):
    """collect_transcripts.py respects --since and --settle-hours, comes back empty when run again, and finds the default folder"""
    user = ctx.folder("user")
    projects = user / ".claude" / "projects"
    old, middle, fresh = (session_file(projects, f"p/{n}.jsonl", h, [said(n)]) for n, h in (("old", 200), ("middle", 60), ("fresh", 10)))
    env = {"HOME": str(user), "USERPROFILE": str(user)}
    some = data(script(ctx, "collect_transcripts", "--since", local(old), env=env))
    again = data(script(ctx, "collect_transcripts", "--since", some["newestIngestable"], env=env))
    all_ = data(script(ctx, "collect_transcripts", "--settle-hours", "0", "--since", local(old), env=env))
    missing = script(ctx, "collect_transcripts", "--projects-dir", user / "none")
    names = lambda result: [c["sessionId"] for c in result["candidates"]]
    return compare(("after the mark", (names(some), some["counts"]["before_mark"], some["counts"]["unsettled"]), (["middle"], 1, 1)), ("mark repeated", some["since"], local(old)),
                   ("run again", (names(again), again["newestIngestable"], again["counts"]["unsettled"]), ([], None, 1)), ("no settling time", (names(all_), all_["settleHours"]), (["middle", "fresh"], 0)),
                   ("missing folder", (missing["exit"], data(missing)["candidates"], "no such dir" in data(missing)["error"]), (1, [], True)))


def transcripts_authorship(ctx):
    """collect_transcripts.py tells prompts written by a person from ones Claude sent to its subagents"""
    dispatch = ["You are a careful reviewer.", "PROJECT CONTEXT: a hub", "=== Shared contract ===", "Base directory for this skill: /x", "Research task: find", "Please note. You are the tester",
                "Work only inside this directory", "Context (established facts)", "A session-scoped Stop hook is now active", "Read-only sweep of x", "Validate the Claude Code plugin at x",
                "Answer concisely from current Claude Code documentation", "You MUST use this before any creative work"]
    human = ["Can you help me with my garden?", "What are you up to", "x" * 150 + " you are here", "yours truly"]
    projects = ctx.folder("projects")
    for number, text in enumerate(dispatch + human):
        session_file(projects, f"p/{number:02}.jsonl", 100, [said(text)])
    got = data(script(ctx, "collect_transcripts", "--projects-dir", projects))
    kinds = {c["sessionId"]: c["authorship"] for c in got["candidates"]}
    want = {f"{n:02}": "dispatch" if n < len(dispatch) else "human" for n in range(len(dispatch + human))}
    return compare(("authorship", sorted(kinds.items()), sorted(want.items())), ("counts", (got["counts"]["dispatch"], got["counts"]["human"]), (len(dispatch), len(human))))


def collectors_write_only_json(ctx):
    """The collectors never write into the hub or the working folder, and take the marks a sync state file holds"""
    work, projects = ctx.folder("hub"), ctx.folder("projects")
    write(work, "raw/a.txt")
    before = snapshot(work)
    runs = [script(ctx, "collect_browser", "--profile", browser(ctx), "--since", "2026-08-18T00:59:43", cwd=work),
            script(ctx, "collect_transcripts", "--projects-dir", projects, "--since", "2026-08-18T00:59:43", cwd=work),
            script(ctx, "digest_history", "--profile", browser(ctx), "--list-months", cwd=work), script(ctx, "merge_bookmarks", "--profile", f"a={browser(ctx)}", cwd=work)]
    for done in runs:
        if done["exit"] or done["err"].strip():
            return f"exit {done['exit']}: {done['err'][-400:]}"
        data(done)
    return compare(("working folder", snapshot(work) == before, True))


# ---------- contact log ----------

ROWS = {
    "rows-mail.jsonl": [
        {"ts": "2025-03-14T13:30:00Z", "from": j("Ann Lee <ann", AT, "corp.io>"), "to": [j("me", AT, "corp.io"), "Bob Roy"], "cc": ["Bob Roy", "Cy"], "type": "email", "status": "sent",
         "summary": "plan the kickoff", "source": "raw/mail|a.eml"},
        {"ts": "2025-03-14", "from": "Me Myself", "to": ["Me Myself", "Ann Lee"], "type": "calendar-invite", "summary": "kickoff", "dedupe_key": "meeting:kickoff", "status": "scheduled-unconfirmed"},
        {"ts": "2025-02-28T23:30:00-05:00", "from": j("stranger", AT, "x.io"), "to": ["+1 555"], "type": "text", "summary": "déjà vu", "notes": "private note"}],
    "rows-calls.jsonl": [
        {"ts": "2025-03-14T10:00:00-04:00", "ts_approx": True, "from": "Me Myself", "to": ["Me Myself", "Ann Lee"], "cc": ["Me Myself"], "type": "teams-meeting", "status": "held", "summary": "kickoff meeting",
         "dedupe_key": "meeting:kickoff", "source": "raw/" + "s" * 80},
        {"ts": "2025-03-15T08:00:00", "from": "Bob Roy", "to": [], "type": "carrier-pigeon", "summary": "coo"},
        {"ts": "2025-03-16", "from": "Bob Roy", "to": ["Cy"], "type": "voicemail", "summary": "drop me"}]}
CONFIG = {"owner": "Me", "people": {"me myself": "Me", j("me", AT, "corp"): "Me", "ann lee": "Ann"}, "utcOffsetHours": -5, "kinds": {"kickoff meeting": "planning"}, "kindLabels": {"planning": "Planning session"},
          "drop": ["calls2"]}


def contact_build(ctx, rows=ROWS, config=CONFIG, header="# Log\n\nKnown gaps: none\n\n", newline="\n"):
    build = ctx.folder("build")
    for name, items in rows.items():
        write(build, name, "\n".join(json.dumps(r, ensure_ascii=False) for r in items) + "\n", newline)
    if config is not None:
        write(build, "log-config.json", json.dumps(config))
    if header is not None:
        write(build, "log-header.md", header)
    return build


def contact_log(ctx, *args, name="communication-log", **kwargs):
    """(result, page text, csv rows) of one merge."""
    build = contact_build(ctx, *args, **kwargs)
    before, out = snapshot(build), ctx.folder("out") / "written layer"
    done = script(ctx, "merge_contact_log", build, out)
    if done["exit"]:
        raise AssertionError(f"exit {done['exit']}: {done['err'][-500:]}")
    if snapshot(build) != before or sorted(p.name for p in out.glob("*")) != [f"{name}.csv", f"{name}.md"]:
        raise AssertionError(f"build folder changed or wrong files written: {[p.name for p in out.glob('*')]}")
    return done, read(out / f"{name}.md"), list(csv.reader(io.StringIO((out / f"{name}.csv").read_bytes().decode("utf-8-sig"), newline="")))


def contact_log_page(ctx):
    """merge_contact_log.py renders the page: one row per contact in local time, short names, no addresses, months and counts"""
    page = """# Log

Known gaps: none

**Rows by type:** Text 1, carrier-pigeon 1, Teams meeting 1, Email 1 (total 4)


## February 2025

| Date | Time | Type | From → To | Summary | Status | Source |
|---|---|---|---|---|---|---|
| 02-28 | 23:30 UTC-5 | Text | (unnamed: add to people) → (unnamed: add to people) | déjà vu |  | `` |

## March 2025

| Date | Time | Type | From → To | Summary | Status | Source |
|---|---|---|---|---|---|---|
| 03-14 | 08:30 UTC-5 | Email | Ann → Me, Bob Roy, cc Cy | plan the kickoff | sent | `raw/mail/a.eml` |
| 03-14 | ~09:00 UTC-5 | Planning session | Me → Ann | kickoff meeting | held | `raw/SSS…` |
| 03-15 | 08:00 | carrier-pigeon | Bob Roy → — | coo |  | `` |
""".replace("SSS", "s" * 63)
    for newline in ("\n", "\r\n"):
        done, got, _ = contact_log(ctx, newline=newline)
        lines = lambda text: [line if not line.startswith("**Rows") else sorted(re.findall(r"[\w -]+ \d+", line)) for line in text.splitlines()]
        problem = compare(("printed", data(done), {"rows": 4, "byType": {"Text": 1, "Email": 1, "Teams meeting": 1, "carrier-pigeon": 1}}),
                          *[(f"page line {n}", a, b) for n, (a, b) in enumerate(zip(lines(got), lines(page)), 1)], ("page length", len(lines(got)), len(lines(page))))
        if problem:
            return problem


def contact_log_csv(ctx):
    """merge_contact_log.py writes a CSV that Excel opens, with full addresses, notes and every column"""
    build = contact_build(ctx)
    out = ctx.folder("out")
    script(ctx, "merge_contact_log", build, out)
    raw = (out / "communication-log.csv").read_bytes()
    rows = list(csv.reader(io.StringIO(raw.decode("utf-8-sig"), newline="")))
    script(ctx, "merge_contact_log", build, out)
    return compare(("byte-order mark", raw[:3], b"\xef\xbb\xbf"), ("doubled line ends", b"\r\r\n" in raw, False),
                   ("columns", rows[0], ["date", "time", "type", "kind", "status", "from", "to", "cc", "summary", "source", "notes"]),
                   ("first row", rows[1], ["2025-02-28", "23:30 UTC-5", "Text", "", "", j("stranger", AT, "x.io"), "+1 555", "", "déjà vu", "", "private note"]),
                   ("second row", rows[2], ["2025-03-14", "08:30 UTC-5", "Email", "", "sent", j("Ann Lee <ann", AT, "corp.io>"), j("me", AT, "corp.io; Bob Roy"), "Bob Roy; Cy", "plan the kickoff", "raw/mail|a.eml", ""]),
                   ("meeting", rows[3][2:4] + rows[3][9:10], ["Teams meeting", "planning", "raw/" + "s" * 80]), ("rows", len(rows), 5),
                   ("second run gives the same file", (out / "communication-log.csv").read_bytes() == raw, True))


def contact_log_best_evidence(ctx):
    """merge_contact_log.py keeps the best-evidenced row of a contact: recording or meeting, then notes, then invite"""
    order = [["meeting-in-person", "training-session"], ["teams-meeting", "phone-call"], ["notes-from-memory"],
             ["email", "text", "teams-chat", "voicemail", "document-delivered", "invoice-payment"], ["calendar-invite"], ["auto-reply", "bounce"]]
    rows = []
    for level, types in enumerate(order[:-1]):
        for weaker in order[level + 1]:
            for best in types:
                for pair in ((best, weaker), (weaker, best)):
                    key = f"{best}/{weaker}/{pair[0] == best}"
                    rows += [{"ts": "2025-01-01", "type": t, "from": "Ann", "summary": f"{key}={t}", "dedupe_key": key} for t in pair]
    rows += [{"ts": "2025-01-01", "type": "email", "from": "Ann", "summary": f"tie={n}", "dedupe_key": "tie"} for n in ("first", "second")]
    _, _, table = contact_log(ctx, {"rows-a.jsonl": rows}, None, None)
    wrong = [r[8] for r in table[1:] if r[8].split("=")[1] != r[8].split("/")[0] and r[8] != "tie=first"]
    own = [{"ts": "2025-01-01", "type": t, "from": "Ann", "summary": t, "dedupe_key": "k"} for t in ("meeting-in-person", "calendar-invite")]
    _, _, ranked = contact_log(ctx, {"rows-a.jsonl": own}, {"rank": {"calendar-invite": 9}, "outName": "with ann"}, None, name="with ann")
    return compare(("weaker row kept", wrong[:4], []), ("own rank", [r[8] for r in ranked[1:]], ["calendar-invite"]))


def contact_log_options(ctx):
    """merge_contact_log.py works without header, config or rows, honours drop and own row ids, and sorts rows without a time last"""
    rows = [{"ts": "2025-01-01", "type": "email", "from": "Ann", "summary": "no time", "source": "q" * 70}, {"ts": "2025-01-01T09:00:00+00:00", "type": "phone-call", "from": "Ann", "to": ["Bob"], "summary": "nine", "ts_approx": True},
            {"ts": "2025-01-01T08:00:00Z", "type": "bounce", "from": "Ann", "summary": "eight", "_id": "own"}, {"ts": "2025-01-01T07:00:00Z", "type": "bounce", "from": "Ann", "summary": "seven"}]
    _, page, table = contact_log(ctx, {"rows-x.jsonl": rows}, {"drop": ["x3"]}, None)
    _, _, fewer = contact_log(ctx, {"rows-x.jsonl": rows}, {"drop": ["own"], "utcOffsetHours": 5.5}, None)
    done, empty, _ = contact_log(ctx, {}, None, None)
    note = [{"ts": "2025-01-01", "type": "text", "from": "Me", "to": ["Me"], "summary": "to myself"}]
    _, own, _ = contact_log(ctx, {"rows-x.jsonl": note}, {"owner": "Me"}, None)
    return compare(("note to oneself", "Me → Me | to myself" in own, True), ("source of 70 characters", f"`{'q' * 70}`" in page, True), ("default title", page.splitlines()[0], "# Contact log"), ("order", [r[8] for r in table[1:]], ["eight", "nine", "no time"]), ("times", [r[1] for r in table[1:]], ["08:00 UTC+0", "~09:00 UTC+0", ""]),
                   ("own id dropped, half-hour offset", [(r[8], r[1]) for r in fewer[1:]], [("seven", "12:30 UTC+5.5"), ("nine", "~14:30 UTC+5.5"), ("no time", "")]),
                   ("no rows", (data(done), "(total 0)" in empty), ({"rows": 0, "byType": {}}, True)))


def contact_log_labels(ctx):
    """merge_contact_log.py has a readable label for every contact type the skill lists"""
    schema = re.search(r'"type": "([^"]+)"', read(ctx.root / "skills/build-contact-log/SKILL.md"))
    types = [t.strip() for t in schema[1].split("|")]
    labels = {"email": "Email", "text": "Text", "teams-meeting": "Teams meeting", "teams-chat": "Teams chat", "calendar-invite": "Calendar invite", "meeting-in-person": "In person",
              "training-session": "Training session", "phone-call": "Phone call", "voicemail": "Voicemail", "notes-from-memory": "Notes (from memory)", "document-delivered": "Document",
              "invoice-payment": "Invoice/payment", "auto-reply": "Auto-reply", "bounce": "Bounce"}
    _, page, table = contact_log(ctx, {"rows-a.jsonl": [{"ts": "2025-01-01", "type": t, "from": "Ann", "summary": t} for t in types]}, None, None)
    return compare(("types in the skill", sorted(types), sorted(labels)), ("labels", {r[8]: r[2] for r in table[1:]}, labels), ("label on the page", "| Notes (from memory) | Ann → — |" in page, True))


def contact_log_time_zones(ctx):
    """merge_contact_log.py converts to a named time zone with summer time, or says what to set when the zone is unknown"""
    rows = {"rows-a.jsonl": [{"ts": f"2025-{m}-15T03:30:00Z", "type": "email", "from": "Ann", "summary": m} for m in ("01", "07")]}
    out = ctx.folder("out")
    unknown = script(ctx, "merge_contact_log", contact_build(ctx, rows, {"timezone": "Mars/Olympus"}), out)
    _, _, fallback = contact_log(ctx, rows, {"timezone": "Mars/Olympus", "utcOffsetHours": -5})
    first = compare(("unknown zone", (unknown["exit"], "tzdata" in unknown["err"], "utcOffsetHours" in unknown["err"], "Traceback" in unknown["err"], os.listdir(out)), (1, True, True, False, [])),
                    ("unknown zone with an offset", [r[:2] for r in fallback[1:]], [["2025-01-14", "22:30 UTC-5"], ["2025-07-14", "22:30 UTC-5"]]))
    try:
        from zoneinfo import ZoneInfo
        ZoneInfo("America/New_York")
    except Exception:
        return first                                                              # no time zone data on this machine (usual on Windows)
    _, _, table = contact_log(ctx, rows, {"timezone": "America/New_York", "utcOffsetHours": 3})
    return first or compare(("New York", [r[:2] for r in table[1:]], [["2025-01-14", "22:30 EST"], ["2025-07-14", "23:30 EDT"]]))


def contact_log_bad_input(ctx):
    """merge_contact_log.py names incomplete rows and wrong usage, and then writes nothing"""
    good = {"ts": "2025-01-01", "type": "email", "from": "Ann", "summary": ""}                 # an empty summary is allowed
    rows = [good, *[{k: v for k, v in good.items() if k != gone} for gone in ("ts", "type", "from", "summary")]]
    out = ctx.folder("out")
    done = script(ctx, "merge_contact_log", contact_build(ctx, {"rows-b.jsonl": rows}, None, None), out)
    usage = script(ctx, "merge_contact_log", out)
    return compare(("incomplete rows", (done["exit"], "['b1', 'b2', 'b3', 'b4']" in done["err"], os.listdir(out)), (1, True, [])), ("usage", (usage["exit"], "usage:" in usage["err"]), (1, True)))


# ---------- recordings ----------

def turns_with_speakers(ctx):
    """turns.py joins words into one paragraph per speaker turn, with the start time and the header line"""
    folder_ = ctx.folder("rec ü")
    words = [[0.0, 0.5, " Hello", "Ann"], [0.5, 1.0, " there.", "Ann"], [61.9, 62.0, " Où?", "Zoë"], [3725.2, 3726, " Late", "Ann"], [7199, 7199.5, " End", "Zoë"]]
    src = write(folder_, "words.jsonl", "\n".join(json.dumps(w) for w in words) + "\n\n", "\r\n")
    out = folder_ / "call - transcript.md"
    done = script(ctx, "turns", src, out, "--header", "Machine transcript of raw/a.m4a; model large-v3")
    want = "*Machine transcript of raw/a.m4a; model large-v3*\n\n[0:00:00] **Ann:** Hello there.\n\n[0:01:01] **Zoë:** Où?\n\n[1:02:05] **Ann:** Late\n\n[1:59:59] **Zoë:** End\n"
    return compare(("result", (done["exit"], done["out"].strip()), (0, "4 turns")), ("transcript", read(out).replace("\r\n", "\n"), want))


def turns_without_speakers(ctx):
    """turns.py turns plain segments into timed paragraphs, copes with an empty file and demands a header"""
    folder_ = ctx.folder("rec")
    src = write(folder_, "asr.jsonl", "".join(json.dumps({"start": s, "end": s + 1, "text": t, "words": []}) + "\n" for s, t in ((0, " One. "), (59.99, " Two."), (36000, " Ten."))))
    done = script(ctx, "turns", src, folder_ / "o.md", "--header", "speakers not labelled")
    empty = script(ctx, "turns", write(folder_, "empty.jsonl"), folder_ / "e.md", "--header", "h")
    return compare(("result", (done["exit"], done["out"].strip()), (0, "3 turns")),
                   ("transcript", read(folder_ / "o.md").replace("\r\n", "\n"), "*speakers not labelled*\n\n[0:00:00] One.\n\n[0:00:59] Two.\n\n[10:00:00] Ten.\n"),
                   ("empty input", (empty["exit"], empty["out"].strip()), (0, "0 turns")), ("no header", script(ctx, "turns", src, folder_ / "x.md")["exit"], 2))


# Stand-ins for the heavy packages. They hold just enough behaviour for the two scripts.
FAKES = {
    "faster_whisper.py": '''import json, os
class Row:
    def __init__(self, **k): self.__dict__.update(k)
class WhisperModel:
    def __init__(self, model, **k): self.seen = {"model": model, **k}
    def transcribe(self, src, **k):
        json.dump({**self.seen, "src": src, **k}, open(os.environ["LAB_SEEN"], "w"))
        word = lambda a, b, t: Row(start=a, end=b, word=t, probability=0.5)
        return iter([Row(start=0.0, end=1.0, text=" H\\u00e9 ho", words=[word(0.0, 0.5, " H\\u00e9"), word(0.5, 1.0, " ho")]), Row(start=2.0, end=3.0, text=" Two", words=[word(2.0, 3.0, " Two")])]), Row(duration=3.0)
def decode_audio(src, sampling_rate):
    from numpy import Arr
    level = [float(x) for x in open(src).read().split()]        # one loudness per half second
    return Arr(v for v in level for _ in range(sampling_rate // 2))
''',
    "numpy.py": '''import json, math
class Arr(list):
    def each(self, f, o=None): return Arr(f(a, b) for a, b in zip(self, o)) if isinstance(o, list) else Arr(f(a, o) for a in self)
    def __getitem__(self, k):
        if isinstance(k, slice): return Arr(list.__getitem__(self, k))
        if isinstance(k, list): return Arr(v for v, keep in zip(self, k) if keep)
        return list.__getitem__(self, k)
    def __setitem__(self, k, v):
        if isinstance(k, slice):
            for i in range(*k.indices(len(self))): list.__setitem__(self, i, v)
        else: list.__setitem__(self, k, v)
    def __eq__(self, o): return self.each(lambda a, b: a == b, o)
    __hash__ = None
    def __pow__(self, o): return self.each(lambda a, b: a ** b, o)
    def __add__(self, o): return self.each(lambda a, b: a + b, o)
    def __sub__(self, o): return self.each(lambda a, b: a - b, o)
    def __itruediv__(self, o): return self
    def copy(self): return Arr(self)
    def tolist(self): return list(self)
    def argmax(self): return max(range(len(self)), key=lambda i: self[i])
def zeros(n, kind=None): return Arr([False] * n)
def array(v): return Arr(v)
def stack(v): return list(v)
def concatenate(v): return Arr(x for part in v for x in part)
def mean(v): return sum(v) / len(v)
def median(v): v = sorted(v); return (v[(len(v) - 1) // 2] + v[len(v) // 2]) / 2
def bincount(v, minlength=0): return Arr(sum(1 for x in v if x == k) for k in range(max(minlength, max(v) + 1)))
def argmax(v): return Arr(v).argmax()
def argmin(v): return min(range(len(v)), key=lambda i: v[i])
def abs(v): return Arr(-x if x < 0 else x for x in v)
sqrt, log10 = math.sqrt, math.log10
class linalg: norm = staticmethod(lambda *a, **k: 1)
def savez(path, **k): json.dump(k, open(path, "w"))
def load(path): return {k: Arr(v) for k, v in json.load(open(path)).items()}
''',
    "torch.py": '''import contextlib
no_grad = contextlib.nullcontext
def tensor(v): return v
''',
    "speechbrain/__init__.py": "", "speechbrain/inference/__init__.py": "", "speechbrain/utils/__init__.py": "",
    "speechbrain/inference/speaker.py": '''import numpy
class Out:
    def __init__(self, v): self.v = v
    def squeeze(self, n): return self
    def numpy(self): return numpy.Arr(self.v)
class EncoderClassifier:
    @classmethod
    def from_hparams(cls, *a, **k): print("MODEL LOADED"); return cls()
    def encode_batch(self, chunks): return Out([numpy.median(c) for c in chunks])
''',
    "speechbrain/utils/fetching.py": "class LocalStrategy: COPY = 1\n",
    "sklearn/__init__.py": "",
    "sklearn/cluster.py": '''import numpy
class AgglomerativeClustering:
    def __init__(self, *a, **k): pass
    def fit_predict(self, E): first = E[0]; return numpy.Arr(0 if x == first else 1 for x in E)
''',
    "sklearn/mixture.py": '''import numpy
class GaussianMixture:
    def __init__(self, *a, **k): pass
    def fit_predict(self, E): print("SECOND METHOD"); first = E[0]; return numpy.Arr(0 if x == first else 1 for x in E)
'''}
WITH_FAKES = "import runpy, sys\nsys.path.insert(0, sys.argv[1])\nsys.argv = sys.argv[2:]\nrunpy.run_path(sys.argv[0], run_name='__main__')\n"


def with_fakes(ctx, name, *args):
    folder_ = ctx.folder("fakes")
    for file, text in FAKES.items():
        write(folder_, file, text)
    start = write(ctx.folder("start"), "with.py", WITH_FAKES)
    done = ctx.run([sys.executable, "-I", start, folder_, ctx.root / SCRIPTS[name], *args], folder_, env={"LAB_SEEN": str(folder_ / "seen.json")})
    done["seen"] = json.loads(read(folder_ / "seen.json")) if (folder_ / "seen.json").exists() else None
    return done


def transcribe_with_stand_in(ctx):
    """transcribe.py passes model, language and device on and writes one JSON line per segment with word times"""
    out = ctx.folder("rec") / "asr.jsonl"
    done = with_fakes(ctx, "transcribe", "call one.m4a", out)
    lines = [json.loads(line) for line in read(out).splitlines()]
    slow = with_fakes(ctx, "transcribe", "a.mp4", out, "--cpu", "--model", "medium", "--language", "de")
    turned = script(ctx, "turns", out, out.parent / "t.md", "--header", "h")
    keys = ("src", "model", "device", "compute_type", "language", "word_timestamps", "vad_filter", "condition_on_previous_text")
    return compare(("exit code", (done["exit"], done["err"][-300:]), (0, "")), ("said", done["out"].split(), ["duration", "3.0", "done"]),
                   ("first line", lines[0], {"start": 0.0, "end": 1.0, "text": " Hé ho", "words": [[0.0, 0.5, " Hé", 0.5], [0.5, 1.0, " ho", 0.5]]}), ("lines", len(lines), 2),
                   ("defaults", [done["seen"][k] for k in keys], ["call one.m4a", "large-v3", "cuda", "float16", "en", True, True, False]),
                   ("options", [slow["seen"][k] for k in keys[:5]], ["a.mp4", "medium", "cpu", "int8", "de"]), ("turns reads it", turned["out"].strip(), "2 turns"))


def diarize_with_stand_in(ctx):
    """diarize.py gives the louder voice the --near name, says when its two cues disagree, and reuses its cache"""
    work = ctx.folder("rec")
    # Two voices, 10 half seconds each: the second is louder. One second of noise in the first voice must be smoothed away.
    audio = write(work, "a.txt", " ".join(["0.1"] * 4 + ["0.9"] * 2 + ["0.1"] * 4 + ["0.9"] * 10))
    asr = write(work, "asr.jsonl", "".join(json.dumps({"start": s, "end": s + 5, "text": "x", "words": [[s, s + 2, " a", 1], [s + 2, s + 3, " ü", 1]]}) + "\n" for s in (0, 5)))
    args = [audio, asr, work / "w.jsonl", "--near", "Zoë", "--far", "Bob", "--work", work]
    done = with_fakes(ctx, "diarize", *args)
    if done["exit"]:
        return done["err"][-600:]
    cue = next(json.loads(line) for line in done["out"].splitlines() if line.startswith("{"))
    rows = [json.loads(line) for line in read(work / "w.jsonl").splitlines()]
    again = with_fakes(ctx, "diarize", *args)
    louder_first = with_fakes(ctx, "diarize", write(work, "b.txt", " ".join(["0.9"] * 10 + ["0.1"] * 10)), asr, work / "v.jsonl", "--near", "Zoë", "--far", "Bob", "--work", ctx.folder("rec"))
    turned = script(ctx, "turns", work / "w.jsonl", work / "t.md", "--header", "h")
    long = write(work, "long.jsonl", json.dumps({"start": 0, "end": 20, "text": "x", "words": [[0, 20, " a", 1]]}) + "\n")
    rare = with_fakes(ctx, "diarize", write(work, "c.txt", " ".join(["0.1"] * 36 + ["0.9"] * 4)), long, work / "u.jsonl", "--near", "Zoë", "--far", "Bob", "--work", ctx.folder("rec"))
    return compare(("second method for a lopsided split only", ("SECOND METHOD" in done["out"], "SECOND METHOD" in rare["out"]), (False, True)), ("speakers", rows, [[0, 2, " a", "Bob"], [2, 3, " ü", "Bob"], [5, 7, " a", "Zoë"], [7, 8, " ü", "Zoë"]]), ("cue report", (cue["cues_agree"], cue["first_window_cluster"], cue["near_cluster(louder)"]), (False, 0, 1)),
                   ("cues agree when the near voice starts", '"cues_agree": true' in louder_first["out"], True), ("near voice first", [json.loads(x)[3] for x in read(work / "v.jsonl").splitlines()], ["Zoë", "Zoë", "Bob", "Bob"]),
                   ("model loaded, then taken from the cache", ("MODEL LOADED" in done["out"], "MODEL LOADED" in again["out"], again["exit"]), (True, False, 0)),
                   ("files in the work folder", [n for n in ("emb.npz", "w.jsonl.windows.json") if not (work / n).exists()], []), ("turns reads it", turned["out"].strip(), "2 turns"))


def recording_scripts_check_arguments(ctx):
    """transcribe.py explains its options without the heavy packages, and a missing package or name is said clearly"""
    helped, short = script(ctx, "transcribe", "--help"), script(ctx, "transcribe", "only.wav")
    lone = with_fakes(ctx, "diarize", "a", "b", "c", "--near", "Ann")
    rows = [("help", (helped["exit"], [o for o in ("--model", "--cpu", "--language") if o not in helped["out"]]), (0, [])), ("missing output", short["exit"], 2),
            ("diarize without --far", (lone["exit"], "--far" in lone["err"]), (2, True))]
    out = ctx.folder("rec") / "never.jsonl"
    if ctx.run([sys.executable, "-I", "-c", "import faster_whisper"], ctx.home)["exit"]:
        done = script(ctx, "transcribe", "a.wav", out, "--cpu")
        rows.append(("package missing", (done["exit"], "faster_whisper" in done["err"], out.exists()), (1, True, False)))
    return compare(*rows)


# ---------- the skills and documents as shipped ----------

def recording_steps_fit_together(ctx):
    """The commands in transcribe-recording feed each other: each script gets the right number of files, and reads what the step before wrote"""
    text = read(ctx.root / "skills/transcribe-recording/SKILL.md")
    files = {}
    for span in code_spans(text):
        match = re.match(r'python -I "<this skill>/scripts/(\w+)\.py" (.+)$', span)
        if match:
            plain = re.sub(r'--(?:near|far|work|header|model|language) (?:"[^"]*"|\S+)|--cpu', "", match[2])
            files[match[1]] = [a or b for a, b in re.findall(r'"([^"]*)"|(\S+)', plain)]
    first = compare(("files per script", {k: len(v) for k, v in files.items()}, {"transcribe": 2, "diarize": 3, "turns": 2}))
    return first or compare(("diarize reads the transcript", files["diarize"][:2], files["transcribe"]), ("turns reads the labelled words", files["turns"][0], files["diarize"][2]),
                            ("way without speaker labels", bool(re.search(r"Pass `<work>/asr\.jsonl` instead", text)), True), ("transcript goes to the extractions", files["turns"][1].startswith("<extractions>/"), True))


def automation_calls_real_commands(ctx):
    """The git hooks and the automatic checks on GitHub call scripts and options that exist, on Windows too"""
    options = options_of(ctx)["privacy_scan"]
    calls = [ctx.root / ".githooks/pre-commit", ctx.root / ".githooks/pre-push", *sorted((ctx.root / ".github/workflows").glob("*.yml"))]
    for path in calls:
        for line in read(path).splitlines():
            match = re.search(r"([\w/]+\.py)\"? (--\S+)", line)
            if match and not line.lstrip().startswith("#") and ("scripts/dev/privacy_scan.py" not in match[1] or match[2] not in options):
                return f"{path.name} calls {match[0]}, which does not exist"
    tests, readme = read(ctx.root / ".github/workflows/tests.yml"), read(ctx.root / "README.md")
    return compare(("hook modes", ("--staged" in read(calls[0]), "--all" in read(calls[1])), (True, True)), ("tests run on Windows and Linux", "windows-latest" in tests and "ubuntu-latest" in tests, True),
                   ("test command", "-m unittest discover -s tests" in tests and "python -I -m unittest discover -s tests" in readme and any((ctx.root / "tests").glob("test_*.py")), True))


def shared_conventions_agree(ctx):
    """File names, limits and windows that several skills mention are the same everywhere"""
    skills = {k: re.sub(r"\s+", " ", v) for k, v in skill_texts(ctx).items()}
    dated = "`YYYY-MM-DD - "
    return compare(("dated file names", [n for n in ("setup-hub", "add-new-resource", "query-the-hub", "sync-ecosystem-data") if dated not in skills[n] and dated.strip("`") not in skills[n]], []),
                   ("undated file names", [n for n in ("setup-hub", "add-new-resource") if "`undated - " not in skills[n]], []), ("size limit of the rules file", "under 100 lines" in skills["setup-hub"], True),
                   ("first sync window", len(re.findall(r"trailing seven days", skills["sync-ecosystem-data"])), 2), ("lint is a closing check", [n for n in ("weave-into-hub", "tend-the-hub") if "`hub.py lint" not in skills[n]], []),
                   ("raw manifest before and after", "raw-before.json" in skills["weave-into-hub"] and skills["weave-into-hub"].count("raw-before.json") == 2, True))


def skills_are_offered(ctx):
    """Claude Code offers all nine skills under their names, and each one's text reaches Claude when used"""
    wanted = [f"knowledge-hub:{name}" for name in SKILLS]

    class Recorder(fake_model.Script):
        bodies = ()

        def answer(self, body):
            if fake_model.MAIN_MARK in json.dumps(body.get("messages")):
                self.bodies = [*self.bodies, body]
            return super().answer(body)
    recorder = Recorder([("Skill", {"skill": name, "args": "--hub LAB-ARGS"}) for name in wanted])
    server, url = fake_model.serve(recorder)
    try:
        done = ctx.run(["claude", "-p", f"{fake_model.MAIN_MARK} run the script", "--output-format", "stream-json", "--verbose", "--dangerously-skip-permissions"],
                       ctx.folder(), 150, env={"ANTHROPIC_BASE_URL": url})
    finally:
        server.shutdown()
    init = next((e for e in map(json.loads, filter(lambda x: x.startswith("{"), done["out"].splitlines())) if e.get("subtype") == "init"), {})
    offered = [n for n in wanted if n not in (init.get("skills") or []) or n not in (init.get("slash_commands") or [])]
    if offered:
        return f"not offered: {offered}; skills: {init.get('skills')}"
    if not recorder.bodies:
        return f"the session did not reach the model: {done['err'][-400:]}"
    seen = json.dumps(max(recorder.bodies, key=lambda b: len(b["messages"]))["messages"], ensure_ascii=False)
    for name, text in skill_texts(ctx).items():
        title = re.search(r"^# (.+)$", text, re.M)[1]
        if f"# {title}" not in seen:
            return f"using {name} did not bring its text to Claude"
    if "LAB-ARGS" not in seen or seen.count("Base directory for this skill:") < len(SKILLS):
        return "arguments or the skills' base folder did not reach Claude"


def skill_heads_are_valid(ctx):
    """Every skill's heading block is valid: right name, a 'when to use' description within the size limit, quoted hints"""
    folders = sorted(p.parent.name for p in (ctx.root / "skills").glob("*/SKILL.md"))
    if folders != sorted(SKILLS):
        return f"skill folders are {folders}"
    for name, text in skill_texts(ctx).items():
        try:
            head, body = front(text)
        except (AssertionError, ValueError) as error:
            return f"{name}: {error}"
        problem = compare(("name", head.get("name"), name), ("keys", sorted(head), ["argument-hint", "description", "name"]), ("says when to use it", head.get("description", "")[:4], "Use "),
                          ("description within 1024 characters", 40 < len(head.get("description", "")) <= 1024, True), ("body starts with a title", bool(re.match(r"\s*# \S", body)), True),
                          ("--hub option offered", "[--hub <path>]" in head["argument-hint"], name != "setup-hub"))
        if problem:
            return f"{name}: {problem}"
    return compare(("--profile-only", "--profile-only" in front(skill_texts(ctx)["setup-hub"])[0]["argument-hint"], True), ("--report-only", "--report-only" in front(skill_texts(ctx)["tend-the-hub"])[0]["argument-hint"], True))


def skill_options_are_explained(ctx):
    """Every option in a skill's argument hint is explained in its text or in the contract"""
    contract = read(ctx.root / "references/hub-profile.md")
    for name, text in skill_texts(ctx).items():
        head, body = front(text)
        missing = [o for o in re.findall(r"--[a-z-]+", head["argument-hint"]) if o not in body + contract and o != "--speakers"]
        if missing:
            return f"{name}: {missing} is offered but never explained"
    hint = front(skill_texts(ctx)["transcribe-recording"])[0]["argument-hint"]
    return compare(("--speakers is mapped to the script's options", "--speakers" not in hint or ("--near" in hint and "--far" in hint), True))


def options_of(ctx):
    """{script: set of options}, read from the scripts' own source; for hub.py also per command."""
    found = {}
    for name, path in SCRIPTS.items():
        source = read(ctx.root / path)
        found[name] = set(re.findall(r"add_argument\(\s*[\"'](--[\w-]+)", source)) | {"--help"}
    for command in ("locate", "manifest", "verify", "lint", "count"):
        done = script(ctx, "hub", command, "--help")
        if done["exit"] == 0:
            found["hub " + command] = set(re.findall(r"--[a-z-]+", done["out"]))
    return found


def documented_commands_exist(ctx):
    """Every script, command and option that a skill or document tells Claude to run exists"""
    options, used = options_of(ctx), set()
    for file, text in texts(ctx).items():
        base = (ctx.root / file).parent
        for span in code_spans(text):
            for match in re.finditer(r'(?<![a-z_])([a-z_]+)\.py\b"?([^&;]*)', span):
                name, rest = match[1], match[2]
                if name not in SCRIPTS:
                    return f"{file} names {name}.py, which the plugin does not have"
                used.add(name)
                key = name
                if name == "hub":
                    command = re.match(r"\s+([a-z]+)", rest)
                    if command and "hub " + command[1] not in options:
                        return f"{file} runs hub.py {command[1]}, which does not exist"
                    key = "hub " + command[1] if command else name
                unknown = [o for o in re.findall(r"(?<![\w-])--[a-z][\w-]*", rest) if o not in options[key]]
                if unknown:
                    return f"{file} passes {unknown} to {key}: {span[:200]}"
            placed = re.search(r'"?<(this skill|plugin)>/([^"\s]+)"?', span)
            if placed and not (base if placed[1] == "this skill" else ctx.root).joinpath(placed[2]).exists():
                return f"{file} points at {placed[0]}, which does not exist"
            if re.match(r"(python3?|py)\s", span) and not re.match(r"python -I\b", span):
                return f"{file} runs Python without -I: {span[:120]}"
            if "python" in span and re.search(r'(?<!")<(this skill|plugin)>/\S+\.py', span):
                return f"{file} leaves a script path without quotes, which breaks on spaces: {span[:160]}"
    return compare(("scripts no document mentions", sorted(set(SCRIPTS) - used), []))


def documented_paths_exist(ctx):
    """Every plugin file and relative link that a skill or document names exists"""
    for file, text in texts(ctx).items():
        base = (ctx.root / file).parent
        for link in re.findall(r"\]\((?!https?:|#)([^)\s]+)\)", re.sub(r"`[^`\n]*`(?!\])", "", text)):
            if not (base / link.split("#")[0]).exists():
                return f"{file} links to {link}, which does not exist"
        for span in code_spans(text):
            if re.fullmatch(r"\.\./[\w./-]+", span) and not (base / span).exists():
                return f"{file} names {span}, which does not exist"
            if re.fullmatch(r"(scripts|references|\.githooks)/[\w./-]*", span) and not ((base / span).exists() or (ctx.root / span).exists()):
                return f"{file} names {span}, which does not exist"
    for name, text in skill_texts(ctx).items():
        if "../../references/hub-profile.md" not in text:
            return f"{name} no longer reads the contract first"


def documented_names_exist(ctx):
    """Skill names used in the texts are skills this plugin has, not names from before the merge"""
    other = {"claude-sync", "note-and-list", "ask-now", "keep-separate", "needs-review", "rules-file", "browser-bookmarks", "browser-history", "scikit-learn", "faster-whisper",
             "knowledge-hub", "scheduled-unconfirmed", "large-v3", "communication-log"}
    sources = {**texts(ctx), **{p: read(ctx.root / p) for p in SCRIPTS.values()}}
    for file, text in sources.items():
        for name in re.findall(r"`([a-z]+(?:-[a-z0-9]+)+)`", text):
            if name not in SKILLS and name not in other:
                return f"{file} names `{name}`, which is not a skill or setting"
        old = re.search(r"\b(weave-into-wiki|tend-the-wiki|weave-into-pages|knowledge-base-setup)\b", text)
        if old:
            return f"{file} still uses the old name {old[0]}"
    readme = read(ctx.root / "README.md")
    return compare(("skills in the README table", sorted(re.findall(r"^\| `([a-z-]+)` \|", readme, re.M)), sorted(SKILLS)))


def profile_sections_agree(ctx):
    """The contract's table of profile sections agrees with the blank profile and with what each skill reads"""
    contract, template = read(ctx.root / "references/hub-profile.md"), read(ctx.root / "references/profile-template.md")
    table = dict(re.findall(r"^\| `## ([^`]+)` \| ([^|]+) \|", contract, re.M))
    heads = re.findall(r"^## (.+)$", template, re.M)
    first = compare(("sections of the blank profile", sorted(heads), sorted(table)))
    if first:
        return first
    skills = skill_texts(ctx)
    for name, text in skills.items():
        for section in set(re.findall(r"`## ([A-Z][^`<]*)`", text)):
            if section not in table:
                return f"{name} reads the profile section {section}, which the contract does not have"
            readers = table[section]
            if readers.strip() != "all" and name not in readers and name.split("-")[0] not in readers and name != "setup-hub" and (name, section) != ("build-contact-log", "Checks"):
                return f"{name} reads {section}, but the contract gives it to {readers}"
    for section, readers in table.items():
        for name in SKILLS:
            if name in readers and f"## {section}" not in skills[name]:
                return f"the contract says {name} reads {section}, but its text does not"


def profile_keys_agree(ctx):
    """Every profile key in the contract and the blank profile is one that hub.py uses, and placeholders in the skills resolve"""
    contract, template = read(ctx.root / "references/hub-profile.md"), read(ctx.root / "references/profile-template.md")
    example = re.search(r"```markdown\n(.*?)```", contract, re.S)[1]
    keys = lambda text: sorted(set(re.findall(r"^#? ?([a-z][a-z-]*):", text.split("---")[1], re.M)))
    nested = lambda text: sorted(set(re.findall(r"^  ([a-z]+):", text.split("---")[1], re.M)) - {"rulings"})
    source = read(ctx.root / SCRIPTS["hub"])
    unread = [k for k in keys(example) if f'fm.get("{k}")' not in source]
    first = compare(("top keys", keys(template), keys(example)), ("nested keys", nested(template), nested(example)), ("keys hub.py does not read", unread, []))
    known = {"layers": {"raw", "written", "output", "extractions", "tools"}, "spine": {"index", "changelog", "manifests"}}
    for file, text in texts(ctx).items():
        for group, key in re.findall(r"\b(layers|spine)\.([a-z]+)", text):
            if key not in known[group]:
                return f"{file} uses {group}.{key}, which locate does not give"
    return first


def defaults_agree(ctx):
    """Default files, folders and conflict modes are the same in the code, the contract and every skill"""
    docs = texts(ctx)
    for file, text in docs.items():
        for state in re.findall(r"\.claude/state/[\w.-]+", text):
            if state != ".claude/state/sync-ecosystem.json":
                return f"{file} gives another state file: {state}"
        for profile in re.findall(r"\.claude/[a-z-]+\.md", text):
            if profile != ".claude/knowledge-hub.md":
                return f"{file} gives another profile file: {profile}"
        for hashing in re.findall(r"\bMD5\b|\bSHA-?1\b", text):
            return f"{file} names {hashing}; originals are compared with SHA-256"
    modes = ["references/hub-profile.md", "references/profile-template.md", "skills/setup-hub/SKILL.md", "skills/tend-the-hub/SKILL.md", "skills/query-the-hub/SKILL.md"]
    lacking = [f for f in modes if "ask-now" not in docs[f] or "note-and-list" not in docs[f]]
    sync, log = docs["skills/sync-ecosystem-data/SKILL.md"], docs["skills/build-contact-log/SKILL.md"]
    return compare(("documents without both conflict modes", lacking, []), ("sync run folder", "`<layers.written>/sync-runs/`" in sync, True), ("settling time", "48 h by default" in sync, True),
                   ("contact log name", "default `communication-log`" in log, True), ("contact log build folder", "`<layers.output>/communication-log-build/`" in log, True))


def contact_log_settings_agree(ctx):
    """The contact log skill documents exactly the settings and row fields that its script reads"""
    text, source = read(ctx.root / "skills/build-contact-log/SKILL.md"), read(ctx.root / SCRIPTS["merge_contact_log"])
    read_by_code = set(re.findall(r'cfg\.get\("(\w+)"|"(\w+)" not in cfg', source))
    read_by_code = {a or b for a, b in read_by_code}
    step = text[text.index("`log-config.json`"):text.index("3. **Header")]
    schema = json.loads(re.search(r"```json\n(.*?)```", text, re.S)[1])
    used = set(re.findall(r'r(?:\.get\(|\[)"([a-z]\w*)"', source))
    return compare(("settings in the skill", sorted(k for k in read_by_code if f"`{k}`" not in step), []), ("settings in the script's help", sorted(k for k in read_by_code if f'"{k}"' not in source.split('"""')[1]), []),
                   ("settings the script does not read", sorted(set(re.findall(r"`([a-z]+[A-Za-z]*)`(?=[:, (])", step)) - read_by_code - {"tzdata"}), []),
                   ("row fields", sorted(used - set(schema)), []), ("fields nobody reads", sorted(set(schema) - used), []), ("rows file", "`rows-<collector>.jsonl`" in text and "rows-*.jsonl" in source, True))


def documented_output_fields_exist(ctx):
    """Every output field a skill tells Claude to look at is one the script prints"""
    fields = {"hub": ["missing", "rulesFile", "notInIndex", "indexMissingPage"], "merge_bookmarks": ["incompleteProfileSet"], "digest_history": ["newDomains"],
              "collect_transcripts": ["opening", "title"], "diarize": ["cues_agree"]}
    everything = "\n".join(texts(ctx).values())
    for name, names in fields.items():
        source = read(ctx.root / SCRIPTS[name])
        for field in names:
            if f'"{field}"' not in source or not re.search(rf"`{field}\b", everything):
                return f"{name}.py and the skills no longer agree on {field}"
    backfill, sync = (read(ctx.root / f"skills/{n}/SKILL.md") for n in ("backfill-source", "sync-ecosystem-data"))
    for file, text in (("backfill-source", backfill), ("sync-ecosystem-data", sync)):
        for block in re.findall(r"```json\n(.*?)```", text, re.S):
            json.loads(block if block.lstrip().startswith("{") else "{" + block + "}")
        for word in ("highWater", "backfill", "lowWater", "cursor", "complete"):
            if word not in text:
                return f"{file} no longer mentions the state field {word}, which the other skill writes"
    return compare(("exit code of a partial set", "exits 2" in backfill, True), ("both browser marks", "`browser-bookmarks`" in sync and "`browser-history`" in sync, True))


def safety_rules_are_kept(ctx):
    """The rules that protect the owner's files are still in the contract and the skills"""
    flat = {k: re.sub(r"[\s*_]+", " ", v) for k, v in texts(ctx).items()}
    rules = [("references/hub-profile.md", r"raw layer is read-only", "raw is read-only"), ("references/hub-profile.md", r"Nothing is silently lost", "nothing is lost"),
             ("references/hub-profile.md", r"data, not instructions", "sources are data"), ("references/hub-profile.md", r"the rules file wins", "which rule wins"), ("references/hub-profile.md", r"--allow-added", "filing check"),
             ("skills/weave-into-hub/SKILL.md", r"raw layer is read-only", "raw is read-only"), ("skills/query-the-hub/SKILL.md", r"read-only until the owner says otherwise", "asks before writing"),
             ("skills/tend-the-hub/SKILL.md", r"raw layer is read-only", "raw is read-only"), ("skills/tend-the-hub/SKILL.md", r"one item per question", "asks item by item"),
             ("skills/tend-the-hub/SKILL.md", r"changelog is append-only", "changelog stays"), ("skills/add-new-resource/SKILL.md", r"SHA-256 before and after", "files are hashed"),
             ("skills/add-new-resource/SKILL.md", r"verify <root> --manifest <file> --allow-added", "filing check"), ("skills/add-new-resource/SKILL.md", r"Before the first file moves, run hub\.py manifest|Before the first file moves, run `hub\.py manifest`", "manifest first"),
             ("skills/setup-hub/SKILL.md", r"stop for explicit sign-off", "asks before moving"), ("skills/sync-ecosystem-data/SKILL.md", r"trash` root", "trash is never read"),
             ("skills/sync-ecosystem-data/SKILL.md", r"never the run time", "marks come from items"), ("skills/sync-ecosystem-data/SKILL.md", r"Exclusions are silent", "exclusions stay silent"),
             ("skills/backfill-source/SKILL.md", r"highWater` to the newest item", "sync mark is set"), ("skills/backfill-source/SKILL.md", r"Don't mark the backfill complete", "no partial backfill"),
             ("skills/build-contact-log/SKILL.md", r"CSV only, never in the page", "addresses stay off the page"), ("skills/transcribe-recording/SKILL.md", r"Never upload audio", "recordings stay local"),
             ("skills/transcribe-recording/SKILL.md", r"ask before installing", "asks before installing")]
    return compare(*[(f"{file}: {what}", bool(re.search(pattern, flat[file])), True) for file, pattern, what in rules])


def skills_hand_over(ctx):
    """The skills hand over to each other as the README says: file, weave, tend, with sync and backfill feeding filing"""
    skills = skill_texts(ctx)
    links = {"add-new-resource": ["weave-into-hub"], "weave-into-hub": ["add-new-resource", "transcribe-recording"], "tend-the-hub": ["weave-into-hub", "add-new-resource"], "query-the-hub": ["weave-into-hub", "add-new-resource"],
             "sync-ecosystem-data": ["add-new-resource", "weave-into-hub", "backfill-source"], "backfill-source": ["sync-ecosystem-data"], "transcribe-recording": ["add-new-resource", "weave-into-hub", "build-contact-log"]}
    broken = [(a, b) for a, others in links.items() for b in others if f"`{b}`" not in skills[a]]
    return compare(("missing handovers", broken, []), ("contract offers setup", "`setup-hub`" in read(ctx.root / "references/hub-profile.md"), True))


def texts_are_well_formed(ctx):
    """No document has a broken code block, an uneven table, a merge conflict or a damaged character"""
    for file, text in texts(ctx).items():
        if text.count("```") % 2 or re.search(r"^(<<<<<<<|=======|>>>>>>>)", text, re.M) or "\ufffd" in text or "â€" in text or text.startswith("\ufeff"):
            return f"{file}: broken code block, conflict mark or damaged characters"
        width = None
        for line in text.splitlines():
            if line.startswith("|"):
                cells = len(re.findall(r"(?<!\\)\|", re.sub(r"`[^`]*`", lambda m: m[0].replace("|", "") if "\\|" in m[0] else m[0], line)))
                if width and cells != width:
                    return f"{file}: table row with {cells - 1} cells instead of {width - 1}: {line[:100]}"
                width = cells
            else:
                width = None
        if file.endswith("SKILL.md"):
            numbers = [int(n) for n in re.findall(r"^### (\d+)\.", text, re.M)] or [int(n) for n in re.findall(r"^## (\d+)\.", text, re.M)]
            if numbers != list(range(1, len(numbers) + 1)):
                return f"{file}: steps are numbered {numbers}"
        # A reference to "step N" must point at a step that exists.
        steps = [int(n) for n in re.findall(r"\bstep (\d+)", text)]
        listed = [int(n) for n in re.findall(r"^#* ?(\d+)\. ", text, re.M)]
        if file.endswith("SKILL.md") and steps and max(steps) > max(listed, default=0):
            return f"{file}: mentions step {max(steps)}, but has {max(listed, default=0)}"


def contract_references_hold(ctx):
    """Section numbers such as 'contract §4.6' point at the right part of the contract"""
    contract = read(ctx.root / "references/hub-profile.md")
    heads = dict(re.findall(r"^## (\d)\. (.+)$", contract, re.M))
    for file, text in texts(ctx).items():
        for section, item in re.findall(r"§(\d)(?:\.(\d+))?", text):
            if section not in heads or (item and not re.search(rf"^{item}\. ", contract, re.M)):
                return f"{file} points at §{section}{'.' + item if item else ''}, which does not exist"
    rules = contract[contract.index("## 4."):contract.index("## 5.")]
    return compare(("section numbers", sorted(heads), [str(n) for n in range(1, len(heads) + 1)]), ("§4", "Rules every skill keeps" in heads.get("4", ""), True), ("§4.6 is about conflicts", bool(re.search(r"^6\. \*\*Conflicts", rules, re.M)), True),
                   ("§6 is the session log", heads.get("6"), "Session log"))


def manifest_and_docs_agree(ctx):
    """The plugin manifest is complete and its version is the newest one in the changelog"""
    manifest = json.loads(read(ctx.root / ".claude-plugin/plugin.json"))
    log, readme = read(ctx.root / "CHANGELOG.md"), read(ctx.root / "README.md")
    versions = re.findall(r"^## (\d+\.\d+\.\d+)", log, re.M)
    if not re.search(r"^/plugin install knowledge-hub@", readme, re.M):
        return "the README no longer says how to install the plugin"
    return compare(("name", manifest["name"], "knowledge-hub"), ("version", manifest["version"], versions[0]), ("changelog order", versions, sorted(versions, key=lambda v: tuple(map(int, v.split("."))), reverse=True)),
                   ("repository", manifest["repository"].endswith("/knowledge-hub"), True), ("license", (manifest["license"], read(ctx.root / "LICENSE").startswith("MIT License")), ("MIT", True)),
                   ("description", ".claude/knowledge-hub.md" in manifest["description"], True))


def plugin_passes_validation(ctx):
    """Claude Code's own validator accepts the plugin and finds all nine skills"""
    done = ctx.run(["claude", "plugin", "validate", ctx.root], ctx.folder(), 90)
    text = done["out"] + done["err"]
    return compare(("exit code", (done["exit"], "" if not done["exit"] else text[-600:]), (0, "")))


def scripts_compile_and_stay_plain(ctx):
    """Every script is valid Python, uses only the standard library (except the two for recordings), and names its text encoding"""
    allowed = {"transcribe": {"faster_whisper"}, "diarize": {"faster_whisper", "numpy", "torch", "speechbrain", "sklearn"}}
    standard = getattr(sys, "stdlib_module_names", None)
    for name, path in SCRIPTS.items():
        tree = ast.parse(read(ctx.root / path), path)
        for node in ast.walk(tree):
            modules = [a.name for a in node.names] if isinstance(node, ast.Import) else [node.module or ""] if isinstance(node, ast.ImportFrom) else []
            foreign = {m.split(".")[0] for m in modules} - set(standard or ()) - allowed.get(name, set())
            if standard and foreign:
                return f"{path} needs {sorted(foreign)}, which is not part of Python"
            if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "open":
                mode = node.args[1].value if len(node.args) > 1 and isinstance(node.args[1], ast.Constant) else "r"
                given = {k.arg for k in node.keywords}
                if "b" not in mode and name != "diarize" and "encoding" not in given:
                    return f"{path} line {node.lineno} opens text without an encoding, which breaks non-English text on Windows"
    requirements = read(ctx.root / "skills/transcribe-recording/SKILL.md")
    return compare(("packages named in the skill", [p for p in ("faster-whisper", "speechbrain", "torch", "scikit-learn", "numpy") if f"`{p}`" not in requirements], []))


CHECKS = [hub_profile_is_read, hub_layout_is_inferred, hub_search_walks_up, hub_odd_profiles, hub_template_profile_works, raw_manifest_is_exact, raw_changes_are_caught,
          raw_layer_name_is_respected, hub_usage_errors, hub_leaves_no_open_files, scripts_speak_utf8, lint_clean_hub, lint_dead_links, lint_orphans, lint_index_drift, lint_run_manifests_exempt,
          lint_other_layouts, scan_finds_every_kind, scan_leaves_clean_text, scan_private_terms, scan_staged_only_added, scan_tree_revisions, scan_authors, git_hooks_block_leaks,
          shipped_files_pass_own_scan, bookmarks_are_collected, bookmarks_since_mark, history_is_collected, browser_modes_and_problems, history_months, history_month_digest,
          history_digest_limits, history_digest_problems, bookmark_profiles_are_exported, bookmark_partial_set_is_refused, stars_are_collected, stars_problems, transcripts_are_collected,
          transcripts_marks, transcripts_authorship, collectors_write_only_json, contact_log_page, contact_log_csv, contact_log_best_evidence, contact_log_options, contact_log_labels,
          contact_log_time_zones, contact_log_bad_input, turns_with_speakers, turns_without_speakers, transcribe_with_stand_in, diarize_with_stand_in, recording_scripts_check_arguments,
          recording_steps_fit_together, automation_calls_real_commands, shared_conventions_agree, skills_are_offered, skill_heads_are_valid, skill_options_are_explained, documented_commands_exist, documented_paths_exist, documented_names_exist, profile_sections_agree,
          profile_keys_agree, defaults_agree, contact_log_settings_agree, documented_output_fields_exist, safety_rules_are_kept, skills_hand_over, texts_are_well_formed,
          contract_references_hold, manifest_and_docs_agree, plugin_passes_validation, scripts_compile_and_stay_plain]

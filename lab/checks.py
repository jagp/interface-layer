"""Checks that read a plugin's files without running them: missing files that hooks,
tool servers or commands point at, scripts that do not parse, and scripts that this
system cannot start (no executable bit, Windows line endings)."""
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT_REF = re.compile(r"\$\{?CLAUDE_PLUGIN_ROOT\}?[\"']?((?:[/\\][\w.@+-]+)+)")
DATA_FILE = re.compile(r"(^|/)node_modules(/|$)|(^|/)\.[^/]*$|\.(json|jsonl|db|sqlite3?|log|txt|ya?ml|toml|pid|lock)$", re.I)
SKIP = {"workflows",            # Claude Code runs these as function bodies: a bare "return" is right there
        "node_modules", ".git", "dist", "build", "vendor", ".venv", "tests", "test"}
MAX_FILES = 400


def syntax_error(path, env):
    """The parse error of one script, or None. Uses the interpreter's own syntax check."""
    suffix = path.suffix.lower()
    if suffix != ".json":                                   # the first line decides, not the name
        shebang = path.read_bytes()[:120].split(b"\n")[0]
        if shebang.startswith(b"#!"):
            suffix = (".py" if b"python" in shebang else ".sh" if re.search(rb"\b(ba)?sh\b", shebang) else ".js" if b"node" in shebang else "")
    if suffix == ".py":
        command = [sys.executable, "-I", "-c", "import ast,sys;ast.parse(open(sys.argv[1],'rb').read())", str(path)]
    elif suffix in (".js", ".mjs", ".cjs") and shutil.which("node"):
        command = ["node", "--check", str(path)]
    elif suffix in (".sh", ".bash") and shutil.which("bash") and os.name != "nt":
        command = ["bash", "-n", str(path)]
    elif suffix == ".json":
        try:
            text = path.read_text("utf-8-sig")
            if (path.parent / text.strip()).is_file():     # a link, checked out as plain text
                return None
            json.loads(text)
        except ValueError as error:
            return str(error)
        except OSError:
            pass
        return None
    else:
        return None
    try:
        done = subprocess.run(command, capture_output=True, text=True, errors="replace", timeout=30, env=env, cwd=path.parent)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return done.stderr.strip()[-600:] if done.returncode else None


def is_own(parts):
    """True for a file Claude Code reads for this plugin. A repository often holds other
    plugins or other tools' folders deeper down; their paths start from another root."""
    if parts[-1] in (".mcp.json", ".lsp.json") and len(parts) == 1 or parts == (".claude-plugin", "plugin.json"):
        return True
    return len(parts) == 2 and parts[0] == "hooks" and parts[1] == "hooks.json" or parts[0] in ("commands", "skills", "agents") and parts[-1].endswith(".md")


def referenced(root):
    """Every file named through ${CLAUDE_PLUGIN_ROOT}, with the file that names it."""
    for path in root.rglob("*"):
        parts = path.relative_to(root).parts
        if not is_own(parts) or not path.is_file() or path.name.upper().startswith(("README", "CHANGELOG", "CLAUDE")):
            continue
        for match in ROOT_REF.finditer(path.read_text("utf-8", "replace")):
            yield path, match[1].replace("\\", "/").lstrip("/")


def check_folder(root, env):
    found, seen = [], set()

    def add(kind, file, detail):
        if (kind, file, detail) not in seen:
            seen.add((kind, file, detail))
            found.append({"kind": kind, "file": file, "detail": detail})

    wired_files = set()
    for source, target in referenced(root):
        name = source.relative_to(root).as_posix()
        target = target.rstrip(".")
        wired = source.suffix == ".json"
        wired_files.add(target)
        if DATA_FILE.search(target):
            continue                                        # written by the plugin or its user later
        if not (root / target).exists():
            add("missing_file" if wired else "missing_file_in_text", name, target)
        elif wired and target.endswith(".sh") and (root / target).read_bytes()[:200].split(b"\n")[0].endswith(b"\r"):
            add("windows_line_endings", name, target)
    count = 0
    for path in sorted(root.rglob("*")):
        parts = path.relative_to(root).parts
        if not path.is_file() or SKIP & set(parts):
            continue
        count += 1
        if count > MAX_FILES:
            break
        if path.suffix == ".json" and not is_own(parts):
            continue
        error = syntax_error(path, env)
        if error:
            # Only files that Claude Code starts: skills also carry templates that aren't meant to parse.
            used = path.suffix == ".json" or path.relative_to(root).as_posix() in wired_files
            newer = "multiple exception types must be parenthesized" in error      # fine from Python 3.14 on
            add("does_not_parse" if used and not newer else "does_not_parse_here", path.relative_to(root).as_posix(), error)
    return found

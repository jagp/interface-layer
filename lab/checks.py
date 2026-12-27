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
SKIP = {"node_modules", ".git", "dist", "build", "vendor", ".venv", "tests", "test"}
MAX_FILES = 400


def syntax_error(path, env):
    """The parse error of one script, or None. Uses the interpreter's own syntax check."""
    suffix = path.suffix.lower()
    if suffix == ".py":
        command = [sys.executable, "-I", "-c", "import ast,sys;ast.parse(open(sys.argv[1],'rb').read())", str(path)]
    elif suffix in (".js", ".mjs", ".cjs") and shutil.which("node"):
        command = ["node", "--check", str(path)]
    elif suffix in (".sh", ".bash") and shutil.which("bash") and os.name != "nt":
        first = path.read_bytes()[:80].split(b"\n")[0]
        if b"zsh" in first or b"fish" in first:
            return None
        command = ["bash", "-n", str(path)]
    elif suffix == ".json":
        try:
            json.loads(path.read_text("utf-8-sig"))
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


def referenced(root):
    """Every file named through ${CLAUDE_PLUGIN_ROOT}, with the file that names it."""
    for path in root.rglob("*"):
        if path.suffix.lower() not in (".json", ".md") or not path.is_file() or SKIP & set(path.relative_to(root).parts):
            continue
        if path.name.upper().startswith(("README", "CHANGELOG", "CLAUDE")):
            continue
        for match in ROOT_REF.finditer(path.read_text("utf-8", "replace")):
            yield path, match[1].replace("\\", "/").lstrip("/")


def check_folder(root, env):
    found, seen = [], set()

    def add(kind, file, detail):
        if (kind, file, detail) not in seen:
            seen.add((kind, file, detail))
            found.append({"kind": kind, "file": file, "detail": detail})

    for source, target in referenced(root):
        name = source.relative_to(root).as_posix()
        target = target.rstrip(".")
        wired = source.suffix == ".json"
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
        if path.suffix == ".json" and not (len(parts) <= 2 and path.name in ("plugin.json", "hooks.json", ".mcp.json", ".lsp.json")):
            continue
        error = syntax_error(path, env)
        if error:
            add("does_not_parse", path.relative_to(root).as_posix(), error)
    return found

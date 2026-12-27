"""Read every plugin in the public catalogs without running any of them.

    python -I lab/survey.py CATALOG.json... --out DIR [--workers 12]

For each entry: can the pinned commit still be fetched, is the plugin folder
there, what does it contain (hooks, tool servers, commands), which licence, and
what checks.py finds. Checkouts are deleted as soon as they are read. Links are
written as plain files, so nothing outside a checkout can be reached.
"""
import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import checks

HOME_REPO = {"claude-plugins-community": "anthropics/claude-plugins-community", "claude-plugins-official": "anthropics/claude-plugins-official"}
GIT = ["git", "-c", "core.hooksPath=/dev/null", "-c", "core.symlinks=false", "-c", "protocol.file.allow=never", "-c", "filter.lfs.smudge=", "-c", "filter.lfs.required=false"]
ENV = {**{k: v for k, v in os.environ.items() if k in ("PATH", "HTTPS_PROXY", "https_proxy", "SSL_CERT_FILE", "GIT_SSL_CAINFO", "NODE_EXTRA_CA_CERTS")},
       "HOME": "/nonexistent", "GIT_TERMINAL_PROMPT": "0", "GIT_LFS_SKIP_SMUDGE": "1", "GIT_CONFIG_NOSYSTEM": "1"}


def place(entry, catalog):
    """(url, ref or sha, folder) of an entry, or None for sources that are not git."""
    source = entry["source"]
    if isinstance(source, str):
        return f"https://github.com/{HOME_REPO[catalog]}.git", "HEAD", source.strip("./")
    if "repo" in source:
        return f"https://github.com/{source['repo']}.git", source.get("sha") or source.get("ref") or "HEAD", source.get("path", "")
    if "url" in source and source.get("source") in ("url", "git-subdir", "git"):
        url = source["url"] if "://" in source["url"] else f"https://github.com/{source['url']}.git"
        return url, source.get("sha") or source.get("ref") or "HEAD", source.get("path", "").strip("./") if source.get("path", "").startswith("./") else source.get("path", "")
    return None


def load(path):
    try:
        return json.loads(path.read_text("utf-8-sig"))
    except (OSError, ValueError):
        return None


def licence(folder, root, manifest):
    declared = (manifest or {}).get("license")
    for base in (root, folder):
        for path in sorted(base.glob("[Ll][Ii][Cc][Ee][Nn][CcSs][Ee]*")):
            if path.is_file():
                head = path.read_text("utf-8", "replace")[:3000]
                for name, words in (("MIT", "Permission is hereby granted, free of charge"), ("Apache-2.0", "Apache License"), ("AGPL-3.0", "AFFERO GENERAL"), ("GPL", "GNU GENERAL PUBLIC"),
                                    ("BSD", "Redistribution and use in source"), ("MPL-2.0", "Mozilla Public"), ("ISC", "ISC License"), ("CC", "Creative Commons"), ("Unlicense", "unencumbered software")):
                    if words.lower() in head.lower():
                        return name
                return "other file"
    return declared if isinstance(declared, str) else None


def contents(root, entry):
    manifest = load(root / ".claude-plugin" / "plugin.json") or {}
    hooks, servers = [], {}
    for source in (load(root / "hooks" / "hooks.json"), manifest.get("hooks") if isinstance(manifest.get("hooks"), dict) else None):
        table = (source or {}).get("hooks", source or {}) if isinstance(source, dict) else {}
        for event, groups in table.items() if isinstance(table, dict) else ():
            for group in groups if isinstance(groups, list) else ():
                for hook in (group or {}).get("hooks", []) if isinstance(group, dict) else ():
                    hooks.append([event, group.get("matcher"), hook.get("type"), str(hook.get("command") or hook.get("prompt") or hook.get("url") or "")[:300]])
    for source in (load(root / ".mcp.json"), manifest.get("mcpServers"), entry.get("mcpServers"), load(root / manifest["mcpServers"]) if isinstance(manifest.get("mcpServers"), str) and ".." not in manifest["mcpServers"] else None):
        table = source.get("mcpServers", source) if isinstance(source, dict) else {}
        for name, server in table.items():
            if isinstance(server, dict) and ("command" in server or "url" in server):
                servers[name] = {"run": " ".join([str(server["command"]), *map(str, server.get("args", []))])[:300]} if "command" in server else {"url": str(server["url"])[:200]}
                servers[name]["needs"] = sorted(set(re.findall(r"\$\{([A-Z][A-Z0-9_]+)(?::-[^}]*)?\}", json.dumps(server))) - {"CLAUDE_PLUGIN_ROOT", "CLAUDE_PLUGIN_DATA", "CLAUDE_PROJECT_DIR"})
    module = load(root / "hooks" / "hooks.json")
    return {"hooks": hooks, "servers": servers, "mod": bool(isinstance(module, dict) and module.get("modules")),
            "commands": len(list(root.glob("commands/**/*.md"))), "skills": len(list(root.glob("skills/*/SKILL.md"))), "agents": len(list(root.glob("agents/**/*.md")))}


def read_one(job):
    catalog, entry, out = job
    ident = re.sub(r"[^\w.-]", "_", f"{catalog}__{entry['name']}")
    target = out / "res" / f"{ident}.json"
    if target.exists():
        return
    result = {"catalog": catalog, "name": entry["name"], "entry": entry}
    where = place(entry, catalog)
    if not where:
        result["fetch"] = "not a git source"
        target.write_text(json.dumps(result))
        return
    url, commit, folder = where
    clone = out / "repos" / hashlib.sha1(ident.encode()).hexdigest()[:16]
    shutil.rmtree(clone, ignore_errors=True)
    result.update(url=url, commit=commit, folder=folder)
    try:
        subprocess.run([*GIT, "init", "-q", str(clone)], env=ENV, check=True, capture_output=True)
        for attempt in range(2):
            got = subprocess.run([*GIT, "-C", str(clone), "fetch", "-q", "--depth", "1", "--no-tags", url, commit], env=ENV, capture_output=True, text=True, errors="replace", timeout=150)
            if got.returncode == 0:
                break
        if got.returncode:
            result["fetch"] = "failed"
            result["fetch_error"] = got.stderr.strip()[-400:]
        else:
            subprocess.run([*GIT, "-C", str(clone), "checkout", "-q", "FETCH_HEAD"], env=ENV, capture_output=True, timeout=150)
            root = (clone / folder).resolve()
            if not root.is_relative_to(clone.resolve()) or not root.is_dir():
                result["fetch"] = "folder missing"
            else:
                result["fetch"] = "ok"
                manifest = load(root / ".claude-plugin" / "plugin.json")
                result.update(contents(root, entry), licence=licence(root, clone, manifest), checks=checks.check_folder(root, ENV))
    except subprocess.TimeoutExpired:
        result["fetch"] = "timed out"
    except Exception as error:                               # the survey's own fault
        result["survey_error"] = repr(error)
    finally:
        shutil.rmtree(clone, ignore_errors=True)
    target.write_text(json.dumps(result))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("catalogs", nargs="+")
    parser.add_argument("--out", required=True)
    parser.add_argument("--workers", type=int, default=12)
    args = parser.parse_args()
    out = Path(args.out)
    for name in ("res", "repos"):
        (out / name).mkdir(parents=True, exist_ok=True)
    jobs = [(Path(c).stem, entry, out) for c in args.catalogs for entry in json.loads(Path(c).read_text("utf-8"))["plugins"]]
    with ThreadPoolExecutor(args.workers) as pool:
        list(pool.map(read_one, jobs))
    print(len(jobs), "read")


if __name__ == "__main__":
    main()

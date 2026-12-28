"""A throwaway GitHub on disk, so the release pipeline can be tested for real.

Real git, the real gitflow scripts and the real catalog scripts run against
local bare repos; only `gh` is a stand-in (testing/gh). Nothing touches the
network: https://github.com/ is rewritten to the world folder.

  world = World(tmp, gitflow_dir)
  repo = world.plugin("alpha", subfolder="plugins/alpha")   # released at 1.0.0, in the catalog
  world.open_release("alpha", "1.1.0")                      # release branch pushed, PR open
  world.run_pipeline()                                      # what pipeline.yml runs
"""
import contextlib
import fcntl
import json
import os
import shutil
import subprocess
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCRIPTS = HERE.parent
CATALOG_REPO = "jagp/interface-layer"
GREEN = [{"__typename": "CheckRun", "status": "COMPLETED", "conclusion": "SUCCESS"}]
RED = [{"__typename": "CheckRun", "status": "COMPLETED", "conclusion": "FAILURE"}]
PENDING = [{"__typename": "CheckRun", "status": "IN_PROGRESS", "conclusion": ""}]


class World:
    def __init__(self, folder, gitflow_dir):
        self.folder, self.gitflow = Path(folder), Path(gitflow_dir).resolve()
        self.github = self.folder / "github"
        self.github.mkdir(parents=True)
        self.outputs = []
        (self.folder / "tmp").mkdir()
        config = self.folder / "gitconfig"
        config.write_text(f'[url "{self.github}/"]\n\tinsteadOf = https://github.com/\n'
                          "[user]\n\tname = tester\n\temail = tester@example.invalid\n"
                          "[init]\n\tdefaultBranch = main\n[protocol \"file\"]\n\tallow = always\n[gc]\n\tauto = 0\n")
        self.env = {**{k: v for k, v in os.environ.items() if not k.startswith(("GIT_", "GITHUB_", "CC_GITFLOW"))},
                    "PATH": f"{HERE}{os.pathsep}{os.environ['PATH']}", "FAKE_GITHUB": str(self.github),
                    "GIT_CONFIG_GLOBAL": str(config), "GIT_CONFIG_NOSYSTEM": "1", "GH_TOKEN": "fake", "RETRY_SECONDS": "0.1",
                    "TMPDIR": str(self.folder / "tmp")}
        self.save({"prs": {}, "issues": [], "releases": {}, "refuse": {}})
        self.entries = []
        self.catalog = self.folder / "catalog"

    # --- plumbing -------------------------------------------------------------------------
    def sh(self, *command, cwd=None, check=True, env=None):
        done = subprocess.run([str(part) for part in command], cwd=cwd or self.folder, text=True,
                              capture_output=True, env={**self.env, **(env or {})})
        if check and done.returncode:
            raise AssertionError(f"{command}\n{done.stdout}{done.stderr}")
        return done.stdout.strip()

    def git(self, name, *command, check=True):
        return self.sh("git", "--git-dir", self.bare(name), *command, check=check)

    def bare(self, name):
        return self.github / "jagp" / f"{name}.git"

    def state(self):
        return json.loads((self.github / "state.json").read_text())

    @contextlib.contextmanager
    def changing(self):
        """Change state.json while the fake gh may be running."""
        with open(self.github / "lock", "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            state = self.state()
            yield state
            self.save(state)

    def save(self, state):
        (self.github / "state.json").write_text(json.dumps(state))

    # --- building -------------------------------------------------------------------------
    def plugin(self, name, subfolder="", develop=True):
        """A plugin released at 1.0.0, listed in the catalog and pinned there."""
        self.sh("git", "init", "-q", "--bare", "-b", "main", self.bare(name))
        work = self.folder / "work" / name
        self.sh("git", "clone", "-q", self.bare(name), work)
        self.write_version(work, name, subfolder, "1.0.0")
        self.sh("git", "add", "-A", cwd=work)
        self.sh("git", "commit", "-q", "-m", "feat: first release", cwd=work)
        self.sh("git", "tag", "-a", "v1.0.0", "-m", "v1.0.0", cwd=work)
        self.sh("git", "push", "-q", "origin", "HEAD:main", "v1.0.0", cwd=work)
        if develop:
            self.sh("git", "push", "-q", "origin", "HEAD:develop", cwd=work)
        self.list_in_catalog(name, subfolder, "1.0.0", self.git(name, "rev-parse", "v1.0.0^{commit}"))
        return work

    def write_version(self, work, name, subfolder, version):
        manifest = work / subfolder / ".claude-plugin" / "plugin.json"
        manifest.parent.mkdir(parents=True, exist_ok=True)
        manifest.write_text(json.dumps({"name": name, "version": version}, indent=2) + "\n")
        changelog = work / subfolder / "CHANGELOG.md"
        old = changelog.read_text().removeprefix("# Changelog\n") if changelog.exists() else ""
        changelog.write_text(f"# Changelog\n\n## {version} — 2026-01-01\n\n- things\n{old}")

    def list_in_catalog(self, name, subfolder, version, sha):
        source = {"source": "url", "url": f"https://github.com/jagp/{name}.git", "ref": f"v{version}", "sha": sha}
        if subfolder:
            source.update(source="git-subdir", path=subfolder)
        self.entries.append({"name": name, "version": version, "source": source})

    def open_release(self, name, version, kind="release", manifest_version=None, checks=(GREEN,), **pr):
        """Push <kind>/<version> off develop (hotfix: off main) and open its PR into main."""
        work = self.folder / "work" / name
        subfolder = next(e["source"].get("path", "") for e in self.entries if e["name"] == name)
        base = "develop" if kind == "release" and self.git(name, "branch", "--list", "develop") else "main"
        self.sh("git", "fetch", "-q", "origin", cwd=work)
        self.sh("git", "checkout", "-q", "-B", f"{kind}/{version}", f"origin/{base}", cwd=work)
        (work / f"feature-{version}.txt").write_text("new\n")
        self.write_version(work, name, subfolder, manifest_version or version)
        self.sh("git", "add", "-A", cwd=work)
        self.sh("git", "commit", "-q", "-m", f"feat: {version}", cwd=work)
        self.sh("git", "push", "-q", "origin", f"{kind}/{version}", cwd=work)
        return self.open_pr(name, f"{kind}/{version}", "main", checks, **pr)

    def open_pr(self, name, head, base, checks=(GREEN,), **pr):
        tip = self.git(name, "rev-parse", head)
        with self.changing() as state:
            listed = state["prs"].setdefault(f"jagp/{name}", [])
            number = len(listed) + 1
            self.git(name, "update-ref", f"refs/pull/{number}/head", tip)
            listed.append({"number": number, "headRefName": head, "baseRefName": base, "headRefOid": tip, "state": "OPEN",
                           "isCrossRepository": False, "url": f"https://github.com/jagp/{name}/pull/{number}",
                           "checks": list(checks), **pr})
        return number

    def update_pr(self, name, number, **changes):
        with self.changing() as state:
            state["prs"][f"jagp/{name}"][number - 1].update(changes)

    # --- running --------------------------------------------------------------------------
    def build_catalog(self, scripts=SCRIPTS):
        """The catalog repo: these scripts, a marketplace.json of the entries, a README."""
        self.sh("git", "init", "-q", "--bare", "-b", "main", self.bare("interface-layer"))
        self.sh("git", "clone", "-q", "https://github.com/jagp/interface-layer.git", self.catalog)
        shutil.copytree(scripts, self.catalog / ".github" / "scripts", ignore=shutil.ignore_patterns("__pycache__"))
        (self.catalog / ".claude-plugin").mkdir()
        (self.catalog / ".claude-plugin" / "marketplace.json").write_text(json.dumps({"plugins": self.entries}, indent=2) + "\n")
        (self.catalog / "README.md").write_text("".join(f"| {e['name']} | {e['version']} | x |\n" for e in self.entries))
        (self.catalog / ".gitignore").write_text("__pycache__/\n")
        self.sh("git", "add", "-A", cwd=self.catalog)
        self.sh("git", "commit", "-q", "-m", "catalog", cwd=self.catalog)
        self.sh("git", "push", "-q", "origin", "HEAD:main", cwd=self.catalog)

    def script(self, name, *arguments, env=None):
        done = subprocess.run(["python3", f".github/scripts/{name}", *arguments], cwd=self.catalog, text=True,
                              capture_output=True, env={**self.env, **(env or {})})
        self.outputs.append(f"$ {name} {' '.join(arguments)} -> {done.returncode}\n{done.stdout}{done.stderr}")
        return done.returncode

    def run_pipeline(self, *arguments, env=None, waits=("--poll", "0.05", "--patience", "20", "--overdue", "1", "--sweep", "0.5")):
        """The steps of pipeline.yml, in its order. Returns each script's exit code.
        <waits> are short for the tests; () keeps the real ones."""
        if not self.catalog.exists():
            self.build_catalog()
        self.sh("git", "checkout", "-q", "main", cwd=self.catalog)
        self.sh("git", "pull", "-q", "origin", "main", cwd=self.catalog)
        env = {"STUCK_FILE": str(self.folder / "stuck.jsonl"), **(env or {})}
        Path(env["STUCK_FILE"]).unlink(missing_ok=True)
        codes = {"pipeline": self.script("pipeline.py", "--gitflow-dir", str(self.gitflow), *waits, *arguments, env=env)}
        plugin = arguments[arguments.index("--plugin") + 1] if "--plugin" in arguments else ""
        codes["bump"] = self.script("bump_pins.py", "--plugin", plugin, "--open-prs", "--merge", env=env)
        self.listed_at = time.monotonic()
        codes["alerts"] = self.script("alerts.py", env=env)
        return codes

    # --- asking ---------------------------------------------------------------------------
    @property
    def log(self):
        return "\n".join(self.outputs)

    def tagged(self, name, version):
        return bool(self.git(name, "tag", "--list", f"v{version}"))

    def contains(self, name, branch, commit):
        return subprocess.run(["git", "--git-dir", self.bare(name), "merge-base", "--is-ancestor", commit, branch],
                              env=self.env, capture_output=True).returncode == 0

    def pin(self, name):
        listed = json.loads(self.git("interface-layer", "show", "main:.claude-plugin/marketplace.json"))
        entry = next(e for e in listed["plugins"] if e["name"] == name)
        return entry["version"], entry["source"]["ref"], entry["source"]["sha"]

    def open_issues(self):
        return [issue for issue in self.state()["issues"] if issue["state"] == "OPEN"]

"""Behaviour checks for cc-gitflow-regulator.

Every check builds its own small project (a bare repository plays GitHub, a
stand-in `gh` plays its pull requests) and runs the plugin's scripts the way its
hooks and commands do. Expectations come from the README, the changelog, the
command files and the scripts' own headers.

The scripts are slow on Windows, so all checks start together in a few threads
at the first call; each one then only waits for its own result (see `shared`).
Both the plugin and the projects sit in folders with a space in their name, so
an unquoted path anywhere shows up.
"""
import functools
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, wait
from pathlib import Path

WINDOWS = os.name == "nt"
PROJECT = "my proj"                       # the name the plugin shows in alerts and announcements
TREES = ".claude/worktrees"
NOTIFIERS = ("notify-send", "osascript", "powershell.exe")
UNRELEASED = "\u2014 unreleased"
CHECKS = []

# --- the stand-ins ------------------------------------------------------------------------

# Answers like the real gh: it only knows a PR for the exact base and head asked
# about, and cannot open one for a branch that was never pushed.
GH = r'''#!/usr/bin/env bash
printf 'gh %s\n' "$*" >> "$GH_STATE/log"
command="$1 $2"; base=""; head=""; notes=""; state=""
while [ $# -gt 0 ]; do
  case "$1" in --base) base="$2" ;; --head) head="$2" ;; --state) state="$2" ;; --notes-file) notes="$2" ;; esac
  shift
done
[ "${GH_FAILS:-}" = "$command" ] && exit 1
pull="${base//\//_}-${head//\//_}"
case "$command" in
  "auth status") exit "${GH_LOGGED_OUT:-0}" ;;
  "pr create")
    git ls-remote --exit-code origin "refs/heads/$head" >/dev/null 2>&1 || exit 1
    : > "$GH_STATE/pr-open-$pull"; echo "https://example.test/pull/1" ;;
  "pr list") [ -f "$GH_STATE/pr-$state-$pull" ] && echo "https://example.test/pull/1" ;;
  "release create") [ -n "$notes" ] && { echo "NOTES"; cat "$notes"; } >> "$GH_STATE/log" ;;
esac
exit 0
'''
# One line per alert: on Windows the arguments hold a whole PowerShell script.
NOTIFIER = '#!/usr/bin/env bash\necho "$(printf "%s" "NAME ${TOAST_TITLE:-} ${TOAST_BODY:-} $*" | tr "\\r\\n" "  ")" >> "$ALERTS"\n'

# What macOS tools do differently, for the Linux runs: counts padded with spaces,
# sed -i that needs a suffix, no grep -P, no GNU date -d.
MAC_TOOLS = {
    "wc": 'REAL "$@" | sed "s/^/       /"',
    "sed": 'for a in "$@"; do [ "$a" = -i ] && { echo "sed: -i needs a suffix" >&2; exit 1; }; done\nexec REAL "$@"',
    "grep": 'case "$1" in -*P*) echo "grep: invalid option -- P" >&2; exit 2 ;; esac\nexec REAL "$@"',
    "date": 'case "$1" in -d|--date*) echo "date: illegal option -- d" >&2; exit 1 ;; esac\nexec REAL "$@"',
}
# What Git Bash does to git's arguments unless MSYS_NO_PATHCONV is set: a
# "branch/name:folder/file" argument is taken for a list of paths and rewritten.
GIT_BASH_GIT = r'''if [ -z "${MSYS_NO_PATHCONV:-}" ]; then
  for a in "$@"; do case "$a" in [a-z]*/*:?*/?*) echo "fatal: rewritten to a Windows path: $a" >&2; exit 128 ;; esac; done
fi
exec REAL "$@"'''


def put(path, text):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode("utf-8"))        # bytes: Windows must not turn \n into \r\n
    return path


def program(folder, name, text):
    put(Path(folder) / name, text).chmod(0o755)


def find_bash(env):
    """On Windows a bare "bash" may be the Linux subsystem's; take the one beside git."""
    if WINDOWS:
        git = shutil.which("git", path=env["PATH"])
        for folder in Path(git).resolve().parents if git else []:
            if (folder / "bin" / "bash.exe").exists():
                return str(folder / "bin" / "bash.exe")
    return shutil.which("bash", path=env["PATH"]) or "bash"


def tools_without(folder, env, missing, shims=None):
    """A PATH holding every program on env's PATH but the missing ones (not for Windows)."""
    folder.mkdir(parents=True)
    for place in env["PATH"].split(os.pathsep):
        for item in Path(place).iterdir() if Path(place).is_dir() else []:
            link = folder / item.name
            if item.name not in missing and not link.is_symlink():
                link.symlink_to(item)
    for name, body in (shims or {}).items():
        real = shutil.which(name, path=env["PATH"])
        (folder / name).unlink()
        program(folder, name, "#!/usr/bin/env bash\n" + body.replace("REAL", f'"{real}"') + "\n")
    return str(folder)


def without_powershell(folder, env):
    """GitHub's Macs have a powershell.exe, which the lab hides behind one that only fails. The
    plugin takes either for Windows. People's Macs have none, so take it off the PATH altogether."""
    if WINDOWS:
        return env
    places = []
    for number, place in enumerate(env["PATH"].split(os.pathsep)):
        hidden = {"powershell", "powershell.exe"}
        if any((Path(place) / name).exists() for name in hidden):
            place = tools_without(folder / str(number), {"PATH": place}, hidden)
        places.append(place)
    return {**env, "PATH": os.pathsep.join(places)}


# --- projects -----------------------------------------------------------------------------

def manifest(version, name="x", rest=""):
    return f'{{\n  "name": "{name}",\n  "version": "{version}"{rest}\n}}\n'


def marketplace(*entries):
    listed = ",\n".join(f'    {{\n      "name": "{n}",\n      "version": "{v}"\n    }}' for n, v in entries)
    return f'{{\n  "plugins": [\n{listed}\n  ]\n}}\n'


OLD_ENTRY = "## 0.3.1 \u2014 2026-01-01\n\n- old\n"
NEW_ENTRY = f"## 0.4.0 {UNRELEASED}\n\n### Added\n\n- a new thing\n\n"


class Kit:
    """Things all checks share: a copy of the plugin and ready-made projects to copy."""

    def __init__(self, ctx, home):
        self.home = home
        home.mkdir(parents=True, exist_ok=True)
        self.plugin = home / "the plugin"
        shutil.copytree(ctx.root, self.plugin, ignore=shutil.ignore_patterns(".git", "assets"))
        self.fakes = home / "fakes"
        program(self.fakes, "gh", GH)
        self.bash = find_bash(ctx.env)
        self.build(ctx)

    def build(self, ctx):
        """plain: main and develop, both pushed. release: 0.3.1 is out and develop has one feature
        more. opened: release/0.4.0 is under way, made by hand so it does not lean on the plugin."""
        plain = Repo(ctx, self, self.home / "plain", None)
        plain.git("init", "-q", "--bare", "-b", "main", plain.origin.as_posix(), at=plain.folder)
        plain.git("init", "-q", "-b", "main", plain.at.as_posix(), at=plain.folder)
        for key, value in (("user.name", "Lab"), ("user.email", "lab@example.invalid"), ("core.autocrlf", "false")):
            plain.git("config", key, value)
        plain.git("remote", "add", "origin", plain.origin.as_posix())
        plain.commit("start", "base.txt", "base\n")
        plain.git("branch", "develop")
        plain.git("push", "-q", "-u", "origin", "main", "develop")
        release = Repo(ctx, self, self.home / "release", "plain")
        release.commit("feat: from long ago")
        release.write(".claude-plugin/plugin.json", manifest("0.3.1"))
        release.write(".claude-plugin/marketplace.json", marketplace(("x", "0.3.1")))
        release.commit("chore: release 0.3.1", "CHANGELOG.md", "# Changelog\n\n" + OLD_ENTRY)
        release.git("tag", "-a", "v0.3.1", "-m", "v0.3.1")
        release.git("switch", "-q", "develop")
        release.git("merge", "-q", "--ff-only", "main")
        release.commit("feat: a new thing", "thing.md", "thing\n")
        release.git("push", "-q", "origin", "main", "develop", "v0.3.1")
        release.git("config", "gitflow.release.merge", "push")      # the default is a PR; see by_default
        opened = Repo(ctx, self, self.home / "opened", "release")
        opened.git("switch", "-q", "-c", "release/0.4.0")
        opened.write(".claude-plugin/plugin.json", manifest("0.4.0"))
        opened.write(".claude-plugin/marketplace.json", marketplace(("x", "0.4.0")))
        opened.commit("chore(release): bump version to 0.4.0", "CHANGELOG.md", "# Changelog\n\n" + NEW_ENTRY + OLD_ENTRY)


class Repo:
    """One project (.at), its origin, and the plugin's scripts to run on it."""

    def __init__(self, ctx, kit, folder, kind):
        self.ctx, self.kit, self.folder = ctx, kit, folder
        self.at, self.origin, self.state = folder / PROJECT, folder / "origin.git", folder / "state"
        if kind:
            source = kit.home / kind
            shutil.copytree(source, folder)
            config = self.at / ".git" / "config"
            put(config, config.read_text("utf-8").replace((source / "origin.git").as_posix(), self.origin.as_posix()))
        self.state.mkdir(parents=True, exist_ok=True)
        self.env = {"PATH": str(kit.fakes) + os.pathsep + ctx.env["PATH"], "GH_STATE": self.state.as_posix(),
                    "ALERTS": (self.state / "alerts").as_posix(), "CC_GITFLOW_REGULATOR_JOBS_DIR": (self.state / "jobs").as_posix(),
                    "GIT_AUTHOR_NAME": "Lab", "GIT_AUTHOR_EMAIL": "lab@example.invalid",
                    "GIT_COMMITTER_NAME": "Lab", "GIT_COMMITTER_EMAIL": "lab@example.invalid"}
        if kind:
            self.git("status")                     # copied files have new inodes; let git take note

    # git
    def tried(self, *args, at=None):
        # The machine's own PATH: the check's own git steps never go through a stand-in.
        return self.ctx.run(["git", *args], at or self.at, 180, env={k: v for k, v in self.env.items() if k != "PATH"})

    def git(self, *args, at=None):
        done = self.tried(*args, at=at)
        if done["exit"] != 0:
            raise RuntimeError(f"git {' '.join(map(str, args))}: {done['err'].strip()}")
        return done["out"].rstrip("\n")

    def sha(self, name, at=None):
        """The commit a name stands for, or "" when there is no such name."""
        return self.tried("rev-parse", "-q", "--verify", name + "^{commit}", at=at)["out"].strip()

    def has(self, branch):
        return bool(self.sha("refs/heads/" + branch))

    def on_origin(self, branch):
        return self.sha("refs/heads/" + branch, at=self.origin)

    def tag_on_origin(self, tag):
        return self.sha("refs/tags/" + tag, at=self.origin)

    def branch(self, at=None):
        return self.git("branch", "--show-current", at=at)

    def setting(self, key):
        return self.tried("config", "--get", key)["out"].strip()

    def inside(self, commit, branch):
        return self.tried("merge-base", "--is-ancestor", commit, branch)["exit"] == 0

    def shows(self, ref, file):
        return self.tried("show", f"{ref}:{file}")["out"]

    def refs(self):
        """Everything a read-only step must leave alone, here and on origin."""
        return self.git("for-each-ref"), self.branch(), self.git("status", "--porcelain"), self.origin_refs()

    def own_refs(self):
        """The same without the copies of origin's branches, which any fetch may update: git 2.48
        and later also adds origin/HEAD."""
        return self.git("for-each-ref", "refs/heads", "refs/tags"), *self.refs()[1:]

    def origin_refs(self):
        return self.git("for-each-ref", at=self.origin)

    # files and commits
    def write(self, name, text, at=None):
        return put((at or self.at) / name, text)

    def read(self, name, at=None):
        path = (at or self.at) / name
        return path.read_bytes().decode("utf-8") if path.exists() else ""

    def commit(self, message, file=None, text="x\n", at=None):
        if file:
            self.write(file, text, at)
        self.git("add", "-A", at=at)
        self.git("commit", "-q", "--allow-empty", "-m", message, at=at)
        return self.sha("HEAD", at=at)

    def merge(self, branch, into=None):
        if into:
            self.git("switch", "-q", into)
        self.git("merge", "-q", "--no-ff", "--no-edit", branch)

    def feature(self, name, base="develop"):
        """A finished feature branch, not checked out anywhere."""
        before = self.branch()
        self.git("switch", "-q", "-c", f"feature/{name}", base)
        self.commit(f"feat: {name}", f"{name}.md", name + "\n")
        self.git("switch", "-q", before)

    def tree(self, name, base="develop", branch=None, commit=True):
        """A worktree as Claude Code and the plugin leave it: .claude/worktrees/<name> on feature/<name>."""
        path, branch = self.at / TREES / name, branch or f"feature/{name}"
        self.git("worktree", "add", "-q", path.as_posix(), "-b", branch, base)
        self.write(".git/info/exclude", ".claude/worktrees/\n")
        if commit:
            self.commit(f"add {name}", f"{name}.txt", name + "\n", at=path)
        if branch.startswith("feature/"):
            self.git("config", f"gitflow.branch.{branch}.base", base)
        return path

    def fresh_tree(self, name):
        """A worktree as Claude Code makes it, before the plugin has seen it."""
        return self.tree(name, "main", f"worktree-{name}", commit=False)

    def other_clone(self):
        other = self.folder / f"other-{time.monotonic_ns()}"
        self.git("clone", "-q", self.origin.as_posix(), other.as_posix(), at=self.folder)
        return other

    def teammate(self, branch, message="feat: from a teammate", file="mate.md", start=None):
        """Someone else pushes a commit to origin; this clone has not fetched it."""
        other = self.other_clone()
        self.git("switch", "-q", *(["-c", branch, "origin/" + start] if start else [branch]), at=other)
        sha = self.commit(message, file, at=other)
        self.git("push", "-q", "origin", branch, at=other)
        return sha

    def github_merges(self, base, head, squash=False, prefer=None):
        """Play GitHub merging the open PR from head into base."""
        other = self.other_clone()
        self.git("switch", "-q", base, at=other)
        if squash:
            self.git("merge", "-q", "--squash", "origin/" + head, at=other)
            self.git("commit", "-q", "-m", "squashed (#1)", at=other)
        else:
            self.git("merge", "-q", "--no-ff", *(["-X", prefer] if prefer else []), "-m", "Merge pull request #1", "origin/" + head, at=other)
        self.git("push", "-q", "origin", base, at=other)
        pull = f"{base}-{head}".replace("/", "_")
        if (self.state / f"pr-open-{pull}").exists():
            (self.state / f"pr-open-{pull}").replace(self.state / f"pr-merged-{pull}")
        return self.sha("HEAD", at=other)

    def lose_origin(self):
        """Origin cannot be reached any more, as when offline."""
        self.git("remote", "set-url", "origin", (self.folder / "nowhere.git").as_posix())

    # the plugin
    def script(self, name, *args, at=None, stdin=None, **env):
        """Run one of the plugin's scripts the way hooks and commands do."""
        path = (self.kit.plugin / "scripts" / name).as_posix()
        return readable(self.ctx.run([self.kit.bash, path, *args], at or self.at, 240, stdin, {**self.env, **env}))

    def start(self, *args, **more):
        return self.script("start-feature.sh", *args, **more)

    def finish(self, *args, **more):
        return self.script("finish-feature.sh", *args, **more)

    def start_release(self, *args, **more):
        return self.script("start-release.sh", "release", *args, **more)

    def finish_release(self, *args, **more):
        return self.script("finish-release.sh", "release", *args, **more)

    def start_hotfix(self, *args, **more):
        return self.script("start-release.sh", "hotfix", *args, **more)

    def finish_hotfix(self, *args, **more):
        return self.script("finish-release.sh", "hotfix", *args, **more)

    def prune(self, *args, **more):
        return self.script("prune-merged.sh", *args, **more)

    def hook(self, mode, folder, at=None, **env):
        fed = json.dumps({"session_id": "s", "cwd": str(folder), "hook_event_name": "PostToolUse", "tool_name": "EnterWorktree"})
        return self.script("cc-gitflow-regulator.sh", mode, at=at, stdin=fed, **env)

    def session_start(self, folder=None, **env):
        return self.prune("session", at=self.folder, stdin=json.dumps({"cwd": str(folder or self.at), "source": "startup"}), **env)

    def gh_log(self):
        log = self.state / "log"
        return log.read_text("utf-8") if log.exists() else ""

    def prs_opened(self):
        return self.gh_log().count("gh pr create")


def readable(done):
    """Adds "all": both output streams, with runs of spaces evened out."""
    done["all"] = "\n".join(re.sub(r"[ \t]+", " ", line).strip() for line in (done["out"] + "\n" + done["err"]).splitlines())
    return done


class Case:
    """Collects what went wrong in one check."""

    def __init__(self, ctx, kit):
        self.ctx, self.kit, self.count, self.problems, self.outputs = ctx, kit, 0, [], []

    def verdict(self):
        """The lab keeps the end of a long message, so what the scripts said comes first and the facts last."""
        facts = [p if len(p) <= 400 else p[:300] + " ... " + p[-95:] for p in self.problems[:6]]
        if len(self.problems) > 6:
            facts.append(f"and {len(self.problems) - 6} more")
        return "\n".join([*self.outputs[:3], *facts]) or None

    def repo(self, kind="plain"):
        self.count += 1
        return Repo(self.ctx, self.kit, self.ctx.home / f"r{self.count}", kind)

    def want(self, good, problem):
        if not good:
            self.problems.append(problem)

    def same(self, got, wanted, what):
        if got == wanted:
            return
        if isinstance(got, tuple) and isinstance(wanted, tuple) and len(got) == len(wanted):
            pairs = [(w, g, f" (value {n} of {len(got)})") for n, (w, g) in enumerate(zip(wanted, got), 1) if w != g]
        else:
            pairs = [(wanted, got, "")]
        for w, g, place in pairs:                    # of long texts, only the lines that differ
            if isinstance(w, str) and isinstance(g, str) and "\n" in w + g and set(w.splitlines()) != set(g.splitlines()):
                w, g = ([line for line in one.splitlines() if line not in other.splitlines()] for one, other in ((w, g), (g, w)))
            self.problems.append(f"{what}{place}: expected {w!r}, got {g!r}")

    def tells(self, what, done, code, *texts, never=()):
        """The exit code, and what the user gets to read."""
        before = len(self.problems)
        if done["exit"] != code:
            self.problems.append(f"{what}: exit code {done['exit']}, expected {code}")
        for text in texts:
            if not (text.search(done["all"]) if isinstance(text, re.Pattern) else text in done["all"]):
                self.problems.append(f"{what}: does not say {getattr(text, 'pattern', text)!r}")
        for text in never:
            if text in done["all"]:
                self.problems.append(f"{what}: should not say {text!r}")
        if len(self.problems) > before:
            self.outputs.append(f"[{what} said: {done['all'].strip()[-600:]}]")

    def silent(self, what, done):
        self.want(done["exit"] == 0 and not done["all"].strip(), f"{what}: expected silence and exit code 0, got {done['exit']}: {done['all'].strip()[-300:]}")

    def message(self, what, done):
        """The one JSON object a hook printed."""
        self.want(done["exit"] == 0, f"{what}: exit code {done['exit']}, a hook must always end with 0")
        try:
            return json.loads(done["out"])
        except ValueError:
            self.problems.append(f"{what}: did not print valid JSON: {done['all'].strip()[-300:]!r}")
            return {}


# --- running them together ------------------------------------------------------------------

STARTED, LOCK = {}, threading.Lock()


def shared(function):
    """Register a check. The first one called starts them all: the real Claude Code session by
    itself, because Claude Code gives a session-end hook only 1.5 s, then the others in threads."""
    @functools.wraps(function)
    def check(ctx):
        home = ctx.home.parent
        with LOCK:
            if home not in STARTED:
                env = without_powershell(home / "path", ctx.env)
                kit = Kit(type(ctx)(ctx.root, home, env, ctx.system), home / "kit")
                pool = ThreadPoolExecutor(min(8, 2 * (os.cpu_count() or 2)))
                STARTED[home] = {}
                for one in CHECKS:
                    STARTED[home][one.__name__] = pool.submit(alone, one.__wrapped__, type(ctx)(ctx.root, home / one.__name__, env, ctx.system), kit)
                    if one is CHECKS[0]:
                        wait(STARTED[home].values())
                pool.shutdown(wait=False)
        return STARTED[home][function.__name__].result()
    CHECKS.append(check)
    return check


def alone(function, ctx, kit):
    ctx.home.mkdir(parents=True, exist_ok=True)
    case = Case(ctx, kit)
    try:
        function(case)
    except RuntimeError as error:                 # a git step of the check's own story failed
        case.problems.append(f"could not go on: {error}")
    return case.verdict()


# =========================== inside Claude Code ===========================================

@shared
def claude_session_follows_gitflow(case):
    """In a real Claude Code session: merged branches are pruned, a new worktree gets a feature branch off develop, and the branch is free at the end"""
    r = case.repo()
    r.feature("old")
    r.git("push", "-q", "origin", "feature/old")
    r.github_merges("develop", "feature/old")
    ahead = r.git("commit-tree", "develop^{tree}", "-p", "develop", "-m", "develop moves ahead")
    r.git("update-ref", "refs/heads/develop", ahead)
    steps = [("EnterWorktree", {"name": "login"}),
             ("Bash", {"command": "echo hi > login.md && git add login.md && git commit -q -m 'feat: login'", "description": "Commit"})]
    seen = case.ctx.session(steps, r.at)
    offered = set((seen["init"] or {}).get("slash_commands") or [])
    names = "start-feature new-feature finish-feature finish-branch start-release new-release finish-release start-hotfix new-hotfix finish-hotfix".split()
    missing = [n for n in names if f"cc-gitflow-regulator:{n}" not in offered]
    case.want(not missing, f"commands not offered: {missing}")
    case.want(not r.has("feature/old"), "the merged feature/old was not deleted at session start")
    case.want("feature/old" in json.dumps(seen["hook_events"]), "the session start did not say that it deleted feature/old")
    case.want(r.has("feature/login") and not r.has("worktree-login"), "the worktree branch was not renamed to feature/login: " + r.git("branch", "--list"))
    if r.has("feature/login"):
        case.want(r.inside(ahead, "feature/login"), "feature/login does not start at develop")
        case.same(r.git("log", "-1", "--format=%s", "feature/login"), "feat: login", "last commit on feature/login")
    path = r.at / TREES / "login"
    case.want(path.is_dir(), "the worktree is gone after the session")
    # 1.3.0 really fails this on Windows: its session-end hook first waits for the PowerShell alert
    # and only then frees the branch, and Claude Code cancels that hook after 1.5 s.
    if path.is_dir():
        case.same(r.branch(at=path), "", "branch still held by the worktree after the session")
    for event in seen["hooks_log"]:
        case.want(event["exit"] == 0, f"the {event['event']} hook ended with {event['exit']}")
    # A resumed session prunes too.
    r.feature("later")
    r.git("push", "-q", "origin", "feature/later")
    r.github_merges("develop", "feature/later")
    case.ctx.session([], r.at, more=["--continue"])
    case.want(not r.has("feature/later"), "resuming a session did not delete the merged feature/later")


@shared
def hooks_are_wired_as_documented(case):
    """Each hook runs from a plugin folder with spaces, and the finished-work alert does not hold up the answer"""
    r = case.repo()
    hooks = json.loads((case.kit.plugin / "hooks" / "hooks.json").read_text("utf-8"))["hooks"]
    case.same(sorted(hooks), ["PostToolUse", "SessionEnd", "SessionStart", "Stop"], "events with a hook")
    case.want(all(one.get("async") is True for group in hooks.get("Stop", []) for one in group["hooks"]), "the Stop hook is not async")
    for event, fits, others in (("SessionStart", ("startup", "resume"), ("clear", "compact")), ("PostToolUse", ("EnterWorktree",), ("ExitWorktree", "Bash"))):
        matcher = "|".join(f"(?:{group.get('matcher') or '.*'})" for group in hooks.get(event, []))
        case.want(all(re.fullmatch(matcher, f) for f in fits) and not any(re.fullmatch(matcher, o) for o in others), f"the {event} hook runs for {matcher!r}, not for {fits}")
    env = {**r.env, "CLAUDE_PLUGIN_ROOT": case.kit.plugin.as_posix()}
    for event, groups in hooks.items():
        for one in (h for g in groups for h in g["hooks"]):
            done = case.ctx.run([case.kit.bash, "-c", one["command"]], r.at, 120, json.dumps({"cwd": str(r.at)}), env)
            case.silent(f"{event} hook in an ordinary checkout", readable(done))


@shared
def commands_point_at_real_scripts(case):
    """Every file the commands tell Claude to use is there, and the scripts explain themselves when called wrongly"""
    root = case.kit.plugin
    for file in sorted((root / "commands").glob("*.md")):
        text = file.read_text("utf-8")
        for target in re.findall(r"\$\{CLAUDE_PLUGIN_ROOT\}/([\w./-]+)", text):
            case.want((root / target.rstrip(".")).is_file(), f"{file.name} names {target}, which is not there")
        case.want("Bash(bash:*)" in text, f"{file.name} may not run bash")
        if "This is an alias" in text or file.name == "start-hotfix.md":
            case.want("$ARGUMENTS" in text, f"{file.name} drops the arguments")
    r = case.repo()
    for name, usage, good in (("start-feature.sh", "plan|start", ["plan", "x"]), ("finish-feature.sh", "delete-remote <branch> <sha>", ["plan"]),
                              ("start-release.sh", "release|hotfix plan|start", ["release", "plan"]), ("finish-release.sh", "plan|finish|sync-main|publish", ["release", "plan"]),
                              ("prune-merged.sh", "plan|run|session", ["plan"])):
        case.tells(f"{name} without arguments", r.script(name), 2, "usage: ", usage)
        case.tells(f"{name} outside a repository", r.script(name, *good, at=r.folder), 2, "not inside a git repository")
    case.tells("start-release.sh with a wrong type", r.script("start-release.sh", "feature", "plan"), 2, "usage: ")
    case.tells("finish-release.sh with a wrong type", r.script("finish-release.sh", "feature", "plan"), 2, "usage: ")
    case.tells("finish-release.sh with a wrong mode", r.finish_release("land"), 2, "usage: ")


@shared
def scripts_survive_a_windows_checkout(case):
    """The scripts still run after a checkout by a git that turns line endings into Windows ones, as Git for Windows does by default"""
    for file in sorted((case.kit.plugin / "scripts").glob("*.sh")):
        case.want(b"\r\n" not in file.read_bytes(), f"{file.name} was installed with Windows line endings, which bash cannot run")
    r = case.repo()
    source, copy = r.folder / "source", r.folder / "checkout"
    shutil.copytree(case.kit.plugin, source)
    r.git("init", "-q", "-b", "main", at=source)
    r.git("-c", "core.autocrlf=false", "add", "-A", at=source)
    r.git("-c", "core.autocrlf=false", "commit", "-q", "-m", "plugin", at=source)
    r.git("clone", "-q", "-c", "core.autocrlf=true", source.as_posix(), copy.as_posix(), at=r.folder)
    broken = [file.name for file in sorted((copy / "scripts").glob("*.sh")) if b"\r\n" in file.read_bytes()]
    case.want(not broken, f"checked out with Windows line endings, which bash cannot run: {broken}")


# =========================== hooks: rename ================================================

@shared
def new_worktree_becomes_feature_branch(case):
    """A new worktree's branch is renamed to feature/<name> and starts at develop"""
    r = case.repo()
    r.git("switch", "-q", "develop")
    tip = r.commit("feat: develop moves ahead", "ahead.md")
    r.git("switch", "-q", "main")
    tree = r.fresh_tree("login")
    r.write(".git/info/exclude", "# mine\n")
    said = case.message("rename", r.hook("rename", tree))
    case.same(r.branch(at=tree), "feature/login", "branch in the worktree")
    case.want(not r.has("worktree-login"), "the old branch name is still there")
    case.same(r.sha("HEAD", at=tree), tip, "commit the new feature starts at")
    case.want((tree / "ahead.md").exists(), "the files of develop are not in the worktree")
    told = said.get("hookSpecificOutput", {})
    case.same(told.get("hookEventName"), "PostToolUse", "hookEventName")
    for text in ("worktree-login", "feature/login", "re-forked from develop"):
        case.want(text in told.get("additionalContext", ""), f"Claude is not told {text!r}: {told}")
    for text in ("feature/login", "develop"):
        case.want(text in said.get("systemMessage", ""), f"the user is not told {text!r}: {said.get('systemMessage')!r}")
    case.same((r.branch(), r.sha("main")), ("main", r.on_origin("main")), "the main checkout")
    # Without this, `git add -A` would record the worktree as a broken submodule.
    r.hook("rename", tree)
    case.same(r.read(".git/info/exclude"), "# mine\n.claude/worktrees/\n", "exclude file after two renames")
    case.same(r.git("status", "--porcelain"), "", "git status in the main checkout")
    case.want(not r.on_origin("feature/login"), "the hook pushed the branch")


@shared
def worktree_with_work_is_never_reset(case):
    """Renaming a worktree that already has commits or unsaved files leaves them alone"""
    r = case.repo()
    r.git("switch", "-q", "develop")
    r.commit("feat: develop moves ahead", "ahead.md")
    r.git("switch", "-q", "main")
    tree = r.tree("busy", "main", "worktree-busy")
    before = r.sha("HEAD", at=tree)
    said = case.message("rename", r.hook("rename", tree))
    case.same((r.branch(at=tree), r.sha("HEAD", at=tree)), ("feature/busy", before), "worktree with a commit")
    case.want("re-forked" not in json.dumps(said), "claims to have re-forked a worktree it left alone")
    case.silent("entering the same worktree again", r.hook("rename", tree))
    case.same(r.sha("HEAD", at=tree), before, "commit after entering it again")
    dirty = r.fresh_tree("dirty")
    r.write("notes.txt", "mine\n", dirty)
    r.hook("rename", dirty)
    case.same((r.branch(at=dirty), r.sha("HEAD", at=dirty), r.read("notes.txt", dirty)), ("feature/dirty", r.sha("main"), "mine\n"), "worktree with an unsaved file")
    # Commits that were taken back still show that the branch is in use.
    back = r.tree("back", "main", "worktree-back")
    r.git("reset", "-q", "--hard", "HEAD~1", at=back)
    r.hook("rename", back)
    case.same(r.sha("HEAD", at=back), r.sha("main"), "worktree that is not fresh any more")
    r.git("switch", "-q", "--detach", at=tree)
    case.silent("a worktree on no branch", r.hook("rename", tree))
    case.same(r.sha("HEAD", at=tree), before, "commit of the worktree on no branch")


@shared
def rename_respects_names_and_prefix(case):
    """Branches with a gitflow name keep it, other names get the configured prefix, and a taken name is reported"""
    r = case.repo()
    for branch in ("feature/a", "release/1.0.0", "hotfix/1.0.1", "bugfix/b"):
        tree = r.tree(branch.replace("/", "-"), "main", branch, commit=False)
        case.silent(f"rename of {branch}", r.hook("rename", tree))
        case.same(r.branch(at=tree), branch, "branch")
    plain = r.tree("plain", "main", "try-this", commit=False)
    r.hook("rename", plain)
    case.same(r.branch(at=plain), "feature/try-this", "branch that had an ordinary name")
    mine = r.fresh_tree("mine")
    case.message("rename with a prefix of my own", r.hook("rename", mine, CC_GITFLOW_REGULATOR_PREFIX="feat/"))
    case.same(r.branch(at=mine), "feat/mine", "branch with CC_GITFLOW_REGULATOR_PREFIX=feat/")
    case.silent("rename with that prefix again", r.hook("rename", mine, CC_GITFLOW_REGULATOR_PREFIX="feat/"))
    r.git("branch", "feature/taken", "main")
    taken = r.fresh_tree("taken")
    said = case.message("rename to a taken name", r.hook("rename", taken))
    case.want("could not rename worktree-taken to feature/taken" in said.get("systemMessage", ""), f"a taken name is reported as {said}")
    case.same(r.branch(at=taken), "worktree-taken", "branch whose new name was taken")
    said = case.message("rename with quotes in the prefix", r.hook("rename", r.fresh_tree("odd"), CC_GITFLOW_REGULATOR_PREFIX='we"ird\\'))
    case.want('we"ird\\odd' in said.get("systemMessage", ""), f"the odd prefix came out as {said}")


@shared
def worktree_base_is_found(case):
    """The branch new worktrees start from: the setting, git-flow's own setting, develop, dev, then origin's copies"""
    r = case.repo()
    tips = {"main": r.sha("main")}
    for name, ref in (("chosen", "heads"), ("trunk", "heads"), ("develop", "heads"), ("dev", "heads"), ("origin/develop", "remotes"), ("origin/dev", "remotes")):
        tips[name] = r.git("commit-tree", "main^{tree}", "-p", "main", "-m", name)
        r.git("update-ref", f"refs/{ref}/{name}", tips[name])

    def forks_from(name, wanted, **env):
        tree = r.fresh_tree(name)
        r.hook("rename", tree, **env)
        case.same((r.sha("HEAD", at=tree), r.branch(at=tree)), (tips[wanted], f"feature/{name}"), f"a worktree that should start from {wanted}")

    r.git("config", "gitflow.branch.develop", "trunk")
    forks_from("a", "chosen", CC_GITFLOW_REGULATOR_BASE="chosen")
    forks_from("b", "main", CC_GITFLOW_REGULATOR_BASE="no-such-branch")
    forks_from("c", "trunk")
    r.git("config", "gitflow.branch.develop", "no-such-branch")
    forks_from("d", "develop")
    for name, gone, following in (("e", "refs/heads/develop", "dev"), ("f", "refs/heads/dev", "origin/develop"), ("g", "refs/remotes/origin/develop", "origin/dev"), ("h", "refs/remotes/origin/dev", "main")):
        r.git("update-ref", "-d", gone)
        forks_from(name, following)


@shared
def hooks_find_the_worktree(case):
    """The hooks find the worktree from Windows and Unix paths, with or without jq, and from the current folder"""
    r = case.repo()

    def renamed(name, told, at, **env):
        tree = r.fresh_tree(name)
        r.script("cc-gitflow-regulator.sh", "rename", at=at or tree, stdin=told(str(tree)), **env)
        case.same(r.branch(at=tree), f"feature/{name}", f"branch after the hook was told {told('<worktree>')}")

    renamed("a", lambda p: json.dumps({"cwd": p.replace("/", "\\"), "x": 1}), r.folder)
    renamed("b", lambda p: "{}", None)
    if case.ctx.system != "linux":
        return
    path = str(case.kit.fakes) + os.pathsep + tools_without(r.folder / "no-jq", case.ctx.env, {"jq"})
    renamed("c", lambda p: json.dumps({"session_id": "s", "cwd": p, "tool_name": "EnterWorktree"}), r.folder, PATH=path)
    renamed("d", lambda p: json.dumps({"cwd": p.replace("/", "\\"), "x": 1}), r.folder, PATH=path)
    renamed("e", lambda p: json.dumps({"x": 1, "cwd": p}, indent=1, separators=(",", " : ")), r.folder, PATH=path)


@shared
def hooks_leave_other_folders_alone(case):
    """The worktree hooks do nothing outside .claude/worktrees and never break a session"""
    r = case.repo()
    outside = r.folder / "own tree"
    r.git("worktree", "add", "-q", outside.as_posix(), "-b", "worktree-own", "main")
    odd = r.folder / TREES / "plain"
    odd.mkdir(parents=True)
    before = r.refs()
    for mode in ("rename", "notify", "end"):
        for place in (r.at, outside, odd, r.folder / TREES / "gone"):
            case.silent(f"{mode} in {place.name}", r.hook(mode, place, at=r.folder))
        case.silent(f"{mode} fed nonsense", r.script("cc-gitflow-regulator.sh", mode, stdin="not json"))
    case.same(r.refs(), before, "branches")
    case.same(r.branch(at=outside), "worktree-own", "branch of a worktree I made myself")


# =========================== hooks: notify and end ========================================

def watch(r, tool=None):
    """Catch desktop alerts: the stand-in for this system's notifier logs instead."""
    tool = tool or {"windows": "powershell.exe", "mac": "osascript"}.get(r.ctx.system, "notify-send")
    program(r.folder / "alerting", tool, NOTIFIER.replace("NAME", tool))
    r.env["PATH"] = str(r.folder / "alerting") + os.pathsep + r.env["PATH"]


def alerts(r):
    log = r.state / "alerts"
    return log.read_text("utf-8").splitlines() if log.exists() else []


@shared
def alert_comes_once_per_new_work(case):
    """One desktop alert per batch of new committed work: none for a fresh, unsaved or already announced state"""
    r = case.repo()
    watch(r)
    tree = r.fresh_tree("n")
    r.hook("rename", tree)
    case.silent("notify", r.hook("notify", tree))
    case.same(len(alerts(r)), 0, "alerts right after the worktree was made")
    r.commit("feat: x", "x.md", at=tree)
    r.write("y.md", "y\n", tree)
    r.hook("notify", tree)
    case.same(len(alerts(r)), 0, "alerts while a file is not committed")
    (tree / "y.md").unlink()
    case.silent("notify", r.hook("notify", tree))
    seen = alerts(r)
    case.same(len(seen), 1, "alerts for a new commit")
    for text in ("Claude: work ready", PROJECT, "feature/n", "ready to review"):
        case.want(text in " ".join(seen), f"the alert does not say {text!r}: {seen}")
    r.hook("notify", tree)
    case.same(len(alerts(r)), 1, "alerts for the same commit again")
    r.commit("feat: z", at=tree)
    r.commit("feat: zz", at=tree)
    r.hook("notify", tree)
    case.same(len(alerts(r)), 2, "alerts after two more commits")
    r.hook("end", tree)
    case.same(len(alerts(r)), 2, "alerts at the end of a session when all was announced")
    case.want(not r.on_origin("feature/n"), "a hook pushed the branch")
    r.hook("notify", r.tree("m"))
    case.same(len(alerts(r)), 3, "alerts after work in a second worktree")


@shared
def alert_works_on_each_desktop(case):
    """The alert reaches Windows, Mac and Linux desktops, also with quotes in a name, and a broken notifier hurts nobody"""
    if case.ctx.system != "linux":
        return                                    # elsewhere the real notifier is always found first
    for tool in NOTIFIERS:
        r = case.repo()
        watch(r, tool)
        r.hook("end", r.tree("q", "main", 'feature/q"q'))
        case.same(len(alerts(r)), 1, f"alerts through {tool}")
        seen = " ".join(alerts(r))
        case.want(tool in seen and "Claude: work ready" in seen, f"{tool} was not used: {seen!r}")
        case.want(('q\\"q' if tool == "osascript" else 'q"q') in seen, f"{tool} got the branch as {seen!r}")
    r = case.repo()
    watch(r)
    program(r.folder / "alerting", "notify-send", "#!/usr/bin/env bash\necho broken >&2; exit 1\n")
    tree = r.tree("z")
    case.silent("end with a broken notifier", r.hook("end", tree))
    case.same(r.branch(at=tree), "", "branch held after the session")


@shared
def session_end_frees_the_branch(case):
    """At session end the worktree lets go of its branch, so other git programs can use it; unsaved work keeps it"""
    r = case.repo()
    watch(r)
    tree = r.tree("e")
    tip = r.sha("HEAD", at=tree)
    case.silent("end", r.hook("end", tree))
    case.same(len(alerts(r)), 1, "alerts for work not announced yet")
    case.same((r.branch(at=tree), r.sha("HEAD", at=tree), r.sha("feature/e")), ("", tip, tip), "the worktree after the session")
    case.want(r.tried("switch", "-q", "feature/e")["exit"] == 0, "the branch cannot be checked out in the main checkout")
    case.silent("end once more", r.hook("end", tree))
    case.same(len(alerts(r)), 1, "alerts after ending twice")
    dirty = r.tree("d")
    r.write("d.txt", "changed\n", dirty)
    case.silent("end with unsaved work", r.hook("end", dirty))
    case.same((r.branch(at=dirty), r.read("d.txt", dirty)), ("feature/d", "changed\n"), "worktree with unsaved work")
    case.same(len(alerts(r)), 1, "alerts for unsaved work")
    held = r.tree("s")
    r.hook("notify", held)
    case.same(r.branch(at=held), "feature/s", "branch after an ordinary turn (only the session end lets go)")
    case.want(not any(r.on_origin(b) for b in ("feature/e", "feature/d", "feature/s")), "a hook pushed a branch")


# =========================== hooks: prune =================================================

@shared
def prune_deletes_only_landed_branches(case):
    """Cleaning up deletes branches whose work is on origin's develop or main, and nothing else"""
    r = case.repo()
    r.feature("quick")
    r.git("switch", "-q", "develop")
    r.git("merge", "-q", "--ff-only", "feature/quick")      # on develop's own line: looks like a branch just cut
    early = r.sha("develop")
    for name in ("done", "busy", "lent", "old"):
        r.feature(name)
        r.merge(f"feature/{name}")
    r.feature("squashed")
    r.git("merge", "-q", "--squash", "feature/squashed")
    r.git("commit", "-q", "-m", "squashed")
    r.git("branch", "-m", "feature/old", "dev")              # merged work under a long-lived name
    r.git("config", "gitflow.branch.feature/done.base", "develop")
    tree = r.at / TREES / "busy"
    r.git("worktree", "add", "-q", tree.as_posix(), "feature/busy")
    r.git("worktree", "add", "-q", (r.folder / "lent").as_posix(), "feature/lent")
    r.git("switch", "-q", "-c", "hotfix/0.0.1", "main")
    r.commit("fix: urgent", "fix.md")
    r.merge("hotfix/0.0.1", into="main")
    r.git("push", "-q", "origin", "main", "develop", "feature/done")
    r.git("branch", "feature/fresh", "develop")
    r.git("branch", "feature/fresh-main", "main")
    r.git("branch", "feature/early", early)
    r.git("switch", "-q", "main")
    for number in (1, 2):                         # main's own commits, on origin only by way of develop
        r.commit(f"chore: main {number}")
    r.git("branch", "feature/early-main", "main~1")
    r.merge("main", into="develop")
    r.git("push", "-q", "origin", "develop")
    r.feature("wip")
    r.feature("unpushed")
    r.merge("feature/unpushed")
    before = r.own_refs()                         # the plan fetches first, as the script's header says
    case.tells("plan", r.prune("plan"), 0, "plan: delete feature/done (in origin/develop)", "plan: delete hotfix/0.0.1", "feature/busy is merged but checked out",
               never=["delete feature/wip", "delete feature/fresh", "delete feature/early", "delete feature/unpushed", "delete dev", "delete feature/busy"])
    case.same(r.own_refs(), before, "branches after a plan")
    case.tells("run", r.prune("run"), 0, "deleted feature/done (its work is in origin/develop)", "deleted hotfix/0.0.1",
               re.compile(r"feature/busy is merged but checked out at .*busy.*/finish-feature feature/busy"),
               re.compile(r"feature/lent is merged but checked out at .*lent.*switch off it"))
    left = set(r.git("for-each-ref", "--format=%(refname:short)", "refs/heads").split())
    case.same(left, {"main", "develop", "dev", *("feature/" + n for n in "quick squashed busy lent fresh fresh-main early early-main wip unpushed".split())}, "branches left")
    case.want(tree.is_dir(), "a worktree was removed")
    case.same(r.origin_refs(), before[-1], "origin")
    case.same(r.setting("gitflow.branch.feature/done.base"), "", "the deleted branch's recorded base in git config")
    case.tells("run with nothing left to do", r.prune("run", at=tree), 0, never=["deleted "])


def merged_on_github(r, name):
    r.feature(name)
    r.git("push", "-q", "origin", f"feature/{name}")
    r.github_merges("develop", f"feature/{name}")


@shared
def session_start_prunes_what_github_merged(case):
    """Starting a session fetches origin, deletes branches GitHub merged and says so once; it can be switched off"""
    r = case.repo()
    merged_on_github(r, "pr")
    merged_on_github(r, "two")
    (r.at / "sub dir").mkdir()
    said = case.message("session start", r.session_start(r.at / "sub dir")).get("systemMessage", "")
    case.want("feature/pr" in said and "feature/two" in said and said.startswith("gitflow: deleted"), f"the user is told {said!r}")
    case.want(not r.has("feature/pr") and not r.has("feature/two"), "the merged branches are still there")
    case.want(r.on_origin("feature/pr"), "the branch was deleted on origin too")
    case.silent("session start with nothing to do", r.session_start())
    merged_on_github(r, "off")
    for value in ("0", "off", "FALSE", "no"):
        case.silent(f"session start with CC_GITFLOW_REGULATOR_PRUNE={value}", r.session_start(CC_GITFLOW_REGULATOR_PRUNE=value))
    r.git("config", "gitflow.prune", "false")
    case.silent("session start with gitflow.prune=false", r.session_start())
    case.want(r.has("feature/off"), "a switched-off cleanup deleted a branch")
    r.session_start(CC_GITFLOW_REGULATOR_PRUNE="1")
    case.want(not r.has("feature/off"), "CC_GITFLOW_REGULATOR_PRUNE=1 did not win over gitflow.prune=false")
    r.git("config", "gitflow.prune", "true")
    merged_on_github(r, "held")
    r.git("switch", "-q", "feature/held")
    said = case.message("session start on a merged branch", r.session_start()).get("systemMessage", "")
    case.want("feature/held is merged but checked out" in said and r.has("feature/held"), f"on a merged branch the user is told {said!r}")


@shared
def session_start_survives_anything(case):
    """The session-start cleanup ends quietly with no repository, no origin, or an origin that cannot be reached"""
    r = case.repo()
    case.silent("outside a repository", r.session_start(r.folder))
    case.silent("in a folder that is gone", r.session_start(r.folder / "gone"))
    r.feature("known")
    r.merge("feature/known", into="develop")
    r.git("push", "-q", "origin", "develop")
    r.lose_origin()
    said = case.message("with an unreachable origin", r.session_start())
    case.want("deleted feature/known" in json.dumps(said), f"offline, a branch already known to be merged is not cleaned up: {said}")
    r.git("remote", "remove", "origin")
    case.silent("without an origin", r.session_start())
    case.tells("plan without an origin", r.prune("plan"), 0, "no origin remote")
    if case.ctx.system == "windows":
        return                                    # a file name there cannot hold a quote, and Git Bash puts its own tools first
    r = case.repo()
    r.git("switch", "-q", "-c", 'feature/say"hi', "develop")
    r.commit("feat: hi", "hi.md")
    r.git("push", "-q", "origin", 'feature/say"hi')
    r.git("switch", "-q", "main")
    r.github_merges("develop", 'feature/say"hi')
    said = case.message("a quote in a branch name", r.session_start())
    case.want('feature/say"hi' in said.get("systemMessage", ""), f"a quote in a branch name: {said}")
    # A hanging origin must not hold up the session: the fetch has a time limit below the hook's own 30 s.
    program(r.folder / "slow", "timeout", '#!/usr/bin/env bash\necho "$*" >> "$GH_STATE/timeout"\nexit 124\n')
    case.silent("a fetch that hangs", r.session_start(PATH=str(r.folder / "slow") + os.pathsep + r.env["PATH"]))
    limit = re.match(r"\D*(\d+)", r.read("timeout", r.state))
    case.want(limit and int(limit[1]) < 30, "the fetch at session start has no time limit")


@shared
def prune_knows_custom_long_lived_names(case):
    """Integration and production branches with names of their own are protected, and work that reached them counts as landed"""
    r = case.repo()
    for branch in ("trunk", "live", "next"):
        r.git("branch", branch, "develop")
        r.feature("for-" + branch, base=branch)
        r.merge("feature/for-" + branch, into=branch)
        r.git("push", "-q", "origin", branch)
        r.git("switch", "-q", "main")
    r.feature("spare", base="next")
    r.merge("feature/spare", into="next")
    r.git("push", "-q", "origin", "next")
    r.git("branch", "-q", "-D", "live")
    r.git("branch", "-m", "feature/spare", "live")           # merged work under a name that only the settings protect
    r.git("config", "gitflow.branch.develop", "trunk")
    r.git("config", "gitflow.branch.master", "live")
    r.git("switch", "-q", "main")
    case.tells("run", r.prune("run", CC_GITFLOW_REGULATOR_BASE="next"), 0, *(f"deleted feature/for-{b} (its work is in origin/{b})" for b in ("trunk", "live", "next")))
    case.want(all(r.has(b) for b in ("trunk", "live", "next", "develop", "main")), "a long-lived branch was deleted")


# =========================== start-feature ================================================

@shared
def feature_names_become_branch_names(case):
    """/start-feature turns any title into a tidy feature/ branch name and refuses empty ones"""
    r = case.repo()
    before = r.refs()
    for words, wanted in ((["Add Login Form"], "add-login-form"), (["add", "login", "form"], "add-login-form"), (["feature/Dark_Mode"], "dark-mode"), (["  Fix: the (big) bug!! #42 "], "fix-the-big-bug-42")):
        case.tells(f"plan {words}", r.start("plan", *words), 0, f"start will create feature/{wanted} from develop")
    case.tells("plan with a prefix of my own", r.start("plan", "feat/New Thing", CC_GITFLOW_REGULATOR_PREFIX="feat/"), 0, "start will create feat/new-thing from develop")
    for words in ([], ["!!!"], ["feature/"]):
        case.tells(f"plan {words}", r.start("plan", *words), 2, "provide a feature name")
    case.tells("an unknown flag", r.start("start", "x", "--skip-tests"), 2, "unknown flag --skip-tests")
    case.same(r.refs(), before, "branches after plans and refusals")


@shared
def start_feature_from_develop(case):
    """/start-feature branches off an up-to-date develop, switches to it, records the base and pushes nothing"""
    r = case.repo()
    r.git("branch", "bugfix/open", "develop")
    r.write("scratch.txt", "untracked\n")
    tip = r.teammate("develop")
    case.tells("plan before fetching", r.start("plan", "x"), 0, "up to date with origin/develop", "open work branches: bugfix/open", "test: none found", 'git config gitflow.testCommand "<command>"')
    r.git("fetch", "-q")
    before = r.refs()
    case.tells("plan", r.start("plan", "x"), 0, "develop is 1 commit(s) behind origin/develop", "will fast-forward it")
    case.same(r.refs(), before, "after a plan")
    case.tells("start", r.start("start", "x"), 0, "fast-forwarded develop by 1 commit(s)", "created feature/x from develop", "not pushed", "recorded base develop")
    case.same((r.branch(), r.sha("HEAD"), r.sha("develop")), ("feature/x", tip, tip), "after start")
    case.same(r.setting("gitflow.branch.feature/x.base"), "develop", "recorded base")
    case.same(r.read("scratch.txt"), "untracked\n", "an untracked file")
    case.same(r.origin_refs(), before[-1], "origin")
    case.tells("start again", r.start("start", "X"), 2, "feature/x already exists locally", "git switch feature/x")
    # develop checked out here: its files have to move along with the branch.
    r = case.repo()
    r.git("switch", "-q", "develop")
    tip = r.teammate("develop")
    case.tells("start while on develop", r.start("start", "y"), 0, "fast-forwarded develop by 1 commit(s)", "open work branches: (none)")
    case.same((r.sha("develop"), r.sha("HEAD"), r.git("status", "--porcelain")), (tip, tip, ""), "develop checked out here")
    r.git("switch", "-q", "--detach", "main")
    case.tells("start on a detached HEAD", r.start("start", "z"), 0, "created feature/z from develop", "open work branches: feature/y")
    case.same(r.sha("HEAD"), tip, "start of feature/z")


@shared
def start_feature_refusals(case):
    """/start-feature refuses to repeat existing work, here or on origin, or to carry unsaved changes along"""
    r = case.repo()
    r.teammate("feature/theirs", start="develop")
    case.tells("a branch a teammate just pushed", r.start("start", "theirs"), 2, "feature/theirs already exists on origin")
    case.want(not r.has("feature/theirs"), "a second feature/theirs was made")
    r.write("base.txt", "changed\n")
    case.tells("changed file", r.start("start", "other"), 2, "uncommitted changes", "/feature-dirty")
    case.tells("changed file, plan", r.start("plan", "other"), 2, "uncommitted changes")
    r.git("add", "base.txt")
    case.tells("staged file", r.start("start", "other"), 2, "uncommitted changes")
    case.same((r.has("feature/other"), r.branch(), r.read("base.txt")), (False, "main", "changed\n"), "after the refusals")


@shared
def start_feature_without_develop(case):
    """A project without develop gets one only when asked for, and one that exists on origin is picked up"""
    r = case.repo()
    r.git("branch", "-q", "-D", "develop")
    case.tells("plan, develop on origin only", r.start("plan", "x"), 0, "develop exists only on origin", "start will create feature/x from develop")
    case.want(not r.has("develop"), "a plan created develop")
    case.tells("start, develop on origin only", r.start("start", "x"), 0, "created local develop from origin/develop")
    case.same((r.sha("develop"), r.setting("branch.develop.merge")), (r.on_origin("develop"), "refs/heads/develop"), "develop taken from origin")
    r = case.repo()
    r.git("branch", "-q", "-D", "develop")
    r.git("push", "-q", "origin", "--delete", "develop")
    r.commit("feat: main moves", "m.md")
    case.tells("plan", r.start("plan", "x"), 0, "base MISSING", "--create-base to create develop from main")
    case.tells("start", r.start("start", "x"), 2, "no gitflow base branch", "--create-base")
    case.tells("plan --create-base", r.start("plan", "x", "--create-base"), 0, "will create develop from main")
    case.want(not r.has("develop") and not r.has("feature/x"), "a plan or a refused start made a branch")
    case.tells("start --create-base", r.start("start", "x", "--create-base"), 0, "created develop from main (local only", "created feature/x from develop")
    case.same((r.sha("develop"), r.branch(), r.on_origin("develop")), (r.sha("main"), "feature/x", ""), "after --create-base")
    r.git("branch", "-m", "main", "other")
    r.git("branch", "-q", "-D", "develop")
    case.tells("neither develop nor main", r.start("start", "y", "--create-base"), 2, "no trunk (main/master)")


@shared
def start_feature_base_settings(case):
    """/start-feature starts from the configured base: the variable first, then git-flow's setting, then develop, then dev"""
    r = case.repo()
    r.git("remote", "remove", "origin")
    for name in ("chosen", "trunk", "dev"):
        r.git("branch", name, r.git("commit-tree", "main^{tree}", "-p", "main", "-m", name))
    r.git("config", "gitflow.branch.develop", "trunk")
    for feature, base, env in (("a", "chosen", {"CC_GITFLOW_REGULATOR_BASE": "chosen"}), ("b", "trunk", {})):
        case.tells(f"start from {base}", r.start("start", feature, **env), 0, f"created feature/{feature} from {base}")
        case.same((r.sha("HEAD"), r.setting(f"gitflow.branch.feature/{feature}.base")), (r.sha(base), base), f"feature from {base}")
    case.tells("a base that is not there", r.start("start", "c", CC_GITFLOW_REGULATOR_BASE="nope"), 2, "CC_GITFLOW_REGULATOR_BASE=nope is not a local branch")
    r.git("config", "--unset", "gitflow.branch.develop")
    case.tells("develop before dev", r.start("plan", "d"), 0, "start will create feature/d from develop")
    r.git("branch", "-q", "-D", "develop")
    case.tells("dev when there is no develop", r.start("start", "d"), 0, "created feature/d from dev")
    r.git("branch", "-q", "-D", "dev")
    r.git("config", "gitflow.branch.develop", "main")
    case.tells("main as the integration branch", r.start("start", "e"), 0, "created feature/e from main", never=["MISSING"])


@shared
def start_feature_never_forces_develop(case):
    """A develop that is ahead, has diverged, is open elsewhere or cannot be compared is reported and left as it is"""
    r = case.repo()
    r.git("switch", "-q", "develop")
    mine = r.commit("feat: mine", "mine.md")
    case.tells("ahead", r.start("start", "a"), 0, "develop is 1 commit(s) ahead of origin/develop (unpushed)")
    r.teammate("develop")
    case.tells("diverged", r.start("start", "b"), 0, "warn: develop has diverged from origin/develop (1 ahead, 1 behind)")
    case.same((r.sha("develop"), r.sha("feature/b")), (mine, mine), "develop after it diverged")
    r = case.repo()
    r.git("switch", "-q", "develop")
    old = r.sha("develop")
    tree = r.tree("side", "main", "side", commit=False)
    r.teammate("develop")
    case.tells("develop checked out elsewhere", r.start("start", "c", at=tree), 0, "warn: develop is 1 behind origin/develop but checked out at")
    case.same((r.sha("develop"), r.git("status", "--porcelain")), (old, ""), "develop in the main checkout")
    case.same((r.branch(), r.branch(at=tree)), ("develop", "feature/c"), "where the new branch was checked out")
    r.lose_origin()
    case.tells("offline", r.start("start", "d"), 0, "warn: fetch from origin failed", "created feature/d")


@shared
def test_suites_are_detected(case):
    """The right test command is named for each kind of project"""
    r = case.repo()
    npm = {"package.json": '{"scripts": {"test" : "x"}}'}
    kinds = (
        ("npm", npm, ["test: npm run test (from package.json scripts.test)"]),
        ("yarn", {**npm, "yarn.lock": ""}, ["test: yarn run test"]),
        ("bun", {**npm, "bun.lock": ""}, ["test: bun run test"]),
        ("an older bun", {**npm, "bun.lockb": ""}, ["test: bun run test"]),
        ("npm's placeholder script", {"package.json": '{"scripts": {"test": "echo \\"Error: no test specified\\" && exit 1"}}'}, ["test: none found"]),
        ("pyproject.toml", {"pyproject.toml": "[tool.pytest.ini_options]\n"}, ["test: pytest"]),
        ("setup.cfg", {"setup.cfg": "[tool:pytest]\n"}, ["test: pytest"]),
        ("tox.ini", {"tox.ini": "[pytest]\n"}, ["test: pytest"]),
        ("conftest.py", {"conftest.py": ""}, ["test: pytest"]),
        ("a pyproject.toml without pytest", {"pyproject.toml": "[project]\n"}, ["test: none found"]),
        ("a Makefile without tests", {"Makefile": "build:\n\ttrue\nlatest:\n"}, ["test: none found"]),
        ("an unknown tests folder", {"tests/readme.txt": ""}, ["tests/ or test/ folder exists but no recognized runner"]),
        ("suites in test/", {"test/run.sh": ". ./helper.sh\n", "test/helper.sh": "true\n"}, ["run-tests.sh"]),
        ("everything", {**npm, "pnpm-lock.yaml": "", "pytest.ini": "", "Cargo.toml": "", "go.mod": "", "Makefile": "test:\n\ttrue\n", "test/a.bats": "", "tests/a.sh": "true\n"},
         ["test: pnpm run test", "test: pytest", "test: cargo test", "test: go test ./...", "test: make test", "test: bats test", "run-tests.sh"]),
    )
    for kind, files, wanted in kinds:
        for name, text in files.items():
            r.write(name, text)
        done = r.start("plan", "x")
        found = [line for line in done["all"].splitlines() if line.startswith("test: ")]
        case.want(done["exit"] == 0 and len(found) == len(wanted) and all(w in f for w, f in zip(wanted, found)), f"a project with {kind}: expected {wanted}, got {found}")
        r.git("clean", "-q", "-f", "-d")
    r.write("Cargo.toml", "")
    r.git("config", "gitflow.testCommand", "make check")
    case.tells("a project that names its command", r.start("plan", "x"), 0, "test: make check (from git config gitflow.testCommand)", never=["cargo"])


@shared
def shell_test_suites_are_run(case):
    """Running the tests runs every shell suite, skips helpers, and shows why one failed"""
    r = case.repo()
    r.at = r.at.rename(r.folder / "proj")         # no space: up to 1.3.0 helpers are only recognised in such a folder

    def run(at=None):
        return r.script("run-tests.sh", at=at)

    case.tells("no tests", run(), 0, "warn: no tests ran")
    r.write("tests/helper.sh", "touch helper-ran\nexit 1\n")
    r.write("tests/a.sh", 'for i in $(seq 1 30); do echo "line $i."; done\necho "the widget is broken" >&2\nexit 1\n')
    r.write("tests/b.sh", 'if false; then\n  source "$(dirname "$0")/helper.sh"\nfi\necho noise\ntouch b-ran\nexit 0\n')
    case.tells("a failing suite", run(), 1, "tests: FAILED (tests/a.sh)", "tests/a.sh: the widget is broken", "tests/a.sh: line 30.", never=["line 3.", "noise", "tests/b.sh"])
    case.want((r.at / "b-ran").exists(), "the suite after the failing one did not run")
    r.write("tests/c.sh", "exit 7\n")
    case.tells("two failing suites, from a folder inside", run(at=r.at / "tests"), 1, "tests: FAILED (tests/a.sh, tests/c.sh)")
    r.write("tests/a.sh", "echo fine\n")
    r.write("tests/c.sh", "true\n")
    case.tells("passing suites", run(), 0, "tests: passed")
    case.want(not (r.at / "helper-ran").exists(), "a helper was run as a test")
    r.git("config", "gitflow.testCommand", "pwd > where && exit 3")
    case.tells("a failing command of my own, from a folder inside", run(at=r.at / "tests"), 1, "tests: FAILED (pwd > where && exit 3)")
    case.want(r.read("where").strip().endswith("/proj"), "the command did not run in the project folder")
    r.git("config", "gitflow.testCommand", "true")
    case.tells("a passing command of my own", run(), 0, "tests: passed")


# =========================== finish-feature ===============================================

@shared
def finish_feature_lands_and_cleans_up(case):
    """/finish-feature merges the branch into develop, pushes it, and removes the worktree and the local branch"""
    r = case.repo()
    tree = r.tree("a")
    tip, before = r.sha("feature/a"), r.refs()
    case.tells("plan", r.finish("plan", "feature/a"), 0, "plan: branch feature/a (1 commit(s) ahead of develop)", "plan: base develop (recorded by /start-feature)", re.compile(r"plan: worktree .*/a \(clean\)"),
               re.compile("clean --no-ff merge into develop expected|prediction unavailable"), "will push develop to origin", "no origin/feature/a", "remove worktree (if any) + delete feature/a")
    case.same((r.refs(), tree.is_dir()), (before, True), "after a plan")
    case.tells("finish", r.finish("finish", "feature/a"), 0, "released feature/a", "merged feature/a into develop (--no-ff)", "pushed develop to origin", "deleted branch feature/a (its work is in develop)", "done: feature/a -> develop", never=["warn:", "ask:"])
    case.same((r.git("log", "-1", "--format=%s", "develop"), r.sha("develop^2")), ("Merge branch 'feature/a' into develop", tip), "the merge commit")
    case.same((r.on_origin("develop"), r.on_origin("feature/a")), (r.sha("develop"), ""), "origin")
    case.same((r.has("feature/a"), tree.exists(), r.branch(), r.read("a.txt")), (False, False, "develop", "a\n"), "what is left")
    case.same(r.setting("gitflow.branch.feature/a.base"), "", "the recorded base in git config")
    # A branch that only ever lived in the main checkout, finished by standing on it.
    r.git("switch", "-q", "-c", "feature/here")
    r.commit("feat: here", "here.md")
    case.tells("plan on the branch itself", r.finish("plan"), 0, "plan: branch feature/here", "worktree none", "base develop (default)")
    case.tells("finish on the branch itself", r.finish("finish"), 0, "merged feature/here into develop")
    case.same((r.has("feature/here"), r.branch(), r.on_origin("develop")), (False, "develop", r.sha("develop")), "after finishing the current branch")


@shared
def finish_feature_finds_released_worktrees(case):
    """A worktree that was released at session end, or locked, is still found and removed; one with unsaved commits is not"""
    r = case.repo()
    tree = r.tree("a")
    r.hook("end", tree)
    r.git("worktree", "lock", tree.as_posix())
    case.tells("plan", r.finish("plan", "a"), 0, re.compile(r"plan: worktree .*/a \(clean, git-locked, DETACHED"))
    case.tells("finish", r.finish("finish", "a"), 0, "deleted branch feature/a", "already detached")
    case.same((r.has("feature/a"), tree.exists()), (False, False), "after finish")
    tree = r.tree("b")
    r.git("worktree", "lock", tree.as_posix())
    case.tells("plan with a locked worktree", r.finish("plan", "b"), 0, "git-locked")
    case.tells("finish with a locked worktree", r.finish("finish", "b"), 0, "deleted branch feature/b")
    case.want(not tree.exists(), "the locked worktree is still there")
    tree = r.tree("c")
    r.git("switch", "-q", "--detach", at=tree)
    lost = r.commit("feat: on no branch", "more.md", at=tree)
    case.tells("commits on no branch", r.finish("finish", "c"), 4, "commits not in develop or feature/c", "refusing to remove", f"inspect: git log {lost}", "branch feature/c kept until its worktree is removed")
    case.same((r.has("feature/c"), r.sha("HEAD", at=tree)), (True, lost), "worktree with commits on no branch")
    # A detached worktree of another feature is not this one's.
    other = r.tree("d-two")
    r.git("switch", "-q", "--detach", at=other)
    r.feature("two")
    case.tells("a similar name", r.finish("finish", "two"), 0, "deleted branch feature/two")
    case.want(other.is_dir(), "another feature's worktree was removed")
    # A folder git no longer knows, left by a removal that failed half-way.
    r.feature("o")
    r.write(f"{TREES}/o/left/behind.txt", "x\n")
    case.tells("plan with a leftover folder", r.finish("plan", "o"), 0, "ORPHAN")
    case.tells("finish with a leftover folder", r.finish("finish", "o"), 0, "leftover folder git already dropped", "deleted branch feature/o")
    case.same(((r.at / TREES / "o").exists(), r.has("feature/o")), (False, False), "after removing the leftover folder")


@shared
def finish_feature_keeps_what_it_should(case):
    """--keep-branch keeps branch and worktree, and work that is only in a release branch keeps its branch until that lands"""
    r = case.repo()
    tree = r.tree("k")
    r.git("push", "-q", "origin", "feature/k")
    case.tells("plan --keep-branch", r.finish("plan", "k", "--keep-branch"), 0, "keep worktree and feature/k (--keep-branch)")
    case.tells("finish --keep-branch", r.finish("finish", "k", "--keep-branch"), 0, "merged feature/k into develop", "kept (--keep-branch)", "origin/feature/k left alone", never=["ask:"])
    merged = r.sha("develop")
    case.same((r.has("feature/k"), tree.is_dir(), r.on_origin("develop")), (True, True, merged), "after --keep-branch")
    case.tells("plan again", r.finish("plan", "k"), 0, "nothing to merge (already in develop)", "finish = cleanup only")
    case.tells("finish again", r.finish("finish", "k"), 0, "already contained in develop", "ask: delete-remote feature/k")
    case.same((r.has("feature/k"), tree.exists(), r.sha("develop")), (False, False, merged), "after finishing again")
    r = case.repo()
    r.git("branch", "release/1.0.0", "develop")
    tree = r.tree("r", "release/1.0.0")
    case.tells("plan into a release", r.finish("plan", "r"), 0, "base release/1.0.0 (recorded by /start-feature)", "release/1.0.0 is temporary")
    case.tells("finish into a release", r.finish("finish", "r"), 0, "merged feature/r into release/1.0.0", "a temporary branch", "re-run /finish-feature feature/r", never=["ask:", "deleted branch"])
    case.same((r.has("feature/r"), tree.is_dir(), r.inside("feature/r", "release/1.0.0"), r.inside("feature/r", "develop")), (True, True, True, False), "after merging into a release")
    r.merge("release/1.0.0", into="main")
    case.tells("finish once the release landed", r.finish("finish", "r"), 0, "deleted branch feature/r (its work is in main)")
    case.same((r.has("feature/r"), tree.exists()), (False, False), "after the release landed")


@shared
def finish_feature_checks_leftovers(case):
    """Unsaved files in the worktree stop /finish-feature before the merge; they can be stashed or thrown away on request"""
    r = case.repo()
    tree = r.tree("d")
    before = r.sha("develop")
    r.write("new.txt", "new\n", tree)
    r.write("d.txt", "edited\n", tree)
    r.write(".claude/settings.local.json", "{}", tree)
    case.tells("plan", r.finish("plan", "d"), 0, "(DIRTY)", "plan: leftovers", "--stash-changes or --discard-changes")
    case.tells("finish", r.finish("finish", "d"), 2, "leftover:", "new.txt", "d.txt", "commit them to feature/d", "--stash-changes", "--discard-changes", never=["settings.local.json", ".claude/ "])
    case.same((r.sha("develop"), r.branch(at=tree), r.read("new.txt", tree)), (before, "feature/d", "new\n"), "after the refusal")
    case.tells("both flags", r.finish("finish", "d", "--stash-changes", "--discard-changes"), 2, "mutually exclusive")
    done = r.finish("finish", "d", "--stash-changes")
    case.tells("finish --stash-changes", done, 0, "stashed the worktree's leftovers", "git stash apply", "deleted branch feature/d")
    stash = re.search(r"leftovers as ([0-9a-f]{40})", done["all"])
    case.want(stash and not tree.exists(), "the message names no stash, or the worktree is still there")
    if stash:
        case.want("leftovers from feature/d" in r.git("stash", "list"), "the stash does not say where it is from")
        applied = r.tried("stash", "apply", stash[1])["exit"]
        case.same((applied, r.read("new.txt"), r.read("d.txt")), (0, "new\n", "edited\n"), "the files after applying the stash")
    r = case.repo()
    tree = r.tree("e")
    r.write("new.txt", "x\n", tree)
    case.tells("finish --discard-changes", r.finish("finish", "e", "--discard-changes"), 0, "discarding the worktree's leftovers", "deleted branch feature/e")
    case.same((tree.exists(), r.git("stash", "list"), r.shows("develop", "e.txt")), (False, "", "e\n"), "after discarding")
    r.write(".claude/settings.local.json", "{}", r.tree("f"))
    case.tells("plan with only Claude's settings", r.finish("plan", "f"), 0, "(clean)")
    case.tells("finish with only Claude's settings", r.finish("finish", "f"), 0, "deleted branch feature/f")


@shared
def finish_feature_from_inside_its_worktree(case):
    """Run from inside the worktree, /finish-feature merges but leaves the folder and branch for a second run"""
    r = case.repo()
    tree = r.tree("s")
    (tree / "deep").mkdir()
    case.tells("plan from inside", r.finish("plan", at=tree), 0, "this session's own worktree")
    case.tells("finish from inside", r.finish("finish", at=tree / "deep"), 4, "merged feature/s into develop", "this session is running inside it", "kept until its worktree is removed")
    case.same((r.has("feature/s"), tree.is_dir(), r.inside("feature/s", "develop")), (True, True, True), "after the first run")
    case.tells("finish from the main checkout", r.finish("finish", "feature/s"), 0, "already contained in develop", "deleted branch feature/s")
    case.same((r.has("feature/s"), tree.exists()), (False, False), "after the second run")
    # Another worktree whose name starts the same is not "inside".
    r.tree("ab")
    case.tells("finish from a worktree with a similar name", r.finish("finish", "ab", at=r.tree("abc")), 0, "deleted branch feature/ab")


@shared
def finish_feature_preflight(case):
    """/finish-feature refuses over unsaved changes, a merge under way, or a worktree I made myself"""
    r = case.repo()
    r.feature("x")
    own = r.folder / "own"
    r.git("worktree", "add", "-q", own.as_posix(), "feature/x")
    before = r.sha("develop")
    case.tells("a worktree of my own", r.finish("finish", "x"), 2, "was not created by Claude")
    case.same((r.branch(at=own), r.sha("develop")), ("feature/x", before), "my own worktree")
    r.git("worktree", "remove", own.as_posix())
    r.write("base.txt", "changed\n")
    case.tells("unsaved changes", r.finish("finish", "x"), 2, "main checkout has uncommitted changes")
    case.same((r.sha("develop"), r.branch(), r.read("base.txt")), (before, "main", "changed\n"), "after refusing over unsaved changes")
    r.git("restore", "base.txt")
    r.feature("y")
    r.git("merge", "-q", "--no-commit", "--no-ff", "-s", "ours", "feature/y")          # no file changed, still a merge
    case.tells("a merge under way", r.finish("finish", "x"), 2, "merge in progress")
    r.git("merge", "--abort")
    r.write("untracked.txt", "x\n")
    case.tells("only untracked files", r.finish("finish", "x"), 0, "deleted branch feature/x")
    # A folder that only looks like one of Claude's, outside this project, is not deleted.
    outside = r.folder / TREES / "v"
    r.feature("v")
    r.git("worktree", "add", "-q", outside.as_posix(), "feature/v")
    case.tells("a worktree of another place", r.finish("finish", "v"), 4, "refusing to delete", "branch feature/v kept")
    case.want(outside.is_dir() and r.has("feature/v"), "a worktree outside the project was deleted")
    # A worktree that `git add -A` recorded by accident must not block finishing for good.
    tree = r.tree("z")
    r.git("add", "-f", tree.as_posix())
    r.git("commit", "-q", "-m", "oops")
    r.commit("feat: more", "more.md", at=tree)
    case.tells("a worktree recorded in git", r.finish("finish", "z"), 0, "deleted branch feature/z")


@shared
def finish_feature_picks_the_branch(case):
    """/finish-feature accepts short names, the current branch or the only candidate, and lists candidates when unsure"""
    r = case.repo()
    case.tells("nothing to finish", r.finish("plan"), 2, "candidates: (none", "cannot resolve a single work branch")
    r.feature("one")
    case.tells("the only candidate", r.finish("plan"), 0, "plan: branch feature/one")
    r.git("branch", "bugfix/two", "feature/one")
    r.git("branch", "hotfix/three", "feature/one")
    case.tells("several candidates", r.finish("finish"), 2, "candidates:", "feature/one", "bugfix/two", "hotfix/three", "pass one explicitly")
    case.tells("an unknown name", r.finish("finish", "nope"), 2, "candidates:", "cannot resolve")
    for short, full in (("two", "bugfix/two"), ("three", "hotfix/three"), ("feature/one", "feature/one")):
        case.tells(f"the name {short}", r.finish("plan", short), 0, f"plan: branch {full}")
    r.git("switch", "-q", "bugfix/two")
    case.tells("the current branch", r.finish("plan"), 0, "plan: branch bugfix/two")
    r.git("branch", "feat/mine", "feature/one")
    case.tells("a prefix of my own", r.finish("plan", "mine", CC_GITFLOW_REGULATOR_PREFIX="feat/"), 0, "plan: branch feat/mine")
    case.tells("the base itself", r.finish("finish", "develop"), 2, "develop is the base branch")
    case.tells("a flag that is gone", r.finish("finish", "one", "--delete-branch"), 2, "unknown flag --delete-branch")
    # A branch a background session pushed without ever having it here.
    r = case.repo()
    r.teammate("feature/remote", start="develop")
    r.git("fetch", "-q")
    case.tells("no local candidates", r.finish("plan"), 2, "origin-only work branches", "origin/feature/remote")
    case.tells("plan for origin's branch", r.finish("plan", "remote"), 0, "plan: adopt", "finish will create feature/remote from origin/feature/remote", "1 commit(s) ahead of develop")
    case.want(not r.has("feature/remote"), "a plan created the branch")
    case.tells("finish for origin's branch", r.finish("finish", "remote"), 0, "created local branch feature/remote", "merged feature/remote into develop", "ask: delete-remote feature/remote")
    case.same((r.has("feature/remote"), r.shows("develop", "mate.md")), (False, "x\n"), "after finishing origin's branch")


@shared
def finish_feature_picks_the_base(case):
    """/finish-feature merges into the recorded base, else the configured one, else develop, else dev"""
    r = case.repo()
    r.git("remote", "remove", "origin")
    for name in ("recorded", "chosen", "trunk", "dev"):
        r.git("branch", name, "develop")
    r.git("config", "gitflow.branch.develop", "trunk")
    r.feature("a")
    r.git("config", "gitflow.branch.feature/a.base", "recorded")
    case.tells("the recorded base", r.finish("plan", "a", CC_GITFLOW_REGULATOR_BASE="chosen"), 0, "base recorded (recorded by /start-feature)")
    r.git("config", "gitflow.branch.feature/a.base", "gone")
    case.tells("the variable", r.finish("plan", "a", CC_GITFLOW_REGULATOR_BASE="chosen"), 0, "base chosen (default)", "delete feature/a")
    case.tells("a base that is not there", r.finish("plan", "a", CC_GITFLOW_REGULATOR_BASE="nope"), 2, "CC_GITFLOW_REGULATOR_BASE=nope is not a local branch")
    old = r.sha("develop")
    case.tells("git-flow's setting", r.finish("finish", "a"), 0, "merged feature/a into trunk", "none configured, nothing pushed", "deleted branch feature/a (its work is in trunk)")
    case.same((r.sha("develop"), r.branch()), (old, "trunk"), "after merging into trunk")
    r.git("config", "--unset", "gitflow.branch.develop")
    r.feature("b")
    case.tells("develop before dev", r.finish("plan", "b"), 0, "base develop (default)", "no origin remote")
    r.git("branch", "-q", "-D", "develop")
    case.tells("dev", r.finish("plan", "b"), 0, "base dev (default)")
    r.git("branch", "-q", "-D", "dev")
    case.tells("no base", r.finish("plan", "b"), 2, "no local base branch")
    # A production branch with a name of its own is a place where work can stay too.
    r.git("branch", "live", "main")
    r.git("config", "gitflow.branch.master", "live")
    r.git("config", "gitflow.branch.feature/b.base", "live")
    case.tells("gitflow.branch.master as the base", r.finish("finish", "b"), 0, "deleted branch feature/b (its work is in live)")


@shared
def finish_feature_pushes_develop_or_says_why_not(case):
    """The merge reaches origin with a plain push; a teammate's commits are taken along or left alone, never overwritten"""
    r = case.repo()
    r.feature("a")
    mate = r.teammate("develop")
    case.tells("develop behind origin", r.finish("finish", "a"), 0, "pushed develop to origin")
    case.want(r.inside(mate, "develop") and r.on_origin("develop") == r.sha("develop"), "the teammate's commit is not under the merge")
    r.feature("b")
    r.git("switch", "-q", "develop")
    r.commit("feat: mine", "mine.md")
    mate = r.teammate("develop", file="again.md")
    case.tells("develop diverged", r.finish("finish", "b"), 4, "warn: develop diverged from upstream", "warn: could not push develop to origin", "local only")
    case.same((r.on_origin("develop"), r.shows("develop", "b.md")), (mate, "b\n"), "origin, and the merge here, after a rejected push")
    r = case.repo()
    r.feature("c")
    before = r.on_origin("develop")
    r.git("config", "gitflow.feature.merge", "local")
    case.tells("plan, merge mode local", r.finish("plan", "c"), 0, "develop stays local")
    case.tells("finish, merge mode local", r.finish("finish", "c"), 0, "develop not pushed", "deleted branch feature/c")
    case.same(r.on_origin("develop"), before, "origin's develop in mode local")
    r.feature("d")
    case.tells("the variable wins over git config", r.finish("finish", "d", CC_GITFLOW_REGULATOR_FEATURE_MERGE="PUSH"), 0, "pushed develop to origin")
    r.feature("e")
    for mode in ("plan", "finish"):
        case.tells(f"{mode} with an unknown merge mode", r.finish(mode, "e", CC_GITFLOW_REGULATOR_FEATURE_MERGE="sideways"), 2, "expected pr, push or local", never=["merged", "plan: branch"])
    r.git("config", "--unset", "gitflow.feature.merge")
    r.lose_origin()
    case.tells("offline", r.finish("finish", "e"), 4, "could not push develop", "warn: git fetch --prune origin failed")


@shared
def finish_feature_conflict_opens_pr(case):
    """A conflicting merge changes nothing on develop: the branch is pushed, a PR opened, and a later run cleans up"""
    r = case.repo()
    tree = r.tree("x")
    r.git("switch", "-q", "develop")
    before = r.commit("feat: other x", "x.txt", "theirs\n")
    r.git("push", "-q", "origin", "develop")
    r.write("later.txt", "left\n", tree)
    case.tells("plan", r.finish("plan", "x"), 0, re.compile("CONFLICTS expected|prediction unavailable"))
    case.tells("finish", r.finish("finish", "x", "--stash-changes"), 3, "conflict: x.txt", "opened PR https://example.test/pull/1", "branch and worktree left intact", "re-run /finish-feature feature/x", "leftovers are in stash", never=["ask:", "merged feature/x"])
    case.same((r.sha("develop"), r.on_origin("develop"), r.on_origin("feature/x")), (before, before, r.sha("feature/x")), "develop and the pushed branch")
    case.same((r.git("status", "--porcelain"), r.sha("MERGE_HEAD"), tree.is_dir()), ("", "", True), "the main checkout after the conflict")
    case.want("gh pr create --base develop --head feature/x" in r.gh_log() and "/finish-feature feature/x" in r.gh_log(), f"the PR: {r.gh_log()[:400]}")
    case.tells("finish again before the merge", r.finish("finish", "x"), 3, "PR already open")
    case.same(r.prs_opened(), 1, "PRs opened")
    r.github_merges("develop", "feature/x", prefer="ours")
    case.tells("finish after the merge", r.finish("finish", "x"), 0, "ask: delete-remote feature/x", "deleted branch feature/x", never=["conflict:"])
    case.same((r.has("feature/x"), tree.exists()), (False, False), "after the PR was merged")

    def clashing():
        r = case.repo()
        r.feature("y")
        r.git("switch", "-q", "develop")
        r.commit("feat: other y", "y.md", "theirs\n")
        return r

    r = clashing()
    r.git("push", "-q", "origin", "feature/y")
    theirs = r.teammate("feature/y")
    case.tells("someone else pushed to the branch", r.finish("finish", "y"), 2, "conflict + push failed")
    case.tells("the same in pr mode", r.finish("finish", "y", CC_GITFLOW_REGULATOR_FEATURE_MERGE="pr"), 2, "could not push feature/y to origin")
    case.same((r.on_origin("feature/y"), r.prs_opened()), (theirs, 0), "someone else's commits on origin, and PRs opened")
    r = clashing()
    case.tells("gh cannot open the PR", r.finish("finish", "y", GH_FAILS="pr create"), 3, "open the PR manually", "conflict: y.md")
    r.git("remote", "remove", "origin")
    case.tells("no origin", r.finish("finish", "y"), 3, "no remote", "resolve the merge manually")
    case.same((r.branch(), r.git("status", "--porcelain")), ("develop", ""), "checkout after a conflict without origin")
    if case.ctx.system == "linux":
        r = clashing()
        case.tells("without gh", r.finish("finish", "y", PATH=tools_without(r.folder / "no-gh", case.ctx.env, {"gh"})), 3, "gh not installed", "open a PR into develop manually")
        case.same(r.on_origin("feature/y"), r.sha("feature/y"), "branch pushed without gh")


@shared
def branch_on_origin_is_deleted_only_after_asking(case):
    """/finish-feature asks before deleting the branch on origin, and never loses commits someone pushed meanwhile"""
    r = case.repo()
    r.tree("o")
    tip = r.sha("feature/o")
    r.git("push", "-q", "origin", "feature/o")
    case.tells("plan", r.finish("plan", "o"), 0, "origin/feature/o exists", "ask before deleting")
    case.tells("finish", r.finish("finish", "o"), 0, f"ask: delete-remote feature/o {tip}")
    case.same(r.on_origin("feature/o"), tip, "origin's branch before the answer")
    case.tells("an old commit", r.finish("delete-remote", "feature/o", r.sha("main")), 2, "origin/feature/o was not deleted", "moved")
    case.tells("no commit given", r.finish("delete-remote", "feature/o"), 2, "delete-remote <branch> <sha>")
    case.same(r.on_origin("feature/o"), tip, "origin's branch after refused deletes")
    case.tells("the commit that was asked about", r.finish("delete-remote", "feature/o", tip), 0, f"deleted origin/feature/o (it was still at {tip[:7]})")
    case.same(r.on_origin("feature/o"), "", "origin's branch after the yes")
    r.feature("t")
    r.git("push", "-q", "origin", "feature/t")
    theirs = r.teammate("feature/t")
    case.tells("someone else's commits", r.finish("finish", "t"), 0, "origin/feature/t has 1 commit(s) the local branch never had", never=["ask:"])
    case.same((r.on_origin("feature/t"), r.has("feature/t")), (theirs, False), "a branch with someone else's commits")
    # Deleted on GitHub already: nothing to ask, and the stale copy goes.
    r.feature("p")
    r.git("push", "-q", "origin", "feature/p")
    r.git("branch", "-q", "-D", "feature/p", at=r.origin)
    case.tells("a branch origin already dropped", r.finish("finish", "p"), 0, "origin/feature/p is not on the remote", never=["ask:"])
    case.want(not r.sha("refs/remotes/origin/feature/p"), "the stale origin/feature/p is still there")
    r.git("remote", "remove", "origin")
    case.tells("without origin", r.finish("delete-remote", "feature/t", theirs), 2, "no origin remote")


@shared
def finish_feature_through_a_pr(case):
    """In pr mode /finish-feature opens one PR and stops; once GitHub merged it, a second run only cleans up"""
    r = case.repo()
    r.git("config", "gitflow.feature.merge", "pr")
    tree = r.tree("q")
    before = r.sha("develop")
    r.write("leftover.txt", "x\n", tree)
    case.tells("plan", r.finish("plan", "q"), 0, "plan: merge via a PR", "merge commit", "plan: push feature/q only, for its PR")
    case.tells("finish", r.finish("finish", "q"), 0, "opened PR https://example.test/pull/1", re.compile(r"^next: merge the PR with a merge commit.*/finish-feature feature/q", re.M), never=["ask:", "deleted"])
    case.want("gh pr create --base develop --head feature/q" in r.gh_log(), f"the PR: {r.gh_log()[:300]}")
    case.same((r.sha("develop"), r.on_origin("develop"), r.on_origin("feature/q")), (before, before, r.sha("feature/q")), "after opening the PR")
    case.same((r.has("feature/q"), r.branch(at=tree), r.read("leftover.txt", tree), r.branch()), (True, "feature/q", "x\n", "main"), "worktree while the PR is open")
    (tree / "leftover.txt").unlink()
    more = r.commit("feat: more", "more.md", at=tree)
    case.tells("finish while the PR is open", r.finish("finish", "q"), 0, "PR already open", "next: ")
    case.same((r.prs_opened(), r.on_origin("feature/q")), (1, more), "PRs opened, and the branch on origin")
    merge = r.github_merges("develop", "feature/q")
    r.git("switch", "-q", "develop")
    case.tells("finish after the merge, run from another worktree", r.finish("finish", "q", at=r.tree("desk", "main", "desk", commit=False)), 0, "fast-forwarded develop from origin", "happened on GitHub", "deleted branch feature/q", "ask: delete-remote feature/q")
    case.same((r.has("feature/q"), tree.exists(), r.sha("develop"), r.on_origin("develop")), (False, False, merge, merge), "after the merge")
    r.feature("v")
    r.finish("finish", "v")
    r.github_merges("develop", "feature/v", squash=True)
    case.tells("a squashed PR", r.finish("finish", "v"), 2, "squashed or rebased", "https://example.test/pull/1")
    case.same((r.has("feature/v"), r.prs_opened()), (True, 2), "after a squashed PR")
    r.feature("u")
    case.tells("not logged in to gh", r.finish("finish", "u", GH_LOGGED_OUT="1"), 2, "needs gh, installed and logged in")
    case.same(r.on_origin("feature/u"), "", "branch on origin when gh is unusable")
    case.tells("the PR cannot be opened", r.finish("finish", "u", GH_FAILS="pr create"), 2, "gh pr create failed", "open a PR into develop by hand")
    r.git("remote", "remove", "origin")
    case.tells("no origin", r.finish("finish", "u"), 2, "needs an origin remote")
    case.want(r.has("feature/u") and not r.inside("feature/u", "develop"), "pr mode fell back to merging here")


# --- a background session holds the worktree ---------------------------------------------

class Holder:
    """A process that keeps a worktree folder from being deleted, like a stalled session.
    Windows does that by itself; elsewhere git and rm refuse while the process lives."""

    def __init__(self, r, tree, session):
        self.process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(150)", session], cwd=tree, stdin=subprocess.DEVNULL)
        threading.Thread(target=self.process.wait, daemon=True).start()       # reaped at once, so it does not linger as a zombie
        if not WINDOWS:
            for name, words in (("git", "worktree remove"), ("rm", "-rf")):
                program(r.folder / "held", name, f"""#!/usr/bin/env bash
if kill -0 {self.process.pid} 2>/dev/null; then
  case "$*" in *"{words}"*"{tree}"*) echo busy >&2; exit 1 ;; esac
fi
exec "{shutil.which(name, path=r.ctx.env['PATH'])}" "$@"
""")
            r.env["PATH"] = str(r.folder / "held") + os.pathsep + r.env["PATH"]

    def alive(self):
        time.sleep(0.3)
        return self.process.poll() is None

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.process.kill()


def job(r, name, tree, session, state):
    """The record Claude Code keeps of a background job."""
    r.write(f"jobs/{name}/state.json", json.dumps({"state": state, "sessionId": session, "worktreePath": str(tree)}, indent=1), r.state)
    return r.state / "jobs" / name


@shared
def finished_background_job_is_stopped(case):
    """A finished background job that still holds the worktree is stopped, but never the session that runs /finish-feature"""
    r = case.repo()
    tree, session = r.tree("a"), f"lab-{os.getpid()}-done"
    record = job(r, "j1", tree, session, "done")
    other = job(r, "j2", r.at / TREES / "else", "other", "done")
    with Holder(r, tree, session) as holder:
        case.tells("plan", r.finish("plan", "a"), 0, f"plan: session job j1, session {session}")
        script = (case.kit.plugin / "scripts" / "finish-feature.sh").as_posix()
        # The parent shell's own command line carries the job's session id, as a resumed session's does.
        done = case.ctx.run([case.kit.bash, "-c", f"bash '{script}' finish a; echo \"PARENT-ALIVE $?\" # {session}"], r.at, 240, env=r.env)
        case.tells("finish", readable(done), 0, "stopped background job j1 (done)", "deleted branch feature/a", "PARENT-ALIVE 0")
        case.want(not holder.alive(), "the finished job's process is still running")
    case.same((tree.exists(), r.has("feature/a"), record.exists(), other.exists()), (False, False, False, True), "worktree, branch, the job's record, another job's record")


@shared
def waiting_background_job_needs_a_yes(case):
    """A background job that waits for me is only stopped after I agree"""
    r = case.repo()
    tree, session = r.tree("b"), f"lab-{os.getpid()}-blocked"
    record = job(r, "j1", tree, session, "blocked")
    home = r.folder / "home"                      # where Claude Code itself keeps these records
    shutil.copytree(r.state / "jobs", home / ".claude" / "jobs")
    case.tells("plan with the record in the home folder", r.finish("plan", "b", HOME=home.as_posix(), CC_GITFLOW_REGULATOR_JOBS_DIR=""), 0, f"plan: session job j1, session {session}")
    with Holder(r, tree, session) as holder:
        case.tells("a waiting job", r.finish("finish", "b"), 4, "ask: kill-stalled j1 (blocked)", "--kill-stalled-session", "could not remove worktree", "feature/b kept until its worktree is removed", never=["ask: delete-remote"])
        case.same((holder.alive(), r.has("feature/b"), record.exists(), r.on_origin("develop")), (True, True, True, r.sha("develop")), "job, branch, record and origin before the yes")
        case.tells("after the yes", r.finish("finish", "b", "--kill-stalled-session"), 0, "stopped background job j1 (blocked)", "deleted branch feature/b")
        case.want(not holder.alive(), "the job is still running after the yes")
    case.same((tree.exists(), r.has("feature/b")), (False, False), "after the yes")


@shared
def working_background_job_is_left_alone(case):
    """A working job, this very session's job, or several matching jobs are never stopped"""
    r = case.repo()
    tree, session = r.tree("c"), f"lab-{os.getpid()}-running"
    record = job(r, "j1", tree, session, "running")
    with Holder(r, tree, session) as holder:
        case.tells("a working job", r.finish("finish", "c", "--kill-stalled-session"), 4, "background job j1 (running)", "not stopped", never=["ask: kill"])
        job(r, "j1", tree, session, "done")
        case.tells("plan in the job's own session", r.finish("plan", "c", CLAUDE_JOB_DIR=record.as_posix()), 0, "this session")
        case.tells("this session's own job", r.finish("finish", "c", CLAUDE_JOB_DIR=record.as_posix()), 4, "could not remove worktree", never=["stopped background job"])
        job(r, "j2", tree, session, "done")
        case.tells("plan with two jobs", r.finish("plan", "c"), 0, "plan: session AMBIGUOUS", "j1", "j2", "will not kill any")
        case.tells("two jobs", r.finish("finish", "c"), 4, "several background jobs match", "not stopping any")
        case.same((holder.alive(), r.has("feature/c"), record.exists()), (True, True, True), "job, branch and record")


@shared
def held_worktree_without_a_job(case):
    """A worktree some other program holds is named and kept for a later run; one that is let go in time is still removed"""
    r = case.repo()
    tree = r.tree("t")
    with Holder(r, tree, "a terminal") as holder:
        case.tells("held by a terminal", r.finish("finish", "t"), 4, "could not remove worktree", "close sessions/terminals there and re-run", "feature/t kept until its worktree is removed", never=["background job"])
        case.want(holder.alive(), "a program that is no background job was stopped")
    holder.process.wait()
    case.tells("the later run", r.finish("finish", "t"), 0, "deleted branch feature/t")
    case.same((tree.exists(), r.has("feature/t")), (False, False), "after the later run")
    if WINDOWS:
        return                                    # Git Bash puts its own git before a stand-in
    r = case.repo()
    tree = r.tree("u")
    tries = (r.state / "tries").as_posix()
    program(r.folder / "slow", "git", f"""#!/usr/bin/env bash
case "$*" in *"worktree remove"*) echo x >> "{tries}"; [ "$(grep -c x "{tries}")" -gt 2 ] || exit 1 ;; esac
exec "{shutil.which('git', path=r.ctx.env['PATH'])}" "$@"
""")
    case.tells("let go after a moment", r.finish("finish", "u", PATH=str(r.folder / "slow") + os.pathsep + r.env["PATH"]), 0, "deleted branch feature/u")
    case.want(not tree.exists(), "a worktree that was let go after a moment is still there")


# =========================== start-release / start-hotfix =================================

@shared
def next_version_is_suggested(case):
    """/start-release suggests the next version from the commit messages since the last release"""
    r = case.repo()
    r.git("remote", "remove", "origin")
    r.git("switch", "-q", "develop")
    for last, commits, wanted, counts in (
            ("0.3.1", ["fix: a bug", "perf(core): faster", "docs: words", "Fix typo"], "0.3.2", "0 breaking, 0 feat, 2 fix, 1 other, 1 unclassified"),
            ("0.4.0", ["docs: words", "chore(ci): more"], "0.4.1", "0 breaking, 0 feat, 0 fix, 2 other, 0 unclassified"),
            ("0.9.9", ["feat(ui): a thing", "fix: b"], "0.10.0", "0 breaking, 1 feat, 1 fix, 0 other, 0 unclassified"),
            ("0.10.2", ["feat!: break it"], "0.11.0", "1 breaking, 0 feat, 0 fix, 0 other, 0 unclassified"),
            ("1.2.3", ["fix: a"], "1.2.4", "0 breaking, 0 feat, 1 fix, 0 other, 0 unclassified"),
            ("1.3.3", ["feat: a", "fix: b"], "1.4.0", "0 breaking, 1 feat, 1 fix, 0 other, 0 unclassified"),
            ("1.9.3", ["fix(core)!: break it", "feat: b"], "2.0.0", "1 breaking, 1 feat, 0 fix, 0 other, 0 unclassified"),
            ("2.1.0", ["refactor: tidy\n\nWords.\n\nBREAKING CHANGE: the old flag is gone"], "3.0.0", "1 breaking, 0 feat, 0 fix, 0 other, 0 unclassified"),
            ("10.0.9", ["Feat: not a type", "feature: neither"], "10.0.10", "0 breaking, 0 feat, 0 fix, 1 other, 1 unclassified")):
        r.git("tag", f"v{last}")
        for message in commits:
            r.commit(message)
        case.tells(f"after {last}: {commits}", r.start_release("plan"), 0, f"plan: version {wanted} (suggested from v{last}: {counts})")
    r.git("tag", "v11.0.0")
    for odd in ("vv.0.0.1", "vbump-12.0.0", "v12.0", "v12.0.0-rc.1", "12.0.0"):
        r.commit("fix: more")
        r.git("tag", odd)
    r.git("switch", "-q", "-c", "side")
    r.commit("feat: on a side branch")
    r.git("switch", "-q", "develop")
    r.git("merge", "-q", "--no-ff", "side", "-m", "Merge branch 'side'")
    case.tells("odd tags and merge commits", r.start_release("plan"), 0, "plan: version 11.1.0 (suggested from v11.0.0: 0 breaking, 1 feat, 5 fix, 0 other, 0 unclassified)", "plan: - feat: on a side branch (", "plan: - fix: more (")


@shared
def version_without_a_tag(case):
    """With no release tag yet, the version comes from the project's manifest; an odd one must be named by hand"""
    r = case.repo()
    r.git("remote", "remove", "origin")
    r.git("switch", "-q", "develop")
    r.commit("fix: a")
    case.tells("nothing to go by", r.start_release("plan"), 0, "plan: version 0.0.1 (suggested from 0.0.0")
    r.commit("chore: package", "package.json", manifest("0.2.0"))
    case.tells("package.json", r.start_release("plan"), 0, "plan: version 0.2.1 (suggested from 0.2.0")
    r.commit("feat: plugin", ".claude-plugin/plugin.json", manifest("0.5.0"))
    case.tells("plugin.json comes first", r.start_release("plan"), 0, "plan: version 0.6.0 (suggested from 0.5.0")
    r.commit("chore: beta", ".claude-plugin/plugin.json", manifest("0.6.0-beta.1"))
    case.tells("a beta version", r.start_release("plan"), 2, "'0.6.0-beta.1' is not X.Y.Z", "name the new version")
    case.tells("a beta version, next one named", r.start_release("start", "0.6.0"), 0, ".claude-plugin/plugin.json 0.6.0-beta.1 -> 0.6.0")
    case.same(r.read(".claude-plugin/plugin.json"), manifest("0.6.0"), "plugin.json that had a beta version")


@shared
def start_release_prepares_the_branch(case):
    """/start-release makes the branch, bumps the manifests, drafts the changelog and commits that, without pushing"""
    r = case.repo("release")
    r.commit("fix(ui): a crash", "crash.md")
    r.commit("feat!: new layout", "layout.md")
    r.commit("docs: words")
    r.git("switch", "-q", "main")
    before = r.refs()
    case.tells("plan", r.start_release("plan"), 0, "plan: version 0.4.0 (suggested from v0.3.1", "plan: - feat: a new thing", "start will create release/0.4.0 from develop")
    case.same(r.refs(), before, "after a plan")
    r.write("scratch.txt", "untracked\n")         # untracked files ride along, and stay out of the commit
    case.tells("start", r.start_release("start", "0.4.0"), 0, "plan: version 0.4.0 (given", "created release/0.4.0 from develop", "not pushed", "ok: .claude-plugin/plugin.json 0.3.1 -> 0.4.0", "ok: .claude-plugin/marketplace.json 0.3.1 -> 0.4.0",
               "entry ## 0.4.0 drafted", "ok: committed the version bump", "warn: no tests ran", "done: release/0.4.0 started at", never=["understates"])
    case.same((r.branch(), r.sha("HEAD~1"), r.git("log", "-1", "--format=%s")), ("release/0.4.0", r.sha("develop"), "chore(release): bump version to 0.4.0"), "the new branch")
    case.same(r.read(".claude-plugin/plugin.json"), manifest("0.4.0"), "plugin.json")
    case.same(r.read(".claude-plugin/marketplace.json"), marketplace(("x", "0.4.0")), "marketplace.json")
    case.same(r.read("CHANGELOG.md"), f"# Changelog\n\n## 0.4.0 {UNRELEASED}\n\n### Breaking\n\n- new layout\n\n### Added\n\n- a new thing\n\n### Fixed\n\n- a crash\n\n{OLD_ENTRY}", "CHANGELOG.md")
    case.same((r.git("status", "--porcelain"), r.origin_refs()), ("?? scratch.txt", before[-1]), "unsaved files, and origin")
    case.tells("finish with an untracked file", r.finish_release("finish"), 0, "ask: push-tag v0.4.0")


@shared
def start_release_edits_only_what_is_ours(case):
    """The version bump leaves other plugins, dependencies, line endings and finished entries alone"""
    r = case.repo("release")
    more = ',\n  "dependencies": {\n    "a": "0.3.1",\n    "version": "0.3.1"\n  }'
    r.write(".claude-plugin/marketplace.json", marketplace(("other", "0.3.1"), ("x", "0.3.1"), ("third", "0.3.1")))
    r.write("package.json", manifest("0.3.1", rest=more).replace("\n", "\r\n"))
    r.commit("chore: more files", "CHANGELOG.md", ("# Changelog\n\n" + OLD_ENTRY).replace("\n", "\r\n"))
    case.tells("start", r.start_release("start"), 0, "package.json 0.3.1 -> 0.4.0")
    case.same(r.read(".claude-plugin/marketplace.json"), marketplace(("other", "0.3.1"), ("x", "0.4.0"), ("third", "0.3.1")), "a marketplace with other plugins")
    case.same(r.read("package.json"), manifest("0.4.0", rest=more).replace("\n", "\r\n"), "package.json")
    case.same(r.read("CHANGELOG.md"), ("# Changelog\n\n" + NEW_ENTRY + OLD_ENTRY).replace("\n", "\r\n"), "a changelog with Windows line endings")
    # Everything already prepared by hand: nothing to add.
    r = case.repo("release")
    r.write(".claude-plugin/plugin.json", manifest("0.4.0"))
    r.write(".claude-plugin/marketplace.json", marketplace(("x", "0.4.0")))
    tip = r.commit("chore: prepare", "CHANGELOG.md", f"# Changelog\n\n## 0.4.0 {UNRELEASED}\n\n- written by hand\n")
    case.tells("start when all is prepared", r.start_release("start", "0.4.0"), 0, "created release/0.4.0", never=["committed the version bump", "drafted"])
    case.same((r.sha("HEAD"), r.git("status", "--porcelain")), (tip, ""), "a prepared release")
    # A manifest that follows a version of its own, no marketplace.json, no changelog.
    r = case.repo("release")
    r.git("rm", "-q", "CHANGELOG.md", ".claude-plugin/marketplace.json")
    r.commit("chore: fewer files", "package.json", manifest("7.0.0"))
    case.tells("start with fewer files", r.start_release("start"), 0, "plugin.json 0.3.1 -> 0.4.0", never=["package.json 7"])
    case.same(r.read("package.json"), manifest("7.0.0"), "package.json with another version")
    case.want(not (r.at / ".claude-plugin/marketplace.json").exists(), "a marketplace.json was created")
    case.want(r.read("CHANGELOG.md").startswith(f"# Changelog\n\n## 0.4.0 {UNRELEASED}\n"), f"a new changelog: {r.read('CHANGELOG.md')[:80]!r}")
    case.same(r.git("status", "--porcelain"), "", "unsaved files")


@shared
def changelog_can_be_switched_off(case):
    """With the changelog switched off, by variable or git config, starting and finishing a release leave it alone"""
    r = case.repo("release")
    old = r.read("CHANGELOG.md")
    r.git("config", "gitflow.release.changelog", "false")
    case.tells("start", r.start_release("start"), 0, never=["drafted"])
    case.same(r.read("CHANGELOG.md"), old, "changelog after start")
    case.tells("finish with the changelog on", r.finish_release("finish", CC_GITFLOW_REGULATOR_CHANGELOG="on"), 2, "CHANGELOG.md has no entry for 0.4.0 on release/0.4.0")
    case.tells("finish with the changelog off", r.finish_release("finish"), 0, "tagged main as v0.4.0")
    case.same(r.shows("main", "CHANGELOG.md"), old, "changelog after finish")
    case.want("a new thing" in r.git("tag", "-l", "--format=%(contents)", "v0.4.0"), "the tag's notes do not come from the commits")
    r = case.repo("release")
    r.git("rm", "-q", "CHANGELOG.md")
    r.commit("chore: no changelog")
    case.tells("start with the variable", r.start_release("start", CC_GITFLOW_REGULATOR_CHANGELOG="0"), 0, never=["drafted"])
    case.want(not (r.at / "CHANGELOG.md").exists(), "a changelog was created")


@shared
def start_release_refusals(case):
    """/start-release refuses unsaved changes, a second open release, a version already out and malformed versions"""
    r = case.repo("release")
    before = r.refs()
    for bad in ("1.2.0-rc.1", "v1.2.0", "1.2", "1.2.3.4", "latest"):
        case.tells(f"version {bad}", r.start_release("start", bad), 2, f"invalid version '{bad}'", "expected X.Y.Z")
    r.write("CHANGELOG.md", "changed\n")
    case.tells("unsaved changes", r.start_release("start"), 2, "uncommitted changes")
    r.git("restore", ".")
    r.git("tag", "v0.4.0", "main~1")
    case.tells("a tag that exists", r.start_release("start", "0.4.0"), 2, "tag v0.4.0 already exists")
    r.git("push", "-q", "origin", "v0.4.0")
    r.git("tag", "-d", "v0.4.0")
    case.tells("a tag on origin only", r.start_release("start"), 2, "tag v0.4.0 already exists")
    r.git("push", "-q", "origin", "--delete", "v0.4.0")
    case.same(r.refs(), before, "after the refusals")
    r.teammate("release/0.9.0", start="develop")
    case.tells("a release a teammate pushed", r.start_release("start"), 2, "release/0.9.0 is still open", "one release at a time")
    r.git("branch", "release/0.8.0")
    case.tells("an open release here", r.start_release("plan"), 2, "release/0.8.0 is still open")
    r.git("branch", "-m", "main", "other")
    case.tells("no main", r.start_release("plan"), 2, "no production branch")
    r.git("branch", "-m", "develop", "another")
    case.tells("no develop", r.start_release("plan"), 2, "no integration branch")


@shared
def start_release_warnings(case):
    """/start-release warns about a version that is too small, unmerged features, and commits only on main"""
    r = case.repo("release")
    r.feature("waiting")
    r.feature("merged")
    r.merge("feature/merged", into="develop")
    case.tells("too small a version", r.start_release("plan", "0.3.2"), 0, "warn: 0.3.2 understates the commits (suggested 0.4.0)", "warn: not in this release (not merged into develop yet): feature/waiting", never=["feature/merged", "warn: main has"])
    for version in ("0.4.0", "0.5.0", "1.0.0", "0.10.0"):
        case.tells(f"version {version}", r.start_release("plan", version), 0, f"plan: version {version} (given", never=["understates"])
    r.git("branch", "-q", "-D", "feature/waiting")
    r.merge("develop", into="main")
    case.tells("only a merge on main", r.start_release("plan", "0.4.0"), 0, never=["warn: main has"])
    r.commit("fix: only on main", "hot.md")
    case.tells("a commit only on main", r.start_release("plan"), 0, "warn: main has 1 commit(s) develop does not", "merge main into develop first", never=["not in this release"])


@shared
def start_release_uses_current_develop(case):
    """/start-release takes a teammate's pushed commits along, and never moves a develop that diverged or is open elsewhere"""
    r = case.repo("release")
    r.git("switch", "-q", "main")
    mate = r.teammate("develop")
    r.git("fetch", "-q")
    case.tells("plan", r.start_release("plan"), 0, "develop is 1 commit(s) behind origin", "start will fast-forward it")
    case.want(r.sha("develop") != mate, "a plan moved develop")
    case.tells("start", r.start_release("start"), 0, "fast-forwarded develop from origin")
    case.want(r.inside(mate, "release/0.4.0") and r.sha("develop") == mate, "the teammate's commit is not in the release")
    r = case.repo("release")
    old = r.sha("develop")
    tree = r.tree("z", "main", "side", commit=False)
    r.teammate("develop")
    case.tells("from a worktree, develop open elsewhere", r.start_release("start", at=tree), 0, "warn: develop is behind origin by 1 commit(s) but checked out at")
    case.same((r.sha("develop"), r.git("status", "--porcelain"), r.branch(), r.read(".claude-plugin/plugin.json")), (old, "", "develop", manifest("0.3.1")), "the main checkout")
    case.same((r.branch(at=tree), r.read(".claude-plugin/plugin.json", tree), r.git("log", "-1", "--format=%s", "release/0.4.0")), ("release/0.4.0", manifest("0.4.0"), "chore(release): bump version to 0.4.0"), "the release in the worktree")
    r = case.repo("release")
    mine = r.commit("fix: mine", "mine.md")
    r.teammate("develop")
    case.tells("diverged", r.start_release("start"), 0, "warn: develop has diverged from origin (1 ahead, 1 behind)")
    case.same(r.sha("develop"), mine, "a develop that diverged")
    r = case.repo("release")
    r.lose_origin()
    case.tells("offline", r.start_release("start"), 0, "warn: fetch from origin failed", "created release/0.4.0")


@shared
def release_tests_are_run(case):
    """Failing tests are only reported when a release starts, but stop it from being finished"""
    r = case.repo("release")
    r.commit("test: broken", "tests/broken.sh", "echo 'FAIL the reason'\nexit 1\n")
    case.tells("start with failing tests", r.start_release("start"), 0, "tests: FAILED (tests/broken.sh)", "tests/broken.sh: FAIL the reason", "done: release/0.4.0 started")
    case.same(r.branch(), "release/0.4.0", "branch after failing tests")
    case.tells("finish with failing tests", r.finish_release("finish"), 2, "tests: FAILED (tests/broken.sh)", "tests failed on release/0.4.0")
    case.same((r.sha("v0.4.0"), r.sha("main"), UNRELEASED in r.read("CHANGELOG.md")), ("", r.on_origin("main"), True), "after failing tests")
    r.commit("test: fixed", "tests/broken.sh", "exit 0\n")
    case.tells("finish with passing tests", r.finish_release("finish"), 0, "tests: passed", "tagged main as v0.4.0")


@shared
def start_hotfix_from_main(case):
    """/start-hotfix branches from main with the next patch version, even while a release is open"""
    r = case.repo("opened")
    case.tells("plan", r.start_hotfix("plan"), 0, "plan: version 0.3.2 (hotfix: next patch after v0.3.1)", "start will create hotfix/0.3.2 from main")
    case.tells("start", r.start_hotfix("start"), 0, "created hotfix/0.3.2 from main", "plugin.json 0.3.1 -> 0.3.2", "entry ## 0.3.2 drafted", "committed the version bump", never=["understates", "not in this release"])
    case.same((r.branch(), r.sha("HEAD~1")), ("hotfix/0.3.2", r.sha("main")), "the hotfix branch")
    case.same(r.read("CHANGELOG.md"), f"# Changelog\n\n## 0.3.2 {UNRELEASED}\n\n{OLD_ENTRY}", "the changelog of a hotfix")
    case.want(not r.on_origin("hotfix/0.3.2"), "the hotfix was pushed")
    case.tells("a second hotfix", r.start_hotfix("start", "0.3.3"), 2, "hotfix/0.3.2 is still open", "one hotfix at a time")
    r = case.repo("release")
    case.tells("a version of my own", r.start_hotfix("start", "0.3.9"), 0, "created hotfix/0.3.9 from main")


# =========================== finish-release ===============================================

def undated(text):
    return re.sub(r"\d{4}-\d\d-\d\d", "DATE", text)


@shared
def finish_release_lands_everywhere(case):
    """/finish-release merges into main, tags, merges back into develop, pushes the branches and asks before pushing the tag"""
    r = case.repo("opened")
    days = {time.strftime("%Y-%m-%d")}
    tip, before = r.sha("HEAD"), r.refs()
    case.tells("plan", r.finish_release("plan"), 0, "plan: release release/0.4.0 -> main (tag v0.4.0), then -> develop", "tests: run on release/0.4.0", "merge into main (push): will do", "tag v0.4.0: will do",
               "merge back into develop (push): will do", "ask before pushing v0.4.0", never=["warn: main", "warn: still"])
    case.same(r.refs(), before, "after a plan")
    r.git("switch", "-q", "main")                 # finishing works from any branch
    case.tells("finish", r.finish_release("finish"), 0, "dated the 0.4.0 changelog entry", "merged release/0.4.0 into main (--no-ff)", "tagged main as v0.4.0 (local)", "merged v0.4.0 into develop (--no-ff)", "pushed main develop to origin", "deleted branch release/0.4.0",
               re.compile("^ask: push-tag v0.4.0", re.M), "done: release/0.4.0 -> main (v0.4.0) and develop", never=["conflict:", "delete-remote"])
    days.add(time.strftime("%Y-%m-%d"))           # in case midnight passed
    case.same(r.git("log", "-1", "--format=%s", "main"), "Merge branch 'release/0.4.0'", "merge message on main")
    case.want(r.inside(tip, "main^2") and r.sha("main^1") == r.sha("v0.3.1"), "main does not have a merge commit of the release")
    case.same((r.sha("v0.4.0"), r.git("cat-file", "-t", "v0.4.0")), (r.sha("main"), "tag"), "the tag")
    case.want("a new thing" in r.git("tag", "-l", "--format=%(contents)", "v0.4.0"), "the tag does not carry the release notes")
    case.want(r.inside("v0.4.0", "develop"), "develop does not contain the tagged merge")
    case.want(any(f"\n## 0.4.0 \u2014 {day}\n" in r.shows("main", "CHANGELOG.md") for day in days), f"the entry is not dated today: {r.shows('main', 'CHANGELOG.md')[:60]!r}")
    case.same((r.on_origin("main"), r.on_origin("develop"), r.tag_on_origin("v0.4.0"), r.on_origin("release/0.4.0")), (r.sha("main"), r.sha("develop"), "", ""), "origin")
    case.same((r.has("release/0.4.0"), r.branch(), r.git("status", "--porcelain")), (False, "develop", ""), "what is left here")
    case.tells("finish again after saying no to the tag", r.finish_release("finish"), 0, "v0.4.0 is landed but not pushed yet", "ask: push-tag v0.4.0")
    r.git("push", "-q", "origin", "v0.4.0")
    case.tells("finish when all is out", r.finish_release("finish"), 2, "no release/* branch to finish")


@shared
def finish_release_push_settings(case):
    """What a finished release pushes follows the two merge settings; without origin nothing is pushed; a rejected push says so"""
    r = case.repo("opened")
    remote = r.origin_refs()
    env = {"CC_GITFLOW_REGULATOR_RELEASE_MERGE": "local", "CC_GITFLOW_REGULATOR_BACK_MERGE": "local"}
    case.tells("plan, both local", r.finish_release("plan", **env), 0, "merge into main (local): will do", "merge back into develop (local): will do")
    case.tells("both local", r.finish_release("finish", **env), 0, "nothing to push", "tagged main as v0.4.0")
    case.same(r.origin_refs(), remote, "origin with both settings local")
    r = case.repo("opened")
    r.git("config", "gitflow.release.backMerge", "local")
    case.tells("only main pushed", r.finish_release("finish"), 0, "pushed main to origin")
    case.want(r.on_origin("main") == r.sha("main") and r.on_origin("develop") != r.sha("develop"), "the wrong branches were pushed")
    r = case.repo("opened")
    for setting in env:
        case.tells(f"a typo in {setting}", r.finish_release("finish", **{setting: "sideways"}), 2, "is 'sideways'", "expected pr, push or local", never=["merged"])
        case.want(not r.sha("v0.4.0"), "a typo in a setting did not stop the release")
    r.git("remote", "remove", "origin")
    case.tells("no origin", r.finish_release("finish"), 0, "nothing pushed", "no origin remote", "v0.4.0 is local", never=["ask:"])
    case.want(r.sha("v0.4.0") and not r.has("release/0.4.0"), "without origin the release did not land here")
    # Origin refuses develop: then main must not go out alone either.
    r = case.repo("opened")
    program(r.origin / "hooks", "update", '#!/bin/sh\n[ "$1" != refs/heads/develop ]\n')
    case.tells("a rejected push", r.finish_release("finish"), 4, "warn: could not push main develop", "nothing was pushed", "ask: push-tag v0.4.0")
    case.same(r.origin_refs(), remote, "origin after a rejected push")


@shared
def finish_release_refusals(case):
    """/finish-release refuses unsaved changes, a missing entry, a wrong manifest, several releases, and a stale main"""
    r = case.repo("opened")

    def refused(what, *texts, mode="finish"):
        case.tells(what, r.finish_release(mode), 2, *texts)
        case.want(not r.sha("v0.4.0") and r.sha("main") == r.sha("v0.3.1"), f"{what}: the release landed anyway")

    entry = r.read("CHANGELOG.md")
    r.write("CHANGELOG.md", entry + "dirty\n")
    refused("unsaved changes", "uncommitted changes")
    r.commit("docs: lose the entry", "CHANGELOG.md", entry.replace("## 0.4.0 ", "## 0.4.01 "))
    for mode in ("plan", "finish"):
        refused("no entry", "CHANGELOG.md has no entry for 0.4.0 on release/0.4.0", mode=mode)
    r.commit("docs: an entry that only looks alike", "CHANGELOG.md", entry.replace("## 0.4.0 ", "## 0x4.0 "))
    refused("an entry that only looks alike", "has no entry for 0.4.0")
    r.write("CHANGELOG.md", entry)
    r.write("package.json", manifest("0.3.9"))
    r.commit("chore: wrong versions", ".claude-plugin/plugin.json", manifest("0.4.0-rc.1"))
    refused("wrong manifests", "manifests not at 0.4.0: .claude-plugin/plugin.json package.json")
    r.write("package.json", '{\n  "name": "x",\n  "version": 4\n}\n')
    r.commit("chore: unreadable version", ".claude-plugin/plugin.json", manifest("0.4.0"))
    refused("a version that is no text", "manifests not at 0.4.0: package.json")
    r.commit("chore: right version", "package.json", manifest("0.4.0"))
    r.git("branch", "release/0.5.0")
    refused("two releases", "several release branches are open: release/0.4.0 release/0.5.0")
    r.git("branch", "-q", "-D", "release/0.5.0")
    r.teammate("main")
    refused("main behind origin", "main is behind origin by 1 commit(s)")
    r = case.repo("opened")
    r.teammate("develop")
    refused("develop behind origin", "develop is behind origin by 1 commit(s)")
    r.git("branch", "-m", "release/0.4.0", "release/next")
    refused("a branch without a version", "release/next is not named release/X.Y.Z")
    r = case.repo("opened")
    r.git("worktree", "add", "-q", (r.folder / "dev").as_posix(), "develop")
    refused("develop open in another folder", "develop is checked out at")
    r.git("tag", "v0.4.0", "develop")
    case.tells("a tag that marks something else", r.finish_release("finish"), 2, "tag v0.4.0 exists but does not mark this release")


@shared
def finish_release_warnings(case):
    """/finish-release warns about files naming the old version, changes no test mentions, and commits only on main"""
    r = case.repo("opened")
    r.write("README.md", "Intro\nInstall 0.3.1 like this\nNot 0.311\n")
    r.write("scripts/tool.sh", "echo tool\n")
    r.write("scripts/covered.sh", "echo covered\n")
    r.write("tests/covered-test.txt", "runs scripts/covered.sh\n")
    r.commit("feat: tools")
    r.git("switch", "-q", "main")
    r.commit("fix: only on main", "hot.md")
    case.tells("plan", r.finish_release("plan"), 0, "warn: still names 0.3.1: README.md:2", "warn: no test change mentions scripts/tool.sh", "warn: main has 1 commit(s) develop does not",
               never=["CHANGELOG.md:", "README.md:3", "mentions scripts/covered.sh", "mentions README.md", "mentions .claude-plugin"])
    r.git("config", "gitflow.testCommand", "true")
    case.tells("finish", r.finish_release("finish"), 0, "warn: still names 0.3.1: README.md:2", "tests: passed", "ask: push-tag v0.4.0")


@shared
def release_finished_elsewhere_is_not_landed_twice(case):
    """If the version's tag is already on origin, /finish-release changes nothing and says what is left to do"""
    r = case.repo("opened")
    r.git("tag", "v0.4.0", "main")
    r.git("push", "-q", "origin", "v0.4.0")
    r.git("tag", "-d", "v0.4.0")
    before = r.refs()
    for mode in ("plan", "finish"):
        case.tells(mode, r.finish_release(mode), 0, "v0.4.0 is already on origin", "finished elsewhere", "next: pull main and develop", "delete the local release/0.4.0", never=["ask:", "merged"])
    case.same(r.refs(), before, "branches here and on origin")


@shared
def conflict_with_main_can_be_resolved(case):
    """A release that conflicts with main changes nothing; after merging main into it and resolving, it lands"""
    r = case.repo("opened")
    r.commit("docs: release notes", "notes.txt", "release\n")
    r.git("switch", "-q", "main")
    before = r.commit("docs: main notes", "notes.txt", "main\n")
    r.git("push", "-q", "origin", "main")
    r.git("switch", "-q", "develop")
    case.tells("finish", r.finish_release("finish"), 3, "conflict: notes.txt", "ask: sync-main", never=["push-tag"])
    case.same((r.sha("main"), r.sha("v0.4.0"), r.branch(), r.sha("MERGE_HEAD"), r.git("status", "--porcelain")), (before, "", "release/0.4.0", "", ""), "after the conflict")
    r.git("switch", "-q", "develop")
    r.write("CHANGELOG.md", "unsaved\n")
    case.tells("sync-main with unsaved changes", r.finish_release("sync-main"), 2, "uncommitted changes")
    r.git("restore", ".")
    case.tells("sync-main", r.finish_release("sync-main"), 3, "conflict: notes.txt", "resolve these files on release/0.4.0", "run finish again")
    case.same((r.branch(), r.sha("MERGE_HEAD")), ("release/0.4.0", before), "the merge left open to resolve")
    r.commit("Merge main", "notes.txt", "both\n")
    case.tells("finish after resolving", r.finish_release("finish"), 0, "merged release/0.4.0 into main", "ask: push-tag v0.4.0")
    case.same(r.shows("main", "notes.txt"), "both\n", "the resolved file on main")
    r = case.repo("opened")
    r.git("switch", "-q", "main")
    fix = r.commit("fix: elsewhere", "hot.md")
    case.tells("sync-main without a conflict", r.finish_release("sync-main"), 0, "merged main into release/0.4.0", "run finish again")
    case.want(r.inside(fix, "release/0.4.0") and r.branch() == "release/0.4.0", "main is not in the release branch")


@shared
def conflict_with_develop_resumes(case):
    """A conflict while merging back keeps main and the tag; running /finish-release again skips what is done"""
    r = case.repo("opened")
    r.commit("docs: release notes", "notes.txt", "release\n")
    r.git("switch", "-q", "develop")
    develop = r.commit("docs: develop notes", "notes.txt", "develop\n")
    case.tells("finish", r.finish_release("finish"), 3, "tagged main as v0.4.0", "conflict: notes.txt", "next: merge release/0.4.0 into develop by hand", "local only", never=["ask:", "pushed"])
    tag = r.git("rev-parse", "v0.4.0")
    case.same((r.sha("develop"), r.branch(), r.sha("MERGE_HEAD"), r.on_origin("main") != r.sha("main")), (develop, "release/0.4.0", "", True), "after the conflict")
    case.tells("plan in between", r.finish_release("plan"), 0, "merge into main (push): done", "tag v0.4.0: done", "merge back into develop (push): will do", never=["tests: run on"])
    r.write("CHANGELOG.md", r.read("CHANGELOG.md") + "edited\n")
    case.tells("resuming with unsaved changes", r.finish_release("finish"), 2, "uncommitted changes")
    case.want("edited" in r.read("CHANGELOG.md"), "resuming lost an unsaved change")
    r.git("restore", ".")
    r.git("switch", "-q", "develop")
    r.tried("merge", "-q", "--no-ff", "release/0.4.0", "-m", "Merge by hand")
    r.commit("Merge by hand", "notes.txt", "both\n")
    case.tells("finish again", r.finish_release("finish"), 0, "pushed main develop to origin", "deleted branch release/0.4.0", "ask: push-tag v0.4.0", never=["merged release/0.4.0 into main", "tagged main", "merged v0.4.0"])
    case.same((r.git("rev-parse", "v0.4.0"), r.on_origin("main"), r.on_origin("develop")), (tag, r.sha("main"), r.sha("develop")), "after finishing again")


@shared
def changelog_entry_is_dated_carefully(case):
    """Dating the entry keeps line endings, other entries and an existing date as they are"""
    r = case.repo("opened")
    text = f"# Changelog\n\n## 0.4.0 {UNRELEASED}\n\n- a thing\n\n## 0.3.1 {UNRELEASED}\n".replace("\n", "\r\n")
    r.commit("docs: windows changelog", "CHANGELOG.md", text)
    case.tells("finish", r.finish_release("finish"), 0, "dated the 0.4.0 changelog entry")
    case.same(undated(r.shows("main", "CHANGELOG.md")), text.replace("unreleased", "DATE", 1), "a changelog with Windows line endings")
    r = case.repo("opened")
    dated = "# Changelog\n\n## 0.4.0 \u2014 2026-02-03\n\n- a thing\n"
    r.commit("docs: dated by hand", "CHANGELOG.md", dated)
    case.tells("finish with a date set by hand", r.finish_release("finish"), 0, never=["dated the 0.4.0"])
    case.same(r.shows("main", "CHANGELOG.md"), dated, "an entry dated by hand")


@shared
def finish_release_cleans_up_after_itself(case):
    """After a release, features that waited for it are cleaned up, and origin's release branch is only deleted after asking"""
    r = case.repo("opened")
    tree = r.tree("held", "release/0.4.0")
    r.merge("feature/held")
    r.git("push", "-q", "origin", "release/0.4.0")
    r.git("config", "gitflow.branch.release/0.4.0.base", "develop")
    r.git("config", "gitflow.feature.merge", "pr")           # nothing is left to merge, so no PR is needed either
    r.git("switch", "-q", "develop")
    r.feature("other")
    done = r.finish_release("finish")
    case.tells("finish", done, 0, "cleaning up feature/held (it was held for release/0.4.0)", "deleted branch feature/held")
    case.same((r.has("feature/held"), tree.exists(), r.has("feature/other")), (False, False, True), "waiting feature, its worktree, another feature")
    case.want(r.on_origin("release/0.4.0"), "origin's release branch was deleted without asking")
    case.same(r.setting("gitflow.branch.release/0.4.0.base"), "", "the release's settings in git config")
    asked = re.search(r"^ask: delete-remote release/0.4.0 ([0-9a-f]{40})", done["all"], re.M)
    case.want(asked, "does not ask about origin's release branch")
    if asked:
        case.tells("the yes to deleting it", r.finish("delete-remote", "release/0.4.0", asked[1]), 0, "deleted origin/release/0.4.0")


@shared
def release_from_a_worktree(case):
    """A release or hotfix run from a worktree stays in that worktree; the main checkout and its files are not touched"""
    r = case.repo("release")
    r.git("switch", "-q", "-c", "feature/mine")
    r.write("CHANGELOG.md", "unsaved in the main checkout\n")
    before = r.sha("HEAD"), r.git("status", "--porcelain"), "feature/mine"
    desk = r.tree("desk", "main", "desk", commit=False)

    def untouched(what):
        case.same((r.sha("HEAD"), r.git("status", "--porcelain"), r.branch()), before, f"the main checkout after {what}")

    case.tells("start-release", r.start_release("start", at=desk), 0, "created release/0.4.0 from develop")
    untouched("start-release")
    r.start_hotfix("start", at=desk)
    r.commit("fix: the urgent bug", "fix.md", at=desk)
    case.tells("finish-hotfix", r.finish_hotfix("finish", at=desk), 0, "merged v0.3.2 into release/0.4.0")
    untouched("finish-hotfix")
    case.tells("finish-release", r.finish_release("finish", at=desk), 0, "pushed main develop to origin", "ask: push-tag v0.4.0")
    untouched("finish-release")
    case.same((r.branch(at=desk), r.git("status", "--porcelain", at=desk), r.inside("v0.4.0", "develop")), ("develop", "", True), "the worktree after the release")
    r.write("RELEASING.md", "## Notify\n\n- the wiki\n", desk)
    case.tells("publish", r.finish_release("publish", at=desk), 0, "notify: the wiki", f"announce: {PROJECT} v0.4.0 is out")


@shared
def release_with_branch_names_of_my_own(case):
    """Releases and hotfixes use the integration and production branches named in git config or the settings"""
    r = case.repo("release")
    for old, new, key in (("develop", "trunk", "develop"), ("main", "live", "master")):
        r.git("branch", "-m", old, new)
        r.git("push", "-q", "-u", "origin", new)
        r.git("config", f"gitflow.branch.{key}", new)
    case.tells("start", r.start_release("start"), 0, "created release/0.4.0 from trunk")
    case.tells("finish", r.finish_release("finish"), 0, "tagged live as v0.4.0", "merged v0.4.0 into trunk", "pushed live trunk to origin")
    case.same((r.sha("v0.4.0"), r.on_origin("live"), r.on_origin("trunk")), (r.sha("live"), r.sha("live"), r.sha("trunk")), "after the release")
    case.tells("a hotfix", r.start_hotfix("start"), 0, "created hotfix/0.4.1 from live")
    r.git("branch", "next", "trunk")
    case.tells("the variable wins", r.finish_hotfix("plan", CC_GITFLOW_REGULATOR_BASE="next"), 0, "hotfix/0.4.1 -> live (tag v0.4.1), then -> next")


# --- hotfixes -----------------------------------------------------------------------------

def urgent_fix(r):
    r.start_hotfix("start")
    return r.commit("fix: the urgent bug", "fix.md", "fixed\n")


@shared
def hotfix_reaches_develop(case):
    """/finish-hotfix lands on main with its own tag, fills an empty changelog entry and merges into develop"""
    r = case.repo("release")
    fix = urgent_fix(r)
    case.tells("plan", r.finish_hotfix("plan"), 0, "plan: hotfix hotfix/0.3.2 -> main (tag v0.3.2), then -> develop")
    case.tells("finish", r.finish_hotfix("finish"), 0, "tagged main as v0.3.2", "merged v0.3.2 into develop", "pushed main develop to origin", "deleted branch hotfix/0.3.2", "ask: push-tag v0.3.2")
    case.same((r.sha("v0.3.2"), r.inside(fix, "main"), r.inside("v0.3.2", "develop"), r.has("hotfix/0.3.2")), (r.sha("main"), True, True, False), "where the fix is")
    case.same(undated(r.shows("main", "CHANGELOG.md")), undated("# Changelog\n\n## 0.3.2 \u2014 DATE\n\n### Fixed\n\n- the urgent bug\n\n" + OLD_ENTRY), "the filled changelog")
    # An entry somebody wrote stays.
    r = case.repo("release")
    urgent_fix(r)
    r.commit("docs: my words", "CHANGELOG.md", f"# Changelog\n\n## 0.3.2 {UNRELEASED}\n\n- my words\n\n{OLD_ENTRY}")
    r.finish_hotfix("finish")
    text = r.shows("main", "CHANGELOG.md")
    case.want("- my words" in text and "the urgent bug" not in text, f"a written entry was changed: {text!r}")


@shared
def hotfix_goes_into_the_open_release(case):
    """With a release open, the hotfix is merged into it: the release keeps its version, both changelog entries and the fix"""
    r = case.repo("release")
    needs = ',\n  "dependencies": {{\n    "a": "{}"\n  }}'
    r.git("switch", "-q", "main")
    r.commit("chore: package", "package.json", manifest("0.3.1", rest=needs.format("1.0.0")))
    r.merge("main", into="develop")
    r.git("push", "-q", "origin", "main", "develop")
    r.start_release("start", "0.4.0")
    r.start_hotfix("start")
    r.commit("fix: bump a", "package.json", manifest("0.3.2", rest=needs.format("1.0.9")))
    develop = r.sha("develop")
    case.tells("plan", r.finish_hotfix("plan"), 0, "then -> release/0.4.0", "merge back into release/0.4.0")
    case.tells("finish", r.finish_hotfix("finish"), 0, "settled the version conflict in .claude-plugin/plugin.json", "settled the version conflict in CHANGELOG.md", "merged v0.3.2 into release/0.4.0", "pushed main to origin", never=["conflict:"])
    case.same((r.inside("v0.3.2", "release/0.4.0"), r.sha("develop"), r.branch()), (True, develop, "release/0.4.0"), "where the fix is")
    case.same(r.shows("release/0.4.0", "package.json"), manifest("0.4.0", rest=needs.format("1.0.9")), "package.json in the release")
    case.same(r.shows("release/0.4.0", ".claude-plugin/plugin.json"), manifest("0.4.0"), "plugin.json in the release")
    text = r.shows("release/0.4.0", "CHANGELOG.md")
    case.want(all(t in text for t in (f"## 0.4.0 {UNRELEASED}", "- a new thing", "## 0.3.2 \u2014 ", "- bump a", "- old")) and "<<<<" not in text and ">>>>" not in text, f"the merged changelog: {text!r}")
    case.same(r.on_origin("release/0.4.0"), "", "a release branch that was never pushed")
    # A real conflict still stops.
    r = case.repo("opened")
    release = r.commit("fix: other", "fix.md", "other\n")
    urgent_fix(r)
    case.tells("a real conflict", r.finish_hotfix("finish"), 3, "conflict: fix.md", "next: merge hotfix/0.3.2 into release/0.4.0 by hand")
    case.same((r.sha("release/0.4.0"), r.sha("v0.3.2"), r.branch(), r.git("status", "--porcelain")), (release, r.sha("main"), "hotfix/0.3.2", ""), "after a real conflict")


# --- publishing -------------------------------------------------------------------------------

def landed(case):
    """A finished 0.4.0 whose tag is still only here."""
    r = case.repo("opened")
    r.merge("release/0.4.0", into="main")
    r.git("tag", "-a", "v0.4.0", "-m", "v0.4.0")
    r.merge("v0.4.0", into="develop")
    r.git("branch", "-q", "-D", "release/0.4.0")
    r.git("push", "-q", "origin", "main", "develop")
    return r


@shared
def publish_pushes_tag_and_release_page(case):
    """Publishing pushes the tag, makes the GitHub Release with the changelog entry, and prints how to undo and whom to tell"""
    r = landed(case)
    r.write("RELEASING.md", "# Releasing\r\n\r\n- not this\r\n\r\n## Notify\r\n\r\n- the team wiki\r\n- an email to ops\r\n\r\n## After\r\n\r\n- nor this\r\n")
    done = r.finish_release("publish")
    case.want("\r" not in done["out"], "the text to paste carries Windows line endings from RELEASING.md")
    case.tells("publish", done, 0, "pushed v0.4.0 to origin", "created the GitHub Release v0.4.0", "rollback: gh release delete v0.4.0", "rollback: git push origin :refs/tags/v0.4.0", "rollback: git tag -d v0.4.0",
               f"rollback: git revert -m 1 {r.git('rev-parse', '--short', 'main')}", "notify: the team wiki\nnotify: an email to ops\n", f"announce: {PROJECT} v0.4.0 is out", "announce: - a new thing", never=["nor this", "not this", "warn:"])
    case.same(r.tag_on_origin("v0.4.0"), r.sha("main"), "the tag on origin")
    case.want("gh release create v0.4.0 --title v0.4.0" in r.gh_log(), f"gh was called as {r.gh_log()[:200]!r}")
    case.same(r.gh_log().split("NOTES\n")[-1], "### Added\n\n- a new thing\n", "notes on the GitHub Release")
    for what, env, config in (("the variable", {"CC_GITFLOW_REGULATOR_GH_RELEASE": "0"}, "true"), ("git config", {}, "false")):
        r = landed(case)
        r.git("config", "gitflow.release.githubRelease", config)
        case.tells(f"release page switched off by {what}", r.finish_release("publish", **env), 0, "GitHub Release skipped", "no RELEASING.md")
        case.want("release create" not in r.gh_log() and r.tag_on_origin("v0.4.0"), f"switching the page off by {what} did not work")
    r = landed(case)
    case.tells("gh fails", r.finish_release("publish", GH_FAILS="release create"), 0, "warn: GitHub Release not created", "run: gh release create v0.4.0 --title v0.4.0 --notes-from-tag")
    case.want(r.tag_on_origin("v0.4.0"), "the tag was not pushed when gh failed")
    r = landed(case)
    r.finish_release("publish", CC_GITFLOW_REGULATOR_CHANGELOG="0")
    case.same(r.gh_log().split("NOTES\n")[-1], "### Added\n\n- a new thing\n", "notes taken from the commits")


@shared
def publish_refusals(case):
    """Publishing refuses without an origin, without a release tag, or when the tag cannot be pushed"""
    r = landed(case)
    r.lose_origin()
    case.tells("unreachable origin", r.finish_release("publish"), 2, "could not push v0.4.0 to origin")
    case.want("release create" not in r.gh_log(), "a GitHub Release was made for a tag that is not on origin")
    r.git("remote", "remove", "origin")
    case.tells("no origin", r.finish_release("publish"), 2, "no origin remote")
    case.tells("no tag", case.repo().finish_release("publish"), 2, "no vX.Y.Z tag on main")


# --- releases through pull requests -------------------------------------------------------

def by_default(r):
    """Undo the shortcut of the ready-made projects: releases go to main through a PR again."""
    r.git("config", "--unset", "gitflow.release.merge")
    return r


@shared
def release_goes_through_a_pr_by_default(case):
    """By default /finish-release opens a PR into main and stops; once GitHub merged it, the next run tags and merges back"""
    r = by_default(case.repo("opened"))
    main = r.sha("main")
    case.tells("plan", r.finish_release("plan"), 0, "merge into main (pr): via a PR from release/0.4.0", "merge commit", "merge back into develop (push): will do")
    case.tells("finish", r.finish_release("finish"), 0, "opened PR https://example.test/pull/1", "deleted the local release/0.4.0", "git switch release/0.4.0", re.compile("^next: merge the PR with a merge commit", re.M), never=["ask:", "tagged"])
    case.want(all(t in r.gh_log() for t in ("gh pr create --base main --head release/0.4.0 --title Release 0.4.0", "- a new thing", "merge commit", "/finish-release")), f"the PR: {r.gh_log()[:500]}")
    case.same((r.sha("main"), r.on_origin("main"), r.sha("v0.4.0"), r.has("release/0.4.0"), r.branch()), (main, main, "", False, "develop"), "while the PR is open")
    case.want("## 0.4.0 \u2014 DATE" in undated(r.shows("origin/release/0.4.0", "CHANGELOG.md")), "the entry in the PR is not dated")
    case.tells("plan while the PR is open", r.finish_release("plan"), 0, "release/0.4.0 is on origin only")
    case.want(not r.has("release/0.4.0"), "a plan brought the branch back")
    case.tells("starting another release", r.start_release("start", "0.5.0"), 2, "release/0.4.0 is still open")
    r.git("switch", "-q", "release/0.4.0")        # the documented way to change it while the PR is open
    more = r.commit("fix: review", "review.md")
    case.tells("finish again after a change", r.finish_release("finish"), 0, "PR already open", "deleted the local release/0.4.0")
    case.same((r.on_origin("release/0.4.0"), r.prs_opened()), (more, 1), "the branch on origin, and PRs opened")
    case.tells("finish with nothing new", r.finish_release("finish"), 0, "restored release/0.4.0 from origin", "PR already open")
    case.same((r.has("release/0.4.0"), r.prs_opened()), (False, 1), "local branch and PRs")
    merge = r.github_merges("main", "release/0.4.0")
    case.tells("finish after the merge", r.finish_release("finish"), 0, "restored release/0.4.0 from origin", "fast-forwarded main from origin", "tagged main as v0.4.0", "merged v0.4.0 into develop", "pushed develop to origin", "deleted branch release/0.4.0",
               "ask: delete-remote release/0.4.0", "ask: push-tag v0.4.0", never=["merged release/0.4.0 into main"])
    case.same((r.sha("v0.4.0"), r.sha("main"), r.on_origin("main"), r.on_origin("develop"), r.inside("v0.4.0", "develop"), r.has("release/0.4.0")), (merge, merge, merge, r.sha("develop"), True, False), "after the merge")


@shared
def release_pr_safeguards(case):
    """The PR route refuses squashed PRs, a missing login or origin, and never merges locally instead or brings back a deleted release"""
    r = by_default(case.repo("opened"))
    case.tells("not logged in to gh", r.finish_release("finish", GH_LOGGED_OUT="1"), 2, "needs gh, installed and logged in")
    case.same((r.on_origin("release/0.4.0"), r.sha("v0.4.0"), r.has("release/0.4.0")), ("", "", True), "after refusing without a login")
    case.tells("the PR cannot be opened", r.finish_release("finish", GH_FAILS="pr create"), 2, "gh pr create failed", "open a PR into main by hand")
    case.want(r.has("release/0.4.0"), "the local branch was deleted though no PR was opened")
    r.finish_release("finish")
    r.github_merges("main", "release/0.4.0", squash=True)
    case.tells("a squashed PR", r.finish_release("finish"), 2, "squashed or rebased", "main does not contain release/0.4.0")
    case.same((r.sha("v0.4.0"), r.prs_opened()), ("", 2), "after a squashed PR")
    r = by_default(case.repo("opened"))
    r.finish_release("finish")
    r.git("branch", "-q", "-D", "release/0.4.0", at=r.origin)
    case.tells("a release deleted on origin", r.finish_release("finish"), 2, "no release/* branch to finish")
    case.want(not r.has("release/0.4.0"), "a deleted release came back from a stale copy")
    r = by_default(case.repo("opened"))
    r.git("worktree", "add", "-q", (r.folder / "dev").as_posix(), "develop")
    case.tells("develop open elsewhere", r.finish_release("finish"), 2, "develop is checked out at")
    case.same((r.has("release/0.4.0"), r.on_origin("release/0.4.0")), (True, ""), "after refusing")
    r.git("worktree", "remove", (r.folder / "dev").as_posix())
    r.git("remote", "remove", "origin")
    case.tells("no origin", r.finish_release("finish"), 2, "needs an origin remote")
    case.want(not r.sha("v0.4.0"), "the PR route fell back to a local merge")


@shared
def hotfix_through_prs(case):
    """A hotfix finished while the release waits in its PR goes into that release, and gets a PR title of its own"""
    r = by_default(case.repo("opened"))
    r.commit("feat: in the release", "in.md")
    r.finish_release("finish")
    fix = urgent_fix(r)
    case.tells("finish", r.finish_hotfix("finish", CC_GITFLOW_REGULATOR_RELEASE_MERGE="push"), 0, "restored release/0.4.0 from origin", "merged v0.3.2 into release/0.4.0", "pushed main release/0.4.0 to origin")
    case.same((r.inside(fix, r.on_origin("release/0.4.0")), r.inside(fix, "develop")), (True, False), "the fix in the release's PR, and in develop")
    r = by_default(case.repo("release"))
    urgent_fix(r)
    case.tells("a hotfix by PR", r.finish_hotfix("finish"), 0, "opened PR", "deleted the local hotfix/0.3.2")
    case.want("gh pr create --base main --head hotfix/0.3.2 --title Hotfix 0.3.2" in r.gh_log() and "/finish-hotfix" in r.gh_log(), f"the PR: {r.gh_log()[:400]}")
    r.github_merges("main", "hotfix/0.3.2")
    case.tells("the hotfix after its merge", r.finish_hotfix("finish"), 0, "tagged main as v0.3.2", "merged v0.3.2 into develop", "ask: push-tag v0.3.2")


@shared
def merge_back_through_a_pr(case):
    """With the merge back set to pr, develop is only changed by a PR from main, and the next run cleans up"""
    r = case.repo("opened")
    r.git("config", "gitflow.release.backMerge", "pr")
    develop = r.sha("develop")
    case.tells("a PR from a main that stays local", r.finish_release("finish", CC_GITFLOW_REGULATOR_RELEASE_MERGE="local"), 2, "never pushes")
    case.want(not r.sha("v0.4.0"), "the release landed in spite of the refusal")
    case.tells("plan", r.finish_release("plan"), 0, "merge into main (push): will do", "merge back into develop (pr): via a PR from main")
    case.tells("finish", r.finish_release("finish"), 0, "tagged main as v0.4.0", "pushed main to origin", "opened PR", re.compile("^next: merge the PR with a merge commit", re.M), never=["ask:", "merged v0.4.0 into develop"])
    case.want("gh pr create --base develop --head main" in r.gh_log(), f"the PR: {r.gh_log()[:300]}")
    case.same((r.sha("develop"), r.on_origin("main"), r.has("release/0.4.0")), (develop, r.sha("main"), True), "while the PR is open")
    merge = r.github_merges("develop", "main")
    case.tells("finish after the merge", r.finish_release("finish"), 0, "fast-forwarded develop from origin", "deleted branch release/0.4.0", "ask: push-tag v0.4.0")
    case.same((r.sha("develop"), r.has("release/0.4.0"), r.prs_opened()), (merge, False, 1), "after the merge")


# =========================== other systems ================================================

@shared
def whole_cycle_with_mac_and_windows_habits(case):
    """The whole cycle works with macOS's older bash and tools, and with the way Git Bash rewrites arguments"""
    if case.ctx.system != "linux":
        return                                    # the real thing is under test there
    r = case.repo("release")
    missing = {"gh", "jq", "timeout", *NOTIFIERS}
    path = str(case.kit.fakes) + os.pathsep + tools_without(r.folder / "mac", case.ctx.env, missing, {**MAC_TOOLS, "git": GIT_BASH_GIT})
    r.env.update(PATH=path, BASH_COMPAT="3.2")
    case.tells("start-feature", r.start("start", "Say Hi"), 0, "created feature/say-hi")
    r.commit("feat: hi", "hi.md")
    case.tells("finish-feature", r.finish("finish"), 0, "deleted branch feature/say-hi")
    tree = r.fresh_tree("w")
    case.message("rename", r.hook("rename", tree))
    case.same((r.branch(at=tree), r.sha("HEAD", at=tree)), ("feature/w", r.sha("develop")), "a new worktree")
    r.git("worktree", "remove", "--force", tree.as_posix())
    r.git("branch", "-q", "-D", "feature/w")
    merged_on_github(r, "gone")
    case.want("deleted feature/gone" in json.dumps(case.message("session start", r.session_start())), "session start did not prune")
    r.git("switch", "-q", "develop")
    r.git("merge", "-q", "--ff-only", "origin/develop")
    r.commit("test: one", "tests/a.sh", "exit 0\n")
    r.git("push", "-q", "origin", "develop")
    case.tells("start-release", r.start_release("start"), 0, "created release/0.4.0 from develop", "tests: passed")
    case.same((r.read(".claude-plugin/plugin.json"), r.read(".claude-plugin/marketplace.json")), (manifest("0.4.0"), marketplace(("x", "0.4.0"))), "the bumped manifests")
    urgent_fix(r)
    case.tells("finish-hotfix", r.finish_hotfix("finish"), 0, "settled the version conflict", "merged v0.3.2 into release/0.4.0")
    r.commit("chore: wrong version", ".claude-plugin/plugin.json", manifest("0.3.9"))
    case.tells("finish-release with a wrong manifest", r.finish_release("finish"), 2, "manifests not at 0.4.0: .claude-plugin/plugin.json")
    r.commit("chore: right version", ".claude-plugin/plugin.json", manifest("0.4.0"))
    case.tells("finish-release", r.finish_release("finish"), 0, "ask: push-tag v0.4.0", "tests: passed")
    case.want("\n## 0.4.0 \u2014 DATE\n" in undated(r.shows("main", "CHANGELOG.md")), "the entry is not dated cleanly")
    case.tells("publish", r.finish_release("publish"), 0, "created the GitHub Release v0.4.0")

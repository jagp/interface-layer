"""Behaviour checks for omnilog, the append-only action log.

Every check fires the commands registered in the installed hooks.json, the way Claude
Code does (Git Bash on Windows, /bin/sh elsewhere), and reads the log they leave behind.
What a line must look like comes from the plugin's README, CHANGELOG and code comments.
Where `powershell` is missing and the hooks still need it, nothing can run: the generic
part of the lab reports that once, and every check here stays silent.
"""
import functools
import json
import os
import re
import shutil
import stat
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

WINDOWS = os.name == "nt"
STAMP = r"\[(\d\d-\d\d-\d\d \d\d:\d\d)\]"
DEFAULT_LOG = Path(".claude") / ".omnilog" / ".omnilog.md"
SETTINGS = Path(".claude") / "omnilog.local.md"
PROBE = {"tool_name": "Bash", "tool_input": {"description": "probe", "command": "x"}}
PROBE_LINE = ["probe <Bash>"]


# --- firing hooks -----------------------------------------------------------------------

def shell():
    """The shell Claude Code gives a hook. A bare `bash` on Windows may be WSL, so go through git."""
    if not WINDOWS:
        return ["/bin/sh", "-c"]
    git = shutil.which("git")
    for parent in Path(git).resolve().parents if git else ():
        if (parent / "bin" / "bash.exe").exists():
            return [str(parent / "bin" / "bash.exe"), "-c"]
    return ["powershell", "-NoProfile", "-NonInteractive", "-Command"]


def commands(root, event, tool=""):
    """Commands hooks.json registers for an event (and a tool), as written."""
    table = json.loads((Path(root) / "hooks" / "hooks.json").read_text("utf-8")).get("hooks", {})
    found = []
    for group in table.get(event, []):
        matcher = group.get("matcher") or "*"
        if matcher == "*" or re.fullmatch(matcher, tool):
            found += [hook["command"] for hook in group.get("hooks", []) if hook.get("command")]
    return found


def fire(ctx, event, payload, cwd, env, root=None):
    """Run one event's hooks. Returns the problem with how they ended, or None."""
    root = Path(root or ctx.root)
    text = payload if isinstance(payload, str) else json.dumps({"hook_event_name": event, "session_id": "lab", "cwd": str(cwd), **payload})
    tool = payload.get("tool_name", "") if isinstance(payload, dict) else ""
    found = commands(root, event, str(tool))
    if len(found) != 1:
        return f"hooks.json has {len(found)} commands for {event} {tool}, expected one"
    where = root.as_posix() if WINDOWS else str(root)
    env = {"CLAUDE_PLUGIN_ROOT": where, **env}
    done = ctx.run([*shell(), found[0].replace("${CLAUDE_PLUGIN_ROOT}", where)], cwd, stdin=text, env=env)
    if done["timed_out"] or done["exit"] != 0:
        return f"{event} hook ended with exit code {done['exit']}{' (timed out)' if done['timed_out'] else ''}: {done['err'][-300:]}"
    if done["out"].strip():
        return f"{event} hook printed to the session: {done['out'][-200:]!r}"
    return None


def together(jobs):
    """Run functions side by side (starting PowerShell is slow); results in order."""
    with ThreadPoolExecutor(6) as pool:
        return [f.result() for f in [pool.submit(job) for job in jobs]]


@functools.lru_cache(None)
def powershell_missing(root, path):
    """True when the hooks cannot start here because they call a PowerShell that is not installed."""
    if WINDOWS:
        return False
    command = next(iter(commands(root, "PostToolUse", "Bash")), "").replace("${CLAUDE_PLUGIN_ROOT}", str(root))
    tried = subprocess.run(["/bin/sh", "-c", command], env={"PATH": path, "OMNILOG_ENABLED": "off"}, input=b"", capture_output=True, timeout=60)
    return tried.returncode == 127 and b"powershell" in tried.stderr


def needs_hooks(check):
    """Skip a check where no hook can start."""
    @functools.wraps(check)
    def wrapped(ctx):
        return None if powershell_missing(ctx.root, ctx.env.get("PATH", "")) else check(ctx)
    return wrapped


# --- reading the log --------------------------------------------------------------------

def lines(path):
    """(problem, lines without their time stamp). A missing log has no lines."""
    if not path.is_file():
        return None, []
    raw = path.read_bytes()
    if any(b > 126 or (b < 32 and b not in (10, 13)) for b in raw):
        return f"the log holds bytes that are not printable ASCII: {raw[-200:]!r}", []
    if raw and not raw.endswith(b"\n"):
        return f"the last line of the log is not finished: {raw[-80:]!r}", []
    out = []
    for line in raw.decode("ascii").splitlines():
        match = re.fullmatch(STAMP + r" (.*<[^<>]*>)", line)
        if not match:
            return f"a line is not in the form [YY-MM-DD HH:mm] text <type>: {line[:200]!r}", []
        out.append(match[2])
    return None, out


def short(items):
    return " | ".join(i if len(i) < 160 else f"{i[:70]}...({len(i)} characters)...{i[-40:]}" for i in items) or "nothing"


def compare(label, path, want):
    problem, got = lines(path)
    if problem:
        return f"{label}: {problem}"
    if got != want:
        return f"{label}: logged {short(got)}; expected {short(want)}"
    return None


def first(problems):
    """Join up to three problems into one text; None when there are none."""
    return "; ".join([p for p in problems if p][:3]) or None


def logged(ctx, cases, project=None):
    """cases: (label, event, payload, expected text or None for no line). One fresh log each."""
    jobs = []
    for index, (label, event, payload, want) in enumerate(cases):
        folder = ctx.folder("case")
        log = folder / "log.md"
        env = {"OMNILOG_FILE": str(log), "CLAUDE_PROJECT_DIR": project or str(folder)}

        def job(label=label, event=event, payload=payload, want=want, folder=folder, log=log, env=env):
            return ((problem := fire(ctx, event, payload, folder, env)) and f"{label}: {problem}") or compare(label, log, [] if want is None else [want])
        jobs.append(job)
    return first(together(jobs))


def use(tool, given=None, **more):
    return {"tool_name": tool, "tool_input": given or {}, "tool_use_id": "toolu_1", "tool_response": {"ok": True}, **more}


def place(ctx, name="project", settings=None, files=None, git=False):
    """A project folder, with .claude/omnilog.local.md when settings (text or bytes) are given."""
    folder = ctx.folder(name, git=git)
    for path, text in {**({SETTINGS: settings} if settings is not None else {}), **(files or {})}.items():
        (folder / path).parent.mkdir(parents=True, exist_ok=True)
        (folder / path).write_bytes(text if isinstance(text, bytes) else text.encode("utf-8"))
    return folder


def where_it_lands(ctx, cases):
    """cases: (label, project folder, extra environment, {path: expected lines}). Fires one
    probe per case; a path expected to hold [] must not have been created."""
    def one(label, folder, env, want):
        problem = fire(ctx, "PostToolUse", PROBE, folder, {"CLAUDE_PROJECT_DIR": str(folder), **env})
        if problem:
            return f"{label}: {problem}"
        for path, expected in want.items():
            if not expected and Path(path).exists():
                return f"{label}: {path} was created"
            problem = compare(f"{label} ({Path(path).name})", Path(path), expected)
            if problem:
                return problem
    return first(together([functools.partial(one, *case) for case in cases]))


# --- transcripts ------------------------------------------------------------------------

def said(request, tokens=None, *blocks, model="claude-x", **more):
    usage = {} if tokens is None else {"usage": {"input_tokens": 11, "cache_read_input_tokens": 7000, "output_tokens": tokens}}
    return {"type": "assistant", "requestId": request, "message": {"role": "assistant", "model": model, **usage, "content": list(blocks)}, **more}


def asked(content, **more):
    return {"type": "user", "message": {"role": "user", "content": content}, **more}


def call(ident):
    return {"type": "tool_use", "id": ident, "name": "Bash", "input": {}}


def answer(ident):
    return asked([{"type": "tool_result", "tool_use_id": ident, "content": "ok"}])


TEXT = {"type": "text", "text": "words"}
EARLIER = [asked("earlier prompt"), said("r0", 1000, call("t0")), answer("t0"), said("r00", 2000, TEXT)]


def turns(ctx, cases):
    """cases: (label, transcript lines, 'N' tool calls, cost or None)."""
    jobs = []
    for label, items, calls, cost in cases:
        folder = ctx.folder("turn")
        transcript = folder / "talk.jsonl"
        transcript.write_bytes("".join((i if isinstance(i, str) else json.dumps(i)) + "\n" for i in items).encode("utf-8"))
        jobs.append((label, "Stop", {"transcript_path": str(transcript), "stop_hook_active": False},
                     f"response - {calls} tool call(s) <Stop{'' if cost is None else f':{cost}'}>"))
    return logged(ctx, jobs)


# --- the line ---------------------------------------------------------------------------

@needs_hooks
def line_shape(ctx):
    """Each action adds one line, [YY-MM-DD HH:mm] text <type>, with the current time, below the older ones"""
    folder = ctx.folder()
    log = folder / "log.md"
    old = "[26-01-01 00:00] older entry <Bash>"
    log.write_bytes((old + "\n").encode())
    env = {"OMNILOG_FILE": str(log), "CLAUDE_PROJECT_DIR": str(folder)}
    before = time.time()
    for event, payload in (("PostToolUse", PROBE), ("SubagentStop", {"agent_id": "abc", "agent_type": "Explore"}), ("Stop", {"stop_hook_active": False})):
        problem = fire(ctx, event, payload, folder, env)
        if problem:
            return problem
    if not log.read_text("ascii", "replace").startswith(old):
        return "an entry that was already in the log changed"
    problem = compare("three actions", log, ["older entry <Bash>", *PROBE_LINE, "Subagent finished (#abc) Explore <SubagentStop>", "response - 0 tool call(s) <Stop>"])
    if problem:
        return problem
    minutes = {time.strftime("%y-%m-%d %H:%M", time.localtime(t)) for t in range(int(before) - 60, int(time.time()) + 61, 30)}
    for stamp in re.findall("^" + STAMP, log.read_text("ascii"), re.M)[1:]:
        if stamp not in minutes:
            return f"time stamp {stamp} is not the current local time ({time.strftime('%y-%m-%d %H:%M')})"


@needs_hooks
def ascii_only(ctx):
    """Unicode becomes plain ASCII: dashes, quotes, dots and bullets are kept in spirit, the rest turns into ?"""
    text = "em\u2014en\u2013x \u201cq\u201d \u2018s\u2019 end\u2026 \u2022item caf\u00e9 \u65e5\u672c hard\u00a0space \U0001f680go ~!@#$%^&*()_+|{}[]:;,./`\\ \u0007bell"
    want = "em-en-x \"q\" 's' end... *item caf? ?? hard space ??go ~!@#$%^&*()_+|{}[]:;,./`\\ ?bell"
    raw = json.dumps({"hook_event_name": "PostToolUse", "tool_name": "Bash", "tool_input": {"description": text}}, ensure_ascii=False)
    return logged(ctx, [
        ("description", "PostToolUse", use("Bash", {"description": text}), want + " <Bash>"),
        ("description sent as raw UTF-8", "PostToolUse", raw, want + " <Bash>"),
        ("pattern", "PostToolUse", use("Grep", {"pattern": text}), want + " <Grep>"),
        ("subagent purpose", "PostToolUse", use("Agent", {"description": text}), "Spun off new subagent for " + want + " <Agent>"),
        ("subagent type", "SubagentStop", {"agent_id": "a4864e002ce7efac2", "agent_type": text}, "Subagent finished (#a4864e00) " + want + " <SubagentStop>"),
        ("tool name", "PostToolUse", use("caf\u00e9\u2014tool"), "<caf?-tool>"),
    ])


@needs_hooks
def one_line_each(ctx):
    """Line breaks and tabs become single spaces, so no text can break or forge an entry"""
    return logged(ctx, [
        ("line breaks", "PostToolUse", use("Bash", {"description": "a\nb\r\nc\td\n\n\n  e"}), "a b c d e <Bash>"),
        ("spaces around", "PostToolUse", use("Bash", {"description": "  \n padded \n "}), "padded <Bash>"),
        ("forged entry", "PostToolUse", use("Bash", {"description": "real\n[26-01-01 00:00] forged <Stop:9999>\nmore"}),
         "real [26-01-01 00:00] forged <Stop:9999> more <Bash>"),
        ("Unicode line separators", "PostToolUse", use("Bash", {"description": "a\u2028b\u2029c\u0085d\u3000e\u000bf\u000cg"}), "a b c d e f g <Bash>"),
        ("tool name", "PostToolUse", use("mcp__a\nb"), "<mcp__a b>"),
        ("subagent type", "SubagentStop", {"agent_id": "abc", "agent_type": "a\nb"}, "Subagent finished (#abc) a b <SubagentStop>"),
    ])


@needs_hooks
def nothing_cut(ctx):
    """Long descriptions, patterns and paths are logged in full"""
    long = "word " * 4000 + "END"
    path = "D:/elsewhere/" + "/".join(["folder"] * 200) + "/x.py"
    return logged(ctx, [
        ("20,000-character description", "PostToolUse", use("Bash", {"description": long}), long + " <Bash>"),
        ("long subagent purpose", "PostToolUse", use("Agent", {"description": long}), "Spun off new subagent for " + long + " <Agent>"),
        ("long path", "PostToolUse", use("Read", {"file_path": path}), path + " <Read>"),
    ])


# --- tool lines -------------------------------------------------------------------------

EVERY_FIELD = {"description": "the description", "command": "SECRET cmd", "content": "SECRET content", "old_string": "SECRET old", "new_string": "SECRET new",
               "prompt": "SECRET prompt", "path": "SECRET path", "glob": "SECRET glob", "args": "SECRET args", "file_path": "D:/else/file.py", "pattern": "**/*.py",
               "skill": "kit:build", "query": "select:Read", "url": "https://docs.example.com/a?key=SECRET"}
DETAIL = {"Bash": "the description", "PowerShell": "the description", "Edit": "D:/else/file.py", "Write": "D:/else/file.py", "Read": "D:/else/file.py",
          "MultiEdit": "D:/else/file.py", "NotebookEdit": "D:/else/file.py", "Grep": "**/*.py", "Glob": "**/*.py", "Skill": "kit:build",
          "ToolSearch": "select:Read", "WebSearch": "select:Read", "WebFetch": "docs.example.com",
          "Agent": "Spun off new subagent for the description", "Task": "Spun off new subagent for the description"}


@needs_hooks
def every_tool(ctx):
    """Every kind of tool logs its own safe detail: description, path, pattern, skill, query or host"""
    return logged(ctx, [(tool, "PostToolUse", use(tool, EVERY_FIELD), f"{detail} <{tool}>") for tool, detail in DETAIL.items()])


@needs_hooks
def other_tools_bare(ctx):
    """MCP and unlisted tools log only their name, never their inputs"""
    return logged(ctx, [(tool, "PostToolUse", use(tool, EVERY_FIELD), f"<{tool}>") for tool in
                        ("mcp__todo__add", "mcp__Bash__Read", "TodoWrite", "BashOutput", "AskUserQuestion", "ReadMcpResourceTool")])


@needs_hooks
def missing_detail(ctx):
    """A tool call without its usual detail still gets a line with the tool's name"""
    return logged(ctx, [
        ("Bash without description", "PostToolUse", use("Bash", {"command": "SECRET"}), "<Bash>"),
        ("Read without path", "PostToolUse", use("Read"), "<Read>"),
        ("no tool_input", "PostToolUse", {"tool_name": "Bash"}, "<Bash>"),
        ("tool_input is text", "PostToolUse", {"tool_name": "Grep", "tool_input": "SECRET"}, "<Grep>"),
        ("Agent without description", "PostToolUse", use("Agent", {"prompt": "SECRET"}), "Spun off new subagent <Agent>"),
    ])


@needs_hooks
def project_paths(ctx):
    """Files inside the project are logged by their path within it, files outside unchanged"""
    project = "C:\\fake\\proj"
    cases = [("backslashes", "C:\\fake\\proj\\hooks\\a b.ps1", "hooks\\a b.ps1"),
             ("other slashes and case", "c:/Fake/Proj/src/app.ts", "src/app.ts"),
             ("elsewhere", "D:\\elsewhere\\notes.md", "D:\\elsewhere\\notes.md"),
             ("sibling with the same beginning", "C:\\fake\\proj2\\x.md", "C:\\fake\\proj2\\x.md"),
             ("project name deeper in a path", "D:\\C:\\fake\\proj\\x.md", "D:\\C:\\fake\\proj\\x.md")]
    problem = logged(ctx, [(label, "PostToolUse", use("Edit", {"file_path": path}), want + " <Edit>") for label, path, want in cases], project)
    trailing = logged(ctx, [("project folder ending in a slash", "PostToolUse", use("Read", {"file_path": "C:/fake/proj/src/x.py"}), "src/x.py <Read>")], "C:/fake/proj/")
    folder = ctx.folder("real place")
    real = logged(ctx, [("a real folder", "PostToolUse", use("Write", {"file_path": str(folder / "sub" / "n.txt")}), str(Path("sub") / "n.txt") + " <Write>")], str(folder))
    return first([problem, trailing, real])


@needs_hooks
def web_hosts(ctx):
    """WebFetch logs only the host, so a password or token in the address stays out"""
    return logged(ctx, [(f"address {number}", "PostToolUse", use("WebFetch", {"url": url, "prompt": "SECRET"}), (host + " " if host else "") + "<WebFetch>")
                        for number, (url, host) in enumerate([
                            ("https://user:SECRET@example.com:8443/a/b?token=SECRET#SECRET", "example.com"), ("http://sub.example.org?SECRET", "sub.example.org"),
                            ("https://example.net/SECRET@evil", "example.net"), ("not a url SECRET", ""), ("SECRET.example.com/a", ""), ("/SECRET/path", "")], 1)])


@needs_hooks
def failed_tools(ctx):
    """A failed tool call is logged as failed, without the error text"""
    def failed(tool, given):
        return {"tool_name": tool, "tool_input": given, "error": "SECRET error", "is_interrupt": False}
    return logged(ctx, [
        ("Bash", "PostToolUseFailure", failed("Bash", {"description": "Run the suite", "command": "SECRET"}), "failed: Run the suite <Bash>"),
        ("Read", "PostToolUseFailure", failed("Read", {"file_path": "D:/gone.txt"}), "failed: D:/gone.txt <Read>"),
        ("MCP", "PostToolUseFailure", failed("mcp__x__y", {"description": "SECRET"}), "failed <mcp__x__y>"),
        ("Agent", "PostToolUseFailure", failed("Agent", {"description": "look"}), "failed: Spun off new subagent for look <Agent>"),
        ("WebFetch", "PostToolUseFailure", failed("WebFetch", {"url": "https://a.example/SECRET"}), "failed: a.example <WebFetch>"),
        ("a success that mentions an error", "PostToolUse", use("Bash", {"description": "fine"}, error="SECRET"), "fine <Bash>"),
    ])


# --- subagents --------------------------------------------------------------------------

@needs_hooks
def subagent_start(ctx):
    """Starting a subagent logs the first 8 characters of its id and its purpose"""
    def spawn(tool, reply, purpose="find the auth code"):
        return use(tool, {"description": purpose, "prompt": "SECRET", "subagent_type": "Explore"}, tool_response=reply)
    line = "Spun off new subagent (#a4864e00) for find the auth code"
    return logged(ctx, [
        ("reply as text", "PostToolUse", spawn("Agent", "done. agentId: a4864e002ce7efac2 (use it)"), line + " <Agent>"),
        ("reply as object", "PostToolUse", spawn("Agent", {"status": "completed", "agentId": "a4864e002ce7efac2", "content": []}), line + " <Agent>"),
        ("reply as nested blocks", "PostToolUse", spawn("Task", {"content": [{"type": "text", "text": "x\nagentId: a4864e002ce7efac2"}]}), line + " <Task>"),
        ("agent_id spelling", "PostToolUse", spawn("Task", {"agent_id": "a4864e002ce7efac2"}), line + " <Task>"),
        ("short id", "PostToolUse", spawn("Agent", "agentId: abc1234"), "Spun off new subagent (#abc1234) for find the auth code <Agent>"),
        ("no id", "PostToolUse", spawn("Agent", {"status": "completed"}), "Spun off new subagent for find the auth code <Agent>"),
    ])


@needs_hooks
def subagent_end(ctx):
    """A finished subagent logs the same 8-character id and its type"""
    return logged(ctx, [
        ("id and type", "SubagentStop", {"agent_id": "a4864e002ce7efac2", "agent_type": "claude-code-guide", "last_assistant_message": "SECRET", "stop_hook_active": False},
         "Subagent finished (#a4864e00) claude-code-guide <SubagentStop>"),
        ("older field names", "SubagentStop", {"agentId": "b1234567890", "subagent_type": "Explore"}, "Subagent finished (#b1234567) Explore <SubagentStop>"),
        ("type only", "SubagentStop", {"agent_type": "Explore"}, "Subagent finished Explore <SubagentStop>"),
        ("id only", "SubagentStop", {"agent_id": "abc"}, "Subagent finished (#abc) <SubagentStop>"),
        ("neither", "SubagentStop", {}, "Subagent finished <SubagentStop>"),
    ])


# --- responses and token cost -----------------------------------------------------------

@needs_hooks
def turn_cost(ctx):
    """The cost of a response adds up each request of this turn once, and nothing from earlier turns"""
    return turns(ctx, [
        ("one request on several lines", [*EARLIER, asked("now"), said("r1", 50, TEXT), said("r1", 50, call("t1")), said("r1", 50, call("t2")), answer("t1"), answer("t2"),
                                          said("r2", 30, TEXT)], 2, 80),
        ("many requests", [*EARLIER, asked([TEXT]), *[x for n in range(1, 13) for x in (said(f"r{n}", n, call(f"t{n}")), answer(f"t{n}"))], said("r99", 100, TEXT)], 12, 178),
        ("locally made messages", [asked("now"), said("r1", 50, TEXT), said("r2", 999, call("t9"), model="<synthetic>")], 0, 50),
        ("prompt with an attached tool_result later in the list", [said("r0", 1000), asked([TEXT, {"type": "tool_result"}]), said("r1", 4, TEXT)], 0, 4),
        ("Windows line ends and accents", [asked("caf\u00e9 \u65e5\u672c") , json.dumps(said("r1", 7, call("t1"))) + "\r", json.dumps(answer("t1")) + "\r", said("r2", 8, TEXT)], 1, 15),
    ])


@needs_hooks
def cost_left_out(ctx):
    """When the cost cannot be measured the line has no number, never :0"""
    no_number = {"type": "assistant", "requestId": "r1", "message": {"model": "m", "usage": {"input_tokens": 5}, "content": [call("t1")]}}
    problem = turns(ctx, [
        ("no usage", [*EARLIER, asked("now"), said("r1", None, call("t1"))], 1, None),
        ("usage without output_tokens", [asked("now"), no_number], 1, None),
        ("only a locally made message", [*EARLIER, asked("now"), said("r1", 0, TEXT, model="<synthetic>")], 0, None),
        ("no reply yet", [*EARLIER, asked("now")], 0, None),
        ("no request ids", [asked("now"), {"type": "assistant", "message": {"model": "m", "usage": {"output_tokens": 9}, "content": [call("t1")]}}, {"type": "system"}], 1, None),
        ("empty transcript", [], 0, None),
    ])
    missing = str(ctx.home / "nowhere" / "t.jsonl")
    return first([problem, logged(ctx, [
        ("transcript missing", "Stop", {"transcript_path": missing}, "response - 0 tool call(s) <Stop>"),
        ("no transcript named", "Stop", {"stop_hook_active": False}, "response - 0 tool call(s) <Stop>")])])


@needs_hooks
def final_usage_wins(ctx):
    """When a request's lines differ, the last measured number counts"""
    bare = {"type": "assistant", "requestId": "r1", "message": {"model": "m", "usage": {}, "content": [TEXT]}}
    return turns(ctx, [
        ("provisional number first", [asked("now"), said("r1", 3, TEXT), said("r1", 300, call("t1")), answer("t1"), said("r2", 5, TEXT)], 1, 305),
        ("last line has no number", [asked("now"), said("r1", 55, TEXT), bare], 0, 55),
    ])


@needs_hooks
def injected_lines(ctx):
    """Reminders and skill texts injected in the middle of a turn do not cut its cost short"""
    skill = asked("skill body", isMeta=True)
    return turns(ctx, [
        ("after a tool result", [*EARLIER, asked("now"), said("r1", 10, call("t1")), answer("t1"), {**skill, "sourceToolUseID": "t1"}, said("r2", 20, TEXT)], 1, 30),
        ("without a source id, twice, with other lines between", [*EARLIER, asked("now"), said("r1", 10, call("t1")), answer("t1"), skill, {"type": "system"}, asked([TEXT], isMeta=True),
                                                                   said("r2", 20, TEXT)], 1, 30),
        ("right after a tool call", [*EARLIER, asked("now"), said("r1", 10, TEXT, call("t1")), skill, answer("t1"), said("r2", 20, TEXT)], 1, 30),
        ("opening a turn after a finished reply", [*EARLIER, asked("peer message", isMeta=True), said("r1", 10, TEXT)], 0, 10),
        ("opening a turn after a prompt", [*EARLIER[:3], asked("typed"), asked("note", isMeta=True), said("r1", 10, TEXT)], 0, 10),
        ("opening the file", [skill, said("r1", 10, TEXT), {"type": "system"}], 0, 10),
    ])


@needs_hooks
def tool_count(ctx):
    """The number of tool calls counts each call once and survives broken or foreign transcript lines"""
    return turns(ctx, [
        ("repeated blocks", [asked("now"), said("r1", 1, call("a"), call("b")), said("r1", 1, call("b"), call("c")), answer("a"), said("r2", 1, TEXT)], 3, 2),
        ("broken lines", ["not json", *EARLIER, asked("now"), "{", said("r1", 7, call("a")), "", '{"type":"assistant","message":', answer("a"), said("r2", 1), "{"], 1, 8),
        ("foreign lines", [*EARLIER, asked("now"), {"type": "attachment"}, said("r1", 7, call("a")), {"type": "api-request-blob", "requestId": "z", "message": {"usage": {"output_tokens": 99}, "content": [call("z")]}},
                           {"type": "file-history-snapshot"}, answer("a"), {"type": "queue-operation"}, said("r2", 1), {"type": "summary"}], 1, 8),
        ("plain-text reply", [asked("now"), {"type": "assistant", "requestId": "r1", "message": {"model": "m", "usage": {"output_tokens": 3}, "content": "text"}}, {"type": "system"}], 0, 3),
    ])


@needs_hooks
def failed_response(ctx):
    """A response ended by an API error is logged as failed, with its real cost and without the error"""
    transcript = ctx.folder() / "t.jsonl"
    transcript.write_text("\n".join(json.dumps(x) for x in (*EARLIER, asked("now"), said("r1", 7, call("a")))) + "\n", encoding="utf-8")
    return logged(ctx, [
        ("with a transcript", "StopFailure", {"error": "SECRET rate_limit", "transcript_path": str(transcript)}, "response failed - 1 tool call(s) <StopFailure:7>"),
        ("without", "StopFailure", {"error": "SECRET"}, "response failed - 0 tool call(s) <StopFailure>"),
    ])


@needs_hooks
def forced_stop_silent(ctx):
    """A stop that another hook forced to continue is not logged a second time"""
    return logged(ctx, [("stop_hook_active", "Stop", {"stop_hook_active": True, "transcript_path": "x"}, None)])


# --- where the log goes -----------------------------------------------------------------

@needs_hooks
def seeds_ignored_log(ctx):
    """The first action creates .claude/.omnilog/.omnilog.md, and git never sees it"""
    folder = place(ctx, git=True)
    problem = where_it_lands(ctx, [("fresh repository", folder, {}, {folder / DEFAULT_LOG: PROBE_LINE, folder / "omnilog.md": []})])
    if problem:
        return problem
    ignore = folder / DEFAULT_LOG.parent / ".gitignore"
    if not ignore.is_file() or ignore.read_text("ascii", "replace").strip() != "*":
        return "no .gitignore holding * was put beside the log"
    seen = ctx.run(["git", "status", "--porcelain", "--untracked-files=all"], folder)
    if seen["exit"] != 0 or seen["out"].strip():
        return f"git status shows {seen['out'] or seen['err']}"


@needs_hooks
def ignore_file_manners(ctx):
    """An existing .gitignore is left alone, and a log placed elsewhere brings none"""
    ignore = DEFAULT_LOG.parent / ".gitignore"
    kept = place(ctx, files={ignore: "!keep.md\n"})
    removed = place(ctx, files={DEFAULT_LOG: "[26-01-01 00:00] old <Bash>\n"})
    custom = place(ctx)
    shared = place(ctx, settings=f"---\nscope: global\npath: {custom / 'shared' / 'all.md'}\n---\n")
    problem = where_it_lands(ctx, [
        ("own .gitignore", kept, {}, {kept / DEFAULT_LOG: PROBE_LINE}),
        ("deleted .gitignore", removed, {}, {removed / DEFAULT_LOG: ["old <Bash>", *PROBE_LINE], removed / ignore: []}),
        ("OMNILOG_FILE", custom, {"OMNILOG_FILE": str(custom / "my.md")}, {custom / "my.md": PROBE_LINE, custom / ".gitignore": []}),
        ("global path", shared, {}, {custom / "shared" / "all.md": PROBE_LINE, custom / "shared" / ".gitignore": []}),
    ])
    if not problem and (kept / ignore).read_text("ascii", "replace").strip() != "!keep.md":
        return "an existing .gitignore in the log folder was overwritten"
    return problem


@needs_hooks
def older_log_kept(ctx):
    """A project with an old root omnilog.md keeps using it until the new log exists"""
    old = {"omnilog.md": "[26-01-01 00:00] old <Bash>\n"}
    legacy, both, folder = place(ctx, files=old), place(ctx, files={**old, DEFAULT_LOG: "[26-01-01 00:00] new <Bash>\n"}), place(ctx)
    (folder / "omnilog.md").mkdir()
    return where_it_lands(ctx, [
        ("old log only", legacy, {}, {legacy / "omnilog.md": ["old <Bash>", *PROBE_LINE], legacy / ".claude": []}),
        ("both", both, {}, {both / "omnilog.md": ["old <Bash>"], both / DEFAULT_LOG: ["new <Bash>", *PROBE_LINE]}),
        ("a folder named omnilog.md", folder, {}, {folder / DEFAULT_LOG: PROBE_LINE}),
    ])


@needs_hooks
def switched_off(ctx):
    """scope: off and every spelling of enabled: false stop the log and create nothing"""
    cases = []
    for text in ("scope: off", "scope: \"off\"", "scope: OFF", "enabled: false", "enabled: off", "enabled: No", "enabled: 0", "enabled: \"false\"", "enabled: false\nscope: per-project"):
        folder = place(ctx, settings=f"---\n{text}\n---\n")
        cases.append((text, folder, {}, {folder / DEFAULT_LOG.parent: [], folder / "omnilog.md": []}))
    aside = ctx.folder() / "g.md"
    folder = place(ctx, settings=f"---\nscope: global\npath: {aside}\nenabled: false\n---\n")
    cases.append(("enabled: false with scope: global", folder, {}, {aside: [], folder / DEFAULT_LOG: []}))
    return where_it_lands(ctx, cases)


@needs_hooks
def stays_on(ctx):
    """Without a setting, or with one it does not know, the project keeps its log"""
    cases = []
    for text in ("scope: per-project", "scope: nonsense", "enabled: true", "enabled: yes", "enabled: perhaps", "# nothing here"):
        folder = place(ctx, settings=f"---\n{text}\n---\n")
        cases.append((text, folder, {}, {folder / DEFAULT_LOG: PROBE_LINE}))
    folder = place(ctx, settings="")
    cases.append(("empty settings file", folder, {}, {folder / DEFAULT_LOG: PROBE_LINE}))
    folder = place(ctx)
    (folder / SETTINGS).mkdir(parents=True)
    cases.append(("settings file that cannot be read", folder, {}, {folder / DEFAULT_LOG: PROBE_LINE}))
    return where_it_lands(ctx, cases)


@needs_hooks
def global_log(ctx):
    """scope: global writes one shared log at path:, or in the user's .claude folder"""
    cases = []
    for label, form in (("path", "path: {}"), ("quoted path", 'path: "{}"')):
        target = ctx.folder("shared") / "not yet made" / "all of it.md"
        folder = place(ctx, settings="---\nscope: global\n" + form.format(target) + "\n---\n")
        cases.append((label, folder, {}, {target: PROBE_LINE, folder / DEFAULT_LOG.parent: []}))
    slashes = ctx.folder("shared") / "fwd.md"
    folder = place(ctx, settings=f"---\npath: {slashes.as_posix()}\nscope: global\n---\n")
    cases.append(("forward slashes", folder, {}, {slashes: PROBE_LINE}))
    home, folder = ctx.folder("home"), place(ctx, settings="---\nscope: global\n---\n")
    cases.append(("no path", folder, {"USERPROFILE": str(home), "HOME": str(home)}, {home / ".claude" / "omnilog.md": PROBE_LINE, folder / DEFAULT_LOG.parent: []}))
    config, folder = ctx.folder("config"), place(ctx, settings="---\nscope: global\n---\n")
    cases.append(("no path, CLAUDE_CONFIG_DIR set", folder, {"CLAUDE_CONFIG_DIR": str(config)}, {config / "omnilog.md": PROBE_LINE}))
    folder = place(ctx, settings=f"---\nscope: per-project\npath: {config / 'unused.md'}\n---\n")
    cases.append(("path without scope: global", folder, {}, {folder / DEFAULT_LOG: PROBE_LINE, config / "unused.md": []}))
    return where_it_lands(ctx, cases)


@needs_hooks
def settings_file_reading(ctx):
    """Settings count only between the --- lines, whatever the editor that saved the file"""
    on = lambda folder: {folder / DEFAULT_LOG: PROBE_LINE}
    off = lambda folder: {folder / DEFAULT_LOG.parent: []}
    cases = []
    for label, text, want in (
            ("'scope: off' in the text below", "---\nscope: per-project\n---\n\nTo stop logging write:\n\n    scope: off\nenabled: false\n", on),
            ("empty settings, 'scope: off' in the text below", "---\n---\nscope: off\n", on),
            ("byte order mark and Windows line ends", b"\xef\xbb\xbf---\r\nscope: off\r\n---\r\n", off),
            ("byte order mark and text below", b"\xef\xbb\xbf---\r\nscope: per-project\r\n---\r\nscope: off\r\n", on),
            ("no --- lines", "scope: off\n", off),
            ("no closing ---", "---\nscope: off\n", off),
            ("same key twice, last wins", "---\nscope: off\nscope: per-project\n---\n", on),
            ("indented key", "---\n  enabled: false\n---\n", off),
            ("key in the middle of a line", "---\nnote: scope: off\n# enabled: false\n---\n", on)):
        folder = place(ctx, settings=text)
        cases.append((label, folder, {}, want(folder)))
    return where_it_lands(ctx, cases)


@needs_hooks
def environment_switches(ctx):
    """OMNILOG_ENABLED=off beats everything, then OMNILOG_FILE, then the project's settings"""
    cases = []
    for value in ("off", "FALSE", " 0 ", "no"):
        folder = place(ctx)
        cases.append((f"OMNILOG_ENABLED={value}", folder, {"OMNILOG_ENABLED": value, "OMNILOG_FILE": str(folder / "o.md")}, {folder / "o.md": [], folder / ".claude": []}))
    folder = place(ctx, settings="---\nenabled: true\n---\n")
    cases.append(("OMNILOG_ENABLED=off without a file", folder, {"OMNILOG_ENABLED": "off"}, {folder / DEFAULT_LOG: []}))
    folder = place(ctx, settings="---\nenabled: false\nscope: off\n---\n")
    cases.append(("OMNILOG_FILE over the settings", folder, {"OMNILOG_FILE": str(folder / "made" / "for it" / "o.md")}, {folder / "made" / "for it" / "o.md": PROBE_LINE}))
    folder = place(ctx)
    cases.append(("blank OMNILOG_FILE", folder, {"OMNILOG_FILE": "   "}, {folder / DEFAULT_LOG: PROBE_LINE}))
    folder = place(ctx)
    cases.append(("spaces around OMNILOG_FILE", folder, {"OMNILOG_FILE": f"  {folder / 'o.md'}  "}, {folder / "o.md": PROBE_LINE, folder / DEFAULT_LOG: []}))
    folder = place(ctx, settings="---\nenabled: false\n---\n")
    cases.append(("OMNILOG_ENABLED=on does not undo the project's choice", folder, {"OMNILOG_ENABLED": "on"}, {folder / DEFAULT_LOG: []}))
    folder = place(ctx)
    cases.append(("OMNILOG_ENABLED with an unknown value", folder, {"OMNILOG_ENABLED": "perhaps"}, {folder / DEFAULT_LOG: PROBE_LINE}))
    return where_it_lands(ctx, cases)


@needs_hooks
def project_folder(ctx):
    """The log follows the project folder, falls back to the working folder, and a wrong folder is not created"""
    before = sorted(str(p) for p in ctx.root.rglob("*"))
    gone = ctx.folder() / "deleted" / "project"
    problem = where_it_lands(ctx, [("project folder that does not exist", ctx.folder(), {"CLAUDE_PROJECT_DIR": str(gone)}, {gone.parent: []})])
    slash = ctx.folder()
    problem = problem or where_it_lands(ctx, [("trailing slash", slash, {"CLAUDE_PROJECT_DIR": str(slash) + os.sep}, {slash / DEFAULT_LOG: PROBE_LINE})])
    here, there = ctx.folder(), ctx.folder()
    problem = problem or fire(ctx, "PostToolUse", PROBE, here, {"CLAUDE_PROJECT_DIR": str(there)}) or compare("working elsewhere", there / DEFAULT_LOG, PROBE_LINE)
    if not problem and any(here.iterdir()):
        problem = "a file appeared in the working folder although the project is elsewhere"
    alone = ctx.folder()
    problem = problem or fire(ctx, "PostToolUse", PROBE, alone, {}) or compare("no project folder given", alone / DEFAULT_LOG, PROBE_LINE)
    if not problem and sorted(str(p) for p in ctx.root.rglob("*")) != before:
        problem = "the hooks wrote into the plugin's own folder"
    return problem


@needs_hooks
def awkward_folders(ctx):
    """Spaces, brackets and accents in the project's or plugin's folder change nothing"""
    plugin = ctx.folder("plugin cache (x86)") / "omnilog"
    shutil.copytree(ctx.root, plugin)
    jobs = []
    for name in ("my project", "caf\u00e9 \u65e5\u672c", "a [draft] & more"):
        folder = ctx.folder(name)
        transcript = folder / "talk it.jsonl"
        transcript.write_text(json.dumps(asked("x")) + "\n" + json.dumps(said("r1", 6, call("a"))) + "\n", encoding="utf-8")

        def job(folder=folder, transcript=transcript, name=name):
            for event, payload in (("PostToolUse", use("Edit", {"file_path": str(folder / "x y.py")})), ("Stop", {"transcript_path": str(transcript)}),
                                   ("SubagentStop", {"agent_id": "abc"})):
                problem = fire(ctx, event, payload, folder, {"CLAUDE_PROJECT_DIR": str(folder)}, plugin)
                if problem:
                    return problem
            return compare(f"folder '{name}'", folder / DEFAULT_LOG, ["x y.py <Edit>", "response - 1 tool call(s) <Stop:6>", "Subagent finished (#abc) <SubagentStop>"])
        jobs.append(job)
    return first(together(jobs))


# --- trouble ----------------------------------------------------------------------------

@needs_hooks
def broken_input(ctx):
    """Broken or empty input never disturbs a session, and never leaves a broken line"""
    folder = ctx.folder()
    jobs = [functools.partial(fire, ctx, event, text, folder, {"OMNILOG_FILE": str(folder / f"{event}-{number}.md"), "CLAUDE_PROJECT_DIR": str(folder)})
            for event in ("PostToolUse", "Stop", "SubagentStop") for number, text in enumerate(("", "not json", '{"tool_name":"Bash","tool_input":{"desc', "[]"))]
    problems = together(jobs)
    problems += [lines(log)[0] for log in folder.glob("*.md")]
    return first(problems)


@needs_hooks
def unwritable_log(ctx):
    """When the log cannot be written the hook stays quiet and harms nothing"""
    folder = ctx.folder()
    taken, locked = folder / "omnilog.md", folder / "locked.md"
    taken.mkdir()
    locked.write_text("[26-01-01 00:00] kept <Bash>\n", "ascii")
    locked.chmod(stat.S_IREAD)
    blocked = place(ctx, files={".claude": "a file, not a folder"})
    try:
        problems = [fire(ctx, "PostToolUse", PROBE, folder, {"OMNILOG_FILE": str(taken)}), fire(ctx, "PostToolUse", PROBE, folder, {"OMNILOG_FILE": str(locked)}),
                    fire(ctx, "PostToolUse", PROBE, blocked, {"CLAUDE_PROJECT_DIR": str(blocked)})]
        got = lines(locked)[1]
        if not taken.is_dir() or any(taken.iterdir()):
            problems.append("a folder in the log's place was changed")
        if got[:1] != ["kept <Bash>"] or (not os.access(locked, os.W_OK) and len(got) != 1):     # the administrator on Linux may write anyway
            problems.append(f"a read-only log changed to {short(got)}")
        if (blocked / ".claude").read_text() != "a file, not a folder":
            problems.append("a file named .claude was changed")
    finally:
        locked.chmod(stat.S_IREAD | stat.S_IWRITE)
    return first(problems)


@needs_hooks
def side_by_side(ctx):
    """Hooks that run at the same time do not mix or damage each other's lines"""
    folder, total = ctx.folder(), 12
    problem = first(together([functools.partial(fire, ctx, "PostToolUse", use("Bash", {"description": f"job {n} " + "x" * 300}), folder, {"CLAUDE_PROJECT_DIR": str(folder)})
                              for n in range(total)]))
    broken, got = lines(folder / DEFAULT_LOG)
    wanted = {f"job {n} " + "x" * 300 + " <Bash>" for n in range(total)}
    if problem or broken:
        return problem or broken
    # Add-Content of Windows PowerShell gives up while another process holds the file, so the
    # released version may drop lines here. That is reported apart; without PowerShell none may go.
    dropped = total - len(got)
    if not got or len(set(got)) != len(got) or not set(got) <= wanted:
        return f"{total} hooks at once left {short(got[:3])}"
    if dropped and not (WINDOWS or commands(ctx.root, "PostToolUse", "Bash")[0].startswith("powershell")):
        return f"{dropped} of {total} lines were lost when hooks ran at once"


# --- the whole thing --------------------------------------------------------------------

@needs_hooks
def real_session(ctx):
    """A real session logs every tool call, failure, subagent and response, and leaves git clean"""
    folder = ctx.folder("real session", git=True)
    note = folder / "sub" / "note.txt"
    seen = ctx.session([
        ("Write", {"file_path": str(note), "content": "SECRET one\n"}), ("Read", {"file_path": str(note)}),
        ("Bash", {"command": "echo SECRET", "description": "Say hello \u2014 twice"}), ("Bash", {"command": "exit 3 # SECRET", "description": "Fail on purpose"}),
        ("Agent", {"description": "Lab helper", "prompt": "SECRET", "subagent_type": "general-purpose"})], folder)
    if not seen["result"]:
        return f"the session did not finish: {seen['stderr'][-300:]}"
    problem, got = lines(folder / DEFAULT_LOG)
    if problem:
        return problem
    text = "\n".join(got)
    inside = str(Path("sub") / "note.txt")
    for want in (re.escape(f"{inside} <Write>"), re.escape(f"{inside} <Read>"), "Say hello - twice <Bash>", "failed: Fail on purpose <Bash>",
                 r"Spun off new subagent \(#[0-9a-f]{6,8}\) for Lab helper <Agent>"):
        if len(re.findall(f"^{want}$", text, re.M)) != 1:
            return f"expected one line like {want}; the log holds {short(got)}"
    # A background helper can report back later, which gives the session one more response.
    for want in (r"Subagent finished \(#\w{1,8}\) general-purpose <SubagentStop>", r"response - \d+ tool call\(s\) <Stop(:[1-9]\d*)?>"):
        if not re.search(f"^{want}$", text, re.M):
            return f"expected a line like {want}; the log holds {short(got)}"
    if "SECRET" in text:
        return f"raw content reached the log: {short(got)}"
    status = ctx.run(["git", "status", "--porcelain", "--untracked-files=all"], folder)["out"]
    if ".claude" in status or "omnilog" in status:
        return f"git sees the log: {status}"


@needs_hooks
def shipped_files(ctx):
    """The hook commands and scripts are safe for Windows: quoted paths, no user profile, plain ASCII"""
    root = ctx.root
    for event in ("PostToolUse", "PostToolUseFailure", "Stop", "StopFailure", "SubagentStop"):
        for command in commands(root, event, "AnyTool") or [""]:
            if not command:
                return f"{event} is not registered for every tool"
            if re.search(r'(?<!")\$\{CLAUDE_PLUGIN_ROOT\}', command):
                return f"the {event} command does not quote the plugin's folder, which can contain spaces"
            for start in re.findall(r"(?m)^\s*powershell\b.*$", command):
                if "-noprofile" not in start.lower() or not re.search(r"-executionpolicy\s+bypass", start, re.I):
                    return f"the {event} command must pass -NoProfile and -ExecutionPolicy Bypass: {start}"
    for script in (root / "hooks").rglob("*.ps1"):
        if any(b > 127 for b in script.read_bytes()):
            return f"{script.name} is not plain ASCII, so Windows PowerShell 5.1 misreads it"
    ignore = root / ".gitignore"
    if ignore.is_file():
        repo = place(ctx, git=True, settings="---\nscope: off\n---\n", files={".gitignore": ignore.read_bytes()})
        if ctx.run(["git", "check-ignore", "-q", SETTINGS.as_posix()], repo)["exit"] != 0:
            return "the plugin's .gitignore does not cover .claude/omnilog.local.md"


@needs_hooks
def scope_command(ctx):
    """/omnilog-scope describes the settings the hooks really read"""
    text = (ctx.root / "commands" / "omnilog-scope.md").read_text("utf-8")
    head = re.match(r"---\r?\n(.*?)\r?\n---\r?\n", text, re.S)
    if not head or not re.search(r"^name:\s*\S", head[1], re.M) or not re.search(r"^description:\s*\S", head[1], re.M):
        return "the command file has no name and description at its top"
    for word in (".claude/.omnilog/.omnilog.md", ".claude/omnilog.local.md", "per-project", "global", "off", "scope:", "path:"):
        if word not in text:
            return f"the command no longer mentions {word}"
    stale = re.search(r"marker|opt[- ]in|already exists|touch omnilog", text, re.I)
    if stale:
        return f"the command describes the old marker file ('{stale[0]}'), but logging starts by itself"


CHECKS = [line_shape, ascii_only, one_line_each, nothing_cut, every_tool, other_tools_bare, missing_detail, project_paths, web_hosts, failed_tools,
          subagent_start, subagent_end, turn_cost, cost_left_out, final_usage_wins, injected_lines, tool_count, failed_response, forced_stop_silent,
          seeds_ignored_log, ignore_file_manners, older_log_kept, switched_off, stays_on, global_log, settings_file_reading, environment_switches,
          project_folder, awkward_folders, broken_input, unwritable_log, side_by_side, real_session, shipped_files, scope_command]

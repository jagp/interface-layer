"""Behaviour checks for truename: one agent, namesmith, and the documents around it.

There is no script to run, so the checks look at what Claude Code really hands to the
model when the agent starts, and at whether the agent's text, the README, the manifest
and the catalog tell the same story.
"""
import json
import re

import fake_model

# Tools that exist in Claude Code and may be named in an agent's text.
TOOLS = {"Read", "Grep", "Glob", "Bash", "WebSearch", "WebFetch", "Write", "Edit", "Agent", "Skill", "AskUserQuestion", "SendMessage"}
FOR_THE_CALLER = {"AskUserQuestion", "SendMessage"}          # the agent asks its caller to use these; it has neither itself
COLORS = {"red", "blue", "green", "yellow", "purple", "orange", "pink", "cyan", "magenta"}


# ---------- helpers ----------

def read(ctx, name):
    return (ctx.root / name).read_text("utf-8")


def flat(text):
    """Text on one line without emphasis marks, so that line breaks do not matter."""
    return re.sub(r"\s+", " ", text.replace("*", "").replace("`", ""))


def compare(*rows):
    """First few differences among (what, got, wanted) rows, or None."""
    wrong = [f"{what}: got {str(got)[:400]!r}, expected {str(want)[:400]!r}" for what, got, want in rows if got != want]
    return "; ".join(wrong[:3]) or None


def agent(ctx):
    """(frontmatter as {key: raw value}, body) of the namesmith file."""
    match = re.match(r"---\n(.*?)\n---\n(.*)", read(ctx, "agents/namesmith.md"), re.S)
    if not match:
        raise AssertionError("agents/namesmith.md has no frontmatter block at its top")
    head = {}
    for line in match[1].splitlines():
        key, colon, value = line.partition(":")
        if not colon or not re.fullmatch(r"[A-Za-z][\w-]*", key) or key in head:
            raise AssertionError(f"frontmatter line is not 'key: value' or repeats a key: {line[:80]!r}")
        head[key] = value.strip()
    return head, match[2]


def section(body, title):
    """The text under one heading, up to the next heading of the same or a higher level."""
    match = re.search(rf"^(#+) {title}[^\n]*\n(.*?)(?=^#{{1,3}} |\Z)", body, re.M | re.S)
    if not match:
        raise AssertionError(f"the agent has no section {title!r}")
    return match[2]


# ---------- in Claude Code ----------

def agent_is_offered(ctx):
    """The namesmith agent is offered to Claude"""
    seen = ctx.session([], ctx.folder())
    if "truename:namesmith" not in (seen["init"] or {}).get("agents", []):
        return f"agents offered: {(seen['init'] or {}).get('agents')}"


def agent_starts_as_written(ctx):
    """When Claude starts namesmith, it gets its instructions, its six tools and the caller's model, and can run a command"""
    class Recorder(fake_model.Script):
        helper, callers = None, ()

        def answer(self, body):
            text = json.dumps(body.get("messages"))
            if fake_model.MAIN_MARK in text and body.get("tools"):
                self.callers = [*self.callers, body]
            elif fake_model.SUBAGENT_MARK in text and body.get("tools"):
                self.helper = body
            return super().answer(body)
    steps = [("Agent", {"description": "Name it", "prompt": fake_model.SUBAGENT_MARK + " name a tool", "subagent_type": "truename:namesmith"})]
    recorder = Recorder(steps, [("Bash", {"command": "echo ranked-terms", "description": "Rank the terms"})])
    server, url = fake_model.serve(recorder)
    try:
        done = ctx.run(["claude", "-p", f"{fake_model.MAIN_MARK} run the script", "--output-format", "stream-json", "--verbose", "--dangerously-skip-permissions"],
                       ctx.folder(), 120, env={"ANTHROPIC_BASE_URL": url})
    finally:
        server.shutdown()
    if not recorder.helper or not recorder.callers:
        return f"the agent never started: {done['out'][-500:]} {done['err'][-300:]}"
    head, body = agent(ctx)
    available = {t["name"] for t in recorder.callers[0]["tools"]}          # some builds of Claude Code have no Grep or Glob of their own
    system = json.dumps(recorder.helper.get("system"), ensure_ascii=False)
    offer = json.dumps(recorder.callers[0], ensure_ascii=False)
    # Compare a few whole lines, because Claude Code adds its own text around the agent's.
    lines = [line for line in body.splitlines() if len(line) > 60 and '"' not in line and "\\" not in line]
    lost = [line[:80] for line in lines if line.rstrip() not in system]
    ran = any("ranked-terms" in json.dumps(m) and "tool_result" in json.dumps(m) for m in recorder.helper["messages"])
    return compare(("instructions lost", lost[:3], []), ("tools", sorted(t["name"] for t in recorder.helper["tools"] if t["name"] in TOOLS), sorted(t for t in json.loads(head["tools"]) if t in available)),
                   ("same model as the caller", recorder.helper.get("model"), recorder.callers[0].get("model")), ("command ran", ran, True),
                   ("Claude is told when to use it", "when something artificial needs a name" in offer, True))


def plugin_passes_validation(ctx):
    """Claude Code's own validator accepts the plugin and its catalog"""
    done = ctx.run(["claude", "plugin", "validate", ctx.root], ctx.folder(), 90)
    return compare(("exit code", (done["exit"], "" if not done["exit"] else (done["out"] + done["err"])[-600:]), (0, "")))


def own_catalog_installs(ctx):
    """The plugin can be installed from the catalog it ships"""
    home = ctx.folder("user")                                            # a second clean home, so the lab's own install does not get in the way
    env = {"HOME": str(home), "USERPROFILE": str(home)}
    added = ctx.run(["claude", "plugin", "marketplace", "add", ctx.root], home, 90, env=env)
    done = ctx.run(["claude", "plugin", "install", "truename@truename"], home, 90, env=env)
    return compare(("catalog added", (added["exit"], "" if not added["exit"] else (added["out"] + added["err"])[-300:]), (0, "")),
                   ("installed", (done["exit"], "" if not done["exit"] else (done["out"] + done["err"])[-300:]), (0, "")))


# ---------- the agent file ----------

def agent_head_is_valid(ctx):
    """The agent's heading block is valid: name, a one-line description that says when to use it, model, color and tools"""
    head, _ = agent(ctx)
    try:
        tools = json.loads(head.get("tools", ""))
    except ValueError:
        return f"tools is not a list: {head.get('tools')}"
    text = head.get("description", "")
    return compare(("keys", sorted(head), ["color", "description", "model", "name", "tools"]), ("name", head["name"], "namesmith"), ("model", head["model"], "inherit"), ("known color", head["color"] in COLORS, True),
                   ("unknown tools", [t for t in tools if t not in TOOLS], []), ("tools twice", len(tools), len(set(tools))), ("says when to use it", text.startswith("Use this agent when"), True),
                   ("cut off by a comment sign", " #" in text, False), ("size", 100 < len(text) <= 1536, True))


def description_covers_its_job(ctx):
    """The description lists what can be named, when not to use the agent, and what the caller must do after a round"""
    text = agent(ctx)[0]["description"].lower()
    things = ("company", "product", "repo", "plugin", "cli", "variable", "module", "skill name", "trigger phrase")
    return compare(("things to name", [t for t in things if t not in text], []), ("left to rebrand-propagate", bool(re.search(r"not for renaming.*rebrand-propagate", text)), True),
                   ("one round at a time", "one round at a time" in text, True), ("caller asks the user", "askuserquestion" in text, True), ("caller resumes the same agent", bool(re.search(r"resume the same agent with sendmessage", text)), True),
                   ("choices for the user", all(w in text for w in ("pick favorites", "steer", "stop")), True))


def tools_match_the_work(ctx):
    """The agent has every tool its steps need, names no tool that does not exist, and leaves asking the user to its caller"""
    head, body = agent(ctx)
    tools = set(json.loads(head["tools"]))
    named = {t for t in TOOLS if re.search(rf"\b{t}\b", body) and (t not in ("Read", "Write", "Edit", "Agent", "Skill"))}
    needs = {"Bash": "through Bash" in body or "gh search" in body, "WebSearch": "web search" in body, "WebFetch": "Fetch each page" in body, "Grep": "search the codebase" in body, "Read": "files they point to" in body}
    return compare(("named but not given", sorted(named - tools - FOR_THE_CALLER), []), ("needed but not given", sorted(t for t, used in needs.items() if used and t not in tools), []),
                   ("steps that use each tool", sorted(needs) if all(needs.values()) else sorted(t for t, u in needs.items() if u), sorted(needs)),
                   ("asks the user itself", bool(tools & FOR_THE_CALLER), False), ("says it cannot ask", "cannot ask the user yourself" in body, True), ("can change files", sorted(tools & {"Write", "Edit"}), []))


def steps_are_in_order(ctx):
    """The round has seven numbered steps, every reference to a step or section points at the right one, and no list is broken"""
    _, body = agent(ctx)
    steps = re.findall(r"^### (\d)\. (.+)$", body, re.M)
    named = dict(steps)
    problem = compare(("steps", [int(n) for n, _ in steps], [1, 2, 3, 4, 5, 6, 7]), ("references", sorted({n for n in re.findall(r"[Ss]tep (\d)", body)} - set(named)), []),
                      ("step 5", "Availability" in named.get("5", ""), True), ("step 4", "filters" in named.get("4", ""), True), ("step 3", named.get("3"), "Generate"), ("step 1", named.get("1"), "Gather sources"),
                      ("the description's section", bool(re.search(r"^## When to invoke$", body, re.M)), True))
    if problem:
        return problem
    # Each reference must sit with the topic that step handles.
    topics = {"5": ("conflict", "availability", "scope"), "4": ("format",), "3": ("later rounds",), "1": ("next round",), "6": ("score",), "2": ("rank",), "7": ("report",)}
    for line in body.splitlines():
        for number in re.findall(r"[Ss]tep (\d)", line):
            if not any(word in line.lower() for word in topics[number]):
                return f"step {number} is named where another step is meant: {line[:160]}"
    report = [int(n) for n in re.findall(r"^(\d)\. ", section(body, "Round report format"), re.M)]
    return compare(("report parts", report, [1, 2, 3, 4, 5]), ("code blocks", body.count("```") % 2, 0))


def round_report_can_be_resumed(ctx):
    """The round report carries all that the next round needs: round number, sources used, taken and liked lists"""
    _, body = agent(ctx)
    report, last = flat(section(body, "Round report format")), flat(section(body, r"7\. Report and stop"))
    return compare(("state", [w for w in ("round number", "sources already used", "taken list", "liked list") if w not in report.lower()], []),
                   ("each name's parts", [w for w in ("Path", "Story", "Scores", "Availability") if w not in report], []), ("top five", "Top 5" in report, True), ("seven sources", "7 sources" in report, True),
                   ("stops after the report", "Return the round report and stop" in last, True), ("starts the next round at step 1", "next round at step 1" in last, True), ("no round limit", "no round limit" in last, True))


def names_are_checked_honestly(ctx):
    """The agent only calls a name free after checking it, says that this is no legal clearance, and searches in a way gh accepts"""
    _, body = agent(ctx)
    text = flat(body)
    command = re.search(r"`(gh search repos [^`]+)`", body)
    verdicts = re.findall(r"^- \*\*(taken|flagged|free)\*\*:", body, re.M)
    first = compare(("verdicts", sorted(verdicts), ["flagged", "free", "taken"]), ("not legal clearance", "not legal clearance" in text, True), ("never unchecked", "Never present a name as available without having checked it" in text, True),
                    ("no invented sources", "Never invent a story or a source" in text, True), ("scores are not added up", "Do not add up the scores" in text, True),
                    ("search command", command and command[1], 'gh search repos "<name>" --sort stars --limit 5'))
    if first or not command:
        return first
    helped = ctx.run(["gh", "search", "repos", "--help"], ctx.folder(), 30)
    if helped["exit"] == 0:                                               # gh is not on every machine
        return compare(("options gh does not know", [o for o in re.findall(r"--[a-z]+", command[1]) if o not in helped["out"]], []))


# ---------- agent, README, manifest and catalog tell the same story ----------

NUMBERS = {  # what: (pattern in the agent, pattern in the README, value)
    "sources per round": (r"Find (\d+) new sources", r"reads (\d+) new contemporary", "7"),
    "terms kept": (r"Keep the top (\d+)", r"ranks the (\d+) words and phrases", "50"),
    "candidates": (r"Generate about (\d+) candidates", r"about (\d+) candidates", "20"),
    "survivors": (r"Keep about (\d+) survivors", r"cut the list to about (\d+)", "8"),
    "searches per name": (r"at most (two) searches per name", r"at most (two) quick searches", "two"),
    "stars that count": (r"(\d+) or more GitHub stars", r"projects with (\d+) or more stars", "200"),
    "conflicts to stop at": (r"Stop as soon as (two) notable conflicts", r"stops at (two) notable hits", "two"),
    "deep cuts": (r"at most 1 candidate in (\d+)", r"1 candidate in (\d+) is a deep cut", "50"),
    "names in the report": (r"Pick the top (\d+)", r"returns its top (\d+)", "5"),
    "scores": (r"remaining name (1–5)", r"rated (1–5)", "1–5")}


def readme_matches_the_agent(ctx):
    """Every number the README gives for a round is the number in the agent's instructions"""
    body, readme = flat(agent(ctx)[1]), flat(read(ctx, "README.md"))
    rows = []
    for what, (inside, outside, value) in NUMBERS.items():
        for place, text, pattern in (("agent", body, inside), ("README", readme, outside)):
            match = re.search(pattern, text)
            rows.append((f"{what} ({place})", match and match[1], value))
    return compare(*rows)


def readme_names_the_same_method(ctx):
    """The moves, everyday areas, scores and hand-over in the README are the ones the agent uses"""
    _, body = agent(ctx)
    readme = flat(read(ctx, "README.md")).lower()
    moves = [m.lower() for m in re.findall(r"^\| (\w+) \| ", section(body, r"3\. Generate"), re.M) if m != "Move"]
    axes = re.findall(r"^- \*\*(\w+)\*\*:", section(body, r"6\. Score"), re.M)
    areas = re.search(r"\(everyday areas\):\s*([^\n]+)", flat(body.replace("\n", "\n ")).replace(" Combined", "\nCombined"))
    listed = [a.strip(" .") for a in re.split(r",|&|\(", areas[1])] if areas else []
    return compare(("moves", moves, ["swap", "verbify", "twist", "compress", "pair", "sound"]), ("moves missing in the README", [m for m in moves if m not in readme], []),
                   ("scores", axes, ["Fit", "Surprise", "Resonance", "Distinctiveness", "Availability"]), ("scores missing in the README", [a for a in axes if a.lower() not in readme], []),
                   ("areas missing in the agent", [a for a in ("kitchen", "workshop", "sport", "travel", "weather", "body", "idiom") if not any(a in x for x in listed)], []),
                   ("areas missing in the README", [a for a in ("kitchen", "workshop", "sport", "travel", "weather", "body", "idiom") if a not in readme], []),
                   ("path format", "source or move → nearby idea → name" in readme and "source or move → nearby idea → name" in flat(body), True),
                   ("caller asks", "askuserquestion" in readme, True), ("taken list", "taken list" in readme and "Taken list" in body, True), ("never added up", "never added into a total" in readme, True))


def manifest_and_catalog_agree(ctx):
    """The manifest, the catalog entry and the README give the same name, version, description and author"""
    manifest, catalog = json.loads(read(ctx, ".claude-plugin/plugin.json")), json.loads(read(ctx, ".claude-plugin/marketplace.json"))
    readme = read(ctx, "README.md")
    status = re.search(r"Status: (\d+\.\d+\.\d+)", readme)
    if len(catalog["plugins"]) != 1:
        return f"the catalog lists {len(catalog['plugins'])} plugins"
    entry = catalog["plugins"][0]
    return compare(("name", (manifest["name"], entry["name"], catalog["name"]), ("truename",) * 3), ("version", (entry.get("version"), status and status[1]), (manifest["version"],) * 2), ("version format", bool(re.fullmatch(r"\d+\.\d+\.\d+", manifest["version"])), True),
                   ("description", entry["description"], manifest["description"]), ("source folder", (ctx.root / entry["source"] / "agents/namesmith.md").exists(), True), ("author", manifest["author"]["name"], catalog["owner"]["name"]),
                   ("license", manifest.get("license") == "MIT" and "## License\n\nMIT" in readme, True), ("keywords", bool(manifest.get("keywords")) and len(manifest["keywords"]) == len(set(manifest["keywords"])), True))


def readme_layout_is_real(ctx):
    """The README describes the files that exist, says how to load the plugin, and only names this agent"""
    readme = read(ctx, "README.md")
    layout = re.search(r"## Layout\n+```\n(.*?)```", readme, re.S)
    files = [line.split()[0] for line in layout[1].splitlines() if line.strip()] if layout else []
    agents = sorted(p.name for p in (ctx.root / "agents").glob("*.md"))
    return compare(("files in the layout", files, [".claude-plugin/plugin.json", "agents/namesmith.md"]), ("missing files", [f for f in files if not (ctx.root / f).exists()], []), ("agents", agents, ["namesmith.md"]),
                   ("agent name", "**namesmith**" in readme, True), ("way to load it", "claude --plugin-dir" in readme, True), ("code blocks", readme.count("```") % 2, 0),
                   ("not legal clearance", "not legal or trademark clearance" in flat(readme), True), ("rename helper", "`rebrand-propagate`" in readme, True))


def texts_are_clean(ctx):
    """No shipped text holds a merge conflict, a damaged character, a broken table or a leftover placeholder"""
    for name in ("agents/namesmith.md", "README.md", ".claude-plugin/plugin.json", ".claude-plugin/marketplace.json"):
        text = read(ctx, name)
        if re.search(r"^(<<<<<<<|=======|>>>>>>>)", text, re.M) or "\ufffd" in text or "â€" in text or text.startswith("\ufeff") or re.search(r"\b(TODO|FIXME|TBD)\b", text):
            return f"{name}: conflict mark, damaged character or placeholder"
        rows = [line.count("|") for line in text.splitlines() if line.startswith("|")]
        if len(set(rows)) > 1:
            return f"{name}: table rows have different numbers of cells: {rows}"


CHECKS = [agent_is_offered, agent_starts_as_written, plugin_passes_validation, own_catalog_installs, agent_head_is_valid, description_covers_its_job, tools_match_the_work, steps_are_in_order,
          round_report_can_be_resumed, names_are_checked_honestly, readme_matches_the_agent, readme_names_the_same_method, manifest_and_catalog_agree, readme_layout_is_real, texts_are_clean]

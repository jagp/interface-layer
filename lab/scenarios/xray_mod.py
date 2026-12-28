"""Behaviour checks for xray-mod, the pane that traces what fills the context window.

xray-mod is a set of hooks modules, so most checks run inside Claude Code's own
test kit (`claude plugin test`): the installed plugin is copied to a scratch
folder, its own tests are left out, and the lab's tests (xray_mod_tests/*.test.ts,
written from the README, the changelog and the plan) take their place. The other
checks use real sessions and, on Windows, the claudectl:// link handler itself.
"""
import os
import re
import shutil
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

TESTS = Path(__file__).with_name("xray_mod_tests")
GROUPS = [["window", "table", "history", "wiring"], ["items", "content", "accounting", "claudectl"], ["turns", "ledger", "layout"], ["shifts", "popout", "beyond"]]
RESULT = re.compile(r"^\((pass|fail)\) (.*?)(?: \[[\d.]+ms\])?$")
runs = {}                                    # one test run per installed plugin, shared by the checks


def run_group(ctx, folder, names):
    """Run some of the lab's test files; returns {file: (tests passed, [problem, ...])}."""
    shutil.copytree(ctx.root, folder, ignore=shutil.ignore_patterns("*.test.ts", "*.test.tsx", ".git", "node_modules"))
    for file in [*TESTS.glob("*.kit.ts"), *(TESTS / f"{name}.test.ts" for name in names)]:
        shutil.copy(file, folder / "hooks" / file.name)
    done = ctx.run(["claude", "plugin", "test", str(folder)], folder, timeout=400)
    found, name = {one: (0, []) for one in names}, None
    lines = (done["out"] + "\n" + done["err"]).splitlines()
    for index, line in enumerate(lines):
        header = re.match(r"^(?:.*[/\\])?(\w+)\.test\.ts:$", line.strip())
        result = RESULT.match(line)
        if header:
            name = header[1]
        elif result and name in found:
            passed, problems = found[name]
            if result[1] == "pass":
                found[name] = (passed + 1, problems)
            else:
                why = [text.strip() for text in lines[index + 1:index + 14] if text.startswith("  ") and text.strip()]
                problems.append(f"{result[2]} ({' '.join(why)[:220]})")
    for one, (passed, problems) in found.items():
        if not passed and not problems:      # the file never ran: say what the kit said instead
            problems.append(f"its tests did not run: {(done['out'] + done['err']).strip()[-300:]}")
    return found


def results(ctx):
    if ctx.root not in runs:
        folder = ctx.folder("kit")

        def both(numbered):
            index, names = numbered
            found = run_group(ctx, folder / f"first-{index}", names)
            again = [name for name in names if found[name][1]]
            if again:                        # a slip of the machine does not happen twice; a bug does
                second = run_group(ctx, folder / f"second-{index}", again)
                found.update({name: second[name] for name in again})
            return found

        with ThreadPoolExecutor(len(GROUPS)) as pool:
            runs[ctx.root] = {name: one for found in pool.map(both, enumerate(GROUPS)) for name, one in found.items()}
    return runs[ctx.root]


def kit_check(name, description):
    def check(ctx):
        problems = results(ctx)[name][1]
        if problems:
            return f"{len(problems)} of the {name} tests failed: " + "; ".join(problems)[:1300]
    check.__name__, check.__doc__ = f"kit_{name}", description
    return check


# --- Real sessions ------------------------------------------------------------

def log_of(ctx):
    """The debug log of the session this check ran last."""
    newest = max((ctx.home / "logs").glob("*.log"), key=lambda path: path.stat().st_mtime)
    return newest.read_text("utf-8", "replace")


FAULT = re.compile(r"xray-mod.*(?:did not load|hook was skipped|threw|timed out|unhandled|rejected|faulted)", re.I)


def session_runs_clean(ctx):
    """A session with tools and a subagent runs with xray-mod loaded and no fault from it"""
    work = ctx.folder(git=True)
    note = str(work / "note.txt")
    seen = ctx.session([("Write", {"file_path": note, "content": "one\n"}), ("Read", {"file_path": note}),
                        ("Bash", {"command": "echo hello", "description": "Say hello"}),
                        ("Agent", {"description": "Helper", "prompt": "Say done", "subagent_type": "general-purpose"})], work)
    log = log_of(ctx)
    if seen["load_errors"]:
        return f"load errors: {seen['load_errors'][:3]}"
    if (seen["result"] or {}).get("text") != "Done.":
        return f"the session ended with {seen['result']} {seen['stderr'][-300:]}"
    if "hooks module xray-mod@lab loaded" not in log:
        return "the debug log never says xray-mod's hooks module loaded"
    faults = [line[:300] for line in log.splitlines() if FAULT.search(line)]
    if faults:
        return f"faults in the debug log: {faults[:3]}"
    # Script runs never touch the claudectl:// handler.
    if re.search(r"registered claudectl://|claudectl-register", log):
        return "a script run tried to register the claudectl:// handler"


def commands_answer(ctx):
    """The commands print the table and the ledger, and say when no pane can be drawn"""
    work = ctx.folder()
    import run_plugin                        # the lab's own session runner, for a prompt sent as it is
    logs = ctx.home / "logs"
    logs.mkdir(exist_ok=True)

    def ask(command):
        server, url = run_plugin.fake_model.serve(run_plugin.fake_model.Script([]))
        try:
            seen = run_plugin.session(command, work, {**ctx.env, "ANTHROPIC_BASE_URL": url}, logs, f"ask{command.replace('/', '-')}", 120)
        finally:
            server.shutdown()
        return (seen["result"] or {}).get("text") or ""

    table = ask("/xray-mod-attribution")
    if not re.search(r"tokens\s+static\s+active", table) or "System prompt & tools" not in table:
        return f"/xray-mod-attribution printed: {table[:400]}"
    total = re.search(r"sum (\S+) of (\S+) used · active ≈ chars÷4", table)
    if not total or total[1] != total[2]:
        return f"the table does not sum to the window: {table[-200:]}"
    if "No turns recorded yet" not in (text := ask("/xray-mod-turns")):
        return f"/xray-mod-turns printed: {text[:300]}"
    for command in ("/xray-mod", "/xrm"):
        if "Open but not drawn" not in (text := ask(command)):
            return f"{command} with no screen printed: {text[:300]}"


# --- The claudectl:// handler --------------------------------------------------

def read_script(ctx, name):
    return (ctx.root / "claudectl" / name).read_text("utf-8-sig")


def register_script_writes_what_the_readme_says(ctx):
    """The register script writes the key, the three files and the uninstall entry the README lists"""
    script = read_script(ctx, "claudectl-register.ps1")
    wanted = {r"HKCU:\Software\Classes\claudectl": "the protocol key", "URL Protocol": "the value that makes it a protocol", "wscript.exe": "the windowless launcher",
              '"%1"': "the clicked address", r"CurrentVersion\Uninstall\claudectl": "the Settings > Apps entry", "Claude Control Protocol (claudectl)": "its name",
              "claude-tui-dashboard (local)": "its publisher", "claudectl-handler.ps1": "the handler", "claudectl.vbs": "the launcher", "claudectl-unregister.ps1": "the uninstaller"}
    missing = [why for text, why in wanted.items() if text not in script]
    if missing:
        return f"claudectl-register.ps1 no longer mentions {', '.join(missing)}"
    if re.search(r"HKLM:|HKCR:", script):
        return "claudectl-register.ps1 writes outside the user's own registry"
    for name in ("claudectl-handler.ps1", "claudectl.vbs", "claudectl-unregister.ps1"):
        if not (ctx.root / "claudectl" / name).is_file():
            return f"{name} is not in the plugin, so the register script cannot copy it"
    gone = read_script(ctx, "claudectl-unregister.ps1")
    missing = [text for text in (r"HKCU:\Software\Classes\claudectl", r"CurrentVersion\Uninstall\claudectl", "claudectl-handler.ps1", "claudectl.vbs", "pre-claudectl.bak") if text not in gone]
    if missing:
        return f"claudectl-unregister.ps1 leaves behind {', '.join(missing)}"
    if '"""", ""' not in read_script(ctx, "claudectl.vbs"):
        return "claudectl.vbs no longer strips quotes from the clicked address"


def handler_opens_only_safe_addresses(ctx):
    """The link handler opens local files and refuses network paths and unknown actions"""
    shell = shutil.which("powershell.exe" if ctx.system == "windows" else "pwsh", path=ctx.env.get("PATH"))
    if not shell:
        return None                          # no PowerShell here to run the handler with
    folder = ctx.folder("My Rules")
    target = folder / "a #1.md"
    target.write_text("x", "utf-8")

    def click(address):
        done = ctx.run([shell, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File",
                        ctx.root / "claudectl" / "claudectl-handler.ps1", address], folder, timeout=90, env={"CLAUDECTL_DRYRUN": "1"})
        return done["exit"], done["out"].strip()

    from urllib.parse import quote
    drive, rest = str(target)[:2], str(target)[2:].replace(os.sep, "/")
    if ctx.system == "windows":
        code, said = click(f"claudectl://open/{drive}{quote(rest)}")
        if code != 0 or f"path={target}" not in said or "file=True" not in said:
            return f"opening a file with a space and # in its path: exit {code}, {said}"
    else:                                    # no drive letters here: only how the address is read can be seen
        code, said = click("claudectl://open/C:/My%20Rules/a%20%231.md")
        if code != 0 or "path=C:\\My Rules\\a #1.md" not in said:
            return f"an address with a space and # in it was read as: exit {code}, {said}"
    for address, why in (("claudectl://open///host/share/x", "a network path"), ("claudectl://open/relative/x", "a relative path"),
                         ("claudectl://run/calc", "an unknown action"), ("claudectl://tip/x/do/" + quote("https://example.com", safe=""), "a tip that runs something else"),
                         ("claudectl://copy/" + "x" * 4097, "a clipboard flood")):
        code, said = click(address)
        if code == 0 or "rejected" not in said:
            return f"{why} was not refused: exit {code}, {said}"


CHECKS = [
    kit_check("accounting", "Every token is filed under what put it there: calls, skills, servers, subagents, compactions"),
    kit_check("ledger", "The turn ledger records each step's usage, growth, tools and time"),
    kit_check("table", "The table's lines, links and small texts read as documented"),
    kit_check("layout", "Documents wrap, cut, scroll, pan and reveal without losing text"),
    kit_check("content", "An opened row shows its runs, calls, agents or texts in the stated order"),
    kit_check("history", "Past windows are stored small and stepped through"),
    kit_check("wiring", "Labels, caps, cuts and notes reach the screen and the commands, on every surface"),
    kit_check("window", "The Window tab draws, opens, resizes, pans and scrubs on every surface"),
    kit_check("items", "Memory files, skills, tools, servers, agents and conversation rows open and stay current"),
    kit_check("turns", "The Turns and Messages tabs show the right rows and follow the conversation"),
    kit_check("shifts", "Counts run when they should, and each change is logged once"),
    kit_check("popout", "Viewport controls, the pop-out and the page with a way back work"),
    kit_check("beyond", "A failing view falls back to plain rows, and no failure of its own stops a turn"),
    kit_check("claudectl", "The claudectl:// handler is registered only when none is there"),
    session_runs_clean,
    commands_answer,
    register_script_writes_what_the_readme_says,
    handler_opens_only_safe_addresses,
]

"""Behaviour checks for claude-tui-dashboard: the status line script, its skills and its Windows link handler.

The clock is fixed and `gh` is replaced by a small file that Node loads before
the script (PRELOAD), so nearly every segment can be compared exactly. Segments
are written here as "<link target> >> <text>", with colours as {32} (green),
{33} (yellow), {31} (red), {2} (dim), {39} and {22} (back to normal).
"""
import calendar
import concurrent.futures
import json
import os
import re
import time
from pathlib import Path
from urllib.parse import quote

NOW = calendar.timegm((2026, 8, 5, 14, 32, 7)) * 1000          # every render believes it is this moment, UTC
MINUTE, HOUR = 60_000, 3_600_000
SID = "0f8a3c21-77de-4b52-9c40-1b2f3d4e5a6b"
TIP = "claudectl://tip/"
SCRIPT = "statusline/statusline.js"
# PowerShell 7's module folders, inherited from a parent, stop Windows PowerShell 5.1 from finding its own commands
OWN_MODULES = {"PSMODULEPATH": os.path.join(os.environ.get("SYSTEMROOT", "C:\\Windows"), "System32", "WindowsPowerShell", "v1.0", "Modules")}
POWERSHELL = ["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File"]

# Fixes time, time zone and (when asked) the platform; answers `gh`; writes down every program started.
PRELOAD = r"""
const fs = require("fs"), cp = require("child_process"), set = JSON.parse(process.env.LAB_SET);
if (set.tz) process.env.TZ = set.tz;
if (set.now) {
  const Real = Date;
  global.Date = class extends Real {
    constructor(...a) { if (a.length) super(...a); else super(set.now); }
    static now() { return set.now; }
  };
}
if (set.platform) Object.defineProperty(process, "platform", { value: set.platform });
const note = (how, cmd, args, opts) => fs.appendFileSync(set.calls, JSON.stringify({ how, cmd, args,
  opts: { cwd: opts && opts.cwd, timeout: opts && opts.timeout, detached: opts && opts.detached, stdio: opts && opts.stdio, windowsHide: opts && opts.windowsHide } }) + "\n");
const sync = cp.spawnSync, start = cp.spawn;
cp.spawnSync = function (cmd, args, opts) {
  note("wait", cmd, args, opts);
  if (cmd === "gh") {
    const answer = (set.gh || {})[args[1]];
    return answer === undefined ? { status: 1, stdout: "", stderr: "no" } : { status: 0, stdout: typeof answer === "string" ? answer : JSON.stringify(answer), stderr: "" };
  }
  return sync.apply(this, arguments);
};
cp.spawn = function (cmd, args, opts) {
  note("background", cmd, args, opts);
  return { unref() { note("let go", "", [], {}); }, on() {} };
};
"""


# --- helpers -------------------------------------------------------------------

def styled(text):
    return re.sub(r"\x1b\[([\d;]*)m", r"{\1}", text)


class Shown:
    """One rendered status line, taken apart."""

    def __init__(self, done, calls):
        self.done, self.out, self.calls = done, done["out"], calls
        self.lines = self.out.rstrip("\n").split("\n")
        self.links = [(uri, styled(text)) for uri, text in re.findall(r"\x1b\]8;;([^\x1b]+)\x1b\\(.*?)\x1b\]8;;\x1b\\", self.out, re.S)]
        self.segments = [f"{uri} >> {text}" for uri, text in self.links]
        self.plain = re.sub(r"\x1b\]8;;[^\x1b]*\x1b\\|\x1b\[[\d;]*m", "", self.out).rstrip("\n")

    def about(self, word):
        """Segments whose tooltip starts with this word."""
        return [s for s in self.segments if re.match(re.escape(TIP + word) + r"(\+| |/)", s)]


class Bar:
    """The installed script with a home folder of its own."""

    def __init__(self, ctx, name="home"):
        self.ctx, self.home = ctx, ctx.folder(name)
        self.preload = self.home / "preload.js"
        self.preload.write_text(PRELOAD, encoding="utf-8")
        self.state = self.home / ".claude" / "dashboard-state"
        self.script = ctx.root / SCRIPT
        self.number = 0

    def render(self, payload, now=NOW, tz="UTC", platform=None, gh=None, spawn=False, env=None, args=(), timeout=30):
        self.number += 1
        calls = self.home / f"calls-{self.number}"
        settings = {"now": now, "tz": tz, "platform": platform, "gh": gh, "calls": str(calls)}
        more = {"HOME": str(self.home), "USERPROFILE": str(self.home), "LAB_SET": json.dumps(settings), **(env or {})}
        if not spawn:
            more["CLAUDE_TUI_DASHBOARD_NO_SPAWN"] = "1"
        text = payload if isinstance(payload, str) else json.dumps(payload)
        done = self.ctx.run(["node", "-r", self.preload, self.script, *args], self.home, timeout, text, more)
        made = [json.loads(line) for line in calls.read_text("utf-8").splitlines()] if calls.exists() else []
        return Shown(done, made)

    def save(self, name, value):
        self.state.mkdir(parents=True, exist_ok=True)
        path = self.state / name
        path.write_text(value if isinstance(value, str) else json.dumps(value), encoding="utf-8")
        return path

    def load(self, name):
        return json.loads((self.state / name).read_text("utf-8"))


def render_all(ctx, payloads, **options):
    """Render many payloads side by side, each in a home of its own."""
    bars = [Bar(ctx) for _ in payloads]
    with concurrent.futures.ThreadPoolExecutor(min(8, os.cpu_count() or 2)) as pool:
        return list(pool.map(lambda pair: pair[0].render(pair[1], **options), zip(bars, payloads)))


def compare(ctx, rows, word, **options):
    """rows: (what it is, payload, the one segment expected or None when it must be hidden)."""
    problems = []
    for (label, _, want), shown in zip(rows, render_all(ctx, [r[1] for r in rows], **options)):
        got = shown.about(word)
        if got != ([want] if want else []):
            problems.append(f"{label}: expected {want or 'nothing'}, got {got or shown.plain[:200]}")
    return report(problems)


def report(problems):
    return "; ".join(problems[:4]) + (f"; and {len(problems) - 4} more" if len(problems) > 4 else "") if problems else None


def cache_key(text):
    """The name part the script derives from a folder for its cache files."""
    value = 5381
    for char in text:
        value = ((value * 33) ^ ord(char)) & 0xFFFFFFFF
    digits = ""
    while value:
        value, rest = divmod(value, 36)
        digits = "0123456789abcdefghijklmnopqrstuvwxyz"[rest] + digits
    return digits.rjust(7, "0")[:7]


def file_url(path, platform="linux"):
    text = str(path).replace("\\", "/")
    drive, rest = (text[:2], text[2:]) if re.match(r"[A-Za-z]:", text) else ("", text)
    return ("claudectl://open/" if platform == "win32" else "file://") + drive + quote(rest, safe="/!'()*~")


def native(ctx):
    return "win32" if ctx.system == "windows" else "linux"


def git(ctx, folder, *args, env=None):
    done = ctx.run(["git", *args], folder, env=env)
    return done["out"].strip()


def full_payload():
    return {
        "model": {"id": "claude-fable-5[1m]", "display_name": "Fable 5"},
        "workspace": {"current_dir": "/work/my app", "project_dir": "/work/my app", "added_dirs": ["/a b", "/c"],
                      "repo": {"host": "github.com", "owner": "acme", "name": "app"}},
        "cost": {"total_cost_usd": 3.42, "total_duration_ms": 5400000, "total_api_duration_ms": 483000, "total_lines_added": 120, "total_lines_removed": 30},
        "context_window": {"total_input_tokens": 84210, "total_output_tokens": 12100, "context_window_size": 200000, "used_percentage": 42.3, "remaining_percentage": 57.7,
                           "current_usage": {"input_tokens": 1200, "output_tokens": 350, "cache_read_input_tokens": 80210, "cache_creation_input_tokens": 2450}},
        "fast_mode": True, "effort": {"level": "max"}, "thinking": {"enabled": True},
        "rate_limits": {"five_hour": {"used_percentage": 23.4, "resets_at": NOW // 1000 + 2880}, "seven_day": {"used_percentage": 61.2, "resets_at": NOW // 1000 + 500000}},
        "session_id": SID, "session_name": "my-session", "version": "2.0.32",
        "output_style": {"name": "explanatory"}, "vim": {"mode": "normal"}, "agent": {"name": "a-very-long-reviewer"},
        "pr": {"number": 12, "url": "https://github.com/acme/app/pull/12", "review_state": "approved"},
        "worktree": {"path": "/work/my app/.claude/worktrees/tree", "branch": "feature/one-two_three-four", "name": "tree",
                     "original_branch": "release/1.0 #x", "original_cwd": "/work/my app"},
    }


# --- the whole bar ----------------------------------------------------------------

def whole_bar_matches(ctx):
    """A session with everything switched on shows every piece, in the documented order, with the documented colours"""
    bar = Bar(ctx)
    talk = bar.home / "talk.jsonl"
    talk.write_text(json.dumps({"timestamp": stamp(NOW - 48_000), "message": {"usage": {"input_tokens": 5}}}) + "\n", encoding="utf-8")
    (bar.home / ".claude.json").write_text(json.dumps({"oauthAccount": {"emailAddress": "me@example.com", "organizationName": "Acme Co"}}), encoding="utf-8")
    bar.save(SID + ".json", [{"t": NOW - HOUR, "five_hour_used": 19.2, "seven_day_used": 60}])
    bar.save(f"ci-12-{cache_key('/work/my app')}.json", {"at": NOW, "state": "OPEN", "checks": {"pass": 2, "fail": 0, "pending": 1, "total": 3}})
    shown = bar.render({**full_payload(), "transcript_path": str(talk)}, platform="linux")
    want = [
        "🏆★ ▅ 42% ⚠   ⌛ 77% [15:20] | 📅 39% [8/11 9:25] | 🔋 4.2%/h empty ~8:46 | Σ 96310 | ~$3.42 | 💸 $2.28/h | ⏱ 1h30m | 🔥 4:12   "
        "my-session +120-30 NORMAL 💭 ⚡ 🤖 a-very-long- 🎨 explanatory 📂+2 👤 🐉 14:32:07",
        "⑂ f/one-two-three   📂 tree   🔗 PR #12   🚦 2/3   [📒] [📜] [🌳]"]
    got = shown.plain.split("\n")
    if got != want:
        for number, (a, b) in enumerate(zip(want, got + ["", ""]), 1):
            if a != b:
                return f"line {number} reads\n{b}\ninstead of\n{a}"
        return f"{len(got)} lines instead of 2"
    if " {2}|{22} " not in styled(shown.lines[0]) or styled(shown.lines[0]).count("{2}|{22}") != 7:
        return "the separators between meters are not dim bars"
    if shown.done["exit"] != 0 or shown.done["err"]:
        return f"exit {shown.done['exit']}, error output {shown.done['err'][:200]}"


def stamp(ms):
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(ms // 1000)) + f".{ms % 1000:03d}Z"


# --- line 1 -------------------------------------------------------------------------

def model_and_effort(ctx):
    """Model medals and effort marks follow the documented ladders, with fallbacks for unknown ones"""
    models = [({"id": "claude-haiku-4-5"}, "🥉"), ({"id": "claude-sonnet-4-5"}, "🥈"), ({"id": "claude-opus-5"}, "🥇"), ({"id": "claude-fable-5"}, "🏆"),
              ({"id": "x", "display_name": "Opus 5"}, "🥇"), ({"id": "us.anthropic.CLAUDE-SONNET-9"}, "🥈"), ({"display_name": "Haiku"}, "🥉"), ({"id": "other-1"}, "🎖️"), (None, "🎖️")]
    rows = []
    for model, medal in models:
        name = (model or {}).get("display_name") or (model or {}).get("id") or "unknown"
        rows.append((f"model {model}", {"model": model}, f"{TIP}model+{name.replace(' ', '+')}+effort+default >> {medal}·"))
    for level, mark in (("low", "○"), ("medium", "◐"), ("high", "●"), ("xhigh", "◉"), ("max", "{33}★{39}"), ("odd", "·")):
        rows.append((f"effort {level}", {"model": {"id": "claude-opus-5", "display_name": "Opus 5"}, "effort": {"level": level}, "version": "2.1.0"},
                     f"{TIP}model+Opus+5+effort+{level}+v2.1.0 >> 🥇{mark}"))
    return compare(ctx, rows, "model")


def context_gauge(ctx):
    """The context gauge picks the right bar, number, colour and hover figures"""
    def row(label, window, want):
        return label, {"context_window": window}, want and TIP + "ctx+" + want
    big = {"context_window_size": 200000}
    rows = [
        row("0%", {"used_percentage": 0, **big}, None), row("missing", {}, None), row("below zero", {"used_percentage": -3}, None), row("null", {"used_percentage": None, **big}, None),
        row("4%", {"used_percentage": 4, **big}, "8000/200000+used+4%25+usable+4.8%25+of+167000+(autocompact-buffer-33k)+remaining+96%25 >> {32}▁ 4%{39}"),
        row("19.9%", {"used_percentage": 19.9}, "used+19.9%25+remaining+80.1%25 >> {32}▁ 20%{39}"),
        row("20%", {"used_percentage": 20}, "used+20%25+remaining+80%25 >> {32}▃ 20%{39}"),
        row("40%", {"used_percentage": 40}, "used+40%25+remaining+60%25 >> {32}▅ 40%{39}"),
        row("60%", {"used_percentage": 60}, "used+60%25+remaining+40%25 >> {32}▇ 60%{39}"),
        row("70% without a size", {"used_percentage": 70}, "used+70%25+remaining+30%25 >> {33}▇ 70%{39}"),
        row("80%", {"used_percentage": 80}, "used+80%25+remaining+20%25 >> {33}█ 80%{39}"),
        row("90%", {"used_percentage": 90}, "used+90%25+remaining+10%25 >> {31}█ 90%{39}"),
        row("100%", {"used_percentage": 100, **big}, "200000/200000+used+100%25+usable+100.0%25+of+167000+(autocompact-buffer-33k)+remaining+0%25 >> {31}█ 100%{39}"),
        row("just under the yellow line", {"used_percentage": 58, **big}, "116000/200000+used+58%25+usable+69.5%25+of+167000+(autocompact-buffer-33k)+remaining+42%25 >> {32}▅ 58%{39}"),
        row("yellow before autocompact", {"used_percentage": 59, **big}, "118000/200000+used+59%25+usable+70.7%25+of+167000+(autocompact-buffer-33k)+remaining+41%25 >> {33}▅ 59%{39}"),
        row("red before autocompact", {"used_percentage": 76, **big}, "152000/200000+used+76%25+usable+91.0%25+of+167000+(autocompact-buffer-33k)+remaining+24%25 >> {31}▇ 76%{39}"),
        row("1M window", {"used_percentage": 50, "context_window_size": 1000000}, "500000/1000000+used+50%25+usable+51.7%25+of+967000+(autocompact-buffer-33k)+remaining+50%25 >> {32}▅ 50%{39}"),
        row("window smaller than the reserve", {"used_percentage": 50, "context_window_size": 33000}, "16500/33000+used+50%25+remaining+50%25 >> {32}▅ 50%{39}"),
        row("remaining as given", {"used_percentage": 42.3, "remaining_percentage": 57.7, **big},
            "84600/200000+used+42.3%25+usable+50.7%25+of+167000+(autocompact-buffer-33k)+remaining+57.7%25 >> {32}▅ 42%{39}"),
    ]
    return compare(ctx, rows, "ctx")


def rate_windows(ctx):
    """Rate-limit windows show what is left, coloured by how little that is, and never a negative number"""
    at = NOW // 1000 + 2880
    def five(used, left, colour, reset=None):
        extra = {} if reset is None else {"resets_at": reset}
        stamp_text = "" if reset is None else "+resets+15:20"
        return (f"5h {used}% used", {"rate_limits": {"five_hour": {"used_percentage": used, **extra}}},
                f"{TIP}5h+{used}%25{stamp_text}+remaining+{left}%25 >> ⌛ {{{colour}}}{left}%{{39}}" + ("" if reset is None else "{2} [15:20]{22}"))
    problems = compare(ctx, [five(0, 100, 32), five(23.4, 77, 32, at), five(54, 46, 32), five(55, 45, 33), five(79, 21, 33), five(80, 20, 31, at), five(100, 0, 31), five(130, 0, 31),
                             ("window without a number", {"rate_limits": {"five_hour": {"resets_at": at}}}, None)], "5h")
    if problems:
        return problems
    empty, no_windows, other, only_week = render_all(ctx, [
        {}, {"rate_limits": {}}, {"rate_limits": {"seven_day_opus": {"used_percentage": 10, "resets_at": at}, "seven_day": {"used_percentage": 61.2}, "five_hour": {"used_percentage": 1}, "odd": None}},
        {"rate_limits": {"five_hour": None, "seven_day": {"used_percentage": 95, "resets_at": at}}}])
    if "usage n/a" not in empty.plain or "usage n/a" not in no_windows.plain:
        return "without rate limits the bar does not say 'usage n/a'"
    if "⌛ 99% | 📅 39% | seven_day_opus 90% [8/5 15:20]" not in other.plain:
        return f"a window of a new kind is not shown after the known two: {other.plain}"
    if only_week.about("7d") != [f"{TIP}7d+95%25+resets+8/5+15:20+remaining+5%25 >> 📅 {{31}}5%{{39}}{{2}} [8/5 15:20]{{22}}"] or "usage n/a" in only_week.plain or "⌛" in only_week.plain:
        return f"a session with only a 7-day window reads {only_week.plain}"


def reset_times_use_local_time(ctx):
    """Reset stamps and the render clock use the local time zone, with minutes padded and the date for 7-day windows"""
    problems = []
    late = calendar.timegm((2026, 12, 31, 23, 5, 0))
    payload = {"rate_limits": {"five_hour": {"used_percentage": 1, "resets_at": late}, "seven_day": {"used_percentage": 1, "resets_at": late}}}
    for zone, five, seven, clock in (("UTC", "23:05", "12/31 23:05", "14:32:07"), ("Asia/Kolkata", "4:35", "1/1 4:35", "20:02:07"),
                                     ("America/New_York", "18:05", "12/31 18:05", "10:32:07"), ("Pacific/Auckland", "12:05", "1/1 12:05", "02:32:07")):
        shown = Bar(ctx).render(payload, tz=zone)
        want = f"⌛ 99% [{five}] | 📅 99% [{seven}]   {clock}"
        if want not in shown.plain:
            problems.append(f"in {zone} expected '{want}', got '{shown.plain}'")
        if not shown.about("rendered") or f"{TIP}rendered+{clock} " not in shown.about("rendered")[0]:
            problems.append(f"in {zone} the clock hover is {shown.about('rendered')}")
    return report(problems)


def token_count(ctx):
    """The token count is exact, unabbreviated, and its hover splits the current turn and gives the cache hit rate"""
    def row(label, window, want):
        return label, {"context_window": window}, want and TIP + "in+" + want
    rows = [
        row("both kinds added", {"total_input_tokens": 1200000, "total_output_tokens": 34567}, "0+out+0+cache-r+0+cache-w+0 >> Σ 1234567"),
        row("only output", {"total_output_tokens": 950}, "0+out+0+cache-r+0+cache-w+0 >> Σ 950"),
        row("hit rate", {"total_input_tokens": 162000, "current_usage": {"input_tokens": 1200, "output_tokens": 350, "cache_read_input_tokens": 80210, "cache_creation_input_tokens": 2450}},
            "1200+out+350+cache-r+80210+cache-w+2450+cache-hit+95.6%25 >> Σ 162000"),
        row("no cache read", {"total_input_tokens": 5, "current_usage": {"input_tokens": 5, "cache_creation_input_tokens": 7}}, "5+out+0+cache-r+0+cache-w+7 >> Σ 5"),
        row("null usage", {"total_input_tokens": 5, "current_usage": None}, "0+out+0+cache-r+0+cache-w+0 >> Σ 5"),
        row("zero", {"total_input_tokens": 0, "total_output_tokens": 0}, None), row("missing", {}, None)]
    return compare(ctx, rows, "in")


def cost_and_rate(ctx):
    """Cost is marked as an estimate; the hourly rate appears after 10 minutes with its documented colours"""
    def cost(**more):
        return {"cost": more}
    problems = compare(ctx, [
        ("cost", cost(total_cost_usd=3.419, total_duration_ms=5400000, total_api_duration_ms=483000), f"{TIP}estimated+$3.42+wall+1h30m+api+8m3s >> ~$3.42"),
        ("cost without times", cost(total_cost_usd=0.5), f"{TIP}estimated+$0.50+wall+0s+api+0s >> ~$0.50"),
        ("no cost", cost(total_cost_usd=0, total_duration_ms=5400000), None), ("negative cost", cost(total_cost_usd=-1), None)], "estimated")
    def rate(usd, ms, text, colour, session):
        return f"{usd} dollars in {ms} ms", cost(total_cost_usd=usd, total_duration_ms=ms), f"{TIP}spend-rate+{text}+session+{session}+spent+${usd:.2f}+(estimate) >> 💸 {{{colour}}}{text}{{39}}"
    return problems or compare(ctx, [
        ("just under 10 minutes", cost(total_cost_usd=5, total_duration_ms=599999), None), ("no duration", cost(total_cost_usd=5), None),
        rate(0.25, 600000, "$1.50/h", 32, "10m0s"), rate(2.49, HOUR, "$2.49/h", 32, "1h0m"), rate(2.5, HOUR, "$2.50/h", 33, "1h0m"),
        rate(5.99, HOUR, "$5.99/h", 33, "1h0m"), rate(6, HOUR, "$6.00/h", 31, "1h0m"), rate(12.4, HOUR, "$12/h", 31, "1h0m")], "spend-rate")


def session_clock(ctx):
    """The session clock appears after a minute and its hover gives the share spent in the API"""
    def row(wall, api, shown, hover, share):
        return f"{wall} ms", {"cost": {"total_duration_ms": wall, "total_api_duration_ms": api}}, f"{TIP}session+{shown}+api+{hover}+api-share+{share}%25 >> ⏱ {shown}"
    return compare(ctx, [("59.9 s", {"cost": {"total_duration_ms": 59999}}, None), row(60000, 0, "1m0s", "0s", 0), row(754000, 377000, "12m34s", "6m17s", 50),
                         row(5400000, 483000, "1h30m", "8m3s", 9), row(3600000, 45000, "1h0m", "45s", 1), row(97200000, 3600000, "27h0m", "1h0m", 4)], "session")


def cache_countdown(ctx):
    """The prompt-cache countdown reads the last usage record of the transcript and its 5-minute or 1-hour lifetime"""
    def used(age, kind=None, top=False):
        usage = {"input_tokens": 1, **({"cache_creation": {kind: 10}} if kind else {})}
        return json.dumps({"timestamp": stamp(NOW - age), **({"usage": usage} if top else {"message": {"usage": usage}})}, separators=(",", ":"))
    hour_kind, five_kind = "ephemeral_1h_input_tokens", "ephemeral_5m_input_tokens"
    talk = json.dumps({"type": "user", "text": "héllo 🙂 " * 30}, ensure_ascii=False)
    cold = lambda ttl, at: f"{TIP}cache+cold+TTL+{ttl}+expired+{at}+next-msg-rewrites-cache >> {{2}}🧊{{22}}"
    warm = lambda left, ttl, colour=32: f"{TIP}cache+warm+{left}+left+TTL+{ttl} >> 🔥 {{{colour}}}{left}{{39}}"
    cases = [
        ("5-minute cache, one minute old", [used(MINUTE, five_kind)], warm("4:00", "5m")), ("seconds are padded", [used(55_000)], warm("4:05", "5m")),
        ("last minute", [used(241_000)], warm("0:59", "5m", 33)), ("exactly a minute left", [used(240_000)], warm("1:00", "5m")),
        ("just expired", [used(300_000)], cold("5m", "14:32")), ("long expired", [used(HOUR)], cold("5m", "13:37")),
        ("1-hour cache", [used(10 * MINUTE, hour_kind)], warm("50:00", "1h")), ("1-hour cache expired", [used(2 * HOUR, hour_kind)], cold("1h", "13:32")),
        ("newest record wins", [used(50 * MINUTE, hour_kind), talk, used(2 * MINUTE, five_kind)], warm("3:00", "5m")),
        ("newest record names the 1-hour kind", [used(50 * MINUTE), used(MINUTE, hour_kind), talk], warm("59:00", "1h")),
        ("usage outside a message", [used(MINUTE, top=True)], warm("4:00", "5m")),
        ("half-written last line", [used(MINUTE), used(0)[:-9]], warm("4:00", "5m")),
        ("last record without a time", [used(MINUTE), '{"message":{"usage":{"input_tokens":1}}}'], warm("4:00", "5m")),
        ("record before 50 KB of talk", [talk * 200, used(MINUTE), *[talk] * 120], warm("4:00", "5m")),
        ("dead session, more than a day", [used(24 * HOUR + 1000)], None), ("almost a day", [used(24 * HOUR - 1000)], cold("5m", "14:37")),
        ("no usage yet", [talk], None), ("empty transcript", [], None)]
    folder = ctx.folder("transcripts with spaces é")
    rows = []
    for number, (label, lines, want) in enumerate(cases):
        path = folder / f"{number}.jsonl"
        path.write_text("".join(line + "\n" for line in lines), encoding="utf-8", newline="\n")
        rows.append((label, {"transcript_path": str(path)}, want))
    rows += [("missing transcript", {"transcript_path": str(folder / "none.jsonl")}, None), ("folder as transcript", {"transcript_path": str(folder)}, None)]
    return compare(ctx, rows, "cache")


def huge_transcript_is_quick(ctx):
    """A 200 MB transcript does not slow the status line down, because only its end is read"""
    bar = Bar(ctx)
    path = bar.home / "huge.jsonl"
    filler = (json.dumps({"type": "user", "text": "x" * 1000}) + "\n").encode() * 1000
    with path.open("wb") as handle:
        for _ in range(200):
            handle.write(filler)
        handle.write((json.dumps({"timestamp": stamp(NOW - MINUTE), "message": {"usage": {}}}) + "\n").encode())
    empty = min(bar.render({}).done["ms"] for _ in range(3))
    shown = [bar.render({"transcript_path": str(path)}) for _ in range(3)]
    path.unlink()
    if "🔥 4:00" not in shown[0].plain:
        return f"the countdown is missing: {shown[0].plain}"
    slow = min(s.done["ms"] for s in shown)
    if slow > empty + 300:
        return f"a render takes {slow} ms with a 200 MB transcript and {empty} ms without"


def million_context_warning(ctx):
    """The warning sign shows for a [1m] model or a session past 200k tokens, and only then"""
    want = f"{TIP}warn+1M-context-burns-usage-credits-fast+switch+via+/model >> {{33}}⚠{{39}}"
    return compare(ctx, [("[1m] model", {"model": {"id": "claude-opus-5[1m]"}}, want), ("[1M] in capitals", {"model": {"id": "claude-opus-5[1M]"}}, want),
                         ("past 200k", {"model": {"id": "claude-opus-5"}, "exceeds_200k_tokens": True}, want),
                         ("normal", {"model": {"id": "claude-opus-5"}, "exceeds_200k_tokens": False}, None), ("nothing known", {}, None)], "warn")


def session_name_and_colour(ctx):
    """The session chip shows the name or the short id, keeps one colour per id, and a click copies the full id"""
    def hover(sid):
        return f"{TIP}session+{sid}+click+copies+id/do/claudectl%3A%2F%2Fcopy%2F{sid}"
    ids = [SID, "min00000-0000-0000-0000-000000000000", "a", "abc", "zzzzzzzz-1", "11111111-2222-3333-4444-555555555555"]
    problems = compare(ctx, [(f"id {sid}", {"session_id": sid}, f"{hover(sid)} >> {{38;5;{hue(sid)}}}{sid[:8]}{{39}}") for sid in ids]
                       + [("named", {"session_id": SID, "session_name": "my-session"}, f"{hover(SID)} >> {{38;5;{hue(SID)}}}my-session{{39}}"), ("no id", {"session_name": "x"}, None)], "session")
    return problems


def hue(sid):
    """Colour of a session: a hash of the id mapped into the 6x6x6 colour cube, away from black."""
    value = 0
    for char in sid:
        value = (value * 31 + ord(char)) & 0xFFFFFFFF
    signed = lambda x: (int(x) + 2 ** 31) % 2 ** 32 - 2 ** 31      # the script cuts to 32 bits here
    remain = lambda x: abs(x) % 6 * (1 if x >= 0 else -1)
    r, g, b = value % 6, remain(signed(value / 6)), remain(signed(value / 36))
    if r + g + b < 4:
        r, g, b = 5 - r, 5 - g, 5 - b
    return 16 + 36 * r + 6 * g + b


def changed_lines(ctx):
    """Added and removed lines show in green and red, with the net change in the hover, and hide at zero"""
    def row(add, gone, net):
        return f"+{add} -{gone}", {"cost": {"total_lines_added": add, "total_lines_removed": gone}}, f"{TIP}lines+added+{add}+removed+{gone}+net={net} >> {{32}}+{add}{{39}}{{31}}-{gone}{{39}}"
    return compare(ctx, [row(120, 30, "+90"), row(0, 7, "-7"), row(5, 0, "+5"), row(4, 4, "+0"), ("zero", {"cost": {"total_lines_added": 0, "total_lines_removed": 0}}, None), ("missing", {"cost": {}}, None)], "lines")


def mode_chips(ctx):
    """Vim mode, thinking, fast mode, agent, output style and added folders each show when on and hide when off"""
    chips = [("vim", {"vim": {"mode": "normal"}}, f"{TIP}vim+NORMAL >> {{2}}NORMAL{{22}}"), ("vim", {"vim": {"mode": "INSERT"}}, f"{TIP}vim+INSERT >> {{32}}INSERT{{39}}"),
             ("vim", {"vim": {"mode": "VISUAL"}}, f"{TIP}vim+VISUAL >> {{35}}VISUAL{{39}}"), ("vim", {"vim": {}}, None),
             ("thinking", {"thinking": {"enabled": True}}, f"{TIP}thinking+enabled >> 💭"), ("thinking", {"thinking": {"enabled": False}}, None),
             ("fast-mode", {"fast_mode": True}, f"{TIP}fast-mode+on >> ⚡"), ("fast-mode", {"fast_mode": False}, None),
             ("agent", {"agent": {"name": "a-very-long-reviewer"}}, f"{TIP}agent+a-very-long-reviewer >> 🤖 a-very-long-"), ("agent", {"agent": {}}, None),
             ("output-style", {"output_style": {"name": "explanatory"}}, f"{TIP}output-style+explanatory >> 🎨 explanatory"), ("output-style", {"output_style": {"name": "default"}}, None),
             ("added-dirs", {"workspace": {"added_dirs": ["/a b", "C:\\two"]}}, f"{TIP}added-dirs+/a+b+C:\\two >> 📂+2"), ("added-dirs", {"workspace": {"added_dirs": []}}, None)]
    problems = []
    for (word, payload, want), shown in zip(chips, render_all(ctx, [c[1] for c in chips])):
        if shown.about(word) != ([want] if want else []):
            problems.append(f"{payload}: expected {want or 'nothing'}, got {shown.about(word) or shown.plain[:150]}")
    return report(problems)


def account_chip(ctx):
    """The account chip names the signed-in account, remembers it for six hours, and hides when unknown"""
    bar = Bar(ctx)
    config = bar.home / ".claude.json"
    def seen(now=NOW):
        return bar.render({}, now=now).about("account")
    config.write_text(json.dumps({"oauthAccount": {"emailAddress": "one@example.com", "organizationName": "Acme Co"}}), encoding="utf-8")
    first = seen()
    if first != [f"{TIP}account+one@example.com+Acme+Co >> 👤"]:
        return f"account shown as {first}"
    config.write_text(json.dumps({"oauthAccount": {"emailAddress": "two@example.com"}}), encoding="utf-8")
    if "one@" not in str(seen(NOW + 6 * HOUR - 1000)):
        return "the account is read again before six hours are over"
    if seen(NOW + 6 * HOUR + 1000) != [f"{TIP}account+two@example.com >> 👤"]:
        return "a changed account is not noticed after six hours"
    for text in ("{}", "{broken", '{"oauthAccount":null}'):
        other = Bar(ctx)
        (other.home / ".claude.json").write_text(text, encoding="utf-8")
        shown = other.render({})
        if "👤" in shown.plain or "14:32:07" not in shown.plain:
            return f"with {text} as Claude's config the bar reads {shown.plain}"


def buddy(ctx):
    """The buddy grows with activity, its mood follows context and quota pressure, and it can be switched off"""
    def row(label, want, lines=0, ms=0, tokens=0, used=None, five=None):
        payload = {"cost": {"total_lines_added": lines, "total_duration_ms": ms}, "context_window": {"total_input_tokens": tokens, "used_percentage": used}}
        if five is not None:
            payload["rate_limits"] = {"five_hour": {"used_percentage": five}}
        return label, payload, want and TIP + "buddy+" + want
    problems = compare(ctx, [
        row("nothing done", None), row("4 lines", "Lv.1+(>w<)+busy+fed+0k+tokens+alive+0s+touched+4+lines >> 🥚", 4), row("5 lines", "Lv.2+(>w<)+busy+fed+0k+tokens+alive+0s+touched+5+lines >> 🐣", 5),
        row("25 minutes", "Lv.3+(^-^)+cozy+fed+0k+tokens+alive+25m0s+touched+0+lines >> 🐥", ms=25 * MINUTE), row("75k tokens", "Lv.4+(^-^)+cozy+fed+75k+tokens+alive+0s+touched+0+lines >> 🦕", tokens=75000),
        row("all three add up", "Lv.5+(>w<)+busy+fed+80k+tokens+alive+1h0m+touched+60+lines >> 🐉", 60, HOUR, 80000),
        row("context 59%", "Lv.2+(>w<)+busy+fed+0k+tokens+alive+0s+touched+9+lines >> 🐣", 9, used=59), row("context 60%", "Lv.2+(o_o;)+worried+fed+0k+tokens+alive+0s+touched+9+lines >> 🐣", 9, used=60),
        row("context 80%", "Lv.2+(x_x)+frazzled+fed+0k+tokens+alive+0s+touched+9+lines >> 🐣", 9, used=80), row("35% quota left", "Lv.2+(o_o;)+worried+fed+0k+tokens+alive+0s+touched+9+lines >> 🐣", 9, five=65),
        row("36% quota left", "Lv.2+(>w<)+busy+fed+0k+tokens+alive+0s+touched+9+lines >> 🐣", 9, five=64), row("15% quota left", "Lv.2+(x_x)+frazzled+fed+0k+tokens+alive+0s+touched+9+lines >> 🐣", 9, five=85)], "buddy")
    if problems:
        return problems
    payload = {"cost": {"total_lines_added": 900}}
    if "🐉" in Bar(ctx).render(payload, env={"CLAUDE_TUI_DASHBOARD_NO_PET": "1"}).plain:
        return "CLAUDE_TUI_DASHBOARD_NO_PET=1 does not hide the buddy"
    if "🐉" not in Bar(ctx).render(payload, env={"CC_STATUSLINE_NO_PET": "1"}).plain:
        return "the old variable name CC_STATUSLINE_NO_PET still hides the buddy"


def frozen_payload_clock(ctx):
    """The clock turns yellow with a star once the same data has been shown for over two and a half minutes"""
    bar = Bar(ctx)
    payload = {"session_id": SID, "model": {"id": "claude-opus-5"}}
    steps = [(0, payload, "{2}14:32:07{22}", ""), (150_000, payload, "{2}14:34:37{22}", ""), (151_000, payload, "{33}14:34:38*{39}", "+payload-frozen+2m31s+(long-turn?)"),
             (HOUR, payload, "{33}15:32:07*{39}", "+payload-frozen+1h0m+(long-turn?)"), (HOUR + 1000, {**payload, "version": "2"}, "{2}15:32:08{22}", ""),
             (HOUR + 2000, {**payload, "session_id": "other"}, "{2}15:32:09{22}", ""), (HOUR + 152_000, {**payload, "version": "2"}, "{33}15:34:39*{39}", "+payload-frozen+2m31s+(long-turn?)")]
    for later, data, text, hover in steps:
        clock = re.search(r"\d\d:\d\d:\d\d", text)[0]
        got = bar.render(data, now=NOW + later).about("rendered")
        if got != [f"{TIP}rendered+{clock}{hover} >> {text}"]:
            return f"{later // 1000} s after the first render: expected {text} with hover '{hover}', got {got}"
    if Bar(ctx).render({}).about("rendered") != [f"{TIP}rendered+14:32:07 >> {{2}}14:32:07{{22}}"]:
        return "without a session id the clock is missing"


def burn_rate(ctx):
    """The burn rate projects when the 5-hour window runs empty, and warns when that is before the reset"""
    reset = NOW // 1000 + 4 * 3600
    def sample(age, used):
        return {"t": NOW - age, "five_hour_used": used, "seven_day_used": 60}
    def limits(used, resets=reset):
        return {"five_hour": {"used_percentage": used, "resets_at": resets}, "seven_day": {"used_percentage": 61.2}}
    calm = lambda rate, empty, n, colour=32: f"{TIP}burn+{rate}%25/h+5h-empty+~{empty}+7d+61.2%25+used+samples+{n} >> 🔋 {{{colour}}}{rate}%/h{{39}} empty ~{empty}"
    dry = lambda rate, empty, n: f"{TIP}burn+{rate}%25/h+5h-empty+~{empty}+RUNS-DRY-BEFORE-RESET+18:32+7d+61.2%25+used+samples+{n} >> 🪫 {{31}}{rate}%/h{{39}} empty ~{empty}"
    cases = [
        ("first sample", None, limits(20), None), ("sample only 59 s old", [sample(59_000, 10)], limits(20), None), ("sample 60 s old", [sample(60_000, 19)], limits(20), dry("60", "15:52", 2)),
        ("slow", [sample(HOUR, 15.8)], limits(20), calm("4.2", "9:34", 2)), ("just under 10 an hour", [sample(HOUR, 10.5)], limits(20), calm("9.5", "22:57", 2)),
        ("10 an hour is rounded", [sample(HOUR, 9.6)], limits(20), calm("10", "22:13", 2)), ("fast but lasting", [sample(HOUR, 5)], limits(20), calm("15", "19:52", 2, 33)),
        ("runs dry before the reset", [sample(HOUR, 40)], limits(80), dry("40", "15:02", 2)), ("oldest sample counts", [sample(2 * HOUR, 0), sample(5 * MINUTE, 19)], limits(20), calm("10", "22:32", 3)),
        ("steady", [sample(HOUR, 20)], limits(20), None), ("window was reset", [sample(HOUR, 90)], limits(20), None),
        ("no reset time", [sample(HOUR, 40)], {"five_hour": {"used_percentage": 80}, "seven_day": {"used_percentage": 61.2}}, calm("40", "15:02", 2, 33)),
        ("empty samples skipped", [None, {"t": NOW - 3 * HOUR, "five_hour_used": None}, sample(HOUR, 15.8)], limits(20), calm("4.2", "9:34", 4)),
        ("history file is broken", "{not json", limits(20), None), ("history is not a list", {"a": 1}, limits(20), None)]
    problems = []
    def one(case):
        label, history, now_limits, want = case
        bar = Bar(ctx)
        if history is not None:
            bar.save(SID + ".json", history)
        got = bar.render({"session_id": SID, "rate_limits": now_limits}).about("burn")
        kept = bar.load(SID + ".json")
        if not isinstance(kept, list) or kept[-1] != {"t": NOW, "five_hour_used": now_limits["five_hour"]["used_percentage"], "seven_day_used": 61.2}:
            return f"{label}: the new sample was not saved ({str(kept)[:150]})"
        return None if got == ([want] if want else []) else f"{label}: expected {want or 'nothing'}, got {got}"
    with concurrent.futures.ThreadPoolExecutor(6) as pool:
        problems = [p for p in pool.map(one, cases) if p]
    if problems:
        return report(problems)
    bar = Bar(ctx)
    bar.save(SID + ".json", [sample((60 - n) * MINUTE, n / 10) for n in range(60)])
    bar.render({"session_id": SID, "rate_limits": limits(20)})
    kept = bar.load(SID + ".json")
    if len(kept) != 50 or kept[-1]["t"] != NOW or kept[0]["five_hour_used"] != 1.1:
        return f"the history keeps {len(kept)} samples starting at {kept[0]}, instead of the newest 50"
    bar.render({"session_id": "../../evil/id", "rate_limits": limits(20)})
    if not (bar.state / ".._.._evil_id.json").exists() or not (bar.state / "meta-.._.._evil_id.json").exists():
        return f"a session id with slashes is not made safe as a file name: {sorted(p.name for p in bar.state.iterdir())}"


# --- line 2 -------------------------------------------------------------------------

def branch_names(ctx):
    """Branch names are shortened to f/first-three-words, and a branch without a worktree entry still shows"""
    names = {"feature/statusline-fidelity-emoji-links": "f/statusline-fidelity-emoji", "develop": "develop", "hotfix/a": "h/a", "release/1.2.3": "r/1.2.3", "one_two-three_four": "one-two-three",
             "feature/team/one-two-three-four": "f/team/one-two-three", "a--b__c-d": "a-b-c", "fix/ünï-côdé": "f/ünï-côdé", "/odd": "/odd"}
    problems = []
    payloads = [{"worktree": {"path": "/w/t", "branch": name, "name": name}} for name in names]
    for (name, short), shown in zip(names.items(), render_all(ctx, payloads, platform="linux")):
        if not shown.lines[1:] or f"file:///w/t >> {{4;36}}⑂ {short}{{24;39}}" not in shown.segments:
            problems.append(f"{name} is shown as {shown.plain.split(chr(10))[1:]}, expected {short}")
    shown = Bar(ctx).render({"workspace": {"current_dir": "/w/t", "git_worktree": "feature-x"}}, platform="linux")
    if shown.plain.split("\n")[1:] != ["⑂ feature-x   📁 cwd   [🌳]"]:
        problems.append(f"workspace.git_worktree alone gives {shown.plain}")
    return report(problems)


def links_open_the_right_place(ctx):
    """Every link of line 2 leads where the documentation says, on Windows as claudectl:// and elsewhere as file://"""
    payload = {**full_payload(), "transcript_path": "/home/me/.claude/projects/-work-my app/abc#1.jsonl"}
    tree = "/work/my%20app/.claude/worktrees/tree"
    for platform, scheme in (("linux", "file://"), ("darwin", "file://"), ("win32", "claudectl://open/")):
        shown = Bar(ctx).render(payload, platform=platform)
        want = [f"{scheme}{tree} >> {{4;36}}⑂ f/one-two-three{{24;39}}", f"{scheme}{tree} >> {{4;36}}📂 tree{{24;39}}",
                "https://github.com/acme/app/pull/12 >> {4;32}🔗 PR #12{24;39}",
                f"{scheme}/home/me/.claude/projects/-work-my%20app >> {{4;36}}📒{{24;39}}", f"{scheme}/home/me/.claude/projects/-work-my%20app/abc%231.jsonl >> {{4;36}}📜{{24;39}}",
                "https://github.com/acme/app/tree/release/1.0%20%23x >> {4;36}🌳{24;39}"]
        got = shown.segments[-len(want):]
        if got != want:
            wrong = [f"{b} instead of {a}" for a, b in zip(want, got) if a != b]
            return f"on {platform}: " + "; ".join(wrong)
        if "{2}[{22}" not in styled(shown.lines[1]):
            return "the buttons are not in dim brackets"
    windows = {"worktree": {"path": "C:\\Users\\Jo Ann\\a#b\\50% off", "branch": "main", "name": "main", "original_cwd": "D:\\trunk"}, "transcript_path": "C:\\Users\\Jo Ann\\.claude\\t.jsonl"}
    shown = Bar(ctx).render(windows, platform="win32")
    want = ["claudectl://open/C:/Users/Jo%20Ann/a%23b/50%25%20off >> {4;36}⑂ main{24;39}", "claudectl://open/C:/Users/Jo%20Ann/a%23b/50%25%20off >> {4;36}📁 cwd{24;39}",
            "claudectl://open/C:/Users/Jo%20Ann/.claude >> {4;36}📒{24;39}", "claudectl://open/C:/Users/Jo%20Ann/.claude/t.jsonl >> {4;36}📜{24;39}", "claudectl://open/D:/trunk >> {4;36}🌳{24;39}"]
    if shown.segments[-5:] != want:
        return f"Windows paths give {shown.segments[-5:]}"


def line_two_always_has_links(ctx):
    """Line 2 is filled up to two links from repository, issues and folder, and buttons appear only when they lead somewhere"""
    repo = {"owner": "acme", "name": "app"}
    folder = {"current_dir": "/w/proj/"}
    cases = [
        ("folder only", {"workspace": folder}, "📂 proj   📁 cwd"), ("folder and repository", {"workspace": {**folder, "repo": repo}}, "📂 proj   🌐 acme/app"),
        ("repository only", {"workspace": {"repo": repo}}, "🌐 acme/app   🐛 issues"), ("incomplete repository", {"workspace": {**folder, "repo": {"owner": "acme"}}}, "📂 proj   📁 cwd"),
        ("PR only", {"pr": {"number": 3, "url": "https://x.example/3"}, "workspace": {"repo": repo}}, "🔗 PR #3   🌐 acme/app"),
        ("PR without a link", {"pr": {"number": 3}, "workspace": folder}, "📂 proj   📁 cwd"),
        ("worktree with the branch's name", {"worktree": {"path": "/w/t", "branch": "x", "name": "x"}}, "⑂ x   📁 cwd   [🌳]"),
        ("transcript without a folder", {"workspace": folder, "transcript_path": "t.jsonl"}, "📂 proj   📁 cwd   [📜]"), ("Windows folder", {"workspace": {"current_dir": "C:\\a\\b c\\"}}, "📂 b c   📁 cwd")]
    problems = []
    for (label, _, want), shown in zip(cases, render_all(ctx, [c[1] for c in cases], platform="linux")):
        if shown.plain.split("\n")[1:] != [want]:
            problems.append(f"{label}: expected '{want}', got {shown.plain.split(chr(10))[1:]}")
    other = Bar(ctx).render({"workspace": {"repo": {"host": "git.example.org", **repo}, "git_worktree": "feature/a b", "current_dir": "/w"}}, platform="linux")
    if "https://git.example.org/acme/app >> {4;36}🌐 acme/app{24;39}" not in other.segments or "https://git.example.org/acme/app/tree/feature/a%20b >> {4;36}🌳{24;39}" not in other.segments:
        problems.append(f"a repository on another host links to {other.segments}")
    issues = Bar(ctx).render({"workspace": {"repo": repo}})
    if "https://github.com/acme/app/issues >> {4;36}🐛 issues{24;39}" not in issues.segments:
        problems.append(f"the issues link is {issues.segments}")
    if len(Bar(ctx).render({}).lines) != 1:
        problems.append("a session without any place to go to shows an empty second line")
    trunk = Bar(ctx).render({"workspace": {"git_worktree": "x", "current_dir": "/w/tree", "project_dir": "/w/main"}}, platform="linux")
    if "file:///w/main >> {4;36}🌳{24;39}" not in trunk.segments:
        problems.append(f"without a repository the tree button does not open the trunk folder: {trunk.segments}")
    return report(problems)


def pull_request_colours(ctx):
    """The pull request link takes the colour of its review state"""
    looks = {"approved": ("4;32", "24;39"), "changes_requested": ("4;31", "24;39"), "pending": ("4;33", "24;39"), "draft": ("2;4", "22;24"), "other": ("4;36", "24;39"), None: ("4;36", "24;39")}
    url = "https://github.com/acme/app/pull/12"
    problems = []
    for (state, (on, off)), shown in zip(looks.items(), render_all(ctx, [{"pr": {"number": 12, "url": url, "review_state": s}} for s in looks])):
        if f"{url} >> {{{on}}}🔗 PR #12{{{off}}}" not in shown.segments:
            problems.append(f"{state}: {shown.segments[-1]}")
    return report(problems)


def ci_light(ctx):
    """The CI light shows passed/total from the saved answer, in the right colour, and a closed or merged pull request disappears"""
    url = "https://github.com/acme/app/pull/12"
    def run(saved, link=url + "/"):
        bar = Bar(ctx)
        bar.save(f"ci-12-{cache_key('/w/proj')}.json", saved)
        return bar.render({"workspace": {"current_dir": "/w/proj", "repo": {"owner": "acme", "name": "app"}}, "pr": {"number": 12, "url": link}}, platform="linux")
    def checks(good, bad, waiting):
        return {"pass": good, "fail": bad, "pending": waiting, "total": good + bad + waiting}
    for counts, colour in ((checks(3, 0, 0), 32), (checks(2, 0, 1), 33), (checks(1, 1, 1), 31)):
        want = f"{url}/checks >> 🚦 {{{colour}}}{counts['pass']}/3{{39}}"
        shown = run({"at": NOW, "state": "OPEN", "checks": counts})
        if want not in shown.segments:
            return f"checks {counts}: expected {want}, got {shown.segments[-3:]}"
    old = run({"at": NOW, "checks": checks(3, 0, 0)})
    if "🔗 PR #12" not in old.plain or "🚦 3/3" not in old.plain:
        return "a saved answer without a state hides the pull request"
    for saved in ({"at": NOW, "state": "OPEN", "checks": None}, {"at": NOW, "state": "OPEN", "checks": checks(0, 0, 0)}):
        shown = run(saved)
        if "🚦" in shown.plain or "🔗 PR #12" not in shown.plain:
            return f"with saved answer {saved} line 2 reads {shown.plain}"
    for state in ("MERGED", "CLOSED"):
        shown = run({"at": NOW - 10 * HOUR, "state": state, "checks": checks(3, 0, 0)})
        if shown.plain.split("\n")[1:] != ["📂 proj   🌐 acme/app"]:
            return f"a {state} pull request leaves line 2 as {shown.plain.split(chr(10))[1:]}"
    no_link = run({"at": NOW, "state": "OPEN", "checks": checks(1, 1, 1)}, None)
    if f"{TIP}CI+1/3+passing+1+failing+1+pending >> 🚦 {{31}}1/3{{39}}" not in no_link.segments:
        return f"without a pull request link the CI light is {no_link.segments[-2:]}"


def ci_refresh_schedule(ctx):
    """The CI answer is refreshed in the background, only when it is old enough, and never twice at once"""
    url = "https://github.com/other/repo/pull/12"
    payload = {"workspace": {"current_dir": "/w/proj"}, "pr": {"number": 12, "url": url}}
    name = f"ci-12-{cache_key('/w/proj')}.json"
    settled, waiting = {"pass": 3, "fail": 0, "pending": 0, "total": 3}, {"pass": 2, "fail": 0, "pending": 1, "total": 3}
    def started(saved, spawn=True, lock_age=None, data=payload):
        bar = Bar(ctx)
        if saved:
            bar.save(name, saved)
        if lock_age is not None:
            os.utime(bar.save(name + ".lock", ""), ((NOW - lock_age) / 1000,) * 2)
        shown = bar.render(data, spawn=spawn)
        return bar, [c for c in shown.calls if c["how"] != "wait"], shown
    bar, calls, shown = started(None)
    if len(calls) != 2 or calls[1]["how"] != "let go":
        return f"with no saved answer it should start one detached helper and let go of it, but did {calls}"
    if "🔗 PR #12" not in shown.plain:
        return "the pull request is hidden while its state is still unknown"
    args, options = calls[0]["args"], calls[0]["opts"]
    if args[1:4] != ["--ci-refresh", "/w/proj", url] or Path(args[0]).name != "statusline.js" or Path(args[4]) != bar.state / name or Path(args[5]) != bar.state / (name + ".lock"):
        return f"the helper is started with {args}"
    if not options["detached"] or options["stdio"] != "ignore" or not options["windowsHide"]:
        return f"the helper is not started hidden and detached: {options}"
    if not (bar.state / (name + ".lock")).exists():
        return "no lock file is written, so every render would start another helper"
    if [c for c in bar.render(payload, spawn=True).calls if c["how"] == "background"]:
        return "a second helper is started while the first still runs"
    numbered = started(None, data={"workspace": {"current_dir": "/w/proj"}, "pr": {"number": 12}})[1]
    if not numbered or numbered[0]["args"][3] != "12":
        return f"without a link the helper should get the number 12: {numbered}"
    ages = [("settled checks", {"state": "OPEN", "checks": settled}, 5 * MINUTE), ("waiting checks", {"state": "OPEN", "checks": waiting}, 90_000),
            ("a failed gh call", {"state": None, "checks": None}, 15 * MINUTE), ("a merged pull request", {"state": "MERGED", "checks": waiting}, HOUR), ("a closed pull request", {"state": "CLOSED", "checks": None}, HOUR)]
    for label, saved, limit in ages:
        if started({"at": NOW - limit + 1000, **saved})[1]:
            return f"{label}: refreshed before {limit // 1000} s"
        if not started({"at": NOW - limit - 1000, **saved})[1]:
            return f"{label}: not refreshed after {limit // 1000} s"
    if started(None, lock_age=2 * MINUTE)[1]:
        return "a two-minute-old lock is ignored"
    if not started(None, lock_age=4 * MINUTE)[1]:
        return "the lock of a crashed helper blocks refreshing for ever"
    if started(None, spawn=False)[1]:
        return "CLAUDE_TUI_DASHBOARD_NO_SPAWN=1 does not stop the helper"
    if started(None, data={"workspace": {"current_dir": "/w"}})[1]:
        return "a session without a pull request starts the helper"


def ci_refresh_answer(ctx):
    """The background helper asks gh for state and checks by pull request link, saves the counts and removes its lock"""
    url = "https://github.com/other/repo/pull/12"
    buckets = [{"bucket": b} for b in ("pass", "skipping", "PASS", "fail", "cancel", "pending", "strange")] + [{}]
    counts = {"pass": 3, "fail": 2, "pending": 3, "total": 8}
    for label, answers, want in (("all fine", {"view": {"state": "MERGED"}, "checks": buckets}, {"at": NOW, "state": "MERGED", "checks": counts}),
                                 ("gh missing or signed out", {}, {"at": NOW, "state": None, "checks": None}), ("no checks", {"view": {"state": "OPEN"}}, {"at": NOW, "state": "OPEN", "checks": None}),
                                 ("only checks", {"checks": [{"bucket": "pass"}]}, {"at": NOW, "state": None, "checks": {"pass": 1, "fail": 0, "pending": 0, "total": 1}}),
                                 ("gh prints nonsense", {"view": "oops", "checks": "{"}, {"at": NOW, "state": None, "checks": None})):
        bar = Bar(ctx)
        lock, saved = bar.save("x.lock", ""), bar.state / "x.json"
        work = bar.home / "work here"
        work.mkdir()
        shown = bar.render("", gh=answers, args=["--ci-refresh", work, url, saved, lock])
        if lock.exists():
            return f"{label}: the lock stays behind"
        if not saved.exists() or json.loads(saved.read_text("utf-8")) != want:
            return f"{label}: saved {saved.read_text('utf-8') if saved.exists() else 'nothing'} instead of {want}"
        if shown.done["exit"] != 0 or shown.out:
            return f"{label}: exit {shown.done['exit']}, output {shown.out[:100]}"
        asked = [c["args"] for c in shown.calls]
        if asked != [["pr", "view", url, "--json", "state"], ["pr", "checks", url, "--json", "bucket"]]:
            return f"{label}: gh was asked {asked}"
        if any(Path(c["opts"]["cwd"]) != work or not c["opts"]["timeout"] or not c["opts"]["windowsHide"] for c in shown.calls):
            return f"{label}: gh runs in the wrong folder, visibly or without a time limit: {shown.calls}"


def ci_refresh_for_real(ctx):
    """Without any stand-in, a render starts the helper, returns at once, and the next render shows its answer"""
    if ctx.system == "windows":
        return None                                    # a fake gh.exe cannot be made from a script
    bar = Bar(ctx)
    tools = bar.home / "tools"
    tools.mkdir()
    gh = tools / "gh"
    gh.write_text("#!/bin/sh\nsleep 1\ncase \"$2\" in view) echo '{\"state\":\"OPEN\"}';; checks) echo '[{\"bucket\":\"pass\"},{\"bucket\":\"fail\"}]';; esac\n", encoding="utf-8")
    gh.chmod(0o755)
    env = {"HOME": str(bar.home), "PATH": f"{tools}{os.pathsep}{ctx.env['PATH']}"}
    payload = json.dumps({"workspace": {"current_dir": str(bar.home)}, "pr": {"number": 7, "url": "https://github.com/a/b/pull/7"}})
    # the lab ends what a finished program leaves behind, so the shell stays open until the helper is done
    script = 'node "$0" < payload.json > first.txt; date +%s > returned.txt; i=0; while ! ls .claude/dashboard-state/ci-7-*.json >/dev/null 2>&1 && [ $i -lt 100 ]; do sleep 0.1; i=$((i+1)); done; sleep 0.5; date +%s > done.txt; node "$0" < payload.json'
    (bar.home / "payload.json").write_text(payload, encoding="utf-8")
    done = ctx.run(["sh", "-c", script, bar.script], bar.home, 40, env=env)
    if "🚦" in (bar.home / "first.txt").read_text("utf-8"):
        return "the first render waited for gh"
    if int((bar.home / "done.txt").read_text()) - int((bar.home / "returned.txt").read_text()) < 1:
        return "the render waited until gh was finished"
    if "1/2" not in done["out"] or list(bar.state.glob("*.lock")):
        return f"after the helper ran the bar shows {done['out'][-300:]!r}, lock files {[p.name for p in bar.state.glob('*.lock')]}"


# --- git ----------------------------------------------------------------------------

def git_counts(ctx):
    """Line 2 counts staged, changed, new and conflicting files, stashes and commits ahead and behind"""
    bar, repo = Bar(ctx), ctx.folder("repo with space", git=True)
    def seen(folder=repo, now=NOW, extra=None):
        return bar.render({"workspace": {"current_dir": str(folder), **(extra or {})}}, now=now).about("git")
    if seen() != [f"{TIP}git+clean >> {{32}}✔{{39}}"]:
        return f"a clean repository shows {seen()}"
    for name in ("a", "b", "c", "d"):
        (repo / name).write_text("1\n", encoding="utf-8", newline="\n")
    git(ctx, repo, "add", "a", "b", "c")
    git(ctx, repo, "commit", "-q", "-m", "files")
    (repo / "a").write_text("2\n", encoding="utf-8", newline="\n")
    git(ctx, repo, "stash")
    (repo / "a").write_text("3\n", encoding="utf-8", newline="\n")
    git(ctx, repo, "stash")
    git(ctx, repo, "branch", "up", "HEAD~1")
    git(ctx, repo, "checkout", "-q", "up")
    (repo / "z").write_text("1\n", encoding="utf-8", newline="\n")
    git(ctx, repo, "add", "z")
    git(ctx, repo, "commit", "-q", "-m", "other side")
    git(ctx, repo, "commit", "-q", "--allow-empty", "-m", "other side again")
    git(ctx, repo, "checkout", "-q", "main")
    git(ctx, repo, "branch", "--set-upstream-to=up")
    (repo / "a").write_text("4\n", encoding="utf-8", newline="\n")
    git(ctx, repo, "add", "a")
    git(ctx, repo, "mv", "b", "b2")
    (repo / "a").write_text("5\n", encoding="utf-8", newline="\n")
    (repo / "c").write_text("5\n", encoding="utf-8", newline="\n")
    want = f"{TIP}git+ahead+1+behind+2+staged+2+modified+2+untracked+1+stash+2 >> {{32}}↑1{{39}} {{31}}↓2{{39}} {{32}}●2{{39}} {{33}}✚2{{39}} {{2}}…1{{22}} {{35}}⚑2{{39}}"
    got = seen(now=NOW + MINUTE)
    if got != [want]:
        return f"expected {want}, got {got}"
    with_branch = bar.render({"workspace": {"current_dir": str(repo), "git_worktree": "main"}}, now=NOW + MINUTE)
    if "⑂ main ↑1 ↓2 ●2 ✚2 …1 ⚑2" not in with_branch.plain:
        return f"the counts do not follow the branch: {with_branch.plain}"


def git_operations(ctx):
    """A merge, rebase, cherry-pick or bisect in progress is named in red, and conflicts are counted"""
    bar, repo = Bar(ctx), ctx.folder("repo", git=True)
    def change(text, message):
        (repo / "f").write_text(text, encoding="utf-8", newline="\n")
        git(ctx, repo, "add", "f")
        git(ctx, repo, "commit", "-q", "-m", message)
    change("0\n", "base")
    git(ctx, repo, "checkout", "-q", "-b", "side")
    change("side\n", "side")
    git(ctx, repo, "checkout", "-q", "main")
    change("main\n", "main")
    minute = 0
    for word, start, stop in (("MERGE", ["merge", "side"], ["merge", "--abort"]), ("REBASE", ["rebase", "side"], ["rebase", "--abort"]),
                              ("CHERRY-PICK", ["cherry-pick", "side"], ["cherry-pick", "--abort"]), ("BISECT", ["bisect", "start"], ["bisect", "reset"])):
        git(ctx, repo, *start)
        minute += 1
        got = bar.render({"workspace": {"current_dir": str(repo)}}, now=NOW + minute * MINUTE).about("git")
        git(ctx, repo, *stop)
        want = f"{TIP}git+{word}+in-progress >> {{31}}{word}{{39}}" if word == "BISECT" else f"{TIP}git+conflicts+1+{word}+in-progress >> {{31}}✖1{{39}} {{31}}{word}{{39}}"
        if got != [want]:
            return f"during {' '.join(start)} expected {want}, got {got}"
    if (repo / ".git" / "rebase-merge").exists():
        return None
    (repo / ".git" / "rebase-apply").mkdir()                       # what git am and older rebases leave
    if "REBASE" not in bar.render({"workspace": {"current_dir": str(repo)}}, now=NOW + HOUR).plain:
        return "a rebase in rebase-apply is not noticed"


def git_worktrees(ctx):
    """Inside a git worktree the counts are the worktree's own, and stashes of the whole repository are found"""
    bar, repo = Bar(ctx), ctx.folder("repo", git=True)
    (repo / "f").write_text("1\n", encoding="utf-8")
    git(ctx, repo, "add", "f")
    git(ctx, repo, "commit", "-q", "-m", "f")
    (repo / "f").write_text("2\n", encoding="utf-8")
    git(ctx, repo, "stash")
    tree = repo / ".claude" / "worktrees" / "my tree"
    git(ctx, repo, "worktree", "add", "-q", "-b", "feature/my-tree", str(tree))
    (tree / "new").write_text("x", encoding="utf-8")
    shown = bar.render({"workspace": {"current_dir": str(tree), "project_dir": str(repo)},
                        "worktree": {"path": str(tree), "branch": "feature/my-tree", "name": "my tree", "original_branch": "main", "original_cwd": str(repo)}}, platform=None)
    want = "⑂ f/my-tree …1 ⚑1   📂 my tree   [🌳]"
    if shown.plain.split("\n")[1:] != [want]:
        return f"expected '{want}', got {shown.plain.split(chr(10))[1:]}"
    if shown.links[-1][0] != file_url(repo, native(ctx)) or shown.links[-4][0] != file_url(tree, native(ctx)):
        return f"the links lead to {[u for u, _ in shown.links[-4:]]}"
    own = Path(git(ctx, tree, "rev-parse", "--absolute-git-dir"))
    (own / "MERGE_HEAD").write_text("0" * 40, encoding="utf-8")
    if "MERGE" not in bar.render({"workspace": {"current_dir": str(tree)}}, now=NOW + MINUTE).plain:
        return "a merge inside a worktree is not noticed"
    if "MERGE" in bar.render({"workspace": {"current_dir": str(repo)}}, now=NOW + MINUTE).plain:
        return "a merge in one worktree is shown in another"


def git_is_asked_rarely(ctx):
    """Git runs once per 15 seconds unless something was committed or staged, never takes locks, and failure keeps old counts"""
    bar, repo = Bar(ctx), ctx.folder("repo", git=True)
    payload = {"workspace": {"current_dir": str(repo)}}
    def asked(now):
        shown = bar.render(payload, now=now)
        return [c for c in shown.calls if c["cmd"] == "git"], shown
    calls, _ = asked(NOW)
    if len(calls) != 1 or "--no-optional-locks" not in calls[0]["args"] or not calls[0]["opts"]["timeout"]:
        return f"git is run as {calls}; it must be one call that takes no locks and has a time limit"
    (repo / "new").write_text("x", encoding="utf-8")
    calls, shown = asked(NOW + 14_000)
    if calls or "✔" not in shown.plain:
        return f"after 14 s git was asked again ({len(calls)} calls, bar {shown.plain})"
    calls, shown = asked(NOW + 15_500)
    if not calls or "…1" not in shown.plain:
        return f"a new file is still not counted after 15 s: {shown.plain}"
    git(ctx, repo, "add", "new")
    os.utime(repo / ".git" / "index", (1, 1))                      # certainly a different time, even on coarse clocks
    calls, shown = asked(NOW + 16_000)
    if not calls or "●1" not in shown.plain:
        return f"staging a file is not noticed at once: {shown.plain}"
    os.utime(repo / ".git" / "HEAD", (2, 2))
    if not asked(NOW + 16_500)[0]:
        return "a commit or checkout is not noticed at once"
    (repo / ".git" / "index").write_bytes(b"broken")
    shown = asked(NOW + 40_000)[1]
    if "●1" not in shown.plain:
        return f"when git fails the last counts are dropped: {shown.plain}"
    other = ctx.folder("repo", git=True)
    if "✔" not in bar.render({"workspace": {"current_dir": str(other)}}, now=NOW + 40_000).plain:
        return "two repositories share one saved answer"
    if bar.render({"workspace": {"current_dir": str(ctx.folder('no-repo'))}}).about("git"):
        return "a folder outside git shows git counts"


# --- line 3 -------------------------------------------------------------------------

def button_row(ctx):
    """The exported dashboard.json becomes a third line with its buttons, dividers and spacing"""
    row = [{"type": "button", "glyph": "A", "tooltip": "cache hot 4%\nleft é", "action": "claudectl://open/C:/Users/me"}, {"type": "flex"}, {"type": "divider"}, {"type": "divider", "glyph": "#"},
           {"type": "button", "glyph": "B", "tooltip": "tokens+today"}, {"type": "button", "glyph": "C", "action": "https://example.com"}, {"type": "button", "glyph": "D"},
           None, 5, {"type": "button"}, {"type": "strange", "glyph": "E"}, {"type": "button", "glyph": 7}]
    bar = Bar(ctx)
    (bar.home / ".claude").mkdir()
    file = bar.home / ".claude" / "dashboard.json"
    def third(value, **env):
        file.write_text(value if isinstance(value, str) else json.dumps(value), encoding="utf-8")
        shown = bar.render({"workspace": {"current_dir": "/w"}}, env=env)
        if len(shown.lines) < 2 or "📂 w" not in shown.plain:
            return "the first two lines are damaged"
        return (styled(re.sub(r"\x1b\]8;;[^\x1b]*\x1b\\", "", shown.lines[2])) if len(shown.lines) == 3 else None), shown.segments[-3:]
    text, links = third({"version": 1, "row": row})
    want = "{4;36}A{24;39}     {2}|{22} {2}#{22} {4;36}B{24;39} {4;36}C{24;39} D"
    if text != want:
        return f"the button row reads {text!r}, expected {want!r}"
    if links != [f"{TIP}cache+hot+4%25+left+/do/claudectl%3A%2F%2Fopen%2FC%3A%2FUsers%2Fme >> {{4;36}}A{{24;39}}", f"{TIP}tokens+today >> {{4;36}}B{{24;39}}", "https://example.com >> {4;36}C{24;39}"]:
        return f"the buttons lead to {links}"
    two = {"version": 1, "row": [{"type": "button", "glyph": "A"}, {"type": "flex"}, {"type": "button", "glyph": "B"}, {"type": "flex"}, {"type": "button", "glyph": "C"}]}
    for columns, gap in (("40", 16), ("3", 1), ("nonsense", 3), ("0", 3)):
        text, _ = third(two, COLUMNS=columns)
        if text != f"A {' ' * gap} B {' ' * gap} C":
            return f"with COLUMNS={columns} the row is {text!r}, expected gaps of {gap}"
    for broken in ("{nope", "", "null", "[]", {"version": 2, "row": row}, {"version": 1}, {"version": 1, "row": {}}, {"version": 1, "row": []}, {"version": 1, "row": [None, {"type": "button"}]}):
        if third(broken)[0] is not None:
            return f"an unusable dashboard.json ({str(broken)[:60]}) still gives a third line"
    other = bar.home / "other.json"
    other.write_text(json.dumps({"version": 1, "row": [{"type": "button", "glyph": "OTHER"}]}), encoding="utf-8")
    if third({"version": 1, "row": row}, DASHBOARD_JSON=str(other))[0] != "OTHER":
        return "DASHBOARD_JSON does not choose another file"


# --- odd input ------------------------------------------------------------------------

def odd_input_never_hides_the_bar(ctx):
    """Broken, empty or partial input still prints a line and ends without an error"""
    broken = ["", "{", "[1,2", "\x00\x01", "not json"]
    for text, shown in zip(broken, render_all(ctx, broken)):
        if shown.done["exit"] != 0 or shown.out.strip() != "status":
            return f"input {text!r}: exit {shown.done['exit']}, output {shown.out[:100]!r}, error {shown.done['err'][:200]}"
    payload = full_payload()
    cases = [("null", "null"), ("a list", "[]"), ("a number", "5"), ("empty", "{}")]
    for key, value in payload.items():
        cases.append((f"without {key}", json.dumps({k: v for k, v in payload.items() if k != key})))
        cases.append((f"{key} null", json.dumps({**payload, key: None})))
        if isinstance(value, dict):
            cases.append((f"{key} empty", json.dumps({**payload, key: {}})))
            cases.append((f"everything in {key} null", json.dumps({**payload, key: {k: None for k in value}})))
    for (label, _), shown in zip(cases, render_all(ctx, [c[1] for c in cases])):
        if shown.done["exit"] != 0 or shown.done["err"] or "14:32:07" not in shown.plain:
            return f"input with {label}: exit {shown.done['exit']}, output {shown.plain[:100]!r}, error {shown.done['err'][:200]}"
        if re.search(r"undefined|NaN|\[object|\bnull\b|Infinity", shown.out):
            return f"input with {label} shows a programming value: {re.findall(r'.{0,30}(?:undefined|NaN|.object|null|Infinity).{0,20}', shown.out)[:3]}"


def odd_characters(ctx):
    """Names with spaces, accents, emoji, percent signs or broken Unicode keep the bar whole and every link clickable"""
    odd = "a b\tc\né 日本 🙂 50% \"q\" <x> #1?&"
    payload = full_payload()
    payload.update(model={"id": "claude-opus-5", "display_name": odd}, version=odd, agent={"name": odd}, output_style={"name": odd.replace("\n", "")}, transcript_path=f"/t/{odd}/x y.jsonl")
    payload["workspace"].update(current_dir="/w/" + odd, added_dirs=[odd, "/" + "x" * 3000])
    payload["worktree"].update(path="/w/" + odd, original_branch="feature/" + odd)
    bar = Bar(ctx)
    (bar.home / ".claude.json").write_text(json.dumps({"oauthAccount": {"emailAddress": odd, "organizationName": odd}}), encoding="utf-8")
    shown = bar.render(payload)
    if len(shown.links) < 20:
        return f"only {len(shown.links)} links: {shown.plain[:200]}"
    for uri, _ in shown.links:
        if re.search(r"[^\x21-\x7e]", uri):
            return f"a link holds a space or a character outside plain ASCII, which kills it in VS Code: {uri[:200]!r}"
        if uri.startswith(TIP) and "/do/" not in uri and len(uri) > 1024:
            return f"a tooltip is {len(uri)} characters long; terminals show 1024"
        if re.search(r"%(?![0-9A-F]{2})", uri[:900]):
            return f"a bare percent sign in {uri[:200]}"
    if f"{TIP}agent+a+b+c++++50%25+\"q\"+<x>+#1?&" not in [u for u, _ in shown.links]:
        return f"the agent tooltip reads {shown.about('agent')}"
    want = "file:///w/a%20b%09c%0A%C3%A9%20%E6%97%A5%E6%9C%AC%20%F0%9F%99%82%2050%25%20%22q%22%20%3Cx%3E%20%231%3F%26"
    links = [u for u, _ in Bar(ctx).render(payload, platform="linux").links]
    if want not in links:
        return f"the folder link is not {want}"
    # half of a two-part character is legal in a Windows file name
    for half in ("\ud83d", "\ude42", "\ude42\ud83d"):
        text = Bar(ctx).render({"session_id": "x", "workspace": {"current_dir": f"/w/{half} b/c"}, "transcript_path": f"/t/{half}/x.jsonl"}, platform="linux")
        mark = "%EF%BF%BD" * len(half)
        if f"file:///w/{mark}%20b/c >> {{4;36}}📂 c{{24;39}}" not in text.segments or f"file:///t/{mark}/x.jsonl >> {{4;36}}📜{{24;39}}" not in text.segments:
            return f"a folder name with half a character ({ascii(half)}) gives {ascii(text.plain)[:200]} with links {[ascii(u) for u, _ in text.links[-4:]]}"
    good = Bar(ctx).render({"workspace": {"current_dir": "/w/🙂"}}, platform="linux")
    if "file:///w/%F0%9F%99%82" not in [u for u, _ in good.links]:
        return "an emoji in a folder name is damaged in the link"


def long_input_arrives_whole(ctx):
    """Input larger than one read, with characters that fall on the seam, is put together correctly"""
    name = "x" + "é日🙂" * 30000
    shown = Bar(ctx).render(json.dumps({"session_id": "s", "session_name": name}, ensure_ascii=False))
    if name not in shown.out:
        return f"a long session name comes out damaged ({len(shown.out)} characters, {shown.out.count(chr(0xFFFD))} replacement marks)"


def works_without_a_state_folder(ctx):
    """When its state folder cannot be written, or holds damaged files, the bar still renders"""
    bar = Bar(ctx)
    (bar.home / ".claude").write_text("a file where the folder should be", encoding="utf-8")
    payload = {**full_payload(), "transcript_path": str(bar.home / "none")}
    shown = bar.render(payload, spawn=True)
    if shown.done["exit"] != 0 or shown.done["err"] or len(shown.lines) != 2 or "🔗 PR #12" not in shown.plain or "14:32:07" not in shown.plain:
        return f"without a state folder: exit {shown.done['exit']}, {shown.plain[:200]!r}, {shown.done['err'][:200]}"
    repo = ctx.folder("repo", git=True)
    payload["workspace"]["current_dir"] = str(repo)
    for junk in ("", "{", "null", "5", "[]", '"x"', "{}"):
        other = Bar(ctx)
        for name in (SID + ".json", f"meta-{SID}.json", "account.json", f"git-{cache_key(str(repo))}.json", f"ci-12-{cache_key(str(repo))}.json"):
            other.save(name, junk)
        shown = other.render(payload)
        if shown.done["exit"] != 0 or "🔗 PR #12" not in shown.plain or "✔" not in shown.plain or "14:32:07" not in shown.plain:
            return f"state files holding {junk!r} damage the bar: {shown.plain[:300]!r}"


def leaves_nothing_behind(ctx):
    """Rendering writes only into its state folder and leaves project, transcript and settings alone"""
    bar, repo = Bar(ctx), ctx.folder("repo", git=True)
    talk = bar.home / "t.jsonl"
    talk.write_text("{}\n", encoding="utf-8")
    index = repo / ".git" / "index"
    git(ctx, repo, "add", "-A")
    before = {p: p.stat().st_mtime_ns for p in repo.rglob("*") if p.is_file()}
    payload = full_payload()
    payload["workspace"]["current_dir"], payload["transcript_path"] = str(repo), str(talk)
    bar.render(payload)
    after = {p: p.stat().st_mtime_ns for p in repo.rglob("*") if p.is_file()}
    if before != after:
        return f"files of the project changed: {[str(p.relative_to(repo)) for p in set(before) ^ set(after)] or index.name}"
    extra = [str(p.relative_to(bar.home)) for p in bar.home.rglob("*") if p.is_file() and bar.state not in p.parents and p.name not in ("preload.js", "t.jsonl", "calls-1", "tmp")]
    if extra or talk.read_text("utf-8") != "{}\n":
        return f"files outside the state folder: {extra}"
    if not list(bar.state.glob("git-*.json")) or not (bar.state / f"meta-{SID}.json").exists():
        return f"expected state files are missing: {sorted(p.name for p in bar.state.iterdir())}"


def renders_quickly(ctx):
    """A full render is fast enough for a line that is redrawn several times a second"""
    bar, repo = Bar(ctx), ctx.folder("repo", git=True)
    payload = full_payload()
    payload["workspace"]["current_dir"] = str(repo)
    bare = min(ctx.run(["node", "-e", "0"], bar.home)["ms"] for _ in range(4))
    best = min(bar.render(payload).done["ms"] for _ in range(4))
    if best - bare > (1500 if ctx.system == "windows" else 600):     # starting git is slow on Windows
        return f"a render takes {best} ms, of which Node itself needs {bare} ms"


# --- skills and documents ---------------------------------------------------------------

def skill(ctx, name):
    return (ctx.root / "skills" / name / "SKILL.md").read_text("utf-8")


def skills_are_offered(ctx):
    """Claude Code offers the three documented skills"""
    init = ctx.session([], ctx.folder())["init"] or {}
    offered = set(init.get("slash_commands") or []) | set(init.get("skills") or [])
    missing = {f"claude-tui-dashboard:{n}" for n in ("activate-dashboard", "deactivate-dashboard", "diagnose")} - offered
    if missing:
        return f"not offered: {sorted(missing)}"


def skills_name_real_things(ctx):
    """Skills name only files that ship, commands that exist, and tools they are allowed to use"""
    folders = {p.name for p in (ctx.root / "skills").iterdir()}
    for name in sorted(folders):
        text = skill(ctx, name)
        head = re.match(r"---\r?\n(.*?)\r?\n---\r?\n", text, re.S)
        if not head:
            return f"{name}: no settings block at the top"
        fields = dict(line.split(": ", 1) for line in head[1].splitlines() if ": " in line)
        if fields.get("name") != name or len(fields.get("description", "")) < 80 or len(fields["description"]) > 1024:
            return f"{name}: its name is {fields.get('name')} and its description has {len(fields.get('description', ''))} characters"
        if f"/claude-tui-dashboard:{name}" not in fields["description"]:
            return f"{name}: the description does not name its command"
        needed = {"Read", "Bash"} | (set() if name == "diagnose" else {"Write", "Edit"})
        if not needed <= set(re.split(r",\s*", fields.get("allowed-tools", ""))):
            return f"{name}: allowed tools are {fields.get('allowed-tools')}, but its steps need {sorted(needed)}"
        for path in re.findall(r"\$\{CLAUDE_PLUGIN_ROOT\}/([\w./-]+\w)", text):
            if not (ctx.root / path).is_file():
                return f"{name} names {path}, which is not in the plugin"
        for file in re.findall(r"claudectl[\w-]*\.(?:ps1|vbs)", text):
            if not (ctx.root / "statusline" / file).is_file():
                return f"{name} names {file}, which is not in the plugin"
        unknown = set(re.findall(r"/claude-tui-dashboard:([\w-]+)", text)) - folders
        if unknown:
            return f"{name} sends the reader to a command that does not exist: {sorted(unknown)}"
        old = re.search(r"cc-statusline|CC_STATUSLINE|claude-dashboard\b", text)
        if old:
            return f"{name} still uses the old name {old[0]}"
    text = skill(ctx, "activate-dashboard")
    if "/plugin marketplace add jagp/interface-layer" not in text or "/plugin install claude-tui-dashboard@interface-layer" not in text:
        return "activate-dashboard does not give the current install commands"


def activation_gives_a_working_bar(ctx):
    """Following the activate skill gives valid settings and a deployed script whose sample shows two lines"""
    text = skill(ctx, "activate-dashboard")
    blocks = [b for b in re.findall(r"```json\r?\n(.*?)```", text, re.S) if "statusLine" in b]
    if not blocks:
        return "the skill gives no settings to merge"
    home = ctx.folder("home of Jo Ann")
    (home / ".claude").mkdir()
    settings = json.loads(blocks[0].replace("<absolute home path>", home.as_posix()))
    line = settings.get("statusLine") or {}
    if set(settings) != {"statusLine"} or line.get("type") != "command" or line.get("command") != f'node "{home.as_posix()}/.claude/statusline.js"':
        return f"the settings to merge are {settings}"
    if not re.search(r"Copy `\$\{CLAUDE_PLUGIN_ROOT\}/statusline/statusline\.js` to\s+`~/\.claude/statusline\.js`", text):
        return "the skill does not say to copy the script to ~/.claude/statusline.js, which the setting runs"
    (home / ".claude" / "statusline.js").write_bytes((ctx.root / SCRIPT).read_bytes())
    sample = re.search(r"echo '(\{.*\})' \| node ~/\.claude/statusline\.js", text)
    if not sample:
        return "the skill has no sample to try"
    payload = sample[1].replace("'$HOME'", home.as_posix())
    json.loads(payload)
    env = {"HOME": str(home), "USERPROFILE": str(home), "CLAUDE_TUI_DASHBOARD_NO_SPAWN": "1"}
    if ctx.system == "windows":
        done = ctx.run(["node", home / ".claude" / "statusline.js"], home, stdin=payload, env=env)
    else:
        done = ctx.run(["sh", "-c", line["command"]], home, stdin=payload, env=env)
        typed = ctx.run(["bash", "-c", sample[0]], home, env={**env, "HOME": str(ctx.folder("plain"))})
        if typed["exit"] == 0:
            return "the sample reads a script outside ~/.claude"
        typed = ctx.run(["bash", "-c", sample[0].replace("'$HOME'", home.as_posix())], home, env=env)
        if typed["out"].count("\n") != 2:
            return f"the sample command as written prints {typed['out'][:200]!r} {typed['err'][:200]}"
    shown = Shown(done, [])
    if len(shown.lines) != 2 or "🥇●" not in shown.lines[0] or "80%" not in shown.lines[0] or "Σ 1545" not in shown.plain:
        return f"the sample renders as {shown.plain!r} {done['err'][:200]}"
    if len(re.findall(r"\x1b\]8;;[^\x1b]+\x1b", shown.lines[1])) < 2:
        return "the sample has fewer than two links on line 2"


def activation_can_be_undone(ctx):
    """Activate and deactivate agree on the backup files, and the first backup is never overwritten"""
    on, off = skill(ctx, "activate-dashboard"), skill(ctx, "deactivate-dashboard")
    for name in ("claude-tui-dashboard.prev-settings.json", "statusline.js.pre-claudectl.bak"):
        for label, text in (("activate", on), ("deactivate", off)):
            if name not in text:
                return f"the {label} skill does not know the backup {name}"
    flat_on, flat_off = " ".join(on.split()), " ".join(off.split())
    needed = [
        (flat_on, r"never overwrite an existing backup", "activating twice may overwrite the original settings backup"),
        (flat_on, r"statusline\.js\.pre-claudectl\.bak` does not, copy", "on Mac and Linux an existing script backup may be overwritten"),
        (flat_on, r"preserve all other keys", "activation no longer says to keep the other settings"),
        (flat_on, r"BEFORE copying the statusline", "the old script is no longer saved before the new one is copied"),
        (flat_on, r"must NOT be used here", "the skill no longer warns that settings.json does not expand the plugin path"),
        (flat_on, r"STOP without deploying", "activation outside an installed plugin is no longer refused"),
        (flat_on, r"\.claude/plugins/", "the skill no longer names the folder an installed plugin lives in"),
        (flat_on, r"two levels above", "the plugin folder is worked out wrongly from the skill folder"),
        (flat_on, r"do NOT deploy anything", "a config argument may deploy something"),
        (flat_on, r"Output ONLY the normalized JSON", "a config argument no longer only echoes the config"),
        (flat_on, r'"version": 1, "row": \[', "the config shape differs from what the script reads"),
        (flat_off, r"move it over `~/\.claude/statusline\.js`", "on Mac and Linux the old script is not put back"),
        (flat_off, r"set the `statusLine` key in `~/\.claude/settings\.json` back to that saved value, then delete the backup", "the saved setting is not put back, or its backup stays and blocks the next one"),
        (flat_off, r"[Rr]emove the `statusLine` key entirely", "without a backup the setting stays behind"),
        (flat_off, r"Preserve every other key", "deactivation no longer says to keep the other settings"),
        (flat_off, r"delete `~/\.claude/statusline\.js`", "without a backup the script stays behind")]
    for text, pattern, problem in needed:
        if not re.search(pattern, text):
            return problem
    if on.index("## Step 1") > on.index("## Step 2") or on.index("claudectl-register.ps1\"") > on.index("## Step 2"):
        return "the backup step comes after the new script is copied"
    dry = r'\$env:CLAUDECTL_DRYRUN=1; powershell -NoProfile -File "\$env:USERPROFILE\\\.claude\\claudectl-handler\.ps1" "claudectl://open/C:/Users"'
    if not re.search(dry, on) or not re.search(dry, skill(ctx, "diagnose")) or "action=open path=C:\\Users dir=True file=False" not in on:
        return "the harmless test of the Windows handler is no longer given correctly"


def diagnose_gives_the_right_settings(ctx):
    """The diagnose skill's VS Code settings are valid and open every gate it describes"""
    text = skill(ctx, "diagnose")
    block = next((b for b in re.findall(r"```json\r?\n(.*?)```", text, re.S) if "terminal.integrated" in b), None)
    if not block:
        return "the known-good settings are gone"
    settings = json.loads("{" + block + "}")
    schemes = settings.get("terminal.integrated.allowedLinkSchemes") or []
    if not {"file", "http", "https", "mailto", "vscode", "vscode-insiders", "claudectl"} <= set(schemes):
        return f"the allowed link schemes are {schemes}; the list replaces VS Code's own, so all are needed"
    if settings.get("terminal.integrated.env.windows") != {"FORCE_HYPERLINK": "1"} or settings.get("terminal.integrated.windowsUseConptyDll") is not False:
        return f"the settings are {settings}"
    if len(re.findall(r"^\| [1-5] \|", text, re.M)) != 5:
        return "the five gates are no longer all listed"
    if r"reg query HKCU\Software\Classes\claudectl" not in text or "defaults to true" not in text:
        return "the registry probe or the ConPTY default is described wrongly"


def documents_agree(ctx):
    """Version, install lines, glyph tables and variables in the documents match the plugin"""
    manifest = json.loads((ctx.root / ".claude-plugin" / "plugin.json").read_text("utf-8"))
    readme, changes, glyphs, code = ((ctx.root / p).read_text("utf-8") for p in ("README.md", "CHANGELOG.md", "docs/customizing-glyphs.md", SCRIPT))
    newest = re.search(r"^## (\d+\.\d+\.\d+)", changes, re.M)
    if manifest.get("name") != "claude-tui-dashboard" or not newest or manifest.get("version") != newest[1]:
        return f"plugin.json says {manifest.get('name')} {manifest.get('version')}, the changelog's newest version is {newest and newest[1]}"
    for line in ("/plugin marketplace add jagp/interface-layer", "/plugin install claude-tui-dashboard@interface-layer", "/claude-tui-dashboard:diagnose"):
        if line not in readme:
            return f"the README no longer gives '{line}'"
    block = re.search(r"```json\r?\n(.*?)```", readme, re.S)
    line = json.loads(block[1])["statusLine"] if block else {}
    if line.get("type") != "command" or not re.fullmatch(r'node ".+/\.claude/statusline\.js"', line.get("command", "")):
        return f"the README's manual setting is {line}"
    if re.search(r"cc-statusline|CC_STATUSLINE", readme):
        return "the README still uses names from before the rename, which are no longer read"
    for variable in set(re.findall(r"\bCLAUDE_TUI_DASHBOARD_\w+", readme)):
        if f"process.env.{variable}" not in code:
            return f"the README's variable {variable} is not read by the script"
    for path in re.findall(r"^((?:statusline|docs)/[\w./-]+\.\w+)", readme, re.M):
        if not (ctx.root / path).is_file():
            return f"the README lists {path}, which is not in the plugin"
    rows = {r[0].strip(): [c.strip() for c in r[1].split("|")] for r in re.findall(r"^\| (Effort|Model) +\| \*\*live\*\* +\|(.*)\|\s*$", glyphs, re.M)}
    if [c for c in rows.get("Effort", [])] != ["○", "◐", "●", "◉", "★", "·"] or rows.get("Model", [])[:4] != ["🥉", "🥈", "🥇", "🏆"]:
        return f"the glyph guide lists {rows} as in use"
    if "MODEL_ICON" not in code or "EFFORT_ICON" not in code:
        return "the names the glyph guide tells people to edit are gone from the script"


# --- Windows link handler, as text (every system) ------------------------------------------

def code_only(text, mark="#"):
    """A script without its comment lines and trailing comments."""
    return "\n".join(re.sub(rf"\s{mark} .*$", "", line) for line in text.splitlines() if not line.lstrip().startswith(mark))


def handler_text_keeps_its_guards(ctx):
    """The Windows link handler still holds every guard its comments promise"""
    code = code_only((ctx.root / "statusline" / "claudectl-handler.ps1").read_text("utf-8-sig"))
    def part(start, end):
        return code[code.index(start):code.index(end, code.index(start))] if start in code and end in code else ""
    path, opened, tip, copy = part("function ConvertTo-LocalPath", "function Invoke-Claudectl"), part("'open' {", "'tip' {"), part("'tip' {", "'copy' {"), part("'copy' {", "'spawn' {")
    spawn, end = part("'spawn' {", "default {"), code[code.rfind("try {"):]
    rules = [
        (path, r"-notmatch '\^\[A-Za-z\]:\\\\'\) \{ return \$null", "paths other than drive letters (such as \\\\server\\share) are let through"),
        (path, r"UnescapeDataString[\s\S]*-notmatch", "the path is checked before it is decoded"),
        (path, r"-match '\^\[A-Za-z\]:\$'\) \{ \$p \+= '\\' \}", "a bare drive such as C: no longer means its top folder"),
        (opened, r"if \(-not \$path\)[\s\S]*return 1[\s\S]*Test-Path -LiteralPath[\s\S]*if \(\$script:DryRun\)[\s\S]*return 0[\s\S]*Start-Process explorer\.exe", "open must refuse first, then look, then stop in a dry run, then start Explorer"),
        (opened, r"/select,`\"\$path`\"", "files are no longer revealed with /select"),
        (tip, r"LastIndexOf\('/do/'\)", "the action after the last /do/ is no longer taken"),
        (tip, r"Substring\(\$doIdx \+ 4\)", "the action is cut at the wrong place"),
        (tip, r"-notmatch '\^claudectl://\(open\|copy\|spawn\)/'", "tooltip actions are no longer limited to open, copy and spawn"),
        (tip, r"if \(Show-ClaudectlConfirm \$msg\) \{\s*return \(Invoke-Claudectl -Uri \$target -Depth \(\$Depth \+ 1\)\)", "a tooltip action runs without asking"),
        (copy, r"\$text\.Length -gt 4096", "copying is no longer limited to 4096 characters"), (copy, r"DryRun[\s\S]*Set-Clipboard -Value \$text", "a dry run may touch the clipboard"),
        (spawn, r"LastIndexOf\('/prompt/'\)", "the prompt is no longer taken after the last /prompt/"), (spawn, r"Substring\(\$pIdx \+ 8\)", "the prompt is cut at the wrong place"),
        (spawn, r"if \(-not \$dir\)[\s\S]*Test-Path -LiteralPath \$dir -PathType Container", "spawn looks at the disk before refusing network paths"),
        (spawn, r"-replace '\[\\x00-\\x1f\"\]'", "quotes and control characters stay in the prompt"),
        (spawn, r"if \(\$script:DryRun\)[\s\S]*if \(-not \(Show-ClaudectlConfirm [\s\S]*return 0[\s\S]*Start-Process", "a session can start in a dry run or without asking"),
        (spawn, r"-replace \"'\", \"''\"", "single quotes in the prompt are not doubled for PowerShell"),
        (code, r"if \(\$Depth -gt 1\) \{ return 1 \}", "actions may call each other without end"), (code, r"\^claudectl:/\{0,3\}\(\?<action>\[A-Za-z\]\+\)/\(\?<rest>\.\+\)\$", "link parsing changed"),
        (code, r"\[Console\]::Out\.WriteLine", "dry-run output no longer goes straight to the screen"), (code, r"function Write-InvocationLog \{[\s\S]*?if \(\$script:DryRun\) \{ return \}[\s\S]*?Substring\(0, 120\)", "the log is written in dry runs or without its length limit"),
        (code, r"-eq \[System\.Windows\.Forms\.DialogResult\]::Yes\)[\s\S]*?catch \{ return \$false \}", "a dialog that cannot be shown counts as yes"),
        (end, r"catch \{\s*\$code = 1\s*\}\s*exit \$code", "an unexpected error is no longer turned into exit code 1"), (code, r"\A\s*param\(\[Parameter\(Mandatory = \$true\)\]\[string\]\$Uri\)", "the link is no longer the script's first argument")]
    problems = [problem for text, pattern, problem in rules if not re.search(pattern, text)]
    if re.search(r"Invoke-Expression|\biex\b|Remove-Item|Set-Content|Out-File", code):
        problems.append("the handler can now delete, write or run something")
    return report(problems)


def installer_text_is_reversible(ctx):
    """The Windows installer and its counterpart agree: what one creates, the other removes"""
    folder = ctx.root / "statusline"
    raw_on, raw_off = ((folder / f"claudectl-{n}.ps1").read_text("utf-8-sig") for n in ("register", "unregister"))
    on, off, launcher = code_only(raw_on), code_only(raw_off), code_only((folder / "claudectl.vbs").read_text("utf-8-sig"), "'")
    copied = set(re.findall(r"Join-Path \$src '([^']+)'", on))
    if copied != {"claudectl-handler.ps1", "claudectl.vbs", "claudectl-unregister.ps1"} or not all((folder / f).is_file() for f in copied):
        return f"the installer copies {sorted(copied)}"
    if not all(f"'{f}'" in off for f in copied):
        return "the uninstaller leaves some of the copied files behind"
    keys = set(re.findall(r"'(HK\w+:[^']+)'", on))
    if keys != {r"HKCU:\Software\Classes\claudectl", r"HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\claudectl"} or keys != set(re.findall(r"'(HK\w+:[^']+)'", off)):
        return f"the installer writes the registry keys {sorted(keys)}, the uninstaller removes others"
    rules = [
        (on, r"New-Item -ItemType Directory -Force -Path \$dest[\s\S]*Copy-Item \(Join-Path", "files are copied before their folder is made"),
        (on, r"if \(\(Test-Path \$statusline\) -and -not \(Test-Path \$backup\)\) \{\s*Copy-Item \$statusline \$backup", "a second install overwrites the original backup"),
        (on, r"-Name 'URL Protocol' -Value ''", "Windows does not treat the key as a link type"), (on, r"'\"\{0\}\" \"\{1\}\" \"%1\"' -f \(Join-Path \$env:SystemRoot 'System32\\wscript\.exe'\), \$vbs", "the link command is not quoted or does not use wscript"),
        (on, r"\$key\\shell\\open\\command", "the link command is stored in the wrong place"), (on, r"DisplayName' -Value 'Claude Control Protocol \(claudectl\)'", "the Settings > Apps entry has another name than documented"),
        (on, r"UninstallString' -Value \('\"\{0\}\" -NoProfile -ExecutionPolicy Bypass -File \"\{1\}\"' -f [^\n]*claudectl-unregister\.ps1", "the Settings > Apps entry does not start the uninstaller"),
        (on, r"Publisher' -Value 'claude-tui-dashboard \(local\)'", "the publisher name is not the documented one"),
        (off, r"if \(Test-Path \$backup\) \{\s*Move-Item -Force \$backup \$statusline", "the old status line is not put back"), (off, r"if \(Test-Path \$key\) \{ Remove-Item -Recurse -Force \$key \}", "registry keys are not removed safely"),
        (launcher, r"Replace\(WScript\.Arguments\(0\), \"\"\"\", \"\"\)", "quotes in a link are not removed, so a link could add arguments"), (launcher, r"ShellExecute \"powershell\.exe\", args", "the launcher no longer passes the link on unchanged"),
        (launcher, r"GetParentFolderName\(WScript\.ScriptFullName\), \"claudectl-handler\.ps1\"", "the launcher does not find the handler beside it"), (launcher, r"-WindowStyle Hidden -File \"\"\" & handler & \"\"\" \"\"\" & uri & \"\"\"\"", "the launcher shows a window or does not quote its arguments"),
        (launcher, r"\"open\", 0\b", "the launcher flashes a window"), (launcher, r"Arguments\.Count > 0", "the launcher fails when started without a link")]
    for text in (raw_on, raw_off):
        if "statusline.js.pre-claudectl.bak" not in code_only(text) or "Join-Path $env:USERPROFILE '.claude'" not in text:
            return "installer and uninstaller do not agree on the folder or the backup's name"
    problems = [problem for text, pattern, problem in rules if not re.search(pattern, text)]
    if ".Run " in launcher or "WScript.Shell" in launcher:
        problems.append("the launcher uses Run, which damages links with %-codes")
    return report(problems)


def windows_scripts_survive_old_powershell(ctx):
    """Windows PowerShell 5.1 reads these scripts without a byte-order mark as ANSI, so special characters may stand only in comments"""
    for path in sorted((ctx.root / "statusline").glob("*.ps1")):
        data = path.read_bytes()
        if data.startswith(b"\xef\xbb\xbf"):
            continue
        for number, line in enumerate(code_only(data.decode("utf-8")).splitlines(), 1):
            if not line.isascii():
                return f"{path.name} has a special character in code: {line.strip()[:120]}"


# --- Windows link handler, for real (Windows only) --------------------------------------------

def dry_run(ctx, uri):
    return ctx.run([*POWERSHELL, ctx.root / "statusline" / "claudectl-handler.ps1", uri], ctx.home, 90, env={**OWN_MODULES, "CLAUDECTL_DRYRUN": "1"})


def handler_dry_run(ctx):
    """On Windows, each kind of link is accepted or refused as documented, tried without side effects"""
    if ctx.system != "windows":
        return None
    folder = ctx.folder("link target")
    (folder / "a b.txt").write_text("x", encoding="utf-8")
    where, uri = re.escape(str(folder)), str(folder).replace("\\", "/").replace(" ", "%20")
    coded = lambda text: quote(text, safe="")
    cases = [
        (f"claudectl://open/{uri}", 0, rf"^action=open path={where} dir=True file=False$"), (f"claudectl://open/{uri}/", 0, rf"^action=open path={where} dir=True file=False$"),
        (f"claudectl://open/{uri}/a%20b.txt", 0, rf"^action=open path={where}\\a b\.txt dir=False file=True$"), (f"claudectl:/open/{uri}", 0, "^action=open"),
        (f"claudectl://open/{uri.replace(':', '%3A', 1)}", 0, rf"^action=open path={where} dir=True"), ("claudectl://open/C:", 0, r"^action=open path=C:\\ dir=True"),
        ("claudectl://OPEN/C:/no-such-folder-lab", 0, r"^action=open path=C:\\no-such-folder-lab dir=False file=False$"),
        ("claudectl://open/%5C%5Cevil%5Cshare", 1, r"^rejected action=open"), ("claudectl://open//evil/share", 1, "^rejected action=open"), ("claudectl://open/relative/path", 1, "^rejected action=open"),
        ("claudectl://tip/cache+hot+4:12+left", 0, r"^action=tip tooltip=cache\+hot\+4:12\+left$"),
        (f"claudectl://tip/open+it/do/{coded('claudectl://open/' + uri)}", 0, r"^action=tip do=claudectl://open/[\s\S]*action=open path="),
        (f"claudectl://tip/a/do/b/do/{coded('claudectl://copy/hi')}", 0, r"^action=tip do=claudectl://copy/hi\s+action=copy chars=2$"),
        (f"claudectl://tip/x/do/{coded('claudectl://delete/C:/x')}", 1, "^rejected action=tip"), (f"claudectl://tip/x/do/{coded('https://evil.example')}", 1, "^rejected action=tip"),
        ("claudectl://copy/hello%20world", 0, "^action=copy chars=11$"), ("claudectl://copy/" + "a" * 4096, 0, "^action=copy chars=4096$"), ("claudectl://copy/" + "a" * 4097, 1, "^rejected action=copy reason=too-long chars=4097$"),
        (f"claudectl://spawn/{uri}", 0, rf"^action=spawn dir={where} prompt=\(none\) launcher=(wt|powershell)$"),
        (f"claudectl://spawn/{uri}/prompt/fix%20%22the%22%0Abug", 0, rf"^action=spawn dir={where} prompt=fix  the  bug launcher="),
        ("claudectl://spawn/C:/no-such-folder-lab", 1, "^rejected action=spawn reason=no-such-dir"), ("claudectl://spawn/%5C%5Cevil%5Cshare", 1, "^rejected action=spawn path="),
        ("claudectl://delete/C:/Windows", 1, "^rejected action=delete$"), ("claudectl://open", 1, "^rejected malformed"), ("https://evil.example/x", 1, "^rejected malformed")]
    with concurrent.futures.ThreadPoolExecutor(4) as pool:
        results = list(pool.map(lambda case: dry_run(ctx, case[0]), cases))
    problems = [f"{uri[:100]}: exit {done['exit']} (expected {code}), printed {done['out'].strip()[:200]!r} {done['err'][:150]}"
                for (uri, code, pattern), done in zip(cases, results) if done["exit"] != code or not re.search(pattern, done["out"].replace("\r", "").strip(), re.I)]
    if not problems and (Path(ctx.env["LOCALAPPDATA"]) / "claudectl" / "invocations.log").exists() and "dry" in ctx.home.name:
        problems.append("a dry run wrote to the log")
    return report(problems)


def installer_round_trip(ctx):
    """On Windows, installing the link handler twice and removing it brings back exactly what was there"""
    if ctx.system != "windows":
        return None
    home = ctx.folder("Jo Ann")
    claude, env = home / ".claude", {**OWN_MODULES, "USERPROFILE": str(home)}
    source = ctx.root / "statusline"
    key = r"HKCU\Software\Classes\claudectl"
    entry = r"HKCU\Software\Microsoft\Windows\CurrentVersion\Uninstall\claudectl"
    query = lambda name: ctx.run(["reg", "query", name, "/s"], home, env=env)
    files = ("claudectl-handler.ps1", "claudectl.vbs", "claudectl-unregister.ps1")
    try:
        first = ctx.run([*POWERSHELL, source / "claudectl-register.ps1"], home, 90, env=env)
        if first["exit"] != 0 or (first["err"].strip() and "CLIXML" not in first["err"]) or not claude.is_dir() or not all((claude / f).is_file() for f in files):
            return f"installing without a .claude folder: exit {first['exit']}, {first['err'][:300]}, folder made: {claude.is_dir()}"
        (claude / "statusline.js").write_text("old", encoding="utf-8")
        ctx.run([*POWERSHELL, source / "claudectl-register.ps1"], home, 90, env=env)
        (claude / "statusline.js").write_text("new", encoding="utf-8")
        ctx.run([*POWERSHELL, source / "claudectl-register.ps1"], home, 90, env=env)
        if (claude / "statusline.js.pre-claudectl.bak").read_text("utf-8") != "old":
            return "a second install overwrote the original backup"
        seen, apps = query(key)["out"], query(entry)["out"]
        if "URL Protocol" not in seen or f'wscript.exe" "{claude / "claudectl.vbs"}" "%1"'.lower() not in seen.lower():
            return f"the link is registered as {seen[-500:]}"
        if "Claude Control Protocol (claudectl)" not in apps or f'-File "{claude / "claudectl-unregister.ps1"}"'.lower() not in apps.lower():
            return f"the Settings > Apps entry is {apps[-500:]}"
        done = ctx.run([*POWERSHELL, claude / "claudectl-unregister.ps1"], home, 90, env=env)
        left = sorted(p.name for p in claude.iterdir())
        if done["exit"] != 0 or left != ["statusline.js"] or (claude / "statusline.js").read_text("utf-8") != "old":
            return f"after removing: exit {done['exit']}, files {left}, {done['err'][:200]}"
        if query(key)["exit"] == 0 or query(entry)["exit"] == 0:
            return "registry keys stay behind"
        again = ctx.run([*POWERSHELL, source / "claudectl-unregister.ps1"], home, 90, env=env)
        if again["exit"] != 0 or not (source / "claudectl-unregister.ps1").is_file():
            return f"removing twice fails: exit {again['exit']}, {again['err'][:200]}"
    finally:
        for name in (key, entry):
            ctx.run(["reg", "delete", name, "/f"], home, env=env)


def launcher_passes_links_on(ctx):
    """On Windows, the windowless launcher hands the link to the handler unchanged, without quotes"""
    if ctx.system != "windows":
        return None
    folder = ctx.folder("launcher here")
    (folder / "claudectl.vbs").write_bytes((ctx.root / "statusline" / "claudectl.vbs").read_bytes())
    (folder / "claudectl-handler.ps1").write_text("param([string]$Uri)\n[IO.File]::WriteAllText((Join-Path $PSScriptRoot 'part.txt'), $Uri)\n"
                                                  "Move-Item -Force (Join-Path $PSScriptRoot 'part.txt') (Join-Path $PSScriptRoot 'got.txt')\n", encoding="ascii")
    def sent(uri):
        ctx.run(["cscript", "//nologo", folder / "claudectl.vbs", uri], folder, env={**OWN_MODULES, "20b": "WRONG"})
        for _ in range(100):
            if (folder / "got.txt").exists():
                text = (folder / "got.txt").read_text("utf-8")
                (folder / "got.txt").unlink()
                return text
            time.sleep(0.2)
    if sent("claudectl://tip/plain") is None:
        return None                                # no desktop to start programs on; the text check still covers the launcher
    got = sent("claudectl://open/C:/a%20b/c%20d")
    if got != "claudectl://open/C:/a%20b/c%20d":
        return f"a link with %20 arrives as {got}"


CHECKS = [whole_bar_matches, model_and_effort, context_gauge, rate_windows, reset_times_use_local_time, token_count, cost_and_rate, session_clock, cache_countdown,
          huge_transcript_is_quick, million_context_warning, session_name_and_colour, changed_lines, mode_chips, account_chip, buddy, frozen_payload_clock, burn_rate,
          branch_names, links_open_the_right_place, line_two_always_has_links, pull_request_colours, ci_light, ci_refresh_schedule, ci_refresh_answer, ci_refresh_for_real,
          git_counts, git_operations, git_worktrees, git_is_asked_rarely, button_row, odd_input_never_hides_the_bar, odd_characters, long_input_arrives_whole,
          works_without_a_state_folder, leaves_nothing_behind, renders_quickly, skills_are_offered, skills_name_real_things, activation_gives_a_working_bar,
          activation_can_be_undone, diagnose_gives_the_right_settings, documents_agree, handler_text_keeps_its_guards, installer_text_is_reversible,
          windows_scripts_survive_old_powershell, handler_dry_run, installer_round_trip, launcher_passes_links_on]

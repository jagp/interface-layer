"""Run a plugin's own test suites at the listed commit. Reported beside the lab's
result, never mixed into it: these tests are the author's, not the lab's."""
import json
import os
import shutil
import sys
from pathlib import Path

import fake_model
from run_plugin import NOT_ON_UNIX, clean_env, run, tail

SUITES = Path(__file__).with_name("own_tests.json")


def run_suites(spec, home, folder=None):
    """Results of each suite; folder is a ready checkout (default: clone the source)."""
    suites = json.loads(SUITES.read_text("utf-8")).get(spec["name"], [])
    if not suites:
        return []
    home = Path(home).resolve()
    home.mkdir(parents=True, exist_ok=True)
    server, url = fake_model.serve(fake_model.Script([]))
    env = clean_env(home, url)
    for key, value in (("user.email", "lab@example.invalid"), ("user.name", "Lab"), ("init.defaultBranch", "main")):
        run(["git", "config", "--global", key, value], home, env, 30)
    if folder is None:
        folder, source = home / "source", spec["source"]
        for command in (["init", "-q", str(folder)], ["-C", str(folder), "fetch", "-q", "--depth", "1", source["url"], source["sha"]],
                        ["-C", str(folder), "checkout", "-q", "FETCH_HEAD"]):
            done = run(["git", *command], home, env, 180)
            if done["exit"]:
                return [{"suite": "fetch", "exit": done["exit"], "out": tail(done["err"])}]
    results = []
    for suite in suites:
        command = list(suite)
        if command[0] == "python":
            command[0] = sys.executable
        if not shutil.which(command[0], path=env["PATH"]) or os.name != "nt" and command[0] in NOT_ON_UNIX:
            results.append({"suite": " ".join(suite), "exit": None, "out": f"{command[0]} is not on this system"})
            continue
        done = run(command, folder, env, 900)
        results.append({"suite": " ".join(suite), "exit": done["exit"], "timed_out": done["timed_out"], "ms": done["ms"], "out": (done["out"] + done["err"])[-6000:]})
    server.shutdown()
    return results

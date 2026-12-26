"""Tell the owner about stuck releases, with one GitHub issue per plugin.

Runs last in pipeline.yml. pipeline.py and bump_pins.py leave what they found
in STUCK_FILE (catalog.stuck / catalog.clear), one JSON line each. Here, for
each plugin named there:
  stuck, no open issue     open one, assigned to the owner (GitHub mails them)
  stuck, for a new reason  add a comment to the open issue
  stuck, same reason       say nothing again
  clear                    close the open issue
A plugin nobody looked at this run (still waiting, or another plugin's run)
is not in the file, so its issue is left alone. When the job failed before
pipeline.py said anything at all, that gets an issue too. Exit code 1 when GitHub
refused one of these; the others still go out, and the next run tries again.
"""
import json
import os
import subprocess
import sys

import catalog

TITLE = "Release stuck: {}"
FOOTER = "\n\nThe release pipeline opened this and closes it once the release goes through."


def findings(path):
    """{plugin: [reasons]}, from the lines of STUCK_FILE; no reasons means clear."""
    found = {}
    if os.path.exists(path):
        with open(path, encoding="utf-8") as handle:
            for entry in map(json.loads, handle):
                found.setdefault(entry["plugin"], []).extend([entry["stuck"]] if entry.get("stuck") else [])
    return found


def run_link():
    server, repo, run = (os.environ.get(name) for name in ("GITHUB_SERVER_URL", "GITHUB_REPOSITORY", "GITHUB_RUN_ID"))
    return f"\n\n[The run that found it]({server}/{repo}/actions/runs/{run})" if run else ""


def update(issue, title, reasons):
    """Bring one plugin's issue (None when none is open) in line with <reasons>."""
    text = "\n\n".join(dict.fromkeys(reasons))
    if not reasons:
        if issue:
            catalog.run("gh", "issue", "close", str(issue["number"]), "--comment", "Nothing is in the way any more.")
            catalog.report(f"closed the issue: {title}")
    elif not issue:
        owner = os.environ.get("GITHUB_REPOSITORY_OWNER")
        catalog.run("gh", "issue", "create", "--title", title, "--body", text + run_link() + FOOTER,
                    *(["--assignee", owner] if owner else []))
        catalog.report(f"opened an issue: {title}")
    else:
        said = [issue["body"], *(c["body"] if isinstance(c, dict) else c for c in issue["comments"])]
        if not said[-1].replace("\r\n", "\n").startswith(text):
            catalog.run("gh", "issue", "comment", str(issue["number"]), "--body", text + run_link())


def main():
    found = findings(os.environ.get("STUCK_FILE", ""))
    if not found and os.environ.get("JOB_STATUS") == "failure":
        found = {"every plugin": ["the pipeline failed before it could look at any plugin"]}
    if not found:
        return 0
    listed = json.loads(catalog.run("gh", "issue", "list", "--state", "open", "--limit", "100",
                                    "--json", "number,title,body,comments,author"))
    # Only the pipeline's own: anyone can open an issue with the same title.
    issues = {issue["title"]: issue for issue in listed if issue.get("author", {}).get("is_bot", True)}
    failed = False
    for plugin, reasons in found.items():
        title = TITLE.format(plugin)
        try:
            update(issues.get(title), title, reasons)
        except subprocess.SubprocessError as error:
            catalog.report(f"could not update the issue {title!r}: {(getattr(error, 'stderr', '') or str(error)).strip()[-300:]}")
            failed = True
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())

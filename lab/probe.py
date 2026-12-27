"""Time PowerShell start-up under different conditions on this machine. A diagnosis tool for
the lab itself: edit CASES, push, read the build log. Runs no plugin code."""
import os
import shutil
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import run_plugin

SCRIPT = r"""
$t=[Diagnostics.Stopwatch]::StartNew(); function lap($n){ Write-Output ("    {0,6} ms  {1}" -f $t.ElapsedMilliseconds,$n) }
$p=Join-Path $PSScriptRoot 'x'; lap 'Join-Path'
$o='{"a":1}' | ConvertFrom-Json; lap 'ConvertFrom-Json'
$q=Test-Path -LiteralPath $p; lap 'Test-Path'
$d=Get-Date -Format 'yy'; lap 'Get-Date'
Add-Content -LiteralPath ($p+'.txt') -Encoding ASCII -Value 'x'; lap 'Add-Content'
lap ("PSModulePath=" + $env:PSModulePath)
"""


def main():
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        home = Path(folder).resolve() / "home"
        home.mkdir()
        env = run_plugin.clean_env(home, "http://127.0.0.1:9")
        script = home / "t.ps1"
        script.write_text(SCRIPT, encoding="ascii")
        file = ["-NoProfile", "-ExecutionPolicy", "Bypass", "-File"]
        bash = shutil.which("bash")
        git_bash = r"C:\Program Files\Git\bin\bash.exe"
        line = f'powershell {" ".join(file)} "{script.as_posix()}"'
        real = dict(os.environ)
        no_path = {k: v for k, v in env.items() if k != "PSMODULEPATH"}
        cases = [("direct, lab settings", ["powershell", *file, str(script)], env), ("direct again", ["powershell", *file, str(script)], env),
                 ("Git Bash, lab settings", [git_bash, "-c", line], env), ("Git Bash, no PSModulePath", [git_bash, "-c", line], no_path),
                 ("Git Bash, machine settings", [git_bash, "-c", line], real), ("Git Bash, lab + real LOCALAPPDATA", [git_bash, "-c", line], {**env, "LOCALAPPDATA": real.get("LOCALAPPDATA", "")}),
                 ("Git Bash, lab + real USERPROFILE", [git_bash, "-c", line], {**env, "USERPROFILE": real.get("USERPROFILE", ""), "HOME": real.get("USERPROFILE", "")}),
                 ("Git Bash, lab + all machine variables", [git_bash, "-c", line], {**real, **env})]
        print("bash on PATH:", bash)
        for name, command, use in cases:
            done = run_plugin.run(command, home, use, 90)
            print(f"{done['ms']:6} ms  exit {done['exit']}  {name}\n{done['out'].rstrip()}{done['err'][-300:]}", flush=True)


if __name__ == "__main__":
    main()

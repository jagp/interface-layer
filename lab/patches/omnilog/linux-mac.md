# Make omnilog log on Mac and Linux

**What broke.** On Mac and Linux every hook ended with exit code 127 (`powershell: not found`) and nothing was logged.

**Cause.** All five hook commands call `powershell`, which exists only on Windows.

**Fix.** Outside Windows the hooks now run a Perl port of the three scripts, with the same format, sanitising, cost and scope rules. Perl because macOS and the common Linux distributions include it; Node and Python can both be missing beside a native Claude Code install. Without Perl the hook exits 0 and leaves one note in the log folder.

Windows still runs the same PowerShell command. Git Bash skips the added first line; PowerShell reads it as a comment.

**Tested.**

- Claude Code on Linux and Mac: every hook failed before, all succeed now. On Windows (PowerShell 5.1) all hooks still succeed.
- 477 inputs compared with the PowerShell scripts under PowerShell 7. The remaining differences are odd input (a blank payload, a one-line transcript) and the default global log, which now goes to `~/.claude/omnilog.md` as the README says.
- New `tests/unix-hooks.sh`; `plugin-manifest.ps1` extended.

**Upkeep.** A rule changed in a `.ps1` file must also be changed in `omnilog.pl`.

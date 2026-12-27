# Release the branch at session end on Windows

**What broke.** On Windows, a worktree still holds its branch after the session ends, so another git program can't check it out. The README promises the opposite.

**Cause.** The session-end hook shows the desktop alert first and lets go of the branch second. Claude Code stops a session-end hook after about 1.5 seconds. The Windows alert starts PowerShell, which can take longer, so the hook is stopped before it reaches the second step.

**Fix.** Let go of the branch first, then show the alert. A slow alert can now only cost the alert.

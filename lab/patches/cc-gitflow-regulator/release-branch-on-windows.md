# Release the branch at session end on Windows

**What broke.** On Windows, a worktree still holds its branch after the session ends, so another git program can't check it out. The README promises the opposite.

It happens on a busy machine, not every time.

**Cause.** The session-end hook shows the desktop alert first and lets go of the branch second. Claude Code stops a session-end hook after about 1.5 seconds. The Windows alert starts PowerShell, which can take longer, so the hook is stopped before it reaches the second step.

**Fix.** Let go of the branch first, then show the alert. A slow alert can now only cost the alert.

**Tested.** Real Claude Code sessions on Windows, several at once: the released version left the branch held in 8 of 16, the fixed version in 0 of 16. One at a time, both passed 10 of 10. All 71 behaviour checks pass on Windows and Linux with the fix.

**Version.** Written against 1.4.0, which has the same order as 1.3.0. The counts above are from 1.3.0.

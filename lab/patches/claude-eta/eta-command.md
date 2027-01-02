# Make /eta run again

**What broke.** `/eta` and all its subcommands stop with `CLAUDE_PLUGIN_ROOT is not set`. Seen on Windows, Mac and Linux with Claude Code 2.1.358. The hooks are not affected.

**Cause.** In a command file, Claude Code fills in the exact text `${CLAUDE_PLUGIN_ROOT}`. It does not set a shell variable of that name. `commands/eta.md` uses `${CLAUDE_PLUGIN_ROOT:?...}`, which is not filled in, so the shell finds the variable empty and stops.

**Fix.** Use the plain `${CLAUDE_PLUGIN_ROOT}`. A small test in `plugin-package.test.js` keeps it that way.

**Tested.** On fresh Windows, Mac and Linux machines with Claude Code 2.1.358, twice on each:

- `/claude-eta:eta` failed before and runs now. The hooks still succeed.
- `tests/plugin-package.test.js`: all 5 tests pass, including the new one.

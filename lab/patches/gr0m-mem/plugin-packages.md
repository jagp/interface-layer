# Make the plugin install work without a separate pip install

**What broke.** After the README's plugin install, the memory server does not start and the Stop and PreCompact hooks fail: `No module named gr0m_mem`. Seen on Windows, Mac and Linux.

**Cause.** Claude Code copies the plugin but installs no Python packages. The server and hooks expect `gr0m_mem` in the user's `python3`.

**Fix.** The server now starts through `scripts/plugin_launch.py`. On first start it creates an environment in the plugin's data folder and installs the plugin there. The hooks use the same environment. If `gr0m-mem` is already installed with pip, that copy is used.

The patch also drops the limit to Python below 3.14, which stops the install where `python3` is newer, as with Homebrew. The README says that limit is about the `semantic` branch only.

**Limits.** Needs Python 3.10+ with `venv`, and a network connection once. If the first start takes too long, reconnect in `/mcp`.

**Rebase.** Written against 0.1.0. Version 0.1.1 changed the hook scripts, but has the same fault.

**Tested.** On fresh Windows, Mac and Linux machines with Claude Code 2.1.358:

- The server and both hooks failed before. Now the server connects on the first start and on later ones, and both hooks succeed.
- The plugin's own 73 tests pass on Python 3.12, 3.14 and 3.15.
- The first start took 24 seconds on Windows, close to the 30 seconds Claude Code allows.

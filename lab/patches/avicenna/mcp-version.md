# Make the server start again

**What broke.** The avicenna tool server stops at once: `No module named 'mcp.server.fastmcp'`. Seen on Linux and Windows with a fresh install.

**Cause.** `pyproject.toml` asks for any version of `mcp`. Version 2 renamed `FastMCP`, which `mcp_server.py` imports. New installs now get version 2; older ones may still have version 1 and keep working.

**Fix.** Ask for `mcp` below version 2. Moving to the version 2 names can come later.

**Tested.** Pending.

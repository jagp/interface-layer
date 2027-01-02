# Make the server start again

**What broke.** The avicenna tool server stops at once: `No module named 'mcp.server.fastmcp'`. Seen on Windows, Mac and Linux with a fresh install.

**Cause.** `pyproject.toml` asks for any version of `mcp`. Version 2 renamed `FastMCP`, which `mcp_server.py` imports. New installs now get version 2; older ones may still have version 1 and keep working.

**Fix.** Ask for `mcp` below version 2. Moving to the version 2 names can come later.

The server command now also names Python 3.12. Without it `uvx` uses the newest Python it finds, even 3.14 or 3.15, although the project allows only 3.11 and 3.12.

**Tested.** On fresh Windows, Mac and Linux machines with Claude Code 2.1.358:

- The server stopped with this error before. It connects now.
- The first start downloads many packages: 11 seconds on Linux, 29 on Mac, and over the 30 that Claude Code allows on Windows. There it connected on the next start, in 4 seconds.
- Not tested: search quality, or anything that needs a model key.

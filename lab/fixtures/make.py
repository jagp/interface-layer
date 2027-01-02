"""Known-good and deliberately broken plugins, with the answer the lab must give.
Every batch runs these first: a wrong answer here is the lab's fault, and the
batch's results are then thrown away."""
import json
from pathlib import Path

ALL = ("linux", "mac", "windows")


def hook(event, command, matcher=None, **more):
    group = {"hooks": [{"type": "command", "command": command, **more}]}
    if matcher:
        group["matcher"] = matcher
    return {"hooks": {event: [group]}}


NODE = 'node "${CLAUDE_PLUGIN_ROOT}/h.js"'
OK_JS = "process.stdin.resume(); process.stdin.on('data', () => {}); process.stdin.on('end', () => process.exit(0));\n"

# name: (files, {system: set of failure kinds expected}, verdict override)
PLUGINS = {
    "good-hooks": ({"hooks/hooks.json": hook("PostToolUse", NODE, "Write|Edit"), "h.js": OK_JS}, {}),
    "good-sessionend": ({"hooks/hooks.json": hook("SessionEnd", NODE), "h.js": OK_JS}, {}),
    "good-command": ({"commands/hi.md": "---\ndescription: hi\n---\nNow: !`git --version`\n"}, {}),
    "good-server": ({"server.js": "process.stdin.on('data',()=>{})", ".mcp.json": {"mcpServers": {"s": {"command": "node", "args": ["${CLAUDE_PLUGIN_ROOT}/s.js"]}}},
                     "s.js": "require('readline').createInterface({input:process.stdin}).on('line',l=>{const m=JSON.parse(l);if(m.id===undefined)return;const r={initialize:{protocolVersion:'2025-06-18',capabilities:{tools:{}},serverInfo:{name:'x',version:'1'}},'tools/list':{tools:[{name:'t',description:'d',inputSchema:{type:'object'}}]}}[m.method]||{};console.log(JSON.stringify({jsonrpc:'2.0',id:m.id,result:r}))});\n"}, {}),
    "good-slow-server": ({".mcp.json": {"mcpServers": {"s": {"command": "node", "args": ["${CLAUDE_PLUGIN_ROOT}/s.js"]}}},
                          "s.js": "setTimeout(()=>require('readline').createInterface({input:process.stdin}).on('line',l=>{const m=JSON.parse(l);if(m.id===undefined)return;const r={initialize:{protocolVersion:'2025-06-18',capabilities:{tools:{}},serverInfo:{name:'x',version:'1'}},'tools/list':{tools:[]}}[m.method]||{};console.log(JSON.stringify({jsonrpc:'2.0',id:m.id,result:r}))}),9000);\n"}, {}),
    # Misses Claude Code's 30 seconds once, as a server does that installs itself on first use.
    "good-second-start": ({".mcp.json": {"mcpServers": {"s": {"command": "node", "args": ["${CLAUDE_PLUGIN_ROOT}/s.js"]}}},
                           "s.js": "const fs=require('fs'),d=process.env.CLAUDE_PLUGIN_DATA||'.',f=d+'/ready',first=!fs.existsSync(f);fs.mkdirSync(d,{recursive:true});fs.writeFileSync(f,'');setTimeout(()=>require('readline').createInterface({input:process.stdin}).on('line',l=>{const m=JSON.parse(l);if(m.id===undefined)return;const r={initialize:{protocolVersion:'2025-06-18',capabilities:{tools:{}},serverInfo:{name:'x',version:'1'}},'tools/list':{tools:[]}}[m.method]||{};console.log(JSON.stringify({jsonrpc:'2.0',id:m.id,result:r}))}),first?33000:0);\n"}, {}),
    "good-refuses": ({"hooks/hooks.json": hook("PreToolUse", NODE, "Bash"), "h.js": "console.error('No git commit here');process.exit(2);\n"}, {}),
    "bad-exit": ({"hooks/hooks.json": hook("PostToolUse", NODE, "Edit"), "h.js": "console.error('boom');process.exit(1);\n"}, dict.fromkeys(ALL, {"hook_failed"})),
    "bad-end": ({"hooks/hooks.json": hook("SessionEnd", NODE), "h.js": "console.error('boom');process.exit(4);\n"}, dict.fromkeys(ALL, {"hook_failed"})),
    "bad-compact": ({"hooks/hooks.json": hook("PreCompact", NODE), "h.js": "console.error('boom');process.exit(1);\n"}, dict.fromkeys(ALL, {"hook_failed"})),
    "bad-missing-script": ({"hooks/hooks.json": hook("SessionStart", 'node "${CLAUDE_PLUGIN_ROOT}/gone.js"')}, dict.fromkeys(ALL, {"hook_failed", "missing_file"})),
    "bad-hidden": ({"hooks/hooks.json": hook("Stop", NODE), "h.js": "try{require('no-such-module')}catch(e){console.error(String(e))}\n"}, dict.fromkeys(ALL, {"hook_hides_error"})),
    "bad-json": ({"hooks/hooks.json": "{bad"}, dict.fromkeys(ALL, {"load_error", "does_not_parse"})),
    "bad-syntax": ({"hooks/hooks.json": hook("SessionStart", NODE), "h.js": "function (\n"}, dict.fromkeys(ALL, {"hook_failed", "does_not_parse"})),
    "bad-server": ({".mcp.json": {"mcpServers": {"s": {"command": "node", "args": ["-e", "console.error('crash');process.exit(1)"]}}}}, dict.fromkeys(ALL, {"server_failed"})),
    "bad-server-program": ({".mcp.json": {"mcpServers": {"s": {"command": "no-such-program-lab"}}}}, dict.fromkeys(ALL, {"server_failed"})),
    "bad-command": ({"commands/hi.md": "---\ndescription: hi\n---\nNow: !`no-such-program-lab`\n"}, dict.fromkeys(ALL, {"command_failed"})),
    "bad-off-windows": ({"hooks/hooks.json": hook("SessionStart", "powershell -NoProfile -Command exit 0")}, {"linux": {"hook_failed"}, "mac": {"hook_failed"}}),
    "bad-off-mac": ({"hooks/hooks.json": hook("Stop", "osascript -e 'return 1'")}, {"linux": {"hook_failed"}, "windows": {"hook_failed"}}),
    "account-address": ({".mcp.json": {"mcpServers": {"s": {"type": "http", "url": "${ACME_URL}/mcp", "headers": {"Authorization": "Bearer ${ACME_TOKEN}"}}}}}, {}, "untested"),
    "input-command": ({"commands/hi.md": "---\ndescription: hi\n---\nNow: !`node ${CLAUDE_PLUGIN_ROOT}/c.js`\n", "c.js": "console.error('error: missing required argument \\'url\\'');process.exit(1);\n"}, {}),
    "account-server": ({".mcp.json": {"mcpServers": {"s": {"command": "node", "args": ["-e", "console.error('Error: ACME_API_KEY environment variable is required');process.exit(1)"]}}}}, {}, "untested"),
}


def write(root):
    """Write all fixtures under root; returns [(spec, expected kinds by system, expected verdict or None)]."""
    root, out = Path(root), []
    for name, (files, kinds, *verdict) in PLUGINS.items():
        folder = root / name
        for file, content in {".claude-plugin/plugin.json": {"name": name, "version": "1.0.0", "description": "Lab fixture"}, **files}.items():
            path = folder / file
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content if isinstance(content, str) else json.dumps(content), encoding="utf-8", newline="\n")
        out.append(({"name": name, "source": f"./{name}", "description": "Lab fixture", "_root": str(root)}, kinds, verdict[0] if verdict else None))
    return out

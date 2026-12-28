"""A fake Claude API on localhost that replays a fixed script.

The lab runs the real Claude Code against this server, so hooks, tool servers
and mods start exactly as they do for a user, with no account, key or cost. The
server never "thinks": it looks at how many tool results the conversation
already holds and answers with the next step of the script. Standard library only.
"""
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

MAIN_MARK = "LAB-MAIN"              # prompt text that starts the scripted session; others get "Done."
SUBAGENT_MARK = "LAB-SUBAGENT"      # prompt text that identifies a subagent's conversation


def tool_results(messages):
    return sum(1 for m in messages if isinstance(m.get("content"), list)
               for block in m["content"] if block.get("type") == "tool_result")


def first_text(messages):
    for message in messages:
        if message.get("role") == "user":
            return json.dumps(message.get("content"))
    return ""


class Script:
    """The main conversation's steps, the subagent's steps, and a record of requests."""

    def __init__(self, steps, subagent_steps=()):
        self.steps, self.subagent_steps = list(steps), list(subagent_steps)
        self.requests, self.lock = [], threading.Lock()
        self.before_first = None            # called once, before the first scripted answer

    def answer(self, body):
        """Return ('text', str) or ('tool', name, input) for one request."""
        messages = body.get("messages", [])
        tools = [t.get("name") for t in body.get("tools") or []]
        opening = first_text(messages)
        is_main = MAIN_MARK in opening
        is_subagent = SUBAGENT_MARK in opening and not is_main
        with self.lock:
            self.requests.append({"tools": tools, "subagent": is_subagent, "messages": len(messages)})
        if is_main and self.before_first:
            ready, self.before_first = self.before_first, None
            ready()
        if not tools:                       # titles, summaries, compaction
            return ("text", "<summary>Lab session.</summary>")
        steps = [s for s in (self.steps if is_main else self.subagent_steps if is_subagent else []) if s[0] in tools]
        done = tool_results(messages)
        if done < len(steps):
            return ("tool", *steps[done])
        return ("text", "Done.")


def events(answer, model, ident):
    """The server-sent events of one streamed answer."""
    usage = {"input_tokens": 10, "output_tokens": 5, "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0}
    yield "message_start", {"message": {"id": f"msg_lab{ident}", "type": "message", "role": "assistant", "model": model,
                                        "content": [], "stop_reason": None, "stop_sequence": None, "usage": usage}}
    if answer[0] == "text":
        yield "content_block_start", {"index": 0, "content_block": {"type": "text", "text": ""}}
        yield "content_block_delta", {"index": 0, "delta": {"type": "text_delta", "text": answer[1]}}
        stop = "end_turn"
    else:
        yield "content_block_start", {"index": 0, "content_block": {"type": "tool_use", "id": f"toolu_lab{ident}", "name": answer[1], "input": {}}}
        yield "content_block_delta", {"index": 0, "delta": {"type": "input_json_delta", "partial_json": json.dumps(answer[2])}}
        stop = "tool_use"
    yield "content_block_stop", {"index": 0}
    yield "message_delta", {"delta": {"stop_reason": stop, "stop_sequence": None}, "usage": {"output_tokens": 5}}
    yield "message_stop", {}


def serve(script):
    """Start the server on a free port; returns (server, base_url)."""
    counter = iter(range(1, 10 ** 9))

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *_):
            pass

        def reply(self, payload, kind="application/json", status=200):
            self.send_response(status)
            self.send_header("content-type", kind)
            self.send_header("content-length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def do_GET(self):
            self.reply(b"{}")

        do_HEAD = do_GET

        def do_POST(self):
            raw = self.rfile.read(int(self.headers.get("content-length") or 0))
            try:
                body = json.loads(raw or b"{}")
            except ValueError:
                return self.reply(b'{"error":"bad json"}', status=400)
            if "count_tokens" in self.path:
                return self.reply(b'{"input_tokens": 10}')
            if "/messages" not in self.path:
                return self.reply(b"{}")
            answer, ident = script.answer(body), next(counter)
            model = body.get("model", "lab")
            if body.get("stream"):
                out = "".join(f"event: {n}\ndata: {json.dumps({'type': n, **d})}\n\n" for n, d in events(answer, model, ident))
                return self.reply(out.encode(), "text/event-stream")
            content = ({"type": "text", "text": answer[1]} if answer[0] == "text" else
                       {"type": "tool_use", "id": f"toolu_lab{ident}", "name": answer[1], "input": answer[2]})
            self.reply(json.dumps({"id": f"msg_lab{ident}", "type": "message", "role": "assistant", "model": model,
                                   "content": [content], "stop_reason": "end_turn" if answer[0] == "text" else "tool_use",
                                   "stop_sequence": None, "usage": {"input_tokens": 10, "output_tokens": 5}}).encode())

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.handle_error = lambda *_: None           # Claude Code drops idle connections when it ends
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_address[1]}"

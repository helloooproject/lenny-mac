#!/usr/bin/env python3
"""approve-mcp: how Claude Code asks YOU before a risky step (deleting files, pushing code).

Claude Code runs under Lenny with no Terminal, so it can't show its own "Allow?" prompt. Lenny starts it with
--permission-prompt-tool mcp__lenny_approve__ask, and Claude Code calls this tiny MCP server instead. It hands the
request to Lenny's server, which puts an Allow / Don't allow card on his window and says he needs your OK, then
waits for your click. No answer in 10 minutes = not allowed.

Plain JSON-RPC over stdin/stdout (the MCP stdio transport), no dependencies. Env: LENNY_PORT, LENNY_TOKEN, LENNY_WHO.
"""

import json
import os
import sys
import urllib.request

PORT = os.environ.get("LENNY_PORT", "8181")
TOKEN = os.environ.get("LENNY_TOKEN", "")
WHO = os.environ.get("LENNY_WHO", "")
WAIT = 600  # seconds to wait for a click


def send(o):
    sys.stdout.write(json.dumps(o) + "\n")
    sys.stdout.flush()


def ask(a):
    """Lenny's answer: {"allow": bool, "message": str}. Anything going wrong = not allowed."""
    body = json.dumps({"who": WHO, "tool_name": a.get("tool_name"), "input": a.get("input") or {}}).encode()
    req = urllib.request.Request(
        f"http://127.0.0.1:{PORT}/api/approve/ask",
        data=body,
        headers={"X-Lenny-Token": TOKEN, "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=WAIT + 30) as r:
            return json.loads(r.read() or b"{}")
    except Exception as e:  # server gone, timed out
        return {"allow": False, "message": f"Couldn't reach Lenny to ask ({e.__class__.__name__}), so it wasn't run."}


TOOL = {
    "name": "ask",
    "description": "Ask the person to allow or refuse one tool call. Claude Code calls this itself.",
    "inputSchema": {
        "type": "object",
        "properties": {"tool_name": {"type": "string"}, "input": {"type": "object"}, "tool_use_id": {"type": "string"}},
        "required": ["tool_name", "input"],
    },
}

for line in sys.stdin:
    try:
        m = json.loads(line)
    except ValueError:
        continue
    i, meth = m.get("id"), m.get("method")
    if meth == "initialize":
        v = (m.get("params") or {}).get("protocolVersion", "2024-11-05")
        send(
            {
                "jsonrpc": "2.0",
                "id": i,
                "result": {
                    "protocolVersion": v,
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "lenny_approve", "version": "1"},
                },
            }
        )
    elif meth == "tools/list":
        send({"jsonrpc": "2.0", "id": i, "result": {"tools": [TOOL]}})
    elif meth == "tools/call":
        a = (m.get("params") or {}).get("arguments") or {}
        r = ask(a)
        out = (
            {"behavior": "allow", "updatedInput": a.get("input") or {}}
            if r.get("allow")
            else {
                "behavior": "deny",
                "message": r.get("message") or "They said no. Don't retry it; ask them what to do instead.",
            }
        )
        send({"jsonrpc": "2.0", "id": i, "result": {"content": [{"type": "text", "text": json.dumps(out)}]}})
    elif i is not None:  # ping and anything else that wants an answer
        send({"jsonrpc": "2.0", "id": i, "result": {}})

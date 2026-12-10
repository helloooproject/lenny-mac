#!/usr/bin/env python3
"""Live view of Lenny's brain, for Terminal (Menu > Terminal). Read-only: it follows the conversation he's
using right now, what you said, what he said and every step he takes, and switches when he changes thread.
Ctrl-C closes it. To type to that conversation yourself: claude --resume <id> --fork-session (a copy)."""

import json
import pathlib
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parent.parent
BRAIN = ROOT / ".claude-brain.json"
PROJECTS = pathlib.Path.home() / ".claude" / "projects"
DIM, YEL, OFF = "\033[2m", "\033[33m", "\033[0m"


def current():
    try:
        t = json.loads(BRAIN.read_text())
    except (OSError, ValueError):
        return None, None
    key = t.get("active")
    return key, (t.get("sessions") or {}).get(key)


def find(sid):
    hits = list(PROJECTS.glob(f"*/{sid}.jsonl")) if sid else []
    return hits[0] if hits else None


def step(name, inp):
    inp = inp if isinstance(inp, dict) else {}
    if name == "Bash":
        return inp.get("description") or (inp.get("command") or "").splitlines()[0][:100]
    for k in ("file_path", "url", "query", "pattern", "prompt"):
        if inp.get(k):
            v = str(inp[k])
            return f"{name}: {pathlib.Path(v).name if k == 'file_path' else v[:100]}"
    return name


def show(line):
    try:
        e = json.loads(line)
    except ValueError:
        return
    msg = e.get("message") or {}
    content = msg.get("content")
    if e.get("type") == "user":
        if isinstance(content, str) and content.strip():
            print(f"\n{YEL}You:{OFF} {content.strip()[:600]}", flush=True)
        return
    if e.get("type") != "assistant" or not isinstance(content, list):
        return
    for c in content:
        if c.get("type") == "text" and c.get("text", "").strip():
            print(f"{c['text'].strip()}", flush=True)
        elif c.get("type") == "tool_use":
            print(f"{DIM}  › {step(c.get('name', ''), c.get('input'))}{OFF}", flush=True)


def main():
    sid, f, fh = None, None, None
    print(f"{DIM}Watching Lenny live. Ctrl-C to close.{OFF}", flush=True)
    while True:
        key, now = current()
        if now != sid or (f is None and now):
            nf = find(now)
            if nf:
                sid, f = now, nf
                if fh:
                    fh.close()
                fh = open(f, encoding="utf-8", errors="replace")  # noqa: SIM115 (followed for as long as the thread is live)
                name = "general" if key == "general" else pathlib.Path(str(key)).name
                print(f"\n{DIM}── thread: {name} ({sid}) ──{OFF}", flush=True)
                lines = fh.readlines()
                for ln in lines[-60:]:  # a little history, then live
                    show(ln)
        if fh:
            for ln in fh.readlines():
                show(ln)
        time.sleep(0.7)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(0)

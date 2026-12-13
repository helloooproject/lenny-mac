#!/usr/bin/env python3
"""Live view of Lenny's brain, for Terminal (Menu > Terminal). Read-only: it follows the conversation he's
using right now, what you said, what he said and every step he takes, and switches when he changes thread.
Ctrl-C closes it. To type to that conversation yourself: claude --resume <id> --fork-session (a copy)."""

import builtins
import json
import pathlib
import random
import sys
import time
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parent.parent
BRAIN = ROOT / ".claude-brain.json"
PROJECTS = pathlib.Path.home() / ".claude" / "projects"
DIM, YEL, OFF = "\033[2m", "\033[33m", "\033[0m"
RED, WHITE, ORANGE = "\033[31m", "\033[97m", "\033[38;5;173m"


SPIN = "·✢✳✶✻✽✻✶✳✢"
MULL = [
    "Percolating",
    "Noodling",
    "Cogitating",
    "Ruminating",
    "Combobulating",
    "Simmering",
    "Marinating",
    "Mulling",
    "Brewing",
    "Churning",
    "Pondering",
    "Reticulating",
    "Synthesizing",
    "Musing",
    "Finagling",
    "Schlepping",
    "Puttering",
    "Conjuring",
]
_spin = {"on": False}


def print(*a, **k):  # every line clears the spinner first, so it always sits last, like Claude Code's
    if _spin["on"]:
        sys.stdout.write("\r\033[K")
        _spin["on"] = False
    builtins.print(*a, **k)


def busy():
    """Is his brain mid-turn? (the same /api/working the app polls)"""
    try:
        req = urllib.request.Request("http://127.0.0.1:8181/api/working", data=b"{}", method="POST")
        with urllib.request.urlopen(req, timeout=1) as r:
            b = json.loads(r.read()).get("brain") or {}
        return b.get("secs", 0) if b.get("busy") else None
    except Exception:
        return None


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
    """Claude Code's own way of writing a tool call: Bash(Check the site loads), Read(app.js)."""
    inp = inp if isinstance(inp, dict) else {}
    if name == "Bash":
        return f"Bash({inp.get('description') or (inp.get('command') or '').splitlines()[0][:100]})"
    for k in ("file_path", "url", "query", "pattern", "prompt", "description"):
        if inp.get(k):
            v = str(inp[k])
            return f"{name}({pathlib.Path(v).name if k == 'file_path' else v[:100]})"
    return name


def out_lines(c, n=4):
    """A tool's output, the way the terminal shows it: its first few lines under a ⎿."""
    body = c.get("content")
    if isinstance(body, list):
        body = "\n".join(x.get("text", "") for x in body if isinstance(x, dict) and x.get("type") == "text")
    lines = [ln.rstrip() for ln in str(body or "").splitlines() if ln.strip()]
    if not lines:
        return
    col = RED if c.get("is_error") else DIM
    for k, ln in enumerate(lines[:n]):
        print(f"{col}  {'⎿' if k == 0 else ' '}  {ln[:160]}{OFF}", flush=True)
    if len(lines) > n:
        print(f"{DIM}     … +{len(lines) - n} lines{OFF}", flush=True)


def show(line):
    try:
        e = json.loads(line)
    except ValueError:
        return
    msg = e.get("message") or {}
    content = msg.get("content")
    if e.get("type") == "user":
        if isinstance(content, str) and content.strip():
            print(f"\n{YEL}> {content.strip()[:600]}{OFF}\n", flush=True)
        elif isinstance(content, list):
            for c in content:
                if isinstance(c, dict) and c.get("type") == "tool_result":
                    out_lines(c)
        return
    if e.get("type") != "assistant" or not isinstance(content, list):
        return
    for c in content:
        if c.get("type") == "text" and c.get("text", "").strip():
            print(f"{WHITE}⏺{OFF} {c['text'].strip()}", flush=True)
        elif c.get("type") == "thinking" and c.get("thinking", "").strip():
            print(f"{DIM}✻ {' '.join(c['thinking'].split())[:200]}{OFF}", flush=True)
        elif c.get("type") == "tool_use":
            print(f"{ORANGE}⏺{OFF} {step(c.get('name', ''), c.get('input'))}", flush=True)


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
                for ln in lines[-120:]:  # a little history, then live
                    show(ln)
        if fh:
            for ln in fh.readlines():
                show(ln)
        secs = busy()
        for i in range(6):  # the spinner turns while the next lines are fetched
            if secs is None:
                break
            if i == 0 and random.random() < 0.15:
                _spin["word"] = random.choice(MULL)
            w = _spin.setdefault("word", random.choice(MULL))
            sys.stdout.write(f"\r\033[K{ORANGE}{SPIN[_spin.setdefault('i', 0) % len(SPIN)]} {w}… ({secs}s){OFF}")
            sys.stdout.flush()
            _spin["i"] += 1
            _spin["on"] = True
            time.sleep(0.12)
        else:
            continue
        if _spin["on"]:
            sys.stdout.write("\r\033[K")
            sys.stdout.flush()
            _spin["on"] = False
        time.sleep(0.7)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(0)

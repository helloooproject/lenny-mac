#!/bin/sh
# Switch Lenny's live thread: tools/thread.sh "<project folder>" | new | general. Applies from his next turn.
python3 - "${1:-general}" <<'PY'
import json, os, sys, urllib.request
port = os.environ.get("LENNY_PORT", "8181")   # set by server.py for everything it starts
r = json.load(urllib.request.urlopen(urllib.request.Request(f"http://127.0.0.1:{port}/api/thread",
    json.dumps({"project": sys.argv[1]}).encode(),
    headers={"X-Lenny-Token": os.environ.get("LENNY_TOKEN", "")}), timeout=10))
print(r.get("error") or f"next turn: {r['active']} ({'resuming its thread' if r['resuming'] else 'new thread'})")
PY

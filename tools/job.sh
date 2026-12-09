#!/bin/sh
# Lenny's brain hands work to a background worker (server.py start_job), so the conversation never waits on it.
#   tools/job.sh [--force] "<complete self-contained task>" ["<project folder>"]
# A project folder means the job edits/deploys there: it takes that project's lock (server.py, cache/locks/), or is
# refused while another job holds it.
# --force takes it anyway (only when the user says so).
FORCE=false; [ "$1" = "--force" ] && { FORCE=true; shift; }
python3 - "$1" "${2:-}" "$FORCE" <<'PY'
import json, os, sys, urllib.request
body = json.dumps({"task": sys.argv[1], "project": sys.argv[2], "force": sys.argv[3] == "true"}).encode()
port = os.environ.get("LENNY_PORT", "8181")   # set by server.py for everything it starts, with LENNY_TOKEN
r = json.load(urllib.request.urlopen(urllib.request.Request(f"http://127.0.0.1:{port}/api/job", body,
    headers={"X-Lenny-Token": os.environ.get("LENNY_TOKEN", "")}), timeout=10))
if r.get("refused"):
    print("NOT STARTED:", r["refused"])
elif r.get("started"):
    print(f"started job #{r['started']} ({r['status']}). Running now: {r.get('running') or 'just this'}")
else:
    print("error:", r)
PY

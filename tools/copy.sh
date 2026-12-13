#!/bin/sh
# Hand them something to paste: tools/copy.sh "<short label>" with the text on stdin, e.g.
#   tools/copy.sh "The install command" <<'EOF'
#   git clone ...
#   EOF
# It goes on their clipboard and shows on Lenny's window in a card with a Copy button.
LENNY_COPY_TEXT="$(cat)" python3 -c '
import json, os, sys, urllib.request
port = os.environ.get("LENNY_PORT", "8181")   # set by server.py for everything it starts
body = json.dumps({"label": sys.argv[1], "text": os.environ.get("LENNY_COPY_TEXT", "")}).encode()
r = json.load(urllib.request.urlopen(urllib.request.Request(f"http://127.0.0.1:{port}/api/copy", body,
    headers={"X-Lenny-Token": os.environ.get("LENNY_TOKEN", "")}), timeout=10))
print(r.get("error") or "copied, and showing on his window")
' "${1:-}"

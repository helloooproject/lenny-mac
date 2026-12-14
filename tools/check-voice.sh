#!/bin/sh
# Is the ElevenLabs key in .env working? Prints "works" or what's wrong. Never prints the key.
cd "$(dirname "$0")/.." || exit 1
python3 - <<'PY'
import json, re, urllib.request, urllib.error
try:
    env = open(".env").read()
except OSError:
    print("no .env yet"); raise SystemExit
m = re.search(r"^ELEVENLABS_API_KEY=(.*)$", env, re.M)
k = (m.group(1).strip().strip('"\'') if m else "")
if not k or k == "your-elevenlabs-key":
    print("no key in .env yet (it still has the placeholder)"); raise SystemExit
if not re.fullmatch(r"[A-Za-z0-9_\-]{20,}", k):
    print("the key line has extra characters in it (stray letters or spaces): paste just the key"); raise SystemExit
req = urllib.request.Request("https://api.elevenlabs.io/v1/text-to-speech/JBFqnCBsd6RMkjVDRZzb?output_format=mp3_22050_32",
    data=json.dumps({"text": "ok", "model_id": "eleven_flash_v2_5"}).encode(),
    headers={"xi-api-key": k, "content-type": "application/json"}, method="POST")
try:
    urllib.request.urlopen(req, timeout=20).read(64); print("works")
except urllib.error.HTTPError as e:
    b = e.read().decode(errors="replace")
    if "permission" in b: print("the key works but is missing the Text to Speech permission: edit it on elevenlabs.io/app/settings/api-keys and turn that on")
    elif e.code in (401, 403): print("ElevenLabs doesn't accept this key: make a new one at elevenlabs.io/app/settings/api-keys")
    elif e.code == 402 or "quota" in b: print("the ElevenLabs account is out of credits")
    else: print(f"ElevenLabs said {e.code}")
except Exception as e:
    print(f"couldn't reach ElevenLabs ({type(e).__name__})")
PY

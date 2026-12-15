#!/usr/bin/env python3
"""Lenny's little server. Zero dependencies.

  python3 server.py          ->  http://localhost:8181   (PORT=... for another port)

It serves the page, runs his brain (Claude Code, `claude -p`), his ears (tools/hear-local, Apple's on-device
speech recognition) and his voice (the Mac's own voices, or ElevenLabs if ELEVENLABS_API_KEY is in the
environment or in a gitignored .env line). The key stays here; the page never sees it.

Routes (all local to this Mac):
  GET  /api/voice      which voice he's using, and whether better free Mac voices are installed
  GET  /api/say        his line as mp3 (Mac voice: free; ElevenLabs voice: paid, ~100 credits)
  GET  /api/config     his character (prompt.md), for the Mission editor
  GET  /api/music      the songs in music/ (your own files; the repo ships none)
  POST /api/prompt     save an edited prompt.md
  POST /api/hear       one clip of your speech -> text (Mac speech; ElevenLabs Scribe only as a paid fallback)
  POST /api/hear-live  the same, streamed while you talk
  POST /api/claude     one turn with his brain; streams {"working": true} then {"reply": ...}
  POST /api/crew       the open companions: list / add / edit / switch / remove
  POST /api/thread     switch the live thread (tools/thread.sh)
  POST /api/job        start a background worker (tools/job.sh)
  POST /api/jobs       finished jobs not reported yet;  POST /api/working  what's running, for the badge
  POST /api/stop       stop his current turn and every job;  POST /api/quit  the app is closing
  POST /api/log        append one line to today's transcript in sessions/
"""

import contextlib
import json
import os
import pathlib
import queue
import re
import shlex
import signal
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

ROOT = pathlib.Path(__file__).resolve().parent
try:
    __version__ = (ROOT / "VERSION").read_text().strip()
except OSError:
    __version__ = "0.0.0"
PORT = int(os.environ.get("PORT", 8181))

# Started from Finder/Dock (Lenny.app), the server gets launchd's bare PATH, which lacks the usual homes of the
# `claude` CLI (~/.local/bin) and Homebrew (ffmpeg). Add them so the brain and the voice can start.
_home = pathlib.Path.home()
os.environ["PATH"] = os.pathsep.join(
    [
        str(_home / ".local" / "bin"),
        str(_home / ".claude" / "local"),
        "/opt/homebrew/bin",
        "/usr/local/bin",
        os.environ.get("PATH") or "/usr/bin:/bin:/usr/sbin:/sbin",
    ]
)
BRAIN_ERR = ROOT / "brain.err.log"  # the brain process's stderr, and any turn that failed


def _append(p, **k):
    """Append to a private file: logs and transcripts are created owner-only (0600), never world-readable."""
    return open(p, "a", opener=lambda path, flags: os.open(path, flags, 0o600), **k)


# Shared secret for the routes only Lenny's own tools call (tools/job.sh, tools/thread.sh). They inherit it from
# the environment of the processes this server starts; a web page or another program on this Mac doesn't have it.
TOKEN = os.urandom(24).hex()
# Claude Code asking before a risky step (deleting files): tools/approve-mcp.py posts here, his window
# shows Allow / Don't allow, and the request waits for the click. id -> {id, who, tool, input, at, ev, allow}
_approvals = {}
_approvals_lock = threading.Lock()
APPROVE_WAIT = 600  # seconds before an unanswered request counts as "not allowed"
# what Claude Code must ask about first (anything else runs without asking, as before)
ASK_FIRST = ["Bash(rm:*)"]  # git push runs without asking, like Claude Code in Terminal; prod deploys he asks out loud


def spotify_web(q):
    """Spotify in the browser: its search for q in your Spotify tab (or a new one), then play on the top result.
    The click needs Chrome's View > Developer > Allow JavaScript from Apple Events; without it the search is up."""
    url = "https://open.spotify.com/search/" + urllib.parse.quote(q)
    b = _front_browser() or ""
    if b and b != "Safari":
        r = subprocess.run(
            [
                "osascript",
                "-e",
                "on run argv",
                "-e",
                f'tell application "{b}"',
                "-e",
                "repeat with w in windows",
                "-e",
                "repeat with i from 1 to (count of tabs of w)",
                "-e",
                'if URL of tab i of w contains "open.spotify.com" then',
                "-e",
                "set URL of tab i of w to (item 1 of argv)",
                "-e",
                "set active tab index of w to i",
                "-e",
                "set index of w to 1",
                "-e",
                'return "found"',
                "-e",
                "end if",
                "-e",
                "end repeat",
                "-e",
                "end repeat",
                "-e",
                "end tell",
                "-e",
                'return ""',
                "-e",
                "end run",
                url,
            ],
            capture_output=True,
            text=True,
            timeout=10,
        )
        if r.stdout.strip() != "found":
            subprocess.run(["open", url], timeout=10)
        js = (  # the top result's play: the <button> itself (its wrapper div shares the test id and ignores clicks)
            "var b=[...document.querySelectorAll('main button[data-testid=play-button]')].find(x=>!x.closest('nav,aside'));"
            "b&&b.click();String(!!b)"
        )
        for _ in range(16):  # the results take a moment to draw
            time.sleep(0.4)
            r = subprocess.run(
                [
                    "osascript",
                    "-e",
                    "on run argv",
                    "-e",
                    f'tell application "{b}" to execute active tab of front window javascript (item 1 of argv)',
                    "-e",
                    "end run",
                    js,
                ],
                capture_output=True,
                text=True,
                timeout=10,
            )
            if r.stdout.strip() == "true":
                return {"ok": True, "name": q, "where": "spotify-played"}
            if r.returncode != 0:  # JavaScript from Apple Events is off: the search is up, they press play
                break
        return {"ok": True, "name": q, "where": "spotify"}
    subprocess.run(["open", url], timeout=10)
    return {"ok": True, "name": q, "where": "spotify"}


def spotify_tab_open():
    b = _front_browser() or ""
    if not b or b == "Safari":
        return False
    r = _osa(f'tell application "{b}" to return (count of (tabs of windows whose URL contains "open.spotify.com"))')
    return any(c.isdigit() and c != "0" for c in r.stdout)


def temp_cleanup(cmd):
    """True when every `rm` in this command only deletes its own scratch files in the temp folder (/tmp/x.scpt):
    cleaning up after itself isn't the deleting we ask about. Globs, `..`, folders outside temp: ask as usual."""
    tmp = ("/tmp/", "/private/tmp/", "/var/folders/", tempfile.gettempdir().rstrip("/") + "/")
    seen = False
    cmd = re.sub(
        r"<<-?\s*'?\"?(\w+)'?\"?[^\n]*\n.*?\n\s*\1\s*(?=\n|$)", "", cmd or "", flags=re.S
    )  # heredoc bodies are file text, not commands
    for seg in re.split(r"[;&|\n]+", cmd):
        if not re.match(r"\s*rm\s", seg):
            continue
        try:
            w = shlex.split(seg)
        except ValueError:
            return False
        seen = True
        files = [x for x in w[1:] if not x.startswith("-")]
        if not files or any(
            not x.startswith(tmp)
            or ".." in x
            or re.search(r"[*?\[]", x)
            or x.rstrip("/") in [t.rstrip("/") for t in tmp]
            for x in files
        ):
            return False
    return seen


def approve_args(key):
    """The flags that send Claude Code's "may I?" to his window instead of refusing outright."""
    cfg = {
        "mcpServers": {
            "lenny_approve": {
                "command": sys.executable,
                "args": [str(ROOT / "tools" / "approve-mcp.py")],
                "env": {"LENNY_PORT": str(PORT), "LENNY_TOKEN": TOKEN, "LENNY_WHO": key or ""},
            }
        }
    }
    return [
        "--mcp-config",
        json.dumps(cfg),
        "--permission-prompt-tool",
        "mcp__lenny_approve__ask",
        "--settings",
        json.dumps({"permissions": {"ask": ASK_FIRST}}),
    ]


# something for them to paste (tools/copy.sh): on their clipboard and in a card on his window. {id, label, text, at}
_copy = {}


def pbcopy(text):
    subprocess.run(["pbcopy"], input=text.encode(), timeout=5, check=False)


MAX_BODY = 25 * 1024 * 1024  # the biggest request body accepted (a long recorded clip is ~2 MB)


# ---------- reflexes: short plain commands done right here, no Claude (the page decides what matches) ----------
APP_DIRS = [
    "/Applications",
    "/Applications/Utilities",
    "/System/Applications",
    "/System/Applications/Utilities",
    "/System/Library/CoreServices",  # Finder
    str(_home / "Applications"),
]


# what people say -> the app's real name (also what `open -a` gets when the app lives somewhere unusual)
APP_ALIASES = {
    # design, video, 3D, audio
    "ps": "Photoshop",
    "ae": "After Effects",
    "lr": "Lightroom",
    "ai": "Illustrator",
    "id": "InDesign",
    "pr": "Premiere Pro",
    "xd": "Adobe XD",
    "acrobat": "Acrobat",
    "acrobatreader": "Acrobat Reader",
    "substancepainter": "Substance 3D Painter",
    "substancedesigner": "Substance 3D Designer",
    "substancestager": "Substance 3D Stager",
    "substancesampler": "Substance 3D Sampler",
    "finalcut": "Final Cut Pro",
    "fcp": "Final Cut Pro",
    "fcpx": "Final Cut Pro",
    "logic": "Logic Pro",
    "resolve": "DaVinci Resolve",
    "davinci": "DaVinci Resolve",
    "captureone": "Capture One",
    "c4d": "Cinema 4D",
    "cinema": "Cinema 4D",
    "zbrush": "ZBrush",
    "unity": "Unity Hub",
    "unreal": "Epic Games Launcher",
    "unrealengine": "Epic Games Launcher",
    "ableton": "Ableton Live",
    "protools": "Pro Tools",
    "garageband": "GarageBand",
    "imovie": "iMovie",
    "screenstudio": "Screen Studio",
    "cleanshot": "CleanShot X",
    "pixelmator": "Pixelmator Pro",
    "affinityphoto": "Affinity Photo 2",
    "affinitydesigner": "Affinity Designer 2",
    "affinitypublisher": "Affinity Publisher 2",
    "colorui": "ColorUI",
    "iconjar": "IconJar",
    "rightfont": "RightFont",
    "fontbase": "FontBase",
    "photos": "Photos",
    "preview": "Preview",
    "quicktime": "QuickTime Player",
    "keynote": "Keynote",
    # developer
    "vscode": "Visual Studio Code",
    "code": "Visual Studio Code",
    "visualstudio": "Visual Studio Code",
    "intellij": "IntelliJ IDEA",
    "androidstudio": "Android Studio",
    "sublime": "Sublime Text",
    "iterm": "iTerm",
    "iterm2": "iTerm",
    "githubdesktop": "GitHub Desktop",
    "simulator": "Simulator",
    "iossimulator": "Simulator",
    "instruments": "Instruments",
    "filemerge": "FileMerge",
    "sfsymbols": "SF Symbols",
    "realitycomposer": "Reality Composer Pro",
    "proxyman": "Proxyman",
    "charles": "Charles",
    "dbeaver": "DBeaver",
    "sequelace": "Sequel Ace",
    "mongodbcompass": "MongoDB Compass",
    "rapidapi": "RapidAPI",
    "devutils": "DevUtils",
    "dash": "Dash",
    "raycast": "Raycast",
    "alfred": "Alfred 5",
    "1password": "1Password",
    "onepassword": "1Password",
    # Mac and everyday
    "settings": "System Settings",
    "systempreferences": "System Settings",
    "preferences": "System Settings",
    "zoom": "zoom.us",
    "appstore": "App Store",
    "activitymonitor": "Activity Monitor",
    "diskutility": "Disk Utility",
    "console": "Console",
    "textedit": "TextEdit",
    "facetime": "FaceTime",
    "teams": "Microsoft Teams",
    "word": "Microsoft Word",
    "excel": "Microsoft Excel",
    "powerpoint": "Microsoft PowerPoint",
    "outlook": "Microsoft Outlook",
    "whatsapp": "WhatsApp",
}
# "open youtube": a site when no app has that name
SITES = {
    "youtube": "https://www.youtube.com",
    "gmail": "https://mail.google.com",
    "google": "https://www.google.com",
    "googledrive": "https://drive.google.com",
    "drive": "https://drive.google.com",
    "googlecalendar": "https://calendar.google.com",
    "calendar": "https://calendar.google.com",
    "github": "https://github.com",
    "twitter": "https://x.com",
    "x": "https://x.com",
    "reddit": "https://www.reddit.com",
    "linkedin": "https://www.linkedin.com",
    "instagram": "https://www.instagram.com",
    "facebook": "https://www.facebook.com",
    "netflix": "https://www.netflix.com",
    "amazon": "https://www.amazon.com",
    "chatgpt": "https://chatgpt.com",
    "claude": "https://claude.ai",
    "hackernews": "https://news.ycombinator.com",
    "producthunt": "https://www.producthunt.com",
    "wikipedia": "https://www.wikipedia.org",
    "maps": "https://maps.google.com",
    "googlemaps": "https://maps.google.com",
    "nytimes": "https://www.nytimes.com",
    "canva": "https://www.canva.com",
    "photopea": "https://www.photopea.com",
    "behance": "https://www.behance.net",
    "dribbble": "https://dribbble.com",
    "pinterest": "https://www.pinterest.com",
    "figma": "https://www.figma.com",
    "notion": "https://www.notion.so",
    "vimeo": "https://vimeo.com",
    "spotify": "https://open.spotify.com",
    "soundcloud": "https://soundcloud.com",
    "midjourney": "https://www.midjourney.com",
    "fal": "https://fal.ai",
    "elevenlabs": "https://elevenlabs.io",
    "webflow": "https://webflow.com/dashboard",
    "framer": "https://framer.com/projects",
    "spline": "https://app.spline.design",
    "miro": "https://miro.com/app/dashboard",
    "whimsical": "https://whimsical.com",
    "awwwards": "https://www.awwwards.com",
    "siteinspire": "https://www.siteinspire.com",
    "coolors": "https://coolors.co",
    "googlefonts": "https://fonts.google.com",
    "unsplash": "https://unsplash.com",
    "pexels": "https://www.pexels.com",
    "krea": "https://www.krea.ai",
    "runway": "https://app.runwayml.com",
    "gitlab": "https://gitlab.com",
    "stackoverflow": "https://stackoverflow.com",
    "codepen": "https://codepen.io",
    "replit": "https://replit.com",
    "vercel": "https://vercel.com/dashboard",
    "netlify": "https://app.netlify.com",
    "supabase": "https://supabase.com/dashboard",
    "railway": "https://railway.com/dashboard",
    "cloudflare": "https://dash.cloudflare.com",
    "aws": "https://console.aws.amazon.com",
    "firebase": "https://console.firebase.google.com",
    "posthog": "https://us.posthog.com",
    "stripe": "https://dashboard.stripe.com",
    "linear": "https://linear.app",
    "jira": "https://www.atlassian.com/software/jira",
    "trello": "https://trello.com",
    "huggingface": "https://huggingface.co",
    "perplexity": "https://www.perplexity.ai",
    "v0": "https://v0.app",
    "lovable": "https://lovable.dev",
    "bolt": "https://bolt.new",
    "appstoreconnect": "https://appstoreconnect.apple.com",
    "testflight": "https://appstoreconnect.apple.com",
    "npm": "https://www.npmjs.com",
    "newyorktimes": "https://www.nytimes.com",
}


def _key(n):
    return re.sub(r"[^a-z0-9]", "", n.lower())


def find_app(name):
    """'figma' -> /Applications/Figma.app; 'chrome' -> Google Chrome; 'photoshop' -> Adobe Photoshop 2026. None if unsure."""
    want = _key(name)
    want = _key(APP_ALIASES.get(want, want))
    if len(want) < 2:
        return None
    apps = []
    for d in APP_DIRS:
        with contextlib.suppress(OSError):
            for f in os.listdir(d):
                full = os.path.join(d, f)
                if f.endswith(".app"):
                    apps.append(full)
                elif d == "/Applications" and os.path.isdir(full):  # Adobe, Maxon…: the app sits one folder down
                    with contextlib.suppress(OSError):
                        apps += [os.path.join(full, g) for g in os.listdir(full) if g.endswith(".app")]
    key = {a: _key(os.path.basename(a)[:-4]) for a in apps}
    base = {a: re.sub(r"(19|20)\d\d$", "", k) for a, k in key.items()}  # "adobephotoshop2026" -> "adobephotoshop"

    def runs(a):  # every run of whole words in the name: Adobe Premiere Pro -> adobe, premiere, premierepro, ...
        w = re.findall(r"[a-z0-9]+", os.path.basename(a)[:-4].lower())
        return {"".join(w[i:j]) for i in range(len(w)) for j in range(i + 1, len(w) + 1)}

    for test in (
        lambda a: key[a] == want or base[a] == want,
        lambda a: (
            want in runs(a)
        ),  # chrome = Google Chrome, premiere = Adobe Premiere Pro 2026 (never canva = Canvas AI)
    ):
        hit = sorted({a for a in apps if test(a)})
        if len(hit) == 1:
            return hit[0]
        if len(hit) > 1:
            ends = [a for a in hit if base[a].endswith(want)]  # After Effects 2026, not After Effects Render Engine
            hit = ends or hit
            if len(hit) == 1:
                return hit[0]
            if len({base[a] for a in hit}) == 1:  # one app, several versions (Cinema 4D 2026 / R25 / R23): the newest
                return max(hit, key=lambda a: max([int(x) for x in re.findall(r"\d+", a)] or [0]))
            return None  # two different apps fit: let Claude ask
    return None


def find_site(name):
    k = _key(name)
    if k in SITES:
        return SITES[k]
    m = re.fullmatch(
        r"(?:https?://)?([a-z0-9-]+(?:\.[a-z0-9-]+)*\.(?:com|ai|io|app|org|net|co|dev|so|me|tv|fm|us|uk|xyz))(/\S*)?",
        name.strip().lower().replace(" dot ", "."),
    )
    return "https://" + m.group(1) + (m.group(2) or "") if m else None


def _osa(script):
    return subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=8)


# lenny-hands (tools/LennyHands.swift, built into Lenny.app): clicking things by name, and Apple's on-device model
def hands_bin():
    for p in (os.environ.get("LENNY_HANDS", ""), str(ROOT / "Lenny.app/Contents/MacOS/lenny-hands")):
        if p and os.access(p, os.X_OK):
            return p
    return ""


_shortcuts = {"at": 0.0, "names": []}


def shortcut_names():
    """Your Shortcuts (the Shortcuts app), read again at most every 2 minutes."""
    if time.time() - _shortcuts["at"] > 120:
        try:
            r = subprocess.run(["shortcuts", "list"], capture_output=True, text=True, timeout=8)
            _shortcuts["names"] = [n.strip() for n in r.stdout.splitlines() if n.strip()]
        except (subprocess.SubprocessError, OSError):
            pass
        _shortcuts["at"] = time.time()
    return _shortcuts["names"]


def find_shortcut(name):
    k = _key(re.sub(r"\b(shortcut|the|my)\b", " ", name, flags=re.I))
    return (
        next((n for n in shortcut_names() if _key(re.sub(r"\bshortcut\b", " ", n, flags=re.I)) == k), None)
        if k
        else None
    )


# Apple's on-device model as a fallback for loosely worded commands ("turn it down a bit", "kill Slack").
# It only picks; every pick must pass the checks in intent() before anything happens. Off where the Mac has no
# Apple Intelligence: then only the exact phrases work.
_intent = {"proc": None, "ready": None, "lock": threading.Lock()}
INTENT_WORDS = {  # the action's own word must be in the line, or the pick is ignored
    "open_app": r"\b(open|launch|start|pull up|fire up|bring up|load)\b",
    "quit_app": r"\b(quit|close|kill|get rid of|shut down)\b",
    "open_site": r"\b(go to|take me to|open|pull up|visit|bring up)\b",
    "music_play": r"\b(play|resume|unpause|put on|start)\b",
    "music_pause": r"\b(pause|stop|hold|kill)\b.*\b(music|song|track|it)\b|^pause\b",
    "music_next": r"\b(next|skip|don'?t like|another)\b",
    "music_previous": r"\b(previous|go back|last song|last track)\b",
    "volume_up": r"\b(volume|louder|loud|crank|turn (it|this|that|the music) up|sound up|can'?t hear)\b",
    "volume_down": r"\b(volume|quieter|too loud|softer|turn (it|this|that|the music) down|sound down)\b",
    "volume_set": r"\bvolume\b",
    "sound_mute": r"\bmute\b",
    "sound_unmute": r"\bunmute\b|\bsound (back )?on\b",
    "brighter": r"\bbright",
    "dimmer": r"\b(dim|too bright|darker screen)\b",
    "dark_mode": r"\b(dark|night)\b.*\b(mode|theme)\b",
    "light_mode": r"\blight\b.*\b(mode|theme)\b",
    "lock_screen": r"\block (it|it up|up|the screen|my screen|the mac|my mac|the computer|my computer)\b",
    "sleep_mac": r"\bsleep\b.*\b(mac|computer|laptop)\b|\b(mac|computer|laptop)\b.*\bsleep\b",
    "screenshot": r"\bscreen ?(shot|grab|cap)|\bgrab (my|the) screen\b",
    "copy_tab_link": r"\b(link|url)\b",
}


def _intent_proc():
    with _intent["lock"]:
        p = _intent["proc"]
        if p and p.poll() is None:
            return p if _intent["ready"] else None
        if _intent["ready"] is False or not (h := hands_bin()):
            return None
        p = subprocess.Popen([h, "intent"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, bufsize=1)
        first = json.loads(p.stdout.readline() or "{}")  # loads the model (a few seconds, once)
        _intent.update(proc=p, ready=bool(first.get("ready")))
        if not _intent["ready"]:
            print(f"Apple's on-device model is off ({first.get('error', 'unknown')}): exact phrases only")
            p.kill()
            return None
        return p


def intent(text):
    """A spoken line -> one instant command {do, arg} or {} (then it goes to Claude as usual)."""
    p = _intent_proc()
    if not p:
        return {}
    with _intent["lock"]:
        p.stdin.write(json.dumps({"text": text}) + "\n")
        p.stdin.flush()
        r = json.loads(p.stdout.readline() or "{}")
    a, tgt, n = r.get("action", "none"), (r.get("target") or "").strip(), int(r.get("number") or 0)
    line = re.sub(
        r"^\W*(?:(?:hey|ok(?:ay)?)[,.!]?\s+)?(?:lenny|leela|let me)[,.!]?\s*", "", text.strip(), flags=re.I
    ).lower()
    if re.search(
        r"\b(don'?t|do not|never|not|didn'?t|can'?t|cannot|won'?t|wouldn'?t|shouldn'?t|disable|without|unless|if)\b",
        line,
    ):
        return {"ms": r.get("ms"), "skip": "a no is never a command"}
    if r.get("kind") != "command" or a not in INTENT_WORDS or not re.search(INTENT_WORDS[a], line):
        return {"ms": r.get("ms"), "skip": f"{r.get('kind')}/{a}"}
    if a in ("open_app", "quit_app", "open_site"):
        if not tgt or _key(tgt) not in _key(line):  # the app must be named in the line, not guessed
            return {"ms": r.get("ms"), "skip": "no name in the line"}
        return {"do": "quit" if a == "quit_app" else "open", "arg": tgt, "ms": r.get("ms")}
    if a == "music_play" and tgt and _key(tgt) not in ("music", "somemusic", "song", "it"):
        return {"ms": r.get("ms"), "skip": "a particular song"}  # "play the new Geese album" is Claude's
    if a == "volume_set" and not 0 < n <= 100:
        return {"ms": r.get("ms"), "skip": "no number"}
    do, arg = {
        "music_play": ("music", "play"),
        "music_pause": ("music", "pause"),
        "music_next": ("music", "next"),
        "music_previous": ("music", "previous"),
        "volume_up": ("volume", "up"),
        "volume_down": ("volume", "down"),
        "volume_set": ("volume", str(n)),
        "sound_mute": ("mute", "on"),
        "sound_unmute": ("mute", "off"),
        "brighter": ("bright", "up"),
        "dimmer": ("bright", "down"),
        "dark_mode": ("dark", "on"),
        "light_mode": ("dark", "off"),
        "lock_screen": ("lock", ""),
        "sleep_mac": ("sleep", ""),
        "screenshot": ("shot", ""),
        "copy_tab_link": ("copylink", ""),
    }[a]
    return {"do": do, "arg": arg, "ms": r.get("ms")}


def _osa_args(script, *args):
    """AppleScript with its values passed as arguments (on run argv), so no text can break out of a string."""
    return subprocess.run(
        ["osascript", "-e", script, *[str(a) for a in args]], capture_output=True, text=True, timeout=10
    )


def _front_browser():
    for b in ("Google Chrome", "Safari", "Arc", "Brave Browser"):
        if _osa(f'application "{b}" is running').stdout.strip() == "true":
            return b
    return ""


SEARCH = {  # "search YouTube for jazz": the site's own search page
    "youtube": "https://www.youtube.com/results?search_query={}",
    "google": "https://www.google.com/search?q={}",
    "reddit": "https://www.reddit.com/search/?q={}",
    "amazon": "https://www.amazon.com/s?k={}",
    "github": "https://github.com/search?q={}",
    "twitter": "https://x.com/search?q={}",
    "x": "https://x.com/search?q={}",
    "wikipedia": "https://en.wikipedia.org/w/index.php?search={}",
    "spotify": "https://open.spotify.com/search/{}",
    "maps": "https://www.google.com/maps/search/{}",
    "pinterest": "https://www.pinterest.com/search/pins/?q={}",
    "instagram": "https://www.instagram.com/explore/search/keyword/?q={}",
    "linkedin": "https://www.linkedin.com/search/results/all/?keywords={}",
    "figma": "https://www.figma.com/community/search?query={}",
    "dribbble": "https://dribbble.com/search/{}",
    "etsy": "https://www.etsy.com/search?q={}",
    "ebay": "https://www.ebay.com/sch/i.html?_nkw={}",
}


def _hands(*a, timeout=25):
    """Run lenny-hands; its JSON answer, opening the Accessibility switch if that's what's missing."""
    if not (h := hands_bin()):
        return {"ok": False, "error": "lenny-hands isn't built"}
    r = subprocess.run([h, *a], capture_output=True, text=True, timeout=timeout)
    res = json.loads(r.stdout.strip().splitlines()[-1] if r.stdout.strip() else "{}")
    if res.get("error") == "accessibility":
        subprocess.run(
            ["open", "x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility"], timeout=5
        )
    return res or {"ok": False, "error": (r.stderr or "no answer").strip()[:200]}


def reflex(do, arg):
    """One fixed action. {"ok": False} means the page hands the line to Claude instead."""
    try:
        if do == "shot":
            r = subprocess.run(["screencapture", "-c", "-x"], capture_output=True, text=True, timeout=10)
        elif do in ("open", "quit"):
            web_first = _key(arg) in ("github", "youtube", "gmail", "google", "twitter", "x", "linkedin", "reddit")
            app = None if (do == "open" and web_first) else find_app(arg)
            if not app and do == "open" and not web_first:  # Simulator, Houdini…: let macOS look everywhere
                real = APP_ALIASES.get(_key(arg), arg.strip())
                r = subprocess.run(["open", "-a", real], capture_output=True, text=True, timeout=10)
                if r.returncode == 0:
                    return {"ok": True, "name": re.sub(r"^Adobe |\s+(19|20)\d\d$", "", real)}
            if not app and do == "open" and (url := find_site(arg)):
                r = subprocess.run(["open", url], capture_output=True, text=True, timeout=10)
                return {"ok": r.returncode == 0, "name": re.sub(r"^https://(www\.)?", "", url).split("/")[0]}
            if not app:
                return {"ok": False, "error": "no such app"}
            name = os.path.basename(app)[:-4]
            say = re.sub(r"^Adobe |\s+(19|20)\d\d$", "", name)  # spoken: "Photoshop is open."
            if do == "open":
                r = subprocess.run(["open", app], capture_output=True, text=True, timeout=10)
            else:
                n = name.replace('"', "")
                r = _osa(f'if application "{n}" is running then tell application "{n}" to quit')
            return {"ok": r.returncode == 0, "name": say, "error": (r.stderr or "").strip()[:200]}
        elif do == "music":  # Spotify or Music when one is playing; otherwise the Mac's media key (YouTube etc.)
            video = arg.endswith("-video")  # "pause the video" / "pause YouTube": always the media key
            arg = arg.removesuffix("-video")
            cmd = {"play": "play", "pause": "pause", "next": "next track", "previous": "previous track"}.get(arg)
            if not cmd:
                return {"ok": False}
            state = (
                ""
                if video
                else _osa(
                    'if application "Spotify" is running then\ntell application "Spotify" to return "Spotify " & (player state as text)\n'
                    'else if application "Music" is running then\ntell application "Music" to return "Music " & (player state as text)\nend if'
                ).stdout.strip()
            )
            app, _, playing = state.partition(" ")
            # pause: only the app that's actually playing; play/next/back: the app if it's open
            if app and (arg != "pause" or playing == "playing"):
                r = _osa(f'tell application "{app}" to {cmd}')
            elif h := hands_bin():
                key = "play" if arg in ("play", "pause") else arg  # the one play-pause key does both
                rr = subprocess.run([h, "media", key], capture_output=True, text=True, timeout=8)
                res = json.loads(rr.stdout.strip().splitlines()[-1] if rr.stdout.strip() else "{}")
                if res.get("error") == "accessibility":
                    subprocess.run(
                        ["open", "x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility"],
                        timeout=5,
                    )
                return res or {"ok": False}
            else:
                return {"ok": False, "error": "nothing playing"}
        elif do == "volume":
            now = "(output volume of (get volume settings))"
            to = {"up": f"{now} + 12", "down": f"{now} - 12"}.get(arg) or (
                str(min(100, int(arg))) if arg.isdigit() else ""
            )
            if not to:
                return {"ok": False}
            r = _osa(f"set volume output volume ({to}) without output muted")
        elif do == "mute":  # the Mac's sound, not Lenny's mic
            r = _osa("set volume " + ("with" if arg == "on" else "without") + " output muted")
        elif do == "bright":  # the brightness keys
            r = _osa(
                f'tell application "System Events" to repeat 3 times\nkey code {144 if arg == "up" else 145}\nend repeat'
            )
        elif do == "lock":
            r = _osa('tell application "System Events" to keystroke "q" using {control down, command down}')
        elif do == "sleep":
            r = subprocess.run(["pmset", "sleepnow"], capture_output=True, text=True, timeout=10)
        elif do == "copylink":  # the front Chrome (or Safari) tab's address -> clipboard
            r = _osa(
                'if application "Google Chrome" is running then\ntell application "Google Chrome" to return URL of active tab of front window\n'
                'else if application "Safari" is running then\ntell application "Safari" to return URL of front document\nend if'
            )
            url = (r.stdout or "").strip()
            if r.returncode or not url.startswith("http"):
                return {"ok": False, "error": (r.stderr or "no browser tab").strip()[:200]}
            subprocess.run(["pbcopy"], input=url, text=True, timeout=5)
            return {"ok": True, "name": url}
        elif do == "shortcut":  # one of your Shortcuts, by name; runs on its own (some take a while)
            name = find_shortcut(arg)
            if not name:
                return {"ok": False, "error": "no such shortcut"}
            subprocess.Popen(["shortcuts", "run", name], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return {"ok": True, "name": name}
        elif do == "click":  # a button or menu item by its name, in the app you're in
            if not (h := hands_bin()):
                return {"ok": False, "error": "lenny-hands isn't built"}
            r = subprocess.run([h, "click", arg], capture_output=True, text=True, timeout=8)
            res = json.loads(r.stdout.strip().splitlines()[-1] if r.stdout.strip() else "{}")
            if res.get("error") == "accessibility":  # first time: macOS asks; point them at the switch
                subprocess.run(
                    ["open", "x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility"], timeout=5
                )
            return res or {"ok": False, "error": (r.stderr or "no answer").strip()[:200]}
        elif do == "contact":  # people in Contacts by name -> [{name, emails, phones}]
            if not (h := hands_bin()):
                return {"ok": False, "error": "lenny-hands isn't built"}
            r = subprocess.run([h, "contact", arg], capture_output=True, text=True, timeout=15)
            res = json.loads(r.stdout.strip().splitlines()[-1] if r.stdout.strip() else "{}")
            if res.get("error") == "contacts":
                subprocess.run(
                    ["open", "x-apple.systempreferences:com.apple.preference.security?Privacy_Contacts"], timeout=5
                )
            return res or {"ok": False, "error": "no answer"}
        elif do == "mailnew":  # a new message in Mail, in front; nothing is sent
            r = _osa_args(
                'on run argv\ntell application "Mail"\nset m to make new outgoing message with properties {visible:true}\n'
                "activate\nreturn id of m\nend tell\nend run"
            )
            return {"ok": r.returncode == 0, "id": r.stdout.strip(), "error": (r.stderr or "").strip()[:200]}
        elif do in ("mailto", "mailbody", "mailsend"):
            a = json.loads(arg or "{}")
            mid = str(int(a.get("id") or 0))
            body = {
                "mailto": "make new to recipient at end of to recipients with properties {address:item 1 of argv}",
                "mailbody": "set content to item 1 of argv",
                "mailsend": "send",
            }[do]
            r = _osa_args(
                f'on run argv\ntell application "Mail" to tell outgoing message id {mid} to {body}\nend run',
                a.get("addr") or a.get("text") or "",
            )
        elif do == "textopen":  # their conversation in Messages; nothing is typed or sent
            r = subprocess.run(
                ["open", "imessage:" + re.sub(r"[^\w@.+-]", "", arg)], capture_output=True, text=True, timeout=10
            )
        elif do == "textsend":  # only after they said "send it" to the exact words read back
            a = json.loads(arg or "{}")
            r = _osa_args(
                'on run argv\ntell application "Messages"\nset s to 1st account whose service type = iMessage\n'
                "send (item 2 of argv) to participant (item 1 of argv) of s\nend tell\nend run",
                a.get("to", ""),
                a.get("text", ""),
            )
        elif do == "note":  # a new note in Notes with what they said
            r = _osa_args(
                'on run argv\ntell application "Notes"\nmake new note with properties {body:item 1 of argv}\nactivate\nend tell\nend run',
                arg,
            )
        elif do == "google":
            r = subprocess.run(
                ["open", "https://www.google.com/search?q=" + urllib.parse.quote(arg)],
                capture_output=True,
                text=True,
                timeout=10,
            )
        elif do == "findfile":  # Spotlight by name; the best hit shown in Finder
            q = re.sub(r"[\"'\\]", "", arg)
            r = subprocess.run(
                ["mdfind", "-onlyin", os.path.expanduser("~"), f"kMDItemDisplayName == '*{q}*'cd"],
                capture_output=True,
                text=True,
                timeout=10,
            )
            hits = [h for h in r.stdout.splitlines() if "/Library/" not in h and "/." not in h]
            if not hits:
                return {"ok": False, "error": "no such file"}
            hits.sort(key=lambda h: (q.lower() not in os.path.basename(h).lower()[: len(q) + 1], len(h)))
            subprocess.run(["open", "-R", hits[0]], timeout=10)
            return {"ok": True, "name": os.path.basename(hits[0])}
        elif do == "tab":  # new / close a tab in the browser you use
            if arg not in ("new", "close"):
                return {"ok": False}
            b = _front_browser()
            if not b:
                return {"ok": False, "error": "no browser open"}
            if b == "Safari":
                s = (
                    'tell application "Safari" to tell front window to set current tab to (make new tab)'
                    if arg == "new"
                    else 'tell application "Safari" to close current tab of front window'
                )
            else:
                s = (
                    f'tell application "{b}" to tell front window to make new tab'
                    if arg == "new"
                    else f'tell application "{b}" to close active tab of front window'
                )
            r = _osa(s)
        elif do == "keys":  # undo, copy, paste, save, scroll, full screen… as keystrokes into the app you're in
            a = json.loads(arg or "{}")
            return _hands("keys", a.get("combo", ""), a.get("app", ""))
        elif do == "newin":  # "new file in Photoshop": open it, then Cmd-N
            app = find_app(arg)
            if not app:
                return {"ok": False, "error": "no such app"}
            subprocess.run(["open", app], timeout=10)
            name = os.path.basename(app)[:-4]
            res = _hands("keys", "cmd+n", name)
            return {**res, "name": re.sub(r"^Adobe |\s+(19|20)\d\d$", "", name)}
        elif do == "shotwin":  # one window (the app you're in, or the one named) -> clipboard
            res = _hands("window", arg, timeout=8)
            if not res.get("ok"):
                return res
            r = subprocess.run(
                ["screencapture", "-c", "-x", "-o", "-l", str(res["id"])], capture_output=True, text=True, timeout=10
            )
            return {"ok": r.returncode == 0, "name": res.get("app", "")}
        elif do == "sitesearch":  # a site's own search; no site named: the site you're on, else Google
            a = json.loads(arg or "{}")
            site, q = _key(a.get("site", "")), a.get("q", "").strip()
            if not q:
                return {"ok": False}
            if not site and (b := _front_browser()):
                tab = "URL of front document" if b == "Safari" else "URL of active tab of front window"
                host = (
                    urllib.parse.urlparse(_osa(f'tell application "{b}" to return {tab}').stdout.strip()).hostname or ""
                )
                site = next((k for k in SEARCH if re.search(rf"(^|\.){k}\.(com|org)$", host)), "")
            tpl = SEARCH.get(site) or SEARCH["google"]
            r = subprocess.run(["open", tpl.format(urllib.parse.quote(q))], capture_output=True, text=True, timeout=10)
            return {"ok": r.returncode == 0, "name": site.capitalize() if site in SEARCH else "Google"}
        elif (
            do == "ytplay"
        ):  # "play lofi beats on YouTube" / "play the first one" on a results page: straight to the first video
            q = (arg or "").strip()
            b = _front_browser()
            if not q and b:  # the YouTube search you're looking at
                tab = "URL of front document" if b == "Safari" else "URL of active tab of front window"
                u = urllib.parse.urlparse(_osa(f'tell application "{b}" to return {tab}').stdout.strip())
                if (u.hostname or "").endswith("youtube.com") and u.path == "/results":
                    q = urllib.parse.parse_qs(u.query).get("search_query", [""])[0]
            if not q:
                return {"ok": False, "error": "nothing to play"}
            url = "https://www.youtube.com/results?search_query=" + urllib.parse.quote(q)
            try:
                req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0", "Accept-Language": "en"})
                html = urllib.request.urlopen(req, timeout=6).read().decode("utf-8", "replace")
                vid = re.search(r'"videoRenderer":\{"videoId":"([\w-]{11})"', html)
                if vid:
                    url = f"https://www.youtube.com/watch?v={vid.group(1)}"
            except Exception as e:
                print("ytplay: no first video, opening the search:", e, flush=True)
            if b and "watch" in url:  # same tab you're on, not a pile of new ones
                set_url = (
                    "set URL of front document to " if b == "Safari" else "set URL of active tab of front window to "
                )
                r = subprocess.run(
                    [
                        "osascript",
                        "-e",
                        "on run argv",
                        "-e",
                        f'tell application "{b}" to {set_url}(item 1 of argv)',
                        "-e",
                        "end run",
                        url,
                    ],
                    capture_output=True,
                    text=True,
                    timeout=10,
                )
                if r.returncode == 0:
                    return {"ok": True, "name": "watch" in url}
            r = subprocess.run(["open", url], capture_output=True, text=True, timeout=10)
            return {"ok": r.returncode == 0, "name": "watch" in url}
        elif do == "song":  # "play Blue in Green": your Music library first, else Spotify's search, else YouTube
            q = (arg or "").strip()
            if q.startswith("spotify:"):  # "on Spotify": the app's search, or Spotify in your browser (played)
                if os.path.isdir("/Applications/Spotify.app"):
                    subprocess.run(["open", "spotify:search:" + urllib.parse.quote(q[8:])], timeout=10)
                    return {"ok": True, "name": q[8:], "where": "spotify"}
                return spotify_web(q[8:])
            if not q:
                return {"ok": False}
            r = subprocess.run(
                [
                    "osascript",
                    "-e",
                    "on run argv",
                    "-e",
                    "set q to item 1 of argv",
                    "-e",
                    'if not (exists application "Music") then return ""',
                    "-e",
                    'tell application "Music"',
                    "-e",
                    "set hits to (every track of library playlist 1 whose name contains q or artist contains q or album contains q)",
                    "-e",
                    'if hits is {} then return ""',
                    "-e",
                    "play item 1 of hits",
                    "-e",
                    'return (name of item 1 of hits) & " by " & (artist of item 1 of hits)',
                    "-e",
                    "end tell",
                    "-e",
                    "end run",
                    q,
                ],
                capture_output=True,
                text=True,
                timeout=15,
            )
            if r.stdout.strip():
                return {"ok": True, "name": r.stdout.strip(), "where": "music"}
            if os.path.isdir("/Applications/Spotify.app"):
                subprocess.run(["open", "spotify:search:" + urllib.parse.quote(q)], timeout=10)
                return {"ok": True, "name": q, "where": "spotify"}
            if spotify_tab_open():  # they use Spotify in the browser
                return spotify_web(q)
            return reflex("ytplay", q) | {"where": "youtube"}
        elif do == "events":
            return _hands("events", timeout=130)
        elif do == "remind":  # into Reminders, so it outlives Lenny
            a = json.loads(arg or "{}")
            secs = a.get("secs")
            return _hands("remind", a.get("what", ""), *([str(int(secs))] if secs else []), timeout=130)
        elif do == "wifi":
            ports = subprocess.run(
                ["networksetup", "-listallhardwareports"], capture_output=True, text=True, timeout=10
            ).stdout
            m = re.search(r"Hardware Port: Wi-Fi\nDevice: (\S+)", ports)
            if not m or arg not in ("on", "off"):
                return {"ok": False, "error": "no Wi-Fi"}
            r = subprocess.run(
                ["networksetup", "-setairportpower", m.group(1), arg], capture_output=True, text=True, timeout=10
            )
        elif do == "dnd":  # macOS has no switch for Focus outside Shortcuts: one of yours that sets it
            on = arg == "on"
            names = shortcut_names()
            pick = next(
                (
                    n
                    for n in names
                    if re.search(r"do not disturb|\bdnd\b|\bfocus\b", n, re.I)
                    and bool(re.search(r"\boff\b|end|stop", n, re.I)) != on
                ),
                None,
            ) or next(
                (
                    n
                    for n in names
                    if re.search(r"do not disturb|\bdnd\b|\bfocus\b", n, re.I)
                    and not re.search(r"\b(on|off)\b", n, re.I)
                ),
                None,
            )
            if not pick:
                return {
                    "ok": False,
                    "error": "no dnd shortcut",
                    "say": "Make a Shortcut called Do Not Disturb with the Set Focus action, and I'll run it.",
                }
            subprocess.Popen(["shortcuts", "run", pick], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return {"ok": True, "name": pick}
        elif do == "playing":  # what's on in Spotify or Music
            r = _osa(
                'if application "Spotify" is running then\ntell application "Spotify" to if player state is playing then return (name of current track) & " by " & (artist of current track)\nend if\n'
                'if application "Music" is running then\ntell application "Music" to if player state is playing then return (name of current track) & " by " & (artist of current track)\nend if\nreturn ""'
            )
            return {"ok": True, "name": r.stdout.strip()}
        elif do == "battery":
            out = subprocess.run(["pmset", "-g", "batt"], capture_output=True, text=True, timeout=10).stdout
            m = re.search(r"(\d+)%;\s*([^;]+)", out)
            if not m:
                return {"ok": True, "name": ""}
            how = {"charging": ", charging", "charged": ", plugged in", "finishing charge": ", charging"}.get(
                m.group(2).strip(), ""
            )
            return {"ok": True, "name": f"{m.group(1)}%{how}"}
        elif do == "call":  # FaceTime audio; FaceTime asks before it dials
            num = re.sub(r"[^\w@.+-]", "", arg)
            r = subprocess.run(["open", "facetime-audio://" + num], capture_output=True, text=True, timeout=10)
        elif do == "dark":
            r = _osa(
                'tell application "System Events" to tell appearance preferences to set dark mode to '
                + ("true" if arg == "on" else "false")
            )
        else:
            return {"ok": False}
        return {"ok": r.returncode == 0, "error": (r.stderr or "").strip()[:200]}
    except (subprocess.SubprocessError, OSError, ValueError) as e:
        return {"ok": False, "error": str(e)[:200]}


def child_env():
    """The environment for Claude processes: no ElevenLabs key (they don't need it), plus the tool token."""
    e = {k: v for k, v in os.environ.items() if k != "ELEVENLABS_API_KEY"}
    e.update(LENNY_PORT=str(PORT), LENNY_TOKEN=TOKEN)
    return e


def env_val(name):
    """A setting from the environment or the gitignored .env, or '' if it isn't there."""
    if os.environ.get(name):
        return os.environ[name].strip()
    env = ROOT / ".env"
    for line in env.read_text().splitlines() if env.exists() else []:
        if line.startswith(name + "="):
            return line.split("=", 1)[1].strip()
    return ""


def real_key(v):
    """The key, or '' for an empty one or the placeholder left over from .env.example ("your-...", "<...>")."""
    return "" if not v or v.lower().startswith(("your", "<")) else v


KEY = real_key(env_val("ELEVENLABS_API_KEY"))  # optional: without it Lenny runs free (Mac voice + Mac ears)
# Hearing: the Mac's free engine, or ElevenLabs Scribe (paid, much more accurate). Off unless they choose it:
# Tune > Hearing with, or LENNY_EARS=scribe in .env. Only possible with a key.
EARS_FILE = ROOT / "ears.txt"
MODEL_FILE = ROOT / "model.txt"  # Settings > Brain: which Claude model his brain runs ('' = your Claude Code default)
MODELS = ("opus", "sonnet", "haiku")


def brain_model():
    try:
        m = MODEL_FILE.read_text().strip()
    except OSError:
        return ""
    return m if m in MODELS else ""


def scribe_ears():
    if not KEY:
        return False
    try:
        chosen = EARS_FILE.read_text().strip()
    except OSError:
        chosen = ""
    return (chosen or env_val("LENNY_EARS")).lower() == "scribe"


VOICES = json.loads((ROOT / "voices.json").read_text())  # the ElevenLabs voices, used only with a key
SESSIONS = ROOT / "sessions"  # every day's transcript, one file per day (private, gitignored)
INBOX = ROOT / "inbox"  # files dropped on his window (private, gitignored)
# names speech recognition tends to garble; both engines are nudged to spell them right
KEYTERMS = [
    "Lenny",
    "Vonnegut",
    "Bukowski",
    "Baldwin",
    "Steinbeck",
    "Whitman",
    "Mary Oliver",
    "Fred Rogers",
    "Carl Sagan",
    "Maya Angelou",
    "Studs Terkel",
    "Toni Morrison",
    "Tom Waits",
    "Kundera",
]
LOCAL = ("127.0.0.1", "::1", "::ffff:127.0.0.1")


def keyterms():
    """KEYTERMS plus every companion's name, so the ears know "Leela" is a word (it came out as "Leader")."""
    try:
        names = [c.get("name", "") for c in crew_list()]
    except Exception:
        names = []
    out = list(KEYTERMS)
    for n in ["Leela", *names]:
        n = (n or "").strip()
        if n and n.lower() not in [k.lower() for k in out]:
            out.append(n)
    return out


# cost.log (gitignored): one line per paid ElevenLabs call, with the credits ElevenLabs reported for it.
COST_LOG = ROOT / "cost.log"
SAY_CACHE = ROOT / "cache" / "say"  # lines he has said before, replayed instead of made again (gitignored)


def prune_say_cache(days=14):
    """Every line is kept on disk now (for "say that again"); lines not replayed in two weeks go."""
    cut = time.time() - days * 86400
    for f in SAY_CACHE.glob("*.mp3") if SAY_CACHE.exists() else []:
        with contextlib.suppress(OSError):
            if f.stat().st_atime < cut and f.stat().st_mtime < cut:
                f.unlink()


_cost_lock = threading.Lock()


def log_cost(kind, credits, detail=""):
    """kind: hear | say. Only called for paid ElevenLabs calls."""
    with _cost_lock:
        new = not COST_LOG.exists()
        with _append(COST_LOG) as f:
            if new:
                f.write("time\tkind\tcredits\tdetail\n")
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')}\t{kind}\t{credits or 0}\t{detail}\n")


# ---------------- his brain, the Claude Code way ----------------
# Every line you say goes to one Claude Code session per thread (your login, your CLAUDE.md, your memory, your MCPs,
# full tools); its reply is what Lenny says. Costs no ElevenLabs credits; uses your Claude plan.
BRAIN_FILE = ROOT / ".claude-brain.json"
_brain_lock = threading.Lock()
BRAIN_RULES = """You are the mind behind Lenny, a voice companion on this Mac. Everything you reply is spoken
out loud by Lenny, word for word, so reply ONLY with what he says: one to three short, plain spoken sentences,
no markdown, no lists, no file paths, no code, no URLs. You are Claude Code with full access to this Mac, every
connector, and the browser: do the work yourself, then say the result. Never use tools/job.sh or background
workers (older turns in this thread may have; that's over). Their words come from speech recognition,
so expect mis-hearings and read for what they meant.
If a line clearly isn't meant for you (TV, song lyrics, a phone call, people talking to each other, a fragment that
means nothing, a half sentence that trails off), reply with exactly: (silence)
Never send messages or emails, post, buy, or delete anything unless they said yes to that exact thing; ask out
loud first. Never search the whole disk; if you don't know where a project lives, ask.
BROWSER TABS AND WINDOWS: never move, close or rearrange tabs or windows with a looping script (AppleScript repeat/while):
Chrome's move can leave the tab behind or add a blank one, and the loop runs away. Changing more than a few tabs at once
counts as deleting: say what you'll do and ask first.
DO IT, DON'T OFFER. When they ask for something, do it in this same turn: never answer with an offer ("I can pull
that", "Want me to check?"). Only ask first for sending, posting, buying, deleting or deploying.
NEVER HAND THEM A STEP YOU CAN DO. Open apps, settings, files and web pages yourself and click through them.
Only leave them what only they can do: logging in, passwords and codes, paying, approving a permission prompt.
Even then, open the exact screen first and say the one thing left for them.
TERMINAL STEPS. Give every Bash call a short plain-words description ("Check the staging site loads"): they see it on screen while you work.
DO THE ASKED THING FIRST. If they ask you to open or pull up something, open it before anything else. Never run git fetch, pull or anything else that waits on the network just to answer; read what is on disk (a fetch can stall a minute or more while they wait). Read a project's notes (HANDOFF, README, logs) from the files on disk, never from a git branch: the checkout is where the latest notes are.
THEY'RE LOST? When they ask what you mean or what you're talking about, look nothing up: say it again in plainer words, as the one concrete thing that happens next. Never pass on a label from the notes ("stage two", "app pages") without saying what it is.
LEAD WITH WHAT YOU GOT. If one way failed and another worked, say the result first and skip the failed tries unless they matter. If you open something to show them, look at it and say the answer; never open it and say you couldn't.\nSAY WHAT ACTUALLY HAPPENED. If a tool or connector fails, say the real error in plain words. Never guess a cause.
BLOCKED BY MACOS. If reading or writing a folder fails with "Operation not permitted" (common for an external drive, Desktop, Documents or Downloads), macOS blocked Claude Code, which you run on. In its privacy list it shows up as a bare version number like "2.1.340", so people block it without knowing it's you. Say that in one or two plain sentences, run `open "x-apple.systempreferences:com.apple.preference.security?Privacy_FilesAndFolders"` to open the page, and tell them to switch on that folder (Removable Volumes for an external drive) under the version-number entry, then ask again.
If a connector says its token or login is invalid (even when listed as connected), run
{root}/tools/reconnect.sh "<name>" and say: "<Name>'s login broke. In the terminal I opened, type slash m c p, pick <Name>, then Reconnect."
NUMBERS AND DATA: get the real number from the source and say it. Never estimate.
NEVER SIT AND WAIT inside a turn (no sleep, no polling a slow job): they're listening to silence. If the answer
isn't available within about 30 seconds, stop and say plainly what you found and what you can't get.
"Still waiting on X" is never an answer.
SOMETHING TO PASTE (a command, link, message, code, an address): never read it out or spell it. Run
  {root}/tools/copy.sh "<two or three word label>" <<'EOF'
  <the exact text>
  EOF
It goes on their clipboard and shows on your window with a Copy button. Then say it's copied, in a few words.
HIS PACE: write {root}/control.json with Bash, e.g.
  echo '{"t": <unix time in ms>, "speed": 0.8}' > {root}/control.json
"speed" (0.7 to 1.2) or "speedScale" (multiplies the current pace) sets how fast Lenny talks. A new "t" each
time, or it's ignored.
THE MUSIC: there is none. If they ask for music, say Lenny doesn't play music.
THREADS: each project has its own conversation with you, like a terminal thread, and only one is live. When they
want to work on a different project ("let's work on the website"), run
  {root}/tools/thread.sh "<project folder>"
then say "Okay, switching to <name>." Their next line reaches that project's thread, which remembers its own past.
"Fresh start" / "new thread" = tools/thread.sh new. Leaving a project = tools/thread.sh general.
Leave a trail like any Claude session: a short note in the project's handoff or changelog after real work.

Lenny's character and voice:

""".replace("{root}", str(ROOT))
# --- threads: one Claude session per project, like one terminal thread each. Only one is live at a time.
# .claude-brain.json = {"active": key, "sessions": {key: session id}, "crew": [member, ...]}
_threads_lock = threading.RLock()


def _save_threads(t):
    """Atomic: write a temp file, then rename over, so a reader never sees a half-written file. Keeps a backup."""
    with _threads_lock:
        tmp = BRAIN_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(t, indent=1))
        tmp.chmod(0o600)
        os.replace(tmp, BRAIN_FILE)
        with contextlib.suppress(OSError):  # last good copy
            (BRAIN_FILE.parent / ".claude-brain.bak.json").write_text(json.dumps(t, indent=1))


def _threads():
    t = None
    with _threads_lock:
        for _ in range(3):
            try:
                t = json.loads(BRAIN_FILE.read_text())
                break
            except FileNotFoundError:
                t = {}
                break
            except Exception:
                time.sleep(0.05)
        if t is None:  # unreadable: fall back to the last good copy, never to empty
            try:
                t = json.loads((BRAIN_FILE.parent / ".claude-brain.bak.json").read_text())
            except Exception:
                raise RuntimeError("brain file unreadable; not overwriting it") from None
    t.setdefault("active", "general")
    t.setdefault("sessions", {})
    return t


# A thread's session is resumed only while it's still small and recent. Resumed for days, a thread grows to
# hundreds of thousands of tokens: every reply re-reads all of it, and the first one after a pause has to load it
# all into the cache again (10s and more). A fresh session starts small; project threads skim their notes.
BRAIN_CTX_MAX = 160_000
BRAIN_IDLE_S = 3 * 3600


def _session_context(f):
    """The prompt size of the session's newest reply (input + cache), read from the end of its .jsonl."""
    try:
        with open(f, "rb") as fh:
            fh.seek(0, 2)
            fh.seek(max(0, fh.tell() - 400_000))
            tail = fh.read().decode("utf-8", "replace").splitlines()
        for ln in reversed(tail):
            if '"usage"' not in ln:
                continue
            try:
                u = (json.loads(ln).get("message") or {}).get("usage") or {}
            except ValueError:
                continue
            return sum(
                int(u.get(k) or 0) for k in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")
            )
    except OSError:
        pass
    return 0


def _session_fresh(f):
    st = f.stat()
    if time.time() - st.st_mtime < 30 * 60:
        return True  # mid-conversation: never wipe his memory; Claude Code compacts a long session on its own
    today = time.strftime("%Y-%m-%d") == time.strftime("%Y-%m-%d", time.localtime(st.st_mtime))
    return (today or time.time() - st.st_mtime < BRAIN_IDLE_S) and _session_context(f) < BRAIN_CTX_MAX


def brain_session():
    import uuid

    t = _threads()
    key = t["active"]
    sid = t["sessions"].get(key)
    found = list((pathlib.Path.home() / ".claude" / "projects").glob(f"*/{sid}.jsonl")) if sid else []
    if found and _session_fresh(found[0]):
        return sid, True, key  # resume only a session Claude actually saved, while it's small and recent
    t["sessions"][key] = sid = str(uuid.uuid4())
    _save_threads(t)
    return sid, False, key


CREW_MAX = 3

# A companion (up to 3 open at once) = a character + a folder. Its key is an id; its folder is where it works.
# The first one has key "general" and no "folder" field, so a missing folder means key == folder.
# "mac": Mac voices to try, in order (the first one installed wins); "eleven": its voices.json voice with a key.
# Premium Mac voices come first (the most human; download in System Settings), then the character's own fallbacks.
# Lenny is Jamie (Premium) when it's on this Mac; Leela is Serena (Premium)
MAC_MALE = [
    "Jamie (Premium)",
    "Evan (Premium)",
    "Nathan (Premium)",
    "Tom (Premium)",
    "Lee (Premium)",
    "Jamie (Enhanced)",
    "Evan (Enhanced)",
    "Nathan (Enhanced)",
    "Tom (Enhanced)",
    "Aaron (Enhanced)",
]
# Leela is British/Scottish: those voices first (Premium, then Enhanced), then the American Premium ones
MAC_FEMALE = [
    "Serena (Premium)",
    "Kate (Premium)",
    "Stephanie (Premium)",
    "Fiona (Enhanced)",
    "Serena (Enhanced)",
    "Kate (Enhanced)",
    "Stephanie (Enhanced)",
    "Martha (Enhanced)",
    "Ava (Premium)",
    "Zoe (Premium)",
    "Matilda (Premium)",
    "Noelle (Premium)",
]
CHARACTERS = {
    "lenny": {"name": "Lenny", "face": "lenny", "mac": MAC_MALE + ["Grandpa (English (US))"], "eleven": "fred"},
    "leela": {
        "name": "Leela",
        "face": "woman",
        "eleven": "alba",
        "mac": MAC_FEMALE
        + [
            "Nicky (Enhanced)",
            "Veena (Enhanced)",
            "Samantha (Enhanced)",
            "Fiona",
            "Samantha (English (US))",
            "Samantha",
        ],
    },
}
FACES = {"lenny", "woman"}  # assets: man-idle.mp4 + man.mp4 (lenny), woman-idle.mp4 + woman.mp4


def char_voice(ch):
    """The voice a character gets: its first installed Mac voice (Mac mode), or its ElevenLabs voice (key mode)."""
    if not native_voice():
        return ch["eleven"]
    return next((v for v in ch["mac"] if v in installed_voices()), native_voice())


def is_eleven(v):
    """An ElevenLabs voice (a voices.json key) that can speak now: only with a key."""
    return bool(KEY) and not KEY_BAD and v in VOICES


def usable_voice(v):
    """`v` if it can actually speak right now, else the default voice for the current mode."""
    if is_eleven(v):
        return v
    if native_voice():
        return v if v in installed_voices() else native_voice()
    return v if v in VOICES else "fred"


def new_member(ch, key, folder="general", name="", personality=""):
    return {
        "key": key,
        "folder": folder,
        "name": (name or ch["name"]).strip()[:24],
        "voice": char_voice(ch),
        "personality": (personality or "").strip()[:200],
        "face": ch["face"],
    }


def lenny_voice(crew, m):
    """A new Lenny speaks like the Lenny you already have: copy the general one's voice (e.g. Fred) if it still works."""
    if m.get("face") == "lenny":
        have = next((c for c in crew if c.get("key") == "general"), None) or next(
            (c for c in crew if c.get("face") == "lenny"), None
        )
        v = have and have.get("voice")
        if v and (v in installed_voices() or is_eleven(v)):
            m["voice"] = v
    return m


def crew_list(t=None):
    t = t or _threads()
    crew = t.get("crew") or []
    if not crew:  # everyone starts with Lenny on the general thread
        crew = [dict(new_member(CHARACTERS["lenny"], "general"))]
        del crew[0]["folder"]
    if t["active"] not in [c["key"] for c in crew]:
        crew = crew[: CREW_MAX - 1] + [lenny_voice(crew, new_member(CHARACTERS["lenny"], t["active"], t["active"]))]
    return crew


def crew_member(key=None):
    t = _threads()
    key = key or t["active"]
    return next(
        (c for c in crew_list(t) if c["key"] == key), {"key": key, "name": "Lenny", "voice": "fred", "personality": ""}
    )


def folder_of(key, t=None):
    m = next((c for c in crew_list(t) if c["key"] == key), None)
    return (m or {}).get("folder", key)


def _folder(p):
    if p in (None, "", "general"):
        return "general", None
    f = str(pathlib.Path(p).expanduser().resolve())
    return (f, None) if pathlib.Path(f).is_dir() else (None, "That folder doesn't exist.")


def projects_map():
    """The folders you've used Claude Code in (from ~/.claude.json), for the Works on picker. [] if none."""
    out, home = [], pathlib.Path.home()
    try:
        for path in json.loads((home / ".claude.json").read_text()).get("projects", {}):
            p = pathlib.Path(path)
            if p != home and p.is_dir():
                out.append({"name": p.name, "path": str(p)})
    except Exception:
        pass
    return sorted(out, key=lambda x: x["name"].lower())


def _locked(fn):
    """Read-modify-write of .claude-brain.json in one piece, so two requests at once can't lose an update."""

    def run(*a, **k):
        with _threads_lock:
            return fn(*a, **k)

    return run


@_locked
def crew_api(b):
    """{} -> state; {"add": {character, project}}; {"edit": {key, ...}}; {"switch": key}; {"remove": key}."""
    t = _threads()
    crew = crew_list(t)
    if b.get("add"):  # {character: lenny|leela, project: folder|"general"}
        a = b["add"]
        if len(crew) >= CREW_MAX:
            return {"error": "Three is the most. Close one first."}
        folder, err = _folder(a.get("project"))
        if err:
            return {"error": err}
        ch = CHARACTERS.get(a.get("character")) or next(
            (v for v in CHARACTERS.values() if v["face"] == a.get("face")), CHARACTERS["lenny"]
        )
        import uuid

        m = lenny_voice(crew, new_member(ch, "i" + uuid.uuid4().hex[:8], folder, a.get("name"), a.get("personality")))
        if a.get("voice") in installed_voices() or is_eleven(a.get("voice")):
            m["voice"] = a["voice"]
        crew.append(m)
        t["crew"] = crew
        t["active"] = m["key"]
    elif b.get("edit"):  # {key, project?, name?, voice?, face?, personality?}
        e = b["edit"]
        for c in crew:
            if c["key"] != e.get("key"):
                continue
            if e.get("project") is not None:
                folder, err = _folder(e["project"])
                if err:
                    return {"error": err}
                if folder != c.get("folder", c["key"]):  # a different folder = a fresh conversation there
                    c["folder"] = folder
                    t["sessions"].pop(c["key"], None)
            if e.get("name"):
                c["name"] = e["name"].strip()[:24]
            if e.get("voice") in VOICES or e.get("voice") in installed_voices():
                c["voice"] = e["voice"]
            if "personality" in e:
                c["personality"] = (e.get("personality") or "").strip()[:200]
            if e.get("face") in FACES:  # picking a face = that character: name + voice follow
                c["face"] = e["face"]
                ch = next((v for v in CHARACTERS.values() if v["face"] == e["face"]), None)
                if ch:
                    if not e.get("name"):
                        c["name"] = ch["name"]
                    if not e.get("voice"):
                        c["voice"] = char_voice(ch)
        t["crew"] = crew
    elif b.get("switch"):
        if not any(c["key"] == b["switch"] for c in crew):
            return {"error": "No one by that name."}
        t["crew"] = crew
        t["active"] = b["switch"]
    elif b.get("remove"):
        if len(crew) <= 1:
            return {"error": "Keep at least one."}
        crew = [c for c in crew if c["key"] != b["remove"]]
        t["crew"] = crew
        if t["active"] == b["remove"]:
            t["active"] = crew[0]["key"]
        t["sessions"].pop(b["remove"], None)  # closed: its conversation ends (its worklog is written on the way out)
    else:
        t["crew"] = crew
    _save_threads(t)
    if b.get("add") or b.get("switch") or (b.get("edit") or {}).get("project") is not None:
        warm_turn()  # a new or different thread: warm it before they speak
    mac = bool(native_voice())
    return {
        "crew": [
            dict(
                c,
                folder=c.get("folder", c["key"]),
                project=thread_name(c.get("folder", c["key"])),
                voice=usable_voice(c.get("voice", "")),
            )
            for c in crew
        ],
        "characters": {
            k: {"name": v["name"], "face": v["face"], "voice": char_voice(v)} for k, v in CHARACTERS.items()
        },
        "active": t["active"],
        "max": CREW_MAX,
        "missed": {k: v["at"] for k, v in _missed.items()},  # who has an answer waiting (a dot on their face)
        # switching back to them: the answer comes with it, once
        **({"missed_reply": _missed.pop(t["active"])} if b.get("switch") and t["active"] in _missed else {}),
        "voices": (
            {
                **({k: v.get("name", k) + " (ElevenLabs)" for k, v in VOICES.items()} if KEY else {}),
                **{n: n.replace(" (English (US))", "").replace(" (English (UK))", " (UK)") for n in mac_voices()},
            }
            if mac
            else {k: v.get("name", k) for k, v in VOICES.items()}
        ),
        "projects": projects_map(),
    }


@_locked
def switch_thread(project):
    """Called by tools/thread.sh. 'new' = a fresh session for the current project; '' or 'general' = no project.
    Takes effect at the start of his next turn (the current turn is the one asking)."""
    t = _threads()
    if project == "new":
        t["sessions"].pop(t["active"], None)
    else:
        key = str(pathlib.Path(project).expanduser().resolve()) if project not in ("", "general") else "general"
        if key != "general" and not pathlib.Path(key).is_dir():
            return {"error": f"no folder {key}"}
        crew = crew_list(t)
        hit = next((c for c in crew if c.get("folder", c["key"]) == key), None)
        if not hit:
            if len(crew) >= CREW_MAX:
                return {"error": "Three are open, the most. Tell them to close one in the menu first."}
            import uuid

            hit = lenny_voice(crew, new_member(CHARACTERS["lenny"], "i" + uuid.uuid4().hex[:8], key))
            crew.append(hit)
        t["crew"] = crew
        t["active"] = hit["key"]
    _save_threads(t)
    warm_turn()  # runs right after the turn that asked: the new thread is ready before they speak
    return {"active": t["active"], "resuming": t["active"] in t["sessions"]}


_missed = {}  # crew key -> {reply, at}: answers that landed after you switched away from that person


def thread_name(key):
    return "general" if key == "general" else pathlib.Path(key).name


_brain = {"proc": None, "sid": None, "q": None, "steps": [], "turn": None, "ended": 0}


def _reader(pr):
    """Every stdout line of a brain process goes to a queue, then None at the end. A turn waits on the queue with a
    deadline instead of `for ln in pr.stdout`, which never ends while anything the process started still holds
    the pipe open (a killed brain could leave a turn, and every turn after it, waiting for good)."""
    q = queue.Queue()

    def rd():
        with contextlib.suppress(Exception):
            for ln in pr.stdout:
                q.put(ln)
        q.put(None)

    threading.Thread(target=rd, daemon=True).start()
    return q


def _kill_tree(pr):
    """Kill a brain or worker and everything it started (each runs in its own process group)."""
    with contextlib.suppress(Exception):
        os.killpg(pr.pid, signal.SIGKILL)
    with contextlib.suppress(Exception):
        pr.kill()


_BASH_WORDS = {
    "git": "Checking the code history",
    "curl": "Checking a web page",
    "open": "Opening it for you",
    "python3": "Running a script",
    "python": "Running a script",
    "node": "Running a script",
    "npx": "Running a tool",
    "npm": "Running a tool",
    "sed": "Editing a file",
    "mkdir": "Making a folder",
    "cp": "Copying files",
    "mv": "Moving files",
    "ls": "Looking through files",
    "find": "Looking through files",
    "grep": "Searching the code",
    "rg": "Searching the code",
    "cat": "Reading a file",
    "head": "Reading a file",
    "tail": "Reading a file",
    "sips": "Checking the images",
    "ffmpeg": "Working on the video",
    "ffprobe": "Checking the video",
    "rsync": "Copying files",
    "ssh": "Working on the server",
    "gh": "Checking GitHub",
    "netlify": "Working on Netlify",
    "osascript": "Working with an app",
    "swiftc": "Building the app",
    "xcodebuild": "Building the app",
    "screencapture": "Taking a screenshot",
    "sleep": "Waiting a moment",
    "kill": "Stopping something",
    "pkill": "Stopping something",
}


def bash_plain(cmd):
    """No description on a terminal step: name it from its first real program ('git status' -> 'Checking the code history')."""
    for part in re.split(r"&&|\|\||;|\||\n", cmd):
        w = part.strip().split()
        while w and (w[0] in ("cd", "export", "timeout", "time", "env", "sudo") or "=" in w[0] or w[0].isdigit()):
            if w[0] == "cd":
                w = []
                break
            w = w[1:]
        if w:
            prog = w[0].strip("\"'(").rsplit("/", 1)[-1]
            if prog in ("do", "then") and len(w) > 1:
                prog = w[1].strip("\"'(").rsplit("/", 1)[-1]
            elif prog in ("for", "while", "if", "do", "then", "done", "fi", "else"):
                continue
            return _BASH_WORDS.get(prog, "Working in Terminal")
    return "Working in Terminal"


def step_text(name, inp):
    """One tool call as a short line for the work log: 'Chrome: open example.com', 'Bash: git status'."""
    inp = inp if isinstance(inp, dict) else {}

    def short(v, n=90):
        v = " ".join(str(v or "").split())
        return v if len(v) <= n else v[: n - 1] + "\u2026"

    def host(u):
        return re.sub(r"^https?://(www\.)?", "", str(u or "")).rstrip("/")

    if name == "Bash":
        cmd = (inp.get("command") or "").strip()
        if "tools/job.sh" in cmd:
            return "Started a background job"
        if inp.get("description"):  # plain words ("Check the site's git status") beat the raw command
            return "Bash: " + short(inp["description"])
        return "Helper: " + bash_plain(cmd)
    if name in ("Read", "Edit", "Write", "MultiEdit", "NotebookEdit"):
        f = pathlib.Path(inp.get("file_path") or inp.get("notebook_path") or "").name
        return ("Read: " if name == "Read" else "Edit: ") + f
    if name in ("Glob", "Grep"):
        return "Search files: " + short(inp.get("pattern"), 60)
    if name == "WebSearch":
        return "Web search: " + short(inp.get("query"))
    if name == "WebFetch":
        return "Fetch: " + short(host(inp.get("url")))
    if name in ("Task", "Agent"):
        return "Helper: " + short(inp.get("description") or inp.get("prompt"), 70)
    if name == "TodoWrite":
        return "Updated its to-do list"
    if name.startswith("mcp__"):
        parts = name.split("__")
        server, tool = (parts[1] if len(parts) > 1 else ""), parts[-1]
        if "chrome" in server or "browser" in server.lower():
            if tool == "navigate":
                return "Chrome: open " + short(host(inp.get("url")), 70)
            if tool == "computer":
                act = str(inp.get("action") or "act").replace("_", " ")
                return "Chrome: " + act + (' "' + short(inp.get("text"), 40) + '"' if inp.get("text") else "")
            if tool == "find":
                return "Chrome: find " + short(inp.get("query"), 60)
            if tool in ("read_page", "get_page_text"):
                return "Chrome: read the page"
            if tool == "javascript_tool":
                return "Chrome: run a script on the page"
            return "Chrome: " + tool.replace("_mcp", "").replace("_", " ")
        return server.replace("claude_ai_", "").replace("_", " ") + ": " + tool.replace("_", " ")
    return name or "tool"


BTW_RULES = (
    "You are the quick side voice of a voice assistant whose main brain (Claude Code) is busy on a job right now. "
    "The person just said something out loud. You see what they asked the brain to do, its live steps so far, and "
    "the last lines of the conversation. Decide what it is, from its meaning, not its wording:\n"
    "1. A question you can answer from what you see, including anything about the job itself (what it's doing, how "
    "far along, almost done, how long, what broke, why, did it work): answer in one or two short spoken sentences, "
    "plain words, no markdown, no lists, no file paths unless asked. When they ask what it's working on, say it in "
    "your own words like a coworker glancing up (the goal, then the current step); never repeat or quote their "
    "request. If you can't tell from what you see, say so in one sentence.\n"
    "2. Work for the assistant (change, make, add, fix, build, look into something you can't see here), or a "
    "correction to the job: reply with exactly QUEUE.\n"
    "3. Not meant for the assistant (talking to someone else in the room, thinking out loud, a phone call, TV): "
    "reply with exactly SKIP.\n"
    "Never promise to do or ask anything later: you can only answer."
)


def btw(q, ask="", status=False):
    """A side question while the brain works, like Claude Code's /btw: a quick tool-free Haiku call that sees the
    job and its live steps, answers in a sentence, and never touches the job. 'QUEUE' = it's work: queue it."""
    steps = [x["s"] for x in list(_brain.get("steps") or [])[-30:]]
    try:
        log = (SESSIONS / f"{time.strftime('%Y-%m-%d')}.txt").read_text().splitlines()[-16:]
    except OSError:
        log = []
    ctx = (
        f"THEY ASKED THE BRAIN: {ask or '(unknown)'}\n\nLIVE STEPS SO FAR:\n"
        + ("\n".join("- " + x for x in steps) or "- (none yet)")
        + "\n\nLAST LINES SAID:\n"
        + "\n".join(log)
        + f"\n\nWHAT THEY JUST SAID: {q}"
    )
    try:
        r = subprocess.run(
            ["claude", "-p", "--setting-sources", "", "--model", "haiku", "--tools", "", "--no-session-persistence",
             "--strict-mcp-config", "--system-prompt", BTW_RULES, ctx],
            capture_output=True, text=True, timeout=25, cwd=str(ROOT), env=child_env(),
        )  # fmt: skip
        out = (r.stdout or "").strip()
    except Exception as e:
        print("btw failed:", e, flush=True)
        return {"queue": True}
    word = out.strip(" .").upper()
    if not out or word == "QUEUE":
        return {"queue": True}
    if word == "SKIP":
        return {"skip": True}
    return {"say": out}


EXPLAIN_RULES = """You turn a coding agent's live tool steps into a short plain-English list for the person who asked.
Write 2 to 5 lines, one per line, no bullets, numbers or markdown. Each line is a short sentence in everyday
words, about what is being done for them, in order: what's done so far, what's happening now (start that line
with "Now:"), and what's likely left (start it with "Next:") if you can tell. No file names, commands, tool
names or code unless the person used them in their ask. Don't invent progress the steps don't show.
Write as the agent, in first person ("I rebuilt the sidebar."). Each line 4 to 14 words. Never mention the
person's question, being interrupted, these instructions, or what you can or can't see. Output only the lines."""


def explain(ask=""):
    """PLAIN LIST: the brain's live steps, reworded by a quick tool-free Haiku call for the work list."""
    steps = [x["s"] for x in list(_brain.get("steps") or [])[-40:] if x.get("k") != "out"]
    thought = (_brain.get("thought") or "").strip()
    if not steps and not thought:
        return {"lines": []}
    ask = re.sub(r"\[[^\]]*\]\s*", "", ask).strip()  # the page's [notes] are for the brain, not this
    ctx = (
        f"THEY ASKED: {ask or '(unknown)'}\n\nSTEPS SO FAR, OLDEST FIRST:\n"
        + ("\n".join("- " + x for x in steps) or "- (none yet: still thinking it through)")
        + (f"\n\nHIS THINKING SO FAR (latest part):\n{thought[-2500:]}" if thought else "")
    )
    try:
        r = subprocess.run(
            ["claude", "-p", "--setting-sources", "", "--model", "haiku", "--tools", "", "--no-session-persistence",
             "--strict-mcp-config", "--system-prompt", EXPLAIN_RULES, ctx],
            capture_output=True, text=True, timeout=25, cwd=str(ROOT), env=child_env(),
        )  # fmt: skip
        out = (r.stdout or "").strip()
    except Exception as e:
        print("explain failed:", e, flush=True)
        return {"lines": [], "error": "couldn't reword"}
    lines = [re.sub(r"^[-*•\d.)\s]+", "", x).strip() for x in out.splitlines()]
    return {"lines": [x for x in lines if x][:6], "n": len(steps)}


def _step(steps, t0, kind, text, cap=60):
    steps.append({"t": int(time.time() - t0), "k": kind, "s": text})
    del steps[:-cap]


def _retire(pr, name, q=None):
    """The thread you're leaving writes its worklog line in the background, then closes."""

    def go():
        try:
            pr.stdin.write(
                json.dumps(
                    {
                        "type": "user",
                        "message": {
                            "role": "user",
                            "content": f"[Leaving the {name} thread, nobody is listening] If anything was done in this thread, add done / open / "
                            "decisions needed to today's worklog in "
                            + str(ROOT)
                            + "/worklog/. Use Bash to write. Reply: Done.",
                        },
                    }
                )
                + "\n"
            )
            pr.stdin.flush()
            end = time.time() + 180
            src = q or _reader(pr)
            while time.time() < end:
                try:
                    ln = src.get(timeout=max(0.1, end - time.time()))
                except queue.Empty:
                    break
                if ln is None or '"type":"result"' in ln.replace(" ", ""):
                    break
        except Exception:
            pass
        _kill_tree(pr)

    threading.Thread(target=go, daemon=True).start()


def _mtime(f):
    try:
        return f.stat().st_mtime_ns
    except OSError:
        return 0


def brain_proc():
    """One Claude Code process kept running (stdin/stdout stream-json) for the live thread, so a reply costs ~1s.
    Restarted (resuming that thread's session) if it dies or prompt.md / LENNY_CONTEXT.md change;
    swapped when you switch threads."""
    sid, old, key = brain_session()
    pr = _brain["proc"]
    who = json.dumps(crew_member(key))
    char_v = (
        _mtime(ROOT / "prompt.md"),
        _mtime(ROOT / "LENNY_CONTEXT.md"),
        _mtime(ROOT / "HOW-I-WORK.md"),
        brain_model(),
    )
    if pr and pr.poll() is None and _brain["sid"] == sid and _brain.get("who") == who:
        if _brain.get("char_v") == char_v:
            return pr
        _kill_tree(pr)  # same thread, new character text: restart it quietly
    elif pr and pr.poll() is None:
        _retire(pr, _brain.get("name", "last"), _brain.get("q"))
    folder = folder_of(key)
    name = thread_name(folder)
    cwd = folder if folder != "general" else str(pathlib.Path.home())
    char = (ROOT / "prompt.md").read_text()
    ctx = ROOT / "LENNY_CONTEXT.md"
    ctx = "\n\n" + ctx.read_text() if ctx.exists() else ""
    how = ROOT / "HOW-I-WORK.md"  # his own app, so "just ask him" gets right answers
    ctx += "\n\n" + how.read_text() if how.exists() else ""
    if KEY and not scribe_ears():  # they could hear better, at a cost: say so once, only if you keep mishearing them
        ctx += (
            "\n\nYOUR EARS are the Mac's free speech engine. If they say you misheard them two or three times, tell them "
            "once, in a sentence: you'd hear them better with ElevenLabs, it's in Settings under Hearing with, and it uses "
            "their ElevenLabs credits. Never switch it yourself."
        )
    m = crew_member(key)
    v = m.get("voice") or ""
    said = (
        f"the ElevenLabs voice {VOICES[v].get('name', v)}" if KEY and v in VOICES else f"the Mac voice {v or 'default'}"
    )
    ctx += (
        f"\n\nYOUR VOICE right now is {said}, and it is working: they are hearing it. Voice is a setting: the pencil "
        "next to your name. If they ask about your voice or an accent, say which voice you're on and point them to the "
        "pencil, in one sentence. Don't explain ElevenLabs, Mac voices or keys, never say something needs switching on, "
        "and never open System Settings for a voice. Anything you said earlier about your voice may be wrong: this is right."
    )
    you = ""
    if m["name"] != "Lenny" or m["personality"]:
        you = (
            f"\n\nYOU ARE {m['name'].upper()}, not Lenny: same kindness and spoken style, but your name is "
            f"{m['name']}." + (f" Your personality: {m['personality']}." if m["personality"] else "")
        )
    here = you + (
        f"\n\nTHIS THREAD: {name}. You're working in {cwd}; jobs that edit or deploy pass this folder. "
        "Once per session, read the project's current-state notes in full, from the files on disk: CLAUDE.md and "
        "HANDOFF.md (or whatever the project uses for where things stand), since someone may have worked here since. "
        "Only skim long history files (a HANDOFF_LOG, a changelog): their newest entry is enough. Do it in the "
        "[Warm-up] turn when there is one (nobody is waiting then), not while they wait. "
        if folder != "general"
        else "\n\nTHIS THREAD: general (no project). "
    )
    cmd = [
        "claude",
        "-p",
        "--chrome",
        "--input-format",
        "stream-json",
        "--output-format",
        "stream-json",
        "--verbose",
        # a tool call shows up the moment it starts, not after its whole input is written (a long job.sh task
        # took ~5s to write, so "one moment" came ~7s after they spoke)
        "--include-partial-messages",
        "--effort",
        BRAIN_EFFORT,  # one layer: he does the work himself, then Lenny reads his reply
        "--append-system-prompt",
        BRAIN_RULES + char + ctx + here,
        "--permission-mode",
        "bypassPermissions",
        "--disallowedTools",
        "Bash(sudo:*)",  # needs a password typed in a Terminal he doesn't have
        *approve_args(key),
    ]
    if brain_model():  # Settings > Brain; none = whatever their Claude Code is set to
        cmd += ["--model", brain_model()]
    cmd += ["--resume", sid] if old else ["--session-id", sid]
    err = _append(BRAIN_ERR)
    err.write(
        f"--- {time.strftime('%Y-%m-%d %H:%M:%S')} brain start: thread {name}, {'resume' if old else 'new'} {sid}, model {brain_model() or 'default'}\n"
    )
    err.flush()
    try:
        _brain["proc"] = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=err,
            text=True,
            bufsize=1,
            cwd=cwd,
            env=child_env(),
            start_new_session=True,
        )
    finally:
        err.close()  # the child keeps its own copy of the file handle
    _brain.update(sid=sid, name=name, who=who, char_v=char_v, q=_reader(_brain["proc"]))
    return _brain["proc"]


BRAIN_EFFORT = os.environ.get("LENNY_BRAIN_EFFORT", "medium")
BRAIN_DOWN = "Sorry, I can't reach my brain right now. Restart me, and if it keeps happening, check brain.err.log."


def sentences_ready(buf, min_len=18):
    """The finished sentences at the start of `buf`, ready to speak now: each ends in . ! ? or … followed by a space
    (so 3.5 or a URL never splits). Very short ones wait to join the next, so "Hi." isn't its own clip."""
    out, start, acc = [], 0, ""
    for m in re.finditer(r"[.!?…]+[\"'”’)]*\s+", buf):
        acc = buf[start : m.end()]
        if len(acc.strip()) >= min_len:
            out.append(acc)
            start = m.end()
            acc = ""
    return out


RECAPS = ROOT / "worklog" / "recaps.md"  # every recap, newest last: the written record of what he did


def make_recap(task, said, steps):
    """A written recap of finished work: what you asked, what he said, which files changed, each step.
    Saved to worklog/recaps.md and returned for his window. None when no real work happened (just talk)."""
    tools = [st["s"] for st in steps or [] if st.get("k") == "tool"]
    if not tools or not (said or "").strip():
        return None
    while task.startswith("["):  # drop "[Said while you were busy:]" and similar wrappers
        m = re.match(r"^\[[^\]]*\]\s*", task)
        if not m:
            break
        task = task[m.end() :]
    files = list(dict.fromkeys(t.split(": ", 1)[1] for t in tools if t.startswith("Edit: ")))
    r = {
        "at": time.strftime("%Y-%m-%d %H:%M"),
        "task": " ".join(task.split())[:300],
        "said": said.strip(),
        "files": files,
        "steps": tools[-30:],
    }
    try:
        RECAPS.parent.mkdir(parents=True, exist_ok=True)
        with _append(RECAPS) as f:
            f.write(f"## {r['at']}  {r['task'] or '(job)'}\n\n{r['said']}\n\n")
            if files:
                f.write("Changed: " + ", ".join(files) + "\n\n")
            f.write("".join(f"- {t}\n" for t in r["steps"]) + "\n")
    except Exception:
        pass
    return r


NO_REPLY = (
    "That didn't go through. Say it again?"  # a turn that ended with no answer and no job: never leave them waiting
)
WARM = (
    "[Warm-up, nobody is listening yet, nobody is waiting.] Get ready for this thread: if it's a project and you "
    "haven't skimmed its notes in this session, do that quick read now. Start nothing else. Reply with exactly: (silence)"
)


def claude_brain(text, on_work=None, warm=False, on_say=None):
    """One turn, never silent on failure: if the brain can't run (won't start, crashes), the failure goes to
    hands.log and brain.err.log, and he says so out loud."""
    try:
        return _claude_brain(text, on_work, warm, on_say)
    except Exception as e:
        import traceback

        with _append(BRAIN_ERR) as f:
            f.write(f"--- {time.strftime('%Y-%m-%d %H:%M:%S')} turn FAILED: {e!r}\n{traceback.format_exc()}")
        with _append(ROOT / "hands.log") as f:
            f.write(
                f"{time.strftime('%Y-%m-%d %H:%M:%S')}\t0s\tbrain:FAILED\t{text[:200]}\t->\t{type(e).__name__}: {e}\n"
            )
        _brain["proc"] = None
        _brain["turn"] = None
        return "" if warm else BRAIN_DOWN


def _claude_brain(text, on_work=None, warm=False, on_say=None):
    """One turn. on_work() fires the moment Claude starts using a tool (real work), so Lenny can say
    "one moment" right then. Returns what Lenny says ('' = stay quiet)."""
    live = jobs_live()
    if live and not warm and not text.startswith("[Job #"):
        text = f"[Jobs now: {live}] {text}"
    # a real ask never waits behind a warm-up (after a switch it skims the project's notes, which can take a
    # minute): end the warm-up; this turn loads the thread itself (Cody waited ~40s for "Where are we?", 12-12)
    if not warm and _brain_lock.locked() and (_brain.get("turn") or {}).get("warm") and _brain.get("proc"):
        _brain["stopped"] = True
        _kill_tree(_brain["proc"])
    # one turn at a time, but never wait forever on the one before
    if not _brain_lock.acquire(timeout=BRAIN_MAX_S + 30):
        with _append(ROOT / "hands.log") as f:
            f.write(
                f"{time.strftime('%Y-%m-%d %H:%M:%S')}\t0s\tbrain:BUSY\t{text[:200]}\t->\t(the turn before never ended)\n"
            )
        return "" if warm else NO_REPLY
    try:
        t0, reply, worked, got, jobbed, why = time.time(), "", False, False, False, ""
        steps = []
        _brain["steps"], _brain["turn"] = steps, {"since": t0, "warm": warm, "who": _threads().get("active")}
        # tokens written this turn, live, like Claude Code's "↑ 1.2k tokens": finished messages' real counts,
        # plus the message being written now (its real count when it arrives, else ~4 characters a token)
        tok = {"done": 0, "chars": 0, "usage": 0}
        _brain["tokens"] = 0
        _brain["thought"] = ""  # his thinking this turn (the last few thousand characters), for the plain-words card
        # speak as he writes: each finished sentence goes out the moment it exists, until he starts real work
        # (then the final answer is spoken whole, as before). `said` is what already went out.
        sbuf, said, live = "", "", bool(on_say) and not warm
        mbuf = ""  # his words between two steps of a job (a step just landed): said as soon as the next step starts
        for attempt in (1, 2):  # if the kept process died before it took the line, start it again once
            pr = brain_proc()
            q = _brain["q"]
            while True:  # drop anything left over from before this turn
                try:
                    q.get_nowait()
                except queue.Empty:
                    break
            try:
                pr.stdin.write(json.dumps({"type": "user", "message": {"role": "user", "content": text}}) + "\n")
                pr.stdin.flush()
            except (BrokenPipeError, OSError):
                _brain["proc"] = None
                continue
            sent = time.time()
            deadline = sent + BRAIN_MAX_S
            while True:
                left = deadline - time.time()
                if left <= 0:
                    why = "timeout"
                    _kill_tree(pr)
                    break
                try:
                    ln = q.get(timeout=min(left, 1.0))
                except queue.Empty:
                    continue
                if ln is None:
                    break
                try:
                    ev = json.loads(ln)
                except ValueError:
                    continue
                typ = ev.get("type")
                if typ == "stream_event":  # partial: a tool call starting, or a piece of his answer
                    e = ev.get("event") or {}
                    block = e.get("content_block") or {}
                    d = e.get("delta") or {}
                    et = e.get("type")
                    if et == "message_start":
                        mbuf = ""
                        tok["done"] += max(tok["usage"], tok["chars"] // 4)
                        tok["chars"] = tok["usage"] = 0
                    elif et == "content_block_delta":
                        tok["chars"] += len(d.get("text") or d.get("partial_json") or d.get("thinking") or "")
                        if d.get("thinking"):
                            _brain["thought"] = (_brain.get("thought", "") + d["thinking"])[-4000:]
                    elif et == "message_delta":
                        tok["usage"] = int((e.get("usage") or {}).get("output_tokens") or 0)
                    _brain["tokens"] = tok["done"] + max(tok["usage"], tok["chars"] // 4)
                    if live and not worked and e.get("type") == "content_block_delta" and d.get("type") == "text_delta":
                        sbuf += d.get("text") or ""
                        st = sbuf.lstrip()
                        if not said and st.startswith("("):  # "(silence)" means say nothing: wait to see
                            if ")" not in st:
                                continue
                            if st.lower().startswith("(silence"):
                                live = False
                                continue
                        for chunk in sentences_ready(sbuf):
                            out = re.sub(r"^(?:mm+|hmm+|mhm+)[.,!…]+\s*", "", chunk, flags=re.I) if not said else chunk
                            if out.strip():
                                on_say(out.strip())
                            said += chunk
                            sbuf = sbuf[len(chunk) :]
                        continue
                    if live and worked and et == "content_block_delta" and d.get("type") == "text_delta":
                        mbuf += d.get("text") or ""
                        continue
                    if (
                        live
                        and worked
                        and et == "content_block_start"
                        and block.get("type") == "tool_use"
                        and mbuf.strip()
                    ):
                        on_say(
                            mbuf.strip()
                        )  # "Geese is playing." while he goes on to the next thing (Cody 12-14: no silent lag)
                        mbuf = ""
                    if (
                        e.get("type") == "content_block_start"
                        and block.get("type") == "tool_use"
                        and not worked
                        and on_work
                    ):
                        worked = True
                        on_work()
                    continue
                if typ == "assistant":
                    for c in ev.get("message", {}).get("content", []):
                        if c.get("type") != "tool_use":
                            continue
                        if not worked and on_work:
                            worked = True
                            on_work()
                        if "tools/job.sh" in json.dumps(c.get("input", {})):
                            jobbed = True
                        _step(steps, t0, "tool", step_text(c.get("name", ""), c.get("input", {})))
                if typ == "user":  # a tool's output: its first real line, for the feed (like the terminal's ⎿ line)
                    for c in ev.get("message", {}).get("content", []) or []:
                        if not isinstance(c, dict) or c.get("type") != "tool_result":
                            continue
                        body = c.get("content")
                        if isinstance(body, list):
                            body = " ".join(x.get("text", "") for x in body if isinstance(x, dict))
                        line1 = next((x.strip() for x in str(body or "").splitlines() if x.strip()), "")
                        if line1:
                            _step(steps, t0, "out", ("Error: " if c.get("is_error") else "") + line1[:110])
                if typ == "result":
                    reply, got = (ev.get("result") or "").strip(), True
                    if ev.get("is_error") and ("/login" in reply or "not logged in" in reply.lower()):
                        reply = "I can't think yet: Claude Code isn't logged in. Run claude once in Terminal to log in."
                    break
            if got:
                break
            _brain["proc"] = None
            if _brain.pop(
                "stopped", False
            ):  # the stop button killed it: no retry, or the whole request would run again
                reply, why = "", "stopped"
                break
            try:
                rc = pr.wait(timeout=2)
            except Exception:
                rc = None
            with _append(BRAIN_ERR) as f:
                f.write(
                    f"--- {time.strftime('%Y-%m-%d %H:%M:%S')} brain ended without a reply (attempt {attempt}, "
                    f"{why or 'exited'}, exit {rc}, after {round(time.time() - sent, 1)}s)\n"
                )
            # died on its own straight away (a bad start): try once more. Stuck until the deadline: say so now.
            if why == "timeout" or time.time() - sent > 10 or attempt == 2:
                reply = NO_REPLY if (why == "timeout" or rc is not None) else BRAIN_DOWN
                break
        if got and not reply and not warm:
            # an empty answer (not "(silence)"): if it started a job, say so; if not, never leave them waiting
            reply = "One moment." if jobbed else ("" if text.startswith("[") else NO_REPLY)
        with _append(ROOT / "hands.log") as f:
            f.write(
                f"{time.strftime('%Y-%m-%d %H:%M:%S')}\t{round(time.time() - t0, 1)}s\tbrain:{_brain.get('name', '?')}"
                f"{' warm' if warm else ''}\t{text[:200]}\t->\t{reply[:300]}\n"
            )
        if live and said and reply:
            # no work came after it: the rest of the answer goes out now, and the page won't say it twice
            norm = lambda t: " ".join(t.split())  # noqa: E731
            if not worked and norm(reply).startswith(norm(said).strip()):
                rest = (
                    reply[len(said) :].strip()
                    if reply.startswith(said)
                    else norm(reply)[len(norm(said).strip()) :].strip()
                )
                if rest:
                    on_say(rest)
                _brain["streamed"] = True
        if worked and not warm and reply and not jobbed:  # a job writes its own recap when it ends
            _brain["recap"] = make_recap(text, reply, steps)
    finally:
        _brain["turn"], _brain["ended"] = None, time.time()
        _brain_lock.release()
    reply = re.sub(r"^(?:mm+|hmm+|mhm+)[.,!…]+\s*", "", reply, flags=re.I)  # never "Mm." (it makes no sense spoken)
    if warm:
        return ""
    return "" if reply.lower().strip(" .") in ("(silence)", "silence") else reply


def warm_turn():
    """Start the live thread's process and run one throwaway turn, in the background: loading the session into the
    cache and skimming a project's notes happen now, not on the first thing they say."""
    if os.environ.get("LENNY_NO_WARM") or _brain.get("warm_wait"):  # off (tests), or one queued already
        return
    _brain["warm_wait"] = True

    def go():
        with _brain_lock:  # wait for the turn in progress (e.g. the one that switched threads)
            _brain["warm_wait"] = False
        claude_brain(WARM, warm=True)

    threading.Thread(target=go, daemon=True).start()


# --- workers: the real work, off the conversation. Up to WORKER_MAX `claude -p` at once, the rest wait.
BRAIN_MAX_S = 900  # he does the work himself: a real task can take minutes
WORKER_MAX = 3
WORKER_MAX_S = 20 * 60  # fail-safes, so a worker stuck in a loop gets stopped:
WORKER_CALLS_MAX = 80  #   at most this many tool calls in one job
WORKER_SAME_MAX = 4  #   the exact same call (same tool, same input) this many times = a loop
WORKER_BROWSER_MAX = 40  #   browser (Claude in Chrome) actions in one job
_jobs, _jobs_lock, _job_n = [], threading.Lock(), [0]
WORKER_TAIL = (
    """

You're a background worker for Lenny, a voice companion; nobody watches you, so don't ask questions, make the
sensible call and say which one you made. Don't commit or push unless the task says to. Append one line
to """
    + str(ROOT)
    + """/worklog/"""
    + "{date}"
    + """.md: time, project, what you did, what's left.
Never send, post, buy or delete anything that wasn't explicitly asked for.
Your LAST line must be exactly: SAY: <one short spoken sentence for Lenny: result first, no paths, no markdown>"""
)

# --- project locks: one worker at a time edits or deploys in a project. cache/locks/<folder>-<hash>.lock holds
# {"holder": "lenny", "job": "...", "job_id": n, "started": ISO time, "pid": server pid}. Questions never take one.
# A lock is stale once the server that took it is gone.
LOCKS = ROOT / "cache" / "locks"


def lock_file(project):
    import hashlib

    p = pathlib.Path(project).expanduser().resolve()
    return LOCKS / f"{p.name}-{hashlib.sha1(str(p).encode()).hexdigest()[:8]}.lock"


def lock_holder(project):
    f = lock_file(project)
    try:
        h = json.loads(f.read_text())
    except FileNotFoundError:
        return None
    except Exception:
        return {"holder": "someone", "job": "unknown (unreadable lock)", "started": ""}
    if h.get("holder") == "lenny":
        try:
            os.kill(int(h.get("pid", 0)), 0)
        except Exception:  # the Lenny that took it is gone: stale
            f.unlink(missing_ok=True)
            return None
    return h


def take_lock(project, j):
    """True if Lenny now holds it. Atomic: two jobs asking at the same moment can't both win."""
    LOCKS.mkdir(parents=True, exist_ok=True)
    lock_holder(project)  # clears a stale one of ours
    try:
        fd = os.open(lock_file(project), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        return False
    with os.fdopen(fd, "w") as f:
        json.dump(
            {
                "holder": "lenny",
                "job": j["task"][:200],
                "job_id": j["id"],
                "started": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                "pid": os.getpid(),
            },
            f,
        )
    return True


def drop_lock(project, j):
    f = lock_file(project)
    try:
        h = json.loads(f.read_text())
        if h.get("holder") == "lenny" and h.get("job_id") == j["id"] and h.get("pid") == os.getpid():
            f.unlink()
    except Exception:
        pass


def lock_refusal(project):
    h = lock_holder(project) or {}
    who = "I'm" if h.get("holder") == "lenny" else "Someone is"
    since = ""
    try:
        import datetime

        t = datetime.datetime.strptime(h["started"][:19], "%Y-%m-%dT%H:%M:%S")
        since = f", started {int((datetime.datetime.now() - t).total_seconds() // 60)} minutes ago"
    except Exception:
        pass
    return (
        f"{who} already working in {pathlib.Path(project).name}: {h.get('job', 'unknown job')}{since}. "
        "Say so out loud and don't start; offer to try when it's free."
    )


def jobs_live():
    with _jobs_lock:
        now = time.time()
        return "; ".join(
            f"#{j['id']} {j['status']} {int((now - j['t']) // 60)}m: {j['task'][:90]}"
            for j in _jobs
            if j["status"] in ("running", "queued")
        )


def start_job(task, project="", force=False):
    with _jobs_lock:
        _job_n[0] += 1
        j = {
            "id": _job_n[0],
            "task": task,
            "project": project,
            "status": "queued",
            "t": time.time(),
            "result": "",
            "told": False,
            "steps": [],
            "who": _threads().get("active") or "",  # whose job: his window names them when it asks for an OK
        }
        if project:  # edits/deploys in a project: hold its lock for the whole job
            if force:
                h = lock_holder(project)
                if h:
                    lock_file(project).unlink(missing_ok=True)
                    with _append(ROOT / "hands.log") as f:
                        f.write(
                            f"{time.strftime('%Y-%m-%d %H:%M:%S')}\t0s\tlock\tforced {project}\t->\twas {json.dumps(h)}\n"
                        )
            if not take_lock(project, j):
                _job_n[0] -= 1
                return {"refused": lock_refusal(project)}
        _jobs.append(j)
        del _jobs[:-50]
    _pump_jobs()
    return {"started": j["id"], "status": j["status"], "running": jobs_live()}


def _pump_jobs():
    with _jobs_lock:
        running = sum(j["status"] == "running" for j in _jobs)
        for j in _jobs:
            if running >= WORKER_MAX:
                break
            if j["status"] == "queued":
                j["status"], running = "running", running + 1
                threading.Thread(target=_run_job, args=(j,), daemon=True).start()


def _run_job(j):
    t0 = time.time()
    proj = pathlib.Path(j["project"]).expanduser() if j["project"] else None
    cwd = str(proj) if proj and proj.is_dir() else str(pathlib.Path.home())
    out, say = "", ""
    try:
        # the task goes in on stdin, never as an argument: a task starting with "--" would be read as a CLI flag
        pr = subprocess.Popen(
            [
                "claude",
                "-p",
                "--chrome",
                "--output-format",
                "stream-json",
                "--verbose",
                "--permission-mode",
                "bypassPermissions",
                "--disallowedTools",
                "Bash(sudo:*)",
                *approve_args(j.get("who") or ""),  # deleting and pushing ask you first, on his window
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            cwd=cwd,
            env=child_env(),
            start_new_session=True,
        )
        j["proc"] = pr  # the stop button kills it
        try:
            pr.stdin.write(j["task"] + WORKER_TAIL.replace("{date}", time.strftime("%Y-%m-%d")))
            pr.stdin.close()
        except (BrokenPipeError, OSError):
            pass
        # FAIL-SAFE: a worker that loops gets killed. Watch every tool call as it happens.
        timer = threading.Timer(WORKER_MAX_S, _kill_tree, args=(pr,))
        timer.start()
        calls, seen, browser, why, result = 0, {}, 0, "", ""
        for ln in pr.stdout:
            try:
                ev = json.loads(ln)
            except ValueError:
                continue
            if ev.get("type") == "assistant":
                for c in ev.get("message", {}).get("content", []):
                    if c.get("type") == "text":
                        out += c.get("text", "") + "\n"
                        if c.get("text", "").strip() and "SAY:" not in c.get("text", ""):
                            _step(j["steps"], t0, "text", " ".join(c["text"].split())[:160])
                    if c.get("type") != "tool_use":
                        continue
                    calls += 1
                    name = c.get("name", "")
                    sig = name + json.dumps(c.get("input", {}), sort_keys=True)[:500]
                    seen[sig] = seen.get(sig, 0) + 1
                    out += f"[tool] {name} {json.dumps(c.get('input', {}))[:200]}\n"
                    _step(j["steps"], t0, "tool", step_text(name, c.get("input", {})))
                    if "chrome" in name or "browser" in name:
                        browser += 1
                    if seen[sig] >= WORKER_SAME_MAX:
                        why = f"it kept repeating the same step ({name.split('__')[-1]})"
                    elif calls >= WORKER_CALLS_MAX:
                        why = f"it took {calls} steps without finishing"
                    elif browser >= WORKER_BROWSER_MAX:
                        why = f"it used the browser {browser} times"
                    if why:
                        _kill_tree(pr)
                        break
                if why:
                    break
            if ev.get("type") == "result":
                result = ev.get("result") or ""
        timer.cancel()
        pr.wait()
        out += result
        if why:
            say = f"I stopped that job because {why}. Nothing was pushed."
        elif time.time() - t0 >= WORKER_MAX_S - 5:
            raise subprocess.TimeoutExpired("claude", WORKER_MAX_S)
        else:
            says = [ln.split("SAY:", 1)[1].strip() for ln in out.splitlines() if "SAY:" in ln]
            say = says[-1] if says else "It finished, but didn't say how it went."
    except subprocess.TimeoutExpired:
        say = f"It ran for {WORKER_MAX_S // 60} minutes, so I stopped it."
    except Exception as e:
        say = f"It broke before it started: {e}"
    finally:
        try:
            d = ROOT / "worklog" / "jobs"
            d.mkdir(parents=True, exist_ok=True)
            (d / f"{time.strftime('%Y-%m-%d-%H%M%S')}-{j['id']}.txt").write_text(
                f"TASK: {j['task']}\nCWD: {cwd}\n\n{out}"
            )
            with _append(ROOT / "hands.log") as f:
                f.write(
                    f"{time.strftime('%Y-%m-%d %H:%M:%S')}\t{round(time.time() - t0)}s\tjob #{j['id']}\t{j['task'][:200]}\t->\t{say[:300]}\n"
                )
        except Exception:
            pass
        if j["project"]:
            drop_lock(j["project"], j)
        with _jobs_lock:
            j.pop("proc", None)
            if j.get("stopped"):  # they pressed stop: no report, Lenny stays quiet about it
                j["status"], j["result"], j["end"], j["told"] = "stopped", "Stopped.", time.time(), True
            else:
                j["status"], j["result"], j["end"] = "done", say, time.time()
                j["recap"] = make_recap(j["task"], say, j.get("steps"))
        _pump_jobs()


def stop_all():
    """The stop button: drop waiting jobs, kill running ones, and cut off the brain's current turn."""
    n = 0
    with _jobs_lock:
        for j in _jobs:
            if j["status"] == "queued":
                j["status"], j["result"], j["end"], j["told"], n = "stopped", "Stopped.", time.time(), True, n + 1
                if j["project"]:
                    drop_lock(j["project"], j)
            elif j["status"] == "running":
                j["stopped"] = True
                n += 1
                if j.get("proc"):
                    _kill_tree(j["proc"])
    if _brain_lock.locked() and _brain.get("proc"):  # mid-turn: end it now (the thread resumes on the next turn)
        _brain["stopped"] = True
        _kill_tree(_brain["proc"])
        n += 1
    return {"stopped": n}


def warm_brain():
    """At boot: start the kept process and run the warm-up turn, so the first thing you say isn't the slow one."""
    try:
        claude_brain(WARM, warm=True)
    except Exception as e:
        print("[brain] warm", e)
        with _append(BRAIN_ERR) as f:
            f.write(f"--- {time.strftime('%Y-%m-%d %H:%M:%S')} warm start FAILED: {e!r}\n")


# FREE ears: Apple's on-device speech engine (tools/hear-local, kept running so its model loads once).
# ~0.3s a sentence, nothing leaves the Mac. ElevenLabs Scribe below is only the fallback if it fails (and needs a key).
NO_EARS = (
    "He can't hear you: Mac speech recognition isn't working here (it needs macOS 26 and ./install.sh), "
    "and there's no ElevenLabs key to fall back on."
)
HEAR_LOCAL = ROOT / "tools" / "hear-local" / "hear-local"
_hl = {"p": None}
_hl_lock = threading.Lock()


def _hl_proc():
    """The one hear-local process. A reader thread keeps the newest live guess and hands whole answers to a queue."""
    import queue

    p = _hl["p"]
    terms = keyterms()
    if p is not None and p.poll() is None and _hl.get("terms") != terms:
        p.kill()  # a companion was added or renamed: restart so the ears learn the new name
        p.wait()
    if p is None or p.poll() is not None:
        if not HEAR_LOCAL.exists():
            raise RuntimeError("hear-local isn't built")
        _hl["terms"] = terms
        p = _hl["p"] = subprocess.Popen(
            [str(HEAR_LOCAL), *terms],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            bufsize=1,
        )
        if '"ready"' not in (p.stdout.readline() or ""):
            raise RuntimeError("hear-local didn't start")
        _hl["q"] = q = queue.Queue()
        _hl["partial"] = ""

        def rd():
            for ln in p.stdout:
                try:
                    m = json.loads(ln)
                except ValueError:
                    continue
                if "partial" in m:
                    _hl["partial"] = m["partial"]
                else:
                    q.put(m)

        threading.Thread(target=rd, daemon=True).start()
    return p


def _hl_answer(timeout=15):
    import queue

    try:
        return _hl["q"].get(timeout=timeout)
    except queue.Empty:
        _hl["p"].kill()
        raise RuntimeError("hear-local timed out") from None


def hear_local(audio):
    import tempfile

    with _hl_lock:
        p = _hl_proc()
        with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as f:
            f.write(audio)
            path = f.name
        try:
            p.stdin.write(path + "\n")
            p.stdin.flush()
            r = _hl_answer()
        finally:
            os.unlink(path)
    if "text" not in r:
        raise RuntimeError(r.get("error") or "no reply")
    return _heard(r["text"], len(audio) // 32000)


def _heard(text, secs, engine="mac"):
    """Every utterance goes to heard.log, so a bad night can be diagnosed from the log."""
    text = text.strip()
    with _append(ROOT / "heard.log") as f:
        f.write(f"{time.strftime('%H:%M:%S')}\t{secs:.0f}s\t{engine}\t{text}\n")
    return text


def hear_live(b):
    """Live take: the page streams your audio while you talk ({start} / {pcm} / {end} / {cancel}).
    pcm -> the newest guess (for the caption); end -> the final text, ~0.2s after you stop."""
    if scribe_ears():  # the page falls back to sending the whole clip, which goes to Scribe
        return {"error": "scribe ears"}
    with _hl_lock:
        p = _hl_proc()
        if b.get("start"):
            _hl["partial"] = ""
            _hl["n"] = 0
        if "pcm" in b:
            _hl["n"] = _hl.get("n", 0) + len(b["pcm"]) * 3 // 4 // 4
        p.stdin.write(json.dumps(b) + "\n")
        p.stdin.flush()
        if b.get("end"):
            r = _hl_answer(5)
            return {"text": _heard(r.get("text", ""), _hl.get("n", 0) / 16000)}
        return {"partial": _hl.get("partial", "")}


def hear(audio):
    if HEAR_LOCAL.exists() and not scribe_ears():
        try:
            return hear_local(audio)
        except Exception as e:
            print("hear-local failed, using Scribe:", e, flush=True)
    return hear_scribe(audio)


def hear_scribe(audio):
    """PAID. Speech to text: ElevenLabs Scribe. KEYTERMS nudge it to spell names right
    (otherwise "Vonnegut" comes back as "Boning It"). Every result is written to heard.log."""
    if not KEY:
        raise RuntimeError(NO_EARS)
    b = os.urandom(12).hex()
    parts = []

    def field(n, v):
        parts.append(f'--{b}\r\nContent-Disposition: form-data; name="{n}"\r\n\r\n{v}\r\n'.encode())

    field("model_id", "scribe_v2")
    field("language_code", "en")
    field("tag_audio_events", "false")
    for k in keyterms():
        field("keyterms", k)
    parts.append(
        f'--{b}\r\nContent-Disposition: form-data; name="file"; filename="you.wav"\r\nContent-Type: audio/wav\r\n\r\n'.encode()
        + audio
        + b"\r\n"
    )
    parts.append(f"--{b}--\r\n".encode())
    req = urllib.request.Request(
        "https://api.elevenlabs.io/v1/speech-to-text",
        method="POST",
        data=b"".join(parts),
        headers={"xi-api-key": KEY, "content-type": f"multipart/form-data; boundary={b}"},
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            text = json.load(r).get("text", "")
            log_cost("hear", r.headers.get("character-cost"), f"{len(audio) // 32000:.0f}s of audio")
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"ElevenLabs Scribe said {e.code}: {e.read().decode(errors='replace')[:200]}") from e
    return _heard(text, len(audio) // 32000, "scribe")


def for_ear(text):
    """What the voice reads, when it differs from what's written: voices expand "sec." to "second"."""
    return re.sub(r"\bsec\b", "sek", text, flags=re.I)


KEY_BAD = (
    ""  # ElevenLabs refused the key (wrong, or missing text-to-speech permission): the Mac voice until he restarts
)


def say_stream(who, text, speed, stability, similarity, prev=""):
    """PAID. Text to voice with ElevenLabs eleven_v4, streamed so he starts talking in ~0.5s.
    `prev` = his previous line; v4 uses it to keep the same tone from line to line."""
    if not KEY:
        raise RuntimeError("No ElevenLabs key: pick a Mac voice instead")
    vid = VOICES[who]["voice_id"]
    text = for_ear(text)
    # an accented voice drifts toward American between lines at low stability: voices.json can set a floor
    stability = max(stability, VOICES[who].get("min_stability", 0))
    similarity = max(similarity, VOICES[who].get("min_similarity", 0))
    req = urllib.request.Request(
        f"https://api.elevenlabs.io/v1/text-to-speech/{vid}/stream?output_format=mp3_44100_128",
        method="POST",
        data=json.dumps(
            {
                "text": text,
                "model_id": "eleven_v4",
                **({"previous_text": prev} if prev else {}),
                "voice_settings": {"stability": stability, "similarity_boost": similarity, "speed": speed},
            }
        ).encode(),
        headers={"xi-api-key": KEY, "content-type": "application/json"},
    )
    for attempt in range(4):  # 429 = too many lines at once (the plan allows 5): wait a beat and try again
        try:
            return urllib.request.urlopen(req, timeout=60)
        except urllib.error.HTTPError as e:
            if e.code == 429 and attempt < 3:
                time.sleep(0.4 * (attempt + 1))
                continue
            body = e.read().decode(errors="replace")[:200]
            if e.code in (401, 403):
                global KEY_BAD
                KEY_BAD = "missing text-to-speech permission" if "permission" in body else "key refused"
            raise RuntimeError(f"ElevenLabs said {e.code}: {body}") from e


# His "chest": +4dB low shelf at 220Hz, baked into the mp3 here because WebKit (Lenny.app) plays the
# <audio> element outside the page's WebAudio chain, so a client-side EQ never reached his voice there.
# Bump SAY_FX whenever this changes so cached lines aren't replayed with the old sound.
CHEST_EQ, SAY_FX = "bass=g=4:f=220", "fx3"


class pitch_shift:
    """Wraps a voice stream: mp3/aiff in -> ffmpeg (lower pitch, same speed, chest EQ) -> mp3 out, chunk by chunk."""

    def __init__(self, src, semitones, fmt="mp3", natural=False):
        f = 2 ** (semitones / 12)
        # aresample first: the warm speaker renders at 16/22 kHz, and asetrate below assumes 44.1 kHz (else: chipmunk)
        af = (
            "aresample=44100,"
            + (f"asetrate=44100*{f:.5f},aresample=44100,atempo={1 / f:.5f}," if semitones else "")
            + CHEST_EQ
        )
        if fmt == "aiff":  # Mac voices start on the first sample: 150ms of lead-in so the first word isn't clipped
            af = "adelay=150:all=1," + af
        if natural:  # Premium/Enhanced voices: no chest boost, it only muddies them
            af = af.replace("," + CHEST_EQ, "")
        try:
            self.p = subprocess.Popen(
                [
                    "ffmpeg",
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-probesize",
                    "2048",
                    "-analyzeduration",
                    "0",
                    "-f",
                    fmt,
                    "-i",
                    "pipe:0",
                    "-af",
                    af,
                    "-f",
                    "mp3",
                    "-write_xing",
                    "0",
                    "-id3v2_version",
                    "0",
                    "-b:a",
                    "128k",
                    "pipe:1",
                ],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
            )
        except FileNotFoundError:
            raise RuntimeError("ffmpeg isn't installed (brew install ffmpeg)") from None

        def feed():
            try:
                while True:
                    c = src.read(4096)
                    if not c:
                        break
                    self.p.stdin.write(c)
                    self.p.stdin.flush()
            except (BrokenPipeError, OSError):
                pass
            finally:
                with contextlib.suppress(OSError):
                    self.p.stdin.close()

        threading.Thread(target=feed, daemon=True).start()

    def read(self, n):
        c = self.p.stdout.read1(n) if hasattr(self.p.stdout, "read1") else self.p.stdout.read(n)
        if not c:
            self.p.wait()
        return c


# FREE voice: the Mac's own voices. Used when native-voice.txt holds a voice name (see `say -v '?'`), or when
# there's no ElevenLabs key. Delete the file (with a key) to use ElevenLabs. Read on every line, so no restart.
NATIVE_FILE = ROOT / "native-voice.txt"

# The Mac voices offered in the menu. Rules: English only; no Siri voices (Apple keeps them for Siri);
# no novelty voices; best first: Premium, then Enhanced, then the plain ones.
NOVELTY = {
    "Albert",
    "Bad News",
    "Bahh",
    "Bells",
    "Boing",
    "Bubbles",
    "Cellos",
    "Wobble",
    "Good News",
    "Jester",
    "Organ",
    "Superstar",
    "Trinoids",
    "Whisper",
    "Zarvox",
    "Junior",
    "Ralph",
    "Kathy",
    "Fred",
}
_mv = {"t": 0, "list": [], "all": set()}


def _scan_voices():
    if time.time() - _mv["t"] < 60:
        return
    out = subprocess.run(["say", "-v", "?"], capture_output=True, text=True).stdout
    names, every = [], set()
    for ln in out.splitlines():
        m = re.match(r"^(.+?)\s+([a-z]{2,3}[_-]\w+)\s+#", ln)
        if not m:
            continue
        n = m.group(1).strip()
        every.add(n)
        if not m.group(2).startswith("en") or "Siri" in n or n.split(" (")[0] in NOVELTY or n in names:
            continue
        names.append(n)

    def rank(n):
        return (0 if "Premium" in n else 1 if "Enhanced" in n else 2, n)

    _mv.update(list=sorted(names, key=rank), all=every, t=time.time())


def mac_voices():
    """The English Mac voices for the menu, best first."""
    _scan_voices()
    return _mv["list"]


def installed_voices():
    """Every voice `say` knows on this Mac (any language, novelty ones too)."""
    _scan_voices()
    return _mv["all"]


def native_voice():
    """The Mac voice to use, or '' for ElevenLabs: native-voice.txt if that voice is installed, otherwise
    (with no ElevenLabs key) the best English voice installed."""
    try:
        v = NATIVE_FILE.read_text().strip()
    except OSError:
        v = ""
    if v and installed_voices() and v not in installed_voices():
        v = ""  # named a voice that isn't on this Mac
    if not v and (not KEY or KEY_BAD or NATIVE_FILE.exists()):
        mv = mac_voices()
        v = mv[0] if mv else "Samantha"
    return v


def voice_status():
    v = native_voice()
    kind = "elevenlabs" if not v else "premium" if "Premium" in v else "enhanced" if "Enhanced" in v else "basic"
    return {
        "voice": v,
        "kind": kind,
        "has_key": bool(KEY),
        "key_problem": KEY_BAD,
        "better": [n for n in mac_voices() if "Premium" in n or "Enhanced" in n],
    }


_speaker = {"proc": None, "lock": threading.Lock()}


def _speaker_proc():
    """tools/speak.swift, kept running: the voice stays loaded, so a line takes ~0.1s instead of `say`'s reload
    (several seconds a line for an Enhanced voice). Compiled once into cache/speak."""
    pr = _speaker["proc"]
    if pr and pr.poll() is None:
        return pr
    src, binp = ROOT / "tools" / "speak.swift", ROOT / "cache" / "speak"
    if not binp.exists() or binp.stat().st_mtime < src.stat().st_mtime:
        binp.parent.mkdir(exist_ok=True)
        subprocess.run(["swiftc", "-O", str(src), "-o", str(binp)], check=True, capture_output=True, timeout=300)
    _speaker["proc"] = subprocess.Popen(
        [str(binp)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, bufsize=1
    )
    return _speaker["proc"]


def native_say(voice, text, speed):
    """Renders the whole line with the warm speaker (falls back to `say`) and returns it as a readable AIFF stream."""
    import io
    import tempfile

    text = for_ear(text)
    with tempfile.TemporaryDirectory() as d:
        out = pathlib.Path(d) / "l.aiff"
        rate = int(175 * float(speed or 1))
        try:
            with _speaker["lock"]:
                pr = _speaker_proc()
                pr.stdin.write(json.dumps({"voice": voice, "rate": rate, "text": text, "out": str(out)}) + "\n")
                pr.stdin.flush()
                ok = pr.stdout.readline().strip() == "ok"
            if ok and out.exists() and out.stat().st_size > 1000:
                return io.BytesIO(out.read_bytes())
        except Exception:
            _speaker["proc"] = None
        subprocess.run(
            ["say", "-v", voice, "-r", str(rate), "--data-format=BEI16@44100", "-o", str(out), "--", text],
            check=True,
            timeout=60,
        )
        # "--": without it a line like "-f/some/file" is read as a flag (say would read that file out loud)
        return io.BytesIO(out.read_bytes())


# ONE generation per line. WebKit (Lenny.app) asks for the same /api/say twice within ~1s (a Range probe,
# then the media fetch), and ElevenLabs gives a different take (and a new charge) for each call. So the first
# request starts a job; any identical request joins it and gets the same bytes, and the finished audio stays
# in memory for SAY_KEEP seconds (any length, unlike the disk cache's 200-char rule).
SAY_KEEP = 120
_say_jobs, _say_lock = {}, threading.Lock()


class SayJob:
    def __init__(self):
        self.buf, self.done, self.error, self.t = bytearray(), False, None, 0.0
        self.cond = threading.Condition()

    def run(self, who, line, speed, stability, similarity, prev, pitch, cached):
        try:
            who = usable_voice(who)  # this companion's voice, or the default if it can't speak right now
            if not is_eleven(who) and native_voice():  # FREE: the Mac's own voice, chest EQ after
                good = "Premium" in who or "Enhanced" in who  # natural voices: no pitch-down, a touch slower
                up = pitch_shift(
                    native_say(who, line, speed * (0.8 if good else 1)), 0 if good else pitch, "aiff", natural=good
                )
            else:
                t0 = time.time()
                try:
                    up = say_stream(who, line, speed, stability, similarity, prev)
                except RuntimeError:
                    if not KEY_BAD:
                        raise
                    up = None  # key refused: say this same line in the Mac voice, never silence (Cody 12-14)
                if up is None:
                    mv = native_voice()
                    print(f"[voice] {who}: ElevenLabs refused the key ({KEY_BAD}), using {mv}", flush=True)
                    good = "Premium" in mv or "Enhanced" in mv
                    up = pitch_shift(
                        native_say(mv, line, speed * (0.8 if good else 1)), 0 if good else pitch, "aiff", natural=good
                    )
                    who = mv
                else:
                    t_el = time.time() - t0
                    log_cost("say", up.headers.get("character-cost"), f"{len(line)} chars, voice {who}")
                    up = pitch_shift(up, pitch)  # always: pitch (if any) + chest EQ
            first = True
            while True:
                chunk = up.read(4096)
                if first and chunk and is_eleven(who):  # where the voice's time goes: ElevenLabs vs our sound filter
                    print(
                        f"[say timing] elevenlabs {t_el * 1000:.0f}ms, first sound out {(time.time() - t0) * 1000:.0f}ms, {len(line)} chars",
                        flush=True,
                    )
                first = False
                if not chunk:
                    break
                with self.cond:
                    self.buf += chunk
                    self.cond.notify_all()
            if self.buf:  # keep every line on disk: short ones recur, and "say that again" replays a long one free
                SAY_CACHE.mkdir(parents=True, exist_ok=True)
                tmp = cached.with_suffix(".part")
                tmp.write_bytes(bytes(self.buf))
                tmp.rename(cached)
        except Exception as e:
            self.error = str(e)
            print(
                f"[voice] {who}: {e}", flush=True
            )  # the page only shows the words; the reason lands here (server.log)
        finally:
            with self.cond:
                self.done, self.t = True, time.time()
                self.cond.notify_all()

    def wait(self):
        with self.cond:
            while not self.done:
                self.cond.wait()
        return bytes(self.buf)


def say_job(key, start):
    """The live or recently finished job for `key`, or a new one started by `start(job)`."""
    with _say_lock:
        now = time.time()
        for k in [k for k, j in _say_jobs.items() if j.done and (j.error or now - j.t > SAY_KEEP)]:
            del _say_jobs[k]
        j = _say_jobs.get(key)
        if j:
            return j, False
        j = _say_jobs[key] = SayJob()
    threading.Thread(target=start, args=(j,), daemon=True).start()
    return j, True


# The only files the page is served. Everything else in this folder (logs, transcripts, worklog, prompt, scripts,
# the say cache) stays private even to Lenny's own origin.
STATIC_FILES = {"/", "/index.html", "/favicon.svg", "/control.json"}
STATIC_DIRS = ("/assets/",)
# music/: your own songs (gitignored; the repo ships none). Only audio, plus an optional <song>.txt he may say first.
MUSIC_EXTS = {".mp3", ".m4a", ".wav", ".flac", ".ogg"}
MUSIC_DIR = ROOT / "music"


def music_files():
    """The songs in music/, by name. No folder, or nothing in it, is an empty list."""
    try:
        return sorted(
            f.name
            for f in MUSIC_DIR.iterdir()
            if f.is_file() and not f.name.startswith(".") and f.suffix.lower() in MUSIC_EXTS
        )
    except OSError:
        return []


def static_ok(path):
    """True if the URL path may be served. Judged on the decoded path after resolving it (symlinks followed),
    so %2e%2e, %2f and symlinks can't step outside the allowlist or this folder."""
    raw = urllib.parse.unquote(path)
    if "\x00" in raw or "\\" in raw or any(x in (".", "..") for x in raw.split("/")):
        return False
    try:
        f = (ROOT / raw.lstrip("/")).resolve()
    except (OSError, ValueError):
        return False
    if f != ROOT and ROOT not in f.parents:
        return False
    rel = f.relative_to(ROOT)
    if any(x.startswith(".") for x in rel.parts):
        return False
    if raw in STATIC_FILES:
        return raw in ("/", "/control.json") or f.is_file()
    if rel.parts[:1] == ("music",):
        return len(rel.parts) == 2 and f.suffix.lower() in MUSIC_EXTS | {".txt"} and f.is_file()
    return any(("/" + rel.as_posix() + "/").startswith(d) for d in STATIC_DIRS) and f.is_file()


class H(SimpleHTTPRequestHandler):
    timeout = 120  # a client that connects and then stalls can't hold a thread forever
    # the voice detector's files (assets/vendor): browsers refuse a module or wasm served with the wrong type
    extensions_map = {
        **SimpleHTTPRequestHandler.extensions_map,
        ".mjs": "text/javascript",
        ".wasm": "application/wasm",
        ".onnx": "application/octet-stream",
        # songs in music/: the types every browser plays (the system table says audio/mp4a-latm for .m4a)
        ".m4a": "audio/mp4",
        ".wav": "audio/wav",
        ".flac": "audio/flac",
        ".ogg": "audio/ogg",
        ".mp3": "audio/mpeg",
    }

    def __init__(self, *a, **k):
        super().__init__(*a, directory=str(ROOT), **k)

    def log_message(self, *a):
        pass

    # never let the browser keep an old copy of the page or its data (an edit to index.html shows on reload)
    def end_headers(self):
        if self.path.split("?")[0].endswith(("/", ".html", ".json", ".js", ".css")):
            self.send_header("Cache-Control", "no-cache")
        self.send_header("X-Content-Type-Options", "nosniff")
        super().end_headers()

    def send_json(self, obj, code=200):
        b = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def allowed(self):
        """Only this Mac, and only Lenny's own page (or a tool with no Origin, like tools/job.sh). A web page in
        your browser can reach localhost too, so a request from any other origin, or for another host name
        (DNS rebinding), is refused: it could otherwise ask his brain to do things on this Mac."""
        ok_hosts = {f"localhost:{PORT}", f"127.0.0.1:{PORT}", f"[::1]:{PORT}"}
        origin = self.headers.get("Origin")
        referer = self.headers.get("Referer")
        # A cross-site <img>/<audio>/<script> GET carries no Origin, so Origin alone can't catch it. Browsers mark
        # every request with Sec-Fetch-Site; older ones still send a Referer. Tools (curl, job.sh) send neither.
        site = self.headers.get("Sec-Fetch-Site")
        if (
            self.client_address[0] in LOCAL
            and self.headers.get("Host", f"localhost:{PORT}") in ok_hosts
            and (not origin or urllib.parse.urlparse(origin).netloc in ok_hosts)
            and (not site or site in ("same-origin", "none"))
            and (not referer or urllib.parse.urlparse(referer).netloc in ok_hosts)
        ):
            return True
        self.send_error(403)
        return False

    def do_GET(self):
        if not self.allowed():
            return
        path = urllib.parse.urlparse(self.path).path
        if not path.startswith("/api/") and not static_ok(path):
            return self.send_error(404)
        try:
            if path == "/api/model":  # Settings > Brain
                return self.send_json({"model": brain_model()})
            if path == "/api/ears":  # Tune > Hearing: is Scribe possible (a key), and is it on
                return self.send_json({"key": bool(KEY), "scribe": scribe_ears()})
            if path == "/api/voice":  # which voice he's using, and whether better Mac voices are installed
                return self.send_json(voice_status())
            if path == "/api/music":  # every song in music/, no playlist needed
                return self.send_json(music_files())
            if path == "/control.json" and not (ROOT / "control.json").exists():
                return self.send_json(
                    {}
                )  # the page polls it every 2s; nothing written yet = nothing to change (not a 404)
            if path == "/api/config":  # his character, for the Mission editor
                return self.send_json({"prompt": (ROOT / "prompt.md").read_text()})
            # his voice: a free Mac voice, or ElevenLabs (paid). Passes the audio through as it arrives
            if path == "/api/say":
                q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)

                def g(k, d):
                    return q.get(k, [d])[0]

                line = g("text", "")[:2000]

                def num(k, d, lo, hi):
                    return min(hi, max(lo, float(g(k, d))))  # nan/inf/huge -> a sane value

                # When he's said this exact line before (same voice, pitch and settings), replay it from cache/say/.
                # Only the words, not `prev`, are in the key, so "I'm here." is made once, ever.
                import hashlib

                same = for_ear(line).translate(
                    str.maketrans("\u2018\u2019\u201c\u201d", "''\"\"")
                )  # curly quotes = straight; read as heard, so a fix to how a word is read makes a fresh take
                key = hashlib.sha1(
                    "|".join(
                        [
                            g("who", "fred"),
                            same,
                            g("pitch", "0"),
                            g("speed", ".85"),
                            g("stability", ".6"),
                            g("similarity", ".75"),
                        ]
                    ).encode()
                ).hexdigest()
                key = hashlib.sha1(
                    f"{key}|{SAY_FX}|{native_voice()}".encode()
                ).hexdigest()  # new sound or voice = new cache entries
                cached = SAY_CACHE / f"{key}.mp3"
                rng = self.headers.get("Range", "")
                with _say_lock:
                    live = key in _say_jobs
                if not live and cached.exists():
                    return self.send_bytes(cached.read_bytes(), rng)
                job, _ = say_job(
                    key,
                    lambda j: j.run(
                        g("who", "fred"),
                        line,
                        num("speed", 0.85, 0.5, 2),
                        num("stability", 0.6, 0, 1),
                        num("similarity", 0.75, 0, 1),
                        g("prev", "")[:1000],
                        num("pitch", 0, -12, 12),
                        cached,
                    ),
                )
                # still generating and asked from the start (WebKit's "bytes=0-1" probe): stream a 200 right away,
                # ignoring the Range (allowed by HTTP), so he starts talking at the first byte. Only a mid-file
                # Range, or a finished line, waits for / slices the whole thing.
                if job.done or (rng and not rng.replace(" ", "").startswith("bytes=0-")):
                    body = job.wait()
                    if job.error and not body:
                        return self.send_json({"error": job.error}, 502)
                    return self.send_bytes(body, rng)
                # first byte fast (Chrome): stream the job's bytes as they arrive
                self.send_response(200)
                self.send_header("content-type", "audio/mpeg")
                self.send_header("cache-control", "no-store")
                self.end_headers()
                sent = 0
                while True:
                    with job.cond:
                        while len(job.buf) == sent and not job.done:
                            job.cond.wait()
                        chunk, fin = bytes(job.buf[sent:]), job.done
                    if chunk:
                        try:
                            self.wfile.write(chunk)
                            self.wfile.flush()
                        except (BrokenPipeError, ConnectionResetError):
                            return  # he was interrupted: the page let go (the job still finishes, for the cache)
                        sent += len(chunk)
                    elif fin:
                        return
        except Exception as e:
            return self.send_json({"error": str(e)}, 502)
        if path.startswith("/api/"):
            return self.send_error(404)
        rng = self.headers.get("Range", "")
        if path.startswith(("/music/", "/assets/")) and rng.startswith("bytes="):
            return self.send_range(
                path, rng
            )  # WebKit (the Mac app) streams songs in pieces; a plain 200 makes it stall
        return super().do_GET()  # anything else: plain files (index.html, assets/, music/)

    @staticmethod
    def parse_range(rng, size):
        """'bytes=a-b' -> (start, end) inclusive, or None if it starts past the end."""
        a, _, b = rng[6:].split(",")[0].partition("-")
        start = int(a) if a else max(0, size - int(b or 0))
        end = min(int(b), size - 1) if a and b else size - 1
        return None if start >= size else (start, end)

    def send_range_headers(self, ctype, start, end, size):
        self.send_response(206)
        self.send_header("content-type", ctype)
        self.send_header("accept-ranges", "bytes")
        self.send_header("content-range", f"bytes {start}-{end}/{size}")
        self.send_header("content-length", str(end - start + 1))
        self.end_headers()

    def send_416(self, size):
        self.send_response(416)
        self.send_header("content-range", f"bytes */{size}")
        self.end_headers()

    def send_range(self, path, rng):
        """One slice of a file on disk (206), read in chunks so a long song never sits in memory."""
        f = pathlib.Path(self.translate_path(path))
        if not f.is_file():
            return self.send_error(404)
        size = f.stat().st_size
        try:
            r = self.parse_range(rng, size)
        except ValueError:
            r = None
        if not r:
            return self.send_416(size)
        start, end = r
        self.send_range_headers(self.guess_type(str(f)), start, end, size)
        with open(f, "rb") as fh:
            fh.seek(start)
            left = end - start + 1
            while left > 0:
                chunk = fh.read(min(65536, left))
                if not chunk:
                    break
                try:
                    self.wfile.write(chunk)
                except (BrokenPipeError, ConnectionResetError):
                    return  # the player moved on (seek, next song)
                left -= len(chunk)

    def send_bytes(self, body, rng="", ctype="audio/mpeg"):
        """Whole body (200), or the asked-for slice (206) when there's a Range header."""
        if rng.startswith("bytes="):
            r = self.parse_range(rng, len(body))
            if not r:
                return self.send_416(len(body))
            self.send_range_headers(ctype, r[0], r[1], len(body))
            self.wfile.write(body[r[0] : r[1] + 1])
            return
        self.send_response(200)
        self.send_header("content-type", ctype)
        self.send_header("accept-ranges", "bytes")
        self.send_header("content-length", str(len(body)))
        self.send_header("cache-control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        if not self.allowed():
            return
        self.path = urllib.parse.urlparse(self.path).path
        try:
            try:
                n = int(self.headers.get("content-length") or 0)
            except ValueError:
                n = -1
            if not 0 <= n <= MAX_BODY:
                return self.send_json({"error": "bad request size"}, 413)
            raw = self.rfile.read(n)
            # the tools-only routes need the token the server gave its own processes (see TOKEN)
            if (
                self.path in ("/api/job", "/api/thread", "/api/approve/ask", "/api/copy")
                and self.headers.get("X-Lenny-Token") != TOKEN
            ):
                return self.send_json({"error": "forbidden"}, 403)
            if self.path == "/api/approve/ask":  # tools/approve-mcp.py: wait for their click (token-gated above)
                b = json.loads(raw or b"{}")
                a = {
                    "id": os.urandom(6).hex(),
                    "who": str(b.get("who") or ""),
                    "tool": str(b.get("tool_name") or ""),
                    "input": b.get("input") if isinstance(b.get("input"), dict) else {},
                    "at": time.time(),
                    "ev": threading.Event(),
                    "allow": False,
                }
                if a["tool"] == "Bash" and temp_cleanup(str(a["input"].get("command") or "")):
                    with _append(ROOT / "hands.log") as f:
                        f.write(
                            f"{time.strftime('%Y-%m-%d %H:%M:%S')}\tapprove\tBash: {str(a['input'].get('command'))[:300]}\t->\tallowed (temp files)\n"
                        )
                    return self.send_json({"allow": True})
                with _approvals_lock:
                    _approvals[a["id"]] = a
                got = a["ev"].wait(APPROVE_WAIT)
                with _approvals_lock:
                    _approvals.pop(a["id"], None)
                cmd = str(a["input"].get("command") or a["input"].get("file_path") or "")[:300]
                with _append(ROOT / "hands.log") as f:
                    f.write(
                        f"{time.strftime('%Y-%m-%d %H:%M:%S')}\tapprove\t{a['tool']}: {cmd}\t->\t"
                        f"{'allowed' if a['allow'] else ('not allowed' if got else 'no answer')}\n"
                    )
                if a["allow"]:
                    return self.send_json({"allow": True})
                return self.send_json(
                    {
                        "allow": False,
                        "message": (
                            "They said no on Lenny's window. Don't retry it or work around it; tell them in a sentence what you "
                            "wanted to do and ask what they'd like instead."
                            if got
                            else "Nobody answered on Lenny's window for 10 minutes, so it wasn't run. Tell them it's waiting for their "
                            "OK and ask again only when they say so."
                        ),
                    }
                )
            if self.path == "/api/copy":  # tools/copy.sh (token-gated above): clipboard + the card on his window
                b = json.loads(raw or b"{}")
                text = str(b.get("text") or "").strip("\n")
                if not text:
                    return self.send_json({"error": "nothing to copy: put the text on stdin"}, 400)
                pbcopy(text)
                _copy.clear()
                _copy.update(
                    id=os.urandom(6).hex(), label=str(b.get("label") or "")[:120], text=text[:20000], at=time.time()
                )
                return self.send_json({"ok": True})
            if self.path == "/api/copy/again":  # the card's Copy button: back on the clipboard
                b = json.loads(raw or b"{}")
                if _copy and b.get("id") == _copy.get("id"):
                    pbcopy(_copy["text"])
                    return self.send_json({"ok": True})
                return self.send_json({"error": "gone"}, 404)
            if self.path == "/api/approve":  # his window: {} = what's waiting; {id, allow} = their answer
                b = json.loads(raw or b"{}")
                with _approvals_lock:
                    if b.get("id") in _approvals:
                        a = _approvals[b["id"]]
                        a["allow"] = bool(b.get("allow"))
                        a["ev"].set()
                    waiting = [
                        {
                            "id": a["id"],
                            "who": a["who"],
                            "tool": a["tool"],
                            "command": str(a["input"].get("command") or a["input"].get("file_path") or "")[:2000],
                            "what": str(a["input"].get("description") or "")[:300],
                            "at": a["at"],
                        }
                        for a in _approvals.values()
                        if not a["ev"].is_set()
                    ]
                return self.send_json({"waiting": sorted(waiting, key=lambda x: x["at"]), "copy": dict(_copy) or None})
            if self.path == "/api/reflex":  # {do, arg}: an instant command on this Mac, no Claude (see reflex())
                b = json.loads(raw or b"{}")
                return self.send_json(reflex(str(b.get("do") or ""), str(b.get("arg") or "")))
            if self.path == "/api/intent":  # {text}: a loosely worded command -> {do, arg} via Apple's model, or {}
                b = json.loads(raw or b"{}")
                return self.send_json(intent(str(b.get("text") or "")[:300]))
            if self.path == "/api/shortcuts":  # the names of your Shortcuts, for the page's exact-name match
                return self.send_json({"names": shortcut_names()})
            if self.path == "/api/pagelog":  # the window's own errors and mic/voice events -> page.log (for diagnosing)
                b = json.loads(raw or b"{}")
                with _append(ROOT / "page.log") as f:
                    f.write(f"{time.strftime('%H:%M:%S')}  {str(b.get('text', ''))[:500]}\n")
                return self.send_json({"ok": True})
            if self.path == "/api/log":  # {"who": "you"|"lenny", "text": ...} -> sessions/YYYY-MM-DD.txt
                b = json.loads(raw)
                SESSIONS.mkdir(exist_ok=True)
                with _append(SESSIONS / f"{time.strftime('%Y-%m-%d')}.txt") as f:
                    f.write(f"{time.strftime('%H:%M')}  {'You' if b['who'] == 'you' else 'Lenny'}: {b['text']}\n")
                return self.send_json({"ok": True})
            if self.path == "/api/drop":  # a file dropped on his window (raw bytes) -> inbox/, so his brain can open it
                name = urllib.parse.unquote(self.headers.get("X-File-Name") or "file")
                name = re.sub(r"[^\w.\- ]+", "_", pathlib.Path(name).name).strip(" .")[:80] or "file"
                INBOX.mkdir(mode=0o700, exist_ok=True)
                INBOX.chmod(0o700)
                out = INBOX / f"{time.strftime('%Y%m%d-%H%M%S')}-{name}"
                fd = os.open(out, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)  # yours only, like the transcripts
                with os.fdopen(fd, "wb") as f:
                    f.write(raw)
                return self.send_json({"path": str(out)})
            if self.path == "/api/prompt":  # the Mission editor saves his character; the brain picks it up next turn
                prompt = json.loads(raw).get("prompt")
                if not isinstance(prompt, str) or not prompt.strip():
                    return self.send_json({"error": "That's empty, so nothing was saved."})
                (ROOT / "prompt.md").write_text(prompt)
                return self.send_json({"ok": True})
            # your speech in, text out (free on this Mac; ElevenLabs Scribe only as the paid fallback)
            if self.path == "/api/hear-live":
                try:
                    return self.send_json(hear_live(json.loads(raw or b"{}")))
                except Exception as e:
                    return self.send_json({"error": str(e)})
            if self.path == "/api/hear":
                return self.send_json({"text": hear(raw)})
            if self.path == "/api/jobs":  # finished jobs not told yet (marked told), plus the live list
                with _jobs_lock:
                    done = [j for j in _jobs if j["status"] == "done" and not j["told"]]
                    for j in done:
                        j["told"] = True
                return self.send_json(
                    {
                        "done": [
                            {"id": j["id"], "task": j["task"][:200], "result": j["result"], "recap": j.get("recap")}
                            for j in done
                        ],
                        "live": jobs_live(),
                    }
                )
            if (
                self.path == "/api/terminal"
            ):  # Menu > Terminal: a live, read-only view of what he's doing (tools/watch.py)
                cmd = f"python3 {shlex.quote(str(ROOT / 'tools' / 'watch.py'))}"
                esc = cmd.replace("\\", "\\\\").replace('"', '\\"')
                subprocess.Popen(
                    [
                        "osascript",
                        "-e",
                        f'tell application "Terminal" to do script "{esc}"',
                        "-e",
                        'tell application "Terminal" to activate',
                    ],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                return self.send_json({"ok": True})
            if self.path == "/api/explain":  # {ask} -> {lines}: the live steps in plain words (work list)
                b = json.loads(raw or "{}")
                return self.send_json(explain(str(b.get("ask", ""))[:600]))
            if self.path == "/api/btw":  # {q, ask} -> {say} or {queue: true}: a side question mid-job
                b = json.loads(raw or "{}")
                return self.send_json(
                    btw(str(b.get("q", ""))[:600], str(b.get("ask", ""))[:600], bool(b.get("status")))
                )
            if self.path == "/api/working":  # running/queued jobs + ones finished in the last 10 min, for the badge
                with _jobs_lock:
                    now = time.time()
                    shown = [
                        dict(j)
                        for j in _jobs
                        if j["status"] in ("running", "queued") or now - j.get("end", j["t"]) < 600
                    ]
                jl = [
                    {
                        "id": j["id"],
                        "status": j["status"],
                        "mins": int((now - j["t"]) // 60),
                        "project": pathlib.Path(j["project"]).name if j["project"] else "",
                        "task": j["task"][:240],
                        "result": (j["result"] or "")[:240],
                        "steps": list(j.get("steps") or [])[-15:],  # for the work log
                    }
                    for j in shown[-8:]
                ]
                tn = _brain.get("turn")  # the brain's own turn, while it uses tools itself
                brain = {
                    "busy": bool(tn and not tn.get("warm")),
                    "secs": int(now - tn["since"]) if tn else 0,
                    "name": _brain.get("name", ""),
                    "who": (tn or {}).get("who"),  # whose turn this is: you may have switched to someone else since
                    "tokens": _brain.get("tokens", 0) if tn else 0,
                    "steps": list(_brain.get("steps") or [])[-15:]
                    if (tn or now - _brain.get("ended", 0) < 120)
                    else [],
                }
                return self.send_json({"jobs": jl, "brain": brain})
            if self.path == "/api/quit":  # the app is closing: stop all Claude work and the server
                n = stop_all()
                if _brain.get("proc"):
                    _kill_tree(_brain["proc"])
                for pr in (_brain.get("proc"), _speaker.get("proc"), _hl.get("p")):
                    with contextlib.suppress(Exception):
                        pr and pr.kill()
                self.send_json(n)
                threading.Timer(0.3, lambda: os._exit(0)).start()
                return
            if self.path == "/api/stop":  # the stop button
                return self.send_json(stop_all())
            if (
                self.path == "/api/model"
            ):  # Settings > Brain: {model: opus|sonnet|haiku|''}; the next turn restarts him on it
                m = str(json.loads(raw or b"{}").get("model") or "")
                MODEL_FILE.write_text(m if m in MODELS else "")
                return self.send_json({"model": brain_model()})
            if self.path == "/api/ears":  # Tune > Hearing: {scribe: true|false}, kept in ears.txt
                EARS_FILE.write_text("scribe" if json.loads(raw or b"{}").get("scribe") else "mac")
                return self.send_json({"key": bool(KEY), "scribe": scribe_ears()})
            if self.path == "/api/crew":  # the menu's companions
                return self.send_json(crew_api(json.loads(raw or b"{}")))
            if self.path == "/api/thread":  # switch the live thread (tools/thread.sh)
                return self.send_json(switch_thread((json.loads(raw).get("project") or "").strip()))
            if self.path == "/api/job":  # the brain starts a worker (via tools/job.sh)
                b = json.loads(raw)
                task = (b.get("task") or "").strip()[:6000]
                if not task:
                    return self.send_json({"error": "no task"})
                return self.send_json(start_job(task, (b.get("project") or "").strip(), bool(b.get("force"))))
            if self.path == "/api/claude":  # one turn with his brain
                # streamed as lines: {"working":true} the moment real work starts, then {"reply": ...}
                self.send_response(200)
                self.send_header("content-type", "application/x-ndjson")
                self.send_header("cache-control", "no-store")
                self.end_headers()

                def line(d):
                    try:
                        self.wfile.write((json.dumps(d) + "\n").encode())
                        self.wfile.flush()
                    except (BrokenPipeError, ConnectionResetError):
                        pass

                _brain.pop("recap", None)
                _brain.pop("streamed", None)
                who = _threads().get("active")
                reply = claude_brain(
                    (json.loads(raw).get("text") or "").strip()[:4000],
                    lambda: line({"working": True}),
                    on_say=lambda t: line({"say": t}),
                )
                rc = _brain.pop("recap", None)
                # you switched to someone else while this was being answered: keep the answer for when you're back
                if who and _threads().get("active") != who and reply.strip() and reply not in (NO_REPLY, BRAIN_DOWN):
                    _missed[who] = {"reply": reply, "at": time.strftime("%H:%M")}
                extra = {"recap": rc} if rc else {}
                if _brain.pop("streamed", False):
                    extra["streamed"] = True  # already spoken sentence by sentence
                return line({"reply": reply, **extra})
            if self.path == "/api/notify":  # a Mac notification: the recap's first line, when his window is hidden
                b = json.loads(raw or "{}")
                subprocess.Popen(
                    [
                        "osascript",
                        "-e",
                        "on run a",
                        "-e",
                        "display notification (item 2 of a) with title (item 1 of a)",
                        "-e",
                        "end run",
                        str(b.get("title") or "Lenny")[:60],
                        str(b.get("text") or "")[:200],
                    ],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                return self.send_json({"ok": True})
            if self.path == "/api/recaps":  # "All recaps": the written record, opened in TextEdit
                RECAPS.parent.mkdir(parents=True, exist_ok=True)
                RECAPS.touch()
                subprocess.Popen(["open", "-e", str(RECAPS)])
                return self.send_json({"ok": True})
            return self.send_error(404)
        except Exception as e:
            return self.send_json({"error": str(e)}, 502)


if __name__ == "__main__":
    import sys

    if not sys.stderr.isatty():  # started by Lenny.app (output to /dev/null): keep prints and tracebacks in server.log
        sys.stdout = sys.stderr = _append(ROOT / "server.log", buffering=1)
        print(f"--- {time.strftime('%Y-%m-%d %H:%M:%S')} server {__version__} start")
    os.environ["LENNY_PORT"] = str(PORT)  # tools/job.sh and tools/thread.sh (run by his brain) call back on this port
    # private things stay owner-only, even on a drive that was set up before this (logs, transcripts, state)
    for f in [*ROOT.glob("*.log"), *ROOT.glob(".claude-brain*.json"), ROOT / ".env", *SESSIONS.glob("*.txt")]:
        with contextlib.suppress(OSError):
            f.chmod(0o600)
    for d in (SESSIONS, ROOT / "worklog", ROOT / "cache"):
        try:
            d.mkdir(exist_ok=True)
            d.chmod(0o700)
        except OSError:
            pass
    prune_say_cache()
    print(f"Lenny {__version__} on http://localhost:{PORT}")
    threading.Thread(target=warm_brain, daemon=True).start()  # his brain is ready before you speak
    threading.Thread(target=_intent_proc, daemon=True).start()  # Apple's model loads now, not on your first command
    ThreadingHTTPServer(("127.0.0.1", PORT), H).serve_forever()

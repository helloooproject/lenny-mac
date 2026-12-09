#!/bin/bash
# Lenny installer. Run from this folder:  ./install.sh
# Checks what Lenny needs, builds his ears, his voice helper and his window, picks a voice, and opens him.
# Safe to run again any time (it only rebuilds).
set -u
cd "$(dirname "$0")" || exit 1
ROOT="$(pwd)"
LOGS="$(mktemp -d "${TMPDIR:-/tmp}/lenny-install.XXXXXX")"   # private build logs (not a fixed /tmp name)
export PATH="$HOME/.local/bin:$HOME/.claude/local:/opt/homebrew/bin:/usr/local/bin:$PATH"

if [ -t 1 ] && [ -z "${NO_COLOR:-}" ]; then
  b=$'\033[1m'; d=$'\033[2m'; g=$'\033[32m'; r=$'\033[31m'; y=$'\033[33m'; n=$'\033[0m'
else
  b=''; d=''; g=''; r=''; y=''; n=''   # piped or logged: plain text
fi
ok()   { echo "  ${g}✓${n} $1"; }
warn() { echo "  ${y}!${n} $1"; }
bad()  { echo "  ${r}✗${n} $1"; FAIL=1; }
FAIL=0

echo; echo "${b}Lenny${n}  ${d}someone to talk to${n}"; echo
echo "${b}1. Checking your Mac${n}"

[ "$(uname)" = "Darwin" ] || { bad "Lenny needs a Mac."; exit 1; }
MACOS=$(sw_vers -productVersion); MAJOR=${MACOS%%.*}
if [ "$MAJOR" -ge 26 ]; then ok "macOS $MACOS"
else warn "macOS $MACOS: his free on-Mac hearing needs macOS 26 or newer. Without it he hears through ElevenLabs (paid, needs a key)."; fi

if command -v python3 >/dev/null && python3 -c 'import sys; sys.exit(sys.version_info < (3, 9))'; then ok "Python $(python3 -c 'import platform; print(platform.python_version())')"
else bad "Python 3.9+ missing.  Fix: xcode-select --install   (or: brew install python)"; fi

if xcode-select -p >/dev/null 2>&1 && command -v swiftc >/dev/null; then ok "Xcode command line tools"
else bad "Xcode command line tools missing.  Fix: xcode-select --install   then run ./install.sh again"; fi

if command -v ffmpeg >/dev/null; then ok "ffmpeg"
else
  if command -v brew >/dev/null; then
    echo "  … installing ffmpeg with Homebrew"
    if brew install ffmpeg >/dev/null; then ok "ffmpeg"; else bad "ffmpeg didn't install.  Fix: brew install ffmpeg"; fi
  else bad "ffmpeg missing.  Fix: install Homebrew (https://brew.sh), then: brew install ffmpeg"; fi
fi

if command -v claude >/dev/null; then
  ok "Claude Code ($(claude --version 2>/dev/null | head -1))"
  claude auth status >/dev/null 2>&1 || warn "Claude Code doesn't seem to be logged in. Run: claude   once, and log in."
else bad "Claude Code missing. It's his brain (needs a paid Claude plan).  Fix: curl -fsSL https://claude.ai/install.sh | bash   then run: claude   once to log in"; fi

[ -d "/Applications/Google Chrome.app" ] || warn "No Google Chrome. Optional: only needed if you want him to do things in your browser."

if [ "$FAIL" = 1 ]; then echo; echo "${r}Fix the ✗ items above, then run ./install.sh again.${n}"; exit 1; fi

echo; echo "${b}2. Building${n}"
if [ "$MAJOR" -ge 26 ]; then
  if sh tools/hear-local/build.sh 2>"$LOGS/lenny-hear.log"; then ok "His ears (Apple on-device speech: free, nothing leaves your Mac)"
  else warn "His on-Mac ears didn't build (see $LOGS/lenny-hear.log). He'll need an ElevenLabs key to hear you."; fi
fi
mkdir -p cache && chmod 700 cache
if swiftc -O tools/speak.swift -o cache/speak 2>"$LOGS/lenny-speak.log"; then ok "His voice helper"
else warn "His voice helper didn't build (see $LOGS/lenny-speak.log). He'll use the slower say command instead."; fi
if sh tools/build-app.sh >"$LOGS/lenny-app.log" 2>&1; then ok "Lenny.app"
else bad "Lenny.app didn't build (see $LOGS/lenny-app.log)"; exit 1; fi

echo; echo "${b}3. His voice${n}"
KEY="${ELEVENLABS_API_KEY:-}"
[ -n "$KEY" ] || KEY="$(sed -n 's/^ELEVENLABS_API_KEY=//p' .env 2>/dev/null | head -1 | tr -d '[:space:]')"
case "$KEY" in
  "") HAS_KEY=0 ;;
  your*|"<"*) HAS_KEY=0; warn "The ElevenLabs key in .env is still the placeholder from .env.example, so he'll use a free Mac voice." ;;
  *) HAS_KEY=1 ;;
esac
best() {   # best English voice: Premium before Enhanced, US before other accents
  say -v '?' | grep -E ' en_[A-Z]{2} ' | grep -E '\((Premium|Enhanced)\)' | grep -v Siri |
    awk '{ s = ($0 ~ /Premium/ ? 0 : 2) + ($0 ~ / en_US / ? 0 : 1); print s "\t" $0 }' | sort -n | head -1 |
    cut -f2 | sed -E 's/ +[a-z]{2}_[A-Z]{2} +#.*//'
}
echo "  He can talk in a ${b}free Mac voice${n} or a ${b}paid ElevenLabs voice${n} (more human, about 2¢ a reply, needs your own key)."
if [ "$HAS_KEY" = 1 ]; then ok "ElevenLabs key found in .env: he'll use the paid voice unless you pick a Mac one in his menu."
else
  V="$(best)"   # Lenny's own voice is Jamie (Premium) when it's installed
  say -v '?' | grep -q '^Jamie (Premium)' && V="Jamie (Premium)"
  if [ -n "$V" ]; then echo "$V" > native-voice.txt; ok "Voice: $V (free). Change it any time: his menu › Help explains how."
  else rm -f native-voice.txt; ok "Voice: a basic Mac voice for now. Download a better one later; he'll switch on his own."; fi
  echo "  ${d}Paid voice instead: copy .env.example to .env, put your ElevenLabs key in it, and delete native-voice.txt.${n}"
fi

[ "${NO_LAUNCH:-}" = 1 ] && { echo; echo "${g}Built.${n} (NO_LAUNCH=1: not installed or opened)"; exit 0; }
echo; echo "${b}4. Opening Lenny${n}"
DEST="/Applications/Lenny.app"
if rm -rf "$DEST" 2>/dev/null && cp -R Lenny.app "$DEST" 2>/dev/null; then ok "Installed to /Applications"
else DEST="$ROOT/Lenny.app"; warn "Couldn't copy to /Applications; using $DEST"; fi
echo "  When macOS asks, allow the ${b}microphone${n} (so he can hear you) and ${b}speech recognition${n} (his free ears)."
echo "  If he's ever asked to work in an app, macOS will also ask to let him control it; that's optional."
open "$DEST"
echo "  If he ever says he can't reach his brain, run ${b}claude${n} once in Terminal to log in."
echo; echo "${g}Done.${n} Just talk to him. Menu is at the top right; Help there explains everything."; echo

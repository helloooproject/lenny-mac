# Lenny

A face and a voice for Claude Code on your Mac: you talk to Lenny, and Claude Code does the work.

[![CI](https://img.shields.io/github/actions/workflow/status/helloooproject/lenny-mac/ci.yml?branch=main&label=CI)](https://github.com/helloooproject/lenny-mac/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/github/license/helloooproject/lenny-mac)](LICENSE)

![Lenny's window: his face, listening, with his name and project at the bottom left and Mute and Hide at the bottom right](docs/screenshot.jpg)

You're heads-down at your Mac all day. Switching to a terminal to check on Claude breaks your flow, and working
alone is quiet. Lenny sits in the corner. You talk, he answers, and Claude Code does the work.

## Why

Claude Code is now good enough to reliably do real work on a Mac, from system-level tasks to pro work.

I was already talking to it with speech-to-text, and I got tired of holding a button down and hitting return for every
sentence. I wanted to just talk, and hear it answer back. So I made Lenny.

## How he works

Talk to him about anything, back and forth, the way you'd answer a person. Or click his window and just start typing: the words go
straight to him. Ask for real work and Claude Code does it, with everything your Claude Code has: your files, your
connectors, your browser. Then Lenny tells you what it found or did, out loud. Each project keeps its own thread, so
it remembers where you left off.

```
you ── talk or type ──▶ Lenny ──▶ Claude Code (your files, connectors, browser)
                          ▲                │
                          └── says the answer out loud
```

If a connector's login breaks, he opens Claude Code in Terminal and tells you the one step left: type `/mcp`, pick
the connector, then Reconnect.

## Install

You need a Mac (macOS 26 or newer hears you for free) and [Claude Code](https://claude.ai/install.sh) logged in on a paid Claude plan. The full list is under [Requirements](#requirements).

```sh
git clone https://github.com/helloooproject/lenny-mac.git lenny && cd lenny
./install.sh
```

The installer checks your Mac, builds his ears, his voice helper and his window, picks the best Mac voice you have,
copies him to Applications, and opens him. If something's missing, it tells you the exact command to fix it. It's
safe to run again. When macOS asks, allow the **microphone** and **speech recognition**.

Or let Claude Code do it: open Claude Code anywhere and paste
`Install Lenny for me: clone https://github.com/helloooproject/lenny-mac.git into a folder called lenny, then follow the setup steps in its CLAUDE.md.`
It follows [CLAUDE.md](CLAUDE.md).

## Quick start

1. Open Lenny (the installer does this the first time).
2. Talk to him and he answers out loud. Pick how he listens in Settings › Answers:
   - **Only when called** (on out of the box): start with his name, like "Lenny, what's on my calendar?"
     Only those lines go to Claude. Right after he answers, you can reply without his name.
   - **Anyone talking:** just talk. Everything he hears goes to Claude as text, and Claude decides from
     what's said whether it's meant for him.

   The first time he opens, he walks you through all of this himself, out loud.
3. Ask for real work, like "tidy up the README in my website project". He says "On it." While Claude Code works, its mark turns
   over his head with the step it's on (click it to see every step), and he tells you when it's done, with a written
   recap (Done, top left). Say "stop" to drop it.
4. Drop a picture or a file on him, then say what you want done with it. It goes to Claude Code with your next sentence.
5. Click **Menu** at the top right of his window for everything else, including Help. He stays on top of your other windows; turn that off in Settings or with **⌘T**.

To run him without the app, in a browser: `python3 server.py`, then open http://localhost:8181 in Chrome.

## Configuration

Everything lives in the Lenny folder. The settings files are gitignored, so `git pull` never overwrites them.

| What | Where |
| --- | --- |
| His character | `prompt.md`. Ask him to change it, or edit it in any editor; he picks it up on the next turn. |
| Notes about you he reads every turn | `LENNY_CONTEXT.md` (optional; create it). |
| His Mac voice | His menu, or `native-voice.txt` (one voice name from `say -v '?'`). |
| A paid ElevenLabs voice | `ELEVENLABS_API_KEY` in `.env` (see below). The voices are listed in `voices.json`. |
| The port | `PORT=8282 python3 server.py`, and `PORT=8282 tools/build-app.sh` for the app. Default 8181. |

### His voice: free or paid

The voice matters. The basic Mac voices sound like a robot and will ruin him. Use a Premium Mac voice
(free) or ElevenLabs (paid, the most human).

**Free (default): a Mac voice.** It runs on your Mac and costs nothing. The good Mac voices aren't installed out of
the box, so download one first:

> System Settings › Accessibility › Read & Speak (Spoken Content on older macOS) › System Voice › ⓘ › **Manage Voices**

Download **Jamie (Premium)** for Lenny and **Serena (Premium)** for Leela (a few hundred MB each; any Premium or **Enhanced** English voice also works).
Lenny picks up new voices on his own, no restart. Change his voice any time: Menu, hover a face, Change.

**Paid: ElevenLabs.** It's the most human and costs about 2¢ a reply. Put your own key in the Lenny folder:

```sh
cp .env.example .env
open -e .env               # replace your-elevenlabs-key with your key, and save
rm -f native-voice.txt
```

Then reopen Lenny. Your key stays in `.env` on your Mac.

### What it costs

- His voice: free with a Mac voice, about 2¢ a reply with ElevenLabs.
- His ears: free (Apple's on-device speech on macOS 26+; nothing you say leaves your Mac to be transcribed).
- Claude Code: your Claude plan's usage.

### Two faces

Lenny has company: Leela. Click his picture for the menu, then **+** to open another one: Lenny or Leela, and what
they work on. Give each project its own. Up to three can be open at once.

### Hold music

Soft piano plays while he works on something, so you know he's still on it. It fades out the moment either of you
talks. Settings › Hold music: Take turns (a different track each time), Smoke, Too late, Pop ballad, or Off.

## Requirements

- A Mac. **macOS 26 or newer** hears you for free, on the Mac. Older versions need an ElevenLabs key.
- **Python 3.9 or newer.** The `python3` that comes with the Xcode command line tools works.
- **Xcode command line tools** (`xcode-select --install`), to build his window and helpers.
- **ffmpeg** (`brew install ffmpeg`).
- **Claude Code**, logged in. It needs a paid Claude plan. It does the thinking and the work.
  Install: `curl -fsSL https://claude.ai/install.sh | bash`, then run `claude` once to log in.
- On its own he works on your Mac the way Claude Code does, from the command line: your files and projects, and your apps and settings through scripts. **Add the [Claude in Chrome](https://claude.com/claude-in-chrome) extension and he can use the web too:** look things up, fill in forms, and work in sites you're logged into.

## Be aware

- **AI gets things wrong.** Lenny is a face on Claude Code, an AI. It can sound sure and be wrong, misread what you meant, or do the wrong thing well.
- **He acts without asking.** Claude Code runs with permission to open apps, run commands and change files on your Mac. He's told to ask out loud before he sends, posts, buys or deletes anything, or changes a lot of browser tabs at once. That's an instruction, not a guarantee.
- **He mishears.** Speech recognition gets words wrong, and a TV or someone else in the room can sound like you.
- **Check his work.** Read what he changes before you ship it. Keep your projects in git and backed up.
- **It costs you.** Everything he does uses your Claude plan, about as much as typing the same things to Claude Code. We believe he adds little on top (a short note on who he is, which Claude caches, and one quiet warm-up when you open a project), but it's hard to measure exactly, so watch your usage the first few days. A paid voice bills your ElevenLabs account.
- **Your words leave your Mac.** Speech becomes text on your Mac. That text goes to Anthropic through your Claude Code login, and to ElevenLabs if you use a paid voice. Their terms apply.
- **Not for anything that matters if it goes wrong.** No medical, legal or money decisions, and nothing involving other people's private data.
- **No warranty.** Lenny is free, open source (MIT) and provided as is. You use it at your own risk.

## Privacy

On your Mac, Lenny keeps `sessions/` (each day's transcript), `heard.log` (what he heard) and `inbox/` (files you drop on
him). All are gitignored and readable only by you. Delete them any time. What you say goes to Claude, through your own Claude Code login.

## Trouble

- **He can't hear you:** System Settings › Privacy & Security › Microphone, allow Lenny, then reopen him.
- **He says he can't reach his brain:** run `claude` once in Terminal and log in.
- **He sounds robotic:** you're on a basic Mac voice. Download a Premium one (above).
- **Anything else:** run `./install.sh` again. It's safe to rerun. If that doesn't help,
  [open an issue](https://github.com/helloooproject/lenny-mac/issues).

## Update

From the folder you cloned him into:

```sh
cd lenny
git pull && ./install.sh
```

## Uninstall

Quit Lenny, then `rm -rf /Applications/Lenny.app` and delete the `lenny` folder. Nothing else is installed.
To take back the microphone and speech recognition permissions: System Settings › Privacy & Security.

## Files

```
install.sh         one-command setup
server.py          the local server (localhost:8181): voice, ears, brain
index.html         his window: listening, captions, menu
prompt.md          his character
voices.json        the ElevenLabs voices he can use
VERSION            the release version
tools/             build-app.sh + LennyApp.swift (the Mac app), speak.swift (his Mac voice),
                   hear-local/ (his free ears), thread.sh (project threads), reconnect.sh (fix a broken connector login)
assets/            his face and video, the hold music (hold-*.mp3); vendor/ holds the voice detector
tests/             unit tests (python3 -m unittest discover -s tests)
docs/              images for this README
```

## Contributing

Bug reports, fixes and ideas are welcome. Read [CONTRIBUTING.md](CONTRIBUTING.md) for the dev setup and how to run
the tests, and the [Code of Conduct](CODE_OF_CONDUCT.md). Report security problems privately, as described in
[SECURITY.md](SECURITY.md).

## License

MIT. See [LICENSE](LICENSE). Provided as is, with no warranty.
Third-party code, fonts and media: [NOTICE.md](NOTICE.md).

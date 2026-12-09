# Contributing

Thanks for wanting to help. Bug reports, fixes, docs and ideas are all welcome. Everyone taking part agrees to the
[Code of Conduct](CODE_OF_CONDUCT.md).

## Reporting bugs

[Open an issue](https://github.com/helloooproject/lenny-mac/issues/new/choose) using the bug report form. Include
your macOS version, what you said, what he did, and the last lines of `server.log` and `brain.err.log`. Read the logs
before you paste them: they can contain what you said to him.

Security problems go through private reporting instead. See [SECURITY.md](SECURITY.md).

## Development setup

Lenny has no build step and no Python dependencies. `server.py` is standard-library Python 3.9+, `index.html` is one
file, and the Mac app is a thin window around the page.

```sh
git clone https://github.com/helloooproject/lenny-mac.git lenny && cd lenny
NO_LAUNCH=1 ./install.sh          # builds the helpers and picks a voice, without installing the app
PORT=8282 python3 server.py       # a second port, so it doesn't clash with an installed Lenny on 8181
```

Then open http://localhost:8282 in Chrome and click **Click to begin**. Edits to `index.html` show on reload;
edits to `server.py` need a restart. To try the app itself, run `PORT=8282 tools/build-app.sh` and open the
`Lenny.app` it builds.

His brain is your own Claude Code login, so turns you take while developing use your Claude plan.

## Tests and checks

```sh
python3 -m unittest discover -s tests          # unit tests, standard library only
ruff check . && ruff format --check .           # lint and formatting (pip install ruff)
shellcheck install.sh tools/*.sh tools/hear-local/build.sh
```

The tests load `server.py` from a copy of the app folder with a temporary `HOME` and stub `say`, `claude`,
`ffmpeg`, `swiftc` and `hear-local` programs, so they never touch the network, your Claude Code login, your voices or
your Lenny folder. They must pass on Python 3.9 (the `python3` that ships with macOS) and on the newest Python.
New behaviour in `server.py` should come with a test.

CI runs all of the above, plus macOS builds of the app and the Swift helpers, on every pull request.

## Branches and commits

- Branch from `main`. Name the branch after the change, for example `fix/static-paths` or `feat/voice-menu`.
- Write commit messages in the [Conventional Commits](https://www.conventionalcommits.org/) style:
  `type(scope): summary`, with types such as `feat`, `fix`, `docs`, `test`, `refactor`, `style`, `chore` and `ci`.
  Keep the subject short and use the body to say why, when that isn't obvious.
- One logical change per commit.

## Pull requests

1. Open an issue first for anything bigger than a small fix, so we can agree on the approach.
2. Keep pull requests small and focused. Fill in the template: what changed and how you tested it.
3. Make sure the tests and checks above pass.
4. A maintainer reviews it. Once approved and green, it's squash-merged into `main`.

His character lives in `prompt.md`. Changes there are welcome if they keep him short, dry and kind.

## License

By contributing you agree that your work is released under the [MIT License](LICENSE). Add yourself to
[AUTHORS](AUTHORS) in your pull request if you like.

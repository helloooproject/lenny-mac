"""Shared fixtures for the test suite.

The server is loaded from a copy of the app folder in a temporary directory, with a temporary HOME and stub
`say`, `claude`, `ffmpeg`, `swiftc` and `hear-local` programs first on PATH. Nothing touches the network, the
real Claude Code, the real voices or the repository's own state files.
"""

import atexit
import http.client
import importlib.util
import json
import os
import pathlib
import shutil
import socket
import stat
import sys
import tempfile
import threading
import time
import unittest
import warnings

REPO = pathlib.Path(__file__).resolve().parent.parent
COPIED = ["server.py", "VERSION", "voices.json", "prompt.md", "index.html", "favicon.svg", "tools/speak.swift"]

# `say -v '?'` as printed by macOS: name, locale, sample text.
SAY_VOICES = """\
Aaron (Enhanced)    en_US    # Hello! My name is Aaron.
Albert              en_US    # Hello! My name is Albert.
Ava (Premium)       en_US    # Hello! My name is Ava.
Fiona (Enhanced)    en_GB    # Hello! My name is Fiona.
Grandpa (English (US)) en_US # Hello! My name is Grandpa.
Samantha            en_US    # Hello! My name is Samantha.
Siri Voice 1        en_US    # Hello! My name is Siri.
Thomas              fr_FR    # Bonjour, je m'appelle Thomas.
"""

STUB_SAY = """\
import pathlib, sys
args = sys.argv[1:]
if args[:2] == ["-v", "?"]:
    sys.stdout.write(pathlib.Path(__file__).with_name("say-voices.txt").read_text())
    sys.exit(0)
out = args[args.index("-o") + 1]
pathlib.Path(out).write_bytes(b"AIFF" + b"\\0" * 4096)
"""

# Claude Code: answers stream-json turns (the brain) or a single task on stdin (a worker).
STUB_CLAUDE = """\
import json, sys
def emit(ev):
    sys.stdout.write(json.dumps(ev) + "\\n"); sys.stdout.flush()
if "--input-format" in sys.argv:
    for line in sys.stdin:
        text = json.loads(line)["message"]["content"]
        if "use a tool" in text:
            emit({"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Bash", "input": {}}]}})
        if "hang forever" in text:  # stuck, and a child it started still holds stdout open
            import subprocess, time
            subprocess.Popen(["sleep", "30"])
            time.sleep(30)
        if "say nothing" in text:
            emit({"type": "result", "result": ""})
            continue
        if "start a job" in text:
            emit({"type": "stream_event", "event": {"type": "content_block_start", "content_block": {"type": "tool_use", "name": "Bash"}}})
            emit({"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Bash", "input": {"command": "tools/job.sh 'x'"}}]}})
            emit({"type": "result", "result": ""})
            continue
        if "talk in pieces" in text:  # streams its answer as text deltas, like the real CLI with partial messages
            reply = "Here is the first sentence of it. And here is the second one, a bit longer. The end"
            for i in range(0, len(reply), 7):
                emit({"type": "stream_event", "event": {"type": "content_block_delta", "delta": {"type": "text_delta", "text": reply[i:i + 7]}}})
            emit({"type": "result", "result": reply})
            continue
        if "silent pieces" in text:
            for bit in ["(sil", "ence)"]:
                emit({"type": "stream_event", "event": {"type": "content_block_delta", "delta": {"type": "text_delta", "text": bit}}})
            emit({"type": "result", "result": "(silence)"})
            continue
        if "not for you" in text:
            reply = "(silence)"
        elif "hum first" in text:
            reply = "Mm. Sure."
        else:
            reply = "You said: " + text
        emit({"type": "result", "result": reply})
else:
    task = sys.stdin.read()
    if "loop forever" in task:
        for _ in range(10):
            emit({"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Read", "input": {"f": 1}}]}})
    emit({"type": "assistant", "message": {"content": [{"type": "text", "text": "Working."}]}})
    emit({"type": "result", "result": "SAY: The job is done."})
"""

STUB_FFMPEG = """\
import sys
sys.stdout.buffer.write(sys.stdin.buffer.read())
"""

# swiftc: "compiles" speak.swift into a stub speaker that renders a fake AIFF for each request.
STUB_SWIFTC = """\
import os, sys
out = sys.argv[sys.argv.index("-o") + 1]
with open(out, "w") as f:
    f.write("#!" + sys.executable + "\\n")
    f.write(
        "import json, sys\\n"
        "for line in sys.stdin:\\n"
        "    r = json.loads(line)\\n"
        "    open(r['out'], 'wb').write(b'AIFF' + b'\\\\0' * 2048)\\n"
        "    print('ok', flush=True)\\n"
    )
os.chmod(out, 0o755)
"""

# tools/hear-local: says ready, then answers each clip path, and the live-stream messages.
STUB_HEAR_LOCAL = """\
import json, sys
print(json.dumps({"ready": True}), flush=True)
for line in sys.stdin:
    line = line.strip()
    if line.startswith("{"):
        m = json.loads(line)
        if "pcm" in m:
            print(json.dumps({"partial": "hello th"}), flush=True)
        if m.get("end"):
            print(json.dumps({"text": "hello there"}), flush=True)
    else:
        print(json.dumps({"text": " a clip "}), flush=True)
"""


def _script(path, body):
    path.write_text("#!" + sys.executable + "\n" + body)
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class _Env:
    """One app folder, HOME and running server for the whole test run."""

    def __init__(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp(prefix="lenny-test-")).resolve()
        self.root = self.tmp / "app"
        self.home = self.tmp / "home"
        self.bin = self.tmp / "bin"
        for d in (self.root / "tools" / "hear-local", self.root / "assets" / "vendor", self.home, self.bin):
            d.mkdir(parents=True)
        for name in COPIED:
            shutil.copy(REPO / name, self.root / name)
        (self.root / "assets" / "thumb.jpg").write_bytes(b"\xff\xd8 not really a jpeg")
        (self.root / "assets" / "vendor" / "lib.mjs").write_text("export default 1;\n")
        (self.root / "assets" / ".hidden").write_text("secret")
        (self.root / "secret.txt").write_text("private")
        (self.root / "assets" / "escape").symlink_to(self.root / "secret.txt")
        (self.bin / "say-voices.txt").write_text(SAY_VOICES)
        for name, body in [
            ("say", STUB_SAY),
            ("claude", STUB_CLAUDE),
            ("ffmpeg", STUB_FFMPEG),
            ("swiftc", STUB_SWIFTC),
        ]:
            _script(self.bin / name, body)
        _script(self.root / "tools" / "hear-local" / "hear-local", STUB_HEAR_LOCAL)

        self.port = _free_port()
        os.environ.update(
            HOME=str(self.home), PORT=str(self.port), PATH=f"{self.bin}{os.pathsep}/usr/bin:/bin", LENNY_NO_WARM="1"
        )
        os.environ.pop("ELEVENLABS_API_KEY", None)
        spec = importlib.util.spec_from_file_location("lenny_server", self.root / "server.py")
        self.server = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.server)
        # server.py puts the usual tool folders first; the stubs must win
        os.environ["PATH"] = f"{self.bin}{os.pathsep}/usr/bin:/bin"

        self.httpd = self.server.ThreadingHTTPServer(("127.0.0.1", self.port), self.server.H)
        self.httpd.daemon_threads = True
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        for p in (self.server._brain.get("proc"), self.server._speaker.get("proc"), self.server._hl.get("p")):
            if p and p.poll() is None:
                p.kill()
                p.wait()
        shutil.rmtree(self.tmp, ignore_errors=True)


_env = None


def env():
    global _env
    if _env is None:
        _env = _Env()
        atexit.register(_env.close)
    return _env


class LennyTestCase(unittest.TestCase):
    """Gives each test a clean app folder state and helpers for talking to the running server."""

    @classmethod
    def setUpClass(cls):
        # the server's helper processes outlive single requests by design; their pipes aren't leaks
        warnings.simplefilter("ignore", ResourceWarning)
        e = env()
        cls.env, cls.server, cls.root, cls.home, cls.port = e, e.server, e.root, e.home, e.port

    def setUp(self):
        s = self.server
        for p in [*self.root.glob(".claude-brain*"), self.root / "native-voice.txt", self.root / "control.json"]:
            p.unlink(missing_ok=True)
        for d in (
            self.root / "sessions",
            self.root / "cache",
            self.root / "worklog",
            s.LOCKS,
            self.home / ".claude" / "projects",
        ):
            shutil.rmtree(d, ignore_errors=True)
        (self.home / ".claude.json").unlink(missing_ok=True)
        (self.root / "prompt.md").write_text((REPO / "prompt.md").read_text())
        s._mv.update(t=0, list=[], all=set())
        with s._jobs_lock:
            s._jobs.clear()
        with s._say_lock:
            s._say_jobs.clear()
        s.KEY = ""

    # --- http helpers
    def request(self, method, path, body=None, headers=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        h = {"Host": f"localhost:{self.port}"}
        h.update(headers or {})
        if isinstance(body, (dict, list)):
            body = json.dumps(body).encode()
        c.request(method, path, body=body, headers=h)
        r = c.getresponse()
        data = r.read()
        c.close()
        return r.status, {k.lower(): v for k, v in r.getheaders()}, data

    def get(self, path, headers=None):
        return self.request("GET", path, headers=headers)

    def post(self, path, body=None, headers=None):
        return self.request("POST", path, body if body is not None else {}, headers)

    def post_json(self, path, body=None, headers=None):
        status, _, data = self.post(path, body, headers)
        return status, json.loads(data)

    def wait_for(self, check, timeout=10):
        end = time.time() + timeout
        while time.time() < end:
            v = check()
            if v:
                return v
            time.sleep(0.05)
        self.fail("timed out waiting")

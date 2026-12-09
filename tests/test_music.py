"""Music: /api/music lists the songs in music/, and only audio (plus a song's .txt line) is served from there."""

import json
import shutil
import unittest

from support import LennyTestCase


class Music(LennyTestCase):
    def setUp(self):
        super().setUp()
        self.music = self.root / "music"
        shutil.rmtree(self.music, ignore_errors=True)
        self.addCleanup(shutil.rmtree, self.music, True)

    def songs(self):
        status, _, data = self.get("/api/music")
        self.assertEqual(status, 200)
        return json.loads(data)

    def test_no_folder_is_an_empty_list(self):
        self.assertEqual(self.songs(), [])

    def test_lists_audio_files_sorted(self):
        self.music.mkdir()
        for name in ("b.mp3", "a.M4A", "c.wav", "d.flac", "e.ogg", "README.md", "notes.txt", ".hidden.mp3"):
            (self.music / name).write_bytes(b"x")
        (self.music / "sub.mp3").mkdir()
        self.assertEqual(self.songs(), ["a.M4A", "b.mp3", "c.wav", "d.flac", "e.ogg"])

    def test_song_is_served_with_its_type(self):
        self.music.mkdir()
        (self.music / "a song.mp3").write_bytes(b"ID3" + bytes(1000))
        (self.music / "b.m4a").write_bytes(b"x")
        status, headers, data = self.get("/music/a%20song.mp3")
        self.assertEqual(status, 200)
        self.assertEqual(headers["content-type"], "audio/mpeg")
        self.assertEqual(len(data), 1003)
        self.assertEqual(self.get("/music/b.m4a")[1]["content-type"], "audio/mp4")

    def test_range_request_returns_the_slice(self):
        self.music.mkdir()
        (self.music / "a.mp3").write_bytes(bytes(range(256)) * 4)
        status, headers, data = self.get("/music/a.mp3", {"Range": "bytes=10-19"})
        self.assertEqual(status, 206)
        self.assertEqual(headers["content-range"], "bytes 10-19/1024")
        self.assertEqual(data, bytes(range(10, 20)))
        status, headers, data = self.get("/music/a.mp3", {"Range": "bytes=1000-"})
        self.assertEqual((status, len(data)), (206, 24))
        self.assertEqual(self.get("/music/a.mp3", {"Range": "bytes=5000-"})[0], 416)

    def test_song_line_is_served(self):
        self.music.mkdir()
        (self.music / "a.txt").write_text("Here's one for the late part of the evening.\n")
        self.assertEqual(self.get("/music/a.txt")[0], 200)

    def test_other_files_and_paths_are_refused(self):
        self.music.mkdir()
        (self.music / "README.md").write_text("Put your own songs here.")
        (self.music / "sub").mkdir()
        (self.music / "sub" / "a.mp3").write_bytes(b"x")
        (self.music / ".a.mp3").write_bytes(b"x")
        (self.music / "escape.mp3").symlink_to(self.root / "secret.txt")
        for path in (
            "/music/README.md",
            "/music/",
            "/music/sub/a.mp3",
            "/music/.a.mp3",
            "/music/escape.mp3",
            "/music/missing.mp3",
            "/music/../server.py",
            "/music/%2e%2e/server.py",
        ):
            with self.subTest(path=path):
                self.assertEqual(self.get(path)[0], 404)
        self.assertEqual(self.get("/music/missing.mp3", {"Range": "bytes=0-1"})[0], 404)

    def test_cross_site_request_is_refused(self):
        self.music.mkdir()
        (self.music / "a.mp3").write_bytes(b"x")
        self.assertEqual(self.get("/music/a.mp3", {"Sec-Fetch-Site": "cross-site"})[0], 403)
        self.assertEqual(self.get("/api/music", {"Origin": "https://example.com"})[0], 403)

    def test_brain_rules_mention_the_music(self):
        self.assertIn("THE MUSIC", self.server.BRAIN_RULES)
        self.assertNotIn("There is no music", self.server.BRAIN_RULES)


if __name__ == "__main__":
    unittest.main()

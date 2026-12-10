"""Voice selection with a stubbed `say`, and the voice pipeline with stubbed speaker and ffmpeg."""

import json
import unittest

from support import LennyTestCase


class MacVoices(LennyTestCase):
    def test_menu_is_english_best_first_without_siri_or_novelty(self):
        self.assertEqual(
            self.server.mac_voices(),
            ["Ava (Premium)", "Aaron (Enhanced)", "Fiona (Enhanced)", "Grandpa (English (US))", "Samantha"],
        )

    def test_installed_voices_include_every_language(self):
        self.assertIn("Thomas", self.server.installed_voices())
        self.assertIn("Albert", self.server.installed_voices())

    def test_without_a_key_the_best_voice_is_used(self):
        self.assertEqual(self.server.native_voice(), "Ava (Premium)")

    def test_native_voice_file_wins(self):
        (self.root / "native-voice.txt").write_text("Samantha\n")
        self.assertEqual(self.server.native_voice(), "Samantha")

    def test_uninstalled_voice_in_the_file_is_ignored(self):
        (self.root / "native-voice.txt").write_text("Nobody (Premium)")
        self.assertEqual(self.server.native_voice(), "Ava (Premium)")

    def test_with_a_key_and_no_file_elevenlabs_is_used(self):
        self.server.KEY = "sk-test"
        self.assertEqual(self.server.native_voice(), "")
        self.assertEqual(self.server.voice_status()["kind"], "elevenlabs")
        self.assertEqual(self.server.usable_voice("nobody"), "fred")
        self.assertEqual(self.server.usable_voice("alba"), "alba")

    def test_placeholder_key_is_no_key(self):
        rk = self.server.real_key
        self.assertEqual(rk("your-elevenlabs-key"), "")
        self.assertEqual(rk("<your key>"), "")
        self.assertEqual(rk(""), "")
        self.assertEqual(rk("sk_0123abcd"), "sk_0123abcd")

    def test_status(self):
        status, _, body = self.get("/api/voice")
        out = json.loads(body)
        self.assertEqual(status, 200)
        self.assertEqual(out["voice"], "Ava (Premium)")
        self.assertEqual(out["kind"], "premium")
        self.assertFalse(out["has_key"])
        self.assertEqual(out["better"], ["Ava (Premium)", "Aaron (Enhanced)", "Fiona (Enhanced)"])

    def test_characters_prefer_premium_voices(self):
        chars = self.server.CHARACTERS
        self.assertEqual(self.server.char_voice(chars["lenny"]), "Aaron (Enhanced)")  # Enhanced male before Grandpa
        self.assertEqual(self.server.char_voice(chars["leela"]), "Fiona (Enhanced)")  # Scottish before American Premium

    def test_unusable_voice_falls_back(self):
        self.assertEqual(self.server.usable_voice("Nobody"), "Ava (Premium)")
        self.assertEqual(self.server.usable_voice("Samantha"), "Samantha")


class Speaking(LennyTestCase):
    def test_say_renders_then_replays_from_cache(self):
        status, headers, body = self.get("/api/say?text=I%27m%20here.&who=Samantha")
        self.assertEqual(status, 200)
        self.assertEqual(headers["content-type"], "audio/mpeg")
        self.assertTrue(body.startswith(b"AIFF"))
        self.wait_for(lambda: list((self.root / "cache" / "say").glob("*.mp3")))
        status, headers, again = self.get("/api/say?text=I%27m%20here.&who=Samantha")
        self.assertEqual((status, again), (200, body))
        self.assertEqual(headers["accept-ranges"], "bytes")

    def test_range_request_on_a_cached_line(self):
        self.get("/api/say?text=Go%20on.&who=Samantha")
        self.wait_for(lambda: list((self.root / "cache" / "say").glob("*.mp3")))
        status, headers, part = self.get("/api/say?text=Go%20on.&who=Samantha", {"Range": "bytes=0-3"})
        self.assertEqual((status, part), (206, b"AIFF"))
        self.assertTrue(headers["content-range"].startswith("bytes 0-3/"))
        status, _, _ = self.get("/api/say?text=Go%20on.&who=Samantha", {"Range": "bytes=999999-"})
        self.assertEqual(status, 416)

    def test_curly_quotes_share_a_cache_entry(self):
        self.get("/api/say?text=I%E2%80%99m%20here.&who=Samantha")
        self.wait_for(lambda: list((self.root / "cache" / "say").glob("*.mp3")))
        self.get("/api/say?text=I%27m%20here.&who=Samantha")
        self.assertEqual(len(list((self.root / "cache" / "say").glob("*.mp3"))), 1)

    def test_long_lines_are_cached_for_say_that_again(self):
        status, _, _ = self.get("/api/say?text=" + "a" * 250 + "&who=Samantha")
        self.assertEqual(status, 200)
        self.assertEqual(len(list((self.root / "cache" / "say").glob("*.mp3"))), 1)

    def test_elevenlabs_without_a_key_is_an_error(self):
        with self.assertRaises(RuntimeError):
            self.server.say_stream("fred", "hi", 1, 0.5, 0.5)

    def test_parse_range(self):
        pr = self.server.H.parse_range
        self.assertEqual(pr("bytes=0-1", 10), (0, 1))
        self.assertEqual(pr("bytes=0-", 10), (0, 9))
        self.assertEqual(pr("bytes=4-100", 10), (4, 9))
        self.assertEqual(pr("bytes=-3", 10), (7, 9))
        self.assertEqual(pr("bytes=-30", 10), (0, 9))
        self.assertEqual(pr("bytes=2-5,7-8", 10), (2, 5))
        self.assertIsNone(pr("bytes=10-", 10))
        self.assertIsNone(pr("bytes=0-", 0))


class Hearing(LennyTestCase):
    def test_a_clip_is_heard_and_logged(self):
        status, _, body = self.request("POST", "/api/hear", b"\0" * 64000)
        self.assertEqual((status, json.loads(body)), (200, {"text": "a clip"}))
        self.assertIn("\tmac\ta clip", (self.root / "heard.log").read_text())

    def test_live_hearing(self):
        self.assertEqual(self.post_json("/api/hear-live", {"start": True})[1], {"partial": ""})
        # the newest guess arrives in the background, so it shows on a following chunk
        self.wait_for(lambda: self.post_json("/api/hear-live", {"pcm": "AAAA"})[1]["partial"] == "hello th")
        self.assertEqual(self.post_json("/api/hear-live", {"end": True})[1], {"text": "hello there"})

    def test_no_key_means_no_paid_fallback(self):
        with self.assertRaises(RuntimeError):
            self.server.hear_scribe(b"")


if __name__ == "__main__":
    unittest.main()

"""The static allowlist: the page and assets/ are served, nothing else in the folder is."""

import json
import unittest

from support import LennyTestCase


class StaticAllowlist(LennyTestCase):
    def status(self, path):
        return self.get(path)[0]

    def test_page_and_assets_are_served(self):
        for path in ("/", "/index.html", "/favicon.svg", "/assets/thumb.jpg", "/assets/vendor/lib.mjs"):
            with self.subTest(path=path):
                self.assertEqual(self.status(path), 200)

    def test_query_strings_are_ignored(self):
        self.assertEqual(self.status("/index.html?v=2"), 200)

    def test_private_files_are_not_served(self):
        for path in ("/server.py", "/prompt.md", "/voices.json", "/VERSION", "/secret.txt", "/tools/speak.swift"):
            with self.subTest(path=path):
                self.assertEqual(self.status(path), 404)

    def test_dot_segments_are_refused(self):
        paths = [
            "/assets/../server.py",
            "/assets/%2e%2e/server.py",
            "/assets/%2E%2E/server.py",
            "/assets/%2e%2E/secret.txt",
            "/assets/.%2e/server.py",
            "/assets/..%2fserver.py",
            "/assets/%2e%2e%2fserver.py",
            "/assets/vendor/%2e%2e/%2e%2e/server.py",
            "/%2e%2e/etc/passwd",
            "/assets/%2e/thumb.jpg",
            "/assets/..%5cserver.py",
        ]
        for path in paths:
            with self.subTest(path=path):
                self.assertEqual(self.status(path), 404)

    def test_hidden_files_are_refused(self):
        self.assertEqual(self.status("/assets/.hidden"), 404)
        self.assertEqual(self.status("/.claude-brain.json"), 404)

    def test_symlink_out_of_assets_is_refused(self):
        self.assertEqual(self.status("/assets/escape"), 404)

    def test_directory_listing_is_refused(self):
        self.assertEqual(self.status("/assets/"), 404)
        self.assertEqual(self.status("/assets/vendor/"), 404)

    def test_null_byte_is_refused(self):
        self.assertEqual(self.status("/assets/thumb.jpg%00.txt"), 404)

    def test_module_and_wasm_types(self):
        _, headers, _ = self.get("/assets/vendor/lib.mjs")
        self.assertEqual(headers["content-type"], "text/javascript")
        self.assertEqual(self.server.H.extensions_map[".wasm"], "application/wasm")

    def test_control_json_is_empty_until_written(self):
        status, _, body = self.get("/control.json")
        self.assertEqual((status, json.loads(body)), (200, {}))
        (self.root / "control.json").write_text('{"speed": 0.9}')
        status, _, body = self.get("/control.json")
        self.assertEqual((status, json.loads(body)), (200, {"speed": 0.9}))

    def test_static_ok_directly(self):
        ok = self.server.static_ok
        self.assertTrue(ok("/"))
        self.assertTrue(ok("/assets/thumb.jpg"))
        self.assertFalse(ok("/assets/missing.jpg"))
        self.assertFalse(ok("/assets"))
        self.assertFalse(ok("/assets/%2e%2e/server.py"))
        self.assertFalse(ok("/assets/a\\b"))


if __name__ == "__main__":
    unittest.main()

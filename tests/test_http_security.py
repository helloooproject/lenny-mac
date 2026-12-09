"""Who may talk to the server: this Mac, Lenny's own page, and his own tools."""

import unittest

from support import LennyTestCase


class OriginChecks(LennyTestCase):
    def test_plain_local_request_is_allowed(self):
        self.assertEqual(self.get("/")[0], 200)

    def test_own_origin_is_allowed(self):
        for host in ("localhost", "127.0.0.1", "[::1]"):
            with self.subTest(host=host):
                status, _, _ = self.get("/api/voice", {"Origin": f"http://{host}:{self.port}"})
                self.assertEqual(status, 200)

    def test_other_origin_is_refused(self):
        status, _, _ = self.get("/api/voice", {"Origin": "https://example.com"})
        self.assertEqual(status, 403)

    def test_other_origin_cannot_post(self):
        status, _, _ = self.post("/api/stop", {}, {"Origin": "https://example.com"})
        self.assertEqual(status, 403)

    def test_same_host_other_port_is_refused(self):
        status, _, _ = self.get("/api/voice", {"Origin": f"http://localhost:{self.port + 1}"})
        self.assertEqual(status, 403)

    def test_foreign_host_header_is_refused(self):
        # DNS rebinding: a page on evil.test resolved to 127.0.0.1 still sends its own Host
        status, _, _ = self.get("/", {"Host": f"evil.test:{self.port}"})
        self.assertEqual(status, 403)

    def test_cross_site_fetch_is_refused(self):
        for site in ("cross-site", "same-site"):
            with self.subTest(site=site):
                self.assertEqual(self.get("/api/voice", {"Sec-Fetch-Site": site})[0], 403)

    def test_same_origin_and_direct_fetch_are_allowed(self):
        for site in ("same-origin", "none"):
            with self.subTest(site=site):
                self.assertEqual(self.get("/api/voice", {"Sec-Fetch-Site": site})[0], 200)

    def test_foreign_referer_is_refused(self):
        self.assertEqual(self.get("/", {"Referer": "https://example.com/page"})[0], 403)

    def test_own_referer_is_allowed(self):
        self.assertEqual(self.get("/", {"Referer": f"http://localhost:{self.port}/"})[0], 200)

    def test_security_headers(self):
        _, headers, _ = self.get("/")
        self.assertEqual(headers.get("x-content-type-options"), "nosniff")
        self.assertEqual(headers.get("cache-control"), "no-cache")


class TokenRoutes(LennyTestCase):
    def test_job_needs_the_token(self):
        status, body = self.post_json("/api/job", {"task": "do something"})
        self.assertEqual((status, body), (403, {"error": "forbidden"}))

    def test_thread_needs_the_token(self):
        status, body = self.post_json("/api/thread", {"project": "general"}, {"X-Lenny-Token": "wrong"})
        self.assertEqual((status, body), (403, {"error": "forbidden"}))

    def test_thread_with_the_token(self):
        status, body = self.post_json("/api/thread", {"project": "general"}, {"X-Lenny-Token": self.server.TOKEN})
        self.assertEqual(status, 200)
        self.assertEqual(body["active"], "general")

    def test_child_env_carries_the_token_but_not_the_key(self):
        import os

        os.environ["ELEVENLABS_API_KEY"] = "sk-test"
        try:
            e = self.server.child_env()
        finally:
            del os.environ["ELEVENLABS_API_KEY"]
        self.assertEqual(e["LENNY_TOKEN"], self.server.TOKEN)
        self.assertEqual(e["LENNY_PORT"], str(self.port))
        self.assertNotIn("ELEVENLABS_API_KEY", e)


class BodyLimits(LennyTestCase):
    def raw_post(self, length):
        import http.client

        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        c.putrequest("POST", "/api/log")
        c.putheader("Host", f"localhost:{self.port}")
        c.putheader("Content-Length", length)
        c.endheaders()
        r = c.getresponse()
        r.read()
        c.close()
        return r.status

    def test_too_big_is_refused_before_reading(self):
        self.assertEqual(self.raw_post(str(self.server.MAX_BODY + 1)), 413)

    def test_negative_length_is_refused(self):
        self.assertEqual(self.raw_post("-5"), 413)

    def test_garbage_length_is_refused(self):
        self.assertEqual(self.raw_post("lots"), 413)

    def test_unknown_routes_are_404(self):
        self.assertEqual(self.post("/api/nope")[0], 404)
        self.assertEqual(self.get("/api/nope")[0], 404)


if __name__ == "__main__":
    unittest.main()

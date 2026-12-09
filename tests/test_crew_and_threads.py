"""Companions (crew_api) and project threads (switch_thread, brain_session)."""

import json
import unittest

from support import LennyTestCase


class Crew(LennyTestCase):
    def setUp(self):
        super().setUp()
        self.project = self.env.tmp / "projects" / "website"
        self.project.mkdir(parents=True, exist_ok=True)
        (self.home / ".claude.json").write_text(json.dumps({"projects": {str(self.project): {}, str(self.home): {}}}))

    def crew(self, body=None):
        status, out = self.post_json("/api/crew", body or {})
        self.assertEqual(status, 200)
        return out

    def test_everyone_starts_with_lenny(self):
        out = self.crew()
        self.assertEqual([c["name"] for c in out["crew"]], ["Lenny"])
        self.assertEqual(out["active"], "general")
        self.assertEqual(out["crew"][0]["folder"], "general")
        self.assertEqual(out["max"], 3)

    def test_projects_come_from_claude_json_without_home(self):
        out = self.crew()
        self.assertEqual(out["projects"], [{"name": "website", "path": str(self.project)}])

    def test_add_leela_on_a_project(self):
        out = self.crew({"add": {"character": "leela", "project": str(self.project)}})
        leela = out["crew"][-1]
        self.assertEqual((leela["name"], leela["face"], leela["project"]), ("Leela", "woman", "website"))
        self.assertEqual(out["active"], leela["key"])

    def test_add_refuses_a_missing_folder(self):
        out = self.crew({"add": {"character": "lenny", "project": str(self.env.tmp / "nope")}})
        self.assertEqual(out, {"error": "That folder doesn't exist."})

    def test_three_at_most(self):
        self.crew({"add": {"character": "lenny"}})
        self.crew({"add": {"character": "leela"}})
        self.assertIn("error", self.crew({"add": {"character": "lenny"}}))

    def test_names_and_personality_are_trimmed(self):
        out = self.crew({"add": {"character": "lenny", "name": "  " + "x" * 40, "personality": "y" * 500}})
        m = out["crew"][-1]
        self.assertEqual(len(m["name"]), 24)
        self.assertEqual(len(m["personality"]), 200)

    def test_edit_moves_folder_and_drops_the_old_session(self):
        key = self.crew({"add": {"character": "lenny"}})["active"]
        t = json.loads((self.root / ".claude-brain.json").read_text())
        t["sessions"][key] = "abc"
        (self.root / ".claude-brain.json").write_text(json.dumps(t))
        out = self.crew({"edit": {"key": key, "project": str(self.project), "name": "Len"}})
        m = next(c for c in out["crew"] if c["key"] == key)
        self.assertEqual((m["folder"], m["name"]), (str(self.project), "Len"))
        self.assertNotIn(key, json.loads((self.root / ".claude-brain.json").read_text())["sessions"])

    def test_edit_face_switches_character(self):
        out = self.crew({"edit": {"key": "general", "face": "woman"}})
        self.assertEqual(out["crew"][0]["name"], "Leela")

    def test_switch_and_remove(self):
        key = self.crew({"add": {"character": "leela"}})["active"]
        self.assertEqual(self.crew({"switch": "general"})["active"], "general")
        self.assertEqual(self.crew({"switch": "nobody"}), {"error": "No one by that name."})
        out = self.crew({"remove": key})
        self.assertEqual([c["key"] for c in out["crew"]], ["general"])
        self.assertEqual(self.crew({"remove": "general"}), {"error": "Keep at least one."})

    def test_removing_the_active_one_activates_the_first(self):
        key = self.crew({"add": {"character": "leela"}})["active"]
        self.assertEqual(self.crew({"remove": key})["active"], "general")

    def test_state_file_is_private(self):
        self.crew({"add": {"character": "lenny"}})
        self.assertEqual((self.root / ".claude-brain.json").stat().st_mode & 0o777, 0o600)


class Threads(LennyTestCase):
    def setUp(self):
        super().setUp()
        self.project = self.env.tmp / "projects" / "api"
        self.project.mkdir(parents=True, exist_ok=True)

    def test_switch_to_a_project_adds_a_companion(self):
        out = self.server.switch_thread(str(self.project))
        self.assertFalse(out["resuming"])
        self.assertEqual(self.server.folder_of(out["active"]), str(self.project))
        self.assertEqual(self.server.thread_name(str(self.project)), "api")

    def test_switching_back_reuses_the_same_companion(self):
        a = self.server.switch_thread(str(self.project))["active"]
        self.server.switch_thread("general")
        self.assertEqual(self.server.switch_thread(str(self.project))["active"], a)

    def test_missing_folder(self):
        self.assertIn("error", self.server.switch_thread(str(self.env.tmp / "missing")))

    def test_new_starts_a_fresh_session(self):
        sid, resumed, key = self.server.brain_session()
        self.assertEqual((resumed, key), (False, "general"))
        self.server.switch_thread("new")
        self.assertNotEqual(self.server.brain_session()[0], sid)

    def test_session_is_resumed_only_if_claude_saved_it(self):
        first, resumed, _ = self.server.brain_session()
        self.assertFalse(resumed)
        sid, resumed, _ = self.server.brain_session()  # never saved by Claude: a new id, not a resume
        self.assertEqual((sid != first, resumed), (True, False))
        saved = self.home / ".claude" / "projects" / "some-project"
        saved.mkdir(parents=True)
        (saved / f"{sid}.jsonl").write_text("{}\n")
        self.assertEqual(self.server.brain_session(), (sid, True, "general"))

    def test_each_thread_has_its_own_session(self):
        general = self.server.brain_session()[0]
        self.server.switch_thread(str(self.project))
        self.assertNotEqual(self.server.brain_session()[0], general)

    def test_unreadable_state_falls_back_to_the_backup(self):
        self.server.switch_thread(str(self.project))
        good = json.loads((self.root / ".claude-brain.json").read_text())
        (self.root / ".claude-brain.json").write_text("{ half written")
        self.assertEqual(self.server._threads()["active"], good["active"])

    def test_unreadable_state_without_backup_is_not_overwritten(self):
        (self.root / ".claude-brain.json").write_text("{ half written")
        with self.assertRaises(RuntimeError):
            self.server._threads()
        self.assertEqual((self.root / ".claude-brain.json").read_text(), "{ half written")

    def test_thread_route_with_token(self):
        status, out = self.post_json(
            "/api/thread", {"project": str(self.project)}, {"X-Lenny-Token": self.server.TOKEN}
        )
        self.assertEqual(status, 200)
        self.assertEqual(self.server.folder_of(out["active"]), str(self.project))

    def test_three_open_is_the_most(self):
        for name in ("a", "b"):
            d = self.env.tmp / "projects" / name
            d.mkdir(parents=True, exist_ok=True)
            self.assertNotIn("error", self.server.switch_thread(str(d)))
        self.assertIn("error", self.server.switch_thread(str(self.project)))


if __name__ == "__main__":
    unittest.main()

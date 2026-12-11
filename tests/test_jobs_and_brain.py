"""Project locks, background workers and the brain's turns, against a stub `claude`."""

import json
import os
import time
import unittest

from support import LennyTestCase


class Locks(LennyTestCase):
    def setUp(self):
        super().setUp()
        self.project = self.env.tmp / "projects" / "shop"
        self.project.mkdir(parents=True, exist_ok=True)
        self.job = {"id": 1, "task": "rebuild the shop"}

    def test_take_and_drop(self):
        s = self.server
        self.assertTrue(s.take_lock(str(self.project), self.job))
        held = json.loads(s.lock_file(str(self.project)).read_text())
        self.assertEqual((held["holder"], held["job_id"], held["pid"]), ("lenny", 1, os.getpid()))
        self.assertFalse(s.take_lock(str(self.project), {"id": 2, "task": "other"}))
        s.drop_lock(str(self.project), {"id": 2, "task": "other"})  # not ours: stays
        self.assertTrue(s.lock_file(str(self.project)).exists())
        s.drop_lock(str(self.project), self.job)
        self.assertFalse(s.lock_file(str(self.project)).exists())

    def test_stale_lock_from_a_dead_server_is_cleared(self):
        s = self.server
        s.LOCKS.mkdir(parents=True, exist_ok=True)
        s.lock_file(str(self.project)).write_text(json.dumps({"holder": "lenny", "pid": 2**22 + 12345}))
        self.assertIsNone(s.lock_holder(str(self.project)))
        self.assertTrue(s.take_lock(str(self.project), self.job))

    def test_unreadable_lock_counts_as_held(self):
        s = self.server
        s.LOCKS.mkdir(parents=True, exist_ok=True)
        s.lock_file(str(self.project)).write_text("not json")
        self.assertEqual(s.lock_holder(str(self.project))["holder"], "someone")

    def test_refusal_says_who_and_what(self):
        s = self.server
        s.take_lock(str(self.project), self.job)
        msg = s.lock_refusal(str(self.project))
        self.assertIn("I'm already working in shop: rebuild the shop", msg)
        self.assertIn("minutes ago", msg)

    def test_job_is_refused_while_locked_unless_forced(self):
        s = self.server
        s.take_lock(str(self.project), {"id": 99, "task": "something else"})
        out = s.start_job("edit the shop", str(self.project))
        self.assertIn("refused", out)
        out = s.start_job("edit the shop", str(self.project), force=True)
        self.assertIn("started", out)
        self.wait_for(lambda: s._jobs[-1]["status"] == "done")
        self.assertFalse(s.lock_file(str(self.project)).exists())


class Workers(LennyTestCase):
    def finished(self):
        status, out = self.post_json("/api/jobs")
        self.assertEqual(status, 200)
        return out["done"]

    def test_job_runs_and_reports_once(self):
        status, out = self.post_json("/api/job", {"task": "tidy the notes"}, {"X-Lenny-Token": self.server.TOKEN})
        self.assertEqual(status, 200)
        self.assertIn("started", out)
        done = self.wait_for(self.finished)
        self.assertEqual(done[0]["result"], "The job is done.")
        self.assertEqual(self.finished(), [])
        self.assertTrue(list((self.root / "worklog" / "jobs").glob("*.txt")))

    def test_job_steps_are_in_the_working_list(self):
        j = self.server.start_job("tidy up")
        self.wait_for(self.finished)
        status, out = self.post_json("/api/working")
        job = next(x for x in out["jobs"] if x["id"] == j["started"])
        self.assertIn({"k": "text", "s": "Working."}, [{"k": x["k"], "s": x["s"]} for x in job["steps"]])

    def test_empty_task_is_refused(self):
        status, out = self.post_json("/api/job", {"task": "  "}, {"X-Lenny-Token": self.server.TOKEN})
        self.assertEqual(out, {"error": "no task"})

    def test_a_looping_worker_is_stopped(self):
        self.server.start_job("loop forever")
        done = self.wait_for(self.finished)
        self.assertIn("kept repeating the same step", done[0]["result"])

    def test_working_badge(self):
        self.server.start_job("tidy the notes")
        self.wait_for(lambda: self.server._jobs[-1]["status"] == "done")
        status, out = self.post_json("/api/working")
        self.assertEqual(out["jobs"][0]["task"], "tidy the notes")

    def test_stop_drops_queued_jobs(self):
        s = self.server
        with s._jobs_lock:
            s._jobs.append(
                {
                    "id": 500,
                    "task": "later",
                    "project": "",
                    "status": "queued",
                    "t": time.time(),
                    "result": "",
                    "told": False,
                }
            )
        status, out = self.post_json("/api/stop")
        self.assertGreaterEqual(out["stopped"], 1)
        self.assertEqual(s._jobs[-1]["status"], "stopped")


class Brain(LennyTestCase):
    def turn(self, text):
        status, _, body = self.post("/api/claude", {"text": text})
        self.assertEqual(status, 200)
        return [json.loads(line) for line in body.decode().splitlines()]

    def test_a_turn_streams_the_reply(self):
        self.assertEqual(self.turn("hello"), [{"reply": "You said: hello"}])

    def test_work_is_announced_before_the_reply(self):
        lines = self.turn("please use a tool")
        self.assertEqual(lines[0], {"working": True})
        self.assertEqual(lines[-1]["reply"], "You said: please use a tool")
        # real work leaves a written recap: what was asked, what he said, each step
        recap = lines[-1]["recap"]
        self.assertEqual((recap["task"], recap["said"]), ("please use a tool", "You said: please use a tool"))
        self.assertTrue(recap["steps"])

    def test_sentences_are_spoken_while_he_writes(self):
        lines = self.turn("please talk in pieces")
        says = [ln["say"] for ln in lines if "say" in ln]
        self.assertEqual(says[0], "Here is the first sentence of it.")  # out before the answer is finished
        self.assertEqual(
            " ".join(says), "Here is the first sentence of it. And here is the second one, a bit longer. The end"
        )
        self.assertTrue(lines[-1]["streamed"])  # so the page doesn't say it twice

    def test_silence_is_never_streamed(self):
        lines = self.turn("silent pieces")
        self.assertEqual(lines, [{"reply": ""}])

    def test_silence_means_no_reply(self):
        self.assertEqual(self.turn("this is not for you"), [{"reply": ""}])

    def test_a_leading_hum_is_dropped(self):
        self.assertEqual(self.turn("hum first"), [{"reply": "Sure."}])

    def test_live_jobs_are_passed_along(self):
        s = self.server
        with s._jobs_lock:
            s._jobs.append(
                {
                    "id": 7,
                    "task": "deploy",
                    "project": "",
                    "status": "running",
                    "t": time.time(),
                    "result": "",
                    "told": False,
                }
            )
        self.assertIn("[Jobs now: #7 running 0m: deploy] hi", self.turn("hi")[0]["reply"])

    def test_a_stuck_turn_says_so_instead_of_waiting(self):
        s = self.server
        old = s.BRAIN_MAX_S
        s.BRAIN_MAX_S = 1
        try:
            t0 = time.time()
            self.assertEqual(self.turn("please hang forever")[-1], {"reply": s.NO_REPLY})
            self.assertLess(time.time() - t0, 10)  # not the 30s the stuck child holds the pipe
        finally:
            s.BRAIN_MAX_S = old
        self.assertEqual(self.turn("hello again"), [{"reply": "You said: hello again"}])  # and the next turn works

    def test_an_empty_answer_is_never_silence(self):
        self.assertEqual(self.turn("say nothing"), [{"reply": self.server.NO_REPLY}])

    def test_an_empty_answer_after_starting_a_job(self):
        lines = self.turn("start a job")
        self.assertEqual(lines[0], {"working": True})
        self.assertEqual(lines[-1], {"reply": "One moment."})
        status, out = self.post_json("/api/working")
        self.assertEqual(out["brain"]["steps"][-1]["s"], "Started a background job")

    def test_steps_read_like_a_person_wrote_them(self):
        st = self.server.step_text
        self.assertEqual(
            st("mcp__claude-in-chrome__navigate", {"url": "https://www.example.com/apps/"}),
            "Chrome: open example.com/apps",
        )
        self.assertEqual(st("Bash", {"command": "git status"}), "Helper: Checking the code history")
        self.assertEqual(
            st("Bash", {"command": "cd x; for f in *.png; do sips -g a $f; done"}), "Helper: Checking the images"
        )
        self.assertEqual(st("Read", {"file_path": "/a/b/README.md"}), "Read: README.md")
        self.assertEqual(st("WebSearch", {"query": "weather"}), "Web search: weather")

    def test_turns_are_logged(self):
        self.turn("note this")
        self.assertIn("note this", (self.root / "hands.log").read_text())

    def test_rules_name_the_app_folder(self):
        self.assertIn(str(self.root / "tools" / "thread.sh"), self.server.BRAIN_RULES)
        self.assertIn(str(self.root / "tools" / "reconnect.sh"), self.server.BRAIN_RULES)


class Transcript(LennyTestCase):
    def test_log_appends_privately(self):
        self.post_json("/api/log", {"who": "you", "text": "evening"})
        self.post_json("/api/log", {"who": "lenny", "text": "Evening."})
        (day,) = (self.root / "sessions").glob("*.txt")
        lines = day.read_text().splitlines()
        self.assertTrue(lines[0].endswith("You: evening"))
        self.assertTrue(lines[1].endswith("Lenny: Evening."))
        self.assertEqual(day.stat().st_mode & 0o777, 0o600)

    def test_prompt_round_trip(self):
        status, out = self.post_json("/api/prompt", {"prompt": "Be brief."})
        self.assertEqual(out, {"ok": True})
        self.assertEqual(json.loads(self.get("/api/config")[2]), {"prompt": "Be brief."})

    def test_empty_prompt_is_not_saved(self):
        status, out = self.post_json("/api/prompt", {"prompt": "  "})
        self.assertIn("error", out)
        self.assertNotEqual((self.root / "prompt.md").read_text().strip(), "")


if __name__ == "__main__":
    unittest.main()

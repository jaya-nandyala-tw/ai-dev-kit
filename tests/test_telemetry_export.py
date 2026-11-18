import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / ".github" / "hooks"))

import telemetry_export as te  # noqa: E402

CARD = {
    "session_id": "sess-1",
    "user_id": "keerthanac-0611",
    "story_keys": ["PROJ-1"],
    "story_prompt": "Fix login for keerthanac-0611 (a.b@corp.com)",
    "stage": "pr",
    "session_start_ms": 1_794_711_129_913,
    "session_end_ms": 1_794_712_129_913,
    "session_duration_ms": 1_000_000,
    "manual_review_ms": 5000,
    "prompt_count": 2,
    "prompt_history": ["secret prompt text"],
    "subagent_breakdown": [{"agent_name": "implement", "runs": 2, "duration_ms": 900}],
    "skill_breakdown": [],
    "otel": None,
}


class MaskingTests(unittest.TestCase):
    def test_mask_is_stable_salted_and_case_insensitive(self):
        a = te.mask_user("Alice", "salt")
        self.assertEqual(a, te.mask_user("alice", "salt"))
        self.assertNotEqual(a, te.mask_user("alice", "other"))
        self.assertRegex(a, r"^u_[0-9a-f]{12}$")

    def test_missing_salt_or_user(self):
        self.assertEqual(te.mask_user("alice", None), "u_anonymous")
        self.assertEqual(te.mask_user(None, "salt"), "u_unknown")


class PayloadTests(unittest.TestCase):
    def test_payload_has_no_pii(self):
        payload = te.build_payload(CARD, "salt")
        blob = str(payload)
        self.assertNotIn("keerthanac-0611", blob)
        self.assertNotIn("a.b@corp.com", blob)
        self.assertNotIn("secret prompt text", blob)
        self.assertNotIn("user_id", payload)
        self.assertEqual(payload["user_ref"], te.mask_user("keerthanac-0611", "salt"))
        self.assertEqual(payload["subagents"][0]["name"], "implement")


class ArchiveTests(unittest.TestCase):
    def test_old_completed_sessions_are_archived_but_outbox_is_kept(self):
        import os
        import time
        import session_store

        with tempfile.TemporaryDirectory() as tmp:
            logs = Path(tmp)
            old, new = logs / "completed" / "old", logs / "completed" / "new"
            for folder in (old, new):
                folder.mkdir(parents=True)
                (folder / "hooks.jsonl").write_text("{}\n")
            (logs / "outbox").mkdir()
            (logs / "outbox" / "old.json").write_text("{}")
            ten_days_ago = time.time() - 10 * 86400
            os.utime(old / "hooks.jsonl", (ten_days_ago, ten_days_ago))

            self.assertEqual(session_store.archive_completed(logs), ["old"])
            self.assertFalse(old.exists())
            self.assertTrue(new.exists())
            self.assertTrue((logs / "archive" / "old.tar.gz").exists())
            self.assertTrue((logs / "outbox" / "old.json").exists())


class OutboxTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.logs = Path(self.tmp.name)
        self.env = self.logs / ".env"
        self.env.write_text("TELEMETRY_API_URL=http://x\nTELEMETRY_API_KEY=k\n")
        (self.logs / "outbox").mkdir()
        (self.logs / "outbox" / "sess-1.json").write_text("{}")

    def tearDown(self):
        self.tmp.cleanup()

    def _flush(self, result):
        with patch.object(te, "post_payload", return_value=result):
            return te.flush_outbox(self.logs, self.env)

    def test_sent_file_is_removed(self):
        self.assertEqual(self._flush("sent")["sent"], 1)
        self.assertFalse((self.logs / "outbox" / "sess-1.json").exists())

    def test_retry_keeps_file(self):
        self.assertEqual(self._flush("retry")["retry"], 1)
        self.assertTrue((self.logs / "outbox" / "sess-1.json").exists())

    def test_rejected_is_parked(self):
        self.assertEqual(self._flush("rejected")["rejected"], 1)
        self.assertTrue((self.logs / "outbox" / "sess-1.json.rejected").exists())

    def test_disabled_without_config(self):
        self.env.write_text("")
        self.assertEqual(te.export_sessions(None, self.logs, self.env)["status"], "disabled")


if __name__ == "__main__":
    unittest.main()

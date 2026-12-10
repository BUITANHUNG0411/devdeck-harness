import datetime
import json
import os
import tempfile
import unittest

from devdeck_harness import journal
from devdeck_harness.runner_state import open_decision, read_answers

NOW = "2026-01-01T00:00:00+00:00"
PAST_DEADLINE = "2026-01-04T00:00:00+00:00"  # more than 48 hours after NOW

REQUEST_KEYS = {
    "schema", "id", "task", "kind", "question_vi", "context_vi", "options",
    "recommendation", "default", "deadline", "blocks", "status", "evidence",
}


class DecisionWiringTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = os.path.join(tmp.name, "state")
        os.makedirs(self.state)
        self.conn = journal.connect(os.path.join(tmp.name, "journal.db"))
        self.addCleanup(self.conn.close)

    def request(self, decision_id):
        path = os.path.join(self.state, "decisions", decision_id + ".json")
        with open(path, encoding="utf-8") as f:
            return json.load(f)

    def write_answer(self, decision_id, data):
        path = os.path.join(self.state, "decisions", decision_id + ".answer.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f)

    def answer(self, decision_id, choice, by="owner"):
        return {"schema": 1, "id": decision_id, "choice": choice, "by": by}

    def row(self, decision_id):
        return self.conn.execute(
            "SELECT status, answer, answered_by FROM decisions WHERE id = ?",
            (decision_id,),
        ).fetchone()

    def events(self, kind):
        return self.conn.execute(
            "SELECT detail FROM events WHERE kind = ? ORDER BY number", (kind,)
        ).fetchall()

    def test_request_file_has_every_key_and_parses(self):
        decision = open_decision(
            self.conn, self.state, "T-001", "grant", ["grant", "deny"], NOW
        )
        data = self.request(decision)
        self.assertEqual(set(data), REQUEST_KEYS)
        self.assertEqual(data["schema"], 1)
        self.assertEqual(data["id"], decision)
        self.assertEqual(data["task"], "T-001")
        self.assertEqual(data["kind"], "grant")
        self.assertEqual(data["status"], "OPEN")
        self.assertEqual(data["blocks"], "task")
        self.assertEqual(data["evidence"], [])
        self.assertEqual(data["recommendation"], "grant")
        self.assertEqual(data["default"], "deny")
        self.assertEqual(
            data["options"],
            [
                {"id": "grant", "label_vi": "Cho thêm 1 lần thử"},
                {"id": "deny", "label_vi": "Không cho thêm"},
            ],
        )
        deadline = datetime.datetime.fromisoformat(data["deadline"])
        self.assertIsNotNone(deadline.tzinfo)
        self.assertEqual(
            deadline - datetime.datetime.fromisoformat(NOW),
            datetime.timedelta(hours=48),
        )
        self.assertTrue(os.path.exists(os.path.join(self.state, "decisions", decision + ".md")))

    def test_invalid_choice_stays_open_with_one_event(self):
        decision = open_decision(self.conn, self.state, "T-001", "merge", ["a", "b"], NOW)
        self.write_answer(decision, self.answer(decision, "zzz"))
        self.assertEqual(read_answers(self.conn, self.state, NOW), [])
        self.assertEqual(read_answers(self.conn, self.state, NOW), [])
        self.assertEqual(self.row(decision), ("OPEN", None, None))
        invalid = self.events("decision_invalid")
        self.assertEqual(len(invalid), 1)
        self.assertIn(decision, invalid[0][0])

    def test_new_invalid_content_adds_one_more_event(self):
        decision = open_decision(self.conn, self.state, "T-001", "merge", ["a", "b"], NOW)
        self.write_answer(decision, self.answer(decision, "zzz"))
        read_answers(self.conn, self.state, NOW)
        self.write_answer(decision, self.answer(decision, "yyy"))
        read_answers(self.conn, self.state, NOW)
        self.assertEqual(len(self.events("decision_invalid")), 2)

    def test_valid_answer_is_answered_with_answered_by(self):
        decision = open_decision(self.conn, self.state, "T-001", "grant", ["grant", "deny"], NOW)
        self.write_answer(decision, self.answer(decision, "deny", by="gui"))
        self.assertEqual(
            read_answers(self.conn, self.state, NOW),
            [(decision, "T-001", "grant", "deny")],
        )
        self.assertEqual(self.row(decision), ("ANSWERED", "deny", "gui"))
        self.assertEqual(len(self.events("decision_answer")), 1)
        self.assertEqual(read_answers(self.conn, self.state, NOW), [])

    def test_past_deadline_without_answer_applies_default(self):
        decision = open_decision(self.conn, self.state, "T-001", "grant", ["grant", "deny"], NOW)
        self.assertEqual(
            read_answers(self.conn, self.state, PAST_DEADLINE),
            [(decision, "T-001", "grant", "deny")],
        )
        self.assertEqual(self.row(decision), ("ANSWERED", "deny", "default"))
        self.assertEqual(len(self.events("decision_default")), 1)

    def test_invalid_answer_past_deadline_applies_default(self):
        decision = open_decision(self.conn, self.state, "T-001", "grant", ["grant", "deny"], NOW)
        self.write_answer(decision, self.answer(decision, "zzz"))
        read_answers(self.conn, self.state, PAST_DEADLINE)
        self.assertEqual(self.row(decision), ("ANSWERED", "deny", "default"))
        self.assertEqual(len(self.events("decision_invalid")), 1)
        self.assertEqual(len(self.events("decision_default")), 1)

    def test_never_default_kind_past_deadline_stays_open(self):
        decision = open_decision(
            self.conn, self.state, "T-001", "credentials", ["allow", "deny"], NOW
        )
        self.assertEqual(read_answers(self.conn, self.state, PAST_DEADLINE), [])
        self.assertEqual(self.row(decision), ("OPEN", None, None))
        self.assertEqual(self.events("decision_default"), [])

    def test_no_temp_files_left_in_decisions(self):
        decision = open_decision(self.conn, self.state, "T-001", "pause", ["accept", "block"], NOW)
        self.write_answer(decision, self.answer(decision, "accept"))
        read_answers(self.conn, self.state, NOW)
        names = os.listdir(os.path.join(self.state, "decisions"))
        self.assertEqual(
            sorted(names),
            sorted([decision + ".json", decision + ".md", decision + ".answer.json"]),
        )


if __name__ == "__main__":
    unittest.main()

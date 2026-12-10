import json
import pathlib
import tempfile
import unittest
from unittest import mock

from devdeck_harness.decision_files import write_decision_request

REQUIRED_KEYS = [
    "schema", "id", "task", "kind", "question_vi", "context_vi", "options",
    "recommendation", "default", "deadline", "blocks", "status", "evidence",
]


def make_request(**overrides):
    req = {
        "schema": 1,
        "id": "D-20261210-001",
        "task": "T-012",
        "kind": "new_dependency",
        "question_vi": "Task T-012 cần thêm thư viện X (mới). Cho phép không?",
        "context_vi": "Ngắn gọn: vì sao, rủi ro, đã thử gì.",
        "options": [
            {"id": "allow", "label_vi": "Cho phép"},
            {"id": "deny", "label_vi": "Không, tìm cách khác"},
            {"id": "defer", "label_vi": "Để sau (BACKLOG)"},
        ],
        "recommendation": "allow",
        "default": "defer",
        "deadline": "2026-12-12T09:00:00+07:00",
        "blocks": "task",
        "status": "OPEN",
        "evidence": ["attempts/T-012/3/gates/build.log"],
    }
    req.update(overrides)
    return req


class WriteDecisionRequestTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = pathlib.Path(tmp.name)
        self.dec = self.state / "decisions"

    def names(self):
        if not self.dec.exists():
            return []
        return sorted(p.name for p in self.dec.iterdir())

    def test_writes_json_and_md_and_returns_json_path(self):
        path = write_decision_request(self.state, make_request())
        self.assertEqual(path, self.dec / "D-20261210-001.json")
        self.assertIsInstance(path, pathlib.Path)
        self.assertTrue(path.is_file())
        self.assertEqual(self.names(), ["D-20261210-001.json", "D-20261210-001.md"])

    def test_accepts_state_dir_as_str(self):
        path = write_decision_request(str(self.state), make_request())
        self.assertIsInstance(path, pathlib.Path)
        self.assertEqual(path, self.dec / "D-20261210-001.json")
        self.assertTrue(path.is_file())

    def test_json_round_trips_request(self):
        req = make_request()
        path = write_decision_request(self.state, req)
        with open(path, encoding="utf-8") as f:
            self.assertEqual(json.load(f), req)

    def test_json_keeps_non_ascii_and_uses_indent_2(self):
        path = write_decision_request(self.state, make_request())
        text = path.read_text(encoding="utf-8")
        self.assertIn("Cho phép", text)
        self.assertNotIn("\\u", text)
        self.assertIn('{\n  "schema": 1,', text)

    def test_json_keeps_null_deadline(self):
        path = write_decision_request(self.state, make_request(deadline=None))
        with open(path, encoding="utf-8") as f:
            self.assertIsNone(json.load(f)["deadline"])

    def test_md_contains_question_context_options_and_answer_file(self):
        req = make_request()
        write_decision_request(self.state, req)
        md = (self.dec / "D-20261210-001.md").read_text(encoding="utf-8")
        self.assertIn(req["question_vi"], md)
        self.assertIn(req["context_vi"], md)
        for opt in req["options"]:
            self.assertIn("- `%s`: %s" % (opt["id"], opt["label_vi"]), md)
        self.assertIn("2026-12-12T09:00:00+07:00", md)
        self.assertIn("D-20261210-001.answer.json", md)

    def test_md_states_none_when_deadline_is_none(self):
        write_decision_request(self.state, make_request(deadline=None))
        md = (self.dec / "D-20261210-001.md").read_text(encoding="utf-8")
        self.assertIn("none", md.lower())

    def test_context_may_be_empty(self):
        path = write_decision_request(self.state, make_request(context_vi=""))
        self.assertTrue(path.is_file())

    def test_rewrite_same_id_replaces_both_files(self):
        write_decision_request(self.state, make_request())
        path = write_decision_request(
            self.state, make_request(question_vi="Câu hỏi khác"))
        with open(path, encoding="utf-8") as f:
            self.assertEqual(json.load(f)["question_vi"], "Câu hỏi khác")
        md = (self.dec / "D-20261210-001.md").read_text(encoding="utf-8")
        self.assertIn("Câu hỏi khác", md)
        self.assertNotIn("Task T-012 cần thêm thư viện X", md)
        self.assertEqual(self.names(), ["D-20261210-001.json", "D-20261210-001.md"])

    def test_missing_key_raises_value_error_naming_key_and_writes_nothing(self):
        for key in REQUIRED_KEYS:
            with self.subTest(key=key):
                req = make_request()
                del req[key]
                with self.assertRaises(ValueError) as cm:
                    write_decision_request(self.state, req)
                self.assertIn(key, str(cm.exception))
                self.assertEqual(self.names(), [])
        self.assertEqual(list(self.state.iterdir()), [])

    def test_invalid_values_raise_value_error_naming_key(self):
        cases = [
            ("schema", {"schema": 2}),
            ("schema", {"schema": True}),
            ("schema", {"schema": "1"}),
            ("id", {"id": ""}),
            ("id", {"id": "../evil"}),
            ("id", {"id": "a/b"}),
            ("id", {"id": "."}),
            ("id", {"id": ".."}),
            ("task", {"task": ""}),
            ("task", {"task": None}),
            ("kind", {"kind": ""}),
            ("question_vi", {"question_vi": ""}),
            ("context_vi", {"context_vi": None}),
            ("options", {"options": []}),
            ("options", {"options": "allow"}),
            ("options", {"options": [{"id": "allow"}]}),
            ("options", {"options": [{"id": "allow", "label_vi": "x"}, "deny"]}),
            ("recommendation", {"recommendation": "maybe"}),
            ("default", {"default": "maybe"}),
            ("deadline", {"deadline": 12}),
            ("blocks", {"blocks": "all"}),
            ("status", {"status": "ANSWERED"}),
            ("evidence", {"evidence": "log.txt"}),
        ]
        for key, override in cases:
            with self.subTest(override=override):
                with self.assertRaises(ValueError) as cm:
                    write_decision_request(self.state, make_request(**override))
                self.assertIn(key, str(cm.exception))
        self.assertEqual(list(self.state.iterdir()), [])

    def test_blocks_loop_is_accepted(self):
        path = write_decision_request(self.state, make_request(blocks="loop"))
        self.assertTrue(path.is_file())

    def test_extra_keys_are_kept(self):
        path = write_decision_request(self.state, make_request(note="x"))
        with open(path, encoding="utf-8") as f:
            self.assertEqual(json.load(f)["note"], "x")

    def test_failed_write_removes_temp_file_and_propagates(self):
        with mock.patch("devdeck_harness.decision_files.os.replace",
                        side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                write_decision_request(self.state, make_request())
        self.assertEqual(self.names(), [])


if __name__ == "__main__":
    unittest.main()

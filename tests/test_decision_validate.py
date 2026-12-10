import unittest

from devdeck_harness.decision_validate import validate_answer

REQUEST = {
    "schema": 1,
    "id": "D-20261210-001",
    "task": "T-012",
    "kind": "new_dependency",
    "question_vi": "Cho phép không?",
    "context_vi": "Ngắn gọn.",
    "options": [
        {"id": "allow", "label_vi": "Cho phép"},
        {"id": "deny", "label_vi": "Không"},
        {"id": "defer", "label_vi": "Để sau"},
    ],
    "recommendation": "allow",
    "default": "defer",
    "deadline": "2026-12-12T09:00:00+07:00",
    "blocks": "task",
    "status": "OPEN",
    "evidence": [],
}


def make_answer(**overrides):
    ans = {
        "schema": 1,
        "id": "D-20261210-001",
        "choice": "allow",
        "note_vi": "",
        "by": "owner",
        "at": "2026-12-11T10:00:00+07:00",
    }
    ans.update(overrides)
    return ans


def without(d, key):
    d = dict(d)
    del d[key]
    return d


class ValidateAnswerTest(unittest.TestCase):
    def assertReason(self, answer):
        reason = validate_answer(REQUEST, answer)
        self.assertIsInstance(reason, str)
        self.assertTrue(reason)
        self.assertLessEqual(len(reason), 80)

    def test_valid_answer_returns_none(self):
        self.assertIsNone(validate_answer(REQUEST, make_answer()))

    def test_every_option_id_is_accepted(self):
        for opt in REQUEST["options"]:
            with self.subTest(choice=opt["id"]):
                self.assertIsNone(validate_answer(REQUEST, make_answer(choice=opt["id"])))

    def test_note_and_at_are_not_required(self):
        ans = without(without(make_answer(), "note_vi"), "at")
        self.assertIsNone(validate_answer(REQUEST, ans))

    def test_request_and_answer_are_not_modified(self):
        import copy
        req = copy.deepcopy(REQUEST)
        ans = make_answer()
        ans_before = copy.deepcopy(ans)
        validate_answer(req, ans)
        self.assertEqual(req, REQUEST)
        self.assertEqual(ans, ans_before)

    def test_non_dict_answer_is_invalid(self):
        for ans in [None, [], "allow", 1]:
            with self.subTest(answer=ans):
                self.assertReason(ans)

    def test_wrong_or_missing_schema_is_invalid(self):
        for ans in [make_answer(schema=2), make_answer(schema="1"),
                    make_answer(schema=True), without(make_answer(), "schema")]:
            with self.subTest(answer=ans):
                self.assertReason(ans)

    def test_id_mismatch_or_missing_is_invalid(self):
        for ans in [make_answer(id="D-20261210-002"), make_answer(id=None),
                    without(make_answer(), "id")]:
            with self.subTest(answer=ans):
                self.assertReason(ans)

    def test_choice_not_an_option_is_invalid(self):
        for choice in ["maybe", "", "ALLOW", None, ["allow"], 1]:
            with self.subTest(choice=choice):
                self.assertReason(make_answer(choice=choice))
        self.assertReason(without(make_answer(), "choice"))

    def test_by_must_be_non_empty_str(self):
        for by in ["", None, 0]:
            with self.subTest(by=by):
                self.assertReason(make_answer(by=by))
        self.assertReason(without(make_answer(), "by"))


if __name__ == "__main__":
    unittest.main()

import unittest
from datetime import datetime, timedelta, timezone

from devdeck_harness.decision_deadline import NEVER_DEFAULT, resolve_choice

DEADLINE = "2026-12-12T09:00:00+07:00"  # 2026-12-12T02:00:00Z


def make_request(**overrides):
    req = {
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
        "deadline": DEADLINE,
        "blocks": "task",
        "status": "OPEN",
        "evidence": [],
    }
    req.update(overrides)
    return req


def make_answer(**overrides):
    ans = {"schema": 1, "id": "D-20261210-001", "choice": "allow", "note_vi": "",
           "by": "owner", "at": "2026-12-11T10:00:00+07:00"}
    ans.update(overrides)
    return ans


def at(s):
    return datetime.fromisoformat(s)


BEFORE = at("2026-12-12T08:59:59+07:00")
AT_DEADLINE = at("2026-12-12T09:00:00+07:00")
AFTER = at("2026-12-13T09:00:00+07:00")


class NeverDefaultConstantTest(unittest.TestCase):
    def test_never_default_kinds(self):
        self.assertEqual(NEVER_DEFAULT, {"spending", "external_security", "credentials"})


class ResolveChoiceTest(unittest.TestCase):
    def test_valid_answer_wins_before_deadline(self):
        self.assertEqual(resolve_choice(make_request(), make_answer(choice="deny"), BEFORE), "deny")

    def test_valid_answer_wins_after_deadline(self):
        self.assertEqual(resolve_choice(make_request(), make_answer(choice="deny"), AFTER), "deny")

    def test_valid_answer_wins_for_never_default_kind(self):
        for kind in sorted(NEVER_DEFAULT):
            with self.subTest(kind=kind):
                req = make_request(kind=kind)
                self.assertEqual(resolve_choice(req, make_answer(choice="deny"), AFTER), "deny")

    def test_invalid_answer_before_deadline_is_none(self):
        req = make_request()
        for ans in [None, make_answer(choice="maybe"), make_answer(id="other"),
                    make_answer(schema=2), make_answer(by="")]:
            with self.subTest(answer=ans):
                self.assertIsNone(resolve_choice(req, ans, BEFORE))

    def test_no_answer_after_deadline_returns_default(self):
        self.assertEqual(resolve_choice(make_request(), None, AFTER), "defer")

    def test_invalid_answer_after_deadline_returns_default(self):
        req = make_request(default="allow")
        for ans in [make_answer(choice="maybe"), make_answer(id="other"), "allow"]:
            with self.subTest(answer=ans):
                self.assertEqual(resolve_choice(req, ans, AFTER), "allow")

    def test_exactly_at_deadline_counts_as_passed(self):
        self.assertEqual(resolve_choice(make_request(), None, AT_DEADLINE), "defer")

    def test_one_second_before_deadline_is_none(self):
        self.assertIsNone(resolve_choice(make_request(), None, BEFORE))

    def test_deadline_compares_instants_across_offsets(self):
        req = make_request()
        same_instant_utc = at("2026-12-12T02:00:00+00:00")
        one_second_earlier_utc = at("2026-12-12T01:59:59+00:00")
        self.assertEqual(resolve_choice(req, None, same_instant_utc), "defer")
        self.assertIsNone(resolve_choice(req, None, one_second_earlier_utc))

    def test_deadline_none_never_defaults(self):
        req = make_request(deadline=None)
        self.assertIsNone(resolve_choice(req, None, AFTER))

    def test_never_default_kinds_return_none_after_deadline(self):
        for kind in sorted(NEVER_DEFAULT):
            with self.subTest(kind=kind):
                req = make_request(kind=kind)
                self.assertIsNone(resolve_choice(req, None, AFTER))
                self.assertIsNone(resolve_choice(req, make_answer(choice="maybe"), AFTER))

    def test_other_kinds_take_default_after_deadline(self):
        for kind in ["new_dependency", "style", "spending_review"]:
            with self.subTest(kind=kind):
                req = make_request(kind=kind)
                self.assertEqual(resolve_choice(req, None, AFTER), "defer")

    def test_default_value_is_taken_from_request(self):
        req = make_request(default="deny")
        self.assertEqual(resolve_choice(req, None, AFTER), "deny")

    def test_arguments_are_not_modified(self):
        import copy
        req = make_request()
        ans = make_answer()
        req_before, ans_before = copy.deepcopy(req), copy.deepcopy(ans)
        resolve_choice(req, ans, AFTER)
        self.assertEqual(req, req_before)
        self.assertEqual(ans, ans_before)

    def test_one_day_later_still_default(self):
        self.assertEqual(resolve_choice(make_request(), None, AFTER + timedelta(days=1)), "defer")


if __name__ == "__main__":
    unittest.main()

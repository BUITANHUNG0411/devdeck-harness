import unittest

from devdeck_harness.decide import decide


def state(**overrides):
    base = {
        "gates": "PASS",
        "review_verdict": None,
        "blocking": [],
        "counted_failures": 0,
        "budget": 6,
        "granted": False,
        "repair_rounds": 0,
        "prev_blocking_counts": [],
        "prev_areas": [],
    }
    base.update(overrides)
    return base


def finding(category, area="src/a.py"):
    return {"category": category, "area": area}


ITEMS_3 = [finding("ITEM", "src/a.py"), finding("ITEM", "src/b.py"), finding("ITEM", "src/c.py")]

ROWS = [
    ("unavailable waits", state(review_verdict="UNAVAILABLE"), "WAIT"),
    (
        "unavailable not counted at full budget",
        state(gates="FAIL", review_verdict="UNAVAILABLE", counted_failures=6),
        "WAIT",
    ),
    ("gates fail retries within budget", state(gates="FAIL"), "RETRY"),
    (
        "gates fail at 5 of 6 retries",
        state(gates="FAIL", counted_failures=5),
        "RETRY",
    ),
    (
        "gates fail at 6 of 6 asks grant",
        state(gates="FAIL", counted_failures=6),
        "ASK_GRANT",
    ),
    (
        "grant extends budget by one retry",
        state(gates="FAIL", counted_failures=6, granted=True),
        "RETRY",
    ),
    (
        "gates fail after grant blocks",
        state(gates="FAIL", counted_failures=7, granted=True),
        "BLOCKED",
    ),
    ("accept clean review", state(review_verdict="ACCEPT"), "ACCEPT"),
    (
        "first repair round",
        state(review_verdict="REPAIR", blocking=[finding("ITEM")]),
        "REPAIR",
    ),
    (
        "repair even with security finding on first round",
        state(review_verdict="REPAIR", blocking=[finding("SECURITY")]),
        "REPAIR",
    ),
    ("gates pass with no review waits", state(), "WAIT"),
    ("gates fail with no review retries", state(gates="FAIL"), "RETRY"),
    (
        "r9 no drop stops with owner decision",
        state(
            review_verdict="REPAIR",
            blocking=ITEMS_3,
            repair_rounds=1,
            prev_blocking_counts=[3],
            prev_areas=[["src/a.py"], ["src/b.py"]],
        ),
        "ACCEPT_OWNER_DECISION",
    ),
    (
        "r9 no drop pauses on open security",
        state(
            review_verdict="REPAIR",
            blocking=ITEMS_3 + [finding("SECURITY", "src/d.py")],
            repair_rounds=1,
            prev_blocking_counts=[3],
            prev_areas=[["src/a.py"], ["src/b.py"]],
        ),
        "PAUSE",
    ),
    (
        "r9 repeated area stops with owner decision",
        state(
            review_verdict="REPAIR",
            blocking=[finding("ITEM", "src/a.py")],
            repair_rounds=1,
            prev_blocking_counts=[2],
            prev_areas=[["src/a.py"], ["src/a.py"]],
        ),
        "ACCEPT_OWNER_DECISION",
    ),
    (
        "r9 repeated area pauses on open regression",
        state(
            review_verdict="REPAIR",
            blocking=[finding("REGRESSION", "src/a.py")],
            repair_rounds=1,
            prev_blocking_counts=[2],
            prev_areas=[["src/a.py"], ["src/a.py"]],
        ),
        "PAUSE",
    ),
    (
        "r8 still repair after one round accepts by owner decision",
        state(
            review_verdict="REPAIR",
            blocking=[finding("ITEM", "src/c.py")],
            repair_rounds=1,
            prev_blocking_counts=[2],
            prev_areas=[["src/a.py"], ["src/b.py"]],
        ),
        "ACCEPT_OWNER_DECISION",
    ),
    (
        "r8 still repair pauses on open security",
        state(
            review_verdict="REPAIR",
            blocking=[finding("SECURITY", "src/c.py")],
            repair_rounds=1,
            prev_blocking_counts=[2],
            prev_areas=[["src/a.py"], ["src/b.py"]],
        ),
        "PAUSE",
    ),
    (
        "never accept with failing gates",
        state(gates="FAIL", review_verdict="ACCEPT"),
        "RETRY",
    ),
    (
        "never accept with blocked gates",
        state(gates="BLOCKED", review_verdict="ACCEPT"),
        "RETRY",
    ),
    (
        "never accept with not-run gates",
        state(gates="NOT_RUN", review_verdict="ACCEPT"),
        "RETRY",
    ),
    (
        "blocked gates at budget ask grant",
        state(gates="BLOCKED", review_verdict="ACCEPT", counted_failures=6),
        "ASK_GRANT",
    ),
    (
        "never accept with failing gates and security open",
        state(gates="FAIL", review_verdict="ACCEPT", blocking=[finding("SECURITY")]),
        "RETRY",
    ),
    (
        "never accept with failing gates at budget",
        state(gates="FAIL", review_verdict="ACCEPT", counted_failures=6),
        "ASK_GRANT",
    ),
    (
        "never accept with open security finding",
        state(
            review_verdict="ACCEPT",
            blocking=[finding("SECURITY")],
            repair_rounds=1,
            prev_blocking_counts=[1],
            prev_areas=[["src/a.py"], ["src/b.py"]],
        ),
        "PAUSE",
    ),
    (
        "never accept with unfixed regression",
        state(
            review_verdict="ACCEPT",
            blocking=[finding("REGRESSION")],
            repair_rounds=1,
            prev_blocking_counts=[1],
            prev_areas=[["src/a.py"], ["src/b.py"]],
        ),
        "PAUSE",
    ),
    (
        "accept verdict with blocking goes to repair",
        state(review_verdict="ACCEPT", blocking=[finding("ITEM")]),
        "REPAIR",
    ),
]


class DecideTests(unittest.TestCase):
    def test_decision_table(self):
        for name, st, expected in ROWS:
            with self.subTest(name):
                result = decide(st)
                self.assertEqual(result["action"], expected)
                self.assertIsInstance(result["reason"], str)
                self.assertTrue(result["reason"])


if __name__ == "__main__":
    unittest.main()

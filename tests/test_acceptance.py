import hashlib
import tempfile
import unittest
from pathlib import Path

from devdeck_harness.journal import connect
from devdeck_harness.review import apply_acceptance, follow_ups_to_backlog

ITEMS = ["AC-1 gates pass with exit 0"]


def expected_id(task, finding_id, file, text):
    digest = hashlib.sha256((str(file) + "\n" + text).encode()).hexdigest()[:12]
    return f"{task}-{finding_id}-{digest}"


def finding(**overrides):
    base = {
        "id": "f1",
        "severity": "BLOCKING",
        "category": "ITEM",
        "acceptance_item": None,
        "file": None,
        "text": "finding text",
    }
    base.update(overrides)
    return base


def review_with(*findings, verdict="REPAIR"):
    return {"verdict": verdict, "findings": list(findings), "summary": "s"}


class ApplyAcceptanceTests(unittest.TestCase):
    def test_item_citing_listed_item_stays_blocking(self):
        result = apply_acceptance(
            review_with(finding(acceptance_item="AC-1 gates pass with exit 0")),
            ITEMS,
        )
        self.assertEqual([f["id"] for f in result["blocking"]], ["f1"])
        self.assertEqual(result["follow_up"], [])
        self.assertEqual(result["verdict"], "REPAIR")

    def test_item_id_appearing_in_item_text_stays_blocking(self):
        result = apply_acceptance(
            review_with(finding(acceptance_item="AC-1")), ITEMS
        )
        self.assertEqual([f["id"] for f in result["blocking"]], ["f1"])
        self.assertEqual(result["follow_up"], [])

    def test_item_citing_unknown_item_is_follow_up(self):
        result = apply_acceptance(
            review_with(finding(acceptance_item="AC-99")), ITEMS
        )
        self.assertEqual(result["blocking"], [])
        self.assertEqual([f["id"] for f in result["follow_up"]], ["f1"])
        self.assertEqual(result["verdict"], "ACCEPT")

    def test_blocking_other_is_follow_up(self):
        result = apply_acceptance(
            review_with(finding(category="OTHER", acceptance_item=None)), ITEMS
        )
        self.assertEqual(result["blocking"], [])
        self.assertEqual([f["id"] for f in result["follow_up"]], ["f1"])
        self.assertEqual(result["verdict"], "ACCEPT")

    def test_security_without_item_stays_blocking(self):
        result = apply_acceptance(
            review_with(finding(category="SECURITY", acceptance_item=None)), []
        )
        self.assertEqual([f["id"] for f in result["blocking"]], ["f1"])
        self.assertEqual(result["follow_up"], [])

    def test_regression_stays_blocking(self):
        result = apply_acceptance(
            review_with(finding(category="REGRESSION", acceptance_item=None)), []
        )
        self.assertEqual([f["id"] for f in result["blocking"]], ["f1"])
        self.assertEqual(result["follow_up"], [])

    def test_non_blocking_finding_is_follow_up(self):
        result = apply_acceptance(
            review_with(
                finding(severity="NON_BLOCKING", category="SECURITY"),
                verdict="ACCEPT",
            ),
            ITEMS,
        )
        self.assertEqual(result["blocking"], [])
        self.assertEqual([f["id"] for f in result["follow_up"]], ["f1"])

    def test_reviewer_repair_verdict_recomputed_to_accept(self):
        result = apply_acceptance(
            review_with(finding(category="OTHER"), verdict="REPAIR"), ITEMS
        )
        self.assertEqual(result["verdict"], "ACCEPT")
        self.assertEqual(result["blocking"], [])


class FollowUpsToBacklogTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.conn = connect(Path(self._tmp.name) / "journal.db")
        self.addCleanup(self.conn.close)

    def test_follow_ups_written_to_backlog_once(self):
        follow_up = [
            finding(id="f1", file="devdeck_harness/cli.py"),
            finding(id="f2", severity="NON_BLOCKING"),
        ]
        follow_ups_to_backlog(self.conn, "T6", follow_up)
        follow_ups_to_backlog(self.conn, "T6", follow_up)
        rows = self.conn.execute(
            "SELECT id, task, area, severity, text FROM backlog ORDER BY id"
        ).fetchall()
        self.assertEqual(
            rows,
            [
                (
                    expected_id("T6", "f1", "devdeck_harness/cli.py", "finding text"),
                    "T6",
                    "devdeck_harness/cli.py",
                    "BLOCKING",
                    "finding text",
                ),
                (
                    expected_id("T6", "f2", None, "finding text"),
                    "T6",
                    None,
                    "NON_BLOCKING",
                    "finding text",
                ),
            ],
        )

    def test_reused_id_with_different_text_is_kept(self):
        first = finding(id="F1", text="first finding")
        second = finding(id="F1", text="second finding")
        follow_ups_to_backlog(self.conn, "T6", [first])
        follow_ups_to_backlog(self.conn, "T6", [second])
        follow_ups_to_backlog(self.conn, "T6", [second])
        rows = self.conn.execute(
            "SELECT task, text FROM backlog WHERE task = ? ORDER BY text",
            ("T6",),
        ).fetchall()
        self.assertEqual(rows, [("T6", "first finding"), ("T6", "second finding")])


if __name__ == "__main__":
    unittest.main()

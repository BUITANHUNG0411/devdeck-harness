import contextlib
import io
import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from devdeck_harness import secretscan  # noqa: E402

# Fake tokens are built at runtime so this file holds no token-like literal.
FAKE = {
    "anthropic": "sk-" + "ant-" + "a" * 40,
    "github": "gh" + "p_" + "A" * 36,
    "aws": "AK" + "IA" + "ABCDEFGHIJKLMNOP",
    "private_key": "-----BEGIN " + "RSA PRIVATE KEY-----",
    "slack": "xox" + "b-" + "1234567890-abcdefghij",
    "google": "AI" + "za" + "B" * 35,
    "jwt": "ey" + "J" + "a" * 12 + "." + "ey" + "J" + "b" * 12 + "." + "c" * 12,
    "oauth_json": '"access_token": "' + "x" * 20 + '"',
}


def added(line):
    return "+++ b/f.txt\n+" + line + "\n"


class FindTokenLikeTest(unittest.TestCase):
    def test_each_pattern_found_on_added_line(self):
        for name, token in FAKE.items():
            with self.subTest(pattern=name):
                self.assertIn(name, secretscan.find_token_like(added(token)))

    def test_token_on_removed_or_context_line_not_found(self):
        for name, token in FAKE.items():
            with self.subTest(pattern=name):
                removed = "--- a/f.txt\n+++ b/f.txt\n-" + token + "\n"
                context = "--- a/f.txt\n+++ b/f.txt\n " + token + "\n"
                self.assertEqual(secretscan.find_token_like(removed), [])
                self.assertEqual(secretscan.find_token_like(context), [])

    def test_ordinary_code_is_clean(self):
        for line in [
            "token = get_token()",
            "password_field = 1",
            "-----BEGIN PUBLIC KEY-----",
            "api_key = os.environ['X']",
        ]:
            with self.subTest(line=line):
                self.assertEqual(secretscan.find_token_like(added(line)), [])

    def test_returns_sorted_unique_names(self):
        diff = added(FAKE["slack"]) + added(FAKE["anthropic"]) + added(FAKE["anthropic"])
        self.assertEqual(secretscan.find_token_like(diff), ["anthropic", "slack"])


class LineSplitTest(unittest.TestCase):
    def test_splitlines_only_separators_do_not_hide_added_token(self):
        token = FAKE["anthropic"]
        for sep in ["\f", "\v", "\r", "\x1c", "\x1d", "\x1e", "\x85", " "]:
            with self.subTest(sep=repr(sep)):
                diff_dash = "+++ b/f.txt\n+x" + sep + "-" + token + "\n"
                diff_space = "+++ b/f.txt\n+x" + sep + " " + token + "\n"
                self.assertIn("anthropic", secretscan.find_token_like(diff_dash))
                self.assertIn("anthropic", secretscan.find_token_like(diff_space))

    def test_crlf_added_line_is_found(self):
        diff = "+++ b/f.txt\n+" + FAKE["anthropic"] + "\r\n"
        self.assertIn("anthropic", secretscan.find_token_like(diff))

    def test_crlf_removed_line_not_found(self):
        diff = "--- a/f.txt\n+++ b/f.txt\n-" + FAKE["anthropic"] + "\r\n"
        self.assertEqual(secretscan.find_token_like(diff), [])


class ReviewFindingsTest(unittest.TestCase):
    def test_token_after_double_plus_is_found(self):
        diff = "+++" + FAKE["anthropic"] + "\n"
        self.assertIn("anthropic", secretscan.find_token_like(diff))

    def test_token_in_file_name_headers_is_found(self):
        token = FAKE["github"]
        diff = (
            "diff --git a/x b/" + token + ".txt\n"
            "--- a/x\n"
            "+++ b/" + token + ".txt\n"
        )
        self.assertIn("github", secretscan.find_token_like(diff))

    def test_git_binary_patch_reports_binary_patch(self):
        diff = (
            "diff --git a/img.bin b/img.bin\n"
            "GIT binary patch\n"
            "literal 4\n"
            "zcmV\n"
        )
        self.assertEqual(secretscan.find_token_like(diff), ["binary_patch"])

    def test_binary_files_line_reports_binary_patch(self):
        diff = "Binary files a/x and b/x differ\n"
        self.assertIn("binary_patch", secretscan.find_token_like(diff))

    def test_removed_and_context_lines_still_not_found(self):
        token = FAKE["slack"]
        diff = "--- a/f.txt\n+++ b/f.txt\n-" + token + "\n " + token + "\n"
        self.assertEqual(secretscan.find_token_like(diff), [])

    def test_clean_diff_with_headers_is_clean(self):
        diff = (
            "diff --git a/src/x.py b/src/x.py\n"
            "index 1234567..89abcde 100644\n"
            "--- a/src/x.py\n"
            "+++ b/src/x.py\n"
            "@@ -1 +1 @@\n"
            "+x = 1\n"
        )
        self.assertEqual(secretscan.find_token_like(diff), [])


class MainTest(unittest.TestCase):
    def _run(self, text):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "cand.patch")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(text)
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                code = secretscan.main(["secretscan.py", path])
        return code, err.getvalue()

    def test_token_returns_3_and_does_not_leak_text(self):
        token = FAKE["anthropic"]
        code, err = self._run(added("key = '" + token + "'"))
        self.assertEqual(code, 3)
        self.assertIn("anthropic", err)
        self.assertNotIn(token, err)
        self.assertNotIn("a" * 40, err)

    def test_clean_returns_0(self):
        code, err = self._run(added("token = get_token()"))
        self.assertEqual(code, 0)
        self.assertEqual(err, "")

    def _run_binary(self, data):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "cand.patch")
            with open(path, "wb") as fh:
                fh.write(data)
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                code = secretscan.main(["secretscan.py", path])
        return code, err.getvalue()

    def test_lone_cr_before_dash_token_returns_3(self):
        token = FAKE["anthropic"]
        code, _ = self._run_binary(b"+++ b/f.txt\n+x\r-" + token.encode() + b"\n")
        self.assertEqual(code, 3)

    def test_lone_cr_before_space_token_returns_3(self):
        token = FAKE["anthropic"]
        code, _ = self._run_binary(b"+++ b/f.txt\n+x\r " + token.encode() + b"\n")
        self.assertEqual(code, 3)


class IntegrateScriptTest(unittest.TestCase):
    def test_secretscan_runs_before_git_apply(self):
        with open(os.path.join(ROOT, "scripts", "integrate.sh"), encoding="utf-8") as fh:
            text = fh.read()
        self.assertIn("devdeck_harness/secretscan.py", text)
        scan_pos = text.index("secretscan.py")
        apply_pos = text.index("apply --index")
        self.assertLess(scan_pos, apply_pos)


if __name__ == "__main__":
    unittest.main()

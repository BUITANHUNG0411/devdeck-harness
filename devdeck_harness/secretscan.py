#!/usr/bin/env python3
"""Refuse a unified diff that adds token-like strings. Stdlib only.

Usage: python3 secretscan.py <patch-file>
Exit 0 when clean, 3 when token-like content is added. Only the names of the
matching patterns are reported, never the matched text.
"""
import re
import sys

PATTERNS = {
    "anthropic": re.compile(r"sk-ant-[A-Za-z0-9_\-]{20,}"),
    "github": re.compile(r"\b(gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,})"),
    "aws": re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    "private_key": re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    "slack": re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}"),
    "google": re.compile(r"\bAIza[0-9A-Za-z_\-]{35}"),
    "jwt": re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"),
    "oauth_json": re.compile(r'"(accessToken|refreshToken|access_token|refresh_token)"\s*:\s*"[^"]{16,}"'),
}


def find_token_like(diff_text):
    """Return sorted unique pattern names found in a diff.

    Every line is scanned except removed ("-") and context (" ") lines, so added
    lines, file-name headers and other headers are all covered. Binary diffs
    (which could hide content from the scan) are reported as "binary_patch".
    """
    found = set()
    # Split on "\n" only, like git: str.splitlines() also breaks on \f, \v, \r,
    # \x1c-\x1e, \x85 and U+2028/U+2029, which would hide "+" lines from the scan.
    for line in diff_text.split("\n"):
        if line.endswith("\r"):
            line = line[:-1]
        if line.startswith("GIT binary patch") or (
            line.startswith("Binary files ") and line.endswith(" differ")
        ):
            found.add("binary_patch")
        if line.startswith("-") or line.startswith(" "):
            continue
        for name, pattern in PATTERNS.items():
            if pattern.search(line):
                found.add(name)
    return sorted(found)


def main(argv):
    # newline="" keeps a lone "\r" as-is; universal newlines would turn it into "\n"
    # and hide an added "+x\r-<token>" line from the scan.
    with open(argv[1], encoding="utf-8", errors="replace", newline="") as fh:
        text = fh.read()
    names = find_token_like(text)
    if names:
        print("secretscan: token-like content in diff: " + ", ".join(names), file=sys.stderr)
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))

"""Lightweight terminal presentation layer (T11 finalization).

Standard library only, no TUI, no animations. The layer is deliberately
dumb: it sanitizes untrusted text, aligns compact tables, renders
numbered menus and applies *restrained* semantic ANSI color only when
the output stream is a TTY and NO_COLOR is unset. Colors are never the
sole carrier of meaning (every colored state also has a word label).

Nothing here ever writes to a file or spawns a process. All functions
return strings (or print to the given stream), so callers keep control
of interactive vs non-interactive behavior and machine-readable output
(`dh status --json`) never passes through here.
"""

import os
import re
import sys
import unicodedata

_RESET = "\x1b[0m"
_GREEN = "\x1b[32m"
_YELLOW = "\x1b[33m"
_RED = "\x1b[31m"
_BOLD = "\x1b[1m"
_DIM = "\x1b[2m"

# C0/C1 control characters except tab and newline (kept safe below).
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]")


def use_color(stream=None, env=None):
    """True when ANSI color is appropriate for *stream*.

    Respects NO_COLOR (any value, per no-color.org) and requires a TTY.
    An explicitly forced ``DH_TERM_COLOR=1`` still loses to NO_COLOR.
    """
    env = os.environ if env is None else env
    if "NO_COLOR" in env:
        return False
    if env.get("DH_TERM_COLOR") == "0":
        return False
    if env.get("DH_TERM_COLOR") == "1":
        # Explicit force, still loses to NO_COLOR above.
        stream = sys.stdout if stream is None else stream
        isatty = getattr(stream, "isatty", None)
        try:
            return bool(isatty()) if callable(isatty) else True
        except Exception:
            return True
    stream = sys.stdout if stream is None else stream
    isatty = getattr(stream, "isatty", None)
    try:
        return bool(isatty()) if callable(isatty) else False
    except Exception:
        return False


def sanitize(text, width=None):
    """Make untrusted text safe to print in a terminal.

    Strips ANSI/control sequences, collapses newlines/tabs to spaces,
    and truncates to *width* visible characters (with an ellipsis)
    when given. Non-string input becomes its repr-free text form.
    """
    if text is None:
        return ""
    if not isinstance(text, str):
        text = str(text)
    # Drop any embedded escape sequences entirely (do not just strip ESC:
    # a CSI payload could still carry printable junk).
    text = re.sub(r"\x1b\[[0-9;?]*[ -/]*[@-~]", "", text)
    text = re.sub(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)", "", text)
    text = _CONTROL_RE.sub("", text)
    text = text.replace("\r", " ").replace("\n", " ").replace("\t", " ")
    text = " ".join(text.split())
    if width is not None and width >= 4 and visible_len(text) > width:
        text = _truncate(text, width)
    return text


_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")


def visible_len(text):
    """Length in terminal cells, counting ANSI escapes as zero width."""
    total = 0
    for ch in _ANSI_RE.sub("", text or ""):
        if unicodedata.combining(ch):
            continue
        total += 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1
    return total


def _truncate(text, width):
    out, used = [], 0
    for ch in text:
        w = 0 if unicodedata.combining(ch) else (
            2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1)
        if used + w > width - 1:
            break
        out.append(ch)
        used += w
    cut = "".join(out).rstrip()
    return cut + "…" if visible_len(cut) + 1 <= width else cut[: max(0, width - 1)] + "…"


def pad(text, width):
    """Left-pad *text* to *width* visible cells (no truncation)."""
    text = sanitize(text)
    gap = width - visible_len(text)
    return text + " " * gap if gap > 0 else text


def term_width(stream=None, env=None, default=80):
    """Terminal width in columns; falls back to COLUMNS then *default*."""
    env = os.environ if env is None else env
    stream = sys.stdout if stream is None else stream
    getsize = getattr(stream, "get_terminal_size", None)
    if callable(getsize):
        try:
            cols = getsize().columns
            if cols and cols > 0:
                return int(cols)
        except Exception:
            pass
    try:
        cols = int(env.get("COLUMNS") or "")
        if cols > 0:
            return cols
    except (TypeError, ValueError):
        pass
    try:
        import shutil

        cols = shutil.get_terminal_size((default, 24)).columns
        if cols and cols > 0:
            return int(cols)
    except Exception:
        pass
    return default


def colorize(text, kind, enabled=True):
    """Wrap *text* in a semantic color when *enabled*.

    *kind* is one of ``ok`` (green), ``warn`` (yellow), ``error`` (red),
    ``head`` (bold) or ``dim``. Unknown kinds pass through unchanged.
    """
    if not enabled or not text:
        return text
    code = {"ok": _GREEN, "warn": _YELLOW, "error": _RED,
            "head": _BOLD, "dim": _DIM}.get(kind)
    if code is None:
        return text
    return f"{code}{text}{_RESET}"


def heading(text, color=None):
    color = use_color() if color is None else color
    label = sanitize(text).upper()
    return colorize(label, "head", color)


def section(title, color=None):
    """A numbered-section style heading line."""
    return heading(title, color)


def table(headers, rows, widths=None, color=None, aligns=None):
    """Compact aligned table; never wider than the terminal when possible.

    ``headers``/``rows`` are sequences of cell strings. Column widths
    shrink (long cells truncate with an ellipsis) to fit the terminal;
    callers that need exact IDs keep them in full elsewhere. Pure and
    deterministic: same input -> same output.
    """
    headers = [sanitize(h) for h in headers]
    rows = [[sanitize(c) for c in r] for r in rows]
    ncols = max([len(headers)] + [len(r) for r in rows]) if (headers or rows) else 0
    if ncols == 0:
        return ""
    headers += [""] * (ncols - len(headers))
    rows = [r + [""] * (ncols - len(r)) for r in rows]
    aligns = [a if a in ("l", "r") else "l" for a in (aligns or [])] + ["l"] * ncols
    if widths is not None:
        widths = [int(w) for w in widths] + [8] * ncols
    limit = term_width()
    if widths is None:
        widths = []
        for i in range(ncols):
            widths.append(max([visible_len(headers[i])] +
                              [visible_len(r[i]) for r in rows]))
    widths = list(widths)
    # Shrink the widest columns until the line fits (min 8 per column).
    sep = "  "
    while sum(widths) + len(sep) * (ncols - 1) > max(limit, 40) and ncols:
        i = max(range(ncols), key=lambda j: widths[j])
        if widths[i] <= 8:
            break
        widths[i] -= 1

    def fmt(cells):
        parts = []
        for i, cell in enumerate(cells):
            cell = _truncate(cell, widths[i]) if visible_len(cell) > widths[i] else cell
            parts.append(pad(cell, widths[i]) if aligns[i] != "r" else cell.rjust(widths[i]))
        return sep.join(parts).rstrip()

    lines = [fmt(headers), sep.join("-" * w for w in widths).rstrip()]
    lines.extend(fmt(r) for r in rows)
    if color is None:
        color = use_color()
    if color and lines:
        lines[0] = colorize(lines[0], "head", True)
    return "\n".join(lines)


def numbered_menu(title, items, indent="  ", color=None):
    """Numbered selection list. *items* are pre-formatted strings."""
    lines = []
    if title:
        lines.append(indent + sanitize(title))
    for i, item in enumerate(items, 1):
        lines.append(f"{indent}{i}. {sanitize(item)}")
    return "\n".join(lines)


def kv_table(pairs, key_width=None, color=None):
    """Two-column ``key : value`` block with aligned keys."""
    pairs = [(sanitize(k), sanitize(v)) for k, v in pairs if v is not None and str(v) != ""]
    if not pairs:
        return ""
    width = key_width or max(visible_len(k) for k, _ in pairs)
    return "\n".join(f"  {pad(k, width)} : {v}" for k, v in pairs)


def status_word(kind, label=None):
    """``[ok]``/``[warn]``/``[error]`` word plus optional label text."""
    words = {"ok": "[ok]", "warn": "[warn]", "error": "[error]", "info": "[info]"}
    word = words.get(kind, "[info]")
    return f"{word} {sanitize(label)}".rstrip() if label else word


def ok(text, color=None):
    color = use_color() if color is None else color
    return colorize(text, "ok", color)


def warn(text, color=None):
    color = use_color() if color is None else color
    return colorize(text, "warn", color)


def error(text, color=None):
    color = use_color() if color is None else color
    return colorize(text, "error", color)


def ask(prompt, stream_in=None, stream_out=None):
    """Read one interactive line; raise EOFError/KeyboardInterrupt as-is.

    Kept here so every interactive prompt shares one path. The caller
    decides what cancellation means (never writes on cancel).
    """
    infile = sys.stdin if stream_in is None else stream_in
    text = sanitize(prompt)
    try:
        answer = infile.readline() if hasattr(infile, "readline") else None
    except KeyboardInterrupt:
        raise
    if answer is None or answer == "":
        # StringIO-style EOF.
        if hasattr(infile, "readline"):
            raise EOFError
        raise EOFError
    return answer.rstrip("\n")

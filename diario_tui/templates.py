"""Plain-text templates edited in vim, and their parsers.

Every template follows the same rules:
  * lines starting with '#' are comments and are ignored;
  * save and quit (:wq) to apply, quit with an error (:cq) to cancel;
  * a buffer with no content lines also cancels.

Parsers raise ParseError(line, message); `line` is 1-based in the text
that was given to the parser.
"""

from __future__ import annotations

import re
import sqlite3
from datetime import date

from .db import CLASS_FIELDS

WEEKDAYS = ["seg", "ter", "qua", "qui", "sex", "sáb", "dom"]
COMMON_HELP = "# Lines starting with '#' are ignored.  :wq applies, :cq cancels."


class ParseError(ValueError):
    def __init__(self, line: int, message: str):
        super().__init__(f"line {line}: {message}")
        self.line = line
        self.message = message


def iso_to_br(iso: str) -> str:
    y, m, d = iso.split("-")
    return f"{d}/{m}/{y}"


def br_to_iso(text: str, line: int) -> str:
    try:
        d, m, y = (int(x) for x in text.split("/"))
        return date(y, m, d).isoformat()
    except ValueError:
        raise ParseError(line, f"invalid date {text!r} (use DD/MM/YYYY)") from None


def weekday(iso: str) -> str:
    return WEEKDAYS[date.fromisoformat(iso).weekday()]


def content_lines(text: str):
    """Yield (line_number, stripped_line) for non-comment, non-blank lines."""
    for n, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if line and not line.startswith("#"):
            yield n, line


def is_empty(text: str) -> bool:
    return next(content_lines(text), None) is None


def class_label(c: sqlite3.Row | dict) -> str:
    return f"{c['code']} {c['semester']} {c['section']}"


# -- class ---------------------------------------------------------------

CLASS_RE = {
    "code": re.compile(r"^[A-Z]+\d+$"),
    "semester": re.compile(r"^\d{4}\.\d$"),
}


def render_class(c: sqlite3.Row | dict | None = None) -> str:
    c = dict(c) if c else {"code": "", "name": "", "semester": "",
                           "section": "A", "schedule": "", "workload": 64,
                           "hours_per_lesson": 2}
    lines = ["# Class.  code: e.g. IME0414   semester: e.g. 2026.2",
             COMMON_HELP, ""]
    width = max(map(len, CLASS_FIELDS)) + 2
    for key in CLASS_FIELDS:
        value = "" if c.get(key) is None else c[key]
        lines.append(f"{key + ':':<{width}}{value}")
    return "\n".join(lines) + "\n"


def parse_class(text: str) -> dict:
    out: dict = {}
    for n, line in content_lines(text):
        key, sep, value = line.partition(":")
        key, value = key.strip(), value.strip()
        if not sep or key not in CLASS_FIELDS:
            raise ParseError(n, f"expected 'field: value' with field in {', '.join(CLASS_FIELDS)}")
        if key in ("workload", "hours_per_lesson"):
            if value and not value.isdigit():
                raise ParseError(n, f"{key} must be a whole number")
            out[key] = int(value) if value else None
        else:
            if key == "code":
                value = value.upper()
            if key in CLASS_RE and not CLASS_RE[key].match(value):
                raise ParseError(n, f"invalid {key} {value!r}")
            out[key] = value
    for key in ("code", "semester"):
        if not out.get(key):
            raise ParseError(1, f"'{key}' is required")
    out.setdefault("section", "A")
    out["section"] = out["section"] or "A"
    if not out.get("hours_per_lesson"):
        out["hours_per_lesson"] = 2
    return out


# -- topics (lessons) ----------------------------------------------------

TOPIC_RE = re.compile(r"^(\d{1,2}/\d{1,2}/\d{4})(?:\s+(.*))?$")


def render_topics(c: sqlite3.Row, topics: list[sqlite3.Row]) -> str:
    lines = [f"# Lessons of {class_label(c)} — {c['name']}",
             "# One lesson per line:  DD/MM/YYYY  description",
             "# Add a line to add a lesson; delete a line to delete it (and its attendance).",
             COMMON_HELP, ""]
    for t in topics:
        lines.append(f"{iso_to_br(t['date'])}  {t['description']}".rstrip())
    return "\n".join(lines) + "\n"


def parse_topics(text: str) -> list[tuple[str, str]]:
    seen: dict[str, int] = {}
    out = []
    for n, line in content_lines(text):
        m = TOPIC_RE.match(line)
        if not m:
            raise ParseError(n, "expected 'DD/MM/YYYY  description'")
        iso = br_to_iso(m.group(1), n)
        if iso in seen:
            raise ParseError(n, f"date {m.group(1)} already used on line {seen[iso]}")
        seen[iso] = n
        out.append((iso, (m.group(2) or "").strip()))
    return sorted(out)


# -- students ------------------------------------------------------------

STUDENT_RE = re.compile(r"^(\S+)\s+(.+)$")


def render_students(c: sqlite3.Row, students: list[sqlite3.Row]) -> str:
    lines = [f"# Students of {class_label(c)} — {c['name']}",
             "# One student per line:  MATRÍCULA (9 digits)  NAME",
             "# Delete a line to remove the student from this class (and their attendance).",
             COMMON_HELP, ""]
    for s in students:
        lines.append(f"{s['id']}  {s['name']}")
    return "\n".join(lines) + "\n"


def parse_students(text: str) -> list[tuple[str, str]]:
    seen: dict[str, int] = {}
    out = []
    for n, line in content_lines(text):
        m = STUDENT_RE.match(line)
        if not m:
            raise ParseError(n, "expected 'MATRÍCULA  NAME'")
        sid, name = m.group(1), " ".join(m.group(2).split())
        if not re.fullmatch(r"\d{9}", sid):
            raise ParseError(n, f"matrícula {sid!r} must have exactly 9 digits")
        if sid in seen:
            raise ParseError(n, f"matrícula {sid} already on line {seen[sid]}")
        seen[sid] = n
        out.append((sid, name))
    return out


# -- attendance for one lesson -------------------------------------------

ATTENDANCE_RE = re.compile(r"^(\S+)\s+(\d{9})\b")


def mark_text(absences: int | None) -> str:
    if absences is None:
        return "-"
    return "*" if absences == 0 else str(absences)


def render_attendance(c: sqlite3.Row, iso: str, description: str,
                      students: list[sqlite3.Row], marks: dict[str, int]) -> str:
    """When nothing is recorded yet, everybody starts as present."""
    h = c["hours_per_lesson"]
    fresh = not marks
    lines = [f"# Attendance — {class_label(c)} — {iso_to_br(iso)} ({weekday(iso)})",
             f"# Lesson: {description or '(no description)'}",
             f"# Mark (first column):  *  present    f  absent ({h} h)",
             "#                       N  N hours absent    -  not recorded",
             "# Keep the matrícula; the name is only for reference.",
             COMMON_HELP, ""]
    for s in students:
        mark = "*" if fresh else mark_text(marks.get(s["id"]))
        lines.append(f"{mark:<3} {s['id']}  {s['name']}")
    return "\n".join(lines) + "\n"


def parse_attendance(text: str, hours_per_lesson: int,
                     enrolled: set[str]) -> dict[str, int | None]:
    out: dict[str, int | None] = {}
    for n, line in content_lines(text):
        m = ATTENDANCE_RE.match(line)
        if not m:
            raise ParseError(n, "expected 'MARK  MATRÍCULA  name'")
        mark, sid = m.groups()
        if sid not in enrolled:
            raise ParseError(n, f"{sid} is not enrolled in this class (edit students first)")
        if sid in out:
            raise ParseError(n, f"{sid} appears twice")
        out[sid] = mark_value(mark, hours_per_lesson, n)
    return out


MARK_RE = re.compile(r"^(\*|-|[fF]|\d+)$")


def mark_value(mark: str, hours_per_lesson: int, line: int) -> int | None:
    if mark == "*":
        return 0
    if mark in ("f", "F"):
        return hours_per_lesson
    if mark == "-":
        return None
    if mark.isdigit():
        return int(mark)
    raise ParseError(line, f"unknown mark {mark!r} (use *, f, a number or -)")


# -- attendance for the whole semester -----------------------------------

MONTH_ABBR = ["jan", "fev", "mar", "abr", "mai", "jun",
              "jul", "ago", "set", "out", "nov", "dez"]
GRID_INDENT = 12          # 9-digit matrícula + 3 spaces; every lesson column is 2 wide
GRID_HEADER_LINES = 9     # lines before the first student row (see render_grid)


def grid_column(index: int) -> int:
    """1-based text column of the mark for lesson `index` (0-based)."""
    return GRID_INDENT + 2 * index + 1


def render_grid(c: sqlite3.Row, dates: list[str], students: list[sqlite3.Row],
                marks: dict[tuple[str, str], int]) -> str:
    """One row per student, one 2-character column per lesson.

    The date header is written vertically (month, tens, units) so columns
    stay narrow and line up for Ctrl-V block edits.
    """
    width = 2 * len(dates)
    month, tens, units = [" "] * width, [" "] * width, [" "] * width
    starts = [i for i, d in enumerate(dates) if i == 0 or d[:7] != dates[i - 1][:7]]
    for k, i in enumerate(starts):
        end = starts[k + 1] if k + 1 < len(starts) else len(dates)
        room = 2 * (end - i) - 1
        label = MONTH_ABBR[int(dates[i][5:7]) - 1][:max(room, 1)]
        month[2 * i:2 * i + len(label)] = label
    for i, d in enumerate(dates):
        day = int(d[8:])
        tens[2 * i] = str(day // 10) if day >= 10 else " "
        units[2 * i] = str(day % 10)

    pad = "#" + " " * (GRID_INDENT - 1)
    h = c["hours_per_lesson"]
    lines = [f"# Attendance grid — {class_label(c)} — {c['name']}",
             f"# Marks:  *  present   f  absent ({h} h)   N  N hours absent   -  not recorded",
             "# One column per lesson; the marks are read left to right, so keep one per lesson.",
             "# Ctrl-V selects a column (e.g. Ctrl-V, select, r* marks a whole lesson present).",
             "# Rows you delete are left unchanged.  The names are only for reference.",
             COMMON_HELP,
             pad + "".join(month).rstrip(),
             pad + "".join(tens).rstrip(),
             pad + "".join(units).rstrip()]
    assert len(lines) == GRID_HEADER_LINES
    for s in students:
        cells = " ".join(mark_text(marks.get((s["id"], d))) for d in dates)
        lines.append(f"{s['id']}   {cells}   {s['name']}".rstrip())
    return "\n".join(lines) + "\n"


def parse_grid(text: str, dates: list[str], hours_per_lesson: int,
               enrolled: set[str]) -> dict[tuple[str, str], int | None]:
    out: dict[tuple[str, str], int | None] = {}
    seen: dict[str, int] = {}
    for n, line in content_lines(text):
        sid, *tokens = line.split()
        if not re.fullmatch(r"\d{9}", sid):
            raise ParseError(n, f"row must start with a 9-digit matrícula, not {sid!r}")
        if sid not in enrolled:
            raise ParseError(n, f"{sid} is not enrolled in this class (edit students first)")
        if sid in seen:
            raise ParseError(n, f"{sid} already on line {seen[sid]}")
        seen[sid] = n
        count = 0
        while count < len(tokens) and MARK_RE.match(tokens[count]):
            count += 1
        if count != len(dates):
            raise ParseError(n, f"expected {len(dates)} marks (one per lesson), found {count}")
        for d, mark in zip(dates, tokens):
            out[(sid, d)] = mark_value(mark, hours_per_lesson, n)
    return out


# -- import --------------------------------------------------------------

def render_import(candidates: list[str]) -> str:
    lines = ["# Import diário PDFs.  One path per line; uncomment the ones you want.",
             "# Importing merges: it never overwrites what you already edited.",
             COMMON_HELP, ""]
    lines += [f"# {p}" for p in candidates] or ["# (no diario_*.pdf found in . or ~/Downloads)"]
    return "\n".join(lines) + "\n"


def parse_import(text: str) -> list[str]:
    return [line for _, line in content_lines(text)]

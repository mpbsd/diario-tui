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
                           "hours_per_lesson": 2, "pass_mean": 6.0, "min_attendance": 75}
    lines = ["# Class.  code: e.g. IME0414   semester: e.g. 2026.2",
             "# Approved (AP) needs mean >= pass_mean and attendance >= min_attendance %",
             "# of the workload; otherwise REM (mean), REF (attendance) or REMF (both).",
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
        elif key in ("pass_mean", "min_attendance"):
            try:
                out[key] = float(value.replace(",", ".").rstrip("%"))
            except ValueError:
                raise ParseError(n, f"{key} must be a number") from None
            if key == "min_attendance" and not 0 <= out[key] <= 100:
                raise ParseError(n, "min_attendance is a percentage (0-100)")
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
    out.setdefault("pass_mean", 6.0)
    out.setdefault("min_attendance", 75.0)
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


# -- grades --------------------------------------------------------------

GRADE_ID_WIDTH = 9
STARTER_KEYS = ["P1", "P2"]


def fmt_grade(value: float | None) -> str:
    return "-" if value is None else f"{round(value, 2):g}"


def _grade_widths(keys: list[str]) -> list[int]:
    return [max(len(k), 5) + 2 for k in keys]


def grades_cursor(keys: list[str], index: int, line: str = "") -> int:
    """1-based text column of the first character of column `index` in `line`
    (values are right-aligned; without a line, the column's last character)."""
    widths = _grade_widths(keys)
    start = GRADE_ID_WIDTH + sum(widths[:index])
    end = start + widths[index]
    field = line[start:end]
    if field.strip():
        return start + len(field) - len(field.lstrip()) + 1
    return end


def render_grades(c: sqlite3.Row, keys: list[str], students: list[sqlite3.Row],
                  values: dict[tuple[str, str], float]) -> str:
    """Header line = assessment names; one row per student; mean after '|' is read-only."""
    keys = keys or STARTER_KEYS
    widths = _grade_widths(keys)
    formula = c["mean_formula"] or "mean of all columns"
    lines = [f"# Grades — {class_label(c)} — {c['name']}",
             "# The first line names the assessments: add, rename, reorder or delete columns there",
             "# (names are used by the mean formula, so use letters, digits and _).",
             "# Grades: numbers with '.' or ',';  -  no grade.  Missing trailing grades count as -.",
             "# ciW (or cW) replaces a whole grade: plain ciw stops at the decimal point.",
             f"# Everything after '|' is ignored: the mean comes from the formula ({formula}; M edits it).",
             "# Rows you delete are left unchanged.",
             COMMON_HELP,
             "",
             f"{'matrícula':<{GRADE_ID_WIDTH}}"
             + "".join(f"{k:>{w}}" for k, w in zip(keys, widths)) + "   | média"]
    for s in students:
        cells = "".join(f"{fmt_grade(values.get((s['id'], k))):>{w}}"
                        for k, w in zip(keys, widths))
        mean = fmt_grade(s["mean"]) if "mean" in s.keys() else "-"
        lines.append(f"{s['id']}{cells}   | {mean:>5}   {s['name']}")
    return "\n".join(lines) + "\n"


def grades_header_line(text: str) -> int:
    """Line number of the header in a rendered grades buffer."""
    return next(n for n, line in content_lines(text))


def parse_grades(text: str, enrolled: set[str]) -> tuple[list[str], dict[str, list[float | None]]]:
    from .grading import valid_key
    lines = content_lines(text)
    first = next(lines, None)
    if first is None:
        raise ParseError(1, "empty")
    n, header = first
    head = header.split("|")[0].split()
    if not head or head[0].lower() not in ("matrícula", "matricula"):
        raise ParseError(n, "the first line must be the header: matrícula  P1  P2 ...")
    keys = head[1:]
    for k in keys:
        if problem := valid_key(k):
            raise ParseError(n, f"bad column name {k!r}: {problem}")
    if len(set(keys)) != len(keys):
        raise ParseError(n, "column names must be different")

    rows: dict[str, list[float | None]] = {}
    seen: dict[str, int] = {}
    for n, line in lines:
        sid, *cells = line.split("|")[0].split() or [""]
        if not re.fullmatch(r"\d{9}", sid):
            raise ParseError(n, f"row must start with a 9-digit matrícula, not {sid!r}")
        if sid not in enrolled:
            raise ParseError(n, f"{sid} is not enrolled in this class (edit students first)")
        if sid in seen:
            raise ParseError(n, f"{sid} already on line {seen[sid]}")
        seen[sid] = n
        if len(cells) > len(keys):
            raise ParseError(n, f"{len(cells)} grades but only {len(keys)} columns")
        values: list[float | None] = []
        for cell in cells:
            if cell == "-":
                values.append(None)
                continue
            try:
                v = float(cell.replace(",", "."))
            except ValueError:
                raise ParseError(n, f"{cell!r} is not a grade (use a number or -)") from None
            if v < 0 or v != v:
                raise ParseError(n, f"{cell!r}: grades can't be negative")
            values.append(v)
        rows[sid] = values + [None] * (len(keys) - len(values))
    return keys, rows


# -- mean formula --------------------------------------------------------

def render_formula(c: sqlite3.Row, keys: list[str]) -> str:
    from .grading import default_formula
    formula = c["mean_formula"] or default_formula(keys)
    names = ", ".join(keys) or "(none yet: add columns with n)"
    lines = [f"# Final mean of {class_label(c)} — a Python expression; it may span several lines.",
             f"# Assessments: {names}",
             "# Functions: mean  round  best  min  max  sum  sorted  len  abs  ceil  floor  sqrt",
             "#   round(x, 1) rounds half up (6.25 -> 6.3); best(2, P1, P2, P3) = the 2 highest.",
             "# A missing grade makes the mean blank; write (X or 0) to count it as zero.",
             "# Examples:",
             "#   (P1 + P2) / 2",
             "#   round(0.4*P1 + 0.6*P2, 1)",
             "#   mean(best(2, P1, P2, P3))",
             "#   max(mean(P1, P2), (REC or 0))",
             "#   mean(P1, P2) if mean(P1, P2) >= 6 else max(mean(P1, P2), (REC or 0))",
             "# Delete everything (or leave only comments) to go back to the mean of all columns.",
             "# :wq applies, :cq cancels.",
             "",
             formula]
    return "\n".join(lines) + "\n"


def parse_formula(text: str, keys: list[str]) -> str:
    """Returns the formula ('' = default). Raises ParseError if it doesn't compile."""
    from .grading import FormulaError, compile_formula
    found = list(content_lines(text))
    body = "\n".join(raw for raw in text.splitlines()
                     if raw.strip() and not raw.strip().startswith("#")).strip()
    if not body:
        return ""
    try:
        compile_formula(body, keys)
    except FormulaError as e:
        raise ParseError(found[0][0], str(e)) from None
    return body

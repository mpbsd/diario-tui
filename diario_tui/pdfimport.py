"""Read a UFG "Diário de Turma" PDF (PROGRAD/CGA export) with pdfplumber.

Sections are located by their headings, never by page number, because
the page order changes (e.g. a "Versões do documento" page appears once
the diary is consolidated):

    Lista de Notas e Faltas  -> students (matrícula, nome)
    Lista de Frequência      -> attendance grid (* present, N hours absent)
    Conteúdo Programado      -> lesson dates and descriptions
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

import pdfplumber

from .db import Change, Store

STUDENT_ID = re.compile(r"^\d{9}$")
BR_DATE = re.compile(r"^(\d{2})/(\d{2})/(\d{4})$")
# Repeated on every page after the cover:
#   Turma: A - 2026.2 Status: ABERTA Horário: 35T12
#   Disciplina: IME0060 - CÁLCULO NUMÉRICO
TURMA = re.compile(r"Turma:\s*(\S+)\s*-\s*(\d{4}\.\d)\s+Status:\s*(\S+)\s+Horário:\s*(\S+)")
DISCIPLINA = re.compile(r"Disciplina:\s*([A-Z]+\d+)\s*-\s*(.+)")
CARGA = re.compile(r"Carga Horária:\s*(\d+)")

MONTHS = {
    "janeiro": 1, "fevereiro": 2, "março": 3, "marco": 3, "abril": 4,
    "maio": 5, "junho": 6, "julho": 7, "agosto": 8, "setembro": 9,
    "outubro": 10, "novembro": 11, "dezembro": 12,
}


@dataclass
class Diario:
    code: str = ""
    name: str = ""
    semester: str = ""
    section: str = ""
    schedule: str = ""
    status: str = ""
    workload: int | None = None
    students: list[tuple[str, str]] = field(default_factory=list)
    topics: list[tuple[str, str]] = field(default_factory=list)          # (iso, desc)
    attendance: dict[tuple[str, str], int] = field(default_factory=dict)  # (sid, iso) -> h
    grade_keys: list[str] = field(default_factory=list)                  # "1a Aval." -> A1
    grades: dict[tuple[str, str], float] = field(default_factory=dict)   # (sid, key) -> value

    def class_fields(self) -> dict:
        return {"code": self.code, "name": self.name, "semester": self.semester,
                "section": self.section, "schedule": self.schedule,
                "workload": self.workload}


def br_to_iso(text: str) -> str | None:
    m = BR_DATE.match(text.strip())
    if not m:
        return None
    d, mth, y = map(int, m.groups())
    return date(y, mth, d).isoformat()


def clean(cell: str | None) -> str:
    """Collapse the line breaks pdfplumber keeps inside wrapped cells."""
    return " ".join((cell or "").split())


def parse(path: str | Path) -> Diario:
    out = Diario()
    seen_students: dict[str, str] = {}
    with pdfplumber.open(path) as pdf:
        for page in pdf.pages:
            text = page.extract_text() or ""
            _parse_header(text, out)
            if "Lista de Notas e Faltas" in text or "Lista de Frequência" in text:
                for table in page.extract_tables():
                    for row in table:
                        cells = [clean(c) for c in row]
                        for i, c in enumerate(cells[:-1]):
                            if STUDENT_ID.match(c):
                                seen_students.setdefault(c, cells[i + 1])
                                break
            if "Lista de Notas e Faltas" in text:
                for table in page.extract_tables():
                    _parse_grades(table, out)
            if "Lista de Frequência" in text:
                for table in page.extract_tables():
                    _parse_frequency(table, out)
            if "Conteúdo Programado" in text:
                for table in page.extract_tables():
                    for row in table:
                        if row and (iso := br_to_iso(clean(row[0]))):
                            desc = clean(row[1]) if len(row) > 1 else ""
                            out.topics.append((iso, desc))
    out.students = sorted(seen_students.items(), key=lambda s: s[1])
    out.topics.sort()
    if not out.code:
        raise ValueError(f"{path}: does not look like a Diário de Turma")
    return out


def _parse_header(text: str, out: Diario) -> None:
    if not out.semester and (m := TURMA.search(text)):
        out.section, out.semester, out.status, out.schedule = m.groups()
    if not out.code and (m := DISCIPLINA.search(text)):
        out.code, out.name = m.group(1), m.group(2).strip()
    if out.workload is None and (m := CARGA.search(text)):
        out.workload = int(m.group(1))


AVAL = re.compile(r"^(\d+)a\s*Aval", re.IGNORECASE)


def _parse_grades(table: list[list[str | None]], out: Diario) -> None:
    """Columns "1a Aval.", "2a Aval." ... become assessments A1, A2 ...

    "Média Final" is not imported: the app computes the mean from the formula.
    """
    if not table:
        return
    header = [clean(c) for c in table[0]]
    columns = {j: f"A{m.group(1)}" for j, h in enumerate(header) if (m := AVAL.match(h))}
    if "Matrícula" not in header or not columns:
        return
    id_col = header.index("Matrícula")
    for row in table[1:]:
        sid = clean(row[id_col]) if id_col < len(row) else ""
        if not STUDENT_ID.match(sid):
            continue
        for j, key in columns.items():
            cell = clean(row[j]).replace(",", ".") if j < len(row) else ""
            try:
                out.grades[(sid, key)] = float(cell)
            except ValueError:
                continue
            if key not in out.grade_keys:
                out.grade_keys.append(key)
    out.grade_keys.sort(key=lambda k: int(k[1:]))


def _parse_frequency(table: list[list[str | None]], out: Diario) -> None:
    """Grid: row with month names (merged cells -> None), row with days, students."""
    year = int(out.semester[:4]) if out.semester else date.today().year
    months_row = days_row = None
    for i, row in enumerate(table):
        if any(clean(c).lower() in MONTHS for c in row):
            months_row = row
        if row and clean(row[0]) == "Matrícula":
            days_row, first_student = row, i + 1
            break
    if months_row is None or days_row is None:
        return

    # Month in force for each column: a month name starts a span, None continues it.
    col_date: dict[int, str] = {}
    month = None
    for j, (m_cell, d_cell) in enumerate(zip(months_row, days_row)):
        name = clean(m_cell).lower()
        if name in MONTHS:
            month = MONTHS[name]
        elif m_cell is not None and name == "" and not clean(d_cell):
            month = None
        day = clean(d_cell)
        if month and day.isdigit():
            col_date[j] = date(year, month, int(day)).isoformat()

    for row in table[first_student:]:
        sid = clean(row[0])
        if not STUDENT_ID.match(sid):
            continue
        for j, iso in col_date.items():
            mark = clean(row[j]) if j < len(row) else ""
            if mark == "*":
                out.attendance[(sid, iso)] = 0
            elif mark.isdigit():
                out.attendance[(sid, iso)] = int(mark)


@dataclass
class ImportResult:
    class_id: int
    diario: Diario
    created: bool
    students: Change
    topics: Change
    attendance: Change
    grades: Change

    def __str__(self) -> str:
        d = self.diario
        verb = "created" if self.created else "updated"
        return (f"{d.code} {d.semester} {d.section} {verb}: "
                f"students {self.students.added} new, "
                f"lessons {self.topics.added} new/{self.topics.updated} filled, "
                f"attendance {self.attendance.added} new marks, "
                f"grades {self.grades.added} new")


def import_pdf(store: Store, path: str | Path) -> ImportResult:
    """Merge a diary into the database without overwriting local edits."""
    d = parse(path)
    existing = store.find_class(d.code, d.semester, d.section)
    if existing:
        class_id = existing["id"]
        fields = {k: v for k, v in d.class_fields().items() if v and not existing[k]}
        if fields:
            store.save_class(fields, class_id)
    else:
        class_id = store.save_class(d.class_fields())
    students = store.add_students(class_id, d.students)
    topics = store.merge_topics(class_id, d.topics)
    enrolled = {s["id"] for s in store.students(class_id)}
    dates = {t["date"] for t in store.topics(class_id)}
    marks = {k: v for k, v in d.attendance.items() if k[0] in enrolled and k[1] in dates}
    attendance = store.merge_attendance(class_id, marks)
    grades = store.merge_grades(
        class_id, d.grade_keys, {k: v for k, v in d.grades.items() if k[0] in enrolled})
    return ImportResult(class_id, d, existing is None, students, topics, attendance, grades)

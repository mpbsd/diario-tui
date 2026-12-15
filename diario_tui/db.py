"""SQLite storage for diario-tui.

Dates are stored as ISO strings (YYYY-MM-DD) so they sort correctly;
the user interface shows them as DD/MM/YYYY.

Attendance is stored as *hours absent* for a (class, student, date):
0 means present, 2 means absent for a two-hour lesson, and so on.
A missing row means "not recorded".
"""

from __future__ import annotations

import os
import sqlite3
from dataclasses import dataclass
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS class (
    id               INTEGER PRIMARY KEY,
    code             TEXT    NOT NULL,
    name             TEXT    NOT NULL DEFAULT '',
    semester         TEXT    NOT NULL CHECK (semester GLOB '[0-9][0-9][0-9][0-9].[0-9]'),
    section          TEXT    NOT NULL DEFAULT 'A',
    schedule         TEXT    NOT NULL DEFAULT '',
    workload         INTEGER,
    hours_per_lesson INTEGER NOT NULL DEFAULT 2,
    UNIQUE (code, semester, section)
);

CREATE TABLE IF NOT EXISTS student (
    id   TEXT PRIMARY KEY CHECK (length(id) = 9 AND id NOT GLOB '*[^0-9]*'),
    name TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS enrollment (
    class_id   INTEGER NOT NULL REFERENCES class(id) ON DELETE CASCADE,
    student_id TEXT    NOT NULL REFERENCES student(id),
    PRIMARY KEY (class_id, student_id)
);

CREATE TABLE IF NOT EXISTS topic (
    class_id    INTEGER NOT NULL REFERENCES class(id) ON DELETE CASCADE,
    date        TEXT    NOT NULL,
    description TEXT    NOT NULL DEFAULT '',
    PRIMARY KEY (class_id, date)
);

CREATE TABLE IF NOT EXISTS attendance (
    class_id   INTEGER NOT NULL,
    student_id TEXT    NOT NULL,
    date       TEXT    NOT NULL,
    absences   INTEGER NOT NULL DEFAULT 0 CHECK (absences >= 0),
    PRIMARY KEY (class_id, student_id, date),
    FOREIGN KEY (class_id, student_id)
        REFERENCES enrollment(class_id, student_id) ON DELETE CASCADE,
    FOREIGN KEY (class_id, date)
        REFERENCES topic(class_id, date) ON DELETE CASCADE
);
"""

# Applied in order on open; PRAGMA user_version records how many have run.
MIGRATIONS = [
    # 1: grades and the final mean
    """
    CREATE TABLE assessment (
        class_id INTEGER NOT NULL REFERENCES class(id) ON DELETE CASCADE,
        key      TEXT    NOT NULL,
        position INTEGER NOT NULL,
        PRIMARY KEY (class_id, key)
    );
    CREATE TABLE grade (
        class_id   INTEGER NOT NULL,
        student_id TEXT    NOT NULL,
        key        TEXT    NOT NULL,
        value      REAL    NOT NULL CHECK (value >= 0),
        PRIMARY KEY (class_id, student_id, key),
        FOREIGN KEY (class_id, student_id)
            REFERENCES enrollment(class_id, student_id) ON DELETE CASCADE,
        FOREIGN KEY (class_id, key)
            REFERENCES assessment(class_id, key) ON DELETE CASCADE
    );
    ALTER TABLE class ADD COLUMN mean_formula TEXT NOT NULL DEFAULT '';
    ALTER TABLE enrollment ADD COLUMN mean REAL;
    """,
    # 2: pass criteria for the final result
    """
    ALTER TABLE class ADD COLUMN pass_mean REAL NOT NULL DEFAULT 6.0;
    ALTER TABLE class ADD COLUMN min_attendance REAL NOT NULL DEFAULT 75;
    """,
]

CLASS_FIELDS = ("code", "name", "semester", "section", "schedule",
                "workload", "hours_per_lesson", "pass_mean", "min_attendance")


def default_db_path() -> Path:
    if env := os.environ.get("DIARIO_DB"):
        return Path(env).expanduser()
    data = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")
    path = data / "diario-tui" / "diario.db"
    legacy = data / "logbook" / "logbook.db"   # where versions before 0.3 kept it
    if not path.exists() and legacy.exists():
        return legacy
    return path


@dataclass
class Change:
    """Summary of what an update did (or would do)."""
    added: int = 0
    updated: int = 0
    removed: int = 0

    def __str__(self) -> str:
        return f"{self.added} added, {self.updated} updated, {self.removed} removed"


class Store:
    def __init__(self, path: str | os.PathLike = ":memory:"):
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self.conn = sqlite3.connect(path)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.conn.executescript(SCHEMA)
        self._migrate()

    def _migrate(self) -> None:
        version = self.conn.execute("PRAGMA user_version").fetchone()[0]
        for n, script in enumerate(MIGRATIONS[version:], version + 1):
            # executescript commits first; the version bump rides in the same script
            self.conn.executescript(f"BEGIN;\n{script}\nPRAGMA user_version = {n};\nCOMMIT;")

    def close(self) -> None:
        self.conn.close()

    # -- classes ---------------------------------------------------------

    def classes(self) -> list[sqlite3.Row]:
        return self.conn.execute("""
            SELECT c.*,
                   (SELECT count(*) FROM enrollment e WHERE e.class_id = c.id) AS n_students,
                   (SELECT count(*) FROM topic t WHERE t.class_id = c.id) AS n_lessons
            FROM class c
            ORDER BY c.semester DESC, c.code, c.section
        """).fetchall()

    def get_class(self, class_id: int) -> sqlite3.Row:
        row = self.conn.execute("SELECT * FROM class WHERE id = ?", (class_id,)).fetchone()
        if row is None:
            raise KeyError(class_id)
        return row

    def find_class(self, code: str, semester: str | None = None,
                   section: str | None = None) -> sqlite3.Row | None:
        sql = "SELECT * FROM class WHERE code = ?"
        args: list = [code]
        if semester:
            sql += " AND semester = ?"
            args.append(semester)
        if section:
            sql += " AND section = ?"
            args.append(section)
        sql += " ORDER BY semester DESC, section LIMIT 1"
        return self.conn.execute(sql, args).fetchone()

    def save_class(self, fields: dict, class_id: int | None = None) -> int:
        values = {k: fields.get(k) for k in CLASS_FIELDS if k in fields}
        with self.conn:
            if class_id is None:
                cols = ", ".join(values)
                marks = ", ".join("?" for _ in values)
                cur = self.conn.execute(
                    f"INSERT INTO class ({cols}) VALUES ({marks})", tuple(values.values()))
                return cur.lastrowid
            sets = ", ".join(f"{k} = ?" for k in values)
            self.conn.execute(f"UPDATE class SET {sets} WHERE id = ?",
                              (*values.values(), class_id))
            return class_id

    def delete_class(self, class_id: int) -> None:
        with self.conn:
            self.conn.execute("DELETE FROM class WHERE id = ?", (class_id,))

    # -- students --------------------------------------------------------

    def students(self, class_id: int) -> list[sqlite3.Row]:
        return self.conn.execute("""
            SELECT s.id, s.name,
                   coalesce(sum(a.absences), 0) AS absences,
                   count(a.date) AS recorded
            FROM enrollment e
            JOIN student s ON s.id = e.student_id
            LEFT JOIN attendance a
                   ON a.class_id = e.class_id AND a.student_id = e.student_id
            WHERE e.class_id = ?
            GROUP BY s.id
            ORDER BY s.name
        """, (class_id,)).fetchall()

    def students_to_drop(self, class_id: int, keep: list[tuple[str, str]]) -> list[sqlite3.Row]:
        """Enrolled students missing from `keep` that have attendance or grades."""
        ids = {sid for sid, _ in keep}
        graded = {r[0] for r in self.conn.execute(
            "SELECT DISTINCT student_id FROM grade WHERE class_id = ?", (class_id,))}
        return [s for s in self.students(class_id)
                if s["id"] not in ids and (s["recorded"] or s["id"] in graded)]

    def set_students(self, class_id: int, students: list[tuple[str, str]]) -> Change:
        """Make the class roster exactly `students` (id, name)."""
        change = Change()
        current = {r["id"]: r["name"] for r in self.students(class_id)}
        wanted = dict(students)
        with self.conn:
            for sid, name in wanted.items():
                self._upsert_student(sid, name)
                if sid not in current:
                    self.conn.execute(
                        "INSERT INTO enrollment (class_id, student_id) VALUES (?, ?)",
                        (class_id, sid))
                    change.added += 1
                elif current[sid] != name:
                    change.updated += 1
            for sid in current.keys() - wanted.keys():
                self.conn.execute(
                    "DELETE FROM enrollment WHERE class_id = ? AND student_id = ?",
                    (class_id, sid))
                change.removed += 1
        return change

    def add_students(self, class_id: int, students: list[tuple[str, str]]) -> Change:
        """Enroll students without removing anyone (used by the importer)."""
        change = Change()
        with self.conn:
            for sid, name in students:
                self._upsert_student(sid, name)
                cur = self.conn.execute(
                    "INSERT OR IGNORE INTO enrollment (class_id, student_id) VALUES (?, ?)",
                    (class_id, sid))
                change.added += cur.rowcount
        return change

    def _upsert_student(self, sid: str, name: str) -> None:
        self.conn.execute("""
            INSERT INTO student (id, name) VALUES (?, ?)
            ON CONFLICT (id) DO UPDATE SET name = excluded.name
        """, (sid, name))

    # -- topics (lessons) ------------------------------------------------

    def topics(self, class_id: int) -> list[sqlite3.Row]:
        return self.conn.execute("""
            SELECT t.date, t.description, count(a.student_id) AS recorded,
                   coalesce(sum(a.absences > 0), 0) AS absent
            FROM topic t
            LEFT JOIN attendance a ON a.class_id = t.class_id AND a.date = t.date
            WHERE t.class_id = ?
            GROUP BY t.date
            ORDER BY t.date
        """, (class_id,)).fetchall()

    def topics_to_drop(self, class_id: int, keep: list[tuple[str, str]]) -> list[sqlite3.Row]:
        """Lessons missing from `keep` that have attendance records."""
        dates = {d for d, _ in keep}
        return [t for t in self.topics(class_id) if t["date"] not in dates and t["recorded"]]

    def set_topics(self, class_id: int, topics: list[tuple[str, str]]) -> Change:
        """Make the lesson list exactly `topics` (iso date, description)."""
        change = Change()
        current = {r["date"]: r["description"] for r in self.topics(class_id)}
        wanted = dict(topics)
        with self.conn:
            for date, desc in wanted.items():
                if date not in current:
                    self.conn.execute(
                        "INSERT INTO topic (class_id, date, description) VALUES (?, ?, ?)",
                        (class_id, date, desc))
                    change.added += 1
                elif current[date] != desc:
                    self.conn.execute(
                        "UPDATE topic SET description = ? WHERE class_id = ? AND date = ?",
                        (desc, class_id, date))
                    change.updated += 1
            for date in current.keys() - wanted.keys():
                self.conn.execute("DELETE FROM topic WHERE class_id = ? AND date = ?",
                                  (class_id, date))
                change.removed += 1
        return change

    def merge_topics(self, class_id: int, topics: list[tuple[str, str]]) -> Change:
        """Add missing dates; fill in descriptions only where ours are empty."""
        change = Change()
        with self.conn:
            for date, desc in topics:
                cur = self.conn.execute(
                    "INSERT OR IGNORE INTO topic (class_id, date, description) VALUES (?, ?, ?)",
                    (class_id, date, desc))
                if cur.rowcount:
                    change.added += 1
                elif desc:
                    cur = self.conn.execute("""
                        UPDATE topic SET description = ?
                        WHERE class_id = ? AND date = ? AND description = ''
                    """, (desc, class_id, date))
                    change.updated += cur.rowcount
        return change

    # -- attendance ------------------------------------------------------

    def attendance_on(self, class_id: int, date: str) -> dict[str, int]:
        rows = self.conn.execute(
            "SELECT student_id, absences FROM attendance WHERE class_id = ? AND date = ?",
            (class_id, date))
        return {r["student_id"]: r["absences"] for r in rows}

    def set_attendance(self, class_id: int, date: str,
                       marks: dict[str, int | None]) -> Change:
        """Set marks for one lesson. None means "not recorded" (row removed)."""
        return self.set_marks(class_id, {(sid, date): a for sid, a in marks.items()})

    def set_marks(self, class_id: int,
                  marks: dict[tuple[str, str], int | None]) -> Change:
        """Set any (student, date) marks in one transaction. None removes the mark."""
        change = Change()
        _, _, current = self.grid(class_id)
        with self.conn:
            for (sid, date), absences in marks.items():
                old = current.get((sid, date))
                if absences is None:
                    if old is not None:
                        self.conn.execute("""
                            DELETE FROM attendance
                            WHERE class_id = ? AND student_id = ? AND date = ?
                        """, (class_id, sid, date))
                        change.removed += 1
                    continue
                if old == absences:
                    continue
                if old is None:
                    change.added += 1
                else:
                    change.updated += 1
                self.conn.execute("""
                    INSERT INTO attendance (class_id, student_id, date, absences)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT DO UPDATE SET absences = excluded.absences
                """, (class_id, sid, date, absences))
        return change

    def merge_attendance(self, class_id: int, marks: dict[tuple[str, str], int]) -> Change:
        """Insert (student, date) marks that we do not have yet."""
        change = Change()
        with self.conn:
            for (sid, date), absences in marks.items():
                cur = self.conn.execute("""
                    INSERT OR IGNORE INTO attendance (class_id, student_id, date, absences)
                    VALUES (?, ?, ?, ?)
                """, (class_id, sid, date, absences))
                change.added += cur.rowcount
        return change

    def grid(self, class_id: int) -> tuple[list[str], list[sqlite3.Row], dict[tuple[str, str], int]]:
        """Dates, students and {(student_id, date): absences} for a class."""
        dates = [t["date"] for t in self.topics(class_id)]
        students = self.students(class_id)
        rows = self.conn.execute(
            "SELECT student_id, date, absences FROM attendance WHERE class_id = ?",
            (class_id,))
        marks = {(r["student_id"], r["date"]): r["absences"] for r in rows}
        return dates, students, marks

    # -- grades ----------------------------------------------------------

    def assessments(self, class_id: int) -> list[str]:
        return [r[0] for r in self.conn.execute(
            "SELECT key FROM assessment WHERE class_id = ? ORDER BY position", (class_id,))]

    def grades(self, class_id: int) -> tuple[list[str], list[sqlite3.Row],
                                             dict[tuple[str, str], float]]:
        """Assessment keys, students (with their stored mean) and {(sid, key): value}."""
        keys = self.assessments(class_id)
        students = self.conn.execute("""
            SELECT s.id, s.name, e.mean FROM enrollment e
            JOIN student s ON s.id = e.student_id
            WHERE e.class_id = ? ORDER BY s.name
        """, (class_id,)).fetchall()
        values = {(r["student_id"], r["key"]): r["value"] for r in self.conn.execute(
            "SELECT student_id, key, value FROM grade WHERE class_id = ?", (class_id,))}
        return keys, students, values

    def set_grades(self, class_id: int, keys: list[str],
                   rows: dict[str, list[float | None]]) -> Change:
        """Make the assessments exactly `keys`; set the grades of the students in `rows`.

        Students not in `rows` keep their grades in columns that still exist.
        Recomputes the means afterwards.
        """
        change = Change()
        old_keys, _, current = self.grades(class_id)
        with self.conn:
            for key in set(old_keys) - set(keys):
                self.conn.execute("DELETE FROM assessment WHERE class_id = ? AND key = ?",
                                  (class_id, key))
            for pos, key in enumerate(keys):
                self.conn.execute("""
                    INSERT INTO assessment (class_id, key, position) VALUES (?, ?, ?)
                    ON CONFLICT DO UPDATE SET position = excluded.position
                """, (class_id, key, pos))
            for sid, values in rows.items():
                for key, value in zip(keys, values):
                    old = current.get((sid, key))
                    if value is None:
                        if old is not None:
                            self.conn.execute("""
                                DELETE FROM grade
                                WHERE class_id = ? AND student_id = ? AND key = ?
                            """, (class_id, sid, key))
                            change.removed += 1
                        continue
                    if old == value:
                        continue
                    change.added += old is None
                    change.updated += old is not None
                    self.conn.execute("""
                        INSERT INTO grade (class_id, student_id, key, value) VALUES (?, ?, ?, ?)
                        ON CONFLICT DO UPDATE SET value = excluded.value
                    """, (class_id, sid, key, value))
        self.recompute_means(class_id)
        return change

    def merge_grades(self, class_id: int, keys: list[str],
                     values: dict[tuple[str, str], float]) -> Change:
        """Add missing assessments (at the end) and grades we don't have yet."""
        change = Change()
        with self.conn:
            for key in keys:
                self.conn.execute("""
                    INSERT OR IGNORE INTO assessment (class_id, key, position)
                    VALUES (?, ?, (SELECT coalesce(max(position), -1) + 1
                                   FROM assessment WHERE class_id = ?))
                """, (class_id, key, class_id))
            for (sid, key), value in values.items():
                cur = self.conn.execute("""
                    INSERT OR IGNORE INTO grade (class_id, student_id, key, value)
                    VALUES (?, ?, ?, ?)
                """, (class_id, sid, key, value))
                change.added += cur.rowcount
        self.recompute_means(class_id)
        return change

    def set_formula(self, class_id: int, formula: str) -> tuple[int, int]:
        with self.conn:
            self.conn.execute("UPDATE class SET mean_formula = ? WHERE id = ?",
                              (formula.strip(), class_id))
        return self.recompute_means(class_id)

    def recompute_means(self, class_id: int) -> tuple[int, int]:
        """Store every student's mean. Returns (computed, left blank).

        If the formula no longer compiles (e.g. it names a deleted column),
        every mean is left blank; formula_problem() says why.
        """
        from .grading import FormulaError, compile_formula, evaluate
        keys, students, values = self.grades(class_id)
        try:
            code = compile_formula(self.get_class(class_id)["mean_formula"], keys)
        except FormulaError:
            code = None
        computed = blank = 0
        with self.conn:
            for s in students:
                mean = None
                if code is not None:
                    mean = evaluate(code, {k: values.get((s["id"], k)) for k in keys})
                computed += mean is not None
                blank += mean is None
                self.conn.execute(
                    "UPDATE enrollment SET mean = ? WHERE class_id = ? AND student_id = ?",
                    (mean, class_id, s["id"]))
        return computed, blank

    def results(self, class_id: int) -> dict[str, str | None]:
        """Final result per student: AP, REM, REF, REMF, or None (no mean yet)."""
        from .grading import result
        c = self.get_class(class_id)
        absences = {s["id"]: s["absences"] for s in self.students(class_id)}
        return {g["id"]: result(g["mean"], absences.get(g["id"], 0), c["workload"],
                                c["pass_mean"], c["min_attendance"])
                for g in self.grades(class_id)[1]}

    def formula_problem(self, class_id: int) -> str | None:
        from .grading import FormulaError, compile_formula
        keys = self.assessments(class_id)
        if not keys:
            return None
        try:
            compile_formula(self.get_class(class_id)["mean_formula"], keys)
        except FormulaError as e:
            return str(e)
        return None

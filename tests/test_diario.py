"""Run with:  pytest   (put diário PDFs in tests/data/ to enable the import tests;
that folder is git-ignored because the PDFs hold students' personal data)."""

from pathlib import Path

import pytest

from diario_tui import export, templates as tpl
from diario_tui.db import Store
from diario_tui.editor import ERROR_PREFIX, edit_until_valid
from diario_tui.pdfimport import import_pdf, parse

DATA = Path(__file__).parent / "data"
PDF_2023 = DATA / "diario_IME0414_2023.1_A_.pdf"
PDF_2026 = DATA / "diario_IME0060_2026.2_A_.pdf"
needs_pdfs = pytest.mark.skipif(not (PDF_2023.exists() and PDF_2026.exists()),
                                reason="diário PDFs not in tests/data")


@pytest.fixture
def store():
    s = Store()
    yield s
    s.close()


@pytest.fixture
def sample(store):
    cid = store.save_class({"code": "IME0414", "name": "CÁLCULO NUMÉRICO",
                            "semester": "2027.1", "section": "A", "workload": 64})
    store.set_students(cid, [("202400001", "ANA"), ("202400002", "BRUNO")])
    store.set_topics(cid, [("2027-03-01", "Apresentação"), ("2027-03-03", "")])
    return cid


# -- import ----------------------------------------------------------------

@needs_pdfs
def test_parse_consolidated_diary():
    d = parse(PDF_2023)
    assert (d.code, d.semester, d.section, d.schedule, d.workload) == \
        ("IME0414", "2023.1", "A", "24T34", 64)
    assert len(d.students) == 9 and len(d.topics) == 38
    assert ("2023-05-08", "Decomposição de Cholesky; Decomposição espectral (parte I)") in d.topics
    assert {iso for _, iso in d.attendance} <= {iso for iso, _ in d.topics}


@needs_pdfs
def test_import_totals_match_official_list(store):
    """Our absence totals equal the "Total Faltas" column of the same PDF.

    The official list caps the total at the workload, so we cap too before comparing.
    (Read from the PDF rather than written here, to keep student data out of the repo.)
    """
    import pdfplumber
    official = {}
    with pdfplumber.open(PDF_2023) as pdf:
        for page in pdf.pages:
            if "Lista de Notas e Faltas" in (page.extract_text() or ""):
                for table in page.extract_tables():
                    header = [" ".join((c or "").split()) for c in table[0]]
                    col = header.index("Total Faltas")
                    official |= {row[1]: int(row[col]) for row in table[1:]}
    cid = import_pdf(store, PDF_2023).class_id
    workload = store.get_class(cid)["workload"]
    ours = {s["id"]: min(s["absences"], workload) for s in store.students(cid)}
    assert len(official) == 9 and ours == official


@needs_pdfs
def test_import_is_idempotent_and_keeps_local_edits(store):
    first = import_pdf(store, PDF_2026)
    cid = first.class_id
    assert first.created and first.students.added == 17 and first.topics.added == 36
    store.set_topics(cid, [(t["date"], "minha descrição") for t in store.topics(cid)])
    again = import_pdf(store, PDF_2026)
    assert not again.created
    assert (again.students.added, again.topics.added, again.attendance.added) == (0, 0, 0)
    assert {t["description"] for t in store.topics(cid)} == {"minha descrição"}


# -- templates -------------------------------------------------------------

def test_class_roundtrip(store, sample):
    c = store.get_class(sample)
    fields = tpl.parse_class(tpl.render_class(c))
    assert fields["code"] == "IME0414" and fields["workload"] == 64


def test_class_requires_code():
    with pytest.raises(tpl.ParseError):
        tpl.parse_class(tpl.render_class())


def test_topics_roundtrip_and_errors(store, sample):
    c = store.get_class(sample)
    text = tpl.render_topics(c, store.topics(sample))
    assert tpl.parse_topics(text) == [("2027-03-01", "Apresentação"), ("2027-03-03", "")]
    with pytest.raises(tpl.ParseError, match="already used"):
        tpl.parse_topics("01/03/2027 a\n01/03/2027 b\n")
    with pytest.raises(tpl.ParseError, match="invalid date"):
        tpl.parse_topics("31/02/2027 x\n")


def test_students_validation():
    assert tpl.parse_students("202400001   ANA   MARIA\n") == [("202400001", "ANA MARIA")]
    with pytest.raises(tpl.ParseError, match="9 digits"):
        tpl.parse_students("12345 ANA\n")


def test_attendance_marks(store, sample):
    c = store.get_class(sample)
    text = tpl.render_attendance(c, "2027-03-01", "Apresentação", store.students(sample), {})
    assert text.count("\n*   2024") == 2           # fresh lesson: everybody present
    text = text.replace("*   202400002", "f   202400002")
    marks = tpl.parse_attendance(text, 2, {"202400001", "202400002"})
    assert marks == {"202400001": 0, "202400002": 2}
    store.set_attendance(sample, "2027-03-01", marks)
    assert store.attendance_on(sample, "2027-03-01") == marks
    store.set_attendance(sample, "2027-03-01", {"202400002": None})
    assert store.attendance_on(sample, "2027-03-01") == {"202400001": 0}


# -- editor loop -----------------------------------------------------------

def test_edit_loop_reopens_on_error_then_succeeds():
    seen = []
    answers = iter(["01/13/2027 bad\n", None])

    def fake_editor(text, line):
        seen.append((text, line))
        answer = next(answers)
        return answer if answer is not None else text.replace("01/13/2027", "01/03/2027")

    result = edit_until_valid("", tpl.parse_topics, fake_editor)
    assert result == [("2027-03-01", "bad")]
    reopened, line = seen[1]
    assert reopened.startswith(ERROR_PREFIX + "line 2:") and line == 2


def test_edit_loop_cancel():
    assert edit_until_valid("x", tpl.parse_topics, lambda t, l: None) is None      # :cq
    assert edit_until_valid("x", tpl.parse_topics, lambda t, l: "# only\n") is None


# -- export ----------------------------------------------------------------

def test_export(tmp_path, store, sample):
    store.set_attendance(sample, "2027-03-01", {"202400001": 0, "202400002": 2})
    csvs = export.to_csv(store, sample, tmp_path)
    grid = next(p for p in csvs if "frequencia" in p.name).read_text().splitlines()
    assert grid[0] == "Matrícula,Nome,01/03,03/03,Faltas (h)"
    assert grid[2] == "202400002,BRUNO,2,,2"
    ods = export.to_ods(store, sample, tmp_path)
    assert ods.stat().st_size > 0


# -- TUI (headless; a scripted function stands in for vim) -------------------

async def test_tui_flow(store, sample):
    from diario_tui.app import ClassScreen, DiarioApp

    def fake_vim(text, line):
        if text.startswith("# Attendance"):
            return text.replace("*   202400002", "f   202400002")
        if text.startswith("# Lessons"):
            return text + "05/03/2027  Bases numéricas\n"
        return text

    app = DiarioApp(store, editor=fake_vim)
    async with app.run_test() as pilot:
        await pilot.press("enter")                 # open the class
        assert isinstance(app.screen, ClassScreen)
        await pilot.press("t")                     # edit lessons in "vim"
        assert [t["date"] for t in store.topics(sample)][-1] == "2027-03-05"
        await pilot.press("g", "enter")            # attendance of the first lesson
        assert store.attendance_on(sample, "2027-03-01") == {"202400001": 0, "202400002": 2}
        await pilot.press("escape")
        assert not isinstance(app.screen, ClassScreen)


# -- whole-semester grid ----------------------------------------------------

def test_grid_roundtrip_and_edit(store, sample):
    store.set_attendance(sample, "2027-03-01", {"202400001": 0, "202400002": 2})
    c = store.get_class(sample)
    dates, students, marks = store.grid(sample)
    text = tpl.render_grid(c, dates, students, marks)
    lines = text.splitlines()
    assert lines[tpl.GRID_HEADER_LINES - 3].rstrip().endswith("mar")
    assert lines[tpl.GRID_HEADER_LINES] == "202400001   * -   ANA"
    # the mark for lesson 1 sits exactly at grid_column(1)
    assert lines[tpl.GRID_HEADER_LINES + 1][tpl.grid_column(1) - 1] == "-"
    enrolled = {"202400001", "202400002"}
    parsed = tpl.parse_grid(text, dates, 2, enrolled)
    assert parsed[("202400002", "2027-03-01")] == 2 and parsed[("202400001", "2027-03-03")] is None
    edited = text.replace("202400001   * -", "202400001   * f").replace("202400002   2 -", "202400002   - *")
    change = store.set_marks(sample, tpl.parse_grid(edited, dates, 2, enrolled))
    assert (change.added, change.updated, change.removed) == (2, 0, 1)
    assert store.attendance_on(sample, "2027-03-03") == {"202400001": 2, "202400002": 0}
    assert store.attendance_on(sample, "2027-03-01") == {"202400001": 0}


def test_grid_errors_and_partial_rows(store, sample):
    dates = ["2027-03-01", "2027-03-03"]
    enrolled = {"202400001", "202400002"}
    with pytest.raises(tpl.ParseError, match="expected 2 marks.*found 1"):
        tpl.parse_grid("202400001 *   ANA\n", dates, 2, enrolled)
    with pytest.raises(tpl.ParseError, match="found 3"):
        tpl.parse_grid("202400001 * * 2 ANA\n", dates, 2, enrolled)
    with pytest.raises(tpl.ParseError, match="unknown mark|found 1"):
        tpl.parse_grid("202400001 * x ANA\n", dates, 2, enrolled)
    with pytest.raises(tpl.ParseError, match="not enrolled"):
        tpl.parse_grid("202499999 * * X\n", dates, 2, enrolled)
    # a deleted row means "leave that student alone"
    assert set(tpl.parse_grid("202400001 * *\n", dates, 2, enrolled)) == \
        {("202400001", d) for d in dates}


def test_vim_cursor_argument():
    from diario_tui.editor import position_args
    assert position_args(["vim"], (12, 15)) == ["+call cursor(12, 15)"]
    assert position_args(["nano"], (12, 15)) == ["+12"]
    assert position_args(["vim"], None) == []


async def test_tui_grid(store, sample):
    from diario_tui.app import DiarioApp
    calls = []

    def fake_vim(text, pos):
        calls.append(pos)
        return text.replace("202400002   - -", "202400002   f *")

    app = DiarioApp(store, editor=fake_vim)
    async with app.run_test() as pilot:
        await pilot.press("enter", "3", "j", "w", "w", "A")
    assert calls == [(tpl.GRID_HEADER_LINES + 2, tpl.grid_column(1))]
    assert store.attendance_on(sample, "2027-03-01") == {"202400002": 2}
    assert store.attendance_on(sample, "2027-03-03") == {"202400002": 0}


# -- themes -----------------------------------------------------------------

async def test_theme_default_env_and_cycle(store, monkeypatch):
    from diario_tui.app import DiarioApp
    monkeypatch.delenv("DIARIO_THEME", raising=False)
    app = DiarioApp(store)
    async with app.run_test() as pilot:
        assert app.theme == "ansi-dark"
        await pilot.press("T")
        assert app.theme != "ansi-dark"

    monkeypatch.setenv("DIARIO_THEME", "solarized-dark")
    app = DiarioApp(store)
    async with app.run_test():
        assert app.theme == "solarized-dark"

    app = DiarioApp(store, theme="no-such-theme")
    async with app.run_test():
        assert app.theme == "ansi-dark"


async def test_theme_cycle_visits_every_theme(store):
    from diario_tui.app import DiarioApp
    app = DiarioApp(store, theme="ansi-dark")
    async with app.run_test() as pilot:
        seen = {app.theme}
        for _ in range(len(app.available_themes)):
            await pilot.press("T")
            seen.add(app.theme)
        assert seen == set(app.available_themes) and app.theme == "ansi-dark"


# -- grades and the mean formula ----------------------------------------------

from diario_tui import grading


def test_formula_safety():
    for bad in ["P1.__class__", "__import__('os')", "open('x')", "lambda: 1",
                "[x for x in (P1,)]", "9**9**9", "'a'", "P9 + 1", "P1 = 2", "mean(P1, k=1)"]:
        with pytest.raises(grading.FormulaError):
            grading.compile_formula(bad, ["P1", "P2"])


def test_formula_evaluation():
    keys = ["P1", "P2", "P3", "REC"]
    run = lambda f, **v: grading.evaluate(grading.compile_formula(f, keys),
                                          {k: v.get(k) for k in keys})
    assert run("(P1 + P2) / 2", P1=7, P2=8) == 7.5
    assert run("(P1 + P2) / 2", P1=7) is None                       # missing -> blank
    assert run("max(mean(P1, P2), (REC or 0))", P1=4, P2=5) == 4.5
    assert run("max(mean(P1, P2), (REC or 0))", P1=4, P2=5, REC=7) == 7
    assert run("mean(best(2, P1, P2, P3))", P1=2, P2=8, P3=6) == 7
    assert run("mean(sorted([P1, P2, P3])[1:])", P1=2, P2=8, P3=6) == 7
    assert run("round((P1 + P2) / 2, 1)", P1=6.2, P2=6.3) == 6.3    # half up, not to even
    assert run("P1 if P1 >= 6 else (REC or 0)", P1=5, REC=6.5) == 6.5
    assert grading.compile_formula("", ["A1", "A2"])                 # default: mean of all


def test_grades_buffer_roundtrip_and_rules(store, sample):
    c = store.get_class(sample)
    text = tpl.render_grades(c, *store.grades(sample))
    assert "matrícula     P1     P2   | média" in text                 # starter columns
    enrolled = {"202400001", "202400002"}
    text = (text.replace("matrícula     P1     P2", "matrícula  P1  P2  T1")
                .replace("202400001      -      -", "202400001  7,5  8  9.5")
                .replace("202400002      -      -", "202400002  6"))
    keys, rows = tpl.parse_grades(text, enrolled)
    assert keys == ["P1", "P2", "T1"]
    assert rows == {"202400001": [7.5, 8.0, 9.5], "202400002": [6.0, None, None]}
    for bad, msg in [("matrícula P1 P1\n", "different"), ("matrícula 1P\n", "bad column"),
                     ("matrícula mean\n", "reserved"), ("P1 P2\n", "header"),
                     ("matrícula P1\n202400001 7 8\n", "only 1 columns"),
                     ("matrícula P1\n202400001 x\n", "not a grade"),
                     ("matrícula P1\n202400001 -3\n", "negative")]:
        with pytest.raises(tpl.ParseError, match=msg):
            tpl.parse_grades(bad, enrolled)


def test_grades_store_means_and_renames(store, sample):
    store.set_grades(sample, ["P1", "P2"], {"202400001": [7, 8], "202400002": [5, None]})
    means = lambda: {g["id"]: g["mean"] for g in store.grades(sample)[1]}
    assert means() == {"202400001": 7.5, "202400002": None}
    assert store.set_formula(sample, "(P1 + (P2 or 0)) / 2") == (2, 0)
    assert means() == {"202400001": 7.5, "202400002": 2.5}
    # renaming a column the formula uses: means go blank and the problem is reported
    store.set_grades(sample, ["A1", "P2"], {"202400001": [7, 8], "202400002": [5, None]})
    assert "unknown name 'P1'" in store.formula_problem(sample)
    assert set(means().values()) == {None}
    # dropping a student also drops their grades (cascade)
    store.set_students(sample, [("202400001", "ANA")])
    assert all(k[0] == "202400001" for k in store.grades(sample)[2])


def test_formula_buffer(store, sample):
    store.set_grades(sample, ["P1", "P2"], {})
    c = store.get_class(sample)
    text = tpl.render_formula(c, ["P1", "P2"])
    assert text.rstrip().endswith("mean(P1, P2)")
    assert tpl.parse_formula("# c\nround(\n  (P1 + P2) / 2, 1)\n", ["P1", "P2"]) \
        == "round(\n  (P1 + P2) / 2, 1)"
    assert tpl.parse_formula("# only comments\n", ["P1"]) == ""
    with pytest.raises(tpl.ParseError, match="unknown name"):
        tpl.parse_formula("P3", ["P1", "P2"])


def test_migration_from_a_pre_grades_database(tmp_path):
    import sqlite3
    from diario_tui.db import SCHEMA
    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)          # a database as versions <= 0.3 left it
    conn.executescript(SCHEMA)
    conn.execute("INSERT INTO class (code, semester) VALUES ('IME0414', '2023.1')")
    conn.commit()
    conn.close()
    s = Store(path)
    from diario_tui.db import MIGRATIONS
    assert s.conn.execute("PRAGMA user_version").fetchone()[0] == len(MIGRATIONS)
    c = s.find_class("IME0414")
    assert (c["mean_formula"], c["pass_mean"], c["min_attendance"]) == ("", 6.0, 75)
    s.set_students(c["id"], [("202400001", "ANA")])
    s.set_grades(c["id"], ["P1"], {"202400001": [8]})
    s.close()
    assert Store(path).grades(c["id"])[1][0]["mean"] == 8      # reopening runs nothing twice


@needs_pdfs
def test_imported_grades_reproduce_official_mean(store):
    import pdfplumber
    cid = import_pdf(store, PDF_2023).class_id
    assert store.assessments(cid) == ["A1", "A2"]
    with pdfplumber.open(PDF_2023) as pdf:
        for page in pdf.pages:
            if "Lista de Notas e Faltas" in (page.extract_text() or ""):
                table = page.extract_tables()[0]
    header = [" ".join((h or "").split()) for h in table[0]]
    col = header.index("Média Final")
    official = {row[1]: float(row[col]) for row in table[1:]}
    ours = {g["id"]: g["mean"] for g in store.grades(cid)[1]}
    assert ours == pytest.approx(official)


def test_export_has_grades(tmp_path, store, sample):
    store.set_grades(sample, ["P1", "P2"], {"202400001": [7, 8]})
    sheets = export.tables(store, sample)
    assert sheets["Notas"][0] == ["Matrícula", "Nome", "P1", "P2", "Média", "Resultado"]
    assert sheets["Notas"][1] == ["202400001", "ANA", 7.0, 8.0, 7.5, "AP"]
    assert sheets["Alunos"][1][-2:] == [7.5, "AP"]
    assert sheets["Alunos"][2][-2:] == ["", ""]              # BRUNO: no mean yet
    assert export.to_ods(store, sample, tmp_path).stat().st_size > 0


async def test_tui_grades_and_formula(store, sample):
    from diario_tui.app import DiarioApp
    calls = []

    def fake_vim(text, pos):
        calls.append((text.splitlines()[0], pos))
        if text.startswith("# Grades"):
            return (text.replace("202400001      -      -", "202400001      6      9")
                        .replace("202400002      -      -", "202400002      4      5"))
        if text.startswith("# Final mean"):
            return text.rsplit("\n", 2)[0] + "\nround(0.4*P1 + 0.6*P2, 1)\n"
        return text

    app = DiarioApp(store, editor=fake_vim)
    async with app.run_test() as pilot:
        await pilot.press("enter", "n")               # grades, from the lessons tab
        await pilot.press("4", "M")                   # formula, from the grades tab
        await pilot.press("j", "w", "w", "enter")      # Enter on a grade cell
    means = {g["id"]: g["mean"] for g in store.grades(sample)[1]}
    assert means == {"202400001": 7.8, "202400002": 4.6}
    assert store.get_class(sample)["mean_formula"] == "round(0.4*P1 + 0.6*P2, 1)"
    # vim opened on BRUNO's row (header is line 10, ANA 11, BRUNO 12), on the first
    # character of his P2 grade "5" (right-aligned in a 7-wide column after 9+7)
    assert calls[-1][1] == (12, 9 + 7 + 7)
    line = "202400002   10.5      5   | x"
    assert tpl.grades_cursor(["P1", "P2"], 0, line) == 13     # "10.5" starts at column 13



# -- final result ---------------------------------------------------------------

def test_result_rules():
    r = grading.result
    # workload 64 h, 75 % attendance -> at most 16 h of absences
    assert r(6.0, 16, 64) == "AP"            # both limits are inclusive
    assert r(5.99, 0, 64) == "REM"
    assert r(9.0, 18, 64) == "REF"
    assert r(2.0, 40, 64) == "REMF"
    assert r((5.9 + 6.1) / 2, 0, 64) == "AP"  # float noise doesn't fail anyone
    assert r(None, 0, 64) is None and r(7.0, 0, None) is None
    assert r(6.5, 0, 64, pass_mean=7.0) == "REM"
    assert r(9.0, 20, 64, min_attendance=60) == "AP"


def test_class_pass_criteria_buffer(store, sample):
    fields = tpl.parse_class(tpl.render_class(store.get_class(sample)))
    assert (fields["pass_mean"], fields["min_attendance"]) == (6.0, 75.0)
    text = tpl.render_class(store.get_class(sample)).replace("pass_mean:", "pass_mean: 5,0 #")
    with pytest.raises(tpl.ParseError, match="pass_mean"):
        tpl.parse_class(text)
    fields = tpl.parse_class("code: IME0414\nsemester: 2027.1\npass_mean: 5,5\nmin_attendance: 70%\n")
    assert (fields["pass_mean"], fields["min_attendance"]) == (5.5, 70.0)
    with pytest.raises(tpl.ParseError, match="percentage"):
        tpl.parse_class("code: IME0414\nsemester: 2027.1\nmin_attendance: 175\n")


@needs_pdfs
def test_results_match_official_resultado(store):
    import pdfplumber
    cid = import_pdf(store, PDF_2023).class_id
    with pdfplumber.open(PDF_2023) as pdf:
        table = next(page.extract_tables()[0] for page in pdf.pages
                     if "Lista de Notas e Faltas" in (page.extract_text() or ""))
    col = [" ".join((h or "").split()) for h in table[0]].index("Resultado")
    official = {row[1]: row[col] for row in table[1:]}
    assert store.results(cid) == official



async def test_tab_keys(store, sample):
    """h / l cycle the four tabs (wrapping); 1-4 jump; w / b move columns."""
    from textual.widgets import TabbedContent
    from diario_tui.app import DiarioApp
    app = DiarioApp(store)
    async with app.run_test() as pilot:
        await pilot.press("enter")
        tabs = app.screen.query_one(TabbedContent)
        seen = []
        for key in ["l", "l", "l", "l", "h", "h", "4", "1", "3", "2"]:
            await pilot.press(key)
            seen.append(tabs.active)
        assert seen == ["students", "grid", "grades", "lessons", "grades", "grid",
                        "grades", "lessons", "grid", "students"]
        await pilot.press("3", "w", "w", "b")
        assert app.focused.id == "attendance" and app.focused.cursor_coordinate.column == 1

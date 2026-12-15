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
        await pilot.press("enter", "3", "j", "l", "l", "A")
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

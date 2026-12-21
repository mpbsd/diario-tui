"""Textual user interface.  All text editing happens in vim."""

from __future__ import annotations

import os
from datetime import date
from pathlib import Path
from typing import Callable, TypeVar

from textual.app import App, ComposeResult
from textual.app import SuspendNotSupported
from textual.binding import Binding
from textual.containers import Vertical
from textual.screen import ModalScreen, Screen
from textual.widgets import DataTable, Footer, Header, Label, Static, TabbedContent, TabPane
from textual.containers import Horizontal
from textual.widgets._footer import FooterKey

from rich.markup import escape
from rich.text import Text

from . import export, grading, templates as tpl
from .db import Store
from .editor import edit_until_valid, run_editor
from .pdfimport import import_pdf

T = TypeVar("T")


class TabFooter(Footer):
    """Tabs (1-4) on the left, dimmed except the open one; "? Keys  q Quit" on the right."""

    RIGHT = ("question_mark", "q")

    def compose(self) -> ComposeResult:
        try:
            active = self.screen.query_one(TabbedContent).active
        except Exception:
            active = None
        right = {}
        for widget in super().compose():
            if isinstance(widget, FooterKey):
                if widget.key in self.RIGHT:
                    right[widget.key] = widget
                    continue
                if widget.action.startswith("tab("):
                    widget.add_class("-tab")
                    if widget.action == f"tab('{active}')":
                        widget.add_class("-active")
            yield widget
        with Horizontal(id="footer-right"):
            for key in self.RIGHT:
                if key in right:
                    yield right[key]


def result_cell(code: str | None) -> Text:
    if code is None:
        return Text("—", style="dim")
    return Text(code, style="bold green" if code == "AP" else "bold red")


def short_name(name: str) -> str:
    parts = name.split()
    return f"{parts[0]} {parts[-1]}" if len(parts) > 1 else name


class VimTable(DataTable):
    """DataTable with vim motions."""

    BINDINGS = [
        Binding("j", "cursor_down", "Down", show=False),
        Binding("k", "cursor_up", "Up", show=False),
        # h and l switch tabs on the class screen; columns move with w / b (or arrows)
        Binding("w", "cursor_right", "Next column", show=False),
        Binding("b", "cursor_left", "Previous column", show=False),
        Binding("g", "scroll_top", "First row", show=False),
        Binding("G", "scroll_bottom", "Last row", show=False),
        Binding("ctrl+d,ctrl+f", "page_down", "Page down", show=False),
        Binding("ctrl+u,ctrl+b", "page_up", "Page up", show=False),
        Binding("0", "scroll_home", "First column", show=False),
        Binding("dollar_sign", "scroll_end", "Last column", show=False),
    ]

    def selected_key(self) -> str | None:
        if not self.row_count:
            return None
        return self.coordinate_to_cell_key(self.cursor_coordinate).row_key.value


class Confirm(ModalScreen[bool]):
    BINDINGS = [Binding("y", "answer(True)", "Yes"),
                Binding("n,escape", "answer(False)", "No")]

    def __init__(self, question: str):
        super().__init__()
        self.question = question

    def compose(self) -> ComposeResult:
        with Vertical(id="dialog"):
            yield Static(self.question)
            yield Label("[b]y[/b] yes    [b]n[/b] no", id="keys")

    def action_answer(self, value: bool) -> None:
        self.dismiss(value)


class ClassList(Screen):
    BINDINGS = [
        Binding("a", "add", "Add class (vim)", show=False),
        Binding("i", "import_pdf", "Import PDFs (vim)", show=False),
        Binding("q", "app.quit", "Quit"),
        Binding("e", "edit", "Edit class (vim)", show=False),
        Binding("d", "delete", "Delete class", show=False),
    ]

    def compose(self) -> ComposeResult:
        yield Header()
        yield VimTable(id="classes", cursor_type="row", zebra_stripes=True)
        yield TabFooter(show_command_palette=False)

    def on_mount(self) -> None:
        table = self.query_one(VimTable)
        table.add_columns("Code", "Name", "Semester", "Sec.", "Schedule", "Students", "Lessons")
        self.reload()

    def on_screen_resume(self) -> None:
        self.reload()

    def reload(self, select: int | None = None) -> None:
        table = self.query_one(VimTable)
        current = select if select is not None else table.selected_key()
        table.clear()
        classes = self.app.store.classes()
        self.sub_title = f"{len(classes)} class{'es' if len(classes) != 1 else ''}"
        for c in classes:
            table.add_row(c["code"], c["name"], c["semester"], c["section"],
                          c["schedule"], c["n_students"], c["n_lessons"], key=str(c["id"]))
        if current is not None and str(current) in table.rows:
            table.move_cursor(row=table.get_row_index(str(current)))

    def selected(self) -> int | None:
        key = self.query_one(VimTable).selected_key()
        return int(key) if key else None

    def on_data_table_row_selected(self, event: DataTable.RowSelected) -> None:
        self.app.push_screen(ClassScreen(int(event.row_key.value)))

    def action_add(self) -> None:
        fields = self.app.edit(tpl.render_class(), tpl.parse_class)
        if fields:
            try:
                cid = self.app.store.save_class(fields)
            except Exception as e:  # e.g. duplicate code/semester/section
                self.notify(str(e), severity="error")
                return
            self.reload(select=cid)

    def action_edit(self) -> None:
        if (cid := self.selected()) is None:
            return
        fields = self.app.edit(tpl.render_class(self.app.store.get_class(cid)), tpl.parse_class)
        if fields:
            try:
                self.app.store.save_class(fields, cid)
            except Exception as e:
                self.notify(str(e), severity="error")
            self.reload()

    def action_delete(self) -> None:
        if (cid := self.selected()) is None:
            return
        c = self.app.store.get_class(cid)

        def done(yes: bool | None) -> None:
            if yes:
                self.app.store.delete_class(cid)
                self.reload()
                self.notify(f"Deleted {tpl.class_label(c)}")

        self.app.push_screen(
            Confirm(f"Delete {tpl.class_label(c)} with all its lessons and attendance?"), done)

    def action_import_pdf(self) -> None:
        paths = self.app.edit(tpl.render_import(find_diarios()), tpl.parse_import)
        for p in paths or []:
            try:
                result = import_pdf(self.app.store, Path(p).expanduser())
            except Exception as e:
                self.notify(f"{p}: {e}", severity="error", timeout=10)
                continue
            self.notify(str(result), timeout=8)
            self.reload(select=result.class_id)


def find_diarios() -> list[str]:
    found = []
    for folder in (Path.cwd(), Path.home() / "Downloads"):
        found += sorted(str(p) for p in folder.glob("diario_*.pdf"))
    return found


class ClassScreen(Screen):
    # The footer is the tab bar: 1-4 and q on the left, "? Keys" on the right.
    BINDINGS = [
        Binding("1", "tab('lessons')", "Lessons"),
        Binding("2", "tab('students')", "Students"),
        Binding("3", "tab('grid')", "Attendance"),
        Binding("4", "tab('grades')", "Grades"),
        Binding("q", "app.quit", "Quit"),
        Binding("escape", "app.pop_screen", "Back to classes", show=False),
        Binding("r", "roll_call", "Roll call (vim)", show=False),
        Binding("x", "export('ods')", "Export ODS", show=False),
        Binding("t", "edit_topics", "Edit lessons (vim)", show=False),
        Binding("s", "edit_students", "Edit students (vim)", show=False),
        Binding("A", "edit_grid", "Edit attendance, whole semester (vim)", show=False),
        Binding("n", "edit_grades", "Edit grades (vim)", show=False),
        Binding("M", "edit_formula", "Edit mean formula (vim)", show=False),
        Binding("e", "edit_class", "Edit class info (vim)", show=False),
        Binding("X", "export('csv')", "Export CSV", show=False),
        Binding("l", "next_tab(1)", "Next tab", show=False),
        Binding("h", "next_tab(-1)", "Previous tab", show=False),
    ]

    def __init__(self, class_id: int):
        super().__init__()
        self.class_id = class_id
        self.dates: list[str] = []

    @property
    def store(self) -> Store:
        return self.app.store

    def compose(self) -> ComposeResult:
        yield Header()
        with TabbedContent(initial="lessons"):
            with TabPane("1 Lessons", id="lessons"):
                yield VimTable(id="topics", cursor_type="row", zebra_stripes=True)
            with TabPane("2 Students", id="students"):
                yield VimTable(id="roster", cursor_type="row", zebra_stripes=True)
            with TabPane("3 Attendance", id="grid"):
                yield VimTable(id="attendance", cursor_type="cell", zebra_stripes=True)
            with TabPane("4 Grades", id="grades"):
                yield Static(id="formula")
                yield VimTable(id="gradebook", cursor_type="cell", zebra_stripes=True)
        yield TabFooter(show_command_palette=False)

    def on_mount(self) -> None:
        self.query_one("#topics", VimTable).add_columns("Date", "Day", "Description", "Absent")
        self.query_one("#roster", VimTable).add_columns(
            "Matrícula", "Name", "Absences (h)", "% workload", "Mean", "Result")
        self.reload()
        self.query_one("#topics", VimTable).focus()

    def on_tabbed_content_tab_activated(self, event: TabbedContent.TabActivated) -> None:
        event.pane.query_one(VimTable).focus()
        self.query_one(TabFooter).refresh(recompose=True)   # move the highlight

    def reload(self) -> None:
        c = self.store.get_class(self.class_id)
        self.sub_title = (f"{c['code']} {c['name']} · {c['semester']} turma {c['section']}"
                          f" · {c['schedule']} · {c['workload'] or '?'} h")

        topics = self.query_one("#topics", VimTable)
        row = topics.cursor_row
        topics.clear()
        for t in self.store.topics(self.class_id):
            absent = f"{t['absent']}/{t['recorded']}" if t["recorded"] else "—"
            topics.add_row(tpl.iso_to_br(t["date"]), tpl.weekday(t["date"]),
                           t["description"], absent, key=t["date"])
        topics.move_cursor(row=row)

        roster = self.query_one("#roster", VimTable)
        row = roster.cursor_row
        roster.clear()
        means = {g["id"]: g["mean"] for g in self.store.grades(self.class_id)[1]}
        results = self.store.results(self.class_id)
        for s in self.store.students(self.class_id):
            pct = f"{100 * s['absences'] / c['workload']:.0f}%" if c["workload"] else ""
            roster.add_row(s["id"], s["name"], s["absences"], pct,
                           tpl.fmt_grade(means.get(s["id"])),
                           result_cell(results.get(s["id"])), key=s["id"])
        roster.move_cursor(row=row)

        grid = self.query_one("#attendance", VimTable)
        coord = grid.cursor_coordinate
        grid.clear(columns=True)
        self.dates, students, marks = self.store.grid(self.class_id)
        grid.add_column("Name", key="name")
        for d in self.dates:
            grid.add_column(tpl.iso_to_br(d)[:5], key=d)
        grid.add_column("Σ", key="total")
        for s in students:
            cells = [short_name(s["name"])]
            cells += ["·" if (s["id"], d) not in marks else tpl.mark_text(marks[(s["id"], d)])
                      for d in self.dates]
            cells.append(s["absences"])
            grid.add_row(*cells, key=s["id"])
        grid.move_cursor(row=coord.row, column=coord.column)

        keys, graded, values = self.store.grades(self.class_id)
        self.grade_keys = keys
        formula = c["mean_formula"] or (grading.default_formula(keys) or "—")
        problem = self.store.formula_problem(self.class_id)
        self.query_one("#formula", Static).update(
            f"mean = [b]{escape(formula)}[/b]" + (f"   [red]⚠ {escape(problem)}[/red]" if problem else "")
            + f"    pass: mean ≥ {c['pass_mean']:g}, attendance ≥ {c['min_attendance']:g}%")
        book = self.query_one("#gradebook", VimTable)
        coord = book.cursor_coordinate
        book.clear(columns=True)
        book.add_column("Name", key="name")
        for k in keys:
            book.add_column(k, key="g:" + k)
        book.add_column("Mean", key="mean")
        book.add_column("Result", key="result")
        results = self.store.results(self.class_id)
        for g in graded:
            book.add_row(short_name(g["name"]),
                         *[tpl.fmt_grade(values.get((g["id"], k))) for k in keys],
                         tpl.fmt_grade(g["mean"]), result_cell(results.get(g["id"])),
                         key=g["id"])
        book.move_cursor(row=coord.row, column=coord.column)

    TABS = ["lessons", "students", "grid", "grades"]

    def action_tab(self, tab: str) -> None:
        self.query_one(TabbedContent).active = tab

    def action_next_tab(self, step: int) -> None:
        tabs = self.query_one(TabbedContent)
        tabs.active = self.TABS[(self.TABS.index(tabs.active) + step) % len(self.TABS)]
    # -- editing -----------------------------------------------------------

    def action_edit_class(self) -> None:
        fields = self.app.edit(tpl.render_class(self.store.get_class(self.class_id)),
                               tpl.parse_class)
        if fields:
            try:
                self.store.save_class(fields, self.class_id)
            except Exception as e:
                self.notify(str(e), severity="error")
            self.reload()

    def action_edit_topics(self) -> None:
        c = self.store.get_class(self.class_id)
        topics = self.app.edit(tpl.render_topics(c, self.store.topics(self.class_id)),
                               tpl.parse_topics)
        if topics is None:
            return
        lost = self.store.topics_to_drop(self.class_id, topics)
        self.confirm_then(
            lost, lambda: self.store.set_topics(self.class_id, topics), "Lessons",
            "Removing these lessons also deletes their attendance:\n"
            + "\n".join(f"  {tpl.iso_to_br(t['date'])}  {t['description']}" for t in lost))

    def action_edit_students(self) -> None:
        c = self.store.get_class(self.class_id)
        students = self.app.edit(tpl.render_students(c, self.store.students(self.class_id)),
                                 tpl.parse_students)
        if students is None:
            return
        lost = self.store.students_to_drop(self.class_id, students)
        self.confirm_then(
            lost, lambda: self.store.set_students(self.class_id, students), "Students",
            "Removing these students also deletes their attendance:\n"
            + "\n".join(f"  {s['id']}  {s['name']}" for s in lost))

    def confirm_then(self, lost: list, apply: Callable, what: str, question: str) -> None:
        def go(yes: bool | None = True) -> None:
            if yes:
                self.notify(f"{what}: {apply()}")
                self.reload()
        if lost:
            self.app.push_screen(Confirm(question + "\n\nContinue?"), go)
        else:
            go()

    def edit_attendance(self, iso: str) -> None:
        c = self.store.get_class(self.class_id)
        students = self.store.students(self.class_id)
        if not students:
            self.notify("No students yet: press s to add them.", severity="warning")
            return
        desc = next((t["description"] for t in self.store.topics(self.class_id)
                     if t["date"] == iso), "")
        text = tpl.render_attendance(c, iso, desc, students,
                                     self.store.attendance_on(self.class_id, iso))
        enrolled = {s["id"] for s in students}
        marks = self.app.edit(
            text, lambda t: tpl.parse_attendance(t, c["hours_per_lesson"], enrolled))
        if marks is not None:
            change = self.store.set_attendance(self.class_id, iso, marks)
            self.notify(f"{tpl.iso_to_br(iso)}: {change}")
            self.reload()

    def action_edit_grid(self) -> None:
        """Every student x every lesson in one buffer, cursor on the current cell."""
        c = self.store.get_class(self.class_id)
        dates, students, marks = self.store.grid(self.class_id)
        if not dates or not students:
            self.notify("Add lessons (t) and students (s) first.", severity="warning")
            return
        start = None
        grid = self.query_one("#attendance", VimTable)
        if self.query_one(TabbedContent).active == "grid":
            row, col = grid.cursor_coordinate
            lesson = min(max(col - 1, 0), len(dates) - 1)   # column 0 holds the name
            start = (tpl.GRID_HEADER_LINES + row + 1, tpl.grid_column(lesson))
        enrolled = {s["id"] for s in students}
        new = self.app.edit(
            tpl.render_grid(c, dates, students, marks),
            lambda t: tpl.parse_grid(t, dates, c["hours_per_lesson"], enrolled),
            start=start)
        if new is not None:
            self.notify(f"Attendance: {self.store.set_marks(self.class_id, new)}")
            self.reload()

    def on_data_table_row_selected(self, event: DataTable.RowSelected) -> None:
        if event.data_table.id == "topics":
            self.edit_attendance(event.row_key.value)

    def on_data_table_cell_selected(self, event: DataTable.CellSelected) -> None:
        if event.data_table.id == "attendance":
            col = event.cell_key.column_key.value
            if col in self.dates:
                self.edit_attendance(col)
            elif col == "name":
                self.action_edit_grid()
        elif event.data_table.id == "gradebook":
            if event.cell_key.column_key.value == "mean":
                self.action_edit_formula()
            else:
                self.action_edit_grades()

    # -- grades ------------------------------------------------------------

    def action_edit_grades(self) -> None:
        c = self.store.get_class(self.class_id)
        keys, students, values = self.store.grades(self.class_id)
        if not students:
            self.notify("No students yet: press s to add them.", severity="warning")
            return
        text = tpl.render_grades(c, keys, students, values)
        start = None
        if self.query_one(TabbedContent).active == "grades" and keys:
            row, col = self.query_one("#gradebook", VimTable).cursor_coordinate
            index = min(max(col - 1, 0), len(keys) - 1)       # column 0 holds the name
            line_no = tpl.grades_header_line(text) + row + 1
            start = (line_no, tpl.grades_cursor(keys, index, text.splitlines()[line_no - 1]))
        enrolled = {s["id"] for s in students}
        result = self.app.edit(text, lambda t: tpl.parse_grades(t, enrolled), start=start)
        if result is None:
            return
        new_keys, rows = result
        change = self.store.set_grades(self.class_id, new_keys, rows)
        self.notify(f"Grades: {change}")
        if problem := self.store.formula_problem(self.class_id):
            self.notify(f"Mean formula: {problem}. Press M to fix it.",
                        severity="warning", timeout=10)
        self.reload()

    def action_edit_formula(self) -> None:
        c = self.store.get_class(self.class_id)
        keys = self.store.assessments(self.class_id)
        if not keys:
            self.notify("Add assessments first: press n and name the columns.",
                        severity="warning")
            return
        formula = self.app.edit(tpl.render_formula(c, keys),
                                lambda t: tpl.parse_formula(t, keys))
        if formula is None:
            return
        computed, blank = self.store.set_formula(self.class_id, formula)
        note = f", {blank} blank (missing grades)" if blank else ""
        self.notify(f"Mean formula saved: {computed} means computed{note}")
        self.reload()

    def action_roll_call(self) -> None:
        """Today's lesson if there is one, else the first lesson with no attendance."""
        today = date.today().isoformat()
        topics = self.store.topics(self.class_id)
        target = next((t["date"] for t in topics if t["date"] == today), None)
        target = target or next((t["date"] for t in topics
                                 if not t["recorded"] and t["date"] <= today), None)
        if target is None:
            self.notify("No lesson today and nothing pending. Use Enter on a lesson.")
            return
        self.edit_attendance(target)

    def action_export(self, fmt: str) -> None:
        outdir = Path(os.environ.get("DIARIO_EXPORT_DIR", ".")).expanduser()
        try:
            if fmt == "ods":
                paths = [export.to_ods(self.store, self.class_id, outdir)]
            else:
                paths = export.to_csv(self.store, self.class_id, outdir)
        except Exception as e:
            self.notify(f"Export failed: {e}", severity="error")
            return
        self.notify("Wrote " + ", ".join(str(p) for p in paths), timeout=8)


class DiarioApp(App):
    CSS_PATH = "diario.tcss"
    TITLE = "Diário"
    DEFAULT_THEME = "ansi-dark"   # follows the terminal's own palette (e.g. Solarized)
    # The footer shows only "? keys"; the ? panel (or ^p > Keys) lists everything.
    BINDINGS = [Binding("question_mark", "toggle_keys", "Keys"),
                Binding("T", "cycle_theme", "Next theme", show=False)]

    def action_toggle_keys(self) -> None:
        """? shows the keys panel; ? again hides it."""
        if self.screen.query("HelpPanel"):
            self.action_hide_help_panel()
        else:
            self.action_show_help_panel()

    def __init__(self, store: Store, editor: Callable = run_editor,
                 theme: str | None = None):
        super().__init__()
        self.store = store
        self._editor = editor
        self._wanted_theme = theme or os.environ.get("DIARIO_THEME") or self.DEFAULT_THEME

    def on_mount(self) -> None:
        if self._wanted_theme in self.available_themes:
            self.theme = self._wanted_theme
        else:
            self.theme = self.DEFAULT_THEME
            self.notify(f"Unknown theme {self._wanted_theme!r}; using {self.DEFAULT_THEME}. "
                        f"Press T to browse themes.", severity="warning", timeout=8)
        self.push_screen(ClassList())

    def action_cycle_theme(self) -> None:
        """Next theme, alphabetically; dark ones first."""
        themes = sorted(self.available_themes.values(), key=lambda t: (not t.dark, t.name))
        names = [t.name for t in themes]
        i = names.index(self.theme) if self.theme in names else -1
        self.theme = names[(i + 1) % len(names)]
        self.notify(f"Theme: {self.theme}    (export DIARIO_THEME={self.theme} to keep it)",
                    timeout=4)

    def edit(self, text: str, parse: Callable[[str], T], start=None) -> T | None:
        """Suspend the TUI, edit `text` in vim until it parses, then come back."""
        try:
            with self.suspend():
                return edit_until_valid(text, parse, self._editor, start)
        except SuspendNotSupported:  # headless tests, or a driver that cannot suspend
            return edit_until_valid(text, parse, self._editor, start)
        finally:
            self.refresh()

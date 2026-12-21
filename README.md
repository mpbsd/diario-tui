# diario-tui

Manage the classes you teach (turmas) in the terminal: lessons, students,
attendance, grades, the final mean and the final result. A [Textual][] interface
for navigation, **vim for all editing**, SQLite for storage, and UFG *diário de
turma* PDFs as the source of students and lesson dates. Exports to ODS and CSV.

## Install

    pipx install diario-tui        # or: pip install diario-tui

Then import a diário and open the app:

    diario import ~/Downloads/diario_IME0414_2023.1_A_.pdf
    diario

Other commands: `diario list`, `diario export IME0414 -s 2023.1 -f ods -o DIR`.

## Settings

All optional, through environment variables:

| variable             | default                                                  |
|----------------------|----------------------------------------------------------|
| `DIARIO_DB`          | `~/.local/share/diario-tui/diario.db`                    |
| `DIARIO_EDITOR`      | `$VISUAL`, else `$EDITOR`, else `vim`                    |
| `DIARIO_EXPORT_DIR`  | the current directory                                    |
| `DIARIO_THEME`       | `ansi-dark` (also `--theme NAME`)                        |

`ansi-dark` uses your terminal's own 16 colors, so a Solarized terminal gives
a Solarized app. Press `T` anywhere to cycle through the themes live; the
notification shows the name to put in `DIARIO_THEME`. `solarized-dark` is the
truecolor alternative (in tmux, enable RGB:
`set -as terminal-features ',st-256color:RGB'`).

## Keys

The footer shows only `? keys`: press `?` to show or hide the panel with all
of them. `^p` opens the command palette (themes, keys, quit).

Class list: `Enter` open · `a` add · `e` edit · `d` delete · `i` import PDFs ·
`T` theme · `q` quit

Class screen: the footer is the tab bar (`1 Lessons  2 Students  3 Attendance
4 Grades`, the other tabs dimmed, `? Keys  q Quit` on the right).
Also: `h` / `l` previous / next tab, `1` `2` `3` `4` jump to a tab,
`j k g G` move between rows, `w` / `b` (or ←/→) between columns:

| key         | does                                                                            |
| ----------- | ---------------------------------------------------------------                 |
| `Enter`     | on a lesson or a grid column: edit that day's attendance                        |
| `r`         | roll call: today's lesson, else the first one not recorded                      |
| `A`         | whole-semester attendance grid in vim (also `Enter` on a name in tab 3)         |
| `n`         | grades: one student per line, one assessment per column (also `Enter` in tab 4) |
| `M`         | the final-mean formula (also `Enter` on the Mean column)                        |
| `t`         | edit all lessons (dates and descriptions) in one buffer                         |
| `s`         | edit the roster                                                                 |
| `e`         | edit class info                                                                 |
| `x` / `X`   | export ODS (4 sheets) / CSV (4 files)                                           |
| `Esc`       | back to the class list (`q` quits)                                              |

## Editing in vim

Every edit opens a plain-text buffer. `#` lines are comments.
`:wq` applies, `:cq` cancels. If the text doesn't parse, vim reopens with
the error on top and the cursor on the bad line (like `git commit`).

Attendance for one lesson (a new lesson starts with everybody present):

    # Mark (first column):  *  present    f  absent (2 h)
    #                       N  N hours absent    -  not recorded
    *   202400001  ANA MARIA DA SILVA
    f   202400002  BRUNO COSTA PEREIRA

The whole semester at once (`A`): one row per student and one 2-character
column per lesson, with the dates written vertically so the columns line up
for `Ctrl-V` block edits (`Ctrl-V`, select a column, `r*` marks the whole
lesson present). Opened from the grid tab, vim starts on the cell you were
on. Rows you delete are left unchanged.

    #           ago         set
    #           1 1 1 2 2 2
    #           1 3 8 0 5 7 1 3
    202400001   * * * * * 2 * *   ANA MARIA DA SILVA
    202400002   * 2 * * 2 2 2 2   BRUNO COSTA PEREIRA

Lessons:

    11/08/2026  Apresentação da ementa
    13/08/2026  Bases numéricas

Grades (`n`): the first line names the assessments, so adding, renaming,
reordering or deleting a column is done right there. `-` means no grade, and
both `7.5` and `7,5` work. The mean after `|` is shown but not read back.
`ciW` replaces a whole grade (`ciw` stops at the decimal point).

    matrícula     P1     P2    REC   | média
    202400001    7.5      8      -   |  7.75   ANA MARIA DA SILVA
    202400002      4    5.5      6   |     6   BRUNO COSTA PEREIRA

The final mean (`M`) is a Python expression over the column names, stored per
class; means are recomputed whenever grades or the formula change. Without a
formula it is the plain mean of all columns.

    round(0.4*P1 + 0.6*P2, 1)
    mean(best(2, P1, P2, P3))                 # the two highest
    max(mean(P1, P2), (REC or 0))             # recovery exam, if taken

Available functions: `mean round best min max sum sorted len abs ceil floor
sqrt`. `round` rounds half up (6.25 → 6.3). A missing grade leaves the mean
blank unless the formula writes `(X or 0)`. Only arithmetic, comparisons, `x if
c else y`, `and/or/not`, lists and those functions are allowed, so a formula in
a shared database can't run arbitrary code.

The final result follows each class's pass criteria (edit them with `e`; UFG
defaults: mean ≥ 6.0 and attendance ≥ 75 % of the workload, both inclusive):
`AP` approved, `REM` failed by mean, `REF` failed by attendance, `REMF` both. It
appears in the Students and Grades tabs and in the export, and stays blank until
the student has a mean.

Deleting a lesson or a student that has attendance or grades asks for
confirmation first.

## Importing

`diario import FILE...` (or `i` in the app) reads, by section heading:

* **Lista de Notas e Faltas**: matrícula, name, and grades ("1a Aval." → `A1`,
  "2a Aval." → `A2`, …; "Média Final" is recomputed by the formula)
* **Conteúdo Programado**: lesson dates and descriptions
* **Lista de Frequência**: attendance (`*` → present, `2` → 2 h absent)

Imports merge: re-importing adds new students, dates and marks and fills in
empty descriptions, but never overwrites what you edited.

The official "Total Faltas" is capped at the class workload (e.g. 64 h);
diario-tui shows the raw sum of the attendance grid.

## Data model

    class(id, code, name, semester, section, schedule, workload, hours_per_lesson)
    student(id 9 digits, name)
    enrollment(class_id, student_id)
    topic(class_id, date, description)                  PK (class_id, date)
    attendance(class_id, student_id, date, absences)    PK (class_id, student_id, date)
    assessment(class_id, key, position)                 PK (class_id, key)
    grade(class_id, student_id, key, value)             PK (class_id, student_id, key)
    class.mean_formula, enrollment.mean                 (the stored final mean)
    class.pass_mean, class.min_attendance               (pass criteria, default 6.0 / 75 %)

Older databases are upgraded automatically when opened.

## Development

    git clone https://github.com/mpbsd/diario-tui && cd diario-tui
    pip install -e '.[test]' && pytest

Put diário PDFs in `tests/data/` to enable the import tests. That folder is
git-ignored: the PDFs contain students' personal data.

To release: bump `version` in `pyproject.toml`, commit, then
`git tag vX.Y.Z && git push origin vX.Y.Z`. GitHub Actions tests, builds and
publishes to PyPI (Trusted Publishing; the tag must match the version).

## License

MIT

[Textual]: https://textual.textualize.io/

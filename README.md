# diario-tui

Manage the classes you teach (turmas), their lessons and attendance in the
terminal. A [Textual](https://textual.textualize.io/) interface for
navigation, **vim for all editing**, SQLite for storage, and UFG
*diário de turma* PDFs as the source of students and lesson dates.
Exports to ODS and CSV.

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

Class list: `Enter` open · `a` add · `e` edit · `d` delete · `i` import PDFs · `T` theme · `q` quit

Class screen (`1` `2` `3` switch tabs, `j k h l g G` move):

| key       | does                                                          |
|-----------|---------------------------------------------------------------|
| `Enter`   | on a lesson or a grid column: edit that day's attendance      |
| `r`       | roll call: today's lesson, else the first one not recorded    |
| `A`       | whole-semester attendance grid in vim (also `Enter` on a name in tab 3) |
| `t`       | edit all lessons (dates and descriptions) in one buffer       |
| `s`       | edit the roster                                               |
| `e`       | edit class info                                               |
| `x` / `X` | export ODS (3 sheets) / CSV (3 files)                         |
| `Esc`     | back                                                          |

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

Deleting a lesson or a student that has attendance asks for confirmation first.

## Importing

`diario import FILE...` (or `i` in the app) reads, by section heading:

* **Lista de Notas e Faltas**: matrícula and name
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

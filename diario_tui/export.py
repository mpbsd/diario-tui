"""Export a class to CSV files or a single ODS spreadsheet."""

from __future__ import annotations

import csv
from pathlib import Path

from .db import Store
from .templates import iso_to_br, mark_text


def tables(store: Store, class_id: int) -> dict[str, list[list]]:
    """The three sheets of a class, as rows (first row is the header).

    Numbers stay numbers and dates stay ISO strings; writers format them.
    """
    c = store.get_class(class_id)
    dates, students, marks = store.grid(class_id)
    workload = c["workload"]

    lessons = [["Data", "Descrição"]]
    lessons += [[t["date"], t["description"]] for t in store.topics(class_id)]

    keys, graded, values = store.grades(class_id)
    means = {g["id"]: g["mean"] for g in graded}
    results = store.results(class_id)

    roster = [["Matrícula", "Nome", "Faltas (h)", "% da CH", "Média", "Resultado"]]
    for s in students:
        pct = round(100 * s["absences"] / workload, 1) if workload else ""
        mean = means.get(s["id"])
        roster.append([s["id"], s["name"], s["absences"], pct,
                       "" if mean is None else mean, results.get(s["id"]) or ""])

    notas = [["Matrícula", "Nome", *keys, "Média", "Resultado"]]
    for g in graded:
        row = [g["id"], g["name"]]
        row += [values.get((g["id"], k), "") for k in keys]
        row.append("" if g["mean"] is None else g["mean"])
        row.append(results.get(g["id"]) or "")
        notas.append(row)

    grid = [["Matrícula", "Nome", *[iso_to_br(d)[:5] for d in dates], "Faltas (h)"]]
    for s in students:
        row = [s["id"], s["name"]]
        row += ["" if (s["id"], d) not in marks else mark_text(marks[(s["id"], d)])
                for d in dates]
        row.append(s["absences"])
        grid.append(row)

    return {"Aulas": lessons, "Alunos": roster, "Frequência": grid, "Notas": notas}


def basename(store: Store, class_id: int) -> str:
    c = store.get_class(class_id)
    return f"{c['code']}_{c['semester']}_{c['section']}"


def to_csv(store: Store, class_id: int, outdir: str | Path) -> list[Path]:
    outdir = Path(outdir)
    outdir.mkdir(parents=True, exist_ok=True)
    stem = basename(store, class_id)
    written = []
    for sheet, rows in tables(store, class_id).items():
        path = outdir / f"{stem}_{sheet.lower().replace('ê', 'e')}.csv"
        with path.open("w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            for i, row in enumerate(rows):
                if sheet == "Aulas" and i:
                    row = [iso_to_br(row[0]), row[1]]
                w.writerow(row)
        written.append(path)
    return written


def to_ods(store: Store, class_id: int, outdir: str | Path) -> Path:
    from odf.opendocument import OpenDocumentSpreadsheet
    from odf.table import Table, TableCell, TableRow
    from odf.text import P

    def cell(value) -> TableCell:
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            tc = TableCell(valuetype="float", value=value)
        else:
            tc = TableCell(valuetype="string")
        tc.addElement(P(text=str(value)))
        return tc

    doc = OpenDocumentSpreadsheet()
    for sheet, rows in tables(store, class_id).items():
        table = Table(name=sheet)
        for i, row in enumerate(rows):
            tr = TableRow()
            for j, value in enumerate(row):
                if sheet == "Aulas" and i and j == 0:
                    tc = TableCell(valuetype="date", datevalue=value)
                    tc.addElement(P(text=iso_to_br(value)))
                    tr.addElement(tc)
                else:
                    tr.addElement(cell(value))
            table.addElement(tr)
        doc.spreadsheet.addElement(table)

    outdir = Path(outdir)
    outdir.mkdir(parents=True, exist_ok=True)
    path = outdir / f"{basename(store, class_id)}.ods"
    doc.save(str(path))
    return path

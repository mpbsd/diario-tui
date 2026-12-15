"""Command line entry point.

    diario                          open the TUI
    diario  import FILE.pdf...      merge diário PDFs into the database
    diario  export CODE [-s 2026.2] [-t A] [-f ods|csv] [-o DIR]
    diario  list                    list classes
"""

from __future__ import annotations

import argparse
import sys

from .db import Store, default_db_path


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="diario", description="Manage your classes.")
    p.add_argument("--db", default=None, help=f"database file (default: {default_db_path()})")
    p.add_argument("--theme", default=None,
                   help="UI theme (default: $DIARIO_THEME, else ansi-dark; press T to cycle)")
    sub = p.add_subparsers(dest="cmd")

    imp = sub.add_parser("import", help="import diário PDFs")
    imp.add_argument("pdfs", nargs="+")

    exp = sub.add_parser("export", help="export a class")
    exp.add_argument("code")
    exp.add_argument("-s", "--semester")
    exp.add_argument("-t", "--section", help="turma (default: any)")
    exp.add_argument("-f", "--format", choices=("ods", "csv"), default="ods")
    exp.add_argument("-o", "--outdir", default=".")

    sub.add_parser("list", help="list classes")

    args = p.parse_args(argv)
    store = Store(args.db or default_db_path())

    if args.cmd == "import":
        from .pdfimport import import_pdf
        status = 0
        for pdf in args.pdfs:
            try:
                print(import_pdf(store, pdf))
            except Exception as e:
                print(f"{pdf}: {e}", file=sys.stderr)
                status = 1
        return status

    if args.cmd == "export":
        from . import export
        c = store.find_class(args.code.upper(), args.semester, args.section)
        if c is None:
            print("no such class", file=sys.stderr)
            return 1
        if args.format == "ods":
            print(export.to_ods(store, c["id"], args.outdir))
        else:
            for path in export.to_csv(store, c["id"], args.outdir):
                print(path)
        return 0

    if args.cmd == "list":
        for c in store.classes():
            print(f"{c['code']}  {c['semester']}  {c['section']}  {c['name']}"
                  f"  ({c['n_students']} students, {c['n_lessons']} lessons)")
        return 0

    from .app import DiarioApp
    DiarioApp(store, theme=args.theme).run()
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""Run vim (or $DIARIO_EDITOR / $VISUAL / $EDITOR) on a temporary file."""

from __future__ import annotations

import os
import shlex
import subprocess
import tempfile
from typing import Callable, TypeVar

from .templates import ParseError, is_empty

T = TypeVar("T")
ERROR_PREFIX = "# !! "


def editor_command() -> list[str]:
    for var in ("DIARIO_EDITOR", "VISUAL", "EDITOR"):
        if value := os.environ.get(var):
            return shlex.split(value)
    return ["vim"]


Position = int | tuple[int, int] | None   # line, or (line, column), 1-based


def position_args(cmd: list[str], pos: Position) -> list[str]:
    if not pos:
        return []
    line, col = pos if isinstance(pos, tuple) else (pos, 1)
    if col > 1 and os.path.basename(cmd[0]) in ("vim", "nvim", "vi", "gvim"):
        return [f"+call cursor({line}, {col})"]
    return [f"+{line}"]


def run_editor(text: str, line: Position = None) -> str | None:
    """Edit `text`; return the new text, or None if the editor exited non-zero (:cq)."""
    with tempfile.NamedTemporaryFile("w", suffix=".diario", delete=False,
                                     encoding="utf-8") as f:
        f.write(text)
        path = f.name
    try:
        cmd = editor_command()
        cmd += position_args(cmd, line)
        if subprocess.run([*cmd, path]).returncode != 0:
            return None
        with open(path, encoding="utf-8") as f:
            return f.read()
    finally:
        os.unlink(path)


def edit_until_valid(text: str, parse: Callable[[str], T],
                     editor: Callable[[str, Position], str | None] = run_editor,
                     start: Position = None) -> T | None:
    """Edit, parse, and on error reopen with the message on top (like git commit).

    Returns the parsed value, or None if the user cancelled.
    """
    line = start
    while True:
        out = editor(text, line)
        if out is None:
            return None
        body = "\n".join(l for l in out.splitlines() if not l.startswith(ERROR_PREFIX))
        if is_empty(body):
            return None
        try:
            return parse(body)
        except ParseError as e:
            # One error line goes on top, so the offending line moves down by one.
            text = f"{ERROR_PREFIX}line {e.line + 1}: {e.message}\n{body}\n"
            line = e.line + 1

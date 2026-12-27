"""The one Python reading of a hand-off log's lines
(spec/domains/octo-lite.spec.html#handoff-lines-json), which the scripts beside
it import. No command: not executable, so the installer links it nowhere."""

import json
from pathlib import Path


def read(log: Path) -> list[list[dict | str]]:
    """Each line of log as its pieces: the one JSON object it is, else, as a line
    appended after one cut off before its newline lands on it, the pieces from
    where a hand-off object begins, `{"at"`, which a string in one only holds
    escaped. A piece that is no JSON object stays its text; a blank line has
    that one piece. The split herdr-say's parked reads by."""
    lines = log.read_text(encoding="utf-8", errors="replace").split("\n")
    return [_pieces(line) for line in (lines if lines[-1] else lines[:-1])]


def _pieces(line: str) -> list[dict | str]:
    whole = _object(line)
    if isinstance(whole, dict):
        return [whole]
    first, *rest = line.split('{"at"')
    return [_object(piece) for piece in [*([first] if first or not rest else []), *('{"at"' + r for r in rest)]]


def _object(text: str) -> dict | str:
    try:
        value = json.loads(text)
    except ValueError:
        return text
    return value if isinstance(value, dict) else text

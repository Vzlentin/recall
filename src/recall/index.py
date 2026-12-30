"""Reads what the session logs gained, and adds it to the store.

A cursor remembers how far each log was read. It moves only after the store took the lines, so a store
that is away gets them at the next save.
"""

import fcntl
import fnmatch
import glob
import hashlib
import json
import platform
import sqlite3
import sys
from pathlib import Path
from typing import NamedTuple

from recall import stores
from recall.formats import FORMATS, Format

CURSORS = stores.STATE / "cursors.db"
MACHINE = platform.node().split(".")[0]
HEAD = 4096
MAX_TEXT = 200_000
LONG_OPENING = 600

SCHEMA = """
create table if not exists cursors (
  path text primary key, project text, offset integer, line integer, head text, opened integer
);
"""


class Cursor(NamedTuple):
    project: str = ""
    offset: int = 0
    line: int = 0
    head: str = hashlib.sha256(b"").hexdigest()
    opened: bool = False  # the first prompt was seen


class Fresh(NamedTuple):
    entries: list[tuple[int, dict]]
    offset: int
    line: int
    head: str


def load_cursor(db: sqlite3.Connection, path: Path) -> Cursor:
    row = db.execute("select project, offset, line, head, opened from cursors where path = ?", (str(path),)).fetchone()
    return Cursor(*row[:4], bool(row[4])) if row else Cursor()


def keep_cursor(db: sqlite3.Connection, path: Path, cursor: Cursor) -> None:
    with db:
        db.execute("insert or replace into cursors values (?,?,?,?,?,?)", (str(path), *cursor))


def read_fresh(path: Path, cursor: Cursor) -> Fresh | None:
    """The whole lines after the cursor. None when the log was rewritten, so the cursor means nothing."""
    with path.open("rb") as file:
        head = file.read(HEAD)
        if hashlib.sha256(head[: cursor.offset]).hexdigest() != cursor.head or path.stat().st_size < cursor.offset:
            return None
        file.seek(cursor.offset)
        raw = file.read()
    raw = raw[: raw.rfind(b"\n") + 1]
    entries, number = [], cursor.line
    for line in raw.splitlines():
        number += 1
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if isinstance(entry, dict):
            entries.append((number, entry))
    end = cursor.offset + len(raw)
    return Fresh(entries, end, number, hashlib.sha256(head[:end]).hexdigest())


def read_fresh_rows(form: Format, path: Path, cursor: Cursor) -> Fresh | None:
    """The same for a SQLite log. Its ids only grow, so the last one is the offset and the line."""
    db, values = stores.open_to_read(form.file(path)), {"session": form.session(path), "after": cursor.offset}
    try:
        if cursor.offset and db.execute(form.query, {**values, "after": cursor.offset - 1}).fetchone() is None:
            return None
        entries = [(number, json.loads(raw)) for number, raw in db.execute(form.query, values)]
    finally:
        db.close()
    end = entries[-1][0] if entries else cursor.offset
    return Fresh(entries, end, end, cursor.head)


def read_log(agent: str, path: Path, cursor: Cursor) -> Fresh | None:
    form = FORMATS[agent]
    return read_fresh_rows(form, path, cursor) if form.query else read_fresh(path, cursor)


def lines_of(agent: str, session: str, cursor: Cursor, fresh: Fresh) -> tuple[list[stores.Line], bool]:
    """The lines to keep, and whether the first prompt was seen."""
    project, opened, lines = cursor.project, cursor.opened, []
    for number, entry in fresh.entries:
        for row in FORMATS[agent].rows(entry, session, project):
            if not row.text.strip():
                continue
            text = row.text[:MAX_TEXT].encode(errors="replace").decode()  # half an emoji cannot be stored
            who = row.who
            if who == "user" and not opened and len(row.text) > LONG_OPENING:
                # Agents start other agents with long orders. A person seldom opens with one.
                who = "unsure"
            opened = opened or who in ("user", "unsure")
            own = f"{row.subagent}@{session}" if row.subagent else session
            lines.append(stores.Line(row.uid, row.time, MACHINE, agent, project, own, number, who, text))
    return lines, opened


def save(db: sqlite3.Connection, store: stores.Store, agent: str, path: Path) -> int:
    """Add what the log gained to the store. Return how many lines that was."""
    cursor = load_cursor(db, path)
    fresh = read_log(agent, path, cursor)
    if fresh is None:
        cursor = Cursor()
        fresh = read_log(agent, path, cursor)
    if fresh is None or fresh.offset == cursor.offset:
        return 0
    if not cursor.project:
        folders = FORMATS[agent].folders(path, [entry for _, entry in fresh.entries])
        cursor = cursor._replace(project=next(iter(folders), ""))
    lines, opened = lines_of(agent, FORMATS[agent].session(path), cursor, fresh)
    stores.add(store, lines)
    keep_cursor(db, path, Cursor(cursor.project, fresh.offset, fresh.line, fresh.head, opened))
    return len(lines)


def agent_of(path: Path) -> str:
    for agent, form in FORMATS.items():
        if fnmatch.fnmatchcase(str(form.file(path)), form.pattern):
            return agent
    sys.exit(f"recall: {path} is not the log of an agent that recall knows")


def logs_of(agent: str) -> list[Path]:
    form = FORMATS[agent]
    files = [Path(path) for path in sorted(glob.glob(form.pattern, recursive=True, include_hidden=True))]
    return [log for file in files for log in sessions_in(file, form.sessions)] if form.sessions else files


def sessions_in(file: Path, query: str) -> list[Path]:
    try:
        db = stores.open_to_read(file)
        logs = [file / name for (name,) in db.execute(query)]
        db.close()
    except sqlite3.Error as error:  # one bad file must not block the others
        print(f"recall: skipped {file}: {error!r}", file=sys.stderr)
        return []
    return logs


def save_logs(logs: list[tuple[str, Path]]) -> bool:
    """Return whether all of them were saved."""
    store, db = stores.current(), stores.open_to_write(CURSORS, SCHEMA)
    added, saved = 0, True
    with CURSORS.with_suffix(".lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)  # two saves of one log would both move its cursor
        for agent, path in logs:
            try:
                added += save(db, store, agent, path)
            except stores.Away as error:
                print(f"recall: {error}. The next save sends the rest.", file=sys.stderr)
                return False
            except Exception as error:  # noqa: BLE001 - one bad log must not block the others
                print(f"recall: skipped {path}: {error!r}", file=sys.stderr)
                saved = False
    print(f"{len(logs)} logs, {added} new lines")
    return saved

"""Reads what the session logs gained, and puts it in the store of each session.

A cursor remembers how far each log was read. It moves only after the store took the lines, so a store
that is away gets them at the next save.
"""

import fcntl
import glob
import hashlib
import json
import platform
import sqlite3
import sys
import time
from pathlib import Path
from typing import NamedTuple

import stores
from formats import FORMATS

CURSORS = stores.STATE / "cursors.db"
MACHINE = platform.node().split(".")[0]
HEAD = 4096
MAX_TEXT = 200_000
LONG_OPENING = 600

SCHEMA = """
create table if not exists cursors (
  path text primary key, store text, folders text, offset integer, line integer, head text, opened integer
);
"""


class Cursor(NamedTuple):
    store: str = stores.LOCAL
    folders: tuple[str, ...] = ()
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
    row = db.execute("select store, folders, offset, line, head, opened from cursors where path = ?", (str(path),)).fetchone()
    return Cursor(row[0], tuple(json.loads(row[1])), row[2], row[3], row[4], bool(row[5])) if row else Cursor()


def keep_cursor(db: sqlite3.Connection, path: Path, cursor: Cursor) -> None:
    values = (str(path), cursor.store, json.dumps(cursor.folders), *cursor[2:])
    with db:
        db.execute("insert or replace into cursors values (?,?,?,?,?,?,?)", values)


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


def lines_of(agent: str, session: str, cursor: Cursor, fresh: Fresh) -> tuple[list[stores.Line], bool]:
    """The lines to keep, and whether the first prompt was seen."""
    project, opened, lines = next(iter(cursor.folders), ""), cursor.opened, []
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
            lines.append(stores.Line(row.uid, row.time, MACHINE, agent, project, session, number, who, text))
    return lines, opened


def save(db: sqlite3.Connection, agent: str, path: Path) -> int:
    """Index what the log gained. Return how many lines went to its store."""
    session = FORMATS[agent].session(path)
    cursor = load_cursor(db, path)
    fresh = read_fresh(path, cursor)
    entries = [entry for _, entry in fresh.entries] if fresh else []
    folders = tuple(dict.fromkeys([*cursor.folders, *FORMATS[agent].folders(path, entries)]))
    store = stores.store_of_all(list(folders))
    if fresh is None or store != cursor.store:
        stores.forget(cursor.store, agent, session)
        # The cursor names the new store before it gets a line, so a later move also cleans up a broken delivery.
        cursor = Cursor(store=store, folders=folders)
        keep_cursor(db, path, cursor)
        return save(db, agent, path)
    if not fresh.entries and fresh.offset == cursor.offset:
        return 0
    cursor = cursor._replace(folders=folders)
    lines, opened = lines_of(agent, session, cursor, fresh)
    stores.add(store, lines)
    keep_cursor(db, path, Cursor(store, folders, fresh.offset, fresh.line, fresh.head, opened))
    return len(lines)


def save_all(agents: list[str], session: str) -> tuple[bool, bool]:
    """Return whether a store was away, and whether a log could not be read."""
    db = stores.open_to_write(CURSORS, SCHEMA)
    away, broken = False, False
    with CURSORS.with_suffix(".lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)  # two saves of one session could put it in two stores
        for agent in agents:
            start, added = time.time(), 0
            paths = sorted(glob.glob(FORMATS[agent].pattern, recursive=True, include_hidden=True))
            paths = [path for path in paths if session in path]
            for path in paths:
                try:
                    added += save(db, agent, Path(path))
                except stores.Away as error:
                    if not away:
                        print(f"recall: {error}. The next save sends the rest.", file=sys.stderr)
                    away = True
                except Exception as error:  # one bad log must not block the others
                    print(f"recall: skipped {path}: {error!r}", file=sys.stderr)
                    broken = True
            print(f"{agent}: {len(paths)} files, {added} lines, {time.time() - start:.1f} s")
    return away, broken

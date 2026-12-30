"""The store: a SQLite file, on this machine or on another one over SSH.

RECALL_STORE names it, or `store` in $XDG_CONFIG_HOME/recall/config.toml. It is a path, or HOST:PATH.
Without a path, HOST: is the store that the other machine uses itself.
"""

import json
import os
import re
import shlex
import sqlite3
import subprocess
import sys
import tomllib
from collections.abc import Iterable
from pathlib import Path
from typing import NamedTuple

STATE = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state") / "recall"
CONFIG = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "recall/config.toml"
REMOTE = re.compile(r"(\w[\w.@-]*):(.*)")
SSH = [
    "ssh",
    "-o",
    "BatchMode=yes",
    "-o",
    "ConnectTimeout=3",
    "-o",
    "ControlMaster=auto",
    "-o",
    "ControlPath=~/.ssh/recall-%C",
    "-o",
    "ControlPersist=10m",
]
REMOTE_RECALL = "~/.local/bin/recall"
OWN_SESSION = next(
    filter(None, map(os.environ.get, ("PI_SESSION_ID", "CLAUDE_CODE_SESSION_ID", "OPENCODE_SESSION_ID"))), ""
)

SCHEMA = """
create table if not exists lines (
  id integer primary key, uid text not null, time text, machine text, agent text, project text,
  session text, line integer, who text, text text, unique (agent, uid)
);
create index if not exists lines_session on lines (session, line);
create index if not exists lines_time on lines (who, time);
create virtual table if not exists words using fts5(
  text, content='lines', content_rowid='id', tokenize="unicode61 remove_diacritics 2"
);
create trigger if not exists lines_added after insert on lines begin
  insert into words(rowid, text) values (new.id, new.text);
end;
create trigger if not exists lines_removed after delete on lines begin
  insert into words(words, rowid, text) values ('delete', old.id, old.text);
end;
"""


class Line(NamedTuple):
    uid: str
    time: str
    machine: str
    agent: str
    project: str
    session: str
    line: int
    who: str
    text: str


class Store(NamedTuple):
    host: str
    path: str


class Away(Exception):
    """The machine of the store did not answer, or refused."""


def store_name() -> str:
    if named := os.environ.get("RECALL_STORE"):
        return named
    if CONFIG.exists():
        try:
            return tomllib.loads(CONFIG.read_text())["store"]
        except (tomllib.TOMLDecodeError, KeyError) as error:
            sys.exit(f'recall: {CONFIG} needs a line such as store = "~/recall.sqlite" ({error!r})')
    return str(STATE / "store.sqlite")


def current() -> Store:
    name = store_name()
    remote = REMOTE.fullmatch(name)
    return Store(remote[1], remote[2]) if remote else Store("", str(Path(name).expanduser()))


def open_to_write(path: Path, schema: str) -> sqlite3.Connection:
    os.umask(0o077)
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=60)
    db.execute("pragma journal_mode=wal")
    db.execute("pragma synchronous=normal")
    db.executescript(schema)
    return db


def open_to_read(path: Path) -> sqlite3.Connection:
    db = sqlite3.connect(f"{path.absolute().as_uri()}?mode=ro", uri=True, timeout=60)
    db.execute("pragma query_only=1")
    return db


def add(store: Store, lines: list[Line]) -> None:
    """All of the lines or none. Adding them twice changes nothing."""
    if not lines:
        return
    if store.host:
        ask(store, ["take"], "\n".join(json.dumps(line._asdict()) for line in lines))
    else:
        write(store, lines)


def write(store: Store, lines: Iterable[Line]) -> None:
    db = open_to_write(Path(store.path), SCHEMA)
    marks = ",".join("?" * len(Line._fields))
    with db:
        db.executemany(f"insert or ignore into lines({','.join(Line._fields)}) values ({marks})", lines)
    db.close()


def ask(store: Store, argv: list[str], stdin: str = "") -> str:
    """Run recall on the machine of the store. It knows which session asks, to leave it out of a search."""
    names = [f"RECALL_STORE={store.path}", f"PI_SESSION_ID={OWN_SESSION}"]
    command = f"env {shlex.join(names)} {REMOTE_RECALL} {shlex.join(argv)}"
    try:
        done = subprocess.run(
            [*SSH, store.host, command], check=False, input=stdin, text=True, capture_output=True, timeout=120
        )
    except subprocess.TimeoutExpired:
        raise Away(f"{store.host} did not answer") from None
    if done.returncode:
        raise Away(f"{store.host} failed: {done.stderr.strip()[-500:]}")
    return done.stdout.strip()

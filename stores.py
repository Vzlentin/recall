"""Where each session is kept. A session lives in one store, and its folders choose which.

A store is one of:
  local        recall.sqlite on this machine
  local:NAME   NAME.sqlite on this machine
  HOST         the local store of another machine, over SSH

RECALL_STORE names the store of a folder, usually from an .envrc. The other folders use the store in
~/.config/recall/store. Without that file they use local, so nothing leaves.
"""

import functools
import json
import os
import re
import shlex
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path
from typing import Iterable, NamedTuple

CONFIG = Path.home() / ".config/recall/store"
STATE = Path.home() / ".local/state/recall"
LOCAL = "local"
STORE = re.compile(r"local(:\w+)?|[\w][\w.@-]*")
SSH = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=3", "-o", "ControlMaster=auto",
       "-o", "ControlPath=~/.ssh/recall-%C", "-o", "ControlPersist=10m"]
REMOTE_RECALL = "~/.local/bin/recall"
AWAY: set[str] = set()  # machines that failed in this run, asking each one again costs seconds per log
OWN_SESSION = os.environ.get("PI_SESSION_ID") or os.environ.get("CLAUDE_CODE_SESSION_ID") or ""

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


class Away(Exception):
    """The machine of a store did not answer, or refused."""


def checked(store: str, source: str) -> str:
    if not STORE.fullmatch(store):
        sys.exit(f"recall: {store!r} is not a store, see {source}")
    return store


def is_local(store: str) -> bool:
    return store.partition(":")[0] == LOCAL


@functools.cache
def default_store() -> str:
    return checked(CONFIG.read_text().strip(), str(CONFIG)) if CONFIG.exists() else LOCAL


@functools.cache
def store_of(folder: str) -> str:
    """The store that the .envrc of the folder names. When direnv cannot tell, the session stays here."""
    if not shutil.which("direnv"):
        if is_local(default_store()):
            return default_store()
        sys.exit("recall: direnv is missing, so nobody knows which folders must stay on this machine")
    # the folder of an old session is often gone, its parents still hold the .envrc
    path = Path(folder)
    while not path.is_dir() and path != path.parent:
        path = path.parent
    # the .envrc decides, not the shell that happens to run this
    env = {name: value for name, value in os.environ.items() if name != "RECALL_STORE"}
    command = ["direnv", "exec", str(path), "sh", "-c", 'printf %s "$RECALL_STORE"']
    try:
        done = subprocess.run(command, env=env, cwd="/", capture_output=True, text=True, timeout=30)
    except subprocess.TimeoutExpired:
        return LOCAL
    if done.returncode:
        return LOCAL
    return checked(done.stdout, f"the .envrc of {path}") if done.stdout else default_store()


def store_of_all(folders: list[str]) -> str:
    """One folder that stays here keeps the whole session here. So does an unknown folder."""
    stores = [store_of(folder) for folder in folders] or [LOCAL]
    named = [store for store in stores if is_local(store) and store != LOCAL]
    return (named or [store for store in stores if store == LOCAL] or stores)[0]


def file_of(store: str) -> Path:
    return STATE / f"{store.partition(':')[2] or 'recall'}.sqlite"


def open_to_write(path: Path, schema: str) -> sqlite3.Connection:
    os.umask(0o077)
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=60)
    db.execute("pragma journal_mode=wal")
    db.execute("pragma synchronous=normal")
    db.executescript(schema)
    return db


def open_to_read(store: str) -> sqlite3.Connection:
    db = sqlite3.connect(f"file:{file_of(store)}?mode=ro", uri=True, timeout=60)
    db.execute("pragma query_only=1")
    return db


def readable(folder: str) -> list[str]:
    """The stores that a question from this folder may ask. Work for one client only sees the store of that client."""
    own = store_of(folder)
    if is_local(own) and own != default_store():
        return [own]
    files = sorted(STATE.glob("*.sqlite"))
    here = [LOCAL if file == file_of(LOCAL) else f"{LOCAL}:{file.stem}" for file in files]
    return here if is_local(own) else [own, *here]


def forget(store: str, agent: str, session: str) -> None:
    deliver(store, [{"forget": [agent, session]}])


def add(store: str, lines: Iterable[Line]) -> None:
    deliver(store, [{"line": line._asdict()} for line in lines])


def deliver(store: str, messages: list[dict]) -> None:
    if not messages:
        return
    if is_local(store):
        take(store, messages)
    else:
        remote(store, ["take"], "\n".join(json.dumps(message) for message in messages))


def take(store: str, messages: Iterable[dict]) -> None:
    """All of the messages or none. Taking them twice changes nothing."""
    db = open_to_write(file_of(store), SCHEMA)
    marks = ",".join("?" * len(Line._fields))
    insert = f"insert or ignore into lines({','.join(Line._fields)}) values ({marks})"
    with db:
        for message in messages:
            if "forget" in message:
                db.execute("delete from lines where agent = ? and session = ?", message["forget"])
            else:
                db.execute(insert, Line(**message["line"]))
    db.close()


def remote(host: str, argv: list[str], stdin: str = "") -> str:
    """Run recall on the other machine. It knows which session asks, to leave it out of a search."""
    if host in AWAY:
        raise Away(f"{host} did not answer")
    command = f"env {shlex.quote('PI_SESSION_ID=' + OWN_SESSION)} {REMOTE_RECALL} {shlex.join(argv)}"
    try:
        done = subprocess.run([*SSH, host, command], input=stdin, text=True, capture_output=True, timeout=120)
    except subprocess.TimeoutExpired:
        AWAY.add(host)
        raise Away(f"{host} did not answer") from None
    if done.returncode:
        AWAY.add(host)
        raise Away(f"{host} failed: {done.stderr.strip()[-500:]}")
    return done.stdout.strip()

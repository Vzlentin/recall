#!/usr/bin/env python3
"""recall: search everything that was said in any agent session.

  recall search WORDS...     lines that match, best first
  recall read SESSION LINE   the conversation around a line
  recall sql "select ..."    anything else, read-only
  recall save [AGENT [ID]]   index new lines: of all agents, one agent or one session
  recall follow              do both for each "agent<TAB>session" line on stdin, such as from `mux watch`
  recall push                send the lines that may leave to the peer (see spaces.py)

search ranks what the user said first. It leaves out tool output: add --who tool.
Options: --who user --project NAME --since DATE --before DATE --newest -n 20

Table: lines(id, time, machine, agent, project, session, line, who, text)
who: user (a person typed or pasted it), agent, tool, unsure
In sql, find words with the index. `like` reads everything and is slow:
  select time, who, session, line, substr(lines.text, 1, 300) from words join lines on lines.id = words.rowid
  where words match 'invoice AND rounding' and who = 'user' order by time desc
"""

import argparse
import glob
import hashlib
import json
import os
import re
import shlex
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

import spaces
from formats import FORMATS

DB = Path(os.environ.get("RECALL_DB", Path.home() / ".local/state/recall/recall.sqlite"))
HEAD = 4096
PROJECT_HEAD = 262_144
MAX_TEXT = 200_000
LONG_OPENING = 600
SQL_SECONDS = 20
SETTLE_SECONDS = 1  # Claude Code says that it is done just before it writes its last line.
SPEECH = "user,agent,unsure"
SSH = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=3", "-o", "ControlMaster=auto",
       "-o", "ControlPath=~/.ssh/recall-%C", "-o", "ControlPersist=10m"]
PEER_COMMAND = "~/.local/bin/recall"
OWN_SESSION = os.environ.get("PI_SESSION_ID") or os.environ.get("CLAUDE_CODE_SESSION_ID") or ""

SCHEMA = """
create table if not exists files (
  path text primary key, session text, project text, offset integer, line integer, head text
);
create table if not exists lines (
  id integer primary key, uid text not null, time text, machine text, agent text, project text,
  session text, line integer, who text, text text, unique (agent, uid)
);
create table if not exists sessions (
  agent text, session text, space text, sent integer default 0, primary key (agent, session)
);
create table if not exists marks (name text primary key, value integer);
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


def open_db(write: bool) -> sqlite3.Connection:
    if write:
        os.umask(0o077)
        DB.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(DB, timeout=60)
        db.execute("pragma journal_mode=wal")
        db.execute("pragma synchronous=normal")
        db.executescript(SCHEMA)
        return db
    if not DB.exists():
        sys.exit(f"recall: no index at {DB}. Run `recall save` first.")
    db = sqlite3.connect(f"file:{DB}?mode=ro", uri=True, timeout=60)
    db.execute("pragma query_only=1")
    return db


def save(db: sqlite3.Connection, rules: spaces.Rules, agent: str, path: Path) -> int:
    """Index the lines that the file gained since the last call. Return how many rows were added."""
    form = FORMATS[agent]
    session = form.session(path)
    with path.open("rb") as file:
        head = file.read(HEAD)
        known = db.execute("select offset, line, head, project from files where path = ?", (str(path),)).fetchone()
        offset, number, old_head, project = known or (0, 0, "", "")
        size = path.stat().st_size
        length = min(offset, HEAD)
        if known and (size < offset or hashlib.sha256(head[:length]).hexdigest() != old_head):
            db.execute("delete from lines where session = ? and agent = ?", (session, agent))
            offset, number = 0, 0
        if size == offset:
            return 0
        if not project:
            file.seek(0)
            project = form.project(path, file.read(PROJECT_HEAD).decode(errors="replace"))
        file.seek(offset)
        fresh = file.read()
    fresh = fresh[: fresh.rfind(b"\n") + 1]
    space = space_of(db, agent, session)
    if space in ("", spaces.UNSORTED):
        # Some agents write the folder of a session after its first lines.
        space = spaces.of_folder(rules, project)
        db.execute("update lines set project = ? where agent = ? and session = ?", (project, agent, session))
    opened = db.execute("select 1 from lines where session = ? and who in ('user', 'unsure')", (session,)).fetchone()
    added = 0
    for raw in fresh.splitlines():
        number += 1
        try:
            entry = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(entry, dict):
            continue
        for row in form.rows(entry, session, project):
            if row.text.strip():
                who = row.who
                if space in (spaces.OPEN, spaces.UNSORTED):
                    found = spaces.of_line(rules, who, row.text, row.uid.endswith("#call"))
                    space = space if found == spaces.OPEN else found
                if who == "user" and not opened:
                    # Agents start other agents with long orders. A person seldom opens with one.
                    opened, who = True, "unsure" if len(row.text) > LONG_OPENING else "user"
                values = (row.uid, row.time, rules.machine, agent, project, session, number, who, row.text[:MAX_TEXT])
                added += db.execute(
                    "insert or ignore into lines(uid, time, machine, agent, project, session, line, who, text)"
                    " values (?,?,?,?,?,?,?,?,?)",
                    values,
                ).rowcount
    if space not in (spaces.OPEN, spaces.UNSORTED) and not rules.keep_private:
        db.execute("delete from lines where agent = ? and session = ?", (agent, session))
        added = 0
    set_space(db, agent, session, space)
    end = offset + len(fresh)
    db.execute(
        "insert or replace into files values (?,?,?,?,?,?)",
        (str(path), session, project, end, number, hashlib.sha256(head[: min(end, HEAD)]).hexdigest()),
    )
    return added


def run_follow(args: argparse.Namespace) -> None:
    """One line on stdin for each agent that stops. Any program that prints such lines can feed the index."""
    save_and_push()  # what was said while nobody watched
    for line in sys.stdin:
        agent, _, session = line.rstrip("\n").partition("\t")
        if agent in FORMATS:
            time.sleep(SETTLE_SECONDS)
            save_and_push(agent, session)


def save_and_push(*session: str) -> None:
    """In processes of their own, so that one bad file or a peer that is away does not stop the watch."""
    command = [sys.executable, __file__]
    subprocess.run([*command, "save", *session], stdout=subprocess.DEVNULL)
    if spaces.load().peer:
        subprocess.run([*command, "push"], stdout=subprocess.DEVNULL)


def space_of(db: sqlite3.Connection, agent: str, session: str) -> str:
    """The space of a session. Once private, always private. An unsorted one can still move."""
    row = db.execute("select space from sessions where agent = ? and session = ?", (agent, session)).fetchone()
    return row[0] if row else ""


def set_space(db: sqlite3.Connection, agent: str, session: str, space: str) -> None:
    db.execute(
        "insert into sessions(agent, session, space) values (?,?,?)"
        " on conflict(agent, session) do update set space = excluded.space",
        (agent, session, space),
    )


def save_all(db: sqlite3.Connection, agents: list[str], session: str) -> None:
    rules = spaces.load()
    for agent in agents:
        start, added = time.time(), 0
        paths = sorted(glob.glob(FORMATS[agent].pattern, recursive=True, include_hidden=True))
        paths = [path for path in paths if session in path]
        for path in paths:
            with db:
                added += save(db, rules, agent, Path(path))
        print(f"{agent}: {len(paths)} files, {added} new rows, {time.time() - start:.1f} s")


def parcel(db: sqlite3.Connection, machine: str) -> tuple[list[str], int]:
    """What the peer must hear: sessions to forget, then new speech of open sessions."""
    drops = db.execute("select agent, session from sessions where sent = 1 and space != ?", (spaces.OPEN,)).fetchall()
    sent = db.execute("select value from marks where name = 'sent'").fetchone() or (0,)
    rows = db.execute(
        "select lines.id, uid, time, machine, lines.agent, project, lines.session, line, who, text from lines"
        " join sessions on sessions.agent = lines.agent and sessions.session = lines.session"
        " where (lines.id > ? or sent = 0) and space = ? and who != 'tool' and machine = ? order by lines.id",
        (sent[0], spaces.OPEN, machine),
    ).fetchall()
    last = db.execute("select max(id) from lines").fetchone()[0] or 0
    return [json.dumps({"drop": d}) for d in drops] + [json.dumps({"row": r[1:]}, ensure_ascii=False) for r in rows], last


def run_push(args: argparse.Namespace) -> None:
    db, rules = open_db(True), spaces.load()
    if not rules.peer:
        sys.exit("recall: no peer in spaces.toml, so nothing leaves.")
    messages, last = parcel(db, rules.machine)
    if args.dry:
        print("\n".join(messages))
        return
    if messages:
        done = subprocess.run([*SSH, rules.peer, PEER_COMMAND, "take"], input="\n".join(messages), text=True, capture_output=True)
        if done.returncode:
            sys.exit(f"recall: {rules.peer} did not take the lines, the next push sends them. {done.stderr.strip()}")
        print(done.stdout.strip())
    with db:
        db.execute("update sessions set sent = 0 where space != ?", (spaces.OPEN,))
        db.execute("update sessions set sent = 1 where space = ?", (spaces.OPEN,))
        db.execute("insert or replace into marks values ('sent', ?)", (last,))


def run_take(args: argparse.Namespace) -> None:
    """The receiving side. It checks each line again, and drops the whole session when one is private."""
    db, rules, taken, refused = open_db(True), spaces.load(), 0, set()
    if not rules.known:
        sys.exit("recall: no spaces.toml here, so nothing is accepted.")
    with db:
        for raw in sys.stdin:
            message = json.loads(raw)
            if "drop" in message:
                refused.add(tuple(message["drop"]))
                continue
            row = message["row"]
            agent, session, who, text = row[3], row[5], row[7], row[8]
            if spaces.of_folder(rules, row[4]) != spaces.OPEN or spaces.of_line(rules, who, text, False) != spaces.OPEN:
                refused.add((agent, session))
            elif space_of(db, agent, session) in ("", spaces.OPEN):
                set_space(db, agent, session, spaces.OPEN)
                taken += db.execute(
                    "insert or ignore into lines(uid, time, machine, agent, project, session, line, who, text)"
                    " values (?,?,?,?,?,?,?,?,?)",
                    row,
                ).rowcount
        for agent, session in refused:
            db.execute("delete from lines where agent = ? and session = ?", (agent, session))
            set_space(db, agent, session, "refused")
    print(f"took {taken} lines, forgot {len(refused)} sessions")


def match(words: list[str], joiner: str) -> str:
    """Quote each word, so that dots, dashes and quotes in names cannot break the query."""
    quoted = [w if re.fullmatch(r"\w+\*", w) else '"' + w.replace('"', "") + '"' for w in words if re.search(r"\w", w)]
    return joiner.join(quoted)


def find(db: sqlite3.Connection, args: argparse.Namespace) -> list[tuple]:
    who = args.who.split(",")
    where, values = ["words match ?", f"who in ({','.join('?' * len(who))})", "lines.session != ?"], [*who, OWN_SESSION]
    here = spaces.of_folder(spaces.load(), os.getcwd())
    if here not in (spaces.OPEN, spaces.UNSORTED):
        # An agent that works for one client does not see the sessions of another client.
        where.append("space in (?, ?)")
        values += [here, spaces.OPEN]
    if args.not_machine:
        where.append("machine != ?")
        values.append(args.not_machine)
    for column, value in (("project", args.project), ("lines.agent", args.agent)):
        if value:
            where.append(f"{column} like ?")
            values.append(f"%{value}%")
    for operator, value in ((">=", args.since), ("<", args.before)):
        if value:
            where.append(f"time {operator} ?")
            values.append(value)
    # A person says a thing once and in few words. Agents repeat it, so their lines count half.
    order = "time desc" if args.newest else "bm25(words) * case who when 'user' then 2 else 1 end"
    query = (
        "select time, who, lines.agent, project, lines.session, line, snippet(words, 0, '[', ']', ' … ', 40)"
        " from words join lines on lines.id = words.rowid"
        " left join sessions on sessions.agent = lines.agent and sessions.session = lines.session"
        f" where {' and '.join(where)} order by {order} limit ?"
    )
    words = [w for part in args.words for w in ([part] if " " in part and args.phrase else part.split())]
    rows = db.execute(query, [match(words, " "), *values, args.n]).fetchall()
    if len(rows) < args.n and len(words) > 1:
        seen = {(r[4], r[5]) for r in rows}
        more = db.execute(query, [match(words, " OR "), *values, args.n * 2]).fetchall()
        rows += [r for r in more if (r[4], r[5]) not in seen][: args.n - len(rows)]
    return rows


def ask_peer(argv: list[str]) -> str:
    """The same question to the other machine, about what ran there."""
    rules = spaces.load()
    peer = rules.peer
    if not peer:
        return ""
    command = shlex.join(["search", *argv, "--here", "--not-machine", rules.machine])
    try:
        done = subprocess.run([*SSH, peer, f"{PEER_COMMAND} {command}"], text=True, capture_output=True, timeout=8)
    except subprocess.TimeoutExpired:
        return f"({peer} did not answer)"
    return f"on {peer}:\n{done.stdout.strip()}" if done.returncode == 0 else f"({peer} did not answer)"


def show_search(args: argparse.Namespace) -> None:
    rows = find(open_db(False), args)
    for when, who, agent, project, session, line, text in rows:
        place = project.replace(str(Path.home()), "~")
        print(f"{when[:16]} {who} · {agent} {place} · {session} {line}\n    {' '.join(text.split())}")
    if not args.here:
        print(ask_peer(sys.argv[2:]))
    elif not rows:
        print("Nothing found. Try other words, the other language, or --who tool.")


def show_read(args: argparse.Namespace) -> None:
    rows = open_db(False).execute(
        "select time, who, line, text from lines where session like ? and line between ? and ? order by line, id",
        (args.session + "%", args.line - args.context, args.line + args.context),
    )
    for when, who, line, text in rows:
        limit = args.full and len(text) or (400 if who == "tool" else 4000)
        rest = f" … [{len(text) - limit} more characters, use --full]" if len(text) > limit else ""
        print(f"--- {line} · {when[:16]} {who}\n{text[:limit]}{rest}")


def show_sql(args: argparse.Namespace) -> None:
    db = open_db(False)
    stop = time.time() + SQL_SECONDS
    db.set_progress_handler(lambda: time.time() > stop, 10_000)
    cursor = db.execute(args.query)
    print("\t".join(column[0] for column in cursor.description))
    for row in cursor.fetchmany(args.n):
        print("\t".join(" ".join(str(value).split())[:500] for value in row))


def run_save(args: argparse.Namespace) -> None:
    db = open_db(True)
    save_all(db, [args.agent] if args.agent else list(FORMATS), args.session)


def parse(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="recall", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    verbs = parser.add_subparsers(required=True, metavar="VERB")
    search = verbs.add_parser("search", help="lines that match, best first")
    search.add_argument("words", nargs="+")
    search.add_argument("--who", default=SPEECH, help=f"several with commas: user, agent, unsure, tool (default {SPEECH})")
    search.add_argument("--project", help="part of the project path")
    search.add_argument("--agent", choices=FORMATS)
    search.add_argument("--since", help="date, such as 2026-11-20")
    search.add_argument("--before", help="date")
    search.add_argument("--newest", action="store_true", help="newest first, not best first")
    search.add_argument("--phrase", action="store_true", help="keep a quoted argument as one phrase")
    search.add_argument("--here", action="store_true", help="only this machine, not the peer")
    search.add_argument("--not-machine", help=argparse.SUPPRESS)
    search.add_argument("-n", type=int, default=10)
    search.set_defaults(run=show_search)
    read = verbs.add_parser("read", help="the conversation around a line")
    read.add_argument("session")
    read.add_argument("line", type=int)
    read.add_argument("-c", "--context", type=int, default=4)
    read.add_argument("--full", action="store_true")
    read.set_defaults(run=show_read)
    sql = verbs.add_parser("sql", help="a read-only query")
    sql.add_argument("query")
    sql.add_argument("-n", type=int, default=50)
    sql.set_defaults(run=show_sql)
    keep = verbs.add_parser("save", help="index new lines")
    keep.add_argument("agent", nargs="?", choices=FORMATS)
    keep.add_argument("session", nargs="?", default="", help="session ID, for one session")
    keep.set_defaults(run=run_save)
    verbs.add_parser("follow", help="save and push for each line on stdin").set_defaults(run=run_follow)
    push = verbs.add_parser("push", help="send the lines that may leave to the peer")
    push.add_argument("--dry", action="store_true", help="print them, send nothing")
    push.set_defaults(run=run_push)
    verbs.add_parser("take", help="receive lines from a peer").set_defaults(run=run_take)
    return parser.parse_args(argv)


def main() -> None:
    args = parse(sys.argv[1:])
    try:
        args.run(args)
    except sqlite3.Error as error:
        sys.exit(f"recall: {error}")
    except BrokenPipeError:
        sys.exit(0)


if __name__ == "__main__":
    main()

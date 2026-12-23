#!/usr/bin/env python3
"""recall: search everything that was said in any agent session.

  recall search WORDS...     lines that match, best first
  recall read SESSION LINE   the conversation around a line
  recall sql "select ..."    anything else, read-only
  recall save [AGENT [ID]]   index new lines: of all agents, one agent or one session
  recall follow              save for each "agent<TAB>session" line on stdin, such as from `agent-stops`
  recall where [FOLDER]      the store that keeps the sessions of a folder (see stores.py)

search ranks what the user said first. It leaves out tool output: add --who tool.
Options: --who user --project NAME --since DATE --before DATE --newest -n 20

Table: lines(id, time, machine, agent, project, session, line, who, text)
who: user (a person typed or pasted it), agent, tool, unsure
In sql, find words with the index. `like` reads everything and is slow:
  select time, who, session, line, substr(lines.text, 1, 300) from words join lines on lines.id = words.rowid
  where words match 'invoice AND rounding' and who = 'user' order by time desc
"""

import argparse
import json
import os
import re
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

import index
import stores
from formats import FORMATS

SQL_SECONDS = 20
SETTLE_SECONDS = 1  # Claude Code says that it is done just before it writes its last line.
SPEECH = "user,agent,unsure"


def run_save(args: argparse.Namespace) -> None:
    away, broken = index.save_all([args.agent] if args.agent else list(FORMATS), args.session)
    if away:
        sys.exit(os.EX_TEMPFAIL)
    if broken:
        sys.exit(1)


def run_follow(args: argparse.Namespace) -> None:
    """One line on stdin for each agent that stops. Any program that prints such lines can feed the index."""
    behind = save()  # what was said while nobody watched
    for line in sys.stdin:
        agent, _, session = line.rstrip("\n").partition("\t")
        if agent in FORMATS:
            time.sleep(SETTLE_SECONDS)
            behind = save() if behind else save(agent, session)


def save(*session: str) -> bool:
    """In a process of its own, so that a failure does not stop the watch. Return whether a store was away."""
    done = subprocess.run([sys.executable, __file__, "save", *session], stdout=subprocess.DEVNULL)
    return done.returncode == os.EX_TEMPFAIL


def run_take(args: argparse.Namespace) -> None:
    """The receiving side of a store on another machine."""
    stores.take(stores.LOCAL, (json.loads(raw) for raw in sys.stdin))


def run_where(args: argparse.Namespace) -> None:
    print(stores.store_of(os.path.abspath(args.folder)))


def match(words: list[str], joiner: str) -> str:
    """Quote each word, so that dots, dashes and quotes in names cannot break the query."""
    quoted = [w if re.fullmatch(r"\w+\*", w) else '"' + w.replace('"', "") + '"' for w in words if re.search(r"\w", w)]
    return joiner.join(quoted)


def find(db: sqlite3.Connection, args: argparse.Namespace) -> list[tuple]:
    who = args.who.split(",")
    where, values = ["words match ?", f"who in ({','.join('?' * len(who))})", "session != ?"], [*who, stores.OWN_SESSION]
    for column, value in (("project", args.project), ("agent", args.agent)):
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
        "select time, who, agent, project, session, line, snippet(words, 0, '[', ']', ' … ', 40)"
        " from words join lines on lines.id = words.rowid"
        f" where {' and '.join(where)} order by {order} limit ?"
    )
    words = [w for part in args.words for w in ([part] if " " in part and args.phrase else part.split())]
    rows = db.execute(query, [match(words, " "), *values, args.n]).fetchall()
    if len(rows) < args.n and len(words) > 1:
        seen = {(r[4], r[5]) for r in rows}
        more = db.execute(query, [match(words, " OR "), *values, args.n * 2]).fetchall()
        rows += [r for r in more if (r[4], r[5]) not in seen][: args.n - len(rows)]
    return rows


def show_search(db: sqlite3.Connection, args: argparse.Namespace) -> list[str]:
    return [
        f"{when[:16]} {who} · {agent} {project.replace(str(Path.home()), '~')} · {session} {line}\n    {' '.join(text.split())}"
        for when, who, agent, project, session, line, text in find(db, args)
    ]


def show_read(db: sqlite3.Connection, args: argparse.Namespace) -> list[str]:
    rows = db.execute(
        "select time, who, line, text from lines where session like ? and line between ? and ? order by line, id",
        (args.session + "%", args.line - args.context, args.line + args.context),
    )
    shown = []
    for when, who, line, text in rows:
        limit = len(text) if args.full else 400 if who == "tool" else 4000
        rest = f" … [{len(text) - limit} more characters, use --full]" if len(text) > limit else ""
        shown.append(f"--- {line} · {when[:16]} {who}\n{text[:limit]}{rest}")
    return shown


def show_sql(db: sqlite3.Connection, args: argparse.Namespace) -> list[str]:
    stop = time.time() + SQL_SECONDS
    db.set_progress_handler(lambda: time.time() > stop, 10_000)
    cursor = db.execute(args.query)
    names = "\t".join(column[0] for column in cursor.description)
    return [names, *("\t".join(" ".join(str(value).split())[:500] for value in row) for row in cursor.fetchmany(args.n))]


def run_query(args: argparse.Namespace) -> None:
    """Ask each store that this folder may see. `--here` is the same question, from another machine."""
    asked = [stores.LOCAL] if args.here else stores.readable(os.getcwd())
    found = False
    for store in asked:
        if stores.is_local(store):
            if not stores.file_of(store).exists():
                continue
            text = "\n".join(args.show(stores.open_to_read(store), args))
        else:
            verb, *rest = sys.argv[1:]
            try:
                text = stores.remote(store, [verb, "--here", *rest])
            except stores.Away as error:
                text = f"({error})"
        if text:
            found = True
            print(f"on {store}:\n{text}" if len(asked) > 1 else text)
    if not found and not args.here:
        print("Nothing found. Try other words, the other language, or --who tool.")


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
    search.add_argument("-n", type=int, default=10)
    search.set_defaults(run=run_query, show=show_search)
    read = verbs.add_parser("read", help="the conversation around a line")
    read.add_argument("session")
    read.add_argument("line", type=int)
    read.add_argument("-c", "--context", type=int, default=4)
    read.add_argument("--full", action="store_true")
    read.set_defaults(run=run_query, show=show_read)
    sql = verbs.add_parser("sql", help="a read-only query")
    sql.add_argument("query")
    sql.add_argument("-n", type=int, default=50)
    sql.set_defaults(run=run_query, show=show_sql)
    for query in (search, read, sql):
        query.add_argument("--here", action="store_true", help="only the local store of this machine")
    keep = verbs.add_parser("save", help="index new lines")
    keep.add_argument("agent", nargs="?", choices=FORMATS)
    keep.add_argument("session", nargs="?", default="", help="session ID, for one session")
    keep.set_defaults(run=run_save)
    verbs.add_parser("follow", help="save for each line on stdin").set_defaults(run=run_follow)
    where = verbs.add_parser("where", help="the store that keeps the sessions of a folder")
    where.add_argument("folder", nargs="?", default=".")
    where.set_defaults(run=run_where)
    verbs.add_parser("take", help="receive lines from another machine").set_defaults(run=run_take)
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

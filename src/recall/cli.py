"""recall: search everything that was said in any agent session.

  recall search WORDS...     lines that match, best first
  recall read SESSION LINE   the conversation around a line
  recall sql "select ..."    anything else, read-only
  recall save [LOG]          add what one session log gained to the store, or all of them
  recall where               the store in use: $RECALL_STORE, or the one in config.toml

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
import sys
import time
from pathlib import Path

from recall import index, stores
from recall.formats import FORMATS

SQL_SECONDS = 20
SETTLE_SECONDS = 1  # Claude Code says that it is done just before it writes its last line.
SPEECH = "user,agent,unsure"


def run_save(args: argparse.Namespace) -> None:
    logs = [(index.agent_of(log), log) for log in session_logs(args.log)] if args.log else None
    if args.later:
        go_to_background()
        time.sleep(SETTLE_SECONDS)
    if not index.save_logs(logs or [(agent, log) for agent in FORMATS for log in index.logs_of(agent)]):
        sys.exit(1)


def session_logs(name: str) -> list[Path]:
    """The log of a session, with the logs of its subagents that Claude Code keeps next to it."""
    log = log_of_hook(json.load(sys.stdin)) if name == "-" else Path(name).absolute()
    return [log, *sorted(log.with_suffix("").glob("**/*.jsonl"))]


def log_of_hook(event: dict) -> Path:
    if "transcriptPath" in event:  # agy names its short log, the full one is next to it
        return Path(event["transcriptPath"]).with_name("transcript_full.jsonl")
    return Path(event["transcript_path"])


def go_to_background() -> None:
    """The caller goes on at once. An agent that quits or a hook that times out does not stop the save."""
    os.umask(0o077)
    stores.STATE.mkdir(parents=True, exist_ok=True)
    log = os.open(stores.STATE / "later.log", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    null = os.open(os.devnull, os.O_RDWR)
    if os.fork():
        os._exit(0)
    os.setsid()
    for source, target in ((null, 0), (null, 1), (log, 2)):
        os.dup2(source, target)


def run_take(args: argparse.Namespace) -> None:
    """The receiving side of a store on another machine."""
    stores.add(stores.current(), [stores.Line(**json.loads(raw)) for raw in sys.stdin])


def run_where(args: argparse.Namespace) -> None:
    host, path = stores.current()
    print(f"{host}:{path}" if host else path)


def match(words: list[str], joiner: str) -> str:
    """Quote each word, so that dots, dashes and quotes in names cannot break the query."""
    quoted = [w if re.fullmatch(r"\w+\*", w) else '"' + w.replace('"', "") + '"' for w in words if re.search(r"\w", w)]
    return joiner.join(quoted)


def find(db: sqlite3.Connection, args: argparse.Namespace) -> list[tuple]:
    who = args.who.split(",")
    where, values = (
        ["words match ?", f"who in ({','.join('?' * len(who))})", "session != ?"],
        [*who, stores.OWN_SESSION],
    )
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
    rows = cursor.fetchmany(args.n)
    if cursor.fetchone():
        print(f"recall: only the first {args.n} rows, use -n for more", file=sys.stderr)
    return [names, *("\t".join(cell(value) for value in row) for row in rows)]


def cell(value: object) -> str:
    text = " ".join(str(value).split())
    return text if len(text) <= 500 else f"{text[:500]} … [{len(text) - 500} more characters]"


def run_query(args: argparse.Namespace) -> None:
    store = stores.current()
    if store.host:
        try:
            print(stores.ask(store, sys.argv[1:]))
        except stores.Away as error:
            sys.exit(f"recall: {error}")
        return
    if not Path(store.path).exists():
        sys.exit(f"recall: {store.path} does not exist yet, run `recall save` first")
    shown = args.show(stores.open_to_read(Path(store.path)), args)
    print("\n".join(shown) or "Nothing found. Try other words, the other language, or --who tool.")


def parse(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="recall", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    verbs = parser.add_subparsers(required=True, metavar="VERB")
    search = verbs.add_parser("search", help="lines that match, best first")
    search.add_argument("words", nargs="+")
    search.add_argument(
        "--who", default=SPEECH, help=f"several with commas: user, agent, unsure, tool (default {SPEECH})"
    )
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
    keep = verbs.add_parser("save", help="add new lines to the store")
    keep.add_argument("log", nargs="?", help="one session log, or - for the JSON that a hook gets (default: all logs)")
    keep.add_argument("--later", action="store_true", help="in a second and in the background, for hooks")
    keep.set_defaults(run=run_save)
    verbs.add_parser("where", help="the store in use").set_defaults(run=run_where)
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
